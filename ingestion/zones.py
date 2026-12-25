"""The fake zone and the real one, and the one rule that picks between them (ADR 0023).

- fake: data/fake/raw and data/fake/listening.duckdb, when RAW_ROOT is not set (a fresh
  clone has no .env) or when FAKE=1.
- real: RAW_ROOT and WAREHOUSE, both inside data/ and neither in data/fake, so fake and
  real plays never meet.

`choose_zone` is the rule. `make load` asks it (ingestion/load.py), and so do the path
printer behind `make build` and `make compare` (ingestion/warehouse_path.py) and the
track lookups. The export's uploader keeps fake and real apart with the same
`in_fake_zone`.

What the rule refuses is a LoadError: one line, which never holds the value refused. A
switch given on the command line, such as FAKE=1, is read here too.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from ingestion.api.sync_recently_played import DATA_ZONE, FAKE_ZONE, REPO_FAKE_ZONE

# Fake data always lands here. There is no flag to point it anywhere else.
FAKE_RAW_ROOT = Path("data/fake/raw")
FAKE_WAREHOUSE = FAKE_ZONE / "listening.duckdb"
MAX_USER_ID = 2**31 - 1


class LoadError(Exception):
    """A failed load, with a reason short enough to print on one line."""


@dataclass(frozen=True)
class Zone:
    name: str  # "fake" or "real"
    raw_root: Path
    warehouse: Path
    user_id: int


def folded(path: Path) -> tuple[str, ...]:
    return tuple(part.casefold() for part in path.parts)


def in_fake_zone(path: Path) -> bool:
    """True if the path leads into data/fake, here or in this repo, in any case.

    A Mac's folders ignore case, so data/FAKE is the fake zone there. Case is folded only
    to refuse: on Linux data/FAKE is another folder, and refusing it too is only stricter.
    """
    resolved = folded(path.resolve())
    for zone in (FAKE_ZONE.resolve(), REPO_FAKE_ZONE):
        if resolved[: len(zone.parts)] == folded(zone):
            return True
    return False


def check_real(name: str, value: str) -> Path:
    """A real zone's RAW_ROOT or WAREHOUSE: inside data/, and never in data/fake.

    The value itself is never printed. A mistyped one can be anything, such as the
    bucket's name.
    """
    path = Path(value)
    if in_fake_zone(path):
        if name == "WAREHOUSE":
            raise LoadError(
                "WAREHOUSE points into data/fake. Real plays can't go in the fake warehouse."
            )
        raise LoadError(
            "RAW_ROOT points into data/fake. Fake plays can't go in the real warehouse: "
            "run `make load FAKE=1` for them."
        )
    if not path.resolve().is_relative_to(DATA_ZONE.resolve()):
        raise LoadError(
            f"{name} must be inside data/. Git ignores data/, so real plays there can't be "
            "committed."
        )
    return path


def check_fake_warehouse() -> Path:
    """The fake warehouse, unless a link would send fake plays somewhere else."""
    inside = FAKE_WAREHOUSE.resolve().is_relative_to(FAKE_ZONE.resolve())
    if FAKE_ZONE.is_symlink() or not inside:
        raise LoadError("The fake warehouse must be a file inside data/fake, not a link out of it.")
    return FAKE_WAREHOUSE


def read_user_id() -> int:
    value = os.environ.get("USER_ID", "").strip() or "1"
    # The column is an INTEGER, so the largest it holds is 2**31 - 1.
    if not (value.isascii() and value.isdigit()) or not 1 <= int(value) <= MAX_USER_ID:
        raise LoadError("USER_ID must be a whole number, 1 or more.")
    return int(value)


def read_flag(name: str) -> bool:
    """A switch given on the command line, such as FAKE=1: on at 1, off when empty."""
    value = os.environ.get(name, "").strip()
    if value not in ("", "1"):
        raise LoadError(f"{name} must be 1 or left empty.")
    return bool(value)


def choose_zone() -> Zone:
    """Fake when FAKE=1 or RAW_ROOT is not set, real otherwise. .env decides (make loads it)."""
    fake = read_flag("FAKE")
    user_id = read_user_id()
    raw_root = os.environ.get("RAW_ROOT", "").strip()
    if fake or not raw_root:
        return Zone("fake", FAKE_RAW_ROOT, check_fake_warehouse(), user_id)
    warehouse = os.environ.get("WAREHOUSE", "").strip()
    if not warehouse:
        raise LoadError(
            "WAREHOUSE is not set. Fill it in .env, or run `make load FAKE=1` for fake data."
        )
    return Zone(
        "real", check_real("RAW_ROOT", raw_root), check_real("WAREHOUSE", warehouse), user_id
    )
