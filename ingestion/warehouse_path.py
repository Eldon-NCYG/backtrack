"""Print the warehouse file `make load` fills, so dbt opens the same one: `make build`.

The loader picks fake or real by its own rule (`load_api.choose_zone`). This asks that
same rule and adds none, so the loader and dbt can't disagree about which file to use.

It only reads settings and looks at the file system. It never opens the warehouse, and
it never creates it: a missing warehouse stops the build, because dbt would otherwise
make an empty one and report a clean run over nothing.

Prints one line, the absolute path, and exits 0. A failure is one line on stderr and
exit 1, with nothing on stdout. A refused setting's value is never printed.
"""

import sys
from pathlib import Path

from ingestion import load_api

NO_FAKE_WAREHOUSE = "No fake warehouse yet. Run `make fake`, then `make load FAKE=1`, first."
NO_WAREHOUSE = "No warehouse at WAREHOUSE yet. Run `make load` first."


def warehouse_path() -> Path:
    """The absolute path of the warehouse the loader would fill, which must already exist."""
    zone = load_api.choose_zone()
    path = zone.warehouse.resolve()
    if not path.is_file():
        raise load_api.LoadError(NO_FAKE_WAREHOUSE if zone.name == "fake" else NO_WAREHOUSE)
    return path


def main() -> None:
    try:
        path = warehouse_path()
    except load_api.LoadError as problem:
        print(f"Build stopped: {problem}", file=sys.stderr)
        sys.exit(1)
    except Exception as problem:
        print(f"Build stopped: unexpected {type(problem).__name__}.", file=sys.stderr)
        sys.exit(1)
    print(path)


if __name__ == "__main__":
    main()
