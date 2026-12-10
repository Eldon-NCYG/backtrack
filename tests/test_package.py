"""Tests for `make package`, which builds the Lambda function's zip (ADR 0016).

Building it needs the network, to fetch the packages for the function's platform, so no
test here builds it. They pin what goes in instead: the recipe, the files it copies, and
what the `lambda` dependency group locks to.
"""

import ast
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The files of ingestion/ the function runs. fake_api.py is not one of them.
SOURCES = (
    "ingestion/__init__.py ingestion/auth.py ingestion/lambda_handler.py "
    "ingestion/raw_zone.py ingestion/sync_recently_played.py"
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
    f"cp {SOURCES} build/package/ingestion/",
    # The same permissions, times and order on any machine, so the same bytes.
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


def commands_in(path: str, heading: str) -> list[str]:
    """The `make` targets listed in the code block under one heading of a doc."""
    section = (ROOT / path).read_text().split(f"\n{heading}\n", 1)[1].split("\n## ", 1)[0]
    block = section.split("```bash\n", 1)[1].split("```", 1)[0]
    return [line.split()[1] for line in block.splitlines() if line.startswith("make ")]


def test_the_docs_list_package_beside_the_other_targets():
    assert "package" in commands_in("CLAUDE.md", "## Commands")
    assert "package" in commands_in("README.md", "## Run it")


def test_every_target_the_makefile_has_is_in_the_instructions_list_of_commands():
    makefile = (ROOT / "Makefile").read_text().splitlines()
    targets = [line.split(":")[0] for line in makefile if "##" in line and ":" in line]

    assert "package" in targets and len(targets) >= 7
    assert set(targets) <= set(commands_in("CLAUDE.md", "## Commands"))


def test_git_ignores_the_build_folder():
    # The zip holds nothing private, but it is 20 MB of other people's code.
    for path in ("build/sync.zip", "build/package/ingestion/lambda_handler.py"):
        result = subprocess.run(["git", "check-ignore", "--quiet", path], cwd=ROOT)
        assert result.returncode == 0, path


def ingestion_imports(path: Path) -> set[str]:
    """The files of ingestion/ that one of its files imports, wherever the import is."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module == "ingestion":
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("ingestion."):
            found.add(node.module.split(".")[1])
        elif isinstance(node, ast.Import):
            found.update(
                alias.name.split(".")[1]
                for alias in node.names
                if alias.name.startswith("ingestion.")
            )
    return {f"ingestion/{name}.py" for name in found}


def test_every_file_the_handler_needs_is_copied_and_nothing_else():
    # Followed from the handler through each file it imports. One left out of the zip
    # would pass every test on my laptop and fail to import in Lambda.
    needed = {"ingestion/__init__.py"}
    to_read = ["ingestion/lambda_handler.py"]
    while to_read:
        name = to_read.pop()
        if name not in needed:
            needed.add(name)
            to_read.extend(ingestion_imports(ROOT / name))

    assert needed == set(SOURCES.split())
    assert "ingestion/fake_api.py" not in needed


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
