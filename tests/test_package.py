"""Tests for `make package`, which builds the Lambda function's zip (ADR 0016).

Building it needs the network, to fetch the packages for the function's platform, so no
test here runs the two uv steps. They pin what goes in instead: the recipe, the files it
copies, and what the `lambda` dependency group locks to. The steps after the install are
run for real, on a made-up package in a temporary folder.
"""

import ast
import json
import os
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The files of ingestion/ the function runs: the sync's folder and the two files of the
# root it needs (ADR 0034). The API's loader and its fake are in that folder too, and
# are not among them.
SOURCES = (
    "ingestion/__init__.py ingestion/raw_zone.py ingestion/api/__init__.py "
    "ingestion/api/auth.py ingestion/api/lambda_handler.py "
    "ingestion/api/sync_recently_played.py"
)
RECIPE = [
    # Start from nothing, so a file from an earlier build can't ride along.
    "rm -rf build",
    "mkdir -p build/package/ingestion",
    # The lambda group only, at the versions and hashes in uv.lock, without asking the network.
    "uv export --quiet --frozen --only-group lambda --no-emit-project "
    "--output-file build/requirements.txt",
    # Those packages and no others, as wheels built for the function: Python 3.12 on arm64 Linux.
    "uv pip install --requirements build/requirements.txt --target build/package --no-deps "
    "--python-platform aarch64-manylinux2014 --python-version 3.12 --only-binary :all: "
    "--no-installer-metadata",
    # What the installer leaves behind that names the machine it ran on.
    "rm -rf build/package/bin build/package/.lock",
    "find build/package -name RECORD -delete",
    # Each of the sync's files into the folder it has in the repo, so the zip has
    # ingestion/api/ too. A copy that fails stops the build.
    f"for file in {SOURCES}; do mkdir -p build/package/$(dirname $file) && "
    "cp $file build/package/$file || exit 1; done",
    # The same permissions, times and order every time, so the same bytes from one machine.
    "chmod -R u=rwX,go=rX build/package",
    "TZ=UTC find build/package -exec touch -t 200001010000 {} +",
    "cd build/package && find . -type f | LC_ALL=C sort | TZ=UTC zip -X -q ../sync.zip -@",
    "shasum -a 256 build/sync.zip",
]


def dry_run(tmp_path: Path) -> list[str]:
    """The commands `make package` would run, one per item, with long lines joined up."""
    (tmp_path / "Makefile").write_text((ROOT / "Makefile").read_text())
    result = subprocess.run(
        ["make", "--no-print-directory", "-n", "package"],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    )
    joined = result.stdout.replace("\\\n", " ")
    return [" ".join(line.split()) for line in joined.splitlines() if line.strip()]


def test_the_make_target_builds_the_zip_from_the_lock_file_for_lambdas_platform(tmp_path):
    assert dry_run(tmp_path) == RECIPE


def test_the_packages_are_fetched_for_the_python_this_repo_runs_on():
    # .python-version is what uv installs for `make test`, so the tests run on the
    # version the function's packages are fetched for.
    version = (ROOT / ".python-version").read_text().strip()

    assert f"--python-version {version} " in RECIPE[3]


def test_package_is_a_phony_target_with_a_help_comment():
    makefile = (ROOT / "Makefile").read_text().splitlines()

    (phony,) = [line for line in makefile if line.startswith(".PHONY:")]
    assert "package" in phony.split()
    (target,) = [line for line in makefile if line.startswith("package:")]
    assert "## build build/sync.zip" in target


def build_with_a_stand_in_installer(folder: Path, age: int, mode: int, zone: str) -> bytes:
    """Run the real recipe in a folder, with the two uv steps swapped for a made-up package.

    The stand-in leaves what an installer leaves: a package, its dist-info with a RECORD,
    a bin/ folder and a .lock. `age` and `mode` set those files' times and permissions,
    and `zone` is the machine's time zone. Returns the bytes of the zip.
    """
    commands = dry_run(folder)
    for name in SOURCES.split():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes((ROOT / name).read_bytes())
    # Left by an earlier build. The first step must clear it away.
    (folder / "build" / "package" / "stale").mkdir(parents=True, exist_ok=True)
    (folder / "build" / "package" / "stale" / "old.py").write_text("old = True\n")

    def stand_in_install() -> None:
        staged = folder / "build" / "package"
        files = {
            "fakepkg/__init__.py": "name = 'fake'\n",
            "fakepkg/data/b.json": "{}\n",
            "fakepkg/data/a.json": "[]\n",
            "fakepkg-1.0.dist-info/METADATA": "Name: fakepkg\n",
            "fakepkg-1.0.dist-info/RECORD": f"bin/tool,sha256=made-on-{zone},1\n",
            "bin/tool": f"#!/a/path/on/{zone}/python\n",
            ".lock": "",
        }
        for name, text in files.items():
            path = staged / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            path.chmod(mode)
            os.utime(path, (age, age))

    for command in commands:
        if command.startswith("uv export "):
            continue
        if command.startswith("uv pip install "):
            stand_in_install()
            continue
        subprocess.run(
            command,
            shell=True,
            cwd=folder,
            env={"PATH": "/usr/bin:/bin", "TZ": zone},
            # Not captured here: pytest keeps what a step prints and shows it if one fails,
            # such as a machine with no `zip`.
            check=True,
        )
    return (folder / "build" / "sync.zip").read_bytes()


def test_the_zip_is_the_same_bytes_whatever_the_times_permissions_and_time_zone(tmp_path):
    # Everything after the install is run for real, twice, on files that differ in every
    # way that isn't their contents.
    first = build_with_a_stand_in_installer(tmp_path, 1_000_000_000, 0o600, "Pacific/Auckland")
    second = build_with_a_stand_in_installer(tmp_path, 1_700_000_000, 0o664, "America/New_York")

    assert first == second


def test_the_zip_holds_the_packages_and_the_syncs_files_in_order_and_nothing_left_over(tmp_path):
    build_with_a_stand_in_installer(tmp_path, 1_000_000_000, 0o600, "UTC")

    with zipfile.ZipFile(tmp_path / "build" / "sync.zip") as archive:
        entries = archive.infolist()
    names = [entry.filename for entry in entries]
    assert names == sorted(
        [
            "fakepkg-1.0.dist-info/METADATA",
            "fakepkg/__init__.py",
            "fakepkg/data/a.json",
            "fakepkg/data/b.json",
            *SOURCES.split(),
        ]
    )
    # One fixed time, nothing extra stored with a file, and readable by the function's user.
    assert {entry.date_time for entry in entries} == {(2000, 1, 1, 0, 0, 0)}
    assert {entry.extra for entry in entries} == {b""}
    assert {oct(entry.external_attr >> 16) for entry in entries} == {"0o100644"}


def test_the_handler_loads_from_the_package_tree_and_from_no_other_file_of_ingestion(tmp_path):
    # What Lambda does first: import the handler's module from the unzipped package. A
    # fresh Python does it here, started apart (-I) so neither this repo nor the folder
    # it runs in is on its path: the tree comes first, then the packages installed here,
    # which stand in for the lambda group's. Importing defines the handler and calls
    # nothing, so no request is made.
    build_with_a_stand_in_installer(tmp_path, 1_000_000_000, 0o600, "UTC")
    tree = (tmp_path / "build" / "package").resolve()
    code = (
        "import json, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import ingestion.api.lambda_handler\n"
        "loaded = {\n"
        "    name: module.__file__\n"
        "    for name, module in sys.modules.items()\n"
        "    if name == 'ingestion' or name.startswith('ingestion.')\n"
        "}\n"
        "print(json.dumps(loaded))\n"
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    result = subprocess.run(
        [sys.executable, "-I", "-c", code, str(tree)],
        cwd=elsewhere,
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    loaded = json.loads(result.stdout)
    assert sorted(loaded) == [
        "ingestion",
        "ingestion.api",
        "ingestion.api.auth",
        "ingestion.api.lambda_handler",
        "ingestion.api.sync_recently_played",
        "ingestion.raw_zone",
    ]
    # Each from the tree, at the path the zip gives it, and none from this repo: the six
    # files the zip takes, and no other.
    for name, file in loaded.items():
        assert Path(file).resolve().is_relative_to(tree), name
        assert Path(file).resolve() != (ROOT / Path(file).resolve().relative_to(tree)), name
    assert sorted(
        Path(file).resolve().relative_to(tree).as_posix() for file in loaded.values()
    ) == sorted(SOURCES.split())


def test_no_file_in_the_zip_imports_a_package_the_zip_does_not_hold():
    # On my laptop every package is installed, so an import of one the lambda group
    # doesn't bring would pass every other test and fail when Lambda loads the file.
    held = {"boto3", "botocore", "requests", "ingestion"}

    for name in SOURCES.split():
        imports = set()
        for node in ast.walk(ast.parse((ROOT / name).read_text())):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, f"a relative import in {name}"
                imports.add(node.module.split(".")[0])
        assert imports - set(sys.stdlib_module_names) <= held, name


def commands_in(path: str, heading: str) -> list[str]:
    """The `make` targets listed in the code block under one heading of a doc."""
    section = (ROOT / path).read_text().split(f"\n{heading}\n", 1)[1].split("\n## ", 1)[0]
    block = section.split("```bash\n", 1)[1].split("```", 1)[0]
    return [line.split()[1] for line in block.splitlines() if line.startswith("make ")]


def test_the_docs_list_package_beside_the_other_targets():
    assert "package" in commands_in("CLAUDE.md", "## Commands")
    assert "package" in commands_in("docs/runbooks/running.md", "## Commands")


def test_every_target_the_makefile_has_is_in_the_instructions_list_of_commands():
    makefile = (ROOT / "Makefile").read_text().splitlines()
    targets = [line.split(":")[0] for line in makefile if "##" in line and ":" in line]

    assert "package" in targets and len(targets) >= 7
    assert set(targets) <= set(commands_in("CLAUDE.md", "## Commands"))


def test_git_ignores_the_build_folder():
    # The zip holds nothing private, but it is 20 MB of other people's code.
    for path in ("build/sync.zip", "build/package/ingestion/api/lambda_handler.py"):
        result = subprocess.run(["git", "check-ignore", "--quiet", path], cwd=ROOT)
        assert result.returncode == 0, path


def files_of(module: str) -> set[str]:
    """The files Python reads to import one dotted name under ingestion/.

    A folder's `__init__.py` for each folder on the way, then the module's own file. A
    name that is neither a folder nor a file here, such as a function imported from a
    module, has no file.
    """
    found = set()
    parts = module.split(".")
    for depth in range(1, len(parts) + 1):
        path = "/".join(parts[:depth])
        if (ROOT / path).is_dir():
            found.add(f"{path}/__init__.py")
        elif (ROOT / f"{path}.py").is_file():
            found.add(f"{path}.py")
    return found


def relative_imports(path: Path) -> list[int]:
    """The line of every relative import in a file, such as `from ..export import x`.

    A relative import names no `ingestion` module, so nothing here could follow it.
    """
    tree = ast.parse(path.read_text())
    return sorted(
        node.lineno for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.level
    )


def ingestion_imports(path: Path) -> set[str]:
    """The files of ingestion/ that one of its files imports, wherever the import is.

    Every import must spell its module out from `ingestion`. A relative import stops the
    test that asked: followed no further, it would hide a file from every rule built on this.
    """
    relative = relative_imports(path)
    assert not relative, (
        f"{path}: line {relative[0]} is a relative import, which the import rules can't "
        "follow. Spell the module out from `ingestion`."
    )
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "ingestion" or module.startswith("ingestion."):
                found |= files_of(module)
                for alias in node.names:
                    found |= files_of(f"{module}.{alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("ingestion."):
                    found |= files_of(alias.name)
    return found


def test_an_import_is_followed_to_its_file_and_to_each_folders_init():
    assert files_of("ingestion.api.auth") == {
        "ingestion/__init__.py",
        "ingestion/api/__init__.py",
        "ingestion/api/auth.py",
    }
    assert files_of("ingestion.raw_zone") == {"ingestion/__init__.py", "ingestion/raw_zone.py"}
    # A name imported from a module is not a file.
    assert files_of("ingestion.raw_zone.S3_ROOT") == files_of("ingestion.raw_zone")


def test_a_relative_import_is_refused_and_never_passed_over(tmp_path):
    spelled_out = tmp_path / "spelled_out.py"
    spelled_out.write_text("import os\n\nfrom ingestion.export import load_export\n")
    assert relative_imports(spelled_out) == []
    assert "ingestion/export/load_export.py" in ingestion_imports(spelled_out)

    # Each way a relative import is written, at the top of a file and inside a function.
    for number, written in enumerate(
        (
            "from ..export import load_export\n",
            "from . import zones\n",
            "from .zones import LoadError\n",
            "def late():\n    from ..lookups import load_tracks\n",
        )
    ):
        relative = tmp_path / f"relative_{number}.py"
        relative.write_text(f"import os\n\n{written}")
        assert len(relative_imports(relative)) == 1, written
        try:
            ingestion_imports(relative)
        except AssertionError as refused:
            assert "is a relative import" in str(refused), written
        else:
            raise AssertionError(f"a relative import was passed over: {written!r}")


def test_every_file_the_handler_needs_is_copied_and_nothing_else():
    # Followed from the handler through each file it imports. One left out of the zip
    # would pass every test on my laptop and fail to import in Lambda.
    needed = {"ingestion/__init__.py"}
    to_read = ["ingestion/api/lambda_handler.py"]
    while to_read:
        name = to_read.pop()
        if name not in needed:
            needed.add(name)
            to_read.extend(ingestion_imports(ROOT / name))

    assert needed == set(SOURCES.split())
    # The API's loader and its fake are in the sync's folder and run on my laptop only.
    for laptop_only in ("ingestion/api/load_api.py", "ingestion/api/fake_api.py"):
        assert (ROOT / laptop_only).is_file(), laptop_only
        assert laptop_only not in needed, laptop_only


def test_the_lambda_group_asks_for_requests_and_boto3_as_the_project_does():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())

    wanted = [
        line
        for line in pyproject["project"]["dependencies"]
        if line.startswith(("requests", "boto3"))
    ]
    assert len(wanted) == 2
    assert pyproject["dependency-groups"]["lambda"] == wanted


def test_the_lambda_group_locks_to_requests_boto3_and_only_what_they_need():
    # Read from uv.lock, which is what `uv export --frozen` reads. If pyproject.toml gained
    # the group and nobody ran `uv lock`, the group is missing here and the build would fail.
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    needs = {
        package["name"]: [dependency["name"] for dependency in package.get("dependencies", [])]
        for package in lock["package"]
    }
    (project,) = [package for package in lock["package"] if package["name"] == "backtrack"]
    group = [dependency["name"] for dependency in project["dev-dependencies"]["lambda"]]
    assert sorted(group) == ["boto3", "requests"]

    locked = set()
    to_follow = list(group)
    while to_follow:
        name = to_follow.pop()
        if name not in locked:
            locked.add(name)
            to_follow.extend(needs[name])

    assert {"boto3", "botocore", "requests", "urllib3"} <= locked
    # The warehouse and the test tools stay on my laptop. They would not fit anyway.
    for name in locked:
        assert not name.startswith(("duckdb", "dbt", "pytest", "ruff")), name
    assert len(locked) < 20


def test_awscrt_is_locked_for_the_project_and_is_not_among_what_the_lambda_group_needs():
    # boto3 can't read the `aws login` sign-in `make load` uses without awscrt (ADR 0022),
    # and botocore brings it only when asked for its `crt` extra. The project asks. The
    # lambda group doesn't, so the function's zip stays as it was.
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    packages = {package["name"]: package for package in lock["package"]}

    def needed(asked: list[dict]) -> set[str]:
        """Every package the asked-for ones bring, with the extras each one is asked for."""
        found = set()
        to_follow = [
            (dependency["name"], tuple(dependency.get("extra", []))) for dependency in asked
        ]
        seen = set()
        while to_follow:
            name, extras = to_follow.pop()
            if (name, extras) in seen:
                continue
            seen.add((name, extras))
            found.add(name)
            package = packages[name]
            brought = list(package.get("dependencies", []))
            for extra in extras:
                brought += package["optional-dependencies"][extra]
            to_follow += [(each["name"], tuple(each.get("extra", []))) for each in brought]
        return found

    # pyproject.toml asks for the extra by name, on a line of its own beside boto3's.
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert "botocore[crt]>=1.44.21" in pyproject["project"]["dependencies"]
    assert not [
        line for line in pyproject["dependency-groups"]["lambda"] if line.startswith("botocore")
    ]

    project = packages["backtrack"]
    assert "awscrt" in packages
    assert "awscrt" in needed(project["dependencies"])
    assert "awscrt" not in needed(project["dev-dependencies"]["lambda"])
    # The group still brings botocore itself, without the extra.
    assert "botocore" in needed(project["dev-dependencies"]["lambda"])
