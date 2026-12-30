"""The docs must agree on the phase plan recorded in ADRs 0004, 0005, 0019 and 0020.

Phase 1 is the scheduled sync of the Spotify Web API. EventBridge Scheduler starts a Lambda
function that runs it every 30 minutes (ADR 0016), and the sync lands in S3. Phase 2
builds DuckDB and dbt on the API plays, phase 3 uploads the export to S3 and adds it to
the warehouse (ADR 0020), phase 4 is the dashboard and its extras, and phase 5 is photos
and Google Timeline (ADR 0019). These tests fail if a doc, a diagram or the env template
drifts back to an older plan.
"""

import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PHASE_1 = "docs/phases/phase-1-scheduled-sync.md"
PHASE_2 = "docs/phases/phase-2-duckdb-and-dbt.md"
PHASE_3 = "docs/phases/phase-3-export-backfill.md"
PHASE_4 = "docs/phases/phase-4-dashboard.md"
PHASE_5 = "docs/phases/phase-5-photos-and-timeline.md"
# The list of every ADR, and the roadmap. Neither is in the README.
ADR_INDEX = "docs/adr/README.md"
ADR_0014 = "0014-sync-runs-every-30-minutes.md"
ADR_0015 = "0015-heartbeat-from-a-ping-service.md"
ADR_0016 = "0016-scheduler-and-lambda-run-the-sync.md"
ADR_0017 = "0017-terraform-grouped-into-modules.md"
ADR_0018 = "0018-sync-pauses-from-2-to-8-am.md"
ADR_0019 = "0019-five-phases-each-ending-in-something-that-works.md"
ADR_0020 = "0020-duckdb-and-dbt-before-the-export.md"
ADR_0021 = "0021-staging-removes-the-repeats.md"
ADR_0022 = "0022-make-load-tops-up-a-local-copy.md"
ADR_0023 = "0023-one-rule-picks-the-warehouse.md"
ADR_0024 = "0024-staging-holds-the-play-only.md"
ADR_0025 = "0025-listening-tables-carry-user-id.md"
ADR_0026 = "0026-a-new-session-after-30-minutes.md"
ADR_0027 = "0027-one-folder-per-export-delivery.md"
ADR_0028 = "0028-a-separate-role-uploads-the-export.md"
ADR_0030 = "0030-legacy-evidence-pinned.md"
ADR_0031 = "0031-track-lookups-land-on-the-laptop-only.md"
ADR_0032 = "0032-one-row-per-play-from-the-api-and-the-export.md"
ADR_0033 = "0033-the-catalogue-reads-the-track-lookups.md"
ADR_0034 = "0034-ingestion-has-one-folder-per-source.md"
ADR_0035 = "0035-a-songs-first-play-is-its-first-counted-play.md"
ADR_0036 = "0036-a-sessions-length-is-the-time-from-its-first-play-to-its-last.md"
ADR_0011 = "0011-count-plays-not-minutes.md"
ADR_0036_POINTER = f"- **Changed by:** [ADR 0036]({ADR_0036}). "
ADR_0037 = "0037-data-health-from-dbt-models-and-dbts-results-file.md"
ADR_0038 = "0038-dark-only-with-a-few-components-of-our-own.md"
ADR_0003 = "0003-full-refresh-export-loader.md"
ADR_0005 = "0005-cloud-sync-in-phase-1.md"
# How an ADR's header line that points to ADR 0020 opens, up to what it says.
ADR_0020_POINTER = f"- **Changed by:** [ADR 0020]({ADR_0020}). "
# The same for ADR 0027, which points ADR 0003 at the write-once raw zone.
ADR_0027_POINTER = f"- **Changed by:** [ADR 0027]({ADR_0027}). "
# And for ADR 0028, which points ADRs 0005 and 0017 at the laptop's upload role.
ADR_0028_POINTER = f"- **Changed by:** [ADR 0028]({ADR_0028}). "
# And for ADR 0032, which points ADRs 0011, 0021 and 0024 at the union of the two sources.
ADR_0032_POINTER = f"- **Changed by:** [ADR 0032]({ADR_0032}). "
# And for ADR 0033, which points ADR 0032 at the lookups' answers in the catalogue.
ADR_0033_POINTER = f"- **Changed by:** [ADR 0033]({ADR_0033}). "
# The roadmap ADR 0019 set, with phases 2 and 3 swapped by ADR 0020: each phase's row in
# the roadmap, in order, and its spec.
ROADMAP = (
    ("1. Scheduled sync", PHASE_1),
    ("2. DuckDB and dbt", PHASE_2),
    ("3. Export backfill", PHASE_3),
    ("4. Dashboard", PHASE_4),
    ("5. Photos and Google Timeline", PHASE_5),
)
# The hours with no run, the way the docs write them. ADR 0018's test works them out from
# the expression it decides, so this can't drift from the schedule.
QUIET_HOURS = "2 am to 8 am"
PHASES_INDEX = "docs/phases/README.md"
# What follows ":17 and :47 past the hour" wherever a doc gives the run times: whose clock
# the hours are on and the hours with no run (ADR 0018). It was "(UTC)" before.
RUN_CLOCK = f"(Auckland time, never from {QUIET_HOURS})"
AWS_RUNBOOK = "docs/runbooks/aws-setup.md"

# The nine Terraform files ADR 0017 moved out of `infra/`, under the module each went to.
MOVED_TERRAFORM = {
    "raw_zone": ("bucket.tf", "read_role.tf"),
    "sync": (
        "sync_function.tf",
        "sync_secrets.tf",
        "sync_schedule.tf",
        "sync_alarm.tf",
        "workflow_role.tf",
    ),
    "cost": ("cost.tf", "budget_action.tf"),
}
# The one of the nine that is gone: the clean-up removed the workflow's role, and the file
# that held it (ADR 0016). ADR 0017 still names it, with a pointer to what changed.
REMOVED_BY_THE_CLEAN_UP = "workflow_role.tf"
# One of the nine named where it used to be, straight under `infra/`. The new paths end
# with the same file names, but a module folder sits between, so they don't match.
OLD_FLAT_PATH = re.compile(
    r"infra/(?:"
    + "|".join(re.escape(name) for names in MOVED_TERRAFORM.values() for name in names)
    + r")(?!\w)"
)


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _section(text: str, heading: str) -> str:
    """Body under a markdown heading, up to the next heading of the same or a higher level."""
    level = len(heading) - len(heading.lstrip("#"))
    body: list[str] = []
    inside = False
    in_code = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
        if not inside:
            inside = not in_code and line.strip() == heading
            continue
        # A "# comment" inside a code block is not a heading.
        match = None if in_code else re.match(r"(#+) ", line)
        if match and len(match.group(1)) <= level:
            break
        body.append(line)
    assert inside, f"heading not found: {heading}"
    return "\n".join(body)


def _table_row(text: str, first_cell: str) -> list[str]:
    """Cells of the markdown table row whose first cell is `first_cell`."""
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if cells[0] == first_cell:
            return cells
    raise AssertionError(f"table row not found: {first_cell}")


def _bullet(text: str, lead: str) -> str:
    """The one bullet in `text` that opens with the bold `lead`."""
    lines = [line for line in text.splitlines() if line.startswith(f"- **{lead}**")]
    assert len(lines) == 1, lead
    return lines[0]


def _sentences(text: str) -> list[str]:
    """`text` cut at every sentence end, line end and table cell, so each piece is read alone."""
    return re.split(r"(?<=[.!?])\s+|\n|\|", text)


def _unwrapped(text: str) -> str:
    """A YAML or env file with every `#` comment line joined to the line above it.

    Their comments are wrapped by hand, so a sentence can run over two or three lines.
    """
    return re.sub(r"\n[ \t]*#[ \t]*", " ", text)


# The parts of GitHub Actions a doc may name now that it runs CI only (ADR 0016), and the
# words that show which part a sentence means. There were two more: the fallback workflow
# and its secrets, which the clean-up removed, and the old phase 2's nightly build, until
# ADR 0019 gave its job to phase 4's Dagster.
GITHUB_ACTIONS_PARTS = {
    "CI": ("GitHub Actions (CI)", "GitHub Actions CI", "GitHub Actions runs CI"),
    "the sync's first version": ("ran it first",),
}
# The wordings that put a schedule on GitHub: a scheduled workflow, the workflow's
# schedule or cron, or a schedule or cron within a few words of "GitHub" on either side.
# The word boundary keeps "EventBridge Scheduler" out: that one is AWS's.
# The last line catches the same claim made without the word "schedule": GitHub, Actions
# or the workflow doing something on a timer or at the sync's interval. The heartbeat's
# ping service is "outside GitHub and AWS", and that is not GitHub doing anything.
GITHUB_SCHEDULE = re.compile(
    r"\bscheduled (?:\w+ ){0,2}workflows?\b"
    r"|\bworkflow(?:'s)? (?:schedule|cron)\b"
    r"|\bGitHub\S* (?:\w+ ){0,4}(?:schedules?|scheduled|cron)\b"
    r"|\b(?:schedules?|scheduled|cron) (?:\w+ ){0,2}GitHub\b"
    r"|(?<!outside )\b(?:GitHub\S*|Actions|workflow) (?:\w+ ){0,6}"
    r"(?:timer|every 30 minutes|every half hour|30-minute)",
    re.IGNORECASE,
)
# What a runbook would say if GitHub still held a secret for the sync or still ran it:
# the two repo secrets that were never anything else, the commands that set a secret or
# start a workflow, and the words for them. "There is no fallback" is not on the list.
REPO_SECRET_WORDING = (
    "SYNC_ROLE_ARN",
    "HEARTBEAT_URL",
    "gh secret",
    "gh workflow",
    "gh run",
    "repo secret",
    "Actions secret",
    "Actions tab",
    "sync workflow",
    "the fallback",
    "a fallback",
    "fallback workflow",
    "until the clean-up",
)

# The words that show a sentence about a schedule on GitHub is about the past.
BEFORE_THE_CUTOVER = ("first ran", "ran it first")


def _is_about_the_past(sentence: str) -> bool:
    """True when a sentence that puts a schedule on GitHub says it is over.

    "Since the cutover" alone is not enough: the sentence must also say the schedule is
    gone, or that nothing is scheduled.
    """
    lowered = sentence.lower()
    if any(marker in lowered for marker in BEFORE_THE_CUTOVER):
        return True
    return "since the cutover" in lowered and ("gone" in lowered or "nothing" in lowered)


def _mermaid_nodes(text: str) -> dict[str, tuple[str, bool]]:
    """Node id -> (label, True when the node carries the class for phase 4's extras).

    That class, `extra`, must draw a dashed line, and no other class may.
    """
    block = re.search(r"```mermaid\n(.*?)```", text, re.DOTALL)
    assert block, "no mermaid diagram"
    dashed = re.findall(r"^\s*classDef (\w+) .*stroke-dasharray", block.group(1), re.MULTILINE)
    assert dashed == ["extra"], dashed
    nodes = re.findall(r'^\s*(\w+)\[\(?"([^"]*)"\)?\](:::\w+)?', block.group(1), re.MULTILINE)
    return {node_id: (label, css == ":::extra") for node_id, label, css in nodes}


# A Mermaid ER relationship, e.g. `fct_plays }o--|| dim_track : track_id`.
# `..` in place of `--` draws a non-identifying one.
_ER_JOIN = re.compile(r"^\s*\w+ [|}][o|](--|\.\.)[o|][|{] \w+ : ")


def _er_diagram(text: str) -> str:
    """Body of the one Mermaid erDiagram in `text`."""
    blocks = re.findall(r"```mermaid\nerDiagram\n(.*?)```", text, re.DOTALL)
    assert len(blocks) == 1, f"expected one mermaid erDiagram, found {len(blocks)}"
    return blocks[0]


def _er_joins(text: str) -> list[str]:
    """Relationship lines of the one Mermaid erDiagram in `text`, sorted, duplicates kept."""
    return sorted(line.strip() for line in _er_diagram(text).splitlines() if _ER_JOIN.match(line))


def _tracked_texts() -> list[tuple[str, str]]:
    """(name, lowercased text) of every file git tracks, except this test file."""
    listed = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert len(listed) > 20
    this_file = Path(__file__).resolve()
    texts = []
    for name in listed:
        path = ROOT / name
        if path.resolve() == this_file or not path.is_file():
            continue
        texts.append((name, path.read_text(encoding="utf-8", errors="ignore").lower()))
    return texts


def _non_adr_docs() -> list[Path]:
    """Every doc that describes the current plan. The ADRs are left out: they record old plans."""
    paths = [
        ROOT / "README.md",
        ROOT / "CLAUDE.md",
        ROOT / "dashboard" / "README.md",
        ROOT / "docs" / "architecture.excalidraw",
        *sorted((ROOT / "docs").rglob("*.md")),
    ]
    checked = [path for path in paths if "adr" not in path.parts]
    assert len(checked) > 8
    return checked


def test_phase_1_is_built_on_the_api_and_leaves_the_export_out():
    spec = _read(PHASE_1)
    goal = next(line for line in spec.splitlines() if line.startswith("**Goal:**"))
    assert "from the Spotify Web API alone" in goal
    assert "whether or not my laptop is on" in goal
    assert "into the private S3 raw zone" in goal
    assert "export" not in goal.lower()

    # Phase 1 lands the API's responses and builds no table from them (ADR 0019).
    scope = _section(spec, "## Scope")
    assert "lands each API response in the S3 raw zone" in _table_row(scope, "3")[2]
    assert "`raw." not in scope
    assert "export" not in scope.lower()

    # The export is phase 3's since ADR 0020, after the warehouse and dbt in phase 2.
    out_of_scope = _section(spec, "## Out of scope").splitlines()
    assert any(line.startswith("- The export") and "phase 3" in line for line in out_of_scope)
    assert any(line.startswith("- DuckDB, dbt and `make load` (phase 2).") for line in out_of_scope)


def test_phase_1_done_when_needs_no_warehouse_and_no_dashboard():
    done_when = _section(_read(PHASE_1), "## Done when")
    assert "2022" not in done_when
    assert "export" not in done_when.lower()
    for later in ("make all", "dashboard", "model"):
        assert later not in done_when, later
    assert "has run for a week without me touching it" in done_when
    assert "the clean-up has removed the fallback workflow and its secrets" in done_when


def test_phase_3_holds_the_export_backfill_and_phase_4_june_2022():
    # Phase 3 loads the export beside the API plays and unions the two, with the export
    # winning (ADR 0020).
    scope = _section(_read(PHASE_3), "## Scope")
    assert "`raw.plays_export`" in _table_row(scope, "5")[2]
    union = _table_row(scope, "6")[2]
    assert "the export and the API unioned" in union
    assert "the export wins where they overlap" in union
    assert "June 2022" not in _section(_read(PHASE_3), "## Done when")

    # Phase 2 loads the API alone: it builds no export table and unions nothing.
    phase_2_scope = _section(_read(PHASE_2), "## Scope")
    for table in ("`raw.plays_api`", "`raw.playlists_api`"):
        assert table in _table_row(phase_2_scope, "2")[2], table
    for later in ("`raw.plays_export`", "union", "June 2022"):
        assert later not in phase_2_scope, later

    # The dashboard shows June 2022 once it is built, in phase 4.
    assert "June 2022" in _section(_read(PHASE_4), "## Done when")


def test_phase_1_sync_runs_in_the_cloud_and_the_rest_stays_local():
    spec = _read(PHASE_1)
    scope = _section(spec, "## Scope")
    cloud = _table_row(scope, "2")
    assert "Terraform" in cloud[2]
    assert "aws-setup.md" in cloud[2]
    sync = _table_row(scope, "3")
    assert sync[1] == "Sync"
    # What runs the sync is in the cloud and is not GitHub (ADR 0016).
    assert "EventBridge Scheduler starts a Lambda function" in sync[2]
    assert "GitHub" not in sync[2]
    assert "S3" in sync[2]
    assert "logs say nothing about plays" in sync[2]
    assert "MotherDuck" in _section(spec, "## Out of scope")

    # Phase 4's extras keep the rest of the cloud work. Phase 3 creates no bucket: it
    # uploads the export to the one phase 1 made. Phase 2 has no cloud work at all.
    phase_4_scope = _section(_read(PHASE_4), "## Scope")
    assert "MotherDuck" in _table_row(phase_4_scope, "3")[2]
    assert "Dagster" in _table_row(phase_4_scope, "4")[2]
    for spec in (PHASE_2, PHASE_3):
        scope = _section(_read(spec), "## Scope")
        assert "S3 raw zone created" not in scope, spec
        assert "MotherDuck" not in scope, spec
    assert "Terraform" not in _section(_read(PHASE_2), "## Scope")

    architecture = _read("docs/architecture.md")
    assert "S3" in _table_row(architecture, "Raw zone")[1]
    assert "EventBridge Scheduler" in _table_row(architecture, "Scheduling")[1]
    assert "ADR 0005" in _read("CLAUDE.md")


def test_no_doc_still_runs_the_sync_on_the_laptop():
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8").lower()
        for stale in ("launchd", "laptop sync", "sync on my laptop"):
            assert stale not in text, f"{path.name}: {stale}"


def test_docs_agree_on_which_source_belongs_to_which_phase():
    roadmap = _read(PHASES_INDEX)
    phase_1_scope = _table_row(roadmap, "1. Scheduled sync")[1]
    assert "API" in phase_1_scope
    assert "export" not in phase_1_scope.lower()
    # Phase 2 loads the API alone, and phase 3 adds the export (ADR 0020).
    phase_2_scope = _table_row(roadmap, "2. DuckDB and dbt")[1]
    assert "`make load` (API)" in phase_2_scope
    assert "export" not in phase_2_scope.lower()
    phase_3_scope = _table_row(roadmap, "3. Export backfill")[1]
    assert "lifetime export" in phase_3_scope
    assert "S3 raw zone" in phase_3_scope
    assert "loaded and unioned with the API plays" in phase_3_scope

    assert "**Phase 1 is the scheduled sync**" in _read("CLAUDE.md")

    architecture = _read("docs/architecture.md")
    sources_row = _table_row(architecture, "Sources")
    assert sources_row[1] == "API"
    assert sources_row[2] == "API, then the export and Spotify track lookups (phase 3)"
    assert _table_row(architecture, "History covered")[2] == (
        "From the first sync, then the account lifetime (phase 3)"
    )

    # The API's models are built in phase 2, and only the export's two raw tables wait for
    # phase 3, each at the step its spec gives.
    model = _read("docs/data-model.md")
    models = _section(model, "## Phase 2 and 3 models")
    built = {
        cells[0]: cells[2]
        for cells in (
            [cell.strip() for cell in line.strip().strip("|").split("|")]
            for line in models.splitlines()
            if line.startswith("| `")
        )
    }
    assert built["`raw.plays_api`"] == built["`raw.playlists_api`"] == "Phase 2, step 2"
    assert built["`stg_plays`"] == "Phase 2, step 3"
    assert built["`fct_plays`"] == built["`dim_date`"] == "Phase 2, step 4"
    assert built["`raw.plays_export`"] == "Phase 3, step 5"
    assert built["`raw.tracks`"] == "Phase 3, step 7"
    in_phase_3 = {name for name, step in built.items() if step.startswith("Phase 3, step ")}
    assert in_phase_3 == {"`raw.plays_export`", "`raw.tracks`"}
    assert all(step.startswith(("Phase 2, step ", "Phase 3, step ")) for step in built.values())
    # The union and the lookups are phase 3's steps 6 and 7, before the marts' rebuild.
    assert "From phase 3, step 6, `stg_plays` unions the two sources" in models
    assert "The track lookups in phase 3, step 7, give them their ISRC" in models
    assert "## Target star schema (phases 2 and 3, with phase 4's `dim_artist` snapshot)" in (
        model.splitlines()
    )

    sources = _read("docs/data-sources.md")
    headings = [line for line in sources.splitlines() if line.startswith("## ")]
    api_heading = next(line for line in headings if "Web API" in line)
    export_heading = next(line for line in headings if "export" in line)
    assert "phase 1" in api_heading
    assert "phase 3" in export_heading
    assert "| | API (phase 1) | Export (phase 3) |" in sources.splitlines()
    # Spotify can take up to 30 days to deliver it, which is why it waits (ADR 0020).
    assert _table_row(sources, "Arrives")[2] == "Up to 30 days after asking"


def test_no_doc_still_carries_the_export_first_wording():
    # Phrases the export-first plan used. The ADRs are left out: they describe the old plan.
    # "Fake export" was one of them until ADR 0019: phase 2 builds its uploader on one.
    stale = [
        r"from the (Spotify )?export alone",
        r"export only",
        r"recently played \(phase 2\)",
        r"phase 2 sync",
        r"hourly sync \(phase 2\)",
        r"API sync in phase 2",
    ]
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        for pattern in stale:
            assert not re.search(pattern, text, re.IGNORECASE), f"{path.name}: {pattern}"


def test_diagrams_name_the_phase_of_each_box_and_dash_only_phase_4s_extras():
    # Each box that phase 1 doesn't build names the phase that does, as "(P<n>)". Phase
    # 1's boxes name none, and the orchestration note names each phase it spans. Only
    # phase 4's extras are dashed: genres and weather, MotherDuck and the public site.
    # Since ADR 0020, `make load`, the warehouse and dbt are phase 2's, and the export,
    # its uploader and the track lookups phase 3's. `make load` names both: it loads the
    # API from phase 2 and the export from phase 3.
    phases = {
        "API": (),
        "SYNC": (),
        "RAW": (),
        "EXP": ("3",),
        "UPLOAD": ("3",),
        "ENRJ": ("3", "4"),
        "LOAD": ("2", "3"),
        "R": ("2",),
        "S": ("2",),
        "M": ("2",),
        "DASH": ("4",),
        "ENR": ("4",),
        "MD": ("4",),
        "PUB": ("4",),
        "ORCH": ("1", "2", "4"),
    }
    extras = {"ENR", "MD", "PUB"}
    legend = (
        "Each box names the phase that builds it, and a box with no phase is phase 1's. "
        "Dashed boxes are phase 4's extras."
    )
    drawn = {}
    for path in ("README.md", "docs/architecture.md"):
        text = _read(path)
        nodes = _mermaid_nodes(text)
        assert sorted(nodes) == sorted(phases), path
        for node, (label, dashed) in nodes.items():
            assert tuple(re.findall(r"\(P(\d)\)", label)) == phases[node], f"{path}: {node}"
            assert dashed == (node in extras), f"{path}: {node}"
        # The uploader writes the export to S3. Nothing loads it from the laptop.
        block = re.search(r"```mermaid\n(.*?)```", text, re.DOTALL).group(1)
        assert "EXP --> UPLOAD" in block and "UPLOAD --> RAW" in block, path
        assert "RAW --> LOAD --> R" in block, path
        assert "load_export" not in block, path
        assert legend in text, path
        drawn[path] = nodes
    # Both draw the same boxes with the same words.
    assert drawn["README.md"] == drawn["docs/architecture.md"]

    # The editable diagram can't add boxes, so it says the same with labels and styles.
    elements = json.loads(_read("docs/architecture.excalidraw"))["elements"]
    by_id = {element["id"]: element for element in elements}
    texts = [element for element in elements if element["type"] == "text"]
    assert (
        "Each box names the phase that builds it, or none for phase 1. "
        "Dashed boxes are phase 4's extras."
    ) in [element["text"] for element in texts]
    expected = {
        "Spotify Web API\n": "solid",
        "sync_recently_played.py\n": "solid",
        "Raw zone\n": "solid",
        "Spotify export (P3)\n": "solid",
        "Export uploader (P3)\n": "solid",
        "make enrich\ntrack lookups (P3),\ngenres + weather (P4)": "solid",
        "raw (P2)\n": "solid",
        "staging (P2)\n": "solid",
        "marts (P2)\n": "solid",
        "Evidence dashboard (P4)\n": "solid",
        "MusicBrainz + Open-Meteo\ngenres, weather (P4)": "dashed",
    }
    style_of_box: dict[str, str] = {}
    for label, style in expected.items():
        (text,) = [element for element in texts if element["text"].startswith(label)]
        box = by_id[text["containerId"]]
        assert box["strokeStyle"] == style, label
        style_of_box[box["id"]] = style
    assert not any("load_export" in element["text"] for element in texts)
    # The warehouse's own label names its phase too: DuckDB in phase 2, MotherDuck in 4.
    assert "DuckDB (P2) → MotherDuck (P4)" in [element["text"] for element in texts]

    # Every arrow is drawn the same way as the box it leaves, and nothing else is dashed:
    # not the frames that group the boxes either.
    arrows = [element for element in elements if element["type"] == "arrow"]
    assert len(arrows) == 10
    for arrow in arrows:
        assert arrow["strokeStyle"] == style_of_box[arrow["startBinding"]["elementId"]]
    dashed = {element["id"] for element in elements if element["strokeStyle"] == "dashed"}
    extra = next(box for box, style in style_of_box.items() if style == "dashed")
    leaving = {arrow["id"] for arrow in arrows if arrow["startBinding"]["elementId"] == extra}
    assert dashed == {extra} | leaving


def test_readme_draws_the_same_joins_as_the_data_model_doc():
    readme = _read("README.md")
    section = _section(readme, "## Data model")
    joins = _er_joins(section)
    assert joins
    assert joins == _er_joins(_read("docs/data-model.md"))
    # Columns live in one place: the README draws the tables and their joins only.
    lines = [line for line in _er_diagram(section).splitlines() if line.strip()]
    assert all(_ER_JOIN.match(line) for line in lines), "the README diagram has more than joins"
    assert "(docs/data-model.md)" in section
    # The dashed-export check reads the first Mermaid block, so the flowchart stays first.
    assert re.search(r"```mermaid\n(\w+)", readme).group(1) == "flowchart"


def test_adr_0004_records_the_decision_and_adr_0003_points_to_it():
    adr = _read("docs/adr/0004-api-first-mvp.md")
    assert "**Status:** accepted" in adr
    decision = _section(adr, "## Decision")
    assert "API" in decision
    assert "phase 2" in decision
    assert _section(adr, "## Alternatives considered").strip()
    assert _section(adr, "## Consequences").strip()

    adr_0003 = _read("docs/adr/0003-full-refresh-export-loader.md")
    note = next(line for line in adr_0003.splitlines() if line.startswith("- **Note:**"))
    assert "0004-api-first-mvp.md" in note
    assert "moved from phase 1 to phase 2" in note

    assert "](0004-api-first-mvp.md)" in _read(ADR_INDEX)


def test_adr_0005_records_the_cloud_sync_and_its_guardrails():
    adr = _read("docs/adr/0005-cloud-sync-in-phase-1.md")
    assert "**Status:** accepted" in adr
    # AWS budgets alert. They do not cap spend, and the ADR must say so.
    assert "no spending cap" in _section(adr, "## Context")

    decision = _section(adr, "## Decision")
    assert "GitHub Actions" in decision
    assert "S3" in decision
    assert "stay local" in decision

    guardrails = _section(adr, "## Guardrails")
    for phrase in (
        "OIDC",
        "`s3:PutObject`",
        "`main` branch",
        "read-only",
        "delete permission",
        "blocks all public access",
        "logs on a public repo are public",
        "monthly AWS budget",
        "budget action",
        "dry runs first",
    ):
        assert phrase in guardrails, phrase

    assert _section(adr, "## Alternatives considered").strip()
    assert _section(adr, "## Consequences").strip()

    adr_0004 = _read("docs/adr/0004-api-first-mvp.md").splitlines()
    changed_by = next(line for line in adr_0004 if line.startswith("- **Changed by:**"))
    assert "0005-cloud-sync-in-phase-1.md" in changed_by

    key_decisions = _read(ADR_INDEX)
    assert "](0005-cloud-sync-in-phase-1.md)" in key_decisions


def test_adr_0006_records_that_the_sync_keeps_no_cursor_and_the_docs_agree():
    adr = _read("docs/adr/0006-sync-keeps-no-cursor.md")
    assert "**Status:** accepted" in adr
    # The reason is the workflow's write-only role, so the ADR must point at it.
    assert "0005-cloud-sync-in-phase-1.md" in _section(adr, "## Context")

    decision = _section(adr, "## Decision")
    assert "keeps no cursor" in decision
    assert "last 50 plays" in decision
    assert "as delivered" in decision
    assert "never reads, compares or overwrites" in decision

    assert "`s3:GetObject`" in _section(adr, "## Alternatives considered")
    consequences = _section(adr, "## Consequences")
    assert "`played_at` plus the track ID" in consequences
    # The size was measured on the first real run. The gzip choice it left open is made.
    assert "about 100 KB for 50 plays" in consequences
    assert "about 0.9 GB a year" in consequences
    assert "decided when the S3 upload is built" not in consequences
    assert "uploaded as delivered, without gzip ([ADR 0012](" in consequences

    # Each doc says the same thing in its own words, next to its link to the ADR.
    key_decisions = _read(ADR_INDEX)
    assert (
        "[0006](0006-sync-keeps-no-cursor.md): the sync keeps no cursor. "
        "Every run saves the last 50 plays"
    ) in key_decisions
    assert (
        "It keeps no cursor: every run saves the last 50 plays, and the repeats are removed "
        "downstream ([ADR 0006](adr/0006-sync-keeps-no-cursor.md))"
    ) in _read("docs/architecture.md")

    # No doc may still treat the cursor as undecided. Phase 1 says so where its open
    # questions were. Phase 2's question built on it, where the repeats are removed, is
    # answered by ADR 0021, so phases 2 and 3 ask nothing about the cursor.
    decided = "The sync keeps no cursor ([ADR 0006](../adr/0006-sync-keeps-no-cursor.md))"
    questions = _section(_read(PHASE_1), "## Open questions")
    assert "Does the sync need a cursor" not in questions
    assert decided in questions
    for spec in (PHASE_2, PHASE_3):
        assert "cursor" not in _section(_read(spec), "## Open questions"), spec
    # Other things may be open in the architecture doc. The cursor may not be.
    about_the_cursor = [
        line.lower()
        for line in _read("docs/architecture.md").splitlines()
        if "cursor" in line.lower()
    ]
    assert about_the_cursor
    assert not any("open question" in line for line in about_the_cursor)


def test_adr_0008_records_that_the_sync_fetches_playlist_details_and_the_docs_agree():
    link = "adr/0008-sync-fetches-playlist-details.md"
    adr = _read(f"docs/{link}")
    assert "**Status:** accepted" in adr
    # Why the sync and not a later step: the workflow's role can't read the bucket.
    assert "0005-cloud-sync-in-phase-1.md" in _section(adr, "## Context")

    decision = _section(adr, "## Decision")
    assert "After the plays file is saved" in decision
    assert "spotify_api/playlists/dt=<fetch date>/<fetch time>_<playlist id>.json" in decision
    assert "A playlist with a bad answer is skipped, and the rest are still asked" in decision
    assert "so does two minutes spent on them" in decision
    assert "The run still exits 0." in decision
    assert "leaves out the track list" in decision
    assert "A 403 or 404 means this app can't read that playlist." in decision
    assert "`playlist-read-private` and `playlist-read-collaborative`" in decision
    # It breaks a rule the phase 2 plan set, and has to say so.
    assert "This overrides the phase 2 plan's rule for playlists only." in decision
    assert "0006-sync-keeps-no-cursor.md" in decision
    assert "A separate command on my laptop" in _section(adr, "## Alternatives considered")
    consequences = _section(adr, "## Consequences")
    assert "`make auth` has to be run again once" in consequences
    # The fake generator caught up, so the ADR must not still say it hasn't.
    assert "The fake data generator writes playlist files in the same layout" in consequences
    assert "one is never readable, one is renamed part-way and one is private" in consequences
    assert "doesn't write playlist files yet" not in adr

    # Each doc says the same thing in its own words, next to its link to the ADR.
    assert (
        "[0008](0008-sync-fetches-playlist-details.md): the sync also saves the "
        "details of each playlist the plays were started from. A failed lookup never fails "
        "the run."
    ) in _read(ADR_INDEX)
    assert (
        "Once the plays are saved, the same run saves the details of each playlist they were "
        f"started from, and a failed lookup never fails the run ([ADR 0008]({link}))"
    ) in _read("docs/architecture.md")

    sources = _section(
        _read("docs/data-sources.md"), "## Spotify Web API: playlist details (phase 1)"
    )
    assert f"after the plays are saved ([ADR 0008]({link}))" in sources
    assert "`GET /v1/playlists/{id}`" in sources
    assert "leaves out the track list" in sources
    assert "`playlist-read-private` and `playlist-read-collaborative`" in sources
    assert "A playlist made by Spotify answers 404." in sources
    assert "`make fake` writes playlist answers with these same fields" in sources

    # The rule the ADR overrides was the old phase 2 plan's. Since ADR 0019 it is phase 3's,
    # which builds the first lookups (ADR 0020 kept them there, with the export), and it
    # still names the one exception beside it. Phase 4's lookups follow the same rules and
    # don't repeat them, and phase 2 has no lookups.
    (separate,) = (
        line
        for line in _read(PHASE_3).splitlines()
        if line.startswith("- **Separate from the sync.**")
    )
    assert "never part of the sync" in separate
    assert "The one exception is playlist details" in separate
    assert f"([ADR 0008](../{link}))" in separate
    for spec in (PHASE_2, PHASE_4):
        assert "- **Separate from the sync.**" not in _read(spec), spec
    assert "under the same rules" in _section(_read(PHASE_4), "## How the extras work")
    for spec in (PHASE_2, PHASE_3, PHASE_4):
        assert "playlist names" not in _section(_read(spec), "## Open questions"), spec
    assert f"([ADR 0008](../{link}))" in _read(PHASE_1)

    runbook = _read("docs/runbooks/spotify-api-setup.md")
    assert (
        "three permissions, all read-only: `user-read-recently-played`, "
        "`playlist-read-private` and `playlist-read-collaborative`"
    ) in runbook
    assert "run `make auth` again" in runbook


def test_adr_0009_reaches_artists_only_through_bridges_and_the_data_model_agrees():
    link = "adr/0009-artists-only-through-bridges.md"
    adr = _read(f"docs/{link}")
    assert "**Status:** accepted" in adr
    decision = _section(adr, "## Decision")
    assert "`bridge_track_artist`" in decision
    assert "`bridge_album_artist`" in decision
    assert "Position 0 is the primary artist." in decision
    assert "exactly one position-0 row" in decision
    assert _section(adr, "## Alternatives considered").strip()
    assert _section(adr, "## Consequences").strip()

    model = _read("docs/data-model.md")
    erd = re.search(r"```mermaid\n(.*?)```", model, re.DOTALL).group(1)
    assert "primary_artist_id" not in erd
    for entity in ("bridge_track_artist", "bridge_album_artist"):
        body = re.search(rf"{entity} \{{(.*?)\}}", erd, re.DOTALL).group(1)
        assert "int artist_position" in body, entity
    assert "date date_nz FK" in re.search(r"fct_plays \{(.*?)\}", erd, re.DOTALL).group(1)
    assert "fct_plays }o--|| dim_date : date_nz" in erd
    assert "dim_album ||--o{ bridge_album_artist : album_id" in erd
    assert "dim_artist ||--o{ bridge_album_artist : artist_id" in erd
    assert f"([ADR 0009]({link}))" in model
    assert "with no local-time timestamp columns" in _section(model, "## Conventions")

    key_decisions = _read(ADR_INDEX)
    assert "[0008](0008-sync-fetches-playlist-details.md)" in key_decisions
    assert "[0009](0009-artists-only-through-bridges.md)" in key_decisions

    adr_0007 = _read("docs/adr/0007-album-as-its-own-dimension.md").splitlines()
    changed_by = next(line for line in adr_0007 if line.startswith("- **Changed by:**"))
    assert "0009-artists-only-through-bridges.md" in changed_by


def test_adr_0012_records_how_the_sync_uploads_and_the_docs_agree():
    name = "0012-uploads-are-as-delivered-and-write-once.md"
    adr = _read(f"docs/adr/{name}")
    assert "**Status:** accepted" in adr
    # It answers what two earlier ADRs left open, inside the limits of a third.
    context = _section(adr, "## Context")
    for earlier in ("0005-cloud-sync-in-phase-1.md", "0006-sync-keeps-no-cursor.md", "0008-"):
        assert earlier in context

    decision = _section(adr, "## Decision")
    assert "no gzip" in decision
    assert "one object per plays response and per playlist answer" in decision
    assert "`If-None-Match: *`" in decision
    assert "`SYNC_TARGET=s3`" in decision
    assert "three attempts in all" in decision
    assert "never prints AWS's message" in decision
    alternatives = _section(adr, "## Alternatives considered")
    for rejected in ("Gzip each file", "AWS CLI step", "`RAW_BUCKET` is set", "S3 only"):
        assert rejected in alternatives

    # The two ADRs that deferred to this one now point at it.
    for deferred in ("0006-sync-keeps-no-cursor.md", "0008-sync-fetches-playlist-details.md"):
        consequences = _section(_read(f"docs/adr/{deferred}"), "## Consequences")
        assert f"([ADR 0012]({name}))" in consequences
        assert "when the S3 upload is built" not in consequences

    assert f"[0012]({name}): the sync uploads each response to S3 as delivered" in (
        _read(ADR_INDEX)
    )
    assert f"([ADR 0012](adr/{name}))" in _read("docs/architecture.md")
    assert f"([ADR 0012](../adr/{name}))" in _read(PHASE_1)
    assert f"([ADR 0012](../adr/{name}))" in _read("docs/runbooks/aws-setup.md")

    # The switch is in the env template, empty, so a laptop never uploads by accident.
    assert re.search(r"^SYNC_TARGET=$", _read(".env.example"), re.MULTILINE)
    # And the code reads the settings the docs name.
    sync = _read("ingestion/api/sync_recently_played.py")
    for setting in ('"SYNC_TARGET"', '"RAW_BUCKET"', '"AWS_REGION"'):
        assert setting in sync


def test_no_doc_still_names_a_dropped_artist_or_local_time_column():
    # Dropped by the 2026-11-30 data model review. The ADRs keep them as history.
    # `primary_artist_id` may still be named to say it's gone; the diagram check is above.
    dropped = (
        "artist_names",
        "played_at_nz",
        "started_at_nz",
        "`*_nz` columns",
    )
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        for column in dropped:
            assert column not in text, f"{path.relative_to(ROOT)} still names {column}"


def test_the_docs_and_the_code_name_the_same_spotify_scopes():
    from ingestion.api.auth import SCOPE

    runbook = _read("docs/runbooks/spotify-api-setup.md")
    sources = _read("docs/data-sources.md")
    for scope in SCOPE.split():
        assert f"`{scope}`" in runbook
        assert f"`{scope}`" in sources
    assert len(SCOPE.split()) == 3


def test_runbooks_and_env_template_cover_the_aws_setup():
    runbook = _read("docs/runbooks/aws-setup.md")
    for phrase in (
        "MFA",
        "IAM Identity Center",
        "`s3:PutObject`",
        "`terraform plan`",
        "US$5",
        "dry run",
        # The alert inbox lives in a gitignored tfvars file, and the plan is read before apply.
        "`terraform.tfvars` is gitignored",
        "infra/terraform.tfvars.example",
        "then `terraform apply` from `main`",
        # The bucket: how it is named, what is kept, and how to read the name back.
        "one S3 bucket in the account regional namespace",
        "which only this account can create buckets in",
        "SSE-C uploads blocked",
        "Old versions are kept for good",
        "`terraform output -raw raw_bucket_name`",
        # The workflow's role had its own pull request. The row stays as the record of
        # what that pull request added, and says the clean-up removed it.
        "| 3a | the GitHub OIDC provider and one IAM role for the workflow that ran the sync "
        "first. Both are gone: the clean-up removed them with the workflow "
        f"([ADR 0016](../adr/{ADR_0016})) |",
        "| 3b | the budget action",
        # What the role that uploads may do, said once, in the function's section.
        "`If-None-Match: *`",
        # GitHub Actions runs CI only, and one rule about workflows still stands.
        "Never add a workflow that runs on `pull_request_target`",
    ):
        assert phrase in runbook, phrase
    # The workflow's role is gone, and so is everything that said how to use it: its
    # section, the subject GitHub's token carried, and the output that held its ARN.
    for gone in (
        "About the workflow's role",
        "repo:Eldon-NCYG",
        "refs/heads/main",
        "actions/oidc/customization/sub",
        "sync_role_arn",
        "Don't give the sync job an `environment`",
    ):
        assert gone not in runbook, gone
    # The budget action: what it attaches, what it can't promise, and how to lift it.
    # Looked for inside its own section, so the section can't be emptied.
    _, found, rest = runbook.partition("About the budget action (PR 3b):")
    assert found
    budget_action = rest.partition("\nAbout the read-only role (PR 4):")[0]
    assert budget_action != rest, "the budget action section should end at the read-only role's"
    for phrase in (
        # Three roles since the laptop's upload role joined the sync's two (ADR 0028).
        "attaches the policy `backtrack-sync-stop` to three roles: the sync function's, "
        "the schedule's and the laptop's upload role",
        "through the role `backtrack-budget-action`",
        "billing data that can be up to a day old",
        "the budget counts every charge in the account",
        "Terraform never attaches the policy itself",
        "find the action under Action history and reverse it",
        "That isn't in the user guide and hasn't been seen here, so don't count on it either way",
        "look at the role's attached policies in IAM",
        "it has not been seen firing",
    ):
        assert phrase in budget_action, phrase
    # The laptop's read-only role: what it can do, how the profile is set up, and what the
    # design doesn't protect against. Looked for inside its own section.
    _, found, rest = runbook.partition("About the read-only role (PR 4):")
    assert found
    read_role = rest.partition("\nOnce, before the first plan")[0]
    assert read_role != rest, "the read-only role section should end before the tfvars step"
    for phrase in (
        "List this bucket and read its objects. It can't write, overwrite or delete",
        "Any session of the role `aws login` signs in to, `AccountFullAccessRole`",
        'aws configure set role_arn "$(terraform -chdir=infra output -raw read_role_arn)" '
        "--profile backtrack-read",
        "aws configure set source_profile backtrack-admin --profile backtrack-read",
        "aws configure set region ap-southeast-2 --profile backtrack-read",
        "Never `aws login --profile backtrack-read`",
        "guards against mistakes, not a stolen session",
    ):
        assert phrase in read_role, phrase
    assert "| 4 | one read-only IAM role for the laptop, `backtrack-read`" in runbook
    assert "`backtrack-read` permission set" not in runbook
    assert "one sign-in, and a read-only role reached through it" in _read(
        "docs/adr/0005-cloud-sync-in-phase-1.md"
    )
    # The env template sends the reader to the one real sign-in.
    env_text = _read(".env.example")
    assert "aws login --profile backtrack-admin" in env_text
    assert "aws login --profile <AWS_PROFILE below>" not in env_text
    assert "Never run aws login with this profile" in env_text
    # No access log is a choice, so the spec owns up to it.
    spec = _read(PHASE_1)
    assert "**One sign-in on the laptop.**" in spec
    assert "**No access log.**" in spec
    # Neither the spec nor the ADR promises the block lasts until I lift it by hand, and
    # the spec owns up to the action being untested.
    assert "it has not been seen firing" in spec
    for path in (PHASE_1, "docs/adr/0005-cloud-sync-in-phase-1.md"):
        assert "until I lift it" not in _read(path), path
    assert "possibly by AWS when the next month's budget starts" in _read(
        "docs/adr/0005-cloud-sync-in-phase-1.md"
    )

    assert "GitHub Actions secrets" not in _read("docs/runbooks/spotify-api-setup.md")

    env = _read(".env.example")
    phase_1, marker, _ = env.partition("# Phase 3")
    assert marker, "no '# Phase 3' section"
    assert re.search(r"^AWS_PROFILE=", phase_1, re.MULTILINE)
    assert re.search(r"^RAW_BUCKET=$", phase_1, re.MULTILINE)
    # Sign-in is short-lived. A long-lived key must never have a slot in the template.
    assert "AWS_ACCESS_KEY_ID" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env


def test_aws_runbook_says_how_to_deploy_the_sync_function_and_fill_its_parameters():
    from ingestion.api.lambda_handler import PARAMETERS

    runbook = _read("docs/runbooks/aws-setup.md")
    # The function has its own pull request, after the others, and the count in words is
    # the number of rows. Row 5 stays as the record of what that pull request added: the
    # schedule came in the next one.
    # Row 7 is phase 3's: the laptop's upload role for the export (ADR 0028).
    rows = re.findall(r"^\| (\d[ab]?) \|", runbook, re.MULTILINE)
    assert rows == ["1", "2", "3a", "3b", "4", "5", "6", "7"]
    assert "| 5 | the sync's Lambda function, `backtrack-sync`, started by hand only" in runbook
    assert "| 7 | one upload-only IAM role for the laptop, `backtrack-upload`" in runbook
    assert (
        "It is built in eight pull requests, cost guardrails first, so the alerts exist "
        "before anything that can spend does. The first seven are phase 1's, and the eighth "
        "is phase 3's:"
    ) in runbook
    for stale in ("seven pull requests", "six pull requests", "five pull requests"):
        assert stale not in runbook, stale

    # The function's code is a zip that `apply` uploads, so it is built before the plan,
    # and again on `main` before the apply.
    _, found, rest = runbook.partition("For each pull request, from `infra/`:")
    assert found
    steps = rest.partition("\nAfter PR 4,")[0]
    assert steps != rest, "the steps should end before the line about PR 4"
    assert "`make package`" in steps
    assert steps.index("`make package`") < steps.index("`terraform plan`")
    assert "`apply` uploads whatever that file holds" in steps
    assert "Run it again on `main` after the merge" in steps
    assert "After PR 5, do the first runs and put the four values in" in runbook

    # The function's own section. It comes after the read-only role's, so the budget
    # action's section still ends where the test above says it does.
    heading = "About the sync function (PR 5):"
    assert heading in runbook
    assert runbook.index("About the read-only role (PR 4):") < runbook.index(heading)
    rest = runbook.partition(heading)[2]
    function = rest.partition("\nAbout the schedule and alarm (PR 6):")[0]
    assert function != rest, "the sync function section should end at the schedule's"

    def bullet(lead: str) -> str:
        return _bullet(function, lead)

    # What the pull request creates.
    for phrase in (
        "A Lambda function, `backtrack-sync`",
        "Python 3.12 on arm64 with 256 MB of memory",
        "stops after 15 minutes and is never retried",
        # No cap on copies yet: the account's limit rules one out (ADR 0016).
        "Nothing caps how many copies run at once yet",
        "`build/sync.zip`, built by `make package` and uploaded by `terraform apply`",
        "`backtrack-sync-function`",
        "write its own logs and read its own four parameters",
        "`/aws/lambda/backtrack-sync`, kept 30 days",
        "four Parameter Store `SecureString` parameters",
        "write-only placeholder",
        "so no real value ever reaches the state file",
    ):
        assert phrase in function, phrase
    # What starts it changed in the next pull request, and nothing else does: the
    # workflow is gone. "Past the hour", so the ban on the old cadence's wording holds.
    # The clock and the quiet hours are ADR 0018's.
    starts = bullet("What starts it.")
    for phrase in (
        f"From PR 6, EventBridge Scheduler starts it at :17 and :47 past the hour {RUN_CLOCK}.",
        "Nothing else starts the sync by itself: the workflow that ran it first is gone.",
    ):
        assert phrase in starts, phrase
    assert "fallback" not in starts
    # It runs the same sync as `make sync`, and its role's rule on uploads is said here
    # in full, now that the workflow's role is not there to point at.
    assert "that runs the same sync as `make sync`" in bullet("What it is.")
    role = bullet("Its role")
    for phrase in (
        "It can add a file under `raw/` (`s3:PutObject`), and only when the upload sends "
        'the `If-None-Match: *` header, which means "only if this name is free".',
        "An upload without the header is refused (AccessDenied), and so is one whose name "
        "is taken (412 Precondition Failed).",
        "It can't read, list, overwrite or delete an object.",
        "The budget action stops this role too.",
    ):
        assert phrase in role, phrase
    assert "the workflow's role" not in function
    assert "still runs too" not in runbook
    assert "Nothing runs it on a schedule yet" not in runbook
    # The parameters are the ones the handler reads, so the two can't drift.
    assert len(PARAMETERS) == 4
    for leaf in PARAMETERS:
        assert f"`/backtrack/sync/{leaf}`" in bullet("Its secrets"), leaf

    # The first runs, in the order they happen: one that must fail, the values, one that
    # must succeed, then a plan that must show nothing.
    order = (
        "First run, before the values are in.",
        "Putting the values in.",
        "Second run, after the values are in.",
        "Then plan again.",
    )
    places = [function.index(bullet(lead)) for lead in order]
    assert places == sorted(places)

    invoke = (
        "`aws lambda invoke --function-name backtrack-sync --profile backtrack-admin "
        "--cli-read-timeout 0 /dev/null`"
    )
    before = bullet(order[0])
    for phrase in (invoke, "It must fail", "`FunctionError`", "proves a broken run is loud"):
        assert phrase in before, phrase

    # The console steps, in the order the console asks for them, and where each value
    # comes from. No value and no example of one.
    filling = bullet(order[1])
    console = ("Systems Manager", "Parameter Store", "Edit", "paste the value", "Save changes")
    places = [filling.index(step) for step in console]
    assert places == sorted(places)
    for phrase in (
        "each `/backtrack/sync/...` parameter",
        "The three Spotify values are the ones in `.env`",
        "the check's ping URL from the heartbeat service ([runbook](heartbeat-setup.md))",
        # Only the value changes. A description typed there once made Terraform plan an
        # update to a parameter, which infra/modules/sync/sync_secrets.tf now ignores.
        "Change only the Value box and leave the rest of the form as it is",
    ):
        assert phrase in filling, phrase

    after = bullet(order[2])
    for phrase in (
        "It must succeed",
        "only the runtime's own lines and the sync's one line",
        "`Sync ok: saved 1 response.`",
        "one new plays file under `raw/`",
        "the `backtrack-read` profile",
    ):
        assert phrase in after, phrase
    # The line the runbook quotes is the one the sync prints.
    assert "Sync ok: saved 1 response." in _read("ingestion/api/sync_recently_played.py")

    plan_again = bullet(order[3])
    assert "A second `terraform plan` must show no changes" in plan_again
    assert "don't apply" in plan_again

    # Two things to remember later: where a new refresh token goes, and the one number
    # that would put the placeholder back.
    token = bullet("After `make auth`")
    assert "replace `/backtrack/sync/spotify_refresh_token` the same way" in token
    # The parameter is the only copy outside `.env`. Nothing goes to GitHub.
    assert (
        "The parameter and `.env` are the only places the token lives "
        "([Spotify runbook](spotify-api-setup.md))."
    ) in token
    assert "Actions secret" not in token
    never = bullet("Never raise `value_wo_version`")
    assert "`infra/modules/sync/sync_secrets.tf`" in never
    assert "puts the placeholder back over the real value" in never

    # The repo is public: no value, no address, no ARN, no account ID and no bucket name.
    assert "http" not in function
    assert "arn:aws" not in function
    assert "backtrack-raw-" not in function
    assert not re.search(r"\d{12}", function)

    # The budget action stops the function's role and the schedule's, the two left since
    # the clean-up removed the workflow's, and the laptop's upload role, which makes three
    # again (ADR 0028).
    budget_action = runbook.partition("About the budget action (PR 3b):")[2].partition(
        "\nAbout the read-only role (PR 4):"
    )[0]
    for phrase in (
        "to three roles: the sync function's, the schedule's and the laptop's upload role",
        "all it can do is attach or detach this one policy on those three roles",
        "That means all three roles: the function's, the schedule's and the upload role.",
    ):
        assert phrase in budget_action, phrase
    for stale in ("the workflow's role", "from PR 5 to", "those two roles", "both roles"):
        assert stale not in runbook, stale
    # "Three roles" used to count the workflow's. Wherever the runbook says it now, the
    # sentence is about the three there are, and the third is the upload role.
    counted = [sentence for sentence in _sentences(runbook) if "three roles" in sentence]
    assert counted
    for sentence in counted:
        assert "workflow" not in sentence, sentence.strip()
    assert "upload role" in " ".join(counted)


def test_architecture_doc_and_its_diagrams_say_scheduler_and_lambda_run_the_sync():
    architecture = _read("docs/architecture.md")

    # The flow: what starts the sync, and that the workflow that ran it first is gone.
    flow = _section(architecture, "## Flow")
    for phrase in (
        "The API sync runs every 30 minutes: EventBridge Scheduler starts a Lambda function "
        f"that runs it ([ADR 0016](adr/{ADR_0016}), "
        "[ADR 0014](adr/0014-sync-runs-every-30-minutes.md)).",
        f"A heartbeat alerts me when it has stopped ([ADR 0015](adr/{ADR_0015})).",
        "A GitHub Actions workflow ran it first ([ADR 0005](adr/0005-cloud-sync-in-phase-1.md)), "
        "and it is gone: GitHub Actions runs CI only.",
        "The function's logs are private. The sync still prints nothing about plays in them",
    ):
        assert phrase in flow, phrase
    assert "beside it" not in flow

    # The table: one scheduler and nothing beside it. The whole cell, so a second
    # scheduler can't be added to it unseen. Phase 1 has no warehouse to build, so
    # `make all` by hand is the next phases' (ADR 0019), and Dagster is phase 4's.
    scheduling = _table_row(architecture, "Scheduling")
    assert scheduling[1] == (
        "EventBridge Scheduler starts the sync's Lambda function every 30 minutes, and "
        "nothing else schedules it"
    )
    assert scheduling[2:] == ["The same, and `make all` by hand on my laptop", "Then Dagster"]
    assert _table_row(architecture, "")[1:] == ["Phase 1", "Phases 2 and 3", "Phase 4"]

    # No old wording that says GitHub Actions is what runs the sync, and no new one: the
    # doc names GitHub Actions once, as what ran the sync first and runs only CI now. The
    # table's cells are read one by one.
    for stale in (
        "every 30 min, GitHub Actions",
        "GitHub Actions sync + make",
        "runs every 30 minutes in GitHub Actions",
        "GitHub Actions runs the sync",
        "workflow's schedule",
        "fallback I start by hand",
        "The workflow's logs are public",
    ):
        assert stale not in architecture, stale
    mentions = [s.strip() for s in _sentences(architecture) if "GitHub Actions" in s]
    assert len(mentions) == 1
    markers = ("ran it first",)
    for sentence, marker in zip(mentions, markers, strict=True):
        assert marker in sentence, sentence
    assert "GitHub Actions runs CI only" in mentions[0]

    # Its diagram and the README's draw the same two boxes with the same words.
    readme = _read("README.md")
    for box in ("SYNC", "ORCH"):
        labels = [
            re.search(rf'^\s*{box}\["([^"]+)"\]', text, re.MULTILINE).group(1)
            for text in (architecture, readme)
        ]
        assert labels[0] == labels[1], box
        assert "EventBridge Scheduler" in labels[0], box
        # The sync's own box also says what the schedule starts.
        assert box != "SYNC" or "Lambda" in labels[0]

    # The editable diagram says the same in fewer words, because its boxes are a fixed size.
    elements = json.loads(_read("docs/architecture.excalidraw"))["elements"]
    texts = [element for element in elements if element["type"] == "text"]
    for element in texts:
        assert element["text"] == element["originalText"], element["id"]
    words = [element["text"] for element in texts]
    assert "sync_recently_played.py\nevery 30 min, on AWS" in words
    assert "Orchestration:  AWS Scheduler sync (P1) + make (P2)  →  Dagster (P4)" in words
    assert not any("on GitHub" in text or "GitHub Actions sync" in text for text in words)
    # GitHub Actions still runs CI, and the diagram still says so.
    assert any("GitHub Actions CI on fake API data" in text for text in words)


def test_readme_says_scheduler_and_lambda_run_the_sync_and_github_actions_runs_ci_only():
    readme = _read("README.md")

    # The status block used to say what collects plays too, with its ADR. It gives the
    # current status only now (test_readme_status_block_gives_the_current_status_only). The
    # diagram, the stack line and the Run it section below still say it.
    # Both diagram boxes that say what runs the sync.
    assert (
        'SYNC["sync_recently_played.py<br/>every 30 min, EventBridge Scheduler + Lambda"]' in readme
    )
    assert "EventBridge Scheduler sync (P1) + make (P2) → Dagster (P4)" in readme
    stack = next(line for line in readme.splitlines() if line.startswith("**Stack:**"))
    assert "AWS Lambda, EventBridge Scheduler" in stack
    assert "GitHub Actions (CI)" in stack
    assert "EventBridge Scheduler starts the sync every 30 minutes" in _section(readme, "## Run it")

    # The clean-up deleted the workflow. The stack line above says what GitHub Actions still
    # does, and the status block no longer tells the workflow's history.
    assert "The workflow has no schedule now" not in readme
    # The status line: phase 1 is built, with nothing of it still due, and so are phases 2
    # and 3.
    status = next(line for line in readme.splitlines() if line.startswith("> Status:"))
    assert (
        "Phase 1, the scheduled sync, phase 2, DuckDB and dbt, and phase 3, the export "
        "backfill, are built."
    ) in status
    assert "Phase 1, the scheduled sync, and phase 2, DuckDB and dbt, are built." not in status
    assert "is due" not in status
    # Nothing says GitHub Actions is what runs or schedules the sync today.
    for stale in (
        "it runs on GitHub Actions every 30 minutes",
        "every 30 min, GitHub Actions",
        "GitHub Actions sync + make",
        "a scheduled GitHub Actions workflow runs the sync",
        "the sync workflow ([docs/runbooks/aws-setup.md]",
        "stays on beside it",
        "fallback I start by hand",
    ):
        assert stale not in readme, stale
    # A list of old wordings can't catch a new one. So every sentence that names GitHub
    # Actions has to say which part it means. The README names it once now, in the stack
    # line, as CI: the two sentences on where the sync first ran went with the status
    # block's history.
    mentions = [s for s in re.split(r"(?<=[.!?])\s+|\n", readme) if "GitHub Actions" in s]
    assert len(mentions) == 1
    markers = ("(CI)",)
    for sentence, marker in zip(mentions, markers, strict=True):
        assert marker in sentence, sentence

    # Where the credentials live now. The function reads its own from Parameter Store.
    # The whole sentence, so a third place can't be added to it unseen.
    privacy = _section(readme, "## Privacy")
    assert (
        "Spotify credentials live in two places only: `.env`, which is gitignored, and "
        "AWS Parameter Store, encrypted."
    ) in privacy
    assert "GitHub" not in privacy
    # The one log the sync writes, and that nobody else can read it.
    assert "The sync prints nothing about plays, and the function's logs are private." in privacy
    assert "public ones" not in privacy


def test_aws_runbook_says_what_starts_the_sync_function_and_what_emails_when_a_run_fails():
    runbook = _read("docs/runbooks/aws-setup.md")
    assert (
        "| 6 | one EventBridge Scheduler schedule, `backtrack-sync`, that starts the function "
        f"at :17 and :47 past the hour {RUN_CLOCK}, with its own role"
    ) in runbook

    # Its own section, between the function's and the upload role's, which came later and
    # sits before the tfvars step.
    heading = "About the schedule and alarm (PR 6):"
    assert runbook.index("About the sync function (PR 5):") < runbook.index(heading)
    rest = runbook.partition(heading)[2]
    section = rest.partition("\nAbout the upload role (PR 7):")[0]
    assert section != rest, "the schedule and alarm section should end at the upload role's"
    assert "\nOnce, before the first plan" in rest.partition("\nAbout the upload role (PR 7):")[2]

    def bullet(lead: str) -> str:
        return _bullet(section, lead)

    # What starts the function and when. The expression and its time zone are the ones
    # ADR 0018 decided, read from it. ADR 0016's ran in every hour, in UTC.
    decided = re.search(
        r"`cron\([^)]*\)` in `Pacific/Auckland`",
        _section(_read(f"docs/adr/{ADR_0018}"), "## Decision"),
    ).group(0)
    assert decided == _quiet_hours()["expression"]
    schedule = bullet("What starts the function.")
    for phrase in (
        "An EventBridge Scheduler schedule, `backtrack-sync`",
        "EventBridge Scheduler is AWS's managed cron",
        f"The expression is {decided} ([ADR 0018](../adr/{ADR_0018}))",
        "at :17 and :47 past the hour",
        f"except from {QUIET_HOURS} on an Auckland clock",
        "The flexible time window is off",
        "It sends the function no input",
    ):
        assert phrase in schedule, phrase
    assert "in UTC" not in schedule

    # The schedule's role: what a role is for here, who can use it and the one thing it
    # may do. The budget action stops it, so a spent budget stops runs at the source.
    role = bullet("The schedule's role")
    for phrase in (
        "`backtrack-sync-schedule`",
        "Scheduler has no permissions of its own: it assumes this role each time it starts a run",
        "Only Scheduler can use it, and only for this account's default schedule group",
        "All it can do is start this one function",
        "The budget action stops this role too",
    ):
        assert phrase in role, phrase

    # Scheduler's retries are for a run it could not start. A run that started and failed
    # is Lambda's, and Lambda's retries stay at zero. AWS's defaults must not apply.
    retries = bullet("If Scheduler can't start a run.")
    for phrase in (
        "tries again up to 3 times",
        "never more than 15 minutes after the run was due",
        "15 minutes is also the function's timeout, so a late start can't drift into the next",
        "This covers only a failed hand-off from Scheduler to Lambda",
        "A run that starts and then fails is Lambda's to retry, and Lambda's retries are zero",
        "185 retries over 24 hours",
        "There is no dead-letter queue",
    ):
        assert phrase in retries, phrase

    # The alarm: what one is, what sets this one off, and why a quiet period is not an alarm.
    alarm = bullet("The alarm")
    for phrase in (
        "`backtrack-sync-errors`",
        "A CloudWatch alarm watches one metric",
        "adds up the function's `Errors` over 5 minutes",
        "at 1 or more",
        "the alarm counts missing data as fine",
        "silence is the heartbeat's job ([runbook](heartbeat-setup.md))",
        "sends no email for that",
    ):
        assert phrase in alarm, phrase

    # Its email: the topic, who is subscribed, and why the topic is not encrypted.
    email = bullet("Its email")
    for phrase in (
        "an SNS topic, `backtrack-sync-alerts`",
        "a topic is a channel, and whatever is published to it is sent to every subscriber",
        "the one subscriber is the alert inbox",
        "nothing about plays or credentials",
        "the topic is not encrypted at rest",
        f"([ADR 0016](../adr/{ADR_0016}))",
        "never paste or forward it",
    ):
        assert phrase in email, phrase

    # After the apply, in the order they happen: confirm, drill, then the first run that
    # nobody starts.
    order = ("Confirm the subscription.", "Fire drill.", "The first scheduled run.")
    places = [section.index(bullet(lead)) for lead in order]
    assert places == sorted(places)

    confirm = bullet(order[0])
    for phrase in (
        "The subscription stays pending until the link in AWS's email is clicked",
        "until then the alarm emails nobody",
        "An unconfirmed one expires",
    ):
        assert phrase in confirm, phrase

    drill = bullet(order[1])
    for phrase in (
        "`aws cloudwatch set-alarm-state --alarm-name backtrack-sync-errors --state-value ALARM "
        "--state-reason drill --profile backtrack-admin`",
        "No run is started and none is broken",
        "The email should arrive",
        "the alarm goes back to OK at its next evaluation",
        # The topic has no policy of its own, so the drill is also the proof it needs none.
        "relies on SNS's default access policy",
        "unproven until this email arrives",
    ):
        assert phrase in drill, phrase

    first_run = bullet(order[2])
    for phrase in (
        "At the next :17 or :47",
        "`Sync ok: saved 1 response.`",
        "one new plays file under `raw/`",
        "If nothing runs, check the schedule's role first",
    ):
        assert phrase in first_run, phrase

    # Pausing is a Terraform change, so the code and AWS agree on whether it runs.
    pause = bullet("Pausing it.")
    for phrase in (
        '`state = "DISABLED"`',
        "`infra/modules/sync/sync_schedule.tf`",
        "so Terraform and AWS agree",
        "Pause in the console only in an emergency, then match it in Terraform",
    ):
        assert phrase in pause, phrase

    # One scheduler and no fallback. The clean-up removed the workflow, so the only run
    # by hand is of the function itself, and one beside a scheduled run is safe.
    only = bullet("Nothing else starts the sync.")
    for phrase in (
        "This schedule is the only thing that starts the sync by itself",
        "GitHub Actions runs CI only, with no secret and no way into AWS",
        f"the clean-up removed the sync's workflow and its role ([ADR 0016](../adr/{ADR_0016}))",
        'A run by hand is the `aws lambda invoke` command "A late night" above gives, and '
        "it needs the admin sign-in",
        "There is no fallback: if the function breaks, the fix is to the function",
        "A hand-started run beside a scheduled one is harmless",
        "([ADR 0006](../adr/0006-sync-keeps-no-cursor.md))",
    ):
        assert phrase in only, phrase
    assert bullet("A late night.")
    assert "**Since the cutover**" not in runbook

    # The steps list sends me here after the apply, after the line for the function.
    after = "After PR 6, confirm the alert email's subscription, run the fire drill, then watch"
    assert after in runbook
    assert runbook.index("After PR 5, do the first runs") < runbook.index(after)

    # A spent budget: both roles are named where I would look when the action fires.
    wrong = _section(runbook, "## If something looks wrong")
    fired = _bullet(wrong, "The budget action fired:")
    assert "the function's uploads are blocked and Scheduler can't start the function" in fired
    budget_action = runbook.partition("About the budget action (PR 3b):")[2].partition(
        "\nAbout the read-only role (PR 4):"
    )[0]
    assert "Scheduler can't start the function" in budget_action

    # The repo is public: no address, no ARN, no account ID, no inbox and no bucket name.
    assert "http" not in section
    assert "arn:aws" not in section
    assert "backtrack-raw-" not in section
    assert "@" not in section
    assert not re.search(r"\d{12}", section)


def test_the_laptop_signs_in_with_aws_login_and_no_doc_still_says_sso():
    # The account is on AWS's new experience: `aws login`, not `aws configure sso`.
    runbook = _read("docs/runbooks/aws-setup.md")
    assert "aws login --profile backtrack-admin --region ap-southeast-2" in runbook
    assert "Identity Delegated Admin" in runbook
    assert "aws login" in _read(".env.example")
    for path in [*_non_adr_docs(), ROOT / ".env.example"]:
        text = path.read_text(encoding="utf-8")
        for stale in ("aws sso", "aws configure sso", "sso_session"):
            assert stale not in text, f"{path.name}: {stale}"


def test_env_example_puts_spotify_in_phase_1_the_warehouse_in_phase_2_and_the_export_in_3():
    # The export upload is phase 3's since ADR 0020, and its block is the last but one.
    template = _read(".env.example")
    assert "# Phase 2:" not in template
    phase_1, marker, phase_3 = template.partition("# Phase 3: the export upload")
    assert marker, "no '# Phase 3' section"

    active = dict(
        line.split("=", 1)
        for line in phase_1.splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )
    secrets = ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REFRESH_TOKEN")
    for key in secrets:
        assert key in active
        assert active[key] == "", f"{key} must be empty in the template"
    assert "EXPORT_GLOB" not in active
    assert "EXPORT_GLOB" in phase_3.partition("# Phase 4")[0]

    # The warehouse file is set from the start, for phase 2's loader and dbt.
    assert re.search(
        r"^# The DuckDB file the loader writes and dbt builds in \(phase 2\)\.\nWAREHOUSE=",
        phase_1,
        re.MULTILINE,
    )


def test_claude_md_closes_the_learning_log():
    notes = _section(_read("CLAUDE.md"), "## Notes in Notion")
    # The page stays and gets no new entry. The section that said when and how to write one
    # is gone, so nothing in the file can still ask for one.
    assert "### The learning log" not in notes
    log = _bullet(notes, "`Learning Log`:")
    assert "It is closed." in log
    assert "Don't add an entry" in log
    # Closing the page doesn't license rewriting what it holds.
    assert "never rewrite or delete what's already there" in log
    for old in ("every dated note goes here", "append a dated entry", "worth a note"):
        assert old not in notes, old
    assert "No dated notes" in notes
    # And nothing in the phase page instructions may ask for dated or appended notes.
    phase = _section(notes, "### The phase pages").lower()
    assert "dated" not in phase
    assert "append" not in phase


def test_claude_md_still_keeps_real_data_and_notion_addresses_out():
    # The rules the change to the notes left alone.
    notes = _section(_read("CLAUDE.md"), "## Notes in Notion")
    assert "no rows of real listening data and no credentials" in notes
    assert "Don't put Notion URLs in this repo" in notes
    assert "Don't write phase page content into the repo instead" in notes


def test_claude_md_asks_for_short_phase_page_sections_on_every_stage_and_tool():
    notes = _section(_read("CLAUDE.md"), "## Notes in Notion")
    phase = _section(notes, "### The phase pages")
    for phrase in (
        "every stage and tool",
        # The colon ends the cap, so "5 to 8 lines or more" fails.
        "about 5 to 8 lines:",
        "what it does",
        "why this tool",
        "how it is set up",
        "where it lives in the repo",
        "whether it is built yet",
        "known limits and open questions",
        "the list of ADRs in `docs/adr/README.md`",
        # The page is written up once, at the end of its phase.
        "**When:** once, when the phase finishes.",
        "Don't update the page on each pull request",
        "source of truth",
        "Edit it in place",
        "must not contradict",
    ):
        assert phrase in phase, phrase
    # The old rule updated the page in every step that changed what it describes.
    for old in ("same step that changes what it describes", "keep its status lines current"):
        assert old not in phase, old
    # The old wording asked for the whole phase in full, concepts included.
    assert "in full" not in phase
    assert "the concepts it relies on" not in phase


def test_claude_md_says_link_instead_of_repeating_and_no_change_history():
    notes = _section(_read("CLAUDE.md"), "## Notes in Notion")
    # A rule for every Notion page, so it sits above the per-page sections.
    shared = notes.split("### ")[0]
    assert "Keep every page short" in shared
    assert "rather than repeat it" in shared
    assert "no change-history callouts" in shared


def test_claude_md_takes_small_choices_and_explains_each_pull_request_before_it_merges():
    instructions = _read("CLAUDE.md")
    work = _section(instructions, "## How to work with me")
    assert "I don't write code by hand" in work
    # Both bullets turn on this term, so it stays defined.
    assert "A pipeline step is a part of the pipeline" in work

    def bullet(lead: str) -> str:
        found = [line for line in work.splitlines() if line.startswith(f"- **{lead}**")]
        assert len(found) == 1, lead
        return found[0]

    # Each phrase is checked in its own bullet, so one can't drift into the other.
    before = bullet("Before building")
    for phrase in (
        "a pipeline step",
        "lay out its real choices",
        # A small choice doesn't stop the work.
        "For a small choice, take the option you recommend and list it in the summary.",
        # The three kinds of choice that do.
        "Wait for my pick only when the choice can't be undone, costs money, or changes what "
        "lands in the raw zone or a table's grain or key.",
        "If there's no real choice, say so.",
    ):
        assert phrase in before, phrase
    # The old rule waited on every choice, and for a reason as well as a pick.
    assert "my reason" not in work
    after = bullet("Once the PR is open,")
    for phrase in (
        "explain it to me before it merges",
        "whiteboard level",
        "Then wait. It merges on my word.",
        "There are no quizzes.",
    ):
        assert phrase in after, phrase
    # That sentence is the only place the word is left, in the whole file.
    assert instructions.lower().count("quiz") == 1


def test_claude_md_lets_terraform_apply_run_inside_its_bounds_and_nothing_else():
    instructions = _read("CLAUDE.md")
    work = _section(instructions, "## How to work with me")
    lines = work.splitlines()
    # The rule is held word for word, the line that opens it to the line that closes it. A
    # sentence added inside it could take a bound back, and a check for phrases wouldn't see
    # that.
    rule = [
        "**`terraform apply` can run without asking,** when all of these hold. If one "
        "doesn't, stop and ask.",
        "",
        "- It runs from an up-to-date `main`, straight after the pull request that changed "
        "`infra/` has merged, with `make package` run first.",
        "- The plan was saved to a file and read line by line. It shows what that pull request "
        "said it would and nothing else, and that saved plan is the one applied. It was made "
        "with no `-target` and no `-replace`.",
        "- The plan destroys nothing, replaces nothing, adds nothing that costs money, and "
        "changes nothing about the raw zone's bucket.",
        "- It uses the `backtrack-admin` profile on my own `aws login`, still valid. Never sign "
        "in for me, and never use any other credentials.",
        "",
        "Afterwards, back up the state file as the [AWS runbook](docs/runbooks/aws-setup.md) "
        "says, and tell me what was applied.",
    ]
    start = lines.index(rule[0])
    assert lines[start : start + len(rule)] == rule
    # It is the last thing in the section, so nothing after it can loosen it either.
    assert [line for line in lines[start + len(rule) :] if line] == []

    # It is the one exception. Everything else that touches the cloud still needs asking.
    assert (
        "**Ask before:** adding a dependency, changing the project structure, touching CI, or "
        "doing anything that costs money or touches cloud resources. The one exception is "
        "`terraform apply`."
    ) in lines
    rules = _section(instructions, "## Privacy rules").splitlines()
    assert (
        "- The raw zone (the S3 bucket for real plays) is the only copy of plays the API has "
        "since forgotten. Never delete from it, and never run `terraform destroy` or "
        "`make clean`, without asking. `terraform apply` runs without asking only as "
        "**How to work with me** says."
    ) in rules
    # A bulk upload is still a dry run first, and uploads only when told to.
    assert (
        "- **Bulk uploads:** anything bigger than the scheduled sync is a dry run first. Print "
        "the file count, total size and estimated monthly cost, and upload only with an "
        "explicit confirm flag ([ADR 0005](docs/adr/0005-cloud-sync-in-phase-1.md))."
    ) in _section(instructions, "## Conventions").splitlines()
    # Nowhere else does the file give leave to apply, or to destroy.
    assert instructions.count("terraform apply") == 3
    assert instructions.count("terraform destroy") == 1

    # The runbook is where an apply is run from, so it says the same, and points at the
    # bounds without restating them: two copies of a rule drift apart.
    runbook = _read(AWS_RUNBOOK)
    assert (
        "Ask before any `terraform destroy`. The bucket is marked `prevent_destroy`: it's the "
        "only copy of plays the API has since forgotten. `terraform apply` can run without "
        'asking, inside the bounds in `CLAUDE.md` ("How to work with me"). Outside them, ask '
        "first."
    ) in _section(runbook, "## Part 2: the resources (Terraform)").splitlines()
    # With or without the backticks, anywhere in the runbook.
    assert "ask before any terraform apply" not in runbook.replace("`", "").lower()


def test_claude_md_says_where_the_project_ends_and_what_is_parked():
    instructions = _read("CLAUDE.md")
    context = _section(instructions, "## Project context")
    # The whole bullet, word for word: a sentence added to it could open a parked phase
    # again, and a check for phrases wouldn't see that.
    assert (
        "- `docs/phases/`: the spec for each phase. **Current phase: 4 (dashboard).** "
        "Phases 1, 2 and 3 are built. "
        "Phase 1's last step, the clean-up, came early, on 16 December "
        f"([ADR 0016](docs/adr/{ADR_0016})). "
        "**The project ends at the dashboard on my whole listening history.** "
        "Phase 4's extras (genres, weather, the artist snapshot, MotherDuck and Dagster) and "
        "phase 5 are parked: don't build or plan them unless I ask."
    ) in context.splitlines()
    # Phases 2 and 3 are finished, so phase 4 is the current phase, and the sentence that let
    # phase 3's export steps be built beside phase 2 has nothing left to say.
    assert "Current phase: 2" not in instructions
    assert "Current phase: 3" not in instructions
    assert "Phases 1 and 2 are built." not in instructions
    assert "alongside it" not in instructions
    assert instructions.count("Current phase:") == 1
    # The old line kept every later phase out, the export's steps included.
    assert "Don't build phase 3+ features unless I ask" not in instructions
    # No phase 5 page is promised any more.
    assert "phase 5 gets one when it starts" not in instructions


def test_readme_status_block_gives_the_current_status_only():
    readme = _read("README.md")
    top = readme.split("\n## ")[0]
    status = [line for line in top.splitlines() if line.startswith(">")]
    # The whole block, word for word. It points at the phases and at the decisions, and
    # tells neither's history. A list of banned wordings can't hold that: a re-plan can be
    # dated a dozen ways, and an ADR named with or without its link.
    assert status == [
        "> Status: **Phase 4 (dashboard)** in progress. Phase 1, the scheduled sync, phase 2, "
        "DuckDB and dbt, and phase 3, the export backfill, are built. The phases are in "
        "[docs/phases/](docs/phases/README.md), and the decisions behind them are in "
        "[docs/adr/](docs/adr/README.md).",
        ">",
        "> The pipeline is being built one step at a time, each in its own pull request. Until "
        "that's done, the commands below describe the target, not what runs today.",
    ]

    # The ADR links in the body are where they were.
    for section, link in (
        ("## Architecture", "[ADR 0001](docs/adr/0001-no-app-database.md)"),
        ("## Data model", "[ADR 0009](docs/adr/0009-artists-only-through-bridges.md)"),
        ("## Data model", "[ADR 0010](docs/adr/0010-playlist-as-its-own-dimension.md)"),
        ("## Run it", "[ADR 0023](docs/adr/0023-one-rule-picks-the-warehouse.md)"),
    ):
        assert link in _section(readme, section), link


def test_neither_the_readme_nor_claude_md_says_why_the_priorities_changed():
    # What the project is for is in both files. Why its pace changed is not the repo's
    # business, and the old reasons for the slower pace are gone with it. The two places
    # that say what the project is for are held word for word, because a reason can be
    # worded any number of ways and a list of banned words can't know them all.
    purpose = _section(_read("CLAUDE.md"), "## This is a learning project").strip().split("\n\n")
    assert purpose[0] == (
        "I'm building this to learn data engineering properly, and to have a dashboard of my "
        "own listening history that I'll keep using. I want it finished soon, and I still want "
        "to understand every piece. So explain the concepts as you go, and don't slow the work "
        "down to teach them."
    )
    assert len(purpose) == 2 and purpose[1].startswith("**About me:**")
    assert (
        "**Why:** I wanted to see exactly what I was playing in any month, years back. "
        "Spotify's API only remembers my last 50 plays, and no existing tool gave me that view "
        "over data I control. So I'm building it, and using it to learn data engineering "
        "properly."
    ) in _read("README.md").splitlines()
    # And the list, for the rest of the three files this change touched.
    words = (
        "interview",
        "portfolio",
        "job hunt",
        "job search",
        "new job",
        "new role",
        "new company",
        "employer",
        "career",
        "less time",
    )
    for path in ("README.md", "CLAUDE.md", AWS_RUNBOOK):
        text = _read(path).lower()
        for word in words:
            assert word not in text, f"{path}: {word}"


def test_no_tracked_file_still_offers_to_let_me_write_the_code():
    # The old rule offered to let me write the code, and nothing may still ask for that.
    for name, text in _tracked_texts():
        for old in ("let me drive", "offer to let me write"):
            assert old not in text, f"{name}: {old}"


def test_no_tracked_file_carries_a_notion_address():
    notes = _section(_read("CLAUDE.md"), "## Notes in Notion")
    assert "Don't put Notion URLs in this repo" in notes

    # Every file git tracks, not only the docs: an address in code or config is just as public.
    for name, text in _tracked_texts():
        for address in ("notion.so", "notion.com", "notion.site"):
            assert address not in text, f"{name}: {address}"


def test_docs_state_the_spotify_limits_checked_on_2026_11_25():
    sources = _read("docs/data-sources.md")
    api = sources[sources.index("## Spotify Web API") : sources.index("## Spotify extended")]
    assert "last 50 plays" in api
    assert "`user-read-recently-played`" in api
    assert "doesn't return podcast" in api
    assert "needs Spotify Premium" in api
    assert "refresh token lasts 6 months" in api
    assert "`http://127.0.0.1:<port>`" in api
    assert "`localhost` is rejected" in api

    runbook = _read("docs/runbooks/spotify-api-setup.md")
    assert "Premium" in runbook
    assert "6 months" in runbook
    assert "`user-read-recently-played`" in runbook
    assert "`http://127.0.0.1:8888/callback`" in runbook

    redirect = re.search(r"^SPOTIFY_REDIRECT_URI=(.*)$", _read(".env.example"), re.MULTILINE)
    assert redirect and redirect.group(1) == "http://127.0.0.1:8888/callback"


def test_docs_record_what_the_live_response_showed():
    # The fake generator and the loader's key both rest on these findings.
    live = _section(_read("docs/data-sources.md"), "### What a live response showed")
    assert "`after` is exclusive" in live
    assert "`cursors.after` equals the newest `played_at`" in live
    assert '`"cursors": null`' in live
    assert "Two different tracks can carry the same `played_at`" in live
    assert "`context` is null on some plays" in live
    assert "`played_at` alone can't identify a play. `played_at` plus the track ID can." in live
    assert "Refreshing the access token doesn't return a new refresh token" in live
    assert "Checked against my own account on 2026-11-28" in live
    assert "`make fake`" in live

    # The phase spec must not still ask a question the live check answered.
    questions = _section(_read(PHASE_2), "## Open questions")
    assert "Check on real data before choosing the key" not in questions


def test_the_first_real_load_showed_the_key_of_a_play_holds_and_the_question_is_closed():
    # The key waited on real data. The first real load, on 2026-12-18, is what answered it.
    sources = _read("docs/data-sources.md")
    showed = _section(sources, "### What the first real load showed")
    # The whole section, word for word: a count written in words, a track's name or a
    # sentence taking the finding back would each pass a check of phrases alone.
    assert showed.strip().split("\n\n") == [
        "The key of a play waited on real data. `make load` checks it every time it runs: "
        "it counts the responses that hold the same `played_at` and track ID twice. The "
        "first real load ran on 2026-12-18, across every response saved so far. It found "
        "none, as in the fake data: within a response, no two plays share the pair.",
        "So `played_at` plus the track ID is the key of a play, and the one `stg_plays` "
        f"removes the repeats on ([ADR 0021](adr/{ADR_0021})). The same pair in two "
        "responses is one play, seen twice.",
    ]
    # Nothing about the plays themselves: no count of plays, rows, files or responses. The
    # only digits are the date and the ADR's number.
    assert not re.search(r"\d", showed.replace("2026-12-18", "").replace("0021", ""))
    assert "\u2014" not in showed
    assert "://" not in showed
    # It sits after what the first live response showed, which is still there.
    assert (
        sources.index("### What a live response showed")
        < sources.index("### What the first real load showed")
        < sources.index("### Access and limits")
    )

    # The phase 2 spec no longer asks. One question is left: the start or end of a play.
    questions = _section(_read(PHASE_2), "## Open questions")
    assert "key of a play" not in questions
    assert "to be confirmed" not in questions
    (left,) = [line for line in questions.splitlines() if line.startswith("- ")]
    assert left.startswith("- Does `played_at` mark the start or the end of a play?")


def test_env_example_says_the_local_raw_zone_must_be_inside_data():
    template = _read(".env.example")
    assert "Must be a folder inside data/, which git ignores." in template
    assert re.search(r"^RAW_ROOT=data/raw$", template, re.MULTILINE)
    # The same rule, in the words the sync fails with.
    sync = _read("ingestion/api/sync_recently_played.py")
    assert "RAW_ROOT must be a folder inside data/." in sync


def test_adr_0013_records_where_the_workflow_secrets_live_and_the_docs_agree():
    name = "0013-sync-workflow-uses-repo-secrets.md"
    adr = _read(f"docs/adr/{name}")
    assert "**Status:** accepted" in adr
    assert "0005-cloud-sync-in-phase-1.md" in _section(adr, "## Context")
    decision = _section(adr, "## Decision")
    assert "repo secrets" in decision
    assert "has no `environment`" in decision
    assert "15 minutes" in decision
    assert "A GitHub environment limited to `main`" in _section(adr, "## Alternatives considered")
    assert "A workflow on any branch I push can read all five secrets" in (
        _section(adr, "## Consequences")
    )

    # The six secrets the workflow read, typed out here because the clean-up deleted the
    # workflow (ADR 0016): the five in this ADR, and the heartbeat's, which ADR 0015 added.
    used = [
        "HEARTBEAT_URL",
        "RAW_BUCKET",
        "SPOTIFY_CLIENT_ID",
        "SPOTIFY_CLIENT_SECRET",
        "SPOTIFY_REFRESH_TOKEN",
        "SYNC_ROLE_ARN",
    ]
    assert not (ROOT / ".github" / "workflows" / "sync.yml").exists()
    heartbeat = _section(_read(f"docs/adr/{ADR_0015}"), "## Decision")
    for secret in used:
        home = heartbeat if secret == "HEARTBEAT_URL" else decision
        assert f"`{secret}`" in home, secret
    # The runbooks said how to store each one. The secrets are deleted, so no runbook
    # says how to set a repo secret any more.
    for runbook in ("aws-setup", "spotify-api-setup", "heartbeat-setup"):
        assert "gh secret" not in _read(f"docs/runbooks/{runbook}.md"), runbook
    assert "HEARTBEAT_URL" not in decision
    assert f"**Changed by:** [ADR 0015]({ADR_0015})" in adr

    assert f"[0013]({name}): the sync workflow keeps its secrets as repo secrets" in (
        _read(ADR_INDEX)
    )
    # No doc still treats it as open, or still gives the job five minutes.
    spec = _read(PHASE_1)
    assert "Where do the sync's secrets live?" not in _section(spec, "## Open questions")
    assert f"repo secrets ([ADR 0013](../adr/{name}))" in spec
    adr_0005 = _read("docs/adr/0005-cloud-sync-in-phase-1.md")
    assert "5 minute timeout" not in adr_0005.replace("15 minute timeout", "")
    assert "15 minute timeout" in adr_0005
    assert "stopped after 15 minutes" in spec


def test_the_readme_has_no_roadmap_and_no_list_of_decisions():
    readme = _read("README.md")
    headings = [line for line in readme.splitlines() if line.startswith("#")]
    for unwanted in ("roadmap", "decisions"):
        assert not any(unwanted in heading.lower() for heading in headings), unwanted
    assert "#roadmap" not in readme
    assert "#key-decisions" not in readme
    # It can still cite an ADR where a sentence needs one. It doesn't list them.
    listed = re.findall(r"^\s*[-*] \[[^\]]*\]\((?:docs/)?adr/", readme, re.MULTILINE)
    assert not listed
    assert not re.search(r"^\| \d\. .*\|\s*$", readme, re.MULTILINE), "a roadmap row is still there"


def test_the_adr_index_lists_every_adr_once_with_a_link_that_resolves():
    index = _read(ADR_INDEX)
    folder = ROOT / "docs" / "adr"
    adrs = sorted(path.name for path in folder.glob("[0-9]*.md") if "template" not in path.name)
    assert len(adrs) >= 13
    entries = re.findall(r"^- \[(\d{4})\]\(([^)]+)\): (.+)$", index, re.MULTILINE)
    assert [link for _, link, _ in entries] == adrs
    for number, link, summary in entries:
        assert link.startswith(f"{number}-"), link
        assert (folder / link).is_file(), link
        assert len(summary) > 20, link


def test_the_roadmap_lives_beside_the_phase_specs_and_nothing_points_at_the_readme_for_it():
    # Five phases since ADR 0019, each with a spec of its own beside the roadmap.
    phases = _read(PHASES_INDEX)
    assert len([line for line in phases.splitlines() if re.match(r"\| \d\. ", line)]) == 5
    assert len(ROADMAP) == 5
    for _, spec in ROADMAP:
        name = spec.removeprefix("docs/phases/")
        assert f"]({name})" in phases, name
        assert (ROOT / spec).is_file(), name
    specs = sorted(path.name for path in (ROOT / "docs" / "phases").glob("*.md"))
    assert specs == sorted(["README.md", *(spec.rpartition("/")[2] for _, spec in ROADMAP)])

    instructions = _read("CLAUDE.md")
    assert "README's list of ADRs" not in instructions
    assert "`docs/adr/README.md`" in instructions
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        assert "(#roadmap)" not in text, path.name
        assert not re.search(r"README(\.md)?#(roadmap|key-decisions)", text), path.name


def test_adr_0014_sets_the_cadence_and_no_doc_still_says_the_sync_is_hourly():
    adr = _read(f"docs/adr/{ADR_0014}")
    assert "**Status:** accepted" in adr
    assert "**Changes:** [ADR 0005](0005-cloud-sync-in-phase-1.md)" in adr
    decision = _section(adr, "## Decision")
    assert "every 30 minutes, at minutes 17 and 47 of every hour, UTC" in decision
    # The schedule is EventBridge Scheduler's now (ADR 0016), and its expression gives the
    # same two minutes: read from each ADR and compared, not typed twice. ADR 0018 changed
    # the hours and the clock and kept the minutes, and its expression is the one that
    # runs: tests/test_infra.py ties Terraform's expression to ADR 0018's, so Terraform
    # and the three ADRs can't drift apart.
    cadence = re.search(r"at minutes (\d+) and (\d+) of every hour, UTC", decision)
    scheduled = re.search(
        r"`cron\((\d+),(\d+) \* \* \* \? \*\)` in UTC",
        _section(_read(f"docs/adr/{ADR_0016}"), "## Decision"),
    )
    paused = re.search(
        r"`cron\((\d+),(\d+) \S+ \* \* \? \*\)` in `Pacific/Auckland`",
        _section(_read(f"docs/adr/{ADR_0018}"), "## Decision"),
    )
    assert cadence.groups() == scheduled.groups() == paused.groups() == ("17", "47")
    # The cutover took the cron line out of the workflow and the clean-up deleted the
    # workflow. No workflow may put a cron line back: a second scheduler would be a
    # second collector. CI is the only workflow left.
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
    assert [path.name for path in workflows] == ["ci.yml"]
    for path in workflows:
        workflow = path.read_text(encoding="utf-8")
        assert "cron:" not in workflow, path.name
        assert "schedule:" not in workflow, path.name
    alternatives = _section(adr, "## Alternatives considered")
    for rejected in ("**Every hour,**", "**Every 15 minutes:**"):
        assert rejected in alternatives, rejected
    consequences = _section(adr, "## Consequences")
    assert "about 1.8 GB a year" in consequences

    # The room the ADR claims, worked out: the gap after some dropped runs in a row is
    # the cadence times that number plus one, and plays are lost once it passes the
    # 50-play window.
    def survives(window_minutes: int, every_minutes: int) -> int:
        return window_minutes // every_minutes - 1

    three_minute_tracks, two_minute_tracks = 50 * 3, 50 * 2
    assert "150 minutes of non-stop listening at three minutes a track" in adr
    assert survives(three_minute_tracks, 30) == 4
    assert "four dropped runs in a row lose nothing and a fifth loses plays" in consequences
    assert survives(two_minute_tracks, 30) == 2
    assert "two dropped runs in a row lose nothing and a third loses plays" in consequences
    assert (survives(three_minute_tracks, 60), survives(two_minute_tracks, 60)) == (1, 0)
    assert "one dropped run at three-minute tracks and none at two-minute tracks" in alternatives
    assert survives(three_minute_tracks, 15) == 9
    assert "nine dropped runs in a row at three-minute tracks" in alternatives

    # ADR 0005 chose hourly. It points here, and so does the index.
    assert f"**Changed by:** [ADR 0014]({ADR_0014})" in (
        _read("docs/adr/0005-cloud-sync-in-phase-1.md")
    )
    assert f"[0014]({ADR_0014}): the sync runs every 30 minutes" in _read(ADR_INDEX)
    spec = _read(PHASE_1)
    assert f"`make sync` every 30 minutes ([ADR 0014](../adr/{ADR_0014}))" in spec
    assert "The schedule never runs at :00" in spec

    # No doc, no workflow and no comment in the sync still gives the old cadence, in any
    # wording. The ADRs are left out: the older ones record the hourly plan. Three uses
    # are not about the cadence: phase 2's hourly weather, the cron's "of every hour",
    # and the runbook's "every hour it's down".
    stale = re.compile(
        r"\bhourly\b(?! weather)"
        r"|\b(once an|each|per) hour\b"
        r"|(?<!of )\bevery hour\b(?! it's down)",
        re.IGNORECASE,
    )
    checked = [
        *_non_adr_docs(),
        *workflows,
        ROOT / ".env.example",
        ROOT / "ingestion" / "api" / "sync_recently_played.py",
    ]
    for path in checked:
        found = stale.search(path.read_text(encoding="utf-8"))
        assert not found, f"{path.name}: {found.group(0)}"


def test_adr_0015_records_the_heartbeat_and_its_runbook_says_how_to_set_it_up():
    adr = _read(f"docs/adr/{ADR_0015}")
    assert "**Status:** accepted" in adr
    assert "**Changes:** [ADR 0013](0013-sync-workflow-uses-repo-secrets.md)" in adr
    decision = _section(adr, "## Decision")
    assert "expects a ping every 30 minutes, with 90 minutes of grace" in decision
    assert "two hours after the last ping" in decision
    assert "It reaches the heartbeat step only" in decision
    assert "**An AWS alarm on new files in the bucket**" in (
        _section(adr, "## Alternatives considered")
    )
    assert f"[0015]({ADR_0015}): a ping service outside GitHub and AWS sends the heartbeat" in (
        _read(ADR_INDEX)
    )

    # The runbook set the check up to the ADR's numbers: 30 and 90 minutes make the
    # spec's two hours. ADR 0018 moved the check to a cron schedule with the same grace,
    # so the two hours still hold in the hours the sync runs.
    runbook = _read("docs/runbooks/heartbeat-setup.md")
    assert (
        f"**cron expression {_quiet_hours()['heartbeat']}, time zone `Pacific/Auckland`, "
        "grace 90 minutes**"
    ) in runbook
    assert "In running hours the alert comes two hours after the last ping" in runbook
    assert "**period 30 minutes, grace 90 minutes**" not in runbook
    assert "gh secret set" not in runbook
    assert "Fire drill, before the schedule goes live." in runbook
    assert "before the schedule is merged" not in runbook
    # The alert steps start from the function since the cutover: the alarm's email, the
    # function's log, then the schedule. Pinned in full in the test further down.
    alert = _section(runbook, "## When the alert email arrives")
    for step in ("`backtrack-sync-errors`", "invalid_grant", "start one run by hand"):
        assert step in alert, step
    assert "gh workflow" not in runbook

    # The spec no longer treats it as open, and the docs that send me here exist.
    spec = _read(PHASE_1)
    assert "What sends the heartbeat alert?" not in spec
    assert f"for two hours ([ADR 0015](../adr/{ADR_0015}))" in spec
    for path in ("README.md", "docs/runbooks/aws-setup.md", "docs/runbooks/spotify-api-setup.md"):
        assert "heartbeat-setup.md" in _read(path), path

    # A check's ping URL is a secret, so no doc and no workflow may hold one.
    for path, text in _tracked_texts():
        assert not re.search(r"hc-ping\.com/[0-9a-f-]{8}", text), path


def test_adr_0016_moves_the_schedule_to_eventbridge_and_lambda_and_older_adrs_point_to_it():
    adr = _read(f"docs/adr/{ADR_0016}")
    assert adr.startswith("# 0016: ")
    header = adr.partition("\n## Context\n")[0].splitlines()
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-11" in header
    # The four ADRs it changes parts of. None is superseded: most of each still stands.
    changed = {
        "0005": "0005-cloud-sync-in-phase-1.md",
        "0013": "0013-sync-workflow-uses-repo-secrets.md",
        "0014": ADR_0014,
        "0015": ADR_0015,
    }
    changes = [line for line in header if line.startswith("- **Changes:**")]
    assert len(changes) == 1
    for number, name in changed.items():
        assert f"[ADR {number}]({name})" in changes[0], number

    # Why: what GitHub's scheduler was seen to do, and what the heartbeat can't.
    context = _section(adr, "## Context")
    for fact in (
        "2026-12-10 at 02:42 UTC",
        "In its first 9 hours it started zero runs",
        "about 2 scheduled runs a day out of 48",
        "not something GitHub has confirmed",
        "Runs started by hand succeed every time",
        "only the last 50 plays",
        "reports the silence. It can't start a run",
    ):
        assert fact in context, fact

    decision = _section(adr, "## Decision")
    for phrase in (
        "EventBridge Scheduler starts the sync every 30 minutes",
        "a Lambda function runs the sync itself",
        "does not call back into GitHub",
        "GitHub Actions goes back to CI only",
        "`cron(17,47 * * * ? *)` in UTC",
        "flexible time window off",
        "four Parameter Store `SecureString` parameters, for the three Spotify values and the "
        "heartbeat URL",
        "write-only placeholder",
        "so no value reaches the state file",
        "a zip built by `make package`",
        "`duckdb` and `dbt` stay out",
        "calls the same sync that `make sync` runs",
        "After a successful sync, and only then, it sends the heartbeat ping",
        "A failed sync or a failed ping fails the invocation",
        "reserved concurrency of one",
        "It replaces the workflow's concurrency group",
        "The function's timeout is 15 minutes, which replaces the job limit",
        # The cap waits on a quota increase, and the ADR says what keeps runs apart until then.
        "The cap is not set yet",
        "AWS keeps 100 unreserved",
        "scheduled runs are very unlikely to overlap",
        "runs start 30 minutes apart, none lasts past 15 minutes and Lambda does not retry",
        "Lambda can, rarely, deliver one event twice",
        "Lambda's retries are set to zero",
        "A CloudWatch alarm on the function's `Errors` metric emails me at the first failed run",
        "which replaces GitHub's failed-run email",
        "it can do no more than `backtrack-sync` can",
        "write its own logs and read its four parameters",
        "The budget action stops the new role too",
        "one log group, kept 30 days",
        "still carry nothing about plays or credentials",
        "removes only the workflow's `schedule` trigger",
        "startable by hand for two weeks",
        "the six repo secrets are deleted",
    ):
        assert phrase in decision, phrase
    # The schedule keeps the two minutes ADR 0014 gives, 30 minutes apart.
    first, second = map(int, re.search(r"`cron\((\d+),(\d+) \* \* \* \? \*\)`", decision).groups())
    assert second - first == 30
    assert f"at minutes {first} and {second} of every hour, UTC" in (
        _section(_read(f"docs/adr/{ADR_0014}"), "## Decision")
    )

    # Why Lambda need not retry: the sync's own retries, worked out from its settings the
    # way the infra test does. A 429 that names a longer wait is not counted, which is
    # what "at the usual waits" says.
    from ingestion.api import sync_recently_played as sync

    one_request = (sync.MAX_RETRIES + 1) * sync.TIMEOUT_SECONDS + sum(sync.WAITS)
    one_upload = sync.S3_ATTEMPTS * (sync.S3_CONNECT_SECONDS + sync.S3_READ_SECONDS)
    plays = 2 * one_request + one_upload  # the token, the plays, their upload
    playlists = sync.PLAYLIST_SECONDS + one_request + one_upload  # the budget, then one overrun
    assert round((plays + playlists) / 60) == 9
    assert "a run that uses every retry at the usual waits takes about nine minutes" in decision

    # Three picks from 2026-12-14, each in the bullet it belongs to, with its reason.
    # Scheduler's retries cover a run it could not start, and AWS's defaults never apply.
    failure = _bullet(decision, "Failure:")
    for phrase in (
        "up to 3 retries, and none more than 15 minutes after the run was due",
        "the same 15 minutes as the function's timeout",
        "A brief AWS outage still gets its run, and a late start can't drift into the next one",
        "AWS's defaults, 185 retries over 24 hours, never apply",
        # The alarm's topic is not encrypted, and the two ways to encrypt it are ruled out.
        "the topic is not encrypted at rest",
        "an alarm email holds the alarm's name, the metric and account details",
        "A KMS key of my own would cost US$1 a month, a fifth of the budget",
        "CloudWatch alarms can't publish to a topic encrypted with SNS's own key",
    ):
        assert phrase in failure, phrase
    # The schedule's role, what it may do, and that a spent budget stops it as well.
    permissions = _bullet(decision, "Permissions:")
    for phrase in (
        "`backtrack-sync-schedule`",
        "Only Scheduler can use it, and only for this account's default schedule group",
        "all it may do is invoke this one function",
        "The budget action stops that role as well",
        "runs stop at the source",
        "one budget email, not an alarm email every 30 minutes",
    ):
        assert phrase in permissions, phrase

    # Each AWS idea that is new to me is explained where it first appears. The two in the
    # opening sentence are explained before the list starts. The rest are explained in the
    # bullet that first names them.
    opening = decision.partition("\n- ")[0]
    for explained in (
        "Lambda runs a function on AWS's servers when something invokes it",
        "EventBridge Scheduler is AWS's managed cron",
    ):
        assert explained in opening, explained
    in_its_bullet = {
        "`securestring`": "a `SecureString` is a value it keeps encrypted",
        "reserved concurrency": "Reserved concurrency caps how many copies of a function run",
        "asynchronously": "it hands the event to Lambda's internal queue and doesn't wait",
        "dead-letter queue": "a queue that keeps events that could not be delivered",
        "sns topic": "an SNS topic, a channel that sends whatever is published to it to its "
        "subscribers",
        "execution role": "an execution role, the IAM role Lambda assumes while the function runs",
    }
    for term, explained in in_its_bullet.items():
        named_first = next(line for line in decision.splitlines() if term in line.lower())
        assert explained in named_first, term

    alternatives = _section(adr, "## Alternatives considered")
    rejected = (
        "**Scheduler calling GitHub's `workflow_dispatch` API:**",
        "**Staying on GitHub's schedule and waiting, or re-registering the cron:**",
        "**Secrets Manager:**",
        "**Encrypted Lambda environment variables:**",
        "**A container image:**",
        "**Lambda retries, or a dead-letter queue:**",
        "**`rate(30 minutes)`:**",
        "**Deleting the workflow at cutover:**",
    )
    for option in rejected:
        assert f"\n- {option} " in f"\n{alternatives}", option
    assert len(re.findall(r"^- \*\*", alternatives, re.MULTILINE)) == len(rejected)

    # It says what each older ADR no longer describes, and what the move costs.
    consequences = _section(adr, "## Consequences")
    no_longer = {
        "0005": "the scheduler (GitHub Actions), the workflow's OIDC sign-in, where the Spotify "
        "credentials live (GitHub Actions secrets) or the failure email (GitHub's)",
        "0013": "where the secrets live",
        "0014": "where the schedule is (the cron line in `sync.yml`) or why minutes 17 and 47",
        "0015": "who sends the ping or where its URL lives",
    }
    for number, name in changed.items():
        gone = f"[ADR {number}]({name}) no longer describes {no_longer[number]}"
        assert gone in consequences, number
    for phrase in (
        "The cadence stands",
        "The service and its numbers stand",
        "a separate entry point that only Lambda calls",
        "`make sync` on my laptop still sends no ping",
        "60-day rule",
        "A deploy is `make package` then `terraform apply` on my laptop",
        "the refresh token lives in two places",
        "the repo-secret exposure in ADR 0013 remains",
        "AWS watching AWS",
        "Inside AWS's free allowances it is about US$0",
        "Without them it is cents",
    ):
        assert phrase in consequences, phrase
    # The cron's two minutes, every hour, over a 30-day month.
    invocations = len({first, second}) * 24 * 30
    assert f"about {invocations:,} invocations a month" in consequences

    # The repo is public: no ARN, no account ID and no bucket name.
    assert "arn:aws" not in adr
    assert "backtrack-raw-" not in adr
    assert not re.search(r"\d{12}", adr)

    assert f"[0016]({ADR_0016}): EventBridge Scheduler starts the sync every 30 minutes" in (
        _read(ADR_INDEX)
    )

    # Each older ADR points here from its header and is otherwise left as written. The
    # new bullet was the last one, so an earlier `Changed by` is still the first. ADR 0018
    # then changed two of the four, and its pointer went in after this one: on those two
    # this pointer is second to last and ADR 0018's is last. ADR 0019 then changed ADR
    # 0005's phases, and its pointer went in last there. ADR 0020's pointer, last on ADRs
    # 0005 and 0014, is left out here: its own test checks it.
    earlier = {"0005": ADR_0014, "0013": ADR_0015}
    later = {"0014": ADR_0018, "0015": ADR_0018}
    after_0016 = {"0005": ADR_0019}
    assert sorted(earlier | later) == sorted(changed)
    for number, name in changed.items():
        older = _header_before_adr_0020(name)
        assert "- **Status:** accepted" in older, number
        pointers = [line for line in older if line.startswith("- **Changed by:**")]
        if number in after_0016:
            last_pointer = f"- **Changed by:** [ADR 0019]({after_0016[number]}). "
            assert pointers.pop().startswith(last_pointer), number
            assert older[-1].startswith(last_pointer), number
            older = older[:-1]
        assert len(pointers) == 2, number
        assert older[-2:] == pointers, number
        here = f"- **Changed by:** [ADR 0016]({ADR_0016}). "
        if number in earlier:
            first_pointer = f"- **Changed by:** [ADR {earlier[number][:4]}]({earlier[number]})"
            assert pointers[0].startswith(first_pointer), number
            assert pointers[1].startswith(here), number
        else:
            assert older[-3].startswith("- **Changes:**"), number
            assert pointers[0].startswith(here), number
            last_pointer = f"- **Changed by:** [ADR 0018]({later[number]}). "
            assert pointers[1].startswith(last_pointer), number


def test_adr_0017_groups_the_terraform_into_three_modules_with_a_moved_block_per_resource():
    adr = _read(f"docs/adr/{ADR_0017}")
    assert adr.startswith("# 0017: ")
    # ADR 0028's pointer came later and sits below ADR 0016's. Its own test checks it.
    header = _header_before_adr_0028(ADR_0017)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-14" in header
    # The clean-up of ADR 0016 removed one of the files this ADR names and three of the
    # resources it counts. The ADR is left as written and points at the change from the
    # last line of its header, the way the other ADRs do.
    assert header[-1] == (
        f"- **Changed by:** [ADR 0016]({ADR_0016}). Its clean-up removed `workflow_role.tf` "
        "and the workflow's role, so there are 29 `moved` blocks, two outputs and two roles "
        "for the budget action to stop. The three modules stand."
    )
    assert len([line for line in header if line.startswith("- **Changed by:**")]) == 1

    # What was there, who asked, and why folders are more than folders in Terraform.
    context = _section(adr, "## Context")
    for fact in (
        "13 files, about 930 lines and 32 resources",
        "flat in `infra/`",
        "I asked for the files to be grouped into folders by use case",
        "Terraform reads only the `.tf` files in the directory it runs from",
        "A subfolder is a separate module",
        "`aws_s3_bucket.raw` becomes `module.raw_zone.aws_s3_bucket.raw`",
        'reads a new address as "delete the old one, create a new one"',
    ):
        assert fact in context, fact

    # The three modules, each in its own bullet, and what carries the resources over.
    decision = _section(adr, "## Decision")
    assert "three modules under `infra/modules/`" in decision
    for module in MOVED_TERRAFORM:
        assert _bullet(decision, f"`{module}`:")
    assert len(re.findall(r"^- \*\*", decision, re.MULTILINE)) == len(MOVED_TERRAFORM)
    for phrase in (
        "one `moved` block per resource, 32 in all",
        "renames it in the state and leaves the real resource alone",
        "Nothing in AWS changes",
        "There is one state file, as before",
        "`raw_bucket_name`, `sync_role_arn` and `read_role_arn`, keep their names",
        # The wiring, in its one direction.
        "`raw_zone` gives the bucket to `sync`",
        "`sync` gives `cost` the three roles the budget action stops",
    ):
        assert phrase in decision, phrase

    alternatives = _section(adr, "## Alternatives considered")
    rejected = {
        "**Staying flat:**": ("what Claude recommended", "a dev and a prod copy"),
        "**Flat, with clearer file-name prefixes:**": ("Terraform ignores file names",),
        "**A separate state per folder:**": (
            "a mistake in one can't touch another",
            "three states to back up and three plans to run",
        ),
    }
    for option, reasons in rejected.items():
        assert f"\n- {option} " in f"\n{alternatives}", option
        (bullet,) = (line for line in alternatives.splitlines() if line.startswith(f"- {option}"))
        for reason in reasons:
            assert reason in bullet, reason
    assert len(re.findall(r"^- \*\*", alternatives, re.MULTILINE)) == len(rejected)

    # The check for the move, and that no setting guards a missed block.
    consequences = _section(adr, "## Consequences")
    for phrase in (
        "goes through a module output and a variable",
        "explicit, and they run one way",
        "It must show moves only: 0 to add, 0 to change and 0 to destroy",
        "`prevent_destroy`",
        "No setting guards against a missed `moved` block",
        "so it would plan the delete",
        "For all 32 resources the check is reading the plan",
        "`terraform init` has to be run once",
        "The `moved` blocks can be removed in a later clean-up",
        "now read the module folders",
    ):
        assert phrase in consequences, phrase

    # The repo is public: no ARN, no account ID, no inbox, no bucket name and no Notion address.
    assert "arn:aws" not in adr
    assert "backtrack-raw-" not in adr
    assert "@" not in adr
    assert "notion" not in adr.lower()
    assert not re.search(r"\d{12}", adr)

    assert f"[0017]({ADR_0017}): the Terraform is grouped into three modules by use case" in (
        _read(ADR_INDEX)
    )

    # The files are where the ADR says, and no longer where they were. The one the
    # clean-up removed is in neither place.
    assert REMOVED_BY_THE_CLEAN_UP in MOVED_TERRAFORM["sync"]
    for module, names in MOVED_TERRAFORM.items():
        for name in names:
            still_there = name != REMOVED_BY_THE_CLEAN_UP
            assert (ROOT / "infra" / "modules" / module / name).is_file() == still_there, name
            assert not (ROOT / "infra" / name).exists(), name
    # The ADR's count of `moved` blocks was the number in the file. The clean-up removed
    # three resources and their blocks, and the pointer above gives the new count.
    moved = _read("infra/moved.tf")
    assert len(re.findall(r"^moved \{", moved, re.MULTILINE)) == 32 - 3 == 29


def _quiet_hours() -> dict[str, object]:
    """The numbers that follow from the expression ADR 0018 decides, worked out from it.

    The expression is read from the ADR and tests/test_infra.py ties Terraform's to it, so
    a number a doc gives can't drift from the schedule that runs.
    """
    adr = _read(f"docs/adr/{ADR_0018}")
    found = re.findall(r"`cron\((\S+) (\S+) \* \* \? \*\)` in `Pacific/Auckland`", adr)
    assert len(found) == 1, "the expression and its time zone, once in the ADR"
    minutes_field, hours_field = found[0]

    def expand(field: str) -> list[int]:
        values: list[int] = []
        for part in field.split(","):
            first, _, last = part.partition("-")
            values.extend(range(int(first), int(last or first) + 1))
        return values

    minutes, hours = expand(minutes_field), expand(hours_field)
    quiet = [hour for hour in range(24) if hour not in hours]
    # Minutes since midnight of the runs either side of the quiet hours.
    last_run = (quiet[0] - 1) * 60 + max(minutes)
    first_run = (quiet[-1] + 1) * 60 + min(minutes)
    return {
        "expression": f"`cron({minutes_field} {hours_field} * * ? *)` in `Pacific/Auckland`",
        # Healthchecks reads a five-field cron: no year, and `*` where Scheduler has `?`.
        "heartbeat": f"`{minutes_field} {hours_field} * * *`",
        "minutes": minutes,
        "quiet": quiet,
        "runs_a_day": len(hours) * len(minutes),
        "last_run": last_run,
        "first_run": first_run,
        "gap": first_run - last_run,
    }


def _am(minutes_since_midnight: int) -> str:
    """A time before noon the way the docs write it, such as `8:17 am`."""
    assert minutes_since_midnight < 12 * 60
    return f"{minutes_since_midnight // 60}:{minutes_since_midnight % 60:02d} am"


def _hours_and_minutes(minutes: int) -> str:
    return f"{minutes // 60} hours {minutes % 60} minutes"


def test_adr_0018_pauses_the_sync_at_night_and_older_adrs_point_to_it():
    adr = _read(f"docs/adr/{ADR_0018}")
    assert adr.startswith(f"# 0018: The sync pauses from {QUIET_HOURS}, Auckland time\n")
    header = adr.partition("\n## Context\n")[0].splitlines()
    assert "- **Status:** accepted" in header
    # The day the quiet hours got their end. They were asked for the day before.
    assert "- **Date:** 2026-12-15" in header
    # The three ADRs it changes parts of. None is superseded: most of each still stands.
    changed = {"0014": ADR_0014, "0015": ADR_0015, "0016": ADR_0016}
    changes = [line for line in header if line.startswith("- **Changes:**")]
    assert len(changes) == 1
    for number, name in changed.items():
        assert f"[ADR {number}]({name})" in changes[0], number
    for part in (
        "its schedule follows Auckland's clock, not UTC",
        "The heartbeat's check expects its pings at the same times, not every 30 minutes",
        "The two minutes, the function and the ping service stand",
    ):
        assert part in changes[0], part

    # The numbers below are worked out from the one expression, not typed beside it.
    worked = _quiet_hours()
    assert worked["expression"] == "`cron(17,47 0-1,8-23 * * ? *)` in `Pacific/Auckland`"
    assert worked["quiet"] == [2, 3, 4, 5, 6, 7]
    # The one place the docs' wording of the quiet hours is tied to the expression.
    assert QUIET_HOURS == f"{worked['quiet'][0]} am to {worked['quiet'][-1] + 1} am"
    assert worked["runs_a_day"] == 36
    last_run, first_run = _am(worked["last_run"]), _am(worked["first_run"])
    assert (last_run, first_run) == ("1:47 am", "8:17 am")
    gap = _hours_and_minutes(worked["gap"])
    assert gap == "6 hours 30 minutes"
    # The check waits its grace after the first run it expects and doesn't get.
    grace = 90
    alert = _am(worked["first_run"] + grace)
    assert alert == "9:47 am"

    # Why: the runs in the quiet hours repeat. What the owner asked for is in their words
    # and dated: 2 am to 7 am with a reason on the first day, and the end moved to 8 am on
    # the second with none given, so the ADR gives none.
    context = _section(adr, "## Context")
    every_hour = 24 * len(worked["minutes"])
    skipped = every_hour - worked["runs_a_day"]
    assert (every_hour, skipped) == (48, 12)
    assert skipped * 4 == every_hour
    for fact in (
        f"That is {every_hour} runs a day",
        "I asked for the pause on 2026-12-14, from 2 am to 7 am, in my words "
        '"because im definitely sleep druing 2 - 7 am"',
        'On 2026-12-15 I moved its end to 8 am, in my words "how about we do 2am to 8 am"',
        f"That is {skipped} runs a night",
        "each one saves a file that repeats the one before",
        "Pausing saves no money",
        "a quarter fewer in the raw zone",
        "it would email me every night at about 3:47 am",
    ):
        assert fact in context, fact

    decision = _section(adr, "## Decision")
    assert f"The sync does not run from {QUIET_HOURS}, Auckland time, every day." in decision
    # The first pick: the expression, whose clock, and the owner's reason for the clock.
    schedule = _bullet(decision, "Schedule:")
    for phrase in (
        worked["expression"],
        f"Minutes 17 and 47 stay ([ADR 0014]({ADR_0014}))",
        f"The last run of the night is at {last_run} and the first of the morning is at "
        f"{first_run}",
    ):
        assert phrase in schedule, phrase
    clock = _bullet(decision, "Whose clock:")
    assert 'My reason: "Auckland clock because I live in auckland."' in clock
    assert "Scheduler follows daylight saving in the zone it is given" in clock
    utc_rule = _bullet(decision, "The UTC rule still holds:")
    assert "is about stored data. A schedule's time zone stores nothing." in utc_rule
    # The second: the same check on a cron schedule with the same grace. Its expression
    # is the schedule's with Scheduler's year and `?` taken off.
    heartbeat = _bullet(decision, "Heartbeat:")
    assert worked["heartbeat"] == "`17,47 0-1,8-23 * * *`"
    for phrase in (
        "the same check moves from a period of 30 minutes to a cron schedule",
        f"{worked['heartbeat']}, time zone `Pacific/Auckland`",
        f"the same {grace} minutes of grace",
        "The check is edited in place, so its ping URL stays",
        "a check that gets more pings than it expects stays up",
        "In running hours the alert still comes two hours after the last ping",
        f"After the quiet hours it comes at {alert} if the {first_run} run never arrives",
    ):
        assert phrase in heartbeat, phrase
    # The third: a hand run before bed, as a line in a runbook.
    late = _bullet(decision, "A late night:")
    for phrase in (
        "on a night I'm still up and listening after 2 am, I start one run by hand before bed",
        "one line in the AWS runbook and no code",
    ):
        assert phrase in late, phrase
    assert len(re.findall(r"^- \*\*", decision, re.MULTILINE)) == 5
    assert "Only the schedule's expression and its time zone change in AWS" in decision
    assert "The alarm counts a period with no runs as fine" in decision

    # Only three things in the ADR are the owner's own words, and they are quoted exactly:
    # the first ask, the move to 8 am and the reason for the clock. The move to 8 am and
    # the other two picks came without a reason, so none is put in the owner's mouth.
    assert re.findall(r'"([^"]*)"', adr) == [
        "because im definitely sleep druing 2 - 7 am",
        "how about we do 2am to 8 am",
        "Auckland clock because I live in auckland.",
    ]
    assert adr.count("My reason") == 1
    assert adr.count("in my words") == 2

    # The option not picked for each of the three, and leaving it all alone.
    alternatives = _section(adr, "## Alternatives considered")
    # Fixed UTC hours: New Zealand is 13 hours ahead in summer, so the same quiet hours
    # are these in UTC, and an hour earlier on a winter clock, 12 hours ahead.
    in_utc = sorted((hour - 13) % 24 for hour in worked["quiet"])
    fixed = f"`cron(17,47 0-{in_utc[0] - 1},{in_utc[-1] + 1}-23 * * ? *)` in UTC"
    assert fixed == "`cron(17,47 0-12,19-23 * * ? *)` in UTC"
    winter = [(hour + 12) % 24 for hour in in_utc]
    assert (winter[0], winter[-1] + 1) == (1, 7)
    rejected = {
        "**Fixed UTC hours,**": (
            fixed,
            f"would be {QUIET_HOURS} in summer",
            f"drift to {winter[0]} am to {winter[-1] + 1} am in winter",
        ),
        "**Keep the check's simple schedule and widen the grace to 6 hours:**": (
            "six and a half hours after the last sync at any time of day",
            "long after plays have left the 150-minute window",
        ),
        "**No line for a late night:**": (
            "accept the gap, which `make load` flags and the phase 2 export fills",
            "one line in a runbook and no code",
        ),
        "**Leave it running:**": (
            "the runs are free and they cover a night that isn't usual",
            f"{skipped} files that repeat the one before",
        ),
    }
    for option, reasons in rejected.items():
        (bullet,) = [line for line in alternatives.splitlines() if line.startswith(f"- {option}")]
        for reason in reasons:
            assert reason in bullet, f"{option} {reason}"
    assert len(re.findall(r"^- \*\*", alternatives, re.MULTILINE)) == len(rejected)
    # A simple check alerts its period and its grace after the last ping.
    assert (30 + 6 * 60) / 60 == 6.5

    consequences = _section(adr, "## Consequences")
    # The gap against the window of 50 plays at three minutes a track (ADR 0014).
    window = 50 * 3
    assert f"{window} minutes of non-stop listening at three minutes a track" in (
        _read(f"docs/adr/{ADR_0014}")
    )
    for phrase in (
        f"is {gap}",
        f"a window of {window} minutes of non-stop listening at three minutes a track "
        f"([ADR 0014]({ADR_0014}))",
        f"the {first_run} run sees only the last 50",
        "The older plays are gone until the phase 2 export",
        # Daylight saving: no run is touched, and the gap is an hour off on two nights.
        "Daylight saving skips no run and doubles none",
        "go forward at 2 am in late September and back at 3 am in early April",
        f"It is {_hours_and_minutes(worked['gap'] - 60)} in late September and "
        f"{_hours_and_minutes(worked['gap'] + 60)} in early April",
        "It reverses ADR 0016's choice of UTC for the schedule",
        # The morning alert, and the spec's promise.
        f"the heartbeat's alert comes at {alert}",
        f"{(worked['first_run'] + grace - worked['last_run']) // 60} hours after the last sync",
        "In running hours it is still two hours",
        "The phase 1 spec's promise of an alert after two hours without a sync now holds in "
        "running hours only",
    ):
        assert phrase in consequences, phrase
    assert "5 hours 30 minutes in late September and 7 hours 30 minutes in early April" in (
        consequences
    )
    assert "8 hours after the last sync" in consequences
    # The files: a 30-day month, and a year of files of about 100 KB each.
    a_month = worked["runs_a_day"] * 30
    a_year = round(worked["runs_a_day"] * 365 * 100 / 1_000_000, 1)
    assert (a_month, a_year) == (1080, 1.3)
    assert (
        f"{worked['runs_a_day']} runs a day, not {every_hour}: about {a_month:,} plays "
        f"responses a month and about {a_year} GB a year as delivered, down from "
        f"{every_hour * 30:,} and 1.8 GB in ADR 0014"
    ) in consequences
    assert f"about {every_hour * 30:,} plays responses a month and about 1.8 GB a year" in (
        _section(_read(f"docs/adr/{ADR_0014}"), "## Consequences")
    )
    # What each older ADR no longer describes, and what of it stands.
    no_longer = {
        "0014": "the hours the sync runs in (every hour, UTC) or how many files it saves",
        "0015": "the check's schedule (a ping every 30 minutes) or when the alert comes "
        "after the quiet hours",
        "0016": "the schedule's expression or its clock (`cron(17,47 * * * ? *)` in UTC)",
    }
    for number, name in changed.items():
        gone = f"[ADR {number}]({name}) no longer describes {no_longer[number]}"
        assert gone in consequences, number
    for phrase in (
        "The older ADRs are left as written",
        "The 30 minutes between runs and the two minutes stand",
        "The service, the grace and the two hours in running hours stand",
        "The rest of it stands",
    ):
        assert phrase in consequences, phrase

    # The repo is public: no ARN, no account ID, no bucket name, no address and no ping URL.
    assert "arn:aws" not in adr
    assert "backtrack-raw-" not in adr
    assert not re.search(r"\d{12}", adr)
    assert "http" not in adr
    assert "hc-ping" not in adr

    assert f"[0018]({ADR_0018}): the sync pauses from {QUIET_HOURS}" in _read(ADR_INDEX)

    # Each older ADR points here from the last bullet of its header, in one sentence, and
    # is otherwise left as written. On ADR 0016 that is after the cutover's date. ADR
    # 0020's pointer went in after it on ADRs 0014 and 0016, and its own test checks it.
    for number, name in changed.items():
        older = _header_before_adr_0020(name)
        assert "- **Status:** accepted" in older, number
        lead = f"- **Changed by:** [ADR 0018]({ADR_0018}). "
        assert older[-1].startswith(lead), number
        assert [line for line in older if line.startswith(lead)] == [older[-1]], number
        said = older[-1].removeprefix(lead)
        assert said.endswith(".") and len(_sentences(said)) == 1, number
        assert QUIET_HOURS in said, number
    cutover = _header_before_adr_0020(ADR_0016)[-2]
    assert cutover.startswith("- **Cutover:** ")


# The older ADRs whose phase or week no longer holds under ADR 0019, each with what it
# says moved, and its fingerprint: the file as it was before ADR 0019, with its
# `Changed by` lines left out.
POINTED_TO_ADR_0019 = {
    "0001-no-app-database.md": (
        "phase 5 is now photos and Google Timeline",
        "cab218a42016134a2416bd88ee5e7e9433ef7278a35ca61f74a8afb8a1ec6b3a",
    ),
    "0002-duckdb-as-warehouse.md": (
        "MotherDuck moves to the end of phase 4",
        "e26bc0fa83534d1cc8c811227d436e953e47a8c990ad743b2e80125e943787f2",
    ),
    "0003-full-refresh-export-loader.md": (
        "The export loader moves to phase 3",
        "eb22ec0ac374abfb8df5542dacba7b3c53a5e89f6e8976f20f41151fb093639d",
    ),
    "0004-api-first-mvp.md": (
        "the warehouse, dbt and the dashboard move to phases 3 and 4",
        "fda3d875e7132df9100be7228645bd4af7adc938f10d71a97aea40e20ba9ab3f",
    ),
    "0005-cloud-sync-in-phase-1.md": (
        "Phase 1 is the sync alone",
        "0c1679b59d4d3b0fcc3640e1f01fe3077b8bb48099e698fe6e82309181058cf7",
    ),
    "0007-album-as-its-own-dimension.md": (
        "`dim_album` is built in phase 3",
        "de699f45726958ee0d531fa469f8c91bcaef5cbd4fbdb71fd245b9e9c6fe9029",
    ),
    "0008-sync-fetches-playlist-details.md": (
        "move to phases 3 and 4",
        "b35db3b3f92f73ddb4602dc8fc02728b268f234c6c2ec6a24a8a9500613c3984",
    ),
    "0009-artists-only-through-bridges.md": (
        "The bridges are built in phase 3",
        "a3a5ebb41b5571c1322cfe183edb1c30704c781af136db99cb8bd8e0f2c41999",
    ),
    "0010-playlist-as-its-own-dimension.md": (
        "are built in phase 3",
        "a76307fa3d8723e589239b035412787cc8fd00bfc3e04a26aea777b85e71aac6",
    ),
    "0011-count-plays-not-minutes.md": (
        "the overlap compared in phase 3",
        "21c18c4ea9a05d73777c9efd40a960deba5e1a1984e61010810cbba765a63245",
    ),
}
# The older ADRs whose phase statements still hold, so they gained no pointer, with the
# same fingerprint. ADRs 0014 to 0016 are fingerprinted in the test after this one.
NOT_POINTED_TO_ADR_0019 = {
    "0006-sync-keeps-no-cursor.md": (
        "20e8a670b51f3a58e6abc2de4644442e7f6c1dc9c1318f5becf1c3e78767b6e4"
    ),
    "0012-uploads-are-as-delivered-and-write-once.md": (
        "f1cb9c145713ff6eae04bc01af1d430d2bf85bae3c11ef616ca97c548ffb6ae4"
    ),
    "0013-sync-workflow-uses-repo-secrets.md": (
        "12b5408856a7a90a0bdc40c21bfbe60310d7a482b98b0226b51ef20a4b1fde3f"
    ),
    ADR_0017: "ebf8fb3710b383d2984e30c273eb83580e2416b18d95f0d852efd913afc6f639",
    ADR_0018: "2e14c79481f3fb5b0eec863eb29800606b0562bfc1f5e847e0a62d707948219b",
}


def _without_pointers(name: str) -> str:
    """SHA-256 of an ADR with its `Changed by` lines left out."""
    lines = _read(f"docs/adr/{name}").splitlines(keepends=True)
    kept = "".join(line for line in lines if not line.startswith("- **Changed by:**"))
    return hashlib.sha256(kept.encode("utf-8")).hexdigest()


def _header(name: str) -> list[str]:
    """The lines of an ADR above its context: its title, status, date and pointers."""
    return _read(f"docs/adr/{name}").partition("\n## Context\n")[0].splitlines()


def _header_before_adr_0020(name: str) -> list[str]:
    """An ADR's header as it was before ADR 0020, which put its pointer in last.

    The tests of the ADRs before 0020 check where their own pointers sit, so they read
    the header without that one line. ADR 0020's test checks the line itself. ADR 0027's
    pointer came later still, so it is left out here too.
    """
    older = _header_before_adr_0027(name)
    return [line for line in older if not line.startswith(ADR_0020_POINTER)]


def _header_before_adr_0027(name: str) -> list[str]:
    """An ADR's header as it was before ADR 0027, which put its pointer in last.

    ADR 0020's test checks that its own pointer closes each header it was added to. ADR
    0027 added one below it on ADR 0003, so that test reads the header without that line,
    and ADR 0027's test checks the line itself. ADR 0028's pointers came later still, so
    they are left out here too.
    """
    older = _header_before_adr_0028(name)
    return [line for line in older if not line.startswith(ADR_0027_POINTER)]


def _header_before_adr_0028(name: str) -> list[str]:
    """An ADR's header as it was before ADR 0028, which put its pointer in last.

    ADR 0028 added one to the foot of the headers of ADRs 0005 and 0017. The tests of
    the ADRs before it check where their own pointers sit, so they read the header
    without that line, and ADR 0028's test checks the line itself. ADR 0032's pointers
    came later still, so they are left out here too.
    """
    older = _header_before_adr_0032(name)
    return [line for line in older if not line.startswith(ADR_0028_POINTER)]


def _header_before_adr_0032(name: str) -> list[str]:
    """An ADR's header as it was before ADR 0032, which put its pointer in last.

    ADR 0032 added one to the foot of the headers of ADRs 0011, 0021 and 0024. The tests
    of the ADRs before it check where their own pointers sit, so they read the header
    without that line, and ADR 0032's test checks the line itself. ADR 0036's pointers
    came later still, so they are left out here too.
    """
    older = _header_before_adr_0036(name)
    return [line for line in older if not line.startswith(ADR_0032_POINTER)]


def _header_before_adr_0036(name: str) -> list[str]:
    """An ADR's header as it was before ADR 0036, which put its pointer in last.

    ADR 0036 added one to the foot of the headers of ADRs 0011 and 0032. The tests of
    the ADRs before it check that their own pointer closes a header, so they read the
    header without that line, and ADR 0036's test checks the line itself.
    """
    return [line for line in _header(name) if not line.startswith(ADR_0036_POINTER)]


def test_adr_0019_sets_five_phases_and_every_doc_follows_it():
    adr = _read(f"docs/adr/{ADR_0019}")
    assert adr.startswith("# 0019: Five phases, each ending in something that works\n")
    header = adr.partition("\n## Context\n")[0].splitlines()
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-16" in header

    # The old roadmap, phase by phase, and why it changes now.
    context = _section(adr, "## Context")
    for fact in (
        "Phase 1 bundled the sync, DuckDB, dbt and a local dashboard",
        "Phase 2 held the export backfill, enrichment, MotherDuck, orchestration and a "
        "public dashboard",
        "Phases 3 and 4 were photos and Google Timeline",
        "Phase 5 was a front end for other people",
        "The sync is built and runs on AWS",
        "I have less time for the project than when it started",
    ):
        assert fact in context, fact

    # The five phases, in order, each opening a numbered line in the decision. ADR 0020
    # swapped phases 2 and 3 since, so the roadmap no longer follows this order: the ADR 0020
    # test checks the roadmap.
    decision = _section(adr, "## Decision")
    named = re.findall(r"^\d\. \*\*([^*]+):\*\*", decision, re.MULTILINE)
    assert named == [
        "Scheduled sync",
        "Export to S3",
        "DuckDB and dbt",
        "Dashboard",
        "Photos and Google Timeline",
    ]
    # Phases 1, 4 and 5 are as this ADR named them, and its third is the roadmap's second.
    # The export's phase is now named for all it holds: the export backfill.
    now = [row.split(". ", 1)[1] for row, _ in ROADMAP]
    assert [now[n] for n in (0, 3, 4)] == [named[n] for n in (0, 3, 4)]
    assert now[1] == named[2]
    for moved in (
        "the track lookups go to phase 3",
        "genres, weather, the `dim_artist` snapshot, MotherDuck, Dagster and the public "
        "dashboard go to the end of phase 4",
        "No phase plans other people or other music services.",
    ):
        assert moved in decision, moved

    # The reason is mine, in the first person, and the repo is public: less time, and
    # nothing about why. "One job" is what each phase does, so the word itself is allowed.
    why = _section(adr, "## Why")
    for reason in (
        "The order makes more sense to me.",
        "I have less time than when this started",
        "ends with something that works, a place I could stop",
        "built once, on the whole history, instead of on weeks of API plays and then reworked",
        "Nobody else will use it, so the multi-user phase goes.",
    ):
        assert reason in why, reason
    for personal in ("employer", "employment", "career", "interview", "boss", "workplace"):
        assert not re.search(rf"\b{personal}\b", adr, re.IGNORECASE), personal

    alternatives = _section(adr, "## Alternatives considered")
    assert "reworked when the export arrived" in _bullet(alternatives, "Keep the old order:")
    inside = _bullet(alternatives, "Put the export before the dashboard inside phase 1:")
    assert "phase 1 would never end" in inside
    assert "the export would stay on the laptop" in inside

    consequences = _section(adr, "## Consequences")
    for fact in (
        "Phase 1 is all but done.",
        "the warehouse, dbt and the dashboard leave phase 1",
        "dropped before the upload, not at load time, because S3 is storage",
        "(`infra/modules/raw_zone/read_role.tf`)",
        "a narrow upload permission on one export prefix, with no delete",
        "That means a Terraform change.",
        "phase 3's track lookups must run before the marts that need them",
        "the `user_id` convention loses its reason. That is decided separately.",
        "Older ADRs keep their phase numbers as written.",
    ):
        assert fact in consequences, fact

    assert re.search(rf"^- \[0019\]\({re.escape(ADR_0019)}\): five phases", _read(ADR_INDEX), re.M)

    # The roadmap still plans nobody else. Its five rows, in ADR 0020's order, each with a
    # link to its spec, and each spec's title and finish line are in the ADR 0020 test.
    roadmap = _read(PHASES_INDEX)
    assert (
        "No phase plans other people, a front end for them, or other music services "
        f"([ADR 0019](../adr/{ADR_0019}))."
    ) in roadmap.splitlines()

    # The three old spec files are gone, and no tracked file links one.
    old = ("phase-1-local-mvp.md", "phase-2-automated-cloud.md", "later-phases.md")
    for name in old:
        assert not (ROOT / "docs" / "phases" / name).exists(), name
    for path, text in _tracked_texts():
        for name in old:
            assert name not in text, f"{path}: {name}"

    # Phase 1 is the sync alone, and ends with the clean-up.
    phase_1 = _section(_read(PHASE_1), "## Scope")
    steps = ["Skeleton and access", "Cloud raw zone", "Sync", "Clean-up"]
    assert [_table_row(phase_1, str(n))[1] for n in range(1, 5)] == steps
    for gone in ("DuckDB", "dbt", "`make load`", "dashboard"):
        assert gone not in phase_1, gone
    # The clean-up's row gives the day it was due from and the day it came (ADR 0016).
    clean_up = _table_row(phase_1, "4")[2]
    assert clean_up == (
        "The fallback sync workflow, its OIDC provider, its `backtrack-sync` role and its "
        "six repo secrets are deleted. That was due from 28 December 2026, 14 days after "
        "the cutover, and came early, on 16 December "
        f"([ADR 0016](../adr/{ADR_0016})). The runbooks stop naming them."
    )

    # Phases 2 and 3 were swapped by ADR 0020, so their steps are in its test.

    # Phase 4: the pages first, then the extras.
    phase_4 = _read(PHASE_4)
    scope = _section(phase_4, "## Scope")
    steps = ["Dashboard", "Genres and weather", "Cloud warehouse", "Orchestration", "Ship"]
    assert [_table_row(scope, str(n))[1] for n in range(1, 6)] == steps
    assert "time machine and eras" in _table_row(scope, "1")[2]
    assert "MusicBrainz" in _table_row(scope, "2")[2]
    questions = _section(phase_4, "## Open questions")
    # "Which Evidence?" was to be decided at the start of phase 4. ADR 0030 decided it, so
    # the question is still listed and now carries its answer. ADR 0030's test holds the
    # answer's words.
    for question in ("Which Evidence?", "**Answered:** legacy Evidence", "EventBridge Scheduler"):
        assert question in questions, question

    # Phase 5: photos, then Google Timeline, in one phase, with the day view a dashboard page.
    phase_5 = _read(PHASE_5)
    headings = [line for line in phase_5.splitlines() if line.startswith("## ")]
    assert headings.index("## Photos") < headings.index("## Google Timeline")
    assert "a day view page in the dashboard" in _section(phase_5, "## Photos")

    # CLAUDE.md: the new `ip_addr` rule, and the dashboard's phase. The other privacy rules
    # are word for word as the clean-up left them: it took GitHub out of the rule on where
    # the Spotify credentials live and out of the rule on logs. The current phase is in the
    # ADR 0020 test.
    instructions = _read("CLAUDE.md")
    assert "Don't build the export loader in phase 1" not in instructions
    rules = [line for line in _section(instructions, "## Privacy rules").splitlines() if line]
    assert "- The export's `ip_addr` field must be dropped before upload and never stored." in rules
    others = "\n".join(line for line in rules if "ip_addr" not in line)
    assert len(rules) == 7
    # The hash moved once since: the raw zone's rule no longer lists `terraform apply`
    # among the things to ask before, and points at the bounds it now runs inside.
    assert hashlib.sha256(others.encode("utf-8")).hexdigest() == (
        "7811b85af809e74741f1a0bd4660dc774a1c07abbf379ec1fec1d21ea2f0a01c"
    )
    assert "dashboard/     Evidence site (phase 4)" in _section(instructions, "## Folder map")
    # The Notion phase pages follow the phases: one per phase, not the old "API MVP" page.
    (pages,) = [line for line in instructions.splitlines() if line.startswith("- **Phase pages**")]
    assert "API MVP" not in pages
    for name in ("`Phase 1: Scheduled sync`", "`Phase 4: Dashboard`"):
        assert name in pages, name

    # No doc outside the ADRs plans the multi-user phase, or keeps a phrase of the old
    # roadmap. The ADRs record old plans, and the retros what happened.
    gone = ("next.js", "fastapi", "postgres for app data", "youtube music", "apple music")
    gone += ("upload flow",)
    stale = (
        "local mvp",
        "phase 1 pages",
        "phase 2 backfill",
        "(phases 3 to 5)",
        "end of phase 2",
        "motherduck in phase 2",
        "phase 2 week 9",
        "phase 2, week 9",
        "nightly build",
    )
    in_weeks = re.compile(r"\bweeks? \d")
    for path in _non_adr_docs():
        if "retros" in path.parts:
            continue
        text = path.read_text(encoding="utf-8").lower()
        for phrase in (*gone, *stale):
            assert phrase not in text, f"{path.relative_to(ROOT)}: {phrase}"
        found = in_weeks.search(text)
        assert not found, f"{path.relative_to(ROOT)}: {found.group(0) if found else ''}"

    # Each older ADR whose phase statement no longer holds points here from the last
    # bullet of its header, in one sentence, and is otherwise as written. The rest gained
    # nothing. Where ADR 0020 corrected a pointer, its own pointer went in after this one,
    # and its test checks it.
    lead = f"- **Changed by:** [ADR 0019]({ADR_0019}). "
    for name, (moved, fingerprint) in POINTED_TO_ADR_0019.items():
        older = _header_before_adr_0020(name)
        assert "- **Status:** accepted" in older, name
        assert [line for line in older if line.startswith(lead)] == [older[-1]], name
        said = older[-1].removeprefix(lead)
        assert said.endswith(".") and len(_sentences(said)) == 1, name
        assert moved in said, name
        assert _without_pointers(name) == fingerprint, name
    for name, fingerprint in NOT_POINTED_TO_ADR_0019.items():
        assert ADR_0019 not in _read(f"docs/adr/{name}"), name
        assert _without_pointers(name) == fingerprint, name
    older_adrs = {path.name for path in (ROOT / "docs" / "adr").glob("00[01]*.md")}
    older_adrs -= {"0000-template.md", ADR_0014, ADR_0015, ADR_0016, ADR_0019}
    assert older_adrs == set(POINTED_TO_ADR_0019) | set(NOT_POINTED_TO_ADR_0019)

    # The retros are left out of the stale-phrase check above because they record what
    # happened, so the roadmap change leaves them exactly as they were.
    retros = sorted(path.name for path in (ROOT / "docs" / "retros").iterdir())
    assert retros == ["README.md"]
    assert hashlib.sha256(_read("docs/retros/README.md").encode("utf-8")).hexdigest() == (
        "a7fb816e02de48c948cebb6eef7895493af31208283f4ca6377d4d0252dabf11"
    )


# The ADRs whose phase for the warehouse or the export no longer holds under ADR 0020,
# each with what its pointer says. Each had an ADR 0019 pointer, or says the phase 2
# export fills a gap, or is ADR 0019 itself.
POINTED_TO_ADR_0020 = {
    ADR_0019: (
        "The export hadn't arrived, so DuckDB and dbt now come before it, in phase 2, and "
        "the export backfill is phase 3."
    ),
    "0002-duckdb-as-warehouse.md": (
        "DuckDB arrives in phase 2, on the API plays, before the export in phase 3."
    ),
    "0003-full-refresh-export-loader.md": (
        "The export upload and the export loader are both in phase 3, after DuckDB and dbt "
        "in phase 2."
    ),
    "0004-api-first-mvp.md": (
        "The export is uploaded and loaded in phase 3, after the warehouse and dbt in phase "
        "2, and the dashboard stays in phase 4."
    ),
    "0005-cloud-sync-in-phase-1.md": (
        "The warehouse and dbt come in phase 2, before the export in phase 3."
    ),
    "0007-album-as-its-own-dimension.md": (
        "`dim_album` is built in phase 2 from the API plays, and the export-only albums join "
        "it in phase 3, after the track lookups."
    ),
    "0009-artists-only-through-bridges.md": (
        "The bridges are built in phase 2 from the API plays, and the export-only tracks get "
        "their bridge rows in phase 3, after the track lookups."
    ),
    "0010-playlist-as-its-own-dimension.md": (
        "`raw.playlists_api`, `stg_playlists` and `dim_playlist` are built in phase 2, not "
        "phase 3."
    ),
    ADR_0014: "The export that fills the gaps is uploaded and loaded in phase 3, not phase 2.",
    ADR_0016: "The export that fills the gaps is uploaded and loaded in phase 3, not phase 2.",
    ADR_0018: "The export that fills the gaps is uploaded and loaded in phase 3, not phase 2.",
}
# The older ADRs whose phase statements still hold under ADR 0020, so they gained nothing.
NOT_POINTED_TO_ADR_0020 = (
    "0001-no-app-database.md",
    "0006-sync-keeps-no-cursor.md",
    "0008-sync-fetches-playlist-details.md",
    "0011-count-plays-not-minutes.md",
    "0012-uploads-are-as-delivered-and-write-once.md",
    "0013-sync-workflow-uses-repo-secrets.md",
    ADR_0015,
    ADR_0017,
)


def test_adr_0020_puts_duckdb_and_dbt_before_the_export_and_every_doc_follows_it():
    adr = _read(f"docs/adr/{ADR_0020}")
    assert adr.startswith("# 0020: DuckDB and dbt before the export\n")
    header = _header(ADR_0020)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-16" in header
    (changes,) = [line for line in header if line.startswith("- **Changes:**")]
    assert f"[ADR 0019]({ADR_0019})" in changes

    # What ADR 0019 assumed, and why its order couldn't work.
    context = _section(adr, "## Context")
    for fact in (
        "put the export upload in phase 2, before DuckDB and dbt in phase 3",
        "It said the lifetime export had been requested and had arrived, but it hadn't.",
        "a separate package from Spotify's account data",
        "can take up to 30 days",
        "So phase 2 couldn't finish until Spotify delivered it, and nothing after it could "
        "start.",
    ):
        assert fact in context, fact

    # The swap: phases 2 and 3 trade places, and the rest stands.
    decision = _section(adr, "## Decision")
    named = re.findall(r"^(\d)\. \*\*([^*]+):\*\*", decision, re.MULTILINE)
    assert named == [("2", "DuckDB and dbt"), ("3", "Export backfill")]
    (phase_2,) = [line for line in decision.splitlines() if line.startswith("2. ")]
    for piece in ("`raw.plays_api`", "`raw.playlists_api`", "staging", "marts", "API plays"):
        assert piece in phase_2, piece
    assert "export" not in phase_2
    (phase_3,) = [line for line in decision.splitlines() if line.startswith("3. ")]
    for piece in (
        "the fake export",
        "the upload permission",
        "the uploader",
        "the real upload",
        "`raw.plays_export`",
        "the union into `stg_plays`",
        "the track lookups",
        "the marts rebuilt on the whole history",
    ):
        assert piece in phase_3, piece
    assert "Phases 1, 4 and 5 are unchanged." in decision
    assert "so it arrives before phase 3 starts" in decision

    # The reasons are mine, in the first person, and the repo is public.
    why = _section(adr, "## Why")
    for reason in (
        "Phase 2 as planned waits on Spotify, and DuckDB and dbt don't need the export",
        "so I can build them while I wait",
        "The dashboard still comes after the export, so I still build it once, on the "
        "whole history.",
        "adds to them rather than redesigning them",
        "a second raw table, a union in `stg_plays`, new columns and the lookups",
        "The grain doesn't change.",
    ):
        assert reason in why, reason
    for personal in ("employer", "employment", "career", "interview", "boss", "workplace"):
        assert not re.search(rf"\b{personal}\b", adr, re.IGNORECASE), personal
    assert "arn:aws" not in adr
    assert not re.search(r"\d{12}", adr)
    assert "http" not in adr

    alternatives = _section(adr, "## Alternatives considered")
    wait = _bullet(
        alternatives,
        "Keep the order and build the export steps that don't need the real file, then wait:",
    )
    assert "still end waiting on Spotify" in wait
    alongside = _bullet(alternatives, "Keep the numbers and run phase 3 alongside phase 2:")
    assert "neither phase could finish" in alongside
    assert len(re.findall(r"^- \*\*", alternatives, re.MULTILINE)) == 2

    consequences = _section(adr, "## Consequences")
    for fact in (
        "The marts are built on the API plays first, in phase 2, then rebuilt with the export "
        "in phase 3.",
        "The track lookups move with the export to phase 3",
        "`make load` for the API's tables is phase 2, step 2.",
        "ADR 0019's statement that the export had arrived was wrong.",
        "Older ADRs whose ADR 0019 pointer now names the wrong phase gain a second pointer, "
        "to this one: ADRs 0002, 0003, 0004, 0005, 0007, 0009 and 0010.",
        "So do ADRs 0014, 0016 and 0018, which say the phase 2 export fills a gap.",
    ):
        assert fact in consequences, fact

    assert re.search(
        rf"^- \[0020\]\({re.escape(ADR_0020)}\): DuckDB and dbt come before the export",
        _read(ADR_INDEX),
        re.MULTILINE,
    )

    # ADR 0019 is as written apart from its pointer here, and so is every ADR that gained
    # one: each pointer is one sentence and the last line of the header, straight after
    # the line it corrects. The fingerprints of the older ADRs, which leave out pointer
    # lines, are in the tests of ADRs 0018 and 0019 and the one after this.
    assert _without_pointers(ADR_0019) == (
        "c37175d680ae26000c85ff789f1d99aabb4f03c848ca53e9b08ab9522263429a"
    )
    corrects = {
        ADR_0019: "- **Changes:** ",
        ADR_0014: f"- **Changed by:** [ADR 0018]({ADR_0018}). ",
        ADR_0016: f"- **Changed by:** [ADR 0018]({ADR_0018}). ",
        ADR_0018: "- **Changes:** ",
    }
    for name, said in POINTED_TO_ADR_0020.items():
        # ADR 0027's pointer came later and sits below this one, on ADR 0003 only.
        older = _header_before_adr_0027(name)
        assert "- **Status:** accepted" in older, name
        assert older[-1] == ADR_0020_POINTER + said, name
        assert [line for line in older if line.startswith(ADR_0020_POINTER)] == [older[-1]]
        assert said.endswith(".") and len(_sentences(said)) == 1, name
        follows = corrects.get(name, f"- **Changed by:** [ADR 0019]({ADR_0019}). ")
        assert older[-2].startswith(follows), name
    for name in NOT_POINTED_TO_ADR_0020:
        assert ADR_0020 not in _read(f"docs/adr/{name}"), name
    older_adrs = {path.name for path in (ROOT / "docs" / "adr").glob("00[01]*.md")}
    older_adrs.discard("0000-template.md")
    assert older_adrs == set(POINTED_TO_ADR_0020) | set(NOT_POINTED_TO_ADR_0020)
    # The fingerprints leave out every `Changed by` line, wherever it sits, so a pointer
    # is only allowed in the header: one in the body would change an ADR unseen.
    for path in sorted((ROOT / "docs" / "adr").glob("00*.md")):
        body = path.read_text(encoding="utf-8").partition("\n## ")[2]
        assert "- **Changed by:**" not in body, path.name

    # The index says what ADR 0020 decided, and that ADR 0004's backfill moved with it.
    index = _read(ADR_INDEX)
    assert (
        f"- [0020]({ADR_0020}): DuckDB and dbt come before the export, which hadn't arrived. "
        "Phase 2 builds the warehouse and the marts on the API plays, and phase 3 is the "
        "export backfill."
    ) in index.splitlines()
    (row_0004,) = [line for line in index.splitlines() if line.startswith("- [0004]")]
    assert row_0004.endswith("The export is a backfill, in phase 3 since ADR 0020.")

    # The roadmap: exactly the five rows, in the new order, each linking its spec.
    roadmap = _read(PHASES_INDEX)
    rows = [line for line in roadmap.splitlines() if re.match(r"\| \d\. ", line)]
    assert [line.split("|")[1].strip() for line in rows] == [
        "1. Scheduled sync",
        "2. DuckDB and dbt",
        "3. Export backfill",
        "4. Dashboard",
        "5. Photos and Google Timeline",
    ]
    assert [row for row, _ in ROADMAP] == [line.split("|")[1].strip() for line in rows]
    specs = next(line for line in roadmap.splitlines() if line.startswith("The specs: "))
    for row, spec in ROADMAP:
        assert len(_table_row(roadmap, row)) == 3, row
        assert f"]({spec.removeprefix('docs/phases/')})" in specs, spec
        assert (ROOT / spec).is_file(), spec
    assert f"([ADR 0020](../adr/{ADR_0020}))" in roadmap

    # The two specs were moved, not copied: the old names are gone and nothing links one.
    moved = ("phase-2-export-to-s3.md", "phase-3-duckdb-and-dbt.md")
    for name in moved:
        assert not (ROOT / "docs" / "phases" / name).exists(), name
    for path, text in _tracked_texts():
        for name in moved:
            assert name not in text, f"{path}: {name}"

    # Each spec's title, and the finish line it ends on.
    finish = {
        PHASE_1: (
            "# Phase 1: scheduled sync",
            "The scheduled sync has run for a week without me touching it, with my laptop off "
            "for part of it, and the clean-up has removed the fallback workflow and its secrets.",
        ),
        PHASE_2: (
            "# Phase 2: DuckDB and dbt",
            "From a fresh clone, `make setup && make fake && make all` builds every model from "
            "fake API data. The real marts hold every play since the first sync.",
        ),
        PHASE_3: (
            "# Phase 3: export backfill",
            "Every audio file of the real export is in the raw zone with no `ip_addr`, uploaded "
            "once after a dry run, and the runbook's check confirms both. From a fresh clone, "
            "`make setup && make fake && make all` builds every model from fake API data and "
            "a fake export. The real marts reach back to the export's first play.",
        ),
        PHASE_4: (
            "# Phase 4: dashboard",
            "Yesterday's plays appear on the public dashboard with no manual steps, and it "
            "shows what I played in June 2022.",
        ),
        PHASE_5: (
            "# Phase 5: photos and Google Timeline",
            "The day view shows where I was, what I played and my photos, with a map.",
        ),
    }
    for spec, (title, done_when) in finish.items():
        text = _read(spec)
        assert text.splitlines()[0] == title, spec
        assert _section(text, "## Done when").strip() == done_when, spec
        assert "**Estimate:**" not in text, spec
        if spec != PHASE_5:
            scope = _section(text, "## Scope")
            assert "| Step | Deliverable | Acceptance criteria |" in scope, spec
    assert "export" not in _section(_read(PHASE_2), "## Done when")

    # Phase 2 builds the warehouse on the API plays alone, and asks for the export now so
    # it is there for phase 3.
    phase_2 = _read(PHASE_2)
    assert f"([ADR 0020](../adr/{ADR_0020}))" in phase_2
    scope = _section(phase_2, "## Scope")
    steps = ["Skeleton", "Load", "Staging", "Marts"]
    assert [_table_row(scope, str(n))[1] for n in range(1, 5)] == steps
    assert len(re.findall(r"^\| \d+ \|", scope, re.MULTILINE)) == len(steps)
    assert "export" not in scope.lower()
    load = _table_row(scope, "2")[2]
    for phrase in (
        "`make load` builds `raw.plays_api` and `raw.playlists_api` from the raw zone",
        "safe to re-run",
        "my laptop's read-only role",
        "flagged as a possible gap",
    ):
        assert phrase in load, phrase
    staging = _table_row(scope, "3")[2]
    for phrase in ("`stg_plays` from the API plays", "UTC timestamps", "(`date_nz`)"):
        assert phrase in staging, phrase
    assert "`stg_playlists`" in staging
    marts = _table_row(scope, "4")[2]
    for mart in (
        "`int_sessions`",
        "`fct_plays`",
        "`fct_sessions`",
        "`dim_date`",
        "`dim_playlist`",
        "`mart_monthly_top`",
        "the track, album and artist dimensions and bridges",
    ):
        assert mart in marts, mart
    assert (
        "Request the export now, if it hasn't been requested yet, so it arrives before phase "
        "3 starts ([runbook](../runbooks/request-spotify-export.md))."
    ) in _section(phase_2, "## During this phase")
    limits = _section(phase_2, "## Known limits")
    first_plays = _bullet(limits, "First plays.")
    assert "Until phase 3 loads the export" in first_plays
    assert "the dashboard comes after phase 3" in first_plays
    for lead in ("Freshness.", "One writer."):
        assert _bullet(limits, lead), lead
    questions = _section(phase_2, "## Open questions")
    # ADR 0021 answered where the repeats are removed, ADR 0022 whether `make load` reads
    # S3 directly, and the first real load what the key of a play is. Their tests check
    # that those questions left.
    assert "Does `played_at` mark the start or the end of a play?" in questions
    for question in ("earliest `ts`", "exact duplicate", "lookups' responses", "quiet hours"):
        assert question not in questions, question
    out_of_scope = _section(phase_2, "## Out of scope").splitlines()
    (export,) = [line for line in out_of_scope if line.startswith("- The export")]
    for piece in ("(phase 3)", "`raw.plays_export`", "the union in `stg_plays`", "track lookups"):
        assert piece in export, piece

    # Phase 3: the export's upload first, then its load, the union, the lookups and the
    # marts rebuilt, in that order, so the lookups run before the marts that need them.
    phase_3 = _read(PHASE_3)
    assert f"([ADR 0020](../adr/{ADR_0020}))" in phase_3
    assert (
        "**Goal:** the lifetime extended streaming history in the S3 raw zone with no "
        "`ip_addr`, loaded beside the API plays, so the marts reach back to my first play."
    ) in phase_3.splitlines()
    for phrase in (
        "loading it adds it to the warehouse [phase 2](phase-2-duckdb-and-dbt.md) built",
        "The bucket is storage, so `ip_addr` is dropped before the upload, not at load time.",
    ):
        assert phrase in phase_3, phrase
    scope = _section(phase_3, "## Scope")
    steps = [
        "A fake export",
        "An upload permission",
        "The uploader",
        "Upload",
        "Load the export",
        "The union",
        "Track lookups",
        "Marts rebuilt",
    ]
    assert [_table_row(scope, str(n))[1] for n in range(1, 9)] == steps
    assert len(re.findall(r"^\| \d+ \|", scope, re.MULTILINE)) == len(steps)
    assert "made-up `ip_addr`" in _table_row(scope, "1")[2]
    permission = _table_row(scope, "2")[2]
    for phrase in ("one export prefix only", "no delete and no overwrite", "Terraform"):
        assert phrase in permission, phrase
    uploader = _table_row(scope, "3")[2]
    for phrase in (
        "(`EXPORT_GLOB`)",
        "drops `ip_addr` from every record before anything leaves the laptop",
        "Each file otherwise goes up as delivered",
        "It runs dry by default",
        "the file count, total size and estimated monthly cost",
        "uploads only with a confirm flag",
        # It said "A name already taken fails." until the uploader was built. That file's
        # upload does fail, and the run goes on: the uploader's own test holds the rest.
        "A name already taken is never overwritten: S3 refuses that file's upload, and the "
        "uploader counts it as already there and goes on, so a run that stopped part-way is "
        "finished by running it again.",
    ):
        assert phrase in uploader, phrase
    assert "A name already taken fails" not in phase_3
    upload = _table_row(scope, "4")[2]
    assert "uploaded once after a dry run" in upload
    assert "no object holds `ip_addr`" in upload
    load = _table_row(scope, "5")[2]
    assert (
        "`make load` also builds `raw.plays_export` as a full refresh "
        "([ADR 0003](../adr/0003-full-refresh-export-loader.md))"
    ) in load
    assert "re-running gives identical row counts, and `ip_addr` is already gone." in load
    assert "Data profiled: date range, podcast share, nulls" in load
    union = _table_row(scope, "6")[2]
    for phrase in (
        "the export and the API unioned",
        "the export wins where they overlap",
        "`ms_played`, skips and the 30-second stream flag come from the export",
        "podcasts are filtered out",
    ):
        assert phrase in union, phrase
    lookups = _table_row(scope, "7")[2]
    for phrase in ("`make enrich`", "`GET /tracks/{id}`", "`raw.tracks`", "separate from the"):
        assert phrase in lookups, phrase
    assert "backs off on a 429" in lookups
    rebuilt = _table_row(scope, "8")[2]
    for phrase in (
        "`dim_date` starts at the export's first play",
        "the export-only tracks get their albums and bridge rows",
        "([ADR 0011](../adr/0011-count-plays-not-minutes.md))",
    ):
        assert phrase in rebuilt, phrase
    assert "So the lookups run before the marts are rebuilt." in (
        _section(phase_3, "## How the track lookups work")
    )
    before = _section(phase_3, "## Before starting")
    assert "([runbook](../runbooks/request-spotify-export.md))" in before
    assert "It must be requested after the sync started, so the two overlap" in before
    questions = _section(phase_3, "## Open questions")
    for question in (
        "What prefix and file layout does the export get in the bucket?",
        "`conn_country`",
        "What happens to the downloaded original, which still holds `ip_addr`, after the "
        "upload?",
        "a separate upload role",
        "What does the export's earliest `ts` look like?",
        "Are there exact duplicate plays",
        "Where do the lookups' responses land?",
        f"during the sync's quiet hours, from {QUIET_HOURS} Auckland time",
        "Does `played_at` mark the start or the end of a play?",
        "([phase 2's question](phase-2-duckdb-and-dbt.md#open-questions))",
    ):
        assert question in questions, question

    # CLAUDE.md: the current phase, the phase paragraph and the folder map follow. The
    # Notion phase pages are still one per phase. The privacy rules are pinned word for
    # word in the ADR 0019 test, so a change here that touched them would fail there.
    instructions = _read("CLAUDE.md")
    assert "**Current phase: 4 (dashboard).**" in instructions
    assert "**Current phase: 3 (export backfill).**" not in instructions
    assert "export to S3" not in instructions
    context = _section(instructions, "## Project context")
    assert (
        f"([ADR 0019](docs/adr/{ADR_0019}), [ADR 0020](docs/adr/{ADR_0020}))" in context
    )
    for phrase in (
        "The warehouse and dbt come in phase 2, on the API plays.",
        "In phase 3 the export lands in the same bucket and joins the warehouse.",
        "The dashboard comes in phase 4.",
    ):
        assert phrase in context, phrase
    folders = _section(instructions, "## Folder map")
    assert "transform/     dbt project: staging, intermediate, marts, tests (phase 2)" in folders
    (pages,) = [line for line in instructions.splitlines() if line.startswith("- **Phase pages**")]
    for name in ("`Phase 1: Scheduled sync`", "`Phase 4: Dashboard`"):
        assert name in pages, name
    assert "- The export's `ip_addr` field must be dropped before upload and never stored." in (
        _section(instructions, "## Privacy rules").splitlines()
    )

    # ADR 0019 said the export had arrived, and it hadn't. No doc but the ADRs says that
    # anything has arrived, however it is put. These are the only past-tense uses, and
    # none is about the export.
    not_the_export = (
        "exactly as it arrived",  # the API's answer, saved as delivered
        "never arrived",  # the morning's first sync run, in the heartbeat runbook
        "which hadn't arrived",  # the ADR index, on why ADR 0020 was needed
    )
    for path in [*_non_adr_docs(), ROOT / ".env.example"]:
        text = path.read_text(encoding="utf-8")
        for phrase in not_the_export:
            text = text.replace(phrase, "")
        assert not re.search(r"\barrived\b", text, re.IGNORECASE), path.relative_to(ROOT)


def test_every_other_doc_names_the_adr_0020_phase_of_each_piece_it_mentions():
    # The ADR 0020 test pins the specs' steps and CLAUDE.md, and the diagram test the
    # diagrams. These are the sentences in the other docs that say which phase builds a
    # piece, so moving a piece back to an old phase in any one of them fails here.
    roadmap = _read(PHASES_INDEX)
    for row, phrases in {
        "1. Scheduled sync": ("EventBridge Scheduler + Lambda", "the clean-up has removed"),
        "2. DuckDB and dbt": ("`make load` (API)", "fresh clone", "since the first sync"),
        "3. Export backfill": (
            "with `ip_addr` dropped",
            "after a dry run",
            "loaded and unioned with the API plays",
            "track lookups",
            "with no `ip_addr`",
            "reach back to my first play",
        ),
        "4. Dashboard": ("MotherDuck", "Dagster", "public dashboard", "June 2022"),
        "5. Photos and Google Timeline": ("Photo metadata", "places and trips", "with a map"),
    }.items():
        cells = " | ".join(_table_row(roadmap, row))
        for phrase in phrases:
            assert phrase in cells, f"{row}: {phrase}"

    pinned = {
        PHASE_1: (
            "comes from the export, which [phase 3](phase-3-export-backfill.md) uploads to the "
            "same raw zone",
            "Why the warehouse and dbt come in phase 2, before the export in phase 3: "
            f"[ADR 0020](../adr/{ADR_0020}).",
            "flagged as a possible gap by `make load` (phase 2)",
            "The phase 3 export fills these gaps.",
            "(phase 3 uploads it to S3 and loads it)",
            "- DuckDB, dbt and `make load` (phase 2).",
            "[phase 2's](phase-2-duckdb-and-dbt.md#open-questions)",
        ),
        PHASE_3: ("Each file otherwise goes up as delivered, as the sync's responses do.",),
        PHASE_4: (
            "[Phase 2](phase-2-duckdb-and-dbt.md) builds the marts and "
            "[phase 3](phase-3-export-backfill.md) adds the export to them, so the dashboard "
            "is built once, on the whole history",
            "([phase 3](phase-3-export-backfill.md#how-the-track-lookups-work))",
        ),
        "docs/runbooks/request-spotify-export.md": (
            "The export is phase 3's input: phase 3 uploads it to the S3 raw zone and loads it",
            "**When to ask:** during phase 2, after the sync has started, so it arrives before "
            "phase 3 starts.",
            "Spotify says up to 30 days; it's usually a few days.",
            # The runbook's last step was one sentence, "Run the uploader dry first (phase
            # 3, step 3) ... then upload with the confirm flag (phase 3, step 4)", until
            # the uploader was built. It is numbered steps now, which name the same two
            # steps of the phase. Their own test is further down.
            "The uploader is `make upload` (phase 3, step 3).",
            "The real upload is done once (phase 3, step 4).",
            "It drops `ip_addr` before anything leaves the laptop",
        ),
        "docs/runbooks/aws-setup.md": (
            "Needed once, in phase 1, step 2,",
            "anything older is gone until the phase 3 export",
            "(the export in phase 3, photos in phase 5)",
        ),
        "docs/runbooks/heartbeat-setup.md": (
            "a possible gap in `make load` (phase 2), and the phase 3 export fills them",
        ),
        "docs/runbooks/spotify-api-setup.md": ("The sync is a phase 1, step 3 deliverable.",),
        "dashboard/README.md": (
            "Evidence site, set up in phase 4, step 1, after phases 2 and 3 build the marts on "
            "the whole history.",
            "Phase 3 loads the export before the dashboard is built",
        ),
        "docs/data-sources.md": (
            "Phase 2 loads the API plays into the warehouse, and phase 3 uploads the export to "
            "the same raw zone and loads it as the backfill",
            "## Spotify extended streaming history (export, phase 3)",
            "Spotify says it can take up to 30 days to arrive",
            "Phase 4's MusicBrainz genre fallback looks recordings up by it.",
            "`ip_addr` (dropped by the uploader before anything leaves the laptop, and never "
            "stored)",
            "the union in `stg_plays` (phase 3)",
        ),
        "docs/data-model.md": (
            "| `raw.plays_export` | One record in the newest delivery of the export: a track, "
            "a podcast episode or an audiobook chapter | Phase 3, step 5 |",
            "| `raw.tracks` | One lookup answer per track that only the export has "
            "| Phase 3, step 7 |",
            "| `dim_track` | One track | Phase 2, step 4 |",
            "| `dim_album` | One album release | Phase 2, step 4 |",
            "| `dim_artist` | One artist | Phase 2, step 4 |",
            "| `bridge_track_artist` | One track–artist pair | Phase 2, step 4 |",
            "| `bridge_album_artist` | One album–artist pair | Phase 2, step 4 |",
            # "before the marts are rebuilt in step 8" until step 8 was built (ADR 0033).
            "The track lookups in phase 3, step 7, give them their ISRC, album and artists, "
            "and since step 8 the catalogue reads the answers",
            "## Target star schema (phases 2 and 3, with phase 4's `dim_artist` snapshot)",
        ),
        "docs/architecture.md": (
            "after phase 2 builds the warehouse on the API plays, phase 3 uploads the export to "
            "the raw zone and loads it",
            "The export's uploader (phase 3) drops `ip_addr`",
            "the export loader (phase 3) is a full refresh",
            "the export joins them in phase 3",
            "DuckDB from phase 2",
            "It moves to MotherDuck at the end of phase 4.",
            "dbt models from phase 2",
            "An Evidence dashboard, in phase 4,",
            "`make load`, built in phase 2,",
            "From phase 3 it loads the export's files the same way",
            "At the end of phase 4, Dagster replaces the manual load",
            "| Warehouse | None | `data/listening.duckdb` (phase 2) | Then MotherDuck |",
        ),
        "README.md": (
            "> Status: **Phase 4 (dashboard)** in progress.",
            "DuckDB, Parquet and dbt in phase 2; Evidence in phase 4, then MotherDuck and "
            "Dagster as its extras.",
            "built in phase 2 and rebuilt with the export in phase 3, with the `dim_artist` "
            "snapshot added in phase 4",
            "then run `make all` to load and build",
            "uploaded to the bucket in phase 3",
        ),
        ".env.example": (
            "# The DuckDB file the loader writes and dbt builds in (phase 2).",
            # "(not needed yet)" until the uploader was built: `make upload` reads the block.
            "# Phase 3: the export upload, `make upload`.",
            "# Phase 4: the cloud warehouse (not needed yet).",
        ),
    }
    for path, phrases in pinned.items():
        text = _read(path)
        for phrase in phrases:
            assert phrase in text, f"{path}: {phrase}"

    # A diagram box names the phase that first builds it, so a box that later phases add
    # to says what each one adds.
    for path in ("README.md", "docs/architecture.md"):
        text = _read(path)
        assert 'LOAD["make load (P2)<br/>API, then the export (P3), safe to re-run"]' in text
        assert (
            'R["raw (P2)<br/>plays_api; from P3: plays_export, tracks;<br/>'
            'from P4: artists, weather"]'
        ) in text, path
    sketch = json.loads(_read("docs/architecture.excalidraw"))
    labels = [element["text"] for element in sketch["elements"] if element["type"] == "text"]
    assert (
        "raw (P2)\nplays_api; from P3:\nplays_export, tracks;\nfrom P4: artists, weather"
    ) in labels

    # Every line outside the ADRs that names `ip_addr` says it is dropped, gone or not
    # there, or that the downloaded original still holds it. None says a file keeps it.
    kept_out = ("drop", "no `ip_addr`", "no object holds", "already gone", "made-up", "still holds")
    for path in [*_non_adr_docs(), ROOT / ".env.example"]:
        for line in path.read_text(encoding="utf-8").splitlines():
            if "ip_addr" in line:
                assert any(word in line for word in kept_out), f"{path.relative_to(ROOT)}: {line}"

    # What the docs said under ADR 0019, before the swap. No doc outside the ADRs and the
    # retros says any of it now.
    before_the_swap = (
        "phase 2 export",
        "export in phase 2",
        "export, phase 2",
        "export (phase 2)",
        "uploader (phase 2)",
        "phase 2 uploads",
        "phase 2's input",
        "uploader dry first (phase 2",
        "`make load` (phase 3)",
        "`make load` uses from phase 3",
        "`make load`, built in phase 3",
        "duckdb from phase 3",
        "dbt models from phase 3",
        "dbt in phase 3",
        "(phase 3) | then motherduck",
        "phase 3 builds the marts",
        "built in phase 3",
        "(p2)<br/>lifetime",
        "uploader (p2)",
        "make load (p3)",
        "(p3)<br/>stg_plays",
        "make (p3)",
    )
    for path in [*_non_adr_docs(), ROOT / ".env.example"]:
        if "retros" in path.parts:
            continue
        text = path.read_text(encoding="utf-8").lower()
        for phrase in before_the_swap:
            assert phrase not in text, f"{path.relative_to(ROOT)}: {phrase}"

    # Phase 2 builds the warehouse on the API plays alone, anywhere in its spec, not only
    # in its scope: the export's table, the union and the lookups may appear only in what
    # it leaves out.
    phase_2 = _read(PHASE_2)
    rest = phase_2.replace(_section(phase_2, "## Out of scope"), "")
    for word in ("`raw.plays_export`", "union", "track lookup", "`make enrich`", "`raw.tracks`"):
        assert word not in rest, word
    assert "## How the track lookups work" not in phase_2

    # The privacy rule moved from load time to before the upload. No doc but the ADRs may
    # tie `ip_addr` to load time again, except to say it is not dropped then.
    at_load = re.compile(r"ip_addr[^.]{0,80}(?<!not )at load time", re.IGNORECASE)
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        assert not at_load.search(text), path.relative_to(ROOT)
    assert not at_load.search(_read(".env.example"))


def test_adrs_0014_to_0016_are_as_written_apart_from_their_changed_by_pointers():
    # An older ADR is history: a later one may add a `Changed by` pointer to its header and
    # nothing else (ADR 0018 did, and so did the clean-up of ADR 0016 on ADR 0017). Each
    # fingerprint is of the file with its pointer lines left out, so a new pointer passes
    # and any other edit fails. The tests above pin what the pointers themselves say, and
    # the test of ADR 0019 holds the fingerprints of every other older ADR.
    #
    # The clean-up removed the sync's workflow, which the older ADRs describe as running.
    # They are left as they were. ADR 0016 owns the clean-up, so its fingerprint is of the
    # file after the clean-up was dated on its Cutover line and in its "The old path"
    # bullet. The last test in this file pins both.
    as_written = {
        ADR_0014: "70720d41067e42acd547abb934dccd2034a5b3824e0647c3be3106bc3f32c21c",
        ADR_0015: "73988403b7673f875a37337708d43096b5a2d2a540df890ac9bf7dba1806a310",
        ADR_0016: "006c24782505db90606f872bae1baf998bd175d5e611c24f05d7e3448eacbb9c",
    }
    for name, fingerprint in as_written.items():
        assert _without_pointers(name) == fingerprint, name


def test_no_markdown_file_names_an_account_an_arn_or_an_inbox():
    # The repo is public. An AWS account ID is 12 digits, and an ARN and the raw bucket's
    # name both carry one. No doc needs an email address either: the alert inbox lives in
    # the untracked tfvars file. A longer run of digits, such as a timestamp in
    # milliseconds, is not an account ID.
    checked = [(name, text) for name, text in _tracked_texts() if name.endswith(".md")]
    assert len(checked) > 20
    for name, text in checked:
        assert not re.search(r"(?<!\d)\d{12}(?!\d)", text), name
        assert "arn:aws" not in text, name
        assert not re.search(r"[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", text), name


def _names_the_account_or_an_inbox(text: str) -> list[str]:
    """What in a lowercased text looks like an account ID, an ARN or an email address."""
    found = re.findall(r"(?<!\d)\d{12}(?!\d)", text)
    found += re.findall(r"arn:aws[a-z0-9:/_-]*", text)
    found += re.findall(r"[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", text)
    return found


def test_no_other_tracked_file_names_an_account_an_arn_or_an_inbox():
    # The test above reads the docs and the infra test reads `infra/`. This one reads the
    # rest of what git tracks: the workflow, the env template, the Makefile and the code.
    # The tests are left out, because they spell out made-up leaks to prove the checks,
    # and so is the lock file, which is hashes and package URLs.
    # One 12-digit number is not an account: the date the Makefile stamps on every file
    # in the zip, so that two builds of the same code are the same bytes.
    # The dashboard's lock file is read too, apart from its "deprecated" lines: those are
    # notes npm's registry carries from a package's author, and one gives the author's
    # own address. Everything else in it is package names, versions, URLs and hashes.
    build_date = "touch -t 200001010000"
    npm_lock = "dashboard/package-lock.json"
    checked = [
        (name, text)
        for name, text in _tracked_texts()
        if not name.endswith(".md")
        and not name.startswith(("infra/", "tests/"))
        and name != "uv.lock"
    ]
    assert len(checked) > 10
    names = {name for name, _ in checked}
    assert {".github/workflows/ci.yml", ".env.example", "Makefile", npm_lock} <= names
    assert any(name.startswith("ingestion/") for name in names)
    for name, text in checked:
        if name == "Makefile":
            assert text.count(build_date) == 1
            text = text.replace(build_date, "")
        if name == npm_lock:
            text = "\n".join(
                line for line in text.splitlines() if not line.lstrip().startswith('"deprecated": ')
            )
        assert not _names_the_account_or_an_inbox(text), name

    # The check catches what it is for, and leaves a timestamp in milliseconds alone.
    for leak in (
        "role-to-assume: arn:aws:iam::123456789012:role/backtrack-sync",
        "raw_bucket=example-123456789012-us-east-1-an",
        "alert_email=someone@example.org",
    ):
        assert _names_the_account_or_an_inbox(leak), leak
    assert not _names_the_account_or_an_inbox("played_at_ms = 1765843200000")


def test_no_tracked_file_still_gives_the_quiet_hours_that_ended_at_7_am():
    # The pause was first written to end at 7 am and was moved to 8 am before it merged.
    # The tests above pin the sentences that give the new times. This one catches an old
    # time in a sentence or a comment none of them pins, such as the Terraform's comments.
    # ADR 0018 keeps one line of dated history that says what I first asked for, and that
    # line is the only place the old hours may stand.
    history = "i asked for the pause on 2026-12-14, from 2 am to 7 am"
    old = (
        "2 am to 7 am",
        "7:17 am",
        "8:47 am",
        "0-1,7-23",
        "0-12,18-23",
        "38 runs",
        "2-to-7-am",
        "2_to_7_am",
    )
    checked = 0
    for name, text in _tracked_texts():
        if name == f"docs/adr/{ADR_0018}":
            lines = text.splitlines()
            assert sum(line.startswith(history) for line in lines) == 1
            text = "\n".join(line for line in lines if not line.startswith(history))
        checked += 1
        for phrase in old:
            assert phrase not in text, f"{name}: {phrase}"
    assert checked > 20


def test_every_doc_that_gives_the_run_times_says_the_sync_pauses_from_2_to_8_am():
    worked = _quiet_hours()
    last_run, first_run = _am(worked["last_run"]), _am(worked["first_run"])
    alert = _am(worked["first_run"] + 90)
    gap = _hours_and_minutes(worked["gap"])

    # No doc outside the ADRs still gives the run times as UTC ones, in any hour.
    for path in _non_adr_docs():
        assert "past the hour (UTC)" not in path.read_text(encoding="utf-8"), path.name

    # The AWS runbook: the quiet hours have their own bullet beside the schedule's.
    runbook = _read(AWS_RUNBOOK)
    quiet = _bullet(runbook, "The quiet hours.")
    for phrase in (
        f"Nothing starts from {QUIET_HOURS}, when I'm asleep and nothing plays "
        f"([ADR 0018](../adr/{ADR_0018}))",
        f"The last run of the night is at {last_run} and the first of the morning is at "
        f"{first_run}, which makes {worked['runs_a_day']} runs a day",
        "The hours are read on Auckland's clock, the schedule's time zone",
        "Scheduler follows daylight saving in it",
        "New Zealand's clocks change at 2 am and 3 am, inside the quiet hours, so no run is "
        "skipped or doubled",
        "The alarm needs no change",
        "The heartbeat's check expects pings at the same times ([runbook](heartbeat-setup.md))",
    ):
        assert phrase in quiet, phrase
    # A late night: one run by hand before bed, with the command the runbook already
    # gives for a hand run, read from that bullet and not typed again.
    by_hand = re.search(
        r"`(aws lambda invoke [^`]+)`", _bullet(runbook, "First run, before the values are in.")
    ).group(1)
    assert "--function-name backtrack-sync" in by_hand
    late = _bullet(runbook, "A late night.")
    for phrase in (
        "If I'm still up and listening after 2 am, start one run by hand before bed",
        f"`{by_hand}`",
        f"The next run is not until {first_run}, and it sees only the last 50 plays",
        # The export that fills the gap is phase 3's since ADR 0020.
        "anything older is gone until the phase 3 export",
    ):
        assert phrase in late, phrase
    section = runbook.partition("About the schedule and alarm (PR 6):")[2]
    order = ("What starts the function.", "The quiet hours.", "A late night.", "The schedule's")
    places = [section.index(f"- **{lead}") for lead in order]
    assert places == sorted(places)
    assert "At the next :17 or :47 outside the quiet hours" in (
        _bullet(runbook, "The first scheduled run.")
    )
    stopped = _bullet(_section(runbook, "## If something looks wrong"), "The schedule stopped:")
    assert f"or at {alert} if the {first_run} run is the one that never came" in stopped

    # The heartbeat runbook: the check's settings are the ADR's, a silent night is normal,
    # and an alert in the morning has its own meaning.
    heartbeat = _read("docs/runbooks/heartbeat-setup.md")
    setup = _section(heartbeat, "## Set it up")
    (create,) = [line for line in setup.splitlines() if line.startswith("2. ")]
    for phrase in (
        "Create one check with a cron schedule",
        f"**cron expression {worked['heartbeat']}, time zone `Pacific/Auckland`, "
        "grace 90 minutes**",
        f"except from {QUIET_HOURS} ([ADR 0018](../adr/{ADR_0018}))",
        "In running hours the alert comes two hours after the last ping",
        f"After the quiet hours it comes at {alert} if the {first_run} run never arrives",
        # The free plan is not known to allow it, so the runbook asks and doesn't say.
        "Confirm when editing the check that the plan in use allows cron schedules",
        "edit that check in place, so its ping URL stays",
        "A cron check that gets more pings than it expects stays up",
    ):
        assert phrase in create, phrase
    (drill,) = [line for line in setup.splitlines() if line.startswith("5. ")]
    for phrase in (
        "90 minutes after the next time on the check's schedule passes with no ping",
        "within two hours in running hours",
        f"at {alert} after a ping in the quiet hours",
    ):
        assert phrase in drill, phrase
    assert "should arrive two hours later" not in heartbeat
    alert_section = _section(heartbeat, "## When the alert email arrives")
    opening = alert_section.strip().splitlines()[0]
    for phrase in (
        "No sync has succeeded for two hours.",
        f"An alert at {alert} means the morning's first run, at {first_run}, never arrived.",
        f"No ping from {last_run} to {first_run} is normal and raises no alert: the sync "
        f"pauses then ([ADR 0018](../adr/{ADR_0018})).",
    ):
        assert phrase in opening, phrase
    assert f"for two hours, or until {alert} when it ran in the quiet hours" in alert_section

    # The phase 1 spec: week 3's row and the known gap. The alert's promise is two hours
    # in running hours and the morning's time after the quiet ones.
    spec = _read(PHASE_1)
    sync = _table_row(_section(spec, "## Scope"), "3")[2]
    for phrase in (
        f"every 30 minutes ([ADR 0014](../adr/{ADR_0014})), except from {QUIET_HOURS} "
        f"Auckland time ([ADR 0018](../adr/{ADR_0018})), and lands each API response",
        f"for two hours ([ADR 0015](../adr/{ADR_0015})), or at {alert} when the first run "
        "after the quiet hours never arrives.",
    ):
        assert phrase in sync, phrase
    gaps = _bullet(_section(spec, "## Known limits"), "Gaps.")
    for phrase in (
        # The three hours are about a fault in running hours, so the sentence says so.
        "runs every 30 minutes outside the quiet hours, so a gap now needs the sync to stop",
        f"The sync also stops on purpose from {QUIET_HOURS} Auckland time, when I'm asleep "
        f"([ADR 0018](../adr/{ADR_0018}))",
        f"the last run is at {last_run} and the next at {first_run}, a gap of {gap}",
        f"the {first_run} run sees only the last 50 plays",
        "on a late night I start one run by hand before bed ([runbook](../runbooks/aws-setup.md))",
        f"the heartbeat's email comes at {alert} if the {first_run} run never arrives",
    ):
        assert phrase in gaps, phrase

    # The roadmap's row is a short label and is left alone. The line under the table says it.
    assert (
        f"The phase 1 sync pauses from {QUIET_HOURS}, Auckland time "
        f"([ADR 0018](../adr/{ADR_0018}))."
    ) in _read(PHASES_INDEX).splitlines()

    # The README and the architecture doc, where each says what starts the sync and when.
    # The README says it once, under Run it: its status block gives the status only.
    readme = _read("README.md")
    assert (
        f"EventBridge Scheduler starts the sync every 30 minutes, except from {QUIET_HOURS} "
        "Auckland time."
    ) in _section(readme, "## Run it")
    assert (
        f"It pauses from {QUIET_HOURS} Auckland time, when I'm asleep "
        f"([ADR 0018](adr/{ADR_0018}))."
    ) in _section(_read("docs/architecture.md"), "## Flow")

    # CLAUDE.md is the standing instructions for coding agents, so the line that gives the
    # cadence there says the pause too. An agent that reads only that file still knows.
    assert (
        f"a recently-played sync every 30 minutes ([ADR 0014](docs/adr/{ADR_0014})), except "
        f"from {QUIET_HOURS} Auckland time ([ADR 0018](docs/adr/{ADR_0018})). "
        "EventBridge Scheduler starts a Lambda function"
    ) in _read("CLAUDE.md")


def test_aws_runbook_says_how_infra_is_laid_out_and_how_to_read_a_plan_after_a_move():
    runbook = _read(AWS_RUNBOOK)
    # Its own section, between the table of pull requests and the bucket's section.
    heading = f"How `infra/` is laid out ([ADR 0017](../adr/{ADR_0017})):"
    assert heading in runbook
    assert runbook.index("| 6 | one EventBridge Scheduler schedule") < runbook.index(heading)
    rest = runbook.partition(heading)[2]
    section = rest.partition("\nAbout the bucket (PR 2):")[0]
    assert section != rest, "the layout section should end at the bucket's"

    def bullet(lead: str) -> str:
        return _bullet(section, lead)

    # The move adds nothing in AWS, so the table of what each pull request adds keeps its
    # seven rows, and the section says why it has no row of its own.
    three = bullet("Three modules.")
    for phrase in (
        "three folders under `infra/modules/`",
        "a folder of `.tf` files that the top level calls",
        "adds no row to the table above, because nothing in AWS changes",
    ):
        assert phrase in three, phrase
    # Seven rows on the day of the move. The upload role's pull request added the eighth.
    assert len(re.findall(r"^\| \d[ab]? \|", runbook, re.MULTILINE)) == 8

    # Each module's bullet names its folder and every file in it. The file the clean-up
    # removed is named nowhere in the runbook.
    for module, names in MOVED_TERRAFORM.items():
        holds = bullet(f"`{module}`")
        assert f"(`infra/modules/{module}/`)" in holds, module
        for name in names:
            assert (f"(`{name}`)" in holds) == (name != REMOVED_BY_THE_CLEAN_UP), name
    assert REMOVED_BY_THE_CLEAN_UP not in runbook

    top = bullet("The top level")
    top_level = ("main.tf", "moved.tf", "versions.tf", "providers.tf", "variables.tf", "outputs.tf")
    for name in top_level:
        assert f"`{name}`" in top, name
    for phrase in (
        "every command still runs from there",
        "one `moved` block per resource",
        "There is still one state file",
    ):
        assert phrase in top, phrase

    wiring = bullet("The wiring goes one way.")
    assert "`raw_zone` gives the bucket to `sync`" in wiring
    # Three roles since ADR 0028: the sync's two, and the upload role from `raw_zone`.
    assert (
        "`cost` gets the three roles the budget action stops: two from `sync`, and the "
        "laptop's upload role from `raw_zone`"
    ) in wiring
    assert "Nothing points back." in wiring

    init = bullet("Run `terraform init` once")
    assert "after pulling this change" in init
    assert "so Terraform registers the modules" in init

    plan = bullet("A plan after a move must show moves only.")
    for phrase in (
        'a line saying it "has moved to" its module address',
        "0 to add, 0 to change and 0 to destroy",
        "Anything to add or destroy means stop and do not apply",
        "The bucket's `prevent_destroy` does not help here",
        "so Terraform would plan the delete",
        "For every resource, reading the plan is the only check",
    ):
        assert phrase in plan, phrase
    # No count of resources: there were 32 at the move and the clean-up removed three.
    assert "32" not in section
    # The steps send a pull request that only moves resources here.
    steps = runbook.partition("For each pull request, from `infra/`:")[2].partition(
        "\nAfter PR 4,"
    )[0]
    assert 'its plan must show moves only ("How `infra/` is laid out" above)' in steps

    # The repo is public: no address, no ARN, no account ID, no inbox and no bucket name.
    assert "http" not in section
    assert "arn:aws" not in section
    assert "backtrack-raw-" not in section
    assert "@" not in section
    assert not re.search(r"\d{12}", section)

    # Outside the layout section, a moved file is named by its whole new path, and every
    # Terraform file the runbook gives a path for is there.
    module_of = {name: module for module, names in MOVED_TERRAFORM.items() for name in names}
    with_a_folder = re.findall(r"`((?:[\w.-]+/)+)([\w.-]+\.tf)`", runbook)
    assert len(with_a_folder) >= 3
    for folder, name in with_a_folder:
        if name in module_of:
            assert folder == f"infra/modules/{module_of[name]}/", f"{folder}{name}"
        assert (ROOT / folder / name).is_file(), f"{folder}{name}"
    for path in (
        "`infra/modules/raw_zone/read_role.tf`",
        "`infra/modules/sync/sync_secrets.tf`",
        "`infra/modules/sync/sync_schedule.tf`",
    ):
        assert path in runbook, path
    # The top level's files are named without a folder, so they are looked for here.
    for name in top_level:
        assert (ROOT / "infra" / name).is_file(), name


def test_no_doc_outside_the_adrs_names_a_moved_terraform_file_by_its_old_flat_path():
    # The pattern finds each old path and none of the new ones, which end the same way.
    for module, names in MOVED_TERRAFORM.items():
        for name in names:
            assert OLD_FLAT_PATH.search(f"`infra/{name}`"), name
            assert not OLD_FLAT_PATH.search(f"`infra/modules/{module}/{name}`"), name
    assert sum(len(names) for names in MOVED_TERRAFORM.values()) == 9
    # A file that did not move is not flagged, and neither are the tfvars and state files.
    for stayed in ("infra/outputs.tf", "infra/terraform.tfvars", "infra/terraform.tfstate"):
        assert not OLD_FLAT_PATH.search(stayed), stayed

    # The ADRs are left out: an earlier one is history, and ADR 0017 describes the move.
    for path in _non_adr_docs():
        found = OLD_FLAT_PATH.search(path.read_text(encoding="utf-8"))
        assert not found, f"{path.relative_to(ROOT)}: {found.group(0)}"


def test_no_doc_outside_the_adrs_says_github_schedules_the_sync():
    # The cutover took GitHub's cron off the sync (ADR 0016). A list of old wordings can't
    # catch a new one, so every sentence is read. The ADRs are left out: they record the
    # old plans. The workflows and the env template are read too, with their wrapped
    # comments joined up.
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
    assert [path.name for path in workflows] == ["ci.yml"]
    checked = [(path, path.read_text(encoding="utf-8")) for path in _non_adr_docs()]
    checked += [
        (path, _unwrapped(path.read_text(encoding="utf-8")))
        for path in (*workflows, ROOT / ".env.example")
    ]

    # The pattern finds a schedule on GitHub in the wordings the docs used before the
    # cutover and in ones they never used. It leaves alone AWS's scheduler, the function's
    # own scheduled runs and a sentence that says the workflow is gone.
    for wrong in (
        "A scheduled workflow runs the sync.",
        "It first ran on a scheduled GitHub Actions workflow.",
        "The sync workflow's cron still runs too.",
        "The GitHub Actions workflow's schedule runs beside it.",
        "GitHub disables schedules on a public repo after 60 days.",
        "GitHub is delaying or dropping scheduled runs.",
        "GitHub's cron starts a run a day.",
        "A schedule on GitHub starts the sync.",
        "The workflow runs every 30 minutes.",
        "The workflow fires every 30 minutes.",
        "GitHub starts the sync every half hour.",
        "GitHub runs the sync on a timer.",
        "GitHub triggers the sync every 30 minutes.",
        "The sync runs on a GitHub timer, every 30 minutes.",
        "The sync workflow runs on a 30-minute cron.",
        "The Actions workflow runs the sync every 30 minutes.",
        "The scheduled sync workflow starts it.",
        "The workflow cron starts it.",
        "GitHub Actions runs the sync every 30 minutes (CI).",
        "GitHub Actions runs the sync every 30 minutes until the clean-up.",
    ):
        assert GITHUB_SCHEDULE.search(wrong), wrong
        # Only the README's own sentence about the first version is about the past.
        assert _is_about_the_past(wrong) == wrong.startswith("It first ran on"), wrong
    # "Since the cutover" has to come with the schedule being gone.
    assert not _is_about_the_past("GitHub schedules the sync every 30 minutes since the cutover.")
    assert _is_about_the_past("The sync workflow's cron is gone since the cutover.")
    for fine in (
        "EventBridge Scheduler starts the function, and GitHub Actions is CI only.",
        "The next scheduled run, 30 minutes later, is the main retry.",
        "The workflow is gone: GitHub Actions runs CI only.",
        "A service outside GitHub and AWS expects a ping every 30 minutes.",
    ):
        assert not GITHUB_SCHEDULE.search(fine), fine

    markers = [marker for part in GITHUB_ACTIONS_PARTS.values() for marker in part]
    used = set()
    named = 0
    # Every problem in every file is gathered, so one run shows them all.
    problems = []
    for path, text in checked:
        name = path.relative_to(ROOT)
        # The cutover has happened, so nothing is still waiting for it.
        if "until the cutover" in text.lower():
            problems.append(f"{name}: still says 'until the cutover'")
        for sentence in _sentences(text):
            # A marker counts in any case, so it can open a sentence.
            lowered = sentence.lower()
            # Every sentence that names GitHub Actions says which part it means: CI or
            # the sync's first version.
            if "GitHub Actions" in sentence:
                named += 1
                found = [marker for marker in markers if marker.lower() in lowered]
                used.update(found)
                if not found:
                    problems.append(f"{name}: which part of GitHub Actions? {sentence.strip()}")
            # And a schedule on GitHub is only ever in the past.
            if GITHUB_SCHEDULE.search(sentence) and not _is_about_the_past(sentence):
                problems.append(f"{name}: a schedule on GitHub, as if today: {sentence.strip()}")
        # GitHub schedules nothing, so there is nothing to switch back on and no 60-day
        # rule to blame. The sync's workflow is gone, so no doc says to enable or disable it.
        for gone in ("gh workflow enable", "gh workflow disable", "GitHub disables schedules"):
            if gone in text:
                problems.append(f"{name}: still says '{gone}'")
    assert not problems, "\n".join(problems)
    # The check read real sentences, and no marker is on the list without a doc that
    # needs it.
    assert named >= 10
    assert used == set(markers)


# The words that show a sentence about the sync's workflow says it is over: it ran the sync
# first, and the clean-up removed it.
WORKFLOW_IS_GONE = (
    "first ran on",
    "ran it first",
    "ran the sync first",
    "first version of the sync",
    "workflow is gone",
    "are deleted",
    "went with the clean-up",
    "the clean-up removed",
    "the clean-up has removed",
)
# The other things a sentence outside the ADRs may mean by "workflow": CI's own file and
# its lint step, the repo's settings for workflows, and the rules on what never goes in one.
OTHER_WORKFLOW_TALK = (
    "only workflow",
    "are valid workflows",
    "lint the workflows",
    "workflow token",
    "workflows run on pull requests from forks",
    "pull_request_target",
    "never put them in github",
)
# What no sentence may say, whatever else is in it: a true clause beside one of these
# clears nothing. The wait for the clean-up and its due date, the commands that started
# the workflow or set a secret, the secret that held its role, the trigger that let it be
# started by hand, its file, and the plain claims that it still runs or stands by.
NEVER_SAID = (
    # "There were three until the clean-up removed the first" is the past, and true.
    r"until the clean-up(?! removed)",
    r"clean-up,? is due",
    r"gh workflow",
    r"gh secret",
    r"SYNC_ROLE_ARN",
    r"workflow_dispatch",
    r"sync\.yml",
    r"GitHub secrets?\b",
    r"\bActions tab\b",
    r"\b(?:start|trigger) the sync workflow\b",
    r"\bis the fallback\b",
    r"\bworkflow (?:still|also)\b",
    r"\b(?:still|also) runs the sync\b",
)
# The words that show a sentence about a fallback means phase 4's MusicBrainz genres.
GENRE_FALLBACK = ("musicbrainz", "fallback genres", "genre fallback", "the gaps spotify leaves")


def _diagram_labels(text: str) -> list[str]:
    """The text of each label in an Excalidraw file, which is JSON on a few long lines."""
    return re.findall(r'"(?:text|originalText)": "((?:[^"\\]|\\.)*)"', text)


def _what_still_says_the_workflow_exists(name: str, text: str) -> list[str]:
    """Each way one file's text still treats the sync's workflow, or its secrets, as there."""
    problems = []
    # What a sentence that names GitHub Actions may be about: CI or the sync's first
    # version. The last marker is the sync's own note on the variables CI sets.
    parts = [marker.lower() for part in GITHUB_ACTIONS_PARTS.values() for marker in part]
    parts += [*WORKFLOW_IS_GONE, "github actions sets both ci"]
    # Comments are wrapped by hand, so they are joined up before anything is looked for.
    text = _unwrapped(text)
    for gone in NEVER_SAID:
        if re.search(gone, text, re.IGNORECASE):
            problems.append(f"{name}: still says what matches '{gone}'")
    # A diagram is JSON on a few long lines, so each of its labels is judged alone.
    # Everything else is cut into sentences.
    units = _diagram_labels(text) if name.endswith(".excalidraw") else _sentences(text)
    for sentence in units:
        lowered = sentence.lower()
        said = sentence.strip()
        # A workflow is named only as something that is gone, or as one of CI's own things.
        if "workflow" in lowered and not any(
            marker in lowered for marker in WORKFLOW_IS_GONE + OTHER_WORKFLOW_TALK
        ):
            problems.append(f"{name}: a workflow, as if the sync still had one: {said}")
        if "github actions" in lowered and not any(marker in lowered for marker in parts):
            problems.append(f"{name}: which part of GitHub Actions? {said}")
        # No fallback is left: one is named only as what the clean-up removed. Phase 4's
        # fallback for genres, which fills the gaps Spotify leaves, is something else.
        if "fallback" in lowered and not any(
            marker in lowered for marker in (*WORKFLOW_IS_GONE, "no fallback", *GENRE_FALLBACK)
        ):
            problems.append(f"{name}: a fallback, as if there were one: {said}")
        # A secret in GitHub is named only to say it went, or that none is or may be there.
        in_github = "repo secret" in lowered or "actions secret" in lowered
        in_github = in_github or ("github" in lowered and "secret" in lowered)
        if in_github and not any(
            marker in lowered
            for marker in (*WORKFLOW_IS_GONE, "never put them in github", "no secret")
        ):
            problems.append(f"{name}: a secret in GitHub, as if one were still there: {said}")
    return problems


def test_nothing_outside_the_adrs_says_the_sync_workflow_still_exists():
    # The clean-up removed the sync's workflow, its AWS role and its repo secrets
    # (ADR 0016). The tests above pin the sentences that say so. This one reads every
    # other sentence: in the docs, the comments in the code, the Terraform and the
    # workflow, and the env template. The ADRs are left out, because they record the old
    # plans, and so are the tests, which name the old wording to forbid it.
    listed = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    checked = [
        name
        for name in listed
        if not name.startswith(("docs/adr/", "tests/"))
        and name != "uv.lock"
        and (ROOT / name).is_file()
    ]
    assert len(checked) > 40
    for folder in ("docs/runbooks/", "docs/phases/", "infra/", "ingestion/", ".github/"):
        assert any(name.startswith(folder) for name in checked), folder

    problems = []
    for name in checked:
        text = (ROOT / name).read_text(encoding="utf-8", errors="ignore")
        problems += _what_still_says_the_workflow_exists(name, text)
    assert not problems, "\n".join(problems)
    # The diagram's labels were found, so it was read label by label and not skipped.
    diagram = (ROOT / "docs" / "architecture.excalidraw").read_text(encoding="utf-8")
    assert len(_diagram_labels(diagram)) > 20
    assert any("GitHub Actions CI" in label for label in _diagram_labels(diagram))

    # The tests are read for two things only, and so is every other file: the command
    # that started the workflow and the secret that held its role are written nowhere
    # outside the ADRs. This file is left out, because it names both on the lines above.
    this_file = Path(__file__).resolve()
    for name in listed:
        path = ROOT / name
        if name.startswith("docs/adr/") or path.resolve() == this_file or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for gone in ("gh workflow run", "SYNC_ROLE_ARN", "until the clean-up"):
            assert gone not in text, f"{name}: {gone}"

    # The check catches what it is for, in the wordings the docs used before the clean-up
    # and in ones they never used.
    for wrong in (
        "The workflow stays as the fallback I start by hand.",
        "It stays as a fallback I start by hand until the clean-up.",
        "Trigger the sync workflow by hand (`gh workflow run sync`).",
        "The sync workflow's logs are public.",
        "Store the Spotify credentials as Actions secrets.",
        "The workflow reads its own copies from the repo secrets.",
        "Pipe the ARN into `gh secret set SYNC_ROLE_ARN`.",
        "# The sync also runs in a workflow,\n# started by hand.",
        "The workflow can be started by hand.",
        "The clean-up is due from 28 December.",
        "Its last step, the clean-up, is due from 28 December.",
        "The sync runs on GitHub Actions.",
        "GitHub Actions holds the Spotify credentials.",
        # A true clause, or a word that elsewhere means CI, clears nothing beside it.
        "The sync workflow lives in .github/workflows/sync.yml and runs every 30 minutes.",
        "The workflow still runs the sync, and the old role is gone.",
        "The sync workflow is the fallback if the function is gone.",
        "Start the sync workflow from the Actions tab (it is gone only after the next deploy).",
        "GitHub Actions also runs the sync (CI).",
        "GitHub Actions holds the heartbeat URL as a secret (CI).",
        "The Spotify credentials are also kept in GitHub secrets.",
        "Run gh secret set HEARTBEAT_URL after each deploy.",
        "Use the sync.yml run as a backup.",
    ):
        assert _what_still_says_the_workflow_exists("example", wrong), wrong
    for fine in (
        "The workflow is gone: GitHub Actions runs CI only.",
        "A GitHub Actions workflow ran it first, and it is gone.",
        "That workflow, its AWS role and its repo secrets went with the clean-up.",
        "It is the only workflow in this repo: GitHub Actions runs CI and nothing else.",
        "There is no fallback: if the function breaks, the fix is to the function.",
        "The clean-up has removed the fallback workflow and its secrets.",
        "The fallback sync workflow and its six repo secrets are deleted.",
        "The order matters: the fallback only fills the gaps Spotify leaves.",
        "Phase 1's last step, the clean-up, came early, on 16 December.",
        "The MusicBrainz fallback shows MusicBrainz which songs are in my history.",
        "Never add a workflow that runs on `pull_request_target`.",
        "# The role of the workflow that\n# ran the sync first.",
        "The stack is Terraform and GitHub Actions (CI) in phase 1.",
        "actionlint checks that the files in .github/workflows/ are valid workflows.",
        "Every command still runs from there.",
    ):
        assert not _what_still_says_the_workflow_exists("example", fine), fine
    # A diagram file is one long line, so each label in it is judged alone: a label
    # about CI clears nothing in the label beside it.
    labels = '{"text": "GitHub Actions CI on fake API data"}, {"text": "S3 raw zone"}'
    assert not _what_still_says_the_workflow_exists("example.excalidraw", labels)
    labels = labels.replace("S3 raw zone", "GitHub Actions sync + make")
    assert _what_still_says_the_workflow_exists("example.excalidraw", labels)


def test_claude_md_says_where_the_sync_runs_where_its_secrets_live_and_what_its_logs_hold():
    instructions = _read("CLAUDE.md")

    # Where the sync runs: Scheduler and Lambda, landing in the bucket. The warehouse and
    # dbt come in phase 2, the export joins the bucket and the warehouse in phase 3 (ADR
    # 0020), and the rest stays on the laptop until phase 4's extras (ADR 0019).
    context = _section(instructions, "## Project context")
    assert (
        "EventBridge Scheduler starts a Lambda function that runs it "
        f"([ADR 0016](docs/adr/{ADR_0016})), and it lands in a private S3 bucket "
        "([ADR 0005](docs/adr/0005-cloud-sync-in-phase-1.md)). The warehouse and dbt come in "
        "phase 2, on the API plays. In phase 3 the export lands in the same bucket and joins "
        "the warehouse. The dashboard comes in phase 4. The warehouse, dbt and the dashboard "
        "stay on my laptop until phase 4's extras."
    ) in context
    assert "runs on GitHub Actions" not in instructions

    # The loader contract's one exception: nothing about plays in the function's logs.
    contract = _bullet(_section(instructions, "## Conventions"), "Loader contract:")
    assert contract.endswith(
        "The one exception is the sync: it prints nothing about plays, in the function's "
        "logs or anywhere else. `make load` prints the count and date range for it."
    )

    # The privacy rules, each a whole line, so a third home for the credentials or a
    # log that may carry plays can't be added unseen.
    rules = _section(instructions, "## Privacy rules").splitlines()
    assert (
        "- Never print, log or commit Spotify credentials (client secret, access token, "
        "refresh token). They live in `.env` and in AWS Parameter Store. Nowhere else."
    ) in rules
    assert (
        "- The sync function's logs are private and CI's are public. Nothing about plays "
        "goes in either: no track names, counts or timestamps."
    ) in rules

    # What runs `make sync`'s code in the cloud: the function's handler, and nothing else.
    commands = _section(instructions, "## Commands").splitlines()
    assert (
        "make sync      # what the function's handler runs: pull recent plays from the "
        "Spotify API into the raw zone"
    ) in commands

    # The clean-up is named once, as phase 1's last step and as done, with its ADR.
    assert (
        "**Current phase: 4 (dashboard).** Phases 1, 2 and 3 are built. Phase 1's last "
        f"step, the clean-up, came early, on 16 December ([ADR 0016](docs/adr/{ADR_0016})). "
        "**The project ends"
    ) in instructions
    assert "**Current phase: 3 (export backfill).** Phases 1 and 2 are built." not in instructions
    assert instructions.count("clean-up") == 1
    assert "is due from" not in instructions

    # Nothing here still describes the sync's workflow, its secrets or its public logs.
    # GitHub is named nowhere: CI is just "CI" in these instructions.
    for stale in (
        "GitHub",
        "workflow",
        "fallback",
        "Actions secrets",
        "Actions logs",
        "started by hand",
    ):
        assert stale not in instructions, stale


def test_phase_1_spec_says_the_function_runs_the_sync_and_what_happens_when_it_stops():
    spec = _read(PHASE_1)

    # Step 3: what runs the sync, and the limits that are the function's now.
    sync = _table_row(_section(spec, "## Scope"), "3")[2]
    for phrase in (
        f"EventBridge Scheduler starts a Lambda function ([ADR 0016](../adr/{ADR_0016})) "
        "that runs the same sync as `make sync` every 30 minutes",
        "A run that still fails fails the invocation, and an alarm emails me.",
        "The function's logs say nothing about plays",
        "the function is stopped after 15 minutes",
    ):
        assert phrase in sync, phrase
    assert "workflow" not in sync

    # The one sentence on the first version, and that it is gone.
    built = next(line for line in spec.splitlines() if line.startswith("The sync script itself"))
    for phrase in (
        "was built early, in step 1,",
        "Step 3 adds the S3 upload and what runs the sync on a schedule.",
        f"A GitHub Actions workflow ran it first, and [ADR 0016](../adr/{ADR_0016}) has why "
        "EventBridge Scheduler and a Lambda function run it now.",
        "That workflow, its AWS role and its repo secrets "
        "([ADR 0013](../adr/0013-sync-workflow-uses-repo-secrets.md)) went with the "
        "clean-up, so GitHub Actions runs CI only.",
        "The function reads its own secrets from AWS Parameter Store.",
        "which only the function sets",
    ):
        assert phrase in built, phrase
    for stale in ("It has no schedule now", "the function and the workflow set"):
        assert stale not in spec, stale
    # The fallback is named twice, both times as what the clean-up removes: in the
    # clean-up's own row and in the phase's bar.
    fallbacks = [s.strip() for s in _sentences(spec) if "fallback" in s]
    assert len(fallbacks) == 2
    assert "are deleted" in fallbacks[0]
    assert "the clean-up has removed the fallback workflow and its secrets" in fallbacks[1]
    mentions = [s for s in _sentences(spec) if "GitHub Actions" in s]
    assert len(mentions) == 2
    assert "ran it first" in mentions[0]
    assert "GitHub Actions runs CI only" in mentions[1]

    # Week 2: the role the checks are about is the one the sync uploads with.
    raw_zone = _table_row(_section(spec, "## Scope"), "2")[2]
    for phrase in (
        "the raw bucket, the role the sync uploads with and the budget created with Terraform",
        "the sync's role can add files and do nothing else to the bucket",
    ):
        assert phrase in raw_zone, phrase
    assert "workflow" not in raw_zone

    # The known limits describe the function.
    limits = _section(spec, "## Known limits")
    gaps = _bullet(limits, "Gaps.")
    for phrase in (
        "so a gap now needs the sync to stop for about three hours of non-stop listening",
        "the schedule can be paused, the budget action can block it, or every run can fail",
        "A failed run emails me through a CloudWatch alarm.",
        "A run that never starts is not a failed run, so the alarm stays quiet.",
        "after two hours without a successful sync a ping service emails me",
        "If that service is down, runs fail although the plays are saved.",
    ):
        assert phrase in gaps, phrase
    assert "GitHub" not in gaps

    failures = _bullet(limits, "Failures and retries.")
    for phrase in (
        "The next scheduled run, 30 minutes later, is the main retry. Lambda's own "
        "retries are off.",
        "A run that still fails fails the function's invocation, and a CloudWatch alarm "
        "emails me at the first one. It replaces GitHub's failed-run email.",
        "so the function's 15-minute timeout is the cap on a run",
    ):
        assert phrase in failures, phrase
    for stale in ("GitHub emails me", "workflow's 15-minute limit", "green run"):
        assert stale not in failures, stale

    logs = _bullet(limits, "Logs.")
    for phrase in (
        "The function's logs are private.",
        "The sync still prints nothing about plays or playlists in them: no names, IDs, "
        "counts or timestamps.",
        "CI's logs are public, because this repo is, and CI only ever sees fake data.",
    ):
        assert phrase in logs, phrase
    assert "workflow" not in logs
    assert "**Public logs.**" not in spec

    cost = _bullet(limits, "Cost.")
    assert (
        "If the budget action fires it stops both of the sync's roles: the function's and "
        "the schedule's. Scheduler can no longer start the function and nothing can "
        "upload, so collection stops until the block is lifted."
    ) in cost
    assert "all three" not in cost

    # What is left out is worded for what runs the sync now.
    out_of_scope = _section(spec, "## Out of scope")
    assert (
        "The only cloud pieces in phase 1 are the sync's schedule and function, and its S3 bucket."
    ) in out_of_scope
    # Orchestration beyond the sync's schedule is Dagster's, in phase 4 (ADR 0019).
    assert "- Orchestration beyond `make` and the sync's one schedule (phase 4)." in (
        out_of_scope.splitlines()
    )
    assert "workflow" not in out_of_scope

    # The phase's bar keeps the week of untouched runs with the laptop off. The models and
    # the dashboard moved to phases 3 and 4, and the clean-up joined it (ADR 0019).
    assert _section(spec, "## Done when").strip() == (
        "The scheduled sync has run for a week without me touching it, with my laptop off "
        "for part of it, and the clean-up has removed the fallback workflow and its secrets."
    )


def test_roadmap_names_scheduler_and_lambda_as_what_runs_the_phase_1_sync():
    roadmap = _read(PHASES_INDEX)
    assert _table_row(roadmap, "1. Scheduled sync")[1] == (
        "API sync every 30 minutes (EventBridge Scheduler + Lambda → S3), with an alarm and "
        "a heartbeat"
    )
    assert "GitHub" not in roadmap


def test_env_example_says_only_the_function_uploads_to_s3():
    template = _unwrapped(_read(".env.example"))
    # Where real plays land, said beside the local raw zone.
    assert (
        "The sync's Lambda function lands real plays in S3 instead (see the AWS block)."
    ) in template
    # Who sets the switch: Terraform sets it on the function, and nothing else does.
    assert (
        "Only the sync's Lambda function sets this to s3, to upload to the bucket instead."
    ) in template
    assert re.search(r'^ +SYNC_TARGET += "s3"$', _read("infra/modules/sync/sync_function.tf"), re.M)
    for stale in ("workflow", "started by hand", "GitHub"):
        assert stale not in template, stale


def test_spotify_runbook_keeps_the_credentials_in_two_places_and_a_new_token_in_its_parameter():
    from ingestion.api.lambda_handler import SPOTIFY_SETTINGS

    runbook = _read("docs/runbooks/spotify-api-setup.md")

    # What runs the sync now, and that the workflow and its secrets are gone.
    intro = runbook.partition("\n## First time\n")[0]
    for phrase in (
        "EventBridge Scheduler starts a Lambda function that runs the sync "
        f"([ADR 0016](../adr/{ADR_0016}))",
        "A GitHub Actions workflow ran it first "
        "([ADR 0005](../adr/0005-cloud-sync-in-phase-1.md)), and it is gone, with the "
        "copies of the credentials GitHub held for it.",
        # The whole sentence, so a third place can't be added to it unseen.
        "So the credentials live in two places: `.env` for `make auth`, and AWS Parameter "
        "Store for the function.",
    ):
        assert phrase in intro, phrase
    for stale in ("The sync runs on GitHub Actions", "three places", "GitHub emails"):
        assert stale not in runbook, stale
    for gone in REPO_SECRET_WORDING:
        # The one rule that says where the credentials must never go names repo secrets.
        if gone != "repo secret":
            assert gone not in runbook, gone
    assert runbook.count("repo secret") == 1
    assert (
        "- Never put them in GitHub: not in a workflow file, a repo secret or a repo "
        "variable. CI needs none of them."
    ) in _section(runbook, "## Rules").splitlines()

    # The AWS runbook's bullets this runbook sends me to, by name, so a renamed bullet
    # can't leave a pointer to nothing.
    aws = _read(AWS_RUNBOOK)
    filling = '"Putting the values in" in the [AWS runbook](aws-setup.md)'
    first_run = '"The first scheduled run" in the AWS runbook'
    assert _bullet(aws, "Putting the values in.")
    assert _bullet(aws, "The first scheduled run.")

    # First time: the parameters, the way the AWS runbook says, and nowhere else. Then
    # the next scheduled run.
    first = [line for line in _section(runbook, "## First time").splitlines() if line[:1].isdigit()]
    assert [line.partition(". ")[0] for line in first] == [str(n) for n in range(1, 8)]
    assert first[5] == (
        "6. Once the sync function exists, put the three values into its Parameter Store "
        f"parameters, the way {filling} describes. They go nowhere else."
    )
    for phrase in (
        f"Check the next scheduled run, at the next :17 or :47 past the hour {RUN_CLOCK},",
        f"the way {first_run} describes",
        "Then run `make load`",
    ):
        assert phrase in first[6], phrase

    # Every 6 months: the new token goes to its parameter only. The parameter is the one
    # the handler reads the token from.
    again = _section(runbook, "## Every 6 months")
    steps = [line for line in again.splitlines() if line[:1].isdigit()]
    assert [line.partition(". ")[0] for line in steps] == ["1", "2", "3"]
    assert "Run `make auth` again" in steps[0]
    assert SPOTIFY_SETTINGS["spotify_refresh_token"] == "SPOTIFY_REFRESH_TOKEN"
    for phrase in (
        "Replace the value of the parameter `/backtrack/sync/spotify_refresh_token`",
        f"the way {filling} describes",
        "The function reads its parameters at the start of every run",
        "That parameter is the only copy outside `.env`.",
    ):
        assert phrase in steps[1], phrase
    assert steps[2] == (
        f"3. Check the next scheduled run, at the next :17 or :47 past the hour {RUN_CLOCK}, "
        f"the way {first_run} describes."
    )

    # A failed run emails through the alarm now, and the alarm's name is the AWS runbook's.
    assert "The alarm, `backtrack-sync-errors`, emails you about the failed run" in again
    assert "`backtrack-sync-errors`" in _bullet(aws, "The alarm")

    # The AWS runbook's commands and console steps are linked to, not repeated.
    for repeated in ("Systems Manager", "aws lambda invoke", "Save changes"):
        assert repeated not in runbook, repeated
    # Nothing here still checks the sync by starting the workflow.
    for stale in ("Trigger the sync workflow", "workflow run", "started by hand"):
        assert stale not in runbook, stale


def test_heartbeat_runbook_starts_from_the_function_when_the_alert_arrives():
    from ingestion.api import lambda_handler

    runbook = _read("docs/runbooks/heartbeat-setup.md")
    aws = _read(AWS_RUNBOOK)

    # The alarm emails for a failed run, and the heartbeat covers a run that never started.
    intro = runbook.partition("\n## Set it up\n")[0]
    for phrase in (
        "A failed run emails me through the alarm, `backtrack-sync-errors` "
        "([AWS runbook](aws-setup.md))",
        "A run that never started is not a failed run, so the alarm stays quiet and the "
        "heartbeat covers it",
        f"since [ADR 0016](../adr/{ADR_0016}) the sync's Lambda function sends the ping",
    ):
        assert phrase in intro, phrase
    assert "GitHub sends no email" not in runbook

    # Step 4: the URL lives in its parameter, the one the handler reads, and nowhere
    # else. The AWS runbook's commands are linked to.
    setup = _section(runbook, "## Set it up")
    (store,) = [line for line in setup.splitlines() if line.startswith("4. ")]
    parameter = f"`/backtrack/sync/{lambda_handler.HEARTBEAT_PARAMETER}`"
    assert parameter in _bullet(aws, "Its secrets")
    for phrase in (
        f"Store the check's ping URL in its Parameter Store parameter, {parameter}",
        'the way "Putting the values in" in the [AWS runbook](aws-setup.md) describes',
        "The parameter must hold the URL before the schedule goes live",
        "The parameter is the only place the URL is stored.",
    ):
        assert phrase in store, phrase
    for gone in REPO_SECRET_WORDING:
        assert gone not in runbook, gone
    assert _bullet(aws, "Putting the values in.")
    assert "Systems Manager" not in runbook

    # Check it: the function's next scheduled run pings, and its log shows no URL. No
    # row starts a workflow.
    check = _section(runbook, "## Check it")
    rows = [line for line in check.splitlines() if line.startswith("| ")][1:]
    assert len(rows) == 2
    pinged = _table_row(
        check, f"The check's page, after the next :17 or :47 past the hour {RUN_CLOCK}"
    )
    assert pinged[1] == "A ping from the function's scheduled run. Nobody started it"
    log = _table_row(
        check,
        'The function\'s log for that run ("The first scheduled run" in the '
        "[AWS runbook](aws-setup.md))",
    )
    assert log[1] == "The sync's one line, `Sync ok: saved 1 response.`, and no URL"
    assert _bullet(aws, "The first scheduled run.")
    assert "workflow" not in check

    # When the alert arrives: the alarm's email sorts failed runs from no runs, in that
    # order, and what to do meanwhile comes after both.
    alert = _section(runbook, "## When the alert email arrives")
    steps = [line for line in alert.splitlines() if line[:1].isdigit()]
    assert len(steps) == 5
    assert "Look for an email from the alarm, `backtrack-sync-errors`" in steps[0]
    leads = (
        "**The alarm emailed too:**",
        "**No alarm email:**",
        "**Meanwhile,**",
    )
    for step, lead in zip(steps[1:4], leads, strict=True):
        assert step.partition(". ")[2].startswith(lead), lead

    # Failed runs: the reason is one line in the function's log, and each reason has a
    # place to go. The two lines quoted from the handler are the ones it raises.
    failed = alert[alert.index(leads[0]) : alert.index(leads[1])]
    for phrase in (
        "Read the sync's one-line reason in the function's log",
        '"Its logs" in the [AWS runbook](aws-setup.md) says where',
        "`invalid_grant`: the refresh token has expired. Follow the "
        "[Spotify runbook](spotify-api-setup.md)",
        "An upload error: S3 refused the file. A run already going when the budget action "
        'fires ends this way, so check whether it fired ("About the budget action" in the '
        "AWS runbook). After that no run starts, which is step 3.",
        "`Could not read the parameters` or `Missing or empty in Parameter Store`: a value "
        "is missing, or the function's role can't read it",
        '"Putting the values in" in the AWS runbook says how to fill them',
        "`The plays are saved, but the heartbeat ping failed`: the plays are saved",
        "the URL in its parameter is wrong",
    ):
        assert phrase in failed, phrase
    handler = _read("ingestion/api/lambda_handler.py")
    assert "Could not read the parameters" in handler
    assert "Missing or empty in Parameter Store" in handler
    assert "The plays are saved, but the heartbeat ping failed" in handler
    assert _bullet(aws, "Its logs")
    assert "About the budget action (PR 3b):" in aws

    # No runs at all: the schedule is paused or its role is blocked, and the AWS runbook
    # says how to switch it back on and how to lift the block.
    none = alert[alert.index(leads[1]) : alert.index(leads[2])]
    for phrase in (
        "no run has started, so nothing failed",
        "Either the schedule is paused, or the budget action has blocked the schedule's role",
        "Check the schedule's state in the console",
        '"Pausing it" in the AWS runbook says how to switch it back on',
        "Check Scheduler's metrics in CloudWatch, in the `AWS/Scheduler` namespace",
        '"About the budget action" in the AWS runbook says how to lift the block',
        "Nothing but the schedule starts the sync, so there is nowhere else to look",
    ):
        assert phrase in none, phrase
    assert "GitHub" not in none
    assert _bullet(aws, "Pausing it.")

    # Meanwhile there is no fallback. A run of the function by hand fills the gap only
    # when the schedule is the fault, and it can hide a stopped schedule, because it
    # pings too. The command is the AWS runbook's, linked to and not repeated.
    for phrase in (
        "there is no fallback: nothing but the function runs the sync",
        'start one run by hand, with the command "A late night" in the AWS runbook gives',
        "It helps only when the fault is in the schedule",
        "A run started by hand pings too, so it can hide a stopped schedule for two hours",
    ):
        assert phrase in steps[3], phrase
    assert _bullet(aws, "A late night.")
    assert "aws lambda invoke" not in runbook
    assert steps[4] == "5. Once a run succeeds, the check goes back up on its own."

    # GitHub runs nothing of the sync now: nothing to list, nothing to start, nothing to
    # re-enable, no 60-day rule.
    for gone in (
        "GitHub",
        "workflow",
        "gh workflow enable",
        "gh workflow disable",
        "gh run list",
        "gh run view",
        "--event schedule",
        "60 days",
        "60-day",
        "re-enable it in the Actions tab",
        "GitHub disables schedules",
        "GitHub is delaying or dropping scheduled runs",
    ):
        assert gone not in runbook, gone

    # The repo is public: no ping URL, no ARN, no account ID, no inbox and no bucket name.
    # The one address is the ping service's own home page.
    assert re.findall(r"https?://[^\s)]+", runbook) == ["https://healthchecks.io"]
    assert "arn:aws" not in runbook
    assert "backtrack-raw-" not in runbook
    assert "@" not in runbook
    assert not re.search(r"\d{12}", runbook)


def test_aws_runbook_sends_a_cost_alert_and_a_stopped_schedule_to_the_schedule():
    runbook = _read(AWS_RUNBOOK)
    wrong = _section(runbook, "## If something looks wrong")

    # A cost alert: the thing to stop is the schedule, and the runbook says how.
    cost = _bullet(wrong, "A cost alert email, or a bill above a few cents:")
    for phrase in (
        'pause the schedule ("Pausing it" above)',
        "which is the only thing that starts the sync by itself",
        "then look at Cost Explorer by service",
    ):
        assert phrase in cost, phrase
    assert "workflow" not in cost
    assert _bullet(runbook, "Pausing it.")

    # A stopped schedule: nothing fails, so the heartbeat is still how I find out, and
    # its runbook says what to check. GitHub's 60-day rule is not the cause any more.
    stopped = _bullet(wrong, "The schedule stopped:")
    for phrase in (
        "no run starts, so nothing fails and the alarm stays quiet",
        "The heartbeat is how I find out: its alert email comes after two hours without a "
        "successful sync",
        "Its [runbook](heartbeat-setup.md) says what to check: the schedule's state, "
        "Scheduler's metrics and the budget action",
    ):
        assert phrase in stopped, phrase
    for stale in ("GitHub", "workflow", "60 days", "Actions tab"):
        assert stale not in stopped, stale
    # The three things it lists are the three the heartbeat runbook walks through.
    alert = _section(_read("docs/runbooks/heartbeat-setup.md"), "## When the alert email arrives")
    for named in ("the schedule's state", "Scheduler's metrics", "the budget action"):
        assert named in alert, named

    # The sync's workflow is gone, so nothing in the runbook says to disable it, enable
    # it or start it, and nothing still blames GitHub's rule.
    for gone in (
        "gh workflow",
        "disable the workflow",
        "Leave the workflow enabled",
        "GitHub disables schedules",
        "60 days",
        "Re-enable the workflow",
    ):
        assert gone not in runbook, gone


def test_aws_runbook_names_no_repo_secret_and_no_workflow_check():
    runbook = _read(AWS_RUNBOOK)
    for gone in REPO_SECRET_WORDING:
        assert gone not in runbook, gone

    # Part 3 says what GitHub Actions is for, and its steps store nothing.
    github = _section(runbook, "## Part 3: GitHub")
    assert (
        "GitHub Actions runs CI only. It holds no secret and has no way into AWS, so "
        "nothing is stored here."
    ) in github
    steps = [line for line in github.splitlines() if line[:1].isdigit()]
    assert [line.partition(". ")[0] for line in steps] == ["1", "2", "3", "4"]
    for step, said in zip(
        steps,
        (
            "set the default workflow token to read-only",
            "Add a ruleset on `main` (Settings, Rules), named `protect-main`",
            "Turn on Dependabot alerts",
            "Never add a workflow that runs on `pull_request_target`",
        ),
        strict=True,
    ):
        assert said in step, said
    for stale in ("Store the", "secrets", "RAW_BUCKET", "The workflow's role trusts"):
        assert stale not in github, stale

    # A new refresh token goes to its parameter and nowhere else.
    token = _bullet(runbook, "After `make auth`")
    assert "replace `/backtrack/sync/spotify_refresh_token` the same way" in token
    assert "While the workflow still runs" not in runbook

    # Who uploads what the sync fetches: the function. Never the laptop, which uploads
    # the export and nothing else (ADR 0028).
    assert (
        "Leave `SYNC_TARGET` empty there: the function uploads what the sync fetches. The "
        "laptop never does."
    ) in runbook
    assert "only the workflow uploads" not in runbook

    # The checks: every row, in order. The schedule has its own row, the log read is of
    # that run, and no row starts a workflow. The last two are the upload role's
    # (ADR 0028), and their own test reads what they say.
    checks = _section(runbook, "## Checks")
    rows = [line for line in checks.splitlines() if line.startswith("| ")][1:]
    assert [row.strip("| ").split(" | ")[0] for row in rows] == [
        "Open any object's URL in a browser, signed out",
        "`aws s3 ls` on the bucket with the `backtrack-read` profile",
        "`aws s3 rm` on any object with the `backtrack-read` profile",
        f"Wait for the next :17 or :47 past the hour {RUN_CLOCK}",
        "Read that run's log",
        "The Budgets page",
        *UPLOAD_ROLE_CHECKS,
    ]
    scheduled = _table_row(checks, f"Wait for the next :17 or :47 past the hour {RUN_CLOCK}")
    assert scheduled[1] == (
        "The function runs by itself and a new plays object appears under `raw/`, plus one "
        'for each playlist played from ("The first scheduled run" above)'
    )
    assert _bullet(runbook, "The first scheduled run.")
    assert _table_row(checks, "Read that run's log")[1] == (
        "Nothing about plays, no bucket name, no ARN"
    )
    assert "Trigger" not in checks
    assert "workflow" not in checks

    # The schedule's minutes are ADR 0014's. No workflow's cron is what they match.
    schedule = _bullet(runbook, "What starts the function.")
    assert (
        "at :17 and :47 past the hour, the minutes "
        "[ADR 0014](../adr/0014-sync-runs-every-30-minutes.md) set"
    ) in schedule
    assert "the same minutes as the workflow's cron" not in runbook

    # The rules: nothing about the account in any file, and nothing about plays in a log.
    rules = _section(runbook, "## Rules").splitlines()
    assert (
        "- Never commit Terraform state, or paste an ARN, account ID or bucket name into "
        "any file in this repo."
    ) in rules
    assert (
        "- Never print anything about plays, in the function or in CI. The function's logs "
        "are private and CI's are public."
    ) in rules

    # What the page is for, in its opening lines.
    assert (
        "The Terraform in `infra/` and the sync's Lambda function are phase 1 deliverables "
        "(steps 2 and 3)."
    ) in runbook
    # The laptop's read-only role: which other roles can't reach it.
    assert "The sync's two roles and the Budgets role can't switch into it." in runbook

    # Every sentence that still says "workflow" is about the record of what was built and
    # removed, about CI's own settings, or the one rule on new workflows.
    allowed = (
        "for the workflow that ran the sync first",
        "the clean-up removed them with the workflow",
        "the workflow that ran it first is gone",
        "the clean-up removed the sync's workflow and its role",
        "set the default workflow token to read-only",
        "before workflows run on pull requests from forks",
        "Never add a workflow that runs on `pull_request_target`",
    )
    for sentence in _sentences(runbook):
        if "workflow" in sentence.lower():
            assert any(phrase in sentence for phrase in allowed), sentence.strip()


def test_adr_0016_dates_the_cutover_and_the_clean_up_that_came_12_days_early():
    from datetime import date, timedelta

    adr = _read(f"docs/adr/{ADR_0016}")
    header = adr.partition("\n## Context\n")[0].splitlines()
    (cutover,) = [line for line in header if line.startswith("- **Cutover:** ")]

    # Three dates on the line, in the order it gives them and read from it, not typed
    # again: the cutover, the day the clean-up was first due from, and the day it was done.
    found = re.findall(r"\d{4}-\d{2}-\d{2}", cutover)
    assert len(found) == 3
    happened, due, done = (date.fromisoformat(day) for day in found)
    assert cutover.startswith(f"- **Cutover:** {happened.isoformat()}, ")
    assert f"The clean-up was due from {due.isoformat()}, 14 days later." in cutover
    assert due - happened == timedelta(days=14)
    # The clean-up is done, so nothing on the line still says it is to come.
    assert "is due from" not in cutover

    # When it was done, that it was early and by how much, and why. The whole of what
    # the line says about it, so the reason can't be reworded unseen.
    early = (due - done).days
    assert happened < done < due
    assert (done.isoformat(), early) == ("2026-12-16", 12)
    assert cutover.endswith(
        f" Clean-up: {done.isoformat()}, {early} days early, to get the secrets out of "
        "GitHub: the Spotify secrets and an unused AWS role sit behind a public repo, and "
        "Parameter Store already holds the same values."
    )

    # The cutover came after the decision, and the 14 days are the two weeks the decision
    # gave the fallback.
    (decided,) = [line for line in header if line.startswith("- **Date:** ")]
    assert happened > date.fromisoformat(decided.removeprefix("- **Date:** "))
    old_path = _bullet(_section(adr, "## Decision"), "The old path:")
    assert "startable by hand for two weeks" in old_path
    # The bullet keeps the plan as it was decided, then says how it ended: early, in one
    # pull request, with the apply and the secrets after its merge, and what that gives up.
    planned, found_it, ended = old_path.partition(" The clean-up came early, ")
    assert found_it
    assert planned.endswith("and the six repo secrets are deleted.")
    for phrase in (
        f"on {done.isoformat()}, {early} days before the two weeks were up",
        "One pull request removes the workflow, the OIDC provider and the `backtrack-sync` "
        "role from the repo",
        "the `terraform apply` that destroys them in AWS and the deleting of the six repo "
        "secrets follow its merge",
        "the only way to start a run by hand is `aws lambda invoke` on the function",
        "if the function breaks, the fix is forward only",
    ):
        assert phrase in ended, phrase

    # The index says the same in one line: what runs the sync, and what GitHub Actions
    # is left with.
    assert (
        f"- [0016]({ADR_0016}): EventBridge Scheduler starts the sync every 30 minutes and a "
        "Lambda function runs it, with its secrets in Parameter Store. GitHub Actions runs CI "
        "only: the clean-up removed the sync workflow, its AWS role and its repo secrets."
    ) in _read(ADR_INDEX).splitlines()

    # No runbook repeats any of the dates: the ADR alone holds them.
    for name in ("aws-setup", "spotify-api-setup", "heartbeat-setup"):
        text = _read(f"docs/runbooks/{name}.md")
        for day in found:
            assert day not in text, f"{name}: {day}"


def test_adr_0021_keeps_every_copy_in_raw_and_staging_removes_the_repeats():
    adr = _read(f"docs/adr/{ADR_0021}")
    assert adr.startswith(
        "# 0021: Raw keeps every copy of a play, and staging removes the repeats\n"
    )
    header = _header(ADR_0021)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-15" in header
    (changes,) = [line for line in header if line.startswith("- **Changes:**")]
    for older in ("0005-cloud-sync-in-phase-1.md", "0006-sync-keeps-no-cursor.md"):
        assert f"]({older})" in changes, older
    assert "The repeats are removed in `stg_plays`, not by `make load`" in changes

    decision = _section(adr, "## Decision")
    for fact in (
        "`raw.plays_api` keeps one row for every play in every saved response",
        "`source_file`, `fetched_at` and `position`",
        "`stg_plays` removes the repeats",
        "`played_at` plus the track ID",
        "`make load` checks the key every time it runs",
    ):
        assert fact in decision, fact
    # The owner gave no reason with the pick, so the ADR says whose reasons these are.
    assert "I took the recommendation and gave no reason of my own" in _section(adr, "## Why")
    alternatives = _section(adr, "## Alternatives considered")
    assert "the loader would hold logic" in _bullet(alternatives, "`make load` drops the repeats:")
    consequences = _section(adr, "## Consequences")
    for fact in (
        "ADR 0005 expected `make load` to remove the duplicates",
        "It holds in the fake data",
        "the first real load",
    ):
        assert fact in consequences, fact
    assert "arn:aws" not in adr
    assert not re.search(r"\d{12}", adr)
    assert "http" not in adr
    assert re.search(
        rf"^- \[0021\]\({re.escape(ADR_0021)}\): `raw.plays_api` keeps every copy of a play",
        _read(ADR_INDEX),
        re.MULTILINE,
    )

    # The phase 2 spec: the repeats question is answered. The S3 question stayed for the
    # next step, which answered it (ADR 0022), and the key question for the first real
    # load, which answered that. Their tests check that both left.
    questions = _section(_read(PHASE_2), "## Open questions")
    assert "Where are the repeats removed?" not in questions

    # The architecture: the contract, where the files are, what the warehouse holds, and
    # where the repeats go.
    architecture = _read("docs/architecture.md")
    flow = _section(architecture, "## Flow").splitlines()
    (contract,) = [line for line in flow if line.startswith("2. **Extract and load.**")]
    assert "write one raw table," not in contract
    assert "write one raw table per kind of file," in contract
    (raw_zone,) = [line for line in flow if line.startswith("3. **Raw zone.**")]
    assert "`raw/spotify_api/playlists/dt=<fetch date>/<fetch time>_<playlist id>.json`" in (
        raw_zone
    )
    (warehouse,) = [line for line in flow if line.startswith("4. **Warehouse.**")]
    for piece in ("`raw.plays_api`", "`raw.playlists_api`", "`data/fake/listening.duckdb`"):
        assert piece in warehouse, piece
    loading = _section(architecture, "## From the bucket to the warehouse").splitlines()
    steps = [line for line in loading if re.match(r"\d\. ", line)]
    # Five steps since ADR 0022, which put the top-up second. The last saved two tables
    # until the export's part of the load was built (phase 3, step 5), three until the
    # track lookups' part was (phase 3, step 7), four until the table of saved responses
    # was built (phase 4, ADR 0037), and saves five now.
    assert [re.match(r"\d\. \*\*([^*]+)\*\*", step)[1] for step in steps] == [
        "Signs in",
        "Tops up the local copy.",
        "Reads the files",
        "Turns them into rows.",
        "Saves five tables.",
    ]
    assert "Saves two tables." not in architecture
    assert "Saves three tables." not in architecture
    assert "Saves four tables." not in architecture
    assert "all three tables" not in architecture
    for table in ("`raw.plays_api`", "`raw.playlists_api`", "`raw.plays_export`", "`raw.tracks`"):
        assert table in steps[4], table
    assert "in one transaction, so a load that fails changes nothing" in steps[4]
    assert f"`stg_plays` removes the repeats ([ADR 0021](adr/{ADR_0021}))" in steps[3]
    assert "open question" not in steps[3]
    for piece in (
        "`raw.plays_api`",
        "`raw.playlists_api`",
        "`raw.plays_export`",
        "one transaction",
    ):
        assert piece in steps[4], piece
    assert "`make load FAKE=1`" in "\n".join(loading)

    # The data model: the grain of each raw table, and its columns as built.
    model = _read("docs/data-model.md")
    rows = model.splitlines()
    assert "| `raw.plays_api` | One row per play per saved response | Phase 2, step 2 |" in rows
    assert "| `raw.playlists_api` | One row per playlist answer saved by the sync " in model
    models = _section(model, "## Phase 2 and 3 models")
    assert (
        "`stg_plays` removes the repeats on `played_at` plus the track ID "
        f"([ADR 0021](adr/{ADR_0021}))"
    ) in models
    for column in ("`source_file`", "`fetched_at`", "`position`", "`item`", "`answer`"):
        assert column in models, column

    # How to run it, and what the two settings mean.
    run_it = _section(_read("README.md"), "## Run it")
    assert "make load       #" in run_it
    for piece in (
        "`make load FAKE=1`",
        "`RAW_ROOT`",
        "`WAREHOUSE`",
        "`data/fake/listening.duckdb`",
    ):
        assert piece in run_it, piece
    template = _read(".env.example")
    for piece in ("`make load FAKE=1`", "data/fake/raw", "data/fake/listening.duckdb"):
        assert piece in template, piece

    # CLAUDE.md: `make load` writes two raw tables, so the contract no longer says one.
    contract = _bullet(_section(_read("CLAUDE.md"), "## Conventions"), "Loader contract:")
    assert "writes one raw table," not in contract
    assert "writes one raw table per kind of file it reads," in contract


def test_adr_0022_tops_up_a_local_copy_of_the_bucket_and_the_docs_agree():
    adr = _read(f"docs/adr/{ADR_0022}")
    assert adr.startswith("# 0022: `make load` tops up a local copy of the bucket, then loads it\n")
    header = _header(ADR_0022)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-17" in header
    (changes,) = [line for line in header if line.startswith("- **Changes:**")]
    assert "](0005-cloud-sync-in-phase-1.md)" in changes
    for phrase in (
        "from a local copy of the bucket that it tops up first",
        "Its read-only access for `make load` stands",
    ):
        assert phrase in changes, phrase

    # What the top-up does, what it never does, and how the laptop signs in.
    decision = _section(adr, "## Decision")
    for lead, facts in (
        ("The top-up.", ("`raw/spotify_api/`", "`.json`", "a different size", "without `raw/`")),
        ("It only adds.", ("never deletes", "never writes to the bucket", "`make sync`")),
        ("Two S3 calls.", ("ListObjectsV2 and GetObject", "the read-only role allows")),
        ("No broken files.", ("`.partial`", "then renamed")),
        ("One line.", ("`Top-up: N files in the bucket, N already here, N fetched.`",)),
        ("Offline.", ("`make load OFFLINE=1`", "With no `RAW_BUCKET`", "never touches AWS")),
        (
            "A failed top-up",
            ("before the warehouse is opened", "`aws login --profile backtrack-admin`"),
        ),
        (
            "Sign-in.",
            (
                "`AWS_PROFILE=backtrack-read`",
                "`AWS_REGION` and `RAW_BUCKET`",
                "`botocore[crt]`",
                "`awscrt`",
                "`make setup`",
                "not in the `lambda` dependency group",
            ),
        ),
    ):
        bullet = _bullet(decision, lead)
        for fact in facts:
            assert fact in bullet, f"{lead} {fact}"

    # The lines the ADR quotes are the ones the loader prints. Its top-up line is an
    # f-string over two lines, so the pieces are joined and each number read as N.
    # The top-up's line is the API's, and the sign-in and the switch are the copy-down's.
    loader = re.sub(r'"\n\s*f?"', "", _read("ingestion/api/load_api.py"))
    assert "Top-up: N files in the bucket, N already here, N fetched." in re.sub(
        r"\{[^{}]*\}", "N", loader
    )
    copy_down = re.sub(r'"\n\s*f?"', "", _read("ingestion/raw_bucket.py"))
    assert "Run `aws login --profile backtrack-admin`" in copy_down
    assert '"OFFLINE"' in copy_down

    # The owner's reason for the copy, in their words, with the day of the pick and the
    # day of the reason. For the sign-in they gave none, so the ADR says whose reason it is.
    why = _section(adr, "## Why")
    assert 'in my words: "Re-loads are free and offline"' in why
    for day in ("2026-12-15", "2026-12-17"):
        assert day in why, day
    assert "For the sign-in I took the recommendation and gave no reason of my own" in why
    assert "a load from a stale copy is never silent" in why

    alternatives = _section(adr, "## Alternatives considered")
    for lead, why_not in (
        ("DuckDB's `httpfs` extension reads S3 directly:", "a second place that handles the AWS"),
        ("`aws s3 sync` from the Makefile:", "its output and errors name the bucket"),
        ("A `credential_process` profile:", "one more profile to set up"),
    ):
        assert why_not in _bullet(alternatives, lead), lead

    consequences = _section(adr, "## Consequences")
    for fact in (
        "a second copy of real plays, inside `data/`, which git ignores",
        "The bucket stays the real record",
        "a new compiled dependency",
        "The first real load is mine",
        "S3 charges per request",
        "one list request per 1,000 keys plus one get per new file",
        "well under one US cent",
        "ADR 0005 said `make load` builds the warehouse from the bucket",
    ):
        assert fact in consequences, fact
    # The cost is worked out from the schedule, never from the bucket, and it gives no
    # price per request: those differ by region.
    assert "36 sync runs a day" in consequences
    assert "$" not in adr

    # The repo is public: no ARN, no account ID, no address. And no em dash.
    assert "arn:aws" not in adr
    assert not re.search(r"\d{12}", adr)
    assert "://" not in adr
    assert "\u2014" not in adr
    assert re.search(
        rf"^- \[0022\]\({re.escape(ADR_0022)}\): `make load` tops up a local copy of the bucket",
        _read(ADR_INDEX),
        re.MULTILINE,
    )
    # ADR 0005 is left as written. Like ADR 0021, this one names it in its own header.
    assert "0022" not in _read("docs/adr/0005-cloud-sync-in-phase-1.md")

    # The phase 2 spec: the S3 question is answered.
    questions = _section(_read(PHASE_2), "## Open questions")
    for gone in ("read S3 directly", "mirror the bucket"):
        assert gone not in questions, gone

    # The architecture: the top-up is the second of five steps, and a load can skip it.
    architecture = _read("docs/architecture.md")
    loading = _section(architecture, "## From the bucket to the warehouse")
    assert "does five things on my laptop:" in loading
    assert "four things" not in architecture
    steps = [line for line in loading.splitlines() if re.match(r"\d\. ", line)]
    assert len(steps) == 5
    assert "the `backtrack-read` profile" in steps[0]
    for piece in (
        "`RAW_ROOT`",
        "never deletes",
        "never writes to the bucket",
        "before the warehouse is opened",
        f"([ADR 0022](adr/{ADR_0022}))",
    ):
        assert piece in steps[1], piece
    assert "from the local copy" in steps[2]
    assert "`make load OFFLINE=1` skips steps 1 and 2" in loading
    assert "there is no sign-in and no top-up" in loading

    # How to run it: what `RAW_BUCKET` adds, and the flag that skips it.
    run_it = _section(_read("README.md"), "## Run it")
    for piece in (
        "With `RAW_BUCKET` set too, `make load` first tops up `RAW_ROOT` from the S3 bucket",
        f"([ADR 0022](docs/adr/{ADR_0022}))",
        "`make load OFFLINE=1` skips the top-up",
    ):
        assert piece in run_it, piece

    # The env template: what each setting is to `make load`. `OFFLINE` is a flag on the
    # command line, so it has no line of its own.
    template = _read(".env.example")
    comments = _unwrapped(template)
    # The copy held the API's files only until the export's part of the load was built.
    assert "the local copy of the bucket's API files" not in comments
    for piece in (
        "the local copy of the bucket's files, the API's and the export's",
        "`make load` uses the three settings below to top up RAW_ROOT from the bucket.",
        "`make load OFFLINE=1` skips the top-up.",
        "OFFLINE is a flag on the command line, not a setting",
        "The read-only profile `make load` reads the bucket with.",
        "Leave it empty and `make load` loads the local copy only.",
    ):
        assert piece in comments, piece
    assert not re.search(r"^#? ?OFFLINE=", template, re.MULTILINE)
    assert re.search(r"^AWS_PROFILE=backtrack-read$", template, re.MULTILINE)
    assert re.search(r"^AWS_REGION=$", template, re.MULTILINE)
    assert re.search(r"^RAW_BUCKET=$", template, re.MULTILINE)

    # The AWS runbook: who reads the bucket through the profile, what `make setup` adds
    # for it, and what `make load` says when the sign-in has expired.
    runbook = _read(AWS_RUNBOOK)
    use = _bullet(runbook, "How `make load` uses it.")
    for piece in (
        "through this profile with boto3",
        f"([ADR 0022](../adr/{ADR_0022}))",
        "`awscrt`",
        "`make setup` installs it",
        "`make load` stops and says to run `aws login --profile backtrack-admin`",
        "`make load OFFLINE=1`",
    ):
        assert piece in use, piece
    read_role = runbook.partition("About the read-only role (PR 4):")[2].partition(
        "\nAbout the sync function (PR 5):"
    )[0]
    assert use in read_role
    (env_step,) = [line for line in runbook.splitlines() if line.startswith("After PR 4,")]
    assert "`make load` uses the three to top up its local copy" in env_step
    assert (
        "Here there is one sign-in, and a read-only role reached through it (PR 4). "
        f"`make load` reads the bucket through that role ([ADR 0022](../adr/{ADR_0022}))."
    ) in runbook

    # The Spotify runbook's last step: the line the top-up prints comes first.
    spotify = _section(_read("docs/runbooks/spotify-api-setup.md"), "## First time")
    (last,) = [line for line in spotify.splitlines() if line.startswith("7. ")]
    assert "Its first line, `Top-up: ...`, shows how many files it fetched from the bucket" in last
    assert "the printed row count is up to 50" not in last

    # No doc outside the ADRs still asks the question, or says the load reads S3 itself.
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        for stale in ("read S3 directly", "mirror the bucket", "Decide when `make load` is built"):
            assert stale not in text, f"{path.relative_to(ROOT)}: {stale}"


def test_adr_0023_one_rule_picks_the_warehouse_and_the_docs_agree():
    adr = _read(f"docs/adr/{ADR_0023}")
    assert adr.startswith("# 0023: One rule picks the warehouse, and dbt asks the loader for it\n")
    header = _header(ADR_0023)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-20" in header

    # The choice, and the two ways it was not made.
    decision = _section(adr, "## Decision")
    for fact in (
        "`python -m ingestion.warehouse_path`",
        "`DBT_DUCKDB_PATH`",
        "**No default.**",
        "Absolute.",
        "**One target.**",
        "`make build`",
        "committed",
    ):
        assert fact in decision, fact
    alternatives = _section(adr, "## Alternatives considered")
    for lead, why_not in (
        ("Two dbt targets, `fake` and `real`:", "written twice"),
        ("Run dbt from a Python wrapper:", "a plain `dbt build`"),
    ):
        assert why_not in _bullet(alternatives, lead), lead
    consequences = _section(adr, "## Consequences")
    for fact in (
        "About a second of Python start-up",
        "doesn't show which file",
        "A bare `dbt build` fails",
        "MotherDuck",
    ):
        assert fact in consequences, fact

    # The repo is public: no link to a private place, no absolute path, no em dash.
    assert "\u2014" not in adr
    assert not re.search(r"/Users/|/home/", adr)
    assert re.search(rf"^- \[0023\]\({re.escape(ADR_0023)}\): ", _read(ADR_INDEX), re.MULTILINE)

    # The README and the architecture link it. Since phase 2, step 3, they say the first
    # model is built (the ADR 0024 test below pins which), and still claim no mart is.
    readme = _read("README.md")
    architecture = _read("docs/architecture.md")
    assert f"(docs/adr/{ADR_0023})" in readme
    assert f"(adr/{ADR_0023})" in architecture
    run_it = _section(readme, "## Run it")
    assert "make build" in run_it
    assert "no models yet" not in run_it
    assert "then builds and tests the models" in run_it
    assert "`make docs` is its own change after the staging models" in run_it
    assert "`make docs` comes with the first models" not in run_it
    assert "once phase 2 builds them" not in readme
    # `dim_date` and the two facts were once held here as not built. Each has its own test
    # further down now, which pins that the README says it is.
    assert "`dim_date` is built too" in readme
    assert "`int_sessions`, `fct_sessions` and `fct_plays` are built too" in readme
    transform = [line for line in architecture.splitlines() if line.startswith("5. **Transform.**")]
    assert len(transform) == 1
    assert "models come in step 3" not in transform[0]
    assert "The first model, `stg_plays`, is built" in transform[0]
    assert f"([ADR 0023](adr/{ADR_0023}))" in transform[0]


# The catalogue's staging models, with what one row of each is, as the data model says it.
CATALOGUE_STAGING = {
    "stg_tracks": "`track_id`.",
    "stg_albums": "`album_id`.",
    "stg_track_artists": "artist credit on a track, a `track_id` and an `artist_id`.",
    "stg_album_artists": (
        "artist credit on an album, an `album_id` and an `artist_id`, from the album's own list."
    ),
}
# Which tables carry `user_id` and which don't (ADR 0025), in the order the ADR lists them.
LISTENING_TABLES = [
    "stg_plays",
    "stg_playlists",
    "int_sessions",
    "fct_plays",
    "fct_sessions",
    "mart_monthly_top",
    # Phase 4's mart: one row per user and track, so it is about my listening (ADR 0035).
    "mart_track_first_play",
    # The sync's runs, gaps and days: what one user's sync did (ADR 0037).
    "stg_sync_runs",
    "stg_response_plays",
    "fct_sync_runs",
    "fct_possible_gaps",
    "mart_sync_days",
    "mart_playlist_answers",
]
TABLES_WITHOUT_USER_ID = [
    *CATALOGUE_STAGING,
    "dim_track",
    "dim_album",
    "dim_artist",
    "bridge_track_artist",
    "bridge_album_artist",
    "dim_date",
    "dim_playlist",
]


# The catalogue's marts: the grain the data model's table gives each, what one row of each is
# as its bullet says it, and its columns as built, in order.
CATALOGUE_MARTS = {
    "dim_track": (
        "One track",
        "`track_id`.",
        ["track_id", "track_uri", "isrc", "track_name", "album_id", "duration_ms"],
    ),
    "dim_album": (
        "One album release",
        "`album_id`.",
        ["album_id", "album_name", "album_type", "release_year", "total_tracks", "album_image_url"],
    ),
    "dim_artist": ("One artist", "`artist_id`.", ["artist_id", "artist_name"]),
    "bridge_track_artist": (
        "One track–artist pair",
        "track–artist pair, a `track_id` and an `artist_id`.",
        ["track_id", "artist_id", "artist_position"],
    ),
    "bridge_album_artist": (
        "One album–artist pair",
        "album–artist pair, an `album_id` and an `artist_id`.",
        ["album_id", "artist_id", "artist_position"],
    ),
}
# The calendar's columns as built, in order, and how the star schema draws each one.
DIM_DATE_COLUMNS = [
    "date_day",
    "week_start",
    "year_month",
    "year",
    "month",
    "day_of_week",
    "day_name",
    "is_weekend",
]
DIM_DATE_DRAWN = [
    "date date_day PK",
    "date week_start",
    "string year_month",
    "int year",
    "int month",
    "int day_of_week",
    "string day_name",
    "bool is_weekend",
]
# The sessions and the two facts: the grain the data model's table gives each, what one row
# of each is as its bullet says it, and its columns as built, in order.
SESSION_MODELS = {
    "int_sessions": (
        "One play, with the session it is in (new session after more than 30 min without a play)",
        "play, a `user_id`, `played_at` and `track_id`, with the session the play is in.",
        ["user_id", "played_at", "track_id", "session_id", "session_started_at"],
    ),
    # `skips` came with the union (ADR 0032), and so did the last four of fct_plays.
    # `hour_nz` came in phase 4, straight after `date_nz`.
    "fct_sessions": (
        "One listening session",
        "listening session, a `session_id`.",
        ["session_id", "user_id", "started_at", "ended_at", "date_nz", "tracks_played", "skips"],
    ),
    "fct_plays": (
        "One play",
        "play, a `user_id`, `played_at` and `track_id`.",
        [
            "user_id",
            "played_at",
            "date_nz",
            "hour_nz",
            "track_id",
            "album_id",
            "session_id",
            "context_type",
            "context_uri",
            "playlist_id",
            "source",
            "ms_played",
            "skipped",
            "is_stream",
            "is_counted",
        ],
    ),
}
# How the star schema draws the two facts. Until the union the columns the export brings
# were drawn ahead of what was built. They are built now, with `is_counted` beside them
# (ADR 0032), so each fact is drawn as built. `hour_nz` is drawn under the day it is the
# hour of (phase 4).
FCT_PLAYS_DRAWN = [
    "int user_id",
    "timestamptz played_at",
    "string track_id FK",
    "string album_id FK",
    "date date_nz FK",
    "int hour_nz",
    "string session_id FK",
    "int ms_played",
    "bool is_stream",
    "bool skipped",
    "bool is_counted",
    "string source",
    "string context_type",
    "string context_uri",
    "string playlist_id FK",
]
FCT_SESSIONS_DRAWN = [
    "string session_id PK",
    "int user_id",
    "timestamptz started_at",
    "timestamptz ended_at",
    "date date_nz FK",
    "int tracks_played",
    "int skips",
]
# What the diagram draws that is not built yet: nothing, on either fact, since the union.
# It was `ms_played`, `is_stream` and `skipped` on fct_plays and `skips` on fct_sessions.
DRAWN_AHEAD = {"fct_plays": [], "fct_sessions": []}
CAME_WITH_THE_EXPORT = {
    "fct_plays": ["ms_played", "is_stream", "skipped", "is_counted"],
    "fct_sessions": ["skips"],
}
# The last three models of phase 2, in the order they were built: the grain the data model's
# table gives each and the step it names, what one row of each is as its paragraph says it,
# and its columns as built, in order.
LAST_MODELS = {
    "stg_playlists": (
        "One playlist per user, from its latest answer",
        "Phase 2, step 3",
        "playlist per user, a `user_id` and a `playlist_id`.",
        [
            "user_id",
            "playlist_id",
            "playlist_name",
            "description",
            "owner_name",
            "is_public",
            "is_collaborative",
            "image_url",
            "snapshot_id",
            "last_fetched_at",
            "last_fetched_at_nz",
        ],
    ),
    "dim_playlist": (
        "One playlist played from",
        "Phase 2, step 4",
        "playlist played from, a `playlist_id`.",
        [
            "playlist_id",
            "playlist_name",
            "description",
            "owner_name",
            "is_public",
            "is_collaborative",
            "image_url",
            "last_fetched_at",
            "last_fetched_at_nz",
        ],
    ),
    "mart_monthly_top": (
        "One track per user per NZ month, ranked",
        "Phase 2, step 4",
        "track per user per New Zealand month, a `user_id`, `year_month` and `track_id`.",
        ["user_id", "year_month", "track_id", "plays", "rank"],
    ),
}
LAST_THREE = list(LAST_MODELS)
LAST_THREE_NAMED = "`stg_playlists`, `dim_playlist` and `mart_monthly_top`"
# How the star schema draws the playlist dimension: with exactly the columns built.
DIM_PLAYLIST_DRAWN = [
    "string playlist_id PK",
    "string playlist_name",
    "string description",
    "string owner_name",
    "bool is_public",
    "bool is_collaborative",
    "string image_url",
    "timestamptz last_fetched_at",
    "string last_fetched_at_nz",
]
# What the architecture and the README said was still to come of phase 3, word for word.
# `raw.plays_export` was the last of the three until the export's part of the load was
# built (phase 3, step 5). The union is the next step, so it took that place. The real
# export's first load stood beside it until the load was run: that is done, the docs say
# so in the sentence above this one (REAL_EXPORT_LOADED), and the track lookups' first
# real run took its place (phase 3, step 7). The union is built now (phase 3, step 6, ADR
# 0032), on fake data, so what took its place was its first real build: no real `make all`
# had run on the two sources together. Both have happened since, so nothing of phase 3 is
# still to come, and no doc holds the sentence.
STILL_TO_COME_IN_PHASE_3 = (
    "The track lookups' first real run and the first real build of the two sources together "
    "are still to come"
)
# What the same two docs say in its place, word for word: the last two things of phase 3
# have happened. What each one gave is in the tests of the lookups' and the union's docs.
HAPPENED_IN_PHASE_3 = (
    "The track lookups' first real run and the first real build of the two sources together "
    "have both happened"
)
# What the README and the architecture say of the lookups' first real run, word for word,
# where each said "The first real run is still to come: no track of mine has been looked
# up, and my `raw.tracks` is empty." It says how the run ended and what follows it, and
# gives no count of tracks, no day and no length of the run.
LOOKUPS_FIRST_REAL_RUN = (
    "The first real run has happened. It stopped by design when Spotify answered that the "
    "app's quota was used up (a 429 with `QUOTA_EXCEEDED`). The answers it saved are kept, "
    "and `make load` has loaded them into my `raw.tracks`. The rest are looked up in later "
    "runs of `make enrich CONFIRM=1`, one after each wait Spotify asks for, and each run "
    "picks up where the last stopped. Until then a track not looked up yet stays a name-only "
    "row (`stg_tracks.source` is `export`)."
)
LOOKUPS_FIRST_REAL_RUN_TO_COME = (
    "The first real run is still to come: no track of mine has been looked up, and my "
    "`raw.tracks` is empty."
)
# How step 7's cell in the phase's spec ends, word for word: the same account, after the
# mark. The cell ended "**Next:** the first real run of `make enrich CONFIRM=1`, which is
# still to come: no track of mine has been looked up." until the run was made.
LOOKUPS_STEP_DONE = (
    "**Done:** the first real run of `make enrich CONFIRM=1` happened. It stopped by design "
    "when Spotify answered that the app's quota was used up (a 429 with `QUOTA_EXCEEDED`). "
    "The answers it saved are kept, and `make load` has loaded them into `raw.tracks`. The "
    "rest are looked up in later runs of `make enrich CONFIRM=1`, one after each wait "
    "Spotify asks for, and each run picks up where the last stopped. Until then a track not "
    "looked up yet stays a name-only row."
)
# What the same two docs say of the real export's load, word for word, just before it.
REAL_EXPORT_LOADED = (
    "The real export is loaded into `raw.plays_export`: its row count and date range "
    "equalled the dry run's, and the download is deleted from my laptop."
)

# The models phase 2 has not built yet, which each doc listed after "Still to come" until
# the last three were built. None is left, and no doc has such a list.
STILL_TO_COME = []


def _model_columns(path: str, model: str) -> list[str]:
    """The columns a model's entry in a .yml file lists, in order."""
    text = _read(path)
    entry = text.partition(f"  - name: {model}\n")[2].partition("\n  - name: ")[0]
    assert entry, model
    return re.findall(r"^      - name: (\w+)$", entry, re.MULTILINE)


def _staging_columns(model: str) -> list[str]:
    """The columns a staging model's .yml entry lists, in order."""
    return _model_columns("transform/models/staging/_staging.yml", model)


def _marts_columns(model: str) -> list[str]:
    """The columns a mart's .yml entry lists, in order."""
    return _model_columns("transform/models/marts/_marts.yml", model)


def _names_in(text: str) -> list[str]:
    """Every name written in backticks, in order."""
    return re.findall(r"`(\w+)`", text)


def _said_to_be_built(text: str, model: str) -> list[str]:
    """Where `text` says a model is built now. "Is built from" and "is built in" are plans."""
    return re.findall(
        rf"`{re.escape(model)}`,? (?:is|are) (?:now |already )?built(?= ?[:.,;)]| and |$)",
        text,
        re.MULTILINE,
    )


def test_adr_0024_stg_plays_holds_the_play_only_and_the_docs_name_it_as_the_first_model_built():
    adr = _read(f"docs/adr/{ADR_0024}")
    assert adr.startswith(
        "# 0024: `stg_plays` holds the play only, "
        "and tracks, albums and artists get their own staging models\n"
    )
    header = _header(ADR_0024)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-21" in header

    # The choice, with the model's own columns, and the two ways it was not made.
    columns = _staging_columns("stg_plays")
    assert columns[:5] == ["user_id", "played_at", "date_nz", "hour_nz", "track_id"]
    # The ADR lists the eleven columns the model had when it was written. The union added
    # three, between `source` and `fetched_at` (ADR 0032, which this ADR's header points
    # to). Phase 4 added `hour_nz`, straight after `date_nz` and worked out by the ADR's own
    # rule, with the zone named: it changes no grain and no key, so the ADR is left as the
    # dated record it is. The model's columns are the ADR's eleven, those three and that
    # one, and no other.
    assert len(columns) == 15
    from_the_export = ["ms_played", "skipped", "is_stream"]
    assert columns[10:13] == from_the_export
    since_phase_4 = ["hour_nz"]
    as_decided = [name for name in columns if name not in [*from_the_export, *since_phase_4]]
    assert len(as_decided) == 11
    assert as_decided[:4] == ["user_id", "played_at", "date_nz", "track_id"]
    decision = _section(adr, "## Decision")
    (listed,) = [line for line in decision.splitlines() if line.startswith("`stg_plays` holds")]
    assert _names_in(listed.partition("these columns:")[2].partition(".")[0]) == as_decided
    assert (
        f"{ADR_0032_POINTER}`stg_plays` reads the export as well as the API: `source` is "
        "`api` or `export`, and `ms_played`, `skipped` and `is_stream` join the eleven "
        "columns listed below. It still holds the play only, on the same key."
    ) in header
    for fact in (
        "`stg_plays` holds the play only.",
        "their own staging models in step 4",
        "A play is one `user_id`, `played_at` and `track_id`.",
        "the one fetched last",
        "tie-break on `source_file`, then `position`",
        "A row with no `played_at` or no track ID",
        "`cast(played_at at time zone 'Pacific/Auckland' as date)`",
        "No model may rely on the session time zone.",
        "`played_at` stays a `timestamptz`",
        "when `context_type` is `playlist`, and null otherwise",
        "`source` is `api`.",
        "Staging models are views",
        "`main_staging`",
        "`generate_schema_name`",
        "The built-in `unique` test takes one column, and the key is three.",
        "`epoch_us(played_at)`",
        "an `accepted_values` test for `playlist`, `album` and `artist`, and a null passes",
    ):
        assert fact in decision, fact
    alternatives = _section(adr, "## Alternatives considered")
    for lead, why_not in (
        ("Carry the `track` JSON along:", "an untyped blob"),
        ("Everything flat:", "would change the grain"),
    ):
        assert why_not in _bullet(alternatives, lead), lead
    consequences = _section(adr, "## Consequences")
    for fact in (
        "IDs with no names",
        "The repeats are removed more than once",
        "`stg_playlists` is the next model.",
        "`make docs` is its own change after the staging models.",
    ):
        assert fact in consequences, fact

    # I gave no reason of my own, and the ADR says so and whose reasons it gives instead.
    why = _section(adr, "## Why")
    assert 'I picked "the play only" from three options on 2026-12-20.' in why
    assert "I gave no reason of my own." in why
    assert "The recommendation's reasons:" in why

    # The repo is public: no link to a private place, no absolute path, no em dash.
    assert "\u2014" not in adr
    assert not re.search(r"/Users/|/home/", adr)
    assert "notion" not in adr.lower()
    (index_line,) = re.findall(
        rf"^- \[0024\]\({re.escape(ADR_0024)}\): (.*)$", _read(ADR_INDEX), re.MULTILINE
    )
    assert "`stg_plays` holds the play only" in index_line
    assert "their own staging models in step 4" in index_line

    # The README and the architecture no longer say there are no models, and name
    # stg_plays as built, with the ADR beside it.
    readme = _read("README.md")
    architecture = _read("docs/architecture.md")
    run_it = _section(readme, "## Run it")
    (transform,) = [
        line for line in architecture.splitlines() if line.startswith("5. **Transform.**")
    ]
    for place, link in ((run_it, f"docs/adr/{ADR_0024}"), (transform, f"adr/{ADR_0024}")):
        assert "The first model, `stg_plays`, is built" in place
        assert _said_to_be_built(place, "stg_plays")
        assert f"([ADR 0024]({link}))" in place
    # Since the catalogue's staging models (the ADR 0025 test below), stg_plays is no longer
    # the only model, and `stg_playlists` is no longer the next thing built. Since the
    # catalogue's marts (the test after that), "the marts" are no longer all still to come:
    # each doc names the models that are, one by one. Since `dim_date` (its own test,
    # further down) it is not one of them. Since the sessions and the two facts (their own
    # test, further down) three were left. Since those three (their own test, the last of
    # these) none is: where each doc listed them as still to come it names them as built,
    # and the build made seventeen models. It makes eighteen since phase 4 added
    # `mart_track_first_play` (the ADR 0035 test, further down).
    for place in (run_it, transform):
        assert f"{LAST_THREE_NAMED} are built too." in place
        assert "That is every model of phase 2." in place
        assert "Still to come" not in place
    assert _names_in(LAST_THREE_NAMED) == LAST_THREE
    assert STILL_TO_COME == []
    assert (
        "twenty-four models: eight staging views, `int_sessions`, the catalogue's five "
        "marts, `dim_date`, `dim_playlist`, the two facts, `mart_monthly_top`, "
        "`mart_track_first_play`, and the sync's own four, `fct_sync_runs`, "
        "`fct_possible_gaps`, `mart_sync_days` and `mart_playlist_answers`" in run_it
    )
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        for stale in (
            "no models yet",
            "There are no models",
            "No model exists",
            "models come in step 3",
            "The first models come in step 3",
            "comes with the first models",
            "`stg_playlists` is next",
            "the marts come in step 4",
            "the first one, stg_plays, is built",
            "and the marts are still to come",
            "five staging models so far",
            "builds and tests the five.",
            "ten models so far",
            "builds and tests the ten.",
            "eleven models so far",
            "builds and tests the eleven.",
            "fourteen models so far",
            "builds and tests the fourteen.",
            "Still to come:",
            "Still to come in phase 2",
            "comes with `dim_playlist`",
            "`dim_playlist` is still to come",
        ):
            assert stale not in text, f"{path.relative_to(ROOT)}: {stale}"

    # The data model names it as built too, with the same columns, and says where
    # `make docs` now stands.
    data_model = _read("docs/data-model.md")
    (plays,) = [
        line for line in data_model.splitlines() if line.startswith("`stg_plays` is built:")
    ]
    assert _names_in(plays.partition("It holds the play only:")[2].partition(".")[0]) == columns
    assert "a view in `staging`" in plays
    assert f"([ADR 0024](adr/{ADR_0024}))" in plays
    assert data_model.splitlines()[2].startswith(
        "Column-level docs live in the dbt `.yml` files. "
        "`make docs` is its own change after the staging models (step 3 of phase 2):"
    )

    # Nothing names a model that isn't built as built: every model in the data model's
    # table other than the two raw tables `make load` builds, stg_plays, the catalogue's
    # four staging models and its five marts, dim_date, the sessions and the two facts, and
    # the last three. Phase 2 has no model still to come, so what was left was phase 3's
    # two raw tables. The export's is built now (phase 3, step 5), and so is the lookups'
    # (phase 3, step 7), so the table names no model that is still to come.
    models = re.findall(
        r"^\| `([\w.]+)` \|", _section(data_model, "## Phase 2 and 3 models"), re.MULTILINE
    )
    built = {
        "raw.plays_api",
        "raw.playlists_api",
        "raw.plays_export",
        "raw.tracks",
        "stg_plays",
        *CATALOGUE_STAGING,
        *CATALOGUE_MARTS,
        "dim_date",
        *SESSION_MODELS,
        *LAST_THREE,
    }
    assert built == set(models)
    not_built = [model for model in models if model not in built]
    assert sorted(not_built) == sorted(STILL_TO_COME)
    assert not_built == []
    assert _said_to_be_built(data_model, "raw.plays_export")
    assert _said_to_be_built(data_model, "raw.tracks")
    # Built as a raw table, and read by no model until the catalogue's staging models
    # began to (phase 3, step 8, ADR 0033). The line said "No model reads it yet" until then.
    tracks_line = data_model.split("`raw.tracks` is built", 1)[1].split("\n")[0]
    assert "No model reads it yet" not in tracks_line
    assert (
        "The catalogue's four staging models read its found answers (phase 3, step 8, "
        f"[ADR 0033](adr/{ADR_0033}))." in tracks_line
    )
    # While a model in the table was still to come, a loop here read every doc and failed
    # one that called it built. The last such model was `raw.tracks`. Nothing is left for
    # the loop to read for, so it is gone, and what it guarded is held the other way
    # round: the docs say the lookups' table and `make enrich` are built, each where it
    # is described. The pieces of phase 3 that are not built (the union, the marts'
    # rebuild) are no model in this table, and the export's own tests hold those.
    assert "`raw.tracks` is built: `make load` builds it as a full refresh" in data_model
    assert "The track lookups are built (phase 3)." in _read("README.md")
    lookups_step = _table_row(_section(_read(PHASE_3), "## Scope"), "7")[2]
    assert "**Built:** `make enrich` (`ingestion/lookups/enrich_tracks.py`)" in lookups_step
    assert (ROOT / "ingestion" / "lookups" / "enrich_tracks.py").is_file()
    # The check itself can tell a claim from a plan.
    assert _said_to_be_built("`fct_plays` is built: a table.", "fct_plays")
    assert _said_to_be_built("The first mart, `fct_plays`, is built.", "fct_plays")
    assert not _said_to_be_built("`dim_playlist` is built from them.", "dim_playlist")


def test_adr_0025_says_which_tables_carry_user_id_and_the_docs_follow_it():
    adr = _read(f"docs/adr/{ADR_0025}")
    assert adr.startswith(
        "# 0025: Tables about my listening carry `user_id`, "
        "and the catalogue and the calendar don't\n"
    )
    header = _header(ADR_0025)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-21" in header
    (changes,) = [line for line in header if line.startswith("- **Changes:** ")]
    assert 'the convention "`user_id` on every table" in `CLAUDE.md`' in changes
    assert f"[ADR 0024]({ADR_0024})" in changes

    # The choice: each table by name, on one side or the other.
    decision = _section(adr, "## Decision")
    assert "Tables about my listening carry `user_id`." in decision
    assert "Tables about the catalogue and the calendar don't." in decision
    assert "dimensions describe the catalogue, and facts describe a user's listening" in decision
    carries = _bullet(decision, "With `user_id`:")
    assert _names_in(carries.partition(":**")[2].partition(".")[0]) == LISTENING_TABLES
    assert "the default is still `1`" in carries
    without = _bullet(decision, "Without:")
    assert _names_in(without) == TABLES_WITHOUT_USER_ID
    assert not set(LISTENING_TABLES) & set(TABLES_WITHOUT_USER_ID)
    assert "keep the `user_id` they have" in _bullet(decision, "The raw tables are not changed.")
    assert "A test fails if one of them gains a `user_id` column." in decision

    # The option turned down, and the third reading, which is wrong.
    alternatives = _section(adr, "## Alternatives considered")
    for lead, why_not in (
        ("Every table, as the rule said:", "their own copy of the catalogue"),
        (
            "`user_id` as a plain column on a dimension keyed by its ID alone:",
            "would name one user while another plays the same track",
        ),
    ):
        assert why_not in _bullet(alternatives, lead), lead
    assert "this one is wrong" in _bullet(
        alternatives, "`user_id` as a plain column on a dimension keyed by its ID alone:"
    )

    # I gave no reason of my own, and the ADR says so and whose reasons it gives instead.
    why = _section(adr, "## Why")
    assert "I picked this from two options on 2026-12-21." in why
    assert "I took the recommendation and gave no reason of my own." in why
    assert "The recommendation's reasons:" in why
    assert "A track is the same track whoever plays it" in why

    # The repo is public: no link to a private place, no absolute path, no em dash.
    assert "\u2014" not in adr
    assert not re.search(r"/Users/|/home/", adr)
    assert "notion" not in adr.lower()

    # The index lists it, with every table that carries `user_id`, and ADR 0024, whose
    # "every table carries `user_id`" it changes, points to it.
    (index_line,) = re.findall(
        rf"^- \[0025\]\({re.escape(ADR_0025)}\): (.*)$", _read(ADR_INDEX), re.MULTILINE
    )
    assert _names_in(index_line.partition(".")[0]) == ["user_id", *LISTENING_TABLES]
    assert "`dim_date` and `dim_playlist` don't" in index_line
    pointer = f"- **Changed by:** [ADR 0025]({ADR_0025}). Not every table carries `user_id`"
    assert [line for line in _header(ADR_0024) if line.startswith(pointer)]
    assert "`Changed by` pointer" in _section(adr, "## Consequences")

    # The rule as reworded, in CLAUDE.md and in the data model, each with the ADR beside it.
    data_model = _read("docs/data-model.md")
    for text, lead, link in (
        (_read("CLAUDE.md"), "- **`user_id` on the tables about my listening**", "docs/adr/"),
        (data_model, "- `user_id` on the tables about my listening", "adr/"),
    ):
        (rule,) = [
            line for line in _section(text, "## Conventions").splitlines() if "`user_id`" in line
        ]
        assert rule.startswith(lead), rule
        assert _names_in(rule.partition(": ")[2].partition(".")[0]) == LISTENING_TABLES
        assert (
            "The catalogue (the track, album and artist models and both bridges), "
            "`dim_date` and `dim_playlist` have none" in rule
        )
        assert f"([ADR 0025]({link}{ADR_0025}))" in rule

    # No doc that describes the plan still says every table carries it.
    every_table = re.compile(
        r"user_id`?\*{0,2},? on every table|every table (?:carries|has|gets) (?:a )?`?user_id",
        re.IGNORECASE,
    )
    assert every_table.search("- **`user_id` on every table**, even though")
    assert every_table.search("- `user_id` on every table, even with one user.")
    assert every_table.search("and every table carries `user_id`.")
    for path in _non_adr_docs():
        found = every_table.search(path.read_text(encoding="utf-8"))
        assert not found, f"{path.relative_to(ROOT)}: {found.group(0)}"

    # The star schema agrees: `user_id` is drawn on the two facts and on nothing else.
    entities = dict(
        re.findall(r"^ {4}(\w+) \{\n(.*?)^ {4}\}", _er_diagram(data_model), re.DOTALL | re.M)
    )
    drawn_with = {name for name, columns in entities.items() if re.search(r"\buser_id\b", columns)}
    assert drawn_with == {"fct_plays", "fct_sessions"}
    assert drawn_with <= set(LISTENING_TABLES)
    assert set(entities) - drawn_with == set(TABLES_WITHOUT_USER_ID) - set(CATALOGUE_STAGING)

    # The four staging models are built, and the data model says so: in the table, in the
    # sentence that names them, and one by one with the grain and the columns the .yml lists.
    models = _section(data_model, "## Phase 2 and 3 models")
    for model, grain in (
        ("stg_tracks", "One track"),
        ("stg_albums", "One album"),
        ("stg_track_artists", "One artist credit on a track"),
        ("stg_album_artists", "One artist credit on an album"),
    ):
        assert _table_row(models, f"`{model}`") == [f"`{model}`", grain, "Phase 2, step 4"]
    named = "`stg_tracks`, `stg_albums`, `stg_track_artists` and `stg_album_artists`"
    (built,) = [line for line in models.splitlines() if line.startswith(f"{named} are built:")]
    assert "four views in `staging`" in built
    assert "the same rows of `raw.plays_api` as `stg_plays`" in built
    assert "the copy of its own thing that was fetched last" in built
    assert f"None has a `user_id` ([ADR 0025](adr/{ADR_0025}))." in built
    for model, row in CATALOGUE_STAGING.items():
        columns = _staging_columns(model)
        assert "user_id" not in columns, model
        (line,) = [
            line
            for line in models.splitlines()
            if line.startswith(f"- `{model}` has one row for each {row} Its columns: ")
        ]
        assert _names_in(line.partition("Its columns: ")[2].partition(".")[0]) == columns
    # stg_plays, a listening table, still lists it.
    assert _staging_columns("stg_plays")[0] == "user_id"

    # The README and the architecture name the four as built too, with the ADR beside them.
    run_it = _section(_read("README.md"), "## Run it")
    (transform,) = [
        line
        for line in _read("docs/architecture.md").splitlines()
        if line.startswith("5. **Transform.**")
    ]
    for place, link in ((run_it, "docs/adr/"), (transform, "adr/")):
        assert f"{named}" in place
        assert f"no `user_id` ([ADR 0025]({link}{ADR_0025}))" in place or (
            f"none with a `user_id` ([ADR 0025]({link}{ADR_0025}))" in place
        )
    assert "The catalogue's four staging models are built too" in run_it
    # Five staging views, since the catalogue's marts (the next test) five tables too,
    # since dim_date (the test after that) a sixth, since the sessions and the two facts
    # (the test after that one) a sixth view and two more tables, and since the last three
    # models (the last of these tests) a seventh view and two more tables again. Seventeen
    # until phase 4 added one more table, `mart_track_first_play` (the ADR 0035 test), and
    # eighteen until it added the sync's two views and four tables (ADR 0037).
    assert (
        "`make build` runs the raw tables' tests, then builds and tests the twenty-four."
        in transform
    )


def test_the_catalogue_marts_are_built_and_the_docs_name_them_with_the_columns_built():
    data_model = _read("docs/data-model.md")
    models = _section(data_model, "## Phase 2 and 3 models")
    named = (
        "`dim_track`, `dim_album`, `dim_artist`, `bridge_track_artist` and `bridge_album_artist`"
    )
    assert _names_in(named) == list(CATALOGUE_MARTS)

    # The data model: each is in the table, the five are named as built, and each has a
    # bullet with what one row is and the columns the .yml lists, which are the ones built.
    (built,) = [line for line in models.splitlines() if line.startswith(f"{named} are built:")]
    assert "five tables in `marts`" in built
    assert "made again, whole, on every build" in built
    assert f"None has a `user_id` ([ADR 0025](adr/{ADR_0025}))." in built
    for model, (grain, row, columns) in CATALOGUE_MARTS.items():
        assert _table_row(models, f"`{model}`") == [f"`{model}`", grain, "Phase 2, step 4"]
        assert _marts_columns(model) == columns, model
        assert "user_id" not in columns, model
        (line,) = [
            line
            for line in models.splitlines()
            if line.startswith(f"- `{model}` has one row for each {row} Its columns: ")
        ]
        assert _names_in(line.partition("Its columns: ")[2].partition(".")[0]) == columns

    # dim_artist is the one with a rule of its own, and the data model says it.
    (artists,) = [line for line in models.splitlines() if line.startswith("- `dim_artist` has")]
    for said in (
        "every artist in either credits model, once",
        "a compilation's album artist, who is on no track, is there",
        "The name is the one on the credit fetched last.",
        "a tie goes to a track's credit before an album's, then to the highest track or album "
        "ID, then to the highest name",
        "The row never depends on the order the credits are read in.",
    ):
        assert said in artists, said

    # The tests that stand in for constraints. Phase 2 has no model still to build: where
    # the data model listed them, it says so.
    for said in (
        "Each table's key is tested.",
        "A `relationships` test checks both bridges against `dim_artist`, each bridge against "
        "its track or album, and `dim_track.album_id` against `dim_album`.",
        "Two more tests fail any track, and any album, that doesn't have exactly one "
        "position-0 row in its bridge, so a track with no artists stops the build.",
        "That is every model of phase 2.",
    ):
        assert said in models, said
    assert "Still to come in phase 2" not in models
    for name in (
        "assert_dim_track_has_exactly_one_position_0_artist",
        "assert_dim_album_has_exactly_one_position_0_artist",
    ):
        assert (ROOT / "transform" / "tests" / f"{name}.sql").is_file(), name

    # The star schema draws four of the five with exactly the columns built. dim_artist is
    # drawn as phase 4's snapshot will leave it, and the doc says which columns wait.
    entities = dict(
        re.findall(r"^ {4}(\w+) \{\n(.*?)^ {4}\}", _er_diagram(data_model), re.DOTALL | re.M)
    )
    drawn = {
        name: re.findall(r"^ {8}\w+ (\w+)", columns, re.MULTILINE)
        for name, columns in entities.items()
    }
    snapshot_columns = ["popularity", "valid_from", "valid_to"]
    for model, (_, _, columns) in CATALOGUE_MARTS.items():
        waiting = snapshot_columns if model == "dim_artist" else []
        assert drawn[model] == [*columns, *waiting], model
    assert (
        "today it has `artist_id` and `artist_name`, and `popularity`, `valid_from` and "
        "`valid_to` come with phase 4's snapshot. "
        "The other four catalogue tables are built with the columns drawn."
    ) in data_model
    joins = _er_joins(data_model)
    for join in (
        "dim_track ||--o{ bridge_track_artist : track_id",
        "dim_artist ||--o{ bridge_track_artist : artist_id",
        "dim_album ||--o{ bridge_album_artist : album_id",
        "dim_artist ||--o{ bridge_album_artist : artist_id",
    ):
        assert joins.count(join) == 1, join

    # The README and the architecture name the five as built too, with ADR 0009 beside them.
    run_it = _section(_read("README.md"), "## Run it")
    (transform,) = [
        line
        for line in _read("docs/architecture.md").splitlines()
        if line.startswith("5. **Transform.**")
    ]
    link = "0009-artists-only-through-bridges.md"
    for place, folder in ((run_it, "docs/adr/"), (transform, "adr/")):
        assert f"The first marts are built from those four: {named}" in place
        assert "a `relationships` test" in place
        assert "exactly one position-0 artist" in place
        assert f"([ADR 0009]({folder}{link}))" in place
        # After the staging models it reads, and before the last three models, which were
        # still to come when these were built.
        assert (
            place.index("`stg_album_artists`")
            < place.index("The first marts are built")
            < place.index(f"{LAST_THREE_NAMED} are built too.")
        )
    assert "tables in the `marts` schema" in run_it
    assert "five tables in `marts`" in transform

    # No doc that describes the plan says a model still to come is built. None is left to
    # come: mart_monthly_top was the last, and the data model now says it is built. The
    # check can still tell a model that is built from one that is only planned.
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        for model in STILL_TO_COME:
            assert not _said_to_be_built(text, model), f"{path.relative_to(ROOT)}: {model}"
    assert _said_to_be_built(built, "bridge_album_artist")
    assert _said_to_be_built(models, "mart_monthly_top")
    assert not _said_to_be_built("`mart_monthly_top` is built from the star.", "mart_monthly_top")


def test_dim_date_is_built_and_the_docs_name_it_with_the_columns_built():
    data_model = _read("docs/data-model.md")
    models = _section(data_model, "## Phase 2 and 3 models")

    # The .yml lists the eight columns built, and no user_id (ADR 0025).
    assert _marts_columns("dim_date") == DIM_DATE_COLUMNS
    assert len(DIM_DATE_COLUMNS) == 8
    assert "user_id" not in DIM_DATE_COLUMNS
    assert "dim_date" in TABLES_WITHOUT_USER_ID

    # The data model: it is in the table, named as built, with what one row is, the columns
    # the .yml lists, where it starts and ends, and why it ends there.
    assert _table_row(models, "`dim_date`") == [
        "`dim_date`",
        "One NZ calendar day",
        "Phase 2, step 4",
    ]
    (built,) = [line for line in models.splitlines() if line.startswith("`dim_date` is built:")]
    assert _said_to_be_built(built, "dim_date")
    assert _names_in(built.partition("Its columns: ")[2].partition(".")[0]) == DIM_DATE_COLUMNS
    for said in (
        "a table in `marts` with one row for each New Zealand calendar day, a `date_day`.",
        "The days are counted, not read off the plays (a date spine).",
        "It starts on the day of the first play and ends on the day of the last sync that was "
        "loaded, the newest `fetched_at` in `stg_plays` as a New Zealand day.",
        "So a day with no plays has a row and shows as zero, and the quiet days after the last "
        "play are there too.",
        # The zero is only as good as the sync: the doc says when it holds, and points at
        # the check `make load` prints and the ADR behind it.
        "That zero is true as long as the sync kept up: a response holds the last 50 plays, "
        "so more than 50 plays between two syncs loses some, and `make load` prints the "
        "possible gaps ([ADR 0006](adr/0006-sync-keeps-no-cursor.md)).",
        "`week_start` is the Monday",
        "`day_of_week` runs from 1 for Monday to 7 for Sunday",
        "`year_month` is text like `2026-11`",
        "`is_weekend` is true on Saturday and Sunday",
        "Nothing in it reads the clock or the session's time zone",
        f"it has no `user_id` ([ADR 0025](adr/{ADR_0025})).",
        # Until the union this said "Phase 3 has to revisit where it ends, because export
        # plays have no fetch time." Phase 3 did, and the doc now says what it found.
        f"Phase 3 left both ends' rules as they were ([ADR 0032](adr/{ADR_0032})).",
        "The first play is the export's once the export is loaded, so the table starts "
        "years earlier.",
        "A play only the export has carries no `fetched_at`, so it never moves the last day, "
        "and a play both sources have keeps the API's.",
        "A warehouse with export plays and no API play at all would have no last day and "
        "no rows",
    ):
        assert said in built, said
    assert "has to revisit" not in built
    # After the catalogue's marts, and before the last three models, which were still to
    # come when it was built. Nothing is still to come now.
    assert (
        models.index("`bridge_album_artist` are built:")
        < models.index("`dim_date` is built:")
        < models.index("`stg_playlists` is built:")
    )
    assert "dim_date" not in STILL_TO_COME
    assert len(STILL_TO_COME) == 0
    assert "Still to come in phase 2" not in models

    # The star schema draws it with exactly the eight columns built, in the order built,
    # and the plays' day still joins to it.
    entities = dict(
        re.findall(r"^ {4}(\w+) \{\n(.*?)^ {4}\}", _er_diagram(data_model), re.DOTALL | re.M)
    )
    assert [line.strip() for line in entities["dim_date"].splitlines()] == DIM_DATE_DRAWN
    assert [line.split()[1] for line in DIM_DATE_DRAWN] == DIM_DATE_COLUMNS
    assert _er_joins(data_model).count("fct_plays }o--|| dim_date : date_nz") == 1
    assert (
        "The other four catalogue tables are built with the columns drawn. So is `dim_date`."
        in data_model
    )

    # The README and the architecture name it as built too, in the same words: where it
    # starts, where it ends, and why. Neither lists a model as still to come.
    run_it = _section(_read("README.md"), "## Run it")
    (transform,) = [
        line
        for line in _read("docs/architecture.md").splitlines()
        if line.startswith("5. **Transform.**")
    ]
    for place, folder in ((run_it, "docs/adr/"), (transform, "adr/")):
        assert (
            "`dim_date` is built too: a table in `marts` with one row per New Zealand calendar "
            "day, counted from the day of the first play to the day of the last sync that was "
            "loaded, so a day with no plays has a row and shows as zero, and the quiet days "
            "after the last play are there too. That zero is true as long as the sync kept up: "
            "a response holds the last 50 plays, so more than 50 plays between two syncs loses "
            "some, and `make load` prints the possible gaps "
            f"([ADR 0006]({folder}0006-sync-keeps-no-cursor.md))." in place
        )
        assert (
            place.index("The first marts are built")
            < place.index("`dim_date` is built too")
            < place.index(f"{LAST_THREE_NAMED} are built too.")
        )
        to_come = place.partition("Still to come: ")[2].partition(".")[0]
        assert _names_in(to_come) == STILL_TO_COME
    assert (
        "twenty-four models: eight staging views, `int_sessions`, the catalogue's five "
        "marts, `dim_date`, `dim_playlist`, the two facts, `mart_monthly_top`, "
        "`mart_track_first_play`, and the sync's own four, `fct_sync_runs`, "
        "`fct_possible_gaps`, `mart_sync_days` and `mart_playlist_answers`" in run_it
    )
    assert "then builds and tests the twenty-four." in transform

    # The ADR the docs point at is there, and says what a gap is.
    adr_0006 = _read("docs/adr/0006-sync-keeps-no-cursor.md")
    assert "Every run asks for the last 50 plays" in adr_0006
    assert "some plays may have been missed in between" in adr_0006

    # No doc that describes the plan still lists it as to come, and none still says a day
    # with no plays is a true zero outright: more than 50 plays between two syncs loses
    # some, so the zero holds only while the sync kept up. The model and its .yml are held
    # to the same.
    described = [
        *_non_adr_docs(),
        ROOT / "transform" / "models" / "marts" / "_marts.yml",
        ROOT / "transform" / "models" / "marts" / "dim_date.sql",
    ]
    for path in described:
        text = path.read_text(encoding="utf-8")
        for stale in (
            "is a true zero.",
            "true zero",
            "is a day the sync looked at",
        ):
            assert stale not in " ".join(text.split()), f"{path.relative_to(ROOT)}: {stale}"
        for line in text.splitlines():
            if "Still to come" in line:
                listed = line.partition("Still to come")[2].partition(".")[0]
                assert "dim_date" not in listed, path.relative_to(ROOT)


def test_the_sessions_and_the_two_facts_are_built_and_the_docs_name_them_with_the_columns_built():
    data_model = _read("docs/data-model.md")
    models = _section(data_model, "## Phase 2 and 3 models")
    named = "`int_sessions`, `fct_sessions` and `fct_plays`"
    assert _names_in(named) == list(SESSION_MODELS)

    # The Layers table has the new schema, between staging and the marts it feeds.
    layers = _section(data_model, "## Layers")
    assert re.findall(r"^\| `(\w+)` \|", layers, re.MULTILINE) == [
        "raw",
        "staging",
        "intermediate",
        "marts",
    ]
    layer = _table_row(layers, "`intermediate`")
    assert layer[1] == "dbt"
    assert "more than one mart" in layer[2] and "the session rule" in layer[2]

    # The data model: each is in the table, the three are named as built, and each has a
    # bullet with what one row is and the columns its .yml lists, which are the ones built.
    (built,) = [line for line in models.splitlines() if line.startswith(f"{named} are built:")]
    assert _said_to_be_built(built, "fct_plays")
    assert "a view in `intermediate` and two tables in `marts`" in built
    assert f"All three carry `user_id` ([ADR 0025](adr/{ADR_0025}))." in built
    bullets = {}
    for model, (grain, row, columns) in SESSION_MODELS.items():
        assert _table_row(models, f"`{model}`") == [f"`{model}`", grain, "Phase 2, step 4"]
        folder = "intermediate/_intermediate.yml" if model == "int_sessions" else "marts/_marts.yml"
        assert _model_columns(f"transform/models/{folder}", model) == columns, model
        assert "user_id" in columns and model in LISTENING_TABLES, model
        (bullets[model],) = [
            line
            for line in models.splitlines()
            if line.startswith(f"- `{model}` has one row for each {row} Its columns: ")
        ]
        listed = bullets[model].partition("Its columns: ")[2].partition(".")[0]
        assert _names_in(listed) == columns
    assert "session number" not in data_model

    # The session rule, with its edge and the order of the plays.
    for said in (
        "A play starts a new session when it is the user's first, or when its `played_at` is "
        "more than 30 minutes after the play before.",
        "Exactly 30 minutes is the same session.",
        "Plays are put in order by `played_at`, then `track_id`, within one user",
        "two users never share one",
        # Until the union both facts read int_sessions. fct_sessions is now made from
        # fct_plays (ADR 0032), so the doc says how each fact gets the one rule.
        "It is an intermediate model: the rule is written once, and both facts have it. "
        "`fct_plays` reads it, and `fct_sessions` is made from `fct_plays`.",
        "Every play is in a session, whether or not it counts as a play.",
    ):
        assert said in bullets["int_sessions"], said
    for said in (
        "`started_at` and `ended_at` are the session's first and last `played_at`",
        "`date_nz` is its first play's day",
        # The fact holds no length. The dashboard works one out from the two instants (the
        # ADR 0036 test, further down), and nothing builds minutes listened.
        "It has no length column",
        "so `ms_played` could give minutes listened, and nothing builds that",
        "The dashboard works out a session's length from the two instants, the time from its "
        f"first play to its last ([ADR 0036](adr/{ADR_0036})).",
        # What the union changed (ADR 0032): the count is the counted plays, the skips are
        # there, and what `played_at` marks is no longer open.
        "A session is made of every play in it, counted or not.",
        "`tracks_played` is how many of them count, and can be 0.",
        "`skips` is how many the export says were skipped, and null when no play of the "
        "session says",
        "`played_at` marks the end of a play",
    ):
        assert said in bullets["fct_sessions"], said
    assert "still open" not in bullets["fct_sessions"]
    for said in (
        "It has exactly the plays of `stg_plays`",
        "It has no `play_id`",
        f"`is_counted` says whether the play counts as a play ([ADR 0032](adr/{ADR_0032}))",
        "true for a play only the API has",
        "true when it ran 30 seconds or more and was not skipped",
        "A skipped or a short play is a row here with `is_counted` false, and no count "
        "includes it.",
    ):
        assert said in bullets["fct_plays"], said

    # The ID: what it is made of, why not the text, how long it lasts, and the known limit.
    (hashed,) = [line for line in models.splitlines() if line.startswith("`session_id` is a hash:")]
    for said in (
        "the `md5` of `user_id`, a `|` and `epoch_us` of the session's first `played_at`, "
        f"so it is text ([ADR 0026](adr/{ADR_0026})).",
        "`epoch_us` is the instant as a whole number of microseconds.",
        "The timestamp as text would follow the session's time zone",
        "A session's ID changes only when its first play changes.",
        "A session added earlier, which ends more than 30 minutes before the next one starts, "
        "changes no ID, and phase 3 adds years of those.",
        "A new play 30 minutes or less before a session's first play becomes its first play, "
        "so that ID changes.",
        "A new play between two sessions, 30 minutes or less from both, joins them into one "
        "instead, which keeps the earlier ID and drops the later one.",
        "One track longer than 30 minutes splits a session in two",
    ):
        assert said in hashed, said
    # It doesn't say that loading older plays changes no ID: a play can move a session's start
    # or join two sessions, and the export covers the days that are already here too.
    assert "changes no ID that is already here" not in models
    assert "loading older plays" not in models

    # The tests that stand in for constraints, each of the two singular ones with its file.
    for said in (
        "Each key is tested: `session_id` on `fct_sessions`, and the three columns of "
        "`int_sessions` and of `fct_plays` as one expression, as on `stg_plays`.",
        "A `relationships` test checks `fct_plays` against `dim_track`, `dim_album`, `dim_date` "
        "and `fct_sessions`, and `fct_sessions.date_nz` against `dim_date`.",
        "The one from `playlist_id` to `dim_playlist` is tested too: it skips a null, so a play "
        "that wasn't started from a playlist passes.",
        "one when `fct_plays` doesn't have exactly the plays of `stg_plays`",
        "one when a play's `album_id` differs from its track's in `dim_track` "
        "([ADR 0007](adr/0007-album-as-its-own-dimension.md)).",
        # What the union added (ADR 0032), as the lookups changed it (ADR 0033): the test
        # left out a play only the export has until `fct_plays` gave that play its track's
        # album.
        "That last test leaves no play out.",
        "A play only the export has takes the album of its track in `fct_plays`, by a join to "
        f"`stg_tracks` on the track ID ([ADR 0033](adr/{ADR_0033})), so a play of a track that "
        "has an album must carry it, and only a play of a track with no album may have none: "
        "a track with no lookup answer yet, or a not-found one.",
        "A play both sources have keeps the API's `album_id`: `fct_plays` tells the two apart "
        "by the fetch time in `stg_plays`, which only a play the API has carries.",
        "On `fct_plays`, `source` and the three flags (`skipped`, `is_stream` and `is_counted`) "
        "each have an `accepted_values` test, and `source` and `is_counted` are tested "
        "`not_null`.",
    ):
        assert said in models, said
    assert "leaves out a play only the export has" not in models
    for name in (
        "assert_fct_plays_has_the_rows_of_stg_plays",
        "assert_fct_plays_album_matches_dim_track",
    ):
        assert (ROOT / "transform" / "tests" / f"{name}.sql").is_file(), name
    # After the calendar, and before the last three models, which were still to come when
    # these three were built. Nothing is still to come now.
    assert (
        models.index("`dim_date` is built:")
        < models.index(f"{named} are built:")
        < models.index("`stg_playlists` is built:")
    )
    assert not set(SESSION_MODELS) & set(STILL_TO_COME)
    assert "Still to come in phase 2" not in models

    # The star schema draws session_id as text on both facts, fct_sessions with its day, and
    # the session's day joined to the calendar. Each fact is drawn with the columns built
    # and the ones phase 3's export fills, and the doc says which those are.
    diagram = _er_diagram(data_model)
    entities = dict(re.findall(r"^ {4}(\w+) \{\n(.*?)^ {4}\}", diagram, re.DOTALL | re.M))
    for model, drawn in (("fct_plays", FCT_PLAYS_DRAWN), ("fct_sessions", FCT_SESSIONS_DRAWN)):
        assert [line.strip() for line in entities[model].splitlines()] == drawn, model
        columns = [line.split()[1] for line in drawn]
        assert sorted(columns) == sorted([*SESSION_MODELS[model][2], *DRAWN_AHEAD[model]]), model
        # The export's columns are drawn, and built: none is ahead of the model any more.
        assert set(CAME_WITH_THE_EXPORT[model]) <= set(SESSION_MODELS[model][2]), model
        assert DRAWN_AHEAD[model] == [], model
    assert "string session_id FK" in FCT_PLAYS_DRAWN
    assert "string session_id PK" in FCT_SESSIONS_DRAWN
    assert "date date_nz FK" in FCT_SESSIONS_DRAWN
    assert "int session_id" not in diagram
    assert "int_sessions" not in entities  # the dashboard never reads it, so it isn't drawn
    joins = _er_joins(data_model)
    for join in (
        "fct_sessions }o--|| dim_date : date_nz",
        "fct_plays }o--|| dim_date : date_nz",
        # One or more plays to exactly one session: each play is in one, and none is empty.
        "fct_plays }|--|| fct_sessions : session_id",
        "fct_plays }o--|| dim_track : track_id",
        "fct_plays }o--|| dim_album : album_id",
    ):
        assert joins.count(join) == 1, join
    assert joins == _er_joins(_section(_read("README.md"), "## Data model"))
    # Until the union the doc said the two facts were drawn ahead, and that these columns
    # "come with phase 3's export". They came, so it says the facts are built as drawn.
    assert (
        "So is `dim_date`. The two facts are built as drawn: `ms_played`, `is_stream`, "
        "`skipped` and `is_counted` on `fct_plays`, and `skips` on `fct_sessions`, came with "
        f"phase 3's export ([ADR 0032](adr/{ADR_0032}))."
    ) in data_model
    assert "The two facts are drawn ahead" not in data_model

    # The README and the architecture name the three as built too, with the ADR beside them,
    # and neither lists a model as still to come: the last three follow, as built.
    architecture = _read("docs/architecture.md")
    run_it = _section(_read("README.md"), "## Run it")
    (transform,) = [
        line for line in architecture.splitlines() if line.startswith("5. **Transform.**")
    ]
    for place, folder in ((run_it, "docs/adr/"), (transform, "adr/")):
        assert f"{named} are built too." in place
        assert "more than 30 minutes without a play" in place
        assert f"([ADR 0026]({folder}{ADR_0026}))" in place
        assert f"([ADR 0007]({folder}0007-album-as-its-own-dimension.md))" in place
        assert (
            place.index("`dim_date` is built too")
            < place.index(f"{named} are built too.")
            < place.index(f"{LAST_THREE_NAMED} are built too.")
        )
        to_come = place.partition("Still to come: ")[2].partition(".")[0]
        assert _names_in(to_come) == STILL_TO_COME
    assert LAST_THREE == ["stg_playlists", "dim_playlist", "mart_monthly_top"]
    assert STILL_TO_COME == []
    assert "`int_sessions` is a view in the `intermediate` schema" in run_it
    assert "a view in `intermediate`" in transform
    # The warehouse has a fourth schema, and no doc still counts three.
    (warehouse,) = [
        line for line in architecture.splitlines() if line.startswith("4. **Warehouse.**")
    ]
    assert (
        "with four schemas: `raw` (written by loaders), and `staging`, `intermediate` and "
        "`marts` (written by dbt)." in warehouse
    )
    project = _read("transform/dbt_project.yml")
    assert "    intermediate:\n" in project
    assert "      +schema: intermediate\n" in project

    # No doc that describes the plan still counts three schemas or lists one of the three
    # as to come, and the .yml files don't either.
    described = [
        *_non_adr_docs(),
        ROOT / "transform" / "models" / "marts" / "_marts.yml",
        ROOT / "transform" / "models" / "intermediate" / "_intermediate.yml",
    ]
    for path in described:
        text = path.read_text(encoding="utf-8")
        assert "three schemas" not in text, path.relative_to(ROOT)
        for line in text.splitlines():
            if "Still to come" in line:
                listed = line.partition("Still to come")[2].partition(".")[0]
                for model in SESSION_MODELS:
                    assert f"`{model}`" not in listed, f"{path.relative_to(ROOT)}: {model}"


def test_the_last_three_models_are_built_and_the_docs_name_them_with_the_columns_built():
    data_model = _read("docs/data-model.md")
    models = _section(data_model, "## Phase 2 and 3 models")

    # The data model: each is in the table, named as built in a paragraph of its own, with
    # what one row is and the columns its .yml lists, which are the ones built.
    paragraphs = {}
    for model, (grain, step, row, columns) in LAST_MODELS.items():
        assert _table_row(models, f"`{model}`") == [f"`{model}`", grain, step]
        yml = "staging/_staging.yml" if model.startswith("stg_") else "marts/_marts.yml"
        assert _model_columns(f"transform/models/{yml}", model) == columns, model
        (paragraphs[model],) = [
            line for line in models.splitlines() if line.startswith(f"`{model}` is built: ")
        ]
        built = paragraphs[model]
        assert _said_to_be_built(built, model)
        assert f"with one row for each {row} Its columns: " in built
        assert _names_in(built.partition("Its columns: ")[2].partition(".")[0]) == columns
        # The two about my listening carry user_id, and the dimension doesn't (ADR 0025).
        assert ("user_id" in columns) == (model in LISTENING_TABLES), model
        assert f"([ADR 0025](adr/{ADR_0025}))" in built
        folder = "staging" if model.startswith("stg_") else "marts"
        assert (ROOT / "transform" / "models" / folder / f"{model}.sql").is_file(), model
    assert "dim_playlist" in TABLES_WITHOUT_USER_ID

    # stg_playlists: a view, the answer fetched last, and what stays as delivered.
    for said in (
        "a view in `staging`",
        "`raw.playlists_api` holds every answer the sync saved, and the view keeps the one "
        "fetched last, so a renamed playlist shows its new name.",
        "told apart by `source_file`",
        "`last_fetched_at` is the kept answer's `fetched_at`.",
        "`description` stays as delivered: an empty string stays empty and a null stays null.",
        "`image_url` is the first image, and null when there are none.",
        "A playlist that never got an answer has no row here.",
        "Its key is tested as one expression over the two columns, with `not_null` on each "
        "and on `last_fetched_at`.",
        "It carries `user_id`",
    ):
        assert said in paragraphs["stg_playlists"], said

    # dim_playlist: rows from the plays, details from the answers, type 1, and its tests.
    for said in (
        "a table in `marts`",
        "The rows come from the plays and the details from the answers: every playlist ID in "
        "`stg_plays`, once, left joined to `stg_playlists` "
        "([ADR 0010](adr/0010-playlist-as-its-own-dimension.md)).",
        "A playlist that never got an answer has a row with a null name and a null "
        "`last_fetched_at`, and a playlist with an answer and no play has no row.",
        "The latest answer overwrites the details (type 1), and no history is kept.",
        "It has no `user_id`",
        "the one fetched last is used, and the lower `user_id`'s when both were fetched at the "
        "same instant.",
        "`playlist_id` is tested `unique` and `not_null`, and a `relationships` test checks "
        "`fct_plays.playlist_id` against it.",
    ):
        assert said in paragraphs["dim_playlist"], said
    assert "snapshot_id" not in LAST_MODELS["dim_playlist"][3]
    # The foreign key is tested now, and no doc still says it waits for the dimension.
    assert (
        "The one from `playlist_id` to `dim_playlist` is tested too: it skips a null, so a play "
        "that wasn't started from a playlist passes." in models
    )

    # mart_monthly_top: every track of the month, how a tie ranks, where the month comes
    # from, and the test that adds the plays back up, with its file.
    for said in (
        "a table in `marts`",
        # Until the union every play counted, so these two said "every track played in the
        # month" and "the track's rows in `fct_plays`". A count is the counted rows now
        # (ADR 0032), and the doc says what that leaves out.
        "It holds every track with a counted play in the month, not only the top few.",
        "`plays` is the track's counted rows in `fct_plays` for that user and month: the rows "
        f"where `is_counted` is true ([ADR 0032](adr/{ADR_0032})).",
        "A track whose plays that month were all skipped or short has no row.",
        "1 for the most played: tied tracks share a rank and the next rank is skipped.",
        "The month is `dim_date`'s `year_month`, reached through the play's `date_nz`, so it "
        "is the New Zealand month and is never worked out from `played_at`.",
        "It is a summary counted from the star schema below, which is why the diagram doesn't "
        "draw it.",
        "Its key is tested as one expression over the three columns, every column is tested "
        "`not_null`, a `relationships` test checks `track_id` against `dim_track`",
        # "that user's rows" until the union: the counted ones now.
        "one more test checks that a user's `plays` add up to that user's counted rows in "
        "`fct_plays`.",
        # What that test protects, and what it doesn't: in a whole build two other tests
        # fail first and dbt skips the mart, so the doc doesn't say this one catches those.
        "On a build that passes, that test passing is the proof the totals hold.",
        "It guards the mart's own query: a join or a filter there that loses or repeats a play "
        "fails it.",
        "A play whose day is missing from `dim_date` fails the `relationships` test from "
        "`fct_plays.date_nz` first, and a day that is in `dim_date` twice fails its `unique` "
        "test first.",
        "dbt then skips `mart_monthly_top` and every test on it, so the totals test fails by "
        "itself only on such a change to the query, or when the mart is built alone.",
        "It carries `user_id`",
    ):
        assert said in paragraphs["mart_monthly_top"], said
    assert "one more test fails the build when a user's `plays` don't add up" not in data_model
    totals_test = "assert_mart_monthly_top_plays_add_up_to_fct_plays"
    assert (ROOT / "transform" / "tests" / f"{totals_test}.sql").is_file()
    # The test's own header, the model and the .yml say the same, and none says it is the
    # test that notices a play with no day.
    header = " ".join(
        line.partition("--")[2].strip()
        for line in _read(f"transform/tests/{totals_test}.sql").splitlines()
        if line.startswith("--")
    )
    for said in (
        "In a whole `dbt build`, this is not the test that catches those two.",
        "fails the relationships test from fct_plays.date_nz first",
        "fails dim_date's unique test first",
        "dbt then skips mart_monthly_top and every test on it, this one included.",
        "This test fails by itself in two cases.",
        "On a build that passes, this test passing is the proof that the totals hold.",
    ):
        assert said in header, said
    assert "This is the test that notices" not in header
    model = " ".join(_read("transform/models/marts/mart_monthly_top.sql").split())
    assert "When that test fails, dbt skips this model" in model
    assert "It guards this query." in model
    marts_yml = " ".join(_read("transform/models/marts/_marts.yml").split())
    assert "A test checks that, so on a build that passes the totals hold." in marts_yml
    assert "dbt then skips this table and its tests." in marts_yml

    # In the order built, after the sessions and the two facts, and then nothing is left.
    assert (
        models.index("`int_sessions`, `fct_sessions` and `fct_plays` are built:")
        < models.index("`stg_playlists` is built:")
        < models.index("`dim_playlist` is built:")
        < models.index("`mart_monthly_top` is built:")
        < models.index("That is every model of phase 2.")
    )
    assert "Still to come" not in data_model

    # The star schema draws dim_playlist with exactly the eight columns built, in the order
    # built, and the play's playlist joins to it: zero or more plays, to zero or one playlist.
    # The staging view and the summary are not drawn: the diagram stays a star.
    entities = dict(
        re.findall(r"^ {4}(\w+) \{\n(.*?)^ {4}\}", _er_diagram(data_model), re.DOTALL | re.M)
    )
    assert [line.strip() for line in entities["dim_playlist"].splitlines()] == DIM_PLAYLIST_DRAWN
    assert [line.split()[1] for line in DIM_PLAYLIST_DRAWN] == LAST_MODELS["dim_playlist"][3]
    assert "mart_monthly_top" not in entities
    assert "stg_playlists" not in entities
    joins = _er_joins(data_model)
    assert joins.count("fct_plays }o--o| dim_playlist : playlist_id") == 1
    assert "mart_monthly_top" not in joins
    assert joins == _er_joins(_section(_read("README.md"), "## Data model"))
    # The sentence before these two was "Their other columns are built as drawn." until
    # the union built the facts' last columns (ADR 0032). It now ends on that ADR.
    assert (
        f"came with phase 3's export ([ADR 0032](adr/{ADR_0032})). `dim_playlist` is built as "
        "drawn. `mart_monthly_top` is a summary counted from the star, so it is not drawn."
    ) in data_model
    assert "`dim_playlist` is still to come" not in data_model

    # The README and the architecture name the three as built too, after the sessions and
    # the two facts, with ADR 0010 beside the dimension, and count the models: seventeen
    # with these three, and eighteen since phase 4's `mart_track_first_play`.
    run_it = _section(_read("README.md"), "## Run it")
    (transform,) = [
        line
        for line in _read("docs/architecture.md").splitlines()
        if line.startswith("5. **Transform.**")
    ]
    for place, folder in ((run_it, "docs/adr/"), (transform, "adr/")):
        assert f"{LAST_THREE_NAMED} are built too." in place
        assert "one row per playlist per user" in place
        assert "one row per playlist played from" in place
        assert f"([ADR 0010]({folder}0010-playlist-as-its-own-dimension.md))" in place
        assert (
            "one row per track per user per New Zealand month, with its plays and its rank"
            in place
        )
        # "the rows of `fct_plays`" until the union: the mart counts the counted rows now.
        assert "the counted rows of `fct_plays`" in place
        assert (
            place.index("`int_sessions`, `fct_sessions` and `fct_plays` are built too.")
            < place.index(f"{LAST_THREE_NAMED} are built too.")
            < place.index("That is every model of phase 2.")
        )
    assert "`stg_playlists` is a view in the `staging` schema" in run_it
    assert "`stg_playlists` is a sixth staging view" in transform
    assert (
        "twenty-four models: eight staging views, `int_sessions`, the catalogue's five "
        "marts, `dim_date`, `dim_playlist`, the two facts, `mart_monthly_top`, "
        "`mart_track_first_play`, and the sync's own four, `fct_sync_runs`, "
        "`fct_possible_gaps`, `mart_sync_days` and `mart_playlist_answers`" in run_it
    )
    assert "then builds and tests the twenty-four." in transform

    # No doc that describes the plan, and no .yml, still lists a model as to come, says the
    # foreign key waits, or counts fourteen models.
    described = [
        *_non_adr_docs(),
        ROOT / "transform" / "models" / "staging" / "_staging.yml",
        ROOT / "transform" / "models" / "marts" / "_marts.yml",
    ]
    for path in described:
        text = " ".join(path.read_text(encoding="utf-8").split())
        for stale in (
            "Still to come:",
            "Still to come in phase 2",
            "still to come in phase 2",
            "`dim_playlist` is still to come",
            "comes with `dim_playlist`",
            "fourteen models",
            "builds and tests the fourteen",
            "So far these are",
        ):
            assert stale not in text, f"{path.relative_to(ROOT)}: {stale}"

    # The phase was not called finished until the real marts had been built. They have been,
    # so the README's status line moved on: phase 2 is built. Phase 3 is built since, on real
    # data too, so the line has moved on again and phase 4 is the one in progress.
    readme = _read("README.md")
    assert "> Status: **Phase 4 (dashboard)** in progress." in readme
    assert "> Status: **Phase 3 (export backfill)** in progress." not in readme
    # However it is worded, no sentence of the README names phase 2 or phase 3 as the one in
    # progress, alone or in a list of phases.
    in_progress = re.compile(r"(?i)\bphases? (?:[1-5](?:, | and ))*[23]\b.*\bin progress")
    for said in (
        "> Status: **Phase 3 (export backfill)** in progress.",
        "Phase 2 is in progress.",
        "Phases 2 and 3 are in progress.",
        "Phases 1, 2 and 3 are still in progress.",
    ):
        assert in_progress.search(said), said
    assert not in_progress.search("> Status: **Phase 4 (dashboard)** in progress.")
    for sentence in re.split(r"(?<=[.!?])\s+", readme):
        assert not in_progress.search(sentence), sentence


def test_adr_0026_sets_the_session_rule_and_the_session_id_and_the_index_lists_it():
    adr = _read(f"docs/adr/{ADR_0026}")
    assert adr.startswith(
        "# 0026: A new session starts after more than 30 minutes without a play, "
        "and its ID is a hash of the user and its first play\n"
    )
    header = _header(ADR_0026)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-22" in header

    # The format of ADR 0025: the same sections, in the same order, each with something in it.
    def sections(text: str) -> list[str]:
        return re.findall(r"^## (.+)$", text, re.MULTILINE)

    assert sections(adr) == sections(_read(f"docs/adr/{ADR_0025}"))
    assert sections(adr) == [
        "Context",
        "Decision",
        "Why",
        "Alternatives considered",
        "Consequences",
    ]
    for name in sections(adr):
        assert _section(adr, f"## {name}").strip(), name
    # A short page.
    assert len(adr.split()) < 750

    # The rule, with its edge and the order of the plays, and what the ID is made of.
    decision = _section(adr, "## Decision")
    for fact in (
        "A play starts a new session when it is the user's first play, or when its `played_at` "
        "is more than 30 minutes after the play before.",
        "Exactly 30 minutes is not a new session.",
        "Plays are put in order by `played_at`, then `track_id`, within one user",
        "`int_sessions`, a view in the `intermediate` schema, holds the rule",
        "`session_id` is the `md5` of `user_id`, a `|` and `epoch_us` of the session's first "
        "`played_at`.",
        "It is a `varchar`, on `int_sessions`, `fct_sessions` and `fct_plays`.",
        "The timestamp as text is never hashed",
        "The separator keeps the two numbers apart.",
    ):
        assert fact in decision, fact

    # I gave no reason of my own, and the ADR says so and whose reasons it gives instead.
    why = _section(adr, "## Why")
    assert "I picked the ID from three options on 2026-12-21." in why
    assert "I took the recommendation and gave no reason of my own." in why
    assert "The recommendation's reasons:" in why
    assert "The rule itself was not a choice" in why
    # How long an ID lasts, without the claim that phase 3 changes none of the IDs here.
    assert "A session's ID changes only when its first play changes." in why
    assert (
        "A session added earlier, which ends more than 30 minutes before the next one starts, "
        "changes no ID, and phase 3 adds years of those." in why
    )
    # Phase 3's export also covers the days already here, so no sentence says it leaves
    # every ID as it is.
    assert "leave the IDs as they are" not in adr
    assert "changes none of the IDs already here" not in adr

    # The two options turned down, each with what it would cost.
    alternatives = _section(adr, "## Alternatives considered")
    for lead, why_not in (
        ("A running number:", "renumbers all the later ones, and phase 3 does exactly that"),
        ("No ID at all:", "the foreign key is two columns"),
    ):
        assert why_not in _bullet(alternatives, lead), lead

    # What follows: when an ID changes on purpose, and the limit that is left as it is.
    consequences = _section(adr, "## Consequences")
    for fact in (
        "A new play 30 minutes or less before a session's first play becomes that session's "
        "first play, so the session's start changes and its ID with it. That is by design",
        "A new play between two sessions, 30 minutes or less from both, joins them into one "
        "instead. The joined session keeps the earlier ID and the later ID is gone.",
        "A session added earlier, which ends more than 30 minutes before the next one starts, "
        "leaves every ID as it was.",
        "Known limit: a single track longer than 30 minutes",
        "Phase 3 can revisit it once the export's `ms_played` settles whether `played_at` is the "
        "start or the end of a play.",
        "`fct_sessions` has no duration column",
    ):
        assert fact in consequences, fact

    # The repo is public: no link to a private place, no absolute path, no em dash.
    assert "\u2014" not in adr
    assert not re.search(r"/Users/|/home/", adr)
    assert "notion" not in adr.lower()

    # It changes no older ADR: it has no `Changes` line, and no other ADR points at it.
    assert not [line for line in header if line.startswith(("- **Changes:**", "- **Changed by:**"))]
    others = [
        path for path in sorted((ROOT / "docs" / "adr").glob("0*.md")) if path.name != ADR_0026
    ]
    # The template and ADRs 0001 to 0025 at least: a later ADR adds to the list.
    assert len(others) >= 26
    for path in others:
        text = path.read_text(encoding="utf-8")
        assert "ADR 0026" not in text and ADR_0026 not in text, path.name

    # The index lists it, straight after ADR 0025, with the rule and what the ID is.
    index = _read(ADR_INDEX)
    (index_line,) = re.findall(rf"^- \[0026\]\({re.escape(ADR_0026)}\): (.*)$", index, re.MULTILINE)
    assert "after more than 30 minutes without a play" in index_line
    assert "exactly 30 minutes is not a new one" in index_line
    assert "`session_id` is the `md5` of `user_id`" in index_line
    assert "not a running number" in index_line
    assert index_line.endswith("so an ID changes only when its session's first play does.")
    listed = [line for line in index.splitlines() if line.startswith("- [0")]
    (at,) = [n for n, line in enumerate(listed) if line.startswith(f"- [0025]({ADR_0025}): ")]
    assert listed[at + 1].startswith(f"- [0026]({ADR_0026}): ")

    # The data model, the README and the architecture each point at it.
    assert f"([ADR 0026](adr/{ADR_0026}))" in _read("docs/data-model.md")
    assert f"([ADR 0026](adr/{ADR_0026}))" in _read("docs/architecture.md")
    assert f"([ADR 0026](docs/adr/{ADR_0026}))" in _read("README.md")
    # And the model that holds the rule names it.
    assert "ADR 0026" in _read("transform/models/intermediate/int_sessions.sql")


# The export's place in a raw zone, as ADR 0027 writes it: the bucket's `raw/` root, a
# folder per delivery, and the file under the name Spotify gave it.
EXPORT_LAYOUT = (
    "`raw/spotify_export/streaming_history/delivered=<YYYY-MM-DD>/<file name as Spotify sent it>`"
)


# The three address ranges reserved for documentation, as the docs write them.
DOCUMENTATION_RANGES = ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
# Any month, spelt out or cut short, as a date in words would name it.
MONTH_NAME = (
    r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b"
)


def _prose(text: str) -> str:
    """A doc's own sentences: what is left without code, link targets and address ranges.

    Fenced blocks, inline code, the target of each link (its text stays) and the three
    documentation address ranges are taken out. None is a sentence about the export, and
    each holds numbers of its own: field names, file paths, an invented record.
    """
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"`[^`\n]*`", " ", text)
    text = re.sub(r"\]\([^)\s]*\)", "]", text)
    for block in DOCUMENTATION_RANGES:
        text = text.replace(block, " ")
    return text


def _numbers_in_prose(text: str) -> list[str]:
    """Every number written in a doc's prose, sorted, with ADR numbers left out.

    A real export's counts and dates must never reach the repo. A list of banned nouns
    ("48,213 streams") is dodged by rewording ("over 48,000 of them", "48k", "14 audio
    files"), so the tests list every number a doc is allowed and fail on any other, or
    on one more of the same. A number runs from its first digit to its last, through
    commas and points, with a `k` or `m` straight after it. An ADR's number is told
    apart by its two leading zeros, which a count would never have.
    """
    found = re.findall(r"\d(?:[\d,.]*\d)?[kKmM]?", _prose(text))
    return sorted(number for number in found if not re.fullmatch(r"00\d\d", number))


def test_adr_0027_puts_the_export_in_one_folder_per_delivery_and_the_docs_follow_it():
    from datetime import date

    from ingestion import raw_zone

    adr = _read(f"docs/adr/{ADR_0027}")
    assert adr.startswith(
        "# 0027: The export lands in one folder per delivery, and only its audio files go up\n"
    )
    header = _header(ADR_0027)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-22" in header
    (changes,) = [line for line in header if line.startswith("- **Changes:** ")]
    assert f"[ADR 0003]({ADR_0003})" in changes
    assert "no longer rebuilds the raw zone folder" in changes

    # Decision 1: the layout, word for word, and it is the one the code gives.
    decision = _section(adr, "## Decision")
    folder = _bullet(decision, "One folder per delivery.")
    assert EXPORT_LAYOUT in folder
    from_the_code = raw_zone.export_path(raw_zone.S3_ROOT, date(2031, 2, 3), "NAME").as_posix()
    in_the_adr = EXPORT_LAYOUT.strip("`").replace("<YYYY-MM-DD>", "2031-02-03")
    assert from_the_code == in_the_adr.replace("<file name as Spotify sent it>", "NAME")
    assert "`ingestion/raw_zone.py`" in folder
    newest = _bullet(decision, "The loader reads the newest delivery only.")
    assert "A lifetime export holds everything the one before did" in newest
    assert "count plays twice" in newest
    # Decision 5: audio only.
    audio = _bullet(decision, "Audio only.")
    assert "`Streaming_History_Audio_*.json`" in audio
    assert "The video files and the PDF are left out" in audio
    # So phase 3 is done when every audio file is in the raw zone, not every file: the
    # phase's own line and its row in the roadmap both say so.
    assert "Every audio file of the real export is in the raw zone" in _read(PHASE_3)
    assert "Every audio file of the export is in the raw zone" in _read(PHASES_INDEX)
    for path in (PHASE_3, PHASES_INDEX):
        assert "Every file of the" not in _read(path), path
    # What the ADR says about the download was read off names, sizes and types, by nobody
    # in particular, and what fills which fields is still to be checked on the values.
    assert "Only file names, sizes, field names and types were read, never values" in adr
    assert "the profile in phase 3, step 5 checks it" in _read("docs/data-sources.md")
    # What it changes in ADR 0003: the table is rebuilt, the raw zone folder is not.
    rebuilt = _bullet(decision, "The loader rebuilds the table, not the raw zone.")
    for phrase in ("`raw.plays_export`", "write-once", "tops up its local copy"):
        assert phrase in rebuilt, phrase

    # The two layouts not picked, and the files not picked.
    alternatives = _section(adr, "## Alternatives considered")
    by_year = _bullet(alternatives, "One folder per year:")
    assert "don't split cleanly by year" in by_year
    assert "collide" in by_year
    assert "collide" in _bullet(alternatives, "A flat folder:")
    assert "Nothing from the export would be lost" in _bullet(alternatives, "Audio and video:")

    # I gave no reason of my own, and the ADR says so, as ADR 0025 does.
    why = _section(adr, "## Why")
    assert "I picked both on 2026-12-22" in why
    assert "I took the recommendation and gave no reason of my own." in why
    assert "The recommendation's reasons:" in why

    # The repo is public: no link to a private place, no absolute path, no em dash.
    assert "\u2014" not in adr
    assert not re.search(r"/Users/|/home/", adr)
    assert "notion" not in adr.lower()
    # And nothing counted or dated from the real export. Every number in the ADR's prose
    # is one of these, so a count can't come in under any wording, and no month is named.
    assert _numbers_in_prose(adr) == sorted(
        [
            *("2026", "12", "22"),  # the ADR's date
            *("2026", "12", "22"),  # the day I picked, in "Why"
            "3",  # "Phase 3 puts the lifetime export in the raw zone"
            "3",  # "The phase 3 spec's question"
            *("3", "5"),  # "(phase 3, step 5)", where the export loader is built
        ]
    )
    assert not re.findall(MONTH_NAME, _prose(adr))
    assert set(re.findall(r"\b(?:19|20)\d{2}\b", adr)) == {"2026"}
    assert set(re.findall(r"\d{4}-\d{2}-\d{2}", adr)) == {"2026-12-22"}

    # The index lists it, with the layout and both rules.
    (index_line,) = re.findall(
        rf"^- \[0027\]\({re.escape(ADR_0027)}\): (.*)$", _read(ADR_INDEX), re.MULTILINE
    )
    for phrase in (
        "one folder per delivery",
        "`spotify_export/streaming_history/delivered=<YYYY-MM-DD>/`",
        "the newest delivery only",
        "only the audio files go up",
    ):
        assert phrase in index_line, phrase

    # ADR 0003 points here from the last line of its header, in one line, and nothing
    # else in it moved: its body still says what was decided then.
    older = _header(ADR_0003)
    assert [line for line in older if line.startswith(ADR_0027_POINTER)] == [older[-1]]
    # And no other ADR points here. The tests of ADRs 0019 and 0020 read every older
    # header with this pointer left out, so one added anywhere else would pass them unseen.
    pointed_here = [
        path.name
        for path in sorted((ROOT / "docs" / "adr").glob("[0-9]*.md"))
        if any(ADR_0027 in line for line in _header(path.name) if "Changed by" in line)
    ]
    assert pointed_here == [ADR_0003]
    said = older[-1].removeprefix(ADR_0027_POINTER)
    for phrase in (
        "The raw zone is write-once",
        "rebuilds `raw.plays_export` only",
        "tops up its local copy of the raw zone",
        "does not rebuild the raw zone folder",
    ):
        assert phrase in said, phrase
    assert _without_pointers(ADR_0003) == POINTED_TO_ADR_0019[ADR_0003][1]
    assert (
        "`load_export.py` rebuilds the raw zone folder and `raw.plays_export` from scratch "
        "on every run."
    ) in _section(_read(f"docs/adr/{ADR_0003}"), "## Decision")
    assert "`Changed by` pointer" in _section(adr, "## Consequences")

    # The phase 3 spec: step 1 is a fake download beside the fake raw zone, not in it.
    phase_3 = _read(PHASE_3)
    fake_export = _table_row(_section(phase_3, "## Scope"), "1")[2]
    for phrase in (
        "(`make fake`) also writes a fake download in the export's format, to "
        "`data/fake/export/`",
        "beside the fake-data raw zone and not inside it",
        "Its records carry a made-up `ip_addr`, so a test can prove the uploader drops it.",
        "A raw zone, fake or real, never holds `ip_addr`: the cleaned copy lands there in "
        "step 3.",
    ):
        assert phrase in fake_export, phrase
    assert "format, inside the fake-data raw zone" not in phase_3
    # Its question on the layout is answered where it was asked, and the rest still stand.
    questions = [
        line
        for line in _section(phase_3, "## Open questions").splitlines()
        if line.startswith("- ")
    ]
    assert len(questions) == 9
    (layout,) = [line for line in questions if "prefix and file layout" in line]
    assert layout.startswith(
        "- What prefix and file layout does the export get in the bucket? **Answered:** "
        "one folder per delivery, "
    )
    assert EXPORT_LAYOUT in layout
    assert layout.endswith(f"([ADR 0027](../adr/{ADR_0027})).")
    # It was the only one answered until ADR 0028 answered the one on the upload's role,
    # and that ADR's test reads that answer. The uploader's pull request answered two
    # more, both picks made on 2026-12-22 that change no ADR: which fields are dropped
    # (and, picked on 2026-12-23, how a cleaned file is written), and what happens to
    # the download. The track lookups' pull request answered the two on the lookups
    # (ADR 0031), and that ADR's test reads those answers. The other three stood until the
    # union answered them (ADR 0032): the export's earliest `ts`, its duplicates and what
    # `played_at` marks. That ADR's test reads those answers. So 6 of 9 were answered, at
    # places 0, 1, 2, 3, 6 and 7, and now all 9 are.
    answered = [line for line in questions if "**Answered:**" in line]
    assert len(answered) == 9
    assert [questions.index(line) for line in answered] == [0, 1, 2, 3, 4, 5, 6, 7, 8]
    assert answered[0] == layout
    dropped, original, role = answered[1:4]
    for lookups in answered[6:8]:
        assert lookups.endswith(f"([ADR 0031](../adr/{ADR_0031})).")
    for union in (answered[4], answered[5], answered[8]):
        assert union.endswith(f"([ADR 0032](../adr/{ADR_0032})).")
    assert role.endswith(f"([ADR 0028](../adr/{ADR_0028})).")
    assert dropped.startswith(
        "- Is any other field dropped too, such as the user agent or `conn_country`? "
        "**Answered:** no, `ip_addr` only."
    )
    for phrase in (
        "a field dropped from a write-once object can't be added back",
        "written back without it as compact JSON",
        "the same records and fields in the same order",
        "text that isn't ASCII kept as text",
        "is not byte for byte the file Spotify sent",
    ):
        assert phrase in dropped, phrase
    assert original.startswith(
        "- What happens to the downloaded original, which still holds `ip_addr`, after the "
        "upload? **Answered:** I delete it by hand, once the upload's check has passed and "
        "the export is loaded with the row count and date range the dry run printed."
    )
    assert original.endswith("([the runbook](../runbooks/request-spotify-export.md)).")
    # The format doc says how a cleaned file is written too, in the same words.
    assert (
        "A cleaned file, fake or real, is written as compact JSON: the same records and "
        "fields in the same order, text that isn't ASCII kept as text, and no spacing "
        "between them."
    ) in " ".join(_read("docs/data-sources.md").split())

    # The architecture gives the export's layout beside the API's, and says what of
    # phase 3 is built. First that was the fake export and nothing after it. Then the
    # upload permission was written and not applied (ADR 0028), then the uploader was
    # built, then the permission was applied and the real export went up, and now the
    # export's part of the load is built: `raw.plays_export` left the list of what is
    # still to come, and the real export's first load and the union took its place. The
    # first load is done since, and the track lookups' first real run stood there until
    # it happened. So the sentence is pinned in parts: what `make fake` writes and the
    # upload permission, here, and what is built and what has happened, word for word, in
    # the test of the uploader's docs below.
    flow = _section(_read("docs/architecture.md"), "## Flow").splitlines()
    (raw_zone_step,) = [line for line in flow if line.startswith("3. **Raw zone.**")]
    assert f"an export file is {EXPORT_LAYOUT}" in raw_zone_step
    assert f"([ADR 0027](adr/{ADR_0027}))" in raw_zone_step
    (load_step,) = [line for line in flow if line.startswith("2. **Extract and load.**")]
    built = (
        "`make fake` writes a fake download to `data/fake/export/`, beside the fake raw "
        "zone, with a made-up `ip_addr` in every record"
    )
    assert built in load_step
    assert "The upload permission is applied: a role of its own" in load_step
    assert load_step.endswith(HAPPENED_IN_PHASE_3 + ".")
    assert STILL_TO_COME_IN_PHASE_3 not in load_step
    assert (
        "The export's part of the load is built too: `make load` builds `raw.plays_export` "
        "from the newest delivery in the raw zone, fake or real, as a full refresh."
    ) in load_step

    # The README says what `make fake` writes, and that `make load` loads the export.
    # Until the export's part of the load was built it said nothing loads it. The line
    # gained the fake track answers when `make fake` did (phase 3, step 7).
    readme = _read("README.md")
    run_it = _section(readme, "## Run it")
    assert (
        "make fake       # no Spotify app yet? generate fake API responses, a fake "
        "export and fake track answers (kept apart from real data)"
    ) in run_it.splitlines()
    (fake_line,) = [line for line in run_it.splitlines() if line.startswith("`make fake` also")]
    assert fake_line.startswith(
        "`make fake` also writes a fake export to `data/fake/export/`, beside the fake raw "
        "zone: a fake download, with a made-up `ip_addr` in every record."
    )
    assert (
        "`make load` loads the newest delivery of the export in the raw zone, fake or "
        "real, into `raw.plays_export`, and prints its row count, its date range and a "
        "profile of it."
    ) in fake_line
    assert f"The upload permission is applied ([ADR 0028](docs/adr/{ADR_0028}))" in fake_line
    assert fake_line.endswith(HAPPENED_IN_PHASE_3 + " (phase 3).")
    # Neither still lists the uploader, the upload permission, the real upload or the
    # export's table among what is to come: the first and the last are built, the
    # permission is applied and the upload is done. Neither says nothing loads the export,
    # and neither says the lookups' first real run or the first real build is to come.
    for text in (load_step, fake_line):
        assert STILL_TO_COME_IN_PHASE_3 not in text
        assert "The upload permission, the uploader" not in text
        assert "The uploader and `raw.plays_export` are still to come" not in text
        assert "the real upload and `raw.plays_export` are still to come" not in text
        assert "`raw.plays_export` are still to come" not in text
        assert "`raw.plays_export` is still to come" not in text
    for path in _non_adr_docs():
        assert "Nothing loads the export yet" not in path.read_text(encoding="utf-8"), path.name

    # No doc that describes the plan says the fake export sits in the fake raw zone, or
    # that a later piece of phase 3 is built. The uploader was one of these pieces until
    # it was built, and the export's table and its loader until they were, and the track
    # lookups and their table until they were (phase 3, step 7: their own test reads
    # where the docs say so). The union was held here too until it was built (phase 3, step
    # 6, ADR 0032: its own test reads where the docs say so). What is still to come is held
    # here: the marts' rebuild on the track lookups, and a build of the whole history, which
    # no doc may call built or done. The upload permission is held too, as before: it is
    # applied, which is not the word for a piece of the pipeline that is written and tested.
    for path in _non_adr_docs():
        text = " ".join(path.read_text(encoding="utf-8").split())
        assert "inside the fake-data raw zone" not in text, path.relative_to(ROOT)
        for piece in ("upload permission", "rebuild", "whole history"):
            assert not re.search(rf"{piece},? (?:is|are) (?:now |already )?built", text), (
                f"{path.relative_to(ROOT)}: {piece}"
            )
    # The export's table is said to be built where the model is described. Until the union
    # that paragraph ended "No model reads it yet: the union with the API's plays in
    # `stg_plays` is still to come (phase 3, step 6)." A model reads it now, and the
    # paragraph says which, at the same step.
    data_model = " ".join(_read("docs/data-model.md").split())
    assert "`raw.plays_export` is built: `make load` builds it as a full refresh" in data_model
    assert (
        "`stg_plays` reads it: its music records join the API's plays there (phase 3, step 6, "
        f"[ADR 0032](adr/{ADR_0032}))."
    ) in data_model
    assert "No model reads it yet: the union" not in data_model
    assert (ROOT / "ingestion" / "export" / "load_export.py").is_file()
    # Until the union nothing dbt is given named the table. Now exactly these do: the
    # source's declaration, the two staging models that read it (and their .yml, which
    # describes them), and the test of its key. No mart and no macro reads raw.
    read_by_dbt = [
        path
        for folder in ("models", "macros", "tests")
        for path in (ROOT / "transform" / folder).rglob("*")
        if path.is_file() and path.suffix in (".sql", ".yml")
    ]
    assert len(read_by_dbt) > 20
    assert sorted(
        path.name for path in read_by_dbt if "plays_export" in path.read_text(encoding="utf-8")
    ) == [
        "_sources.yml",
        "_staging.yml",
        "assert_raw_plays_export_key_is_unique.sql",
        "stg_plays.sql",
        "stg_tracks.sql",
    ]
    # Until the real upload neither the README nor the architecture said the export was
    # uploaded, and until its first load neither said it was loaded. Each now says the
    # export is up, in these words, and that it is loaded, once, in the words of
    # REAL_EXPORT_LOADED.
    for path in ("README.md", "docs/architecture.md"):
        said = " ".join(_read(path).split())
        done = r"export (?:is|was|has been) (?:now |already )?loaded\b"
        assert len(re.findall(done, said)) == 1, path
        assert REAL_EXPORT_LOADED in said, path
        assert (
            "real export is in the raw zone: uploaded on 23 December 2026 with `ip_addr` "
            "dropped, and checked with `make upload CHECK=1`."
        ) in said, path


def test_the_docs_say_the_uploader_is_built_and_nothing_of_phase_3_is_still_to_come():
    from ingestion.export import upload_export

    # The architecture and the README: built, how it runs, and what was left. There were
    # three things left until the upload permission was applied and the real export
    # uploaded, then the lookups' first real run and the first real build, and now none:
    # both have happened, and each doc says so where it said they were still to come.
    flow = _section(_read("docs/architecture.md"), "## Flow").splitlines()
    (load_step,) = [line for line in flow if line.startswith("2. **Extract and load.**")]
    for phrase in (
        # "Of phase 3, the fake export and the uploader are built." while they were all of
        # phase 3 that was. Every step is built now, so the sentence names the two without
        # saying they are the only ones.
        "Phase 3's fake export and uploader are built.",
        "and lands its cleaned copy in the fake raw zone.",
        "proves the cleaning on every file before anything is sent",
        "It is a dry run unless `CONFIRM=1` is given, each file is one write-once upload, "
        "and `make upload CHECK=1` reads the delivery's folder back and compares it.",
        "With `FAKE=1` it works on the fake export and never reaches AWS.",
        HAPPENED_IN_PHASE_3 + ".",
    ):
        assert phrase in load_step, phrase
    assert STILL_TO_COME_IN_PHASE_3 not in load_step
    # No doc lists what "of phase 3" is built, as if the rest were not.
    for path in _non_adr_docs():
        assert "Of phase 3, " not in path.read_text(encoding="utf-8"), path.relative_to(ROOT)
    run_it = _section(_read("README.md"), "## Run it")
    for phrase in (
        "It then lands the cleaned copy in the fake raw zone, with `ip_addr` dropped.",
        "The export's uploader is built (phase 3): `make upload` is a dry run, "
        "`make upload CONFIRM=1` uploads and `make upload CHECK=1` reads the upload back "
        "and compares it.",
        "Add `FAKE=1` and each works on the fake export and the fake raw zone, and never "
        "reaches AWS.",
        HAPPENED_IN_PHASE_3 + " (phase 3).",
    ):
        assert phrase in run_it, phrase
    assert STILL_TO_COME_IN_PHASE_3 not in run_it
    assert (
        "make upload FAKE=1  # dry run of the export's uploader on the fake export (not "
        "needed to try the project)"
    ) in run_it.splitlines()
    # What the docs said before the uploader was built is gone from every doc.
    for path in _non_adr_docs():
        text = " ".join(path.read_text(encoding="utf-8").split())
        assert "the uploader and `raw.plays_export` are still to come" not in text, path.name

    # The phase's spec: step 3 says it is built and how it is run, and step 4 what proves
    # the upload. Step 4 is not marked built, because it built nothing. It was not marked
    # at all until the real upload. It is marked done now.
    scope = _section(_read(PHASE_3), "## Scope")
    uploader = _table_row(scope, "3")[2]
    for phrase in (
        "Its records and their fields keep their order.",
        "The file is written back as compact JSON, so it holds what was delivered and is "
        "not byte for byte the delivered file.",
        "**Built:** `make upload` (`ingestion/export/upload_export.py`), with `CONFIRM=1` to "
        "upload, `CHECK=1` to read the upload back and `FAKE=1` to work on the fake export.",
        "The delivery date is typed (`EXPORT_DELIVERED`)",
        "a date earlier than the newest play in the files stops the run",
        "every run proves the cleaning on every file before anything is sent",
        "`make fake` lands the cleaned fake export in the fake raw zone.",
    ):
        assert phrase in uploader, phrase
    upload = _table_row(scope, "4")[2]
    assert "(`make upload CHECK=1`)" in upload
    assert "each object is the cleaned file byte for byte" in upload
    assert "It reads every object in the delivery's folder for that" in upload
    assert "What proves the upload is this check, not the uploader's exit code." in upload
    assert "**Built:**" not in upload
    assert upload.endswith(
        "**Done:** uploaded on 23 December 2026 with `make upload CONFIRM=1`, under its "
        "delivery date, and the check passed."
    )
    assert (ROOT / "ingestion" / "export" / "upload_export.py").is_file()
    assert upload_export.DROPPED == "ip_addr"

    # The data sources doc: the fake raw zone's copy is the cleaned one.
    assert (
        "The fake raw zone gets the cleaned copy: `make fake` then lands each file there "
        "with `ip_addr` dropped, using the uploader's own cleaning and its proof of it "
        "(`ingestion/export/upload_export.py`)."
    ) in _read("docs/data-sources.md").splitlines()


def test_the_export_runbook_gives_the_upload_as_numbered_steps_and_the_way_back():
    from ingestion.export import upload_export

    runbook = _read("docs/runbooks/request-spotify-export.md")
    assert runbook.startswith("# Runbook: request the Spotify export, and upload it\n")
    headings = [line for line in runbook.splitlines() if line.startswith("## ")]
    assert headings == ["## Request it", "## Upload it", "## If the upload was wrong"]

    # Asking for it: five steps, as before, ending with the unzip.
    request = _section(runbook, "## Request it")
    assert re.findall(r"^(\d)\. ", request, re.MULTILINE) == ["1", "2", "3", "4", "5"]
    assert "Note the day that email comes: it is the export's delivery date." in request
    assert "Never commit these files. `data/` is gitignored." in request

    # The upload: copy, date, sign in, dry run, what to read in it, confirm, check.
    upload = _section(runbook, "## Upload it")
    steps = re.findall(r"^(\d)\. \*\*(.+?)\*\*", upload, re.MULTILINE)
    assert steps == [
        ("1", "Copy the audio files."),
        ("2", "Set the delivery date."),
        ("3", "Sign in."),
        ("4", "Dry run."),
        ("5", "Read what it printed."),
        ("6", "Confirm."),
        ("7", "Check."),
    ]

    def step(number: str) -> str:
        (line,) = [line for line in upload.splitlines() if line.startswith(f"{number}. **")]
        return line

    assert "`Streaming_History_Audio_*.json`" in step("1") and "`data/export/`" in step("1")
    assert upload_export.DEFAULT_GLOB == "data/export/Streaming_History_Audio_*.json"
    assert "`EXPORT_DELIVERED`" in step("2") and "`YYYY-MM-DD`" in step("2")
    assert "There is no default, and the uploader stops without it." in step("2")
    # A date before the plays stops it too, in the words of the uploader's own line.
    assert "It also stops if the date is earlier than the newest play in the files" in step("2")
    assert "is earlier than the newest play in the files" in upload_export.TOO_EARLY
    assert "`aws login --profile backtrack-admin`" in step("3")
    assert "Never run `aws login` with any other profile." in step("3")
    assert "`make upload`." in step("4")
    assert "sends nothing. It makes no call to AWS." in step("4")
    # What to read in the dry run: each thing it prints, by the label the uploader
    # prints it under.
    bullets = "\n".join(re.findall(r"^   - .*$", upload, re.MULTILINE))
    labels = re.findall(r"\*\*(.+?)\*\*", bullets)
    assert labels == [
        "Files to upload:",
        "Files left out:",
        "Total size after cleaning",
        "Estimated cost:",
        "Destination:",
        "Rows",
        "Date range:",
    ]
    source = (ROOT / "ingestion" / "export" / "upload_export.py").read_text(encoding="utf-8")
    for label in labels:
        assert label.rstrip(":") in source, label
    assert "`raw/spotify_export/streaming_history/delivered=<the date you set>/`" in bullets
    assert "A hidden file, such as the `.DS_Store` a Mac leaves in a folder, is not counted" in (
        bullets
    )
    assert "`make upload CONFIRM=1`." in step("6")
    assert "counts that file as already there and goes on" in step("6")
    assert "finished by running the same command again" in step("6")
    assert "`make upload CHECK=1`." in step("7")
    for phrase in (
        "with the read-only profile",
        "the object names must match the file names",
        "each object must be byte for byte the file as cleaned here",
        "no object holds `ip_addr`",
        "It downloads every object in the folder to look, one with no file here too, and "
        "says so if one was too big to read.",
        "It must end with `Check passed`.",
        "This check, not the upload's exit code, is what says the upload is right.",
    ):
        assert phrase in step("7"), phrase
    assert upload_export.CHECK_PASSED.startswith("Check passed")
    assert "`UPLOAD_PROFILE`" in upload
    assert "Objects in the bucket can't be changed or removed afterwards" in upload
    assert "It still holds `ip_addr`, so it is deleted after that, by hand." in upload
    for command in ("`make upload FAKE=1`", "`make upload FAKE=1 CONFIRM=1`"):
        assert command in upload, command

    # A wrong upload: I remove every version by hand and upload again under the same
    # date. No agent ever does.
    wrong = _section(runbook, "## If the upload was wrong")
    assert re.findall(r"^(\d)\. ", wrong, re.MULTILINE) == ["1", "2"]
    for phrase in (
        "I remove the delivery's folder from the bucket myself, by hand, in the console, "
        "with the admin sign-in.",
        "deleting every version of each object in the folder, not only the object",
        "Then the upload again, under the same date: dry run, confirm, check.",
        'This is the one exception to "never delete from the raw zone".',
        "No coding agent ever does it, and no role the pipeline uses can.",
        "A wrong delivery then means a new export from Spotify, which lands under its own "
        "date, in a folder of its own.",
    ):
        assert phrase in wrong, phrase

    # The repo is public, and the runbook is about my real export: nothing counted or
    # dated from it. Every number in its prose is one of these, as for ADR 0027, so a
    # count can't come in under any wording. No month, no year, no account, no bucket.
    assert _numbers_in_prose(runbook) == sorted(
        [
            *("1", "2", "3", "4", "5"),  # the five steps of asking for it
            *("1", "2", "3", "4", "5", "6", "7"),  # the seven steps of the upload
            *("1", "2"),  # the two steps of putting a wrong upload right
            *("3", "3", "3"),  # "phase 3's input: phase 3 uploads it to the S3 raw zone"
            *("2", "3"),  # "during phase 2 ... before phase 3 starts"
            "30",  # "Spotify says up to 30 days"
            *("3", "3"),  # "(phase 3, step 3)", the uploader
            *("3", "2"),  # "(phase 3, step 2)", the upload permission
            *("3", "4"),  # "(phase 3, step 4)", the real upload
            "3",  # "S3 refuses a name that is already taken"
            *("3", "5"),  # "(phase 3, step 5)", the load the download is kept for
        ]
    )
    assert not re.findall(MONTH_NAME, _prose(runbook))
    assert not re.findall(r"\b(?:19|20)\d{2}\b", runbook)
    assert not re.search(r"\d{4}-\d{2}-\d{2}", runbook)
    assert not re.search(r"\d{12}", runbook)
    assert "arn:aws" not in runbook
    assert "\u2014" not in runbook


def test_the_instructions_gain_the_upload_command_and_env_example_its_two_settings():
    from ingestion.export import upload_export

    # CLAUDE.md's Commands block: `make upload` is the one line added for the uploader,
    # and the file names the command nowhere else. `make enrich` came after it, with the
    # track lookups, and their own test reads its line. `make compare` came after that,
    # with the comparison of the two sources (phase 3, step 8). The dashboard's two
    # targets came after it (phase 4), then `make detail-shape`, and their own tests read
    # their lines.
    block = _section(_read("CLAUDE.md"), "## Commands").split("```bash\n", 1)[1].split("```")[0]
    commands = [line.split()[1] for line in block.splitlines()]
    assert commands == [
        "setup",
        "auth",
        "fake",
        "sync",
        "package",
        "upload",
        "enrich",
        "compare",
        "load",
        "build",
        "test",
        "lint",
        "all",
        "dashboard-build",
        "dashboard",
        "detail-shape",
    ]
    assert (
        "make upload    # dry run of the export's upload, with `ip_addr` dropped; "
        "`CONFIRM=1` uploads, `CHECK=1` checks, `FAKE=1` uses the fake export"
    ) in block.splitlines()
    assert _read("CLAUDE.md").count("make upload") == 1

    # .env.example: the glob is the uploader's own default, left as a comment, and the
    # delivery date is a line to fill in, with no value: there is no default.
    template = _read(".env.example")
    phase_3 = template.partition("# Phase 3: the export upload")[2].partition("# Phase 4")[0]
    assert f"# EXPORT_GLOB={upload_export.DEFAULT_GLOB}\n" in phase_3
    assert "\nEXPORT_DELIVERED=\n" in phase_3
    assert "written YYYY-MM-DD" in phase_3
    assert "No default: `make upload` stops until it is filled in." in phase_3
    assert "docs/runbooks/request-spotify-export.md" in phase_3
    # No date of a real delivery in the template.
    assert not re.search(r"\d{4}-\d{2}-\d{2}", template)


# What docs/data-sources.md calls each type a field of the export was seen to hold.
EXPORT_FIELD_TYPES = {
    "text": {str},
    "integer": {int},
    "true or false": {bool},
    "text or null": {str, type(None)},
    "integer or null": {int, type(None)},
    "true, false or null": {bool, type(None)},
}


def test_data_sources_lists_the_exports_23_fields_and_the_generator_writes_the_same():
    from ingestion.api import fake_api
    from ingestion.export import fake_export

    sources = _read("docs/data-sources.md")
    export = _section(sources, "## Spotify extended streaming history (export, phase 3)")

    # The table: one row per field, in the order a record carries them.
    fields = _section(export, "### The fields of a record")
    rows = re.findall(r"^\| `(\w+)` \| ([^|]+?) \|$", fields, re.MULTILINE)
    listed = [name for name, _ in rows]
    assert len(listed) == len(set(listed)) == 23
    assert listed == list(fake_export.FIELDS)
    assert "Every record has the same 23 fields" in export

    # Each type the doc gives is the type the fake export writes: every kind of value
    # the doc lists shows up in the fake records, and no other kind does.
    files = fake_export.build_export(1, fake_api.build_responses(1, 7))
    records = [record for _, file_records in files for record in file_records]
    for name, said in rows:
        kind = said.partition(" (")[0]
        assert kind in EXPORT_FIELD_TYPES, (name, said)
        assert {type(record[name]) for record in records} == EXPORT_FIELD_TYPES[kind], name
    # The one field with a note: it is listed because it arrives, and never kept.
    (ip_addr,) = [said for name, said in rows if name == "ip_addr"]
    assert ip_addr == "text (dropped before the upload, never stored)"
    assert [said for _, said in rows if "(" in said] == [ip_addr]

    # What the download holds beyond the audio files, and what it doesn't hold.
    assert "There is no user agent field." in export
    assert "`Streaming_History_Video_*.json`" in export
    (left_out,) = [line for line in export.splitlines() if "a PDF" in line]
    assert "Both are left out" in left_out
    assert f"([ADR 0027](adr/{ADR_0027}))" in left_out

    # Nothing counted or dated from the real export. Every number in the section's prose
    # is one of these and appears this many times, so a count can't come in under any
    # wording, with any noun or none, or by matching a number the section already uses.
    assert _numbers_in_prose(export) == sorted(
        [
            "30",  # Spotify says an export can take up to 30 days to arrive
            *("2026", "12", "22"),  # the day the download was looked at
            "23",  # "Every record has the same 23 fields"
            *("3", "5"),  # "the profile in phase 3, step 5 checks it"
            "23",  # the fake export has "these same 23 fields"
            "30",  # the fake export holds "a play under 30 seconds"
            # Two more since the union (ADR 0032), both the rule for a counted play and
            # neither a count of anything: the fake week's shared plays each "ran 30
            # seconds or more", and the fake week holds "a play under 30 seconds that the
            # fake API never returned".
            *("30", "30"),
        ]
    )
    # The section says what the fake export holds for the union, as rules and never as a
    # number of records: what the two sources share, what only one has, and the repeats.
    fake = _section(export, "### The fake export")
    for said in (
        "so the union can prove the export wins where the two overlap.",
        f"The overlap follows what the real one showed ([ADR 0032](adr/{ADR_0032})):",
        "The fake export stops before the fake API's week does, so the week's last plays are "
        "the API's alone.",
        "a skipped play and a play under 30 seconds that the fake API never returned, and "
        "whole plays from a gap in the fake sync.",
        "One play of the week is recorded twice at the same `ts`, with two listen times, and "
        "the longer one is the one to keep.",
        "tied on `ms_played`, so only the file name and the position can pick between them.",
        "Both mark the end of a play, so the `ts` is at or just before the `played_at`, less "
        "than a second apart.",
        "That was an assumption when the fake export was first built, and the real overlap "
        "confirmed it.",
    ):
        assert said in fake, said
    # Until the union this section said the `ts` rule was an assumption "the union has to
    # revisit". It was revisited, so that is gone.
    assert "has to revisit" not in export
    # No month is named anywhere in it, so no date is written in words, with or without
    # its day, its year, an ordinal or an "of".
    assert not re.findall(MONTH_NAME, _prose(export))
    # No year but the one the invented example and the check date share, and no full
    # date but those two: the day the download was looked at, and the example's own.
    assert set(re.findall(r"\b(?:19|20)\d{2}\b", export)) == {"2026"}
    assert (
        "Checked on 2026-12-22, looking at file names, sizes, field names and types only. "
        "No values were read."
    ) in export
    assert sorted(set(re.findall(r"\d{4}-\d{2}-\d{2}", export))) == ["2026-11-24", "2026-12-22"]
    assert export.count("2026-12-22") == 1
    assert export.count("2026-11-24") == 1
    # The older line no longer states which fields are null as a fact: the paragraph
    # under the table says it is only what the field names suggest.
    (real_files,) = [line for line in export.splitlines() if line.startswith("- Real files")]
    assert real_files.endswith("podcast and audiobook fields, and `offline_timestamp`.")
    assert "null track fields" not in export

    # The invented example is still there, and every field it shows is one of the 23.
    example = json.loads(re.search(r"```json\n(.*?)\n```", export, re.DOTALL).group(1))
    assert example["ts"] == "2026-11-24T21:05:00Z"
    assert example["master_metadata_track_name"] == "Never Gonna Give You Up"
    assert set(example) < set(listed)
    assert "ip_addr" not in example

    # The fake export: where it is, that its address is made up, and what it holds.
    (fake,) = [line for line in export.splitlines() if line.startswith("`make fake` writes a fake")]
    for phrase in (
        "`data/fake/export/`",
        "beside the fake raw zone, never in it",
        "a made-up `ip_addr`",
        "192.0.2.0/24, 198.51.100.0/24 and 203.0.113.0/24",
        "`ingestion/export/fake_export.py`",
    ):
        assert phrase in fake, phrase
    (overlap,) = [line for line in export.splitlines() if "`overlap_ts`" in line]
    # It was "an assumption, and the union has to revisit it" until the real overlap was
    # compared. The line still says it was one, and now that it was confirmed.
    assert "an assumption" in overlap
    assert "the real overlap confirmed it" in overlap
    # The rule the doc gives is the one the function follows: the end, cut, not rounded.
    assert "read as the play's end and cut to whole seconds" in overlap
    assert fake_export.overlap_ts("2031-02-03T04:05:06.999Z") == "2031-02-03T04:05:06Z"


# The two rows the upload role added to the AWS runbook's Checks table (ADR 0028), by
# their first cells: what the role lets through, and what it refuses.
UPLOAD_ROLE_CHECKS = (
    "Upload the export with the `backtrack-upload` profile (phase 3, step 4)",
    'The two test uploads in "What it refuses" above, with the `backtrack-upload` profile',
)
# Where the export goes in the bucket, down to its first folder, as the docs write it.
# The upload role may add objects under it and nowhere else.
EXPORT_PREFIX = "`raw/spotify_export/`"
# How the docs said the upload role was written and still to be applied, in each wording
# they used until the apply. Read with whitespace folded to single spaces.
UPLOAD_ROLE_NOT_APPLIED = re.compile(
    r"applying the upload permission|waits for the uploader|permission to be applied first",
    re.IGNORECASE,
)
# Wordings that say something is still to be applied, whatever it is. They are too general
# to ban from every doc: the next change to `infra/` is written, merged and then applied
# too. So they count only in a sentence that names the upload role, or in a passage that
# is about it.
NOT_APPLIED = re.compile(
    r"(?:\bnot|n't|\byet to|\bstill to|\bwaiting to)(?: yet)?(?: be| been)?(?: yet)? applied"
    r"|\bunapplied\b"
    r"|`terraform apply` (?:waits|is the next step)"
    r"|apply comes later"
    r"|nothing in AWS has changed"
    r"|(?:does not|doesn't) exist in AWS",
    re.IGNORECASE,
)
ABOUT_THE_UPLOAD_ROLE = re.compile(r"upload (?:role|permission)|backtrack-upload", re.IGNORECASE)
# The day the upload role was applied and the real export uploaded, as the docs write it.
# It is the only date these passages may hold: nothing dated from the export itself.
APPLIED_ON = "23 December 2026"


def _says_the_upload_role_is_not_applied(text: str, *, about_it: bool = False) -> str | None:
    """The first wording in `text` that says the upload role is not applied, or None.

    `about_it` is for a passage that is about the upload role from end to end: there any
    "not applied" counts. Elsewhere it counts only in a sentence that names the role.
    Bold marks are dropped first, so "not **yet** applied" reads as it does on the page.
    """
    plain = " ".join(text.replace("*", "").split())
    found = UPLOAD_ROLE_NOT_APPLIED.search(plain)
    if found:
        return found.group(0)
    sentences = [plain] if about_it else re.split(r"(?<=[.!?])\s+", plain)
    for sentence in sentences:
        if about_it or ABOUT_THE_UPLOAD_ROLE.search(sentence):
            found = NOT_APPLIED.search(sentence)
            if found:
                return found.group(0)
    return None


def _upload_role_section(runbook: str) -> str:
    """The AWS runbook's section on the upload role, up to the tfvars step."""
    _, found, rest = runbook.partition("\nAbout the upload role (PR 7):\n")
    assert found, "no section on the upload role"
    section = rest.partition("\nOnce, before the first plan")[0]
    assert section != rest, "the upload role section should end before the tfvars step"
    return section


def test_adr_0028_gives_the_laptop_a_separate_upload_role_and_the_docs_follow_it():
    from ingestion import raw_zone

    adr = _read(f"docs/adr/{ADR_0028}")
    assert adr.startswith("# 0028: The laptop uploads the export through a role of its own\n")
    header = _header(ADR_0028)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-23" in header
    (changes,) = [line for line in header if line.startswith("- **Changes:** ")]
    for older in (ADR_0005, ADR_0017):
        assert f"[ADR {older[:4]}]({older})" in changes, older
    assert not [line for line in header if line.startswith("- **Changed by:**")]

    # The prefix the docs give is the one the code gives: the bucket's root and the first
    # folder of the export's layout. tests/test_infra.py holds the Terraform to the same.
    from_the_code = (raw_zone.S3_ROOT / raw_zone.EXPORT_DIR.parts[0]).as_posix()
    assert f"`{from_the_code}/`" == EXPORT_PREFIX
    assert EXPORT_LAYOUT.startswith(EXPORT_PREFIX.rstrip("`"))

    # What stood before: one role on the laptop, and it only reads.
    context = _section(adr, "## Context")
    for fact in (
        "`backtrack-read`",
        "lists the bucket and reads its objects",
        "only the Lambda service can use it",
        "Which role uploads the export?",
    ):
        assert fact in context, fact

    # Decision 2, one bullet for each part of it.
    decision = _section(adr, "## Decision")
    role = _bullet(decision, "A separate upload role.")
    for phrase in ("`backtrack-upload`", "the `raw_zone` module", "beside the read role"):
        assert phrase in role, phrase
    narrow = _bullet(decision, "One action, one prefix.")
    for phrase in ("`s3:PutObject`", EXPORT_PREFIX, "It can't read, list or delete"):
        assert phrase in narrow, phrase
    once = _bullet(decision, "Write-once.")
    assert "`If-None-Match`" in once
    assert "the condition the sync's role has" in once
    assert "([ADR 0012](0012-uploads-are-as-delivered-and-write-once.md))" in once
    trust = _bullet(decision, "The same trust rule as the read role.")
    assert "the role `aws login` signs in to" in trust
    budget = _bullet(decision, "The budget action blocks it too.")
    assert "the sync's two roles" in budget
    profile = _bullet(decision, "A profile of its own.")
    for phrase in ("`UPLOAD_PROFILE=backtrack-upload`", "`AWS_PROFILE=backtrack-read`"):
        assert phrase in profile, phrase
    assert len(re.findall(r"^- \*\*", decision, re.MULTILINE)) == 6

    # I gave no reason of my own, and the ADR says so, as ADRs 0025 and 0027 do.
    why = _section(adr, "## Why")
    assert "I picked this from two options on 2026-12-22." in why
    assert "I took the recommendation and gave no reason of my own." in why
    assert "The recommendation's reasons:" in why
    assert "stays read-only" in why

    # The one option not picked, and why not.
    alternatives = _section(adr, "## Alternatives considered")
    not_picked = _bullet(alternatives, "One more permission on `backtrack-read`:")
    assert "Less Terraform" in not_picked
    assert "the role `make load` uses every day could then write to the bucket" in not_picked
    assert len(re.findall(r"^- \*\*", alternatives, re.MULTILINE)) == 1

    # What follows: the pointers, what stands, and that writing the role applies nothing.
    consequences = _section(adr, "## Consequences")
    for phrase in (
        "`Changed by` pointer",
        "[ADR 0012](0012-uploads-are-as-delivered-and-write-once.md) stands",
        "Nothing is applied by the change that writes the role.",
        "The `terraform apply` waits until the uploader is built",
        "Nothing is destroyed or replaced.",
        "guards against mistakes, not against someone holding the admin session",
    ):
        assert phrase in consequences, phrase

    # The repo is public: no link to a private place, no absolute path, no em dash, and
    # nothing that names the account or the bucket.
    assert "\u2014" not in adr
    assert not re.search(r"/Users/|/home/", adr)
    assert "notion" not in adr.lower()
    assert "arn:aws" not in adr
    assert "backtrack-raw-" not in adr
    assert not re.search(r"\d{12}", adr)
    assert "http" not in adr
    # And nothing counted or dated from the real export. Every number in the ADR's prose
    # is one of these, so a count can't come in under any wording, and no month is named.
    assert _numbers_in_prose(adr) == sorted(
        [
            *("2026", "12", "23"),  # the ADR's date
            *("2026", "12", "22"),  # the day I picked, in "Why"
            "3",  # "Phase 3 uploads the lifetime export"
            "3",  # "The phase 3 spec left the question open."
            "3",  # "S3 refuses a name that is taken"
            "3",  # "The phase 3 spec's question on the upload's role is answered."
            *("3", "7"),  # "(phase 3, step 7)", the track lookups
        ]
    )
    assert not re.findall(MONTH_NAME, _prose(adr))
    assert set(re.findall(r"\b(?:19|20)\d{2}\b", adr)) == {"2026"}
    assert set(re.findall(r"\d{4}-\d{2}-\d{2}", adr)) == {"2026-12-22", "2026-12-23"}

    # The index lists it, with the role, what it may do and what it was picked over.
    (index_line,) = re.findall(
        rf"^- \[0028\]\({re.escape(ADR_0028)}\): (.*)$", _read(ADR_INDEX), re.MULTILINE
    )
    for phrase in (
        "a role of its own, `backtrack-upload`",
        "not through one more permission on the read role",
        EXPORT_PREFIX,
        "the budget action blocks it",
    ):
        assert phrase in index_line, phrase

    # ADRs 0005 and 0017 point here from the last line of their headers, in one sentence
    # each, and nothing else in them moved. No other ADR points here: the tests of the
    # older ADRs read every header with this pointer left out, so one added anywhere
    # else would pass them unseen.
    pointed_here = [
        path.name
        for path in sorted((ROOT / "docs" / "adr").glob("[0-9]*.md"))
        if any(ADR_0028 in line for line in _header(path.name) if "Changed by" in line)
    ]
    assert pointed_here == [ADR_0005, ADR_0017]
    said = {}
    for name in pointed_here:
        older = _header(name)
        assert [line for line in older if line.startswith(ADR_0028_POINTER)] == [older[-1]], name
        said[name] = older[-1].removeprefix(ADR_0028_POINTER)
        assert said[name].endswith(".") and len(_sentences(said[name])) == 1, name
    for phrase in ("an upload role beside the read-only one", "the budget action blocks it too"):
        assert phrase in said[ADR_0005], phrase
    for phrase in ("the `raw_zone` module", "hands it to `cost`", "three roles", "three outputs"):
        assert phrase in said[ADR_0017], phrase
    assert _without_pointers(ADR_0005) == POINTED_TO_ADR_0019[ADR_0005][1]
    assert _without_pointers(ADR_0017) == NOT_POINTED_TO_ADR_0019[ADR_0017]
    # ADR 0012 is the write-once rule this role reuses. It is not changed and gains no line.
    adr_0012 = "0012-uploads-are-as-delivered-and-write-once.md"
    assert "0028" not in _read(f"docs/adr/{adr_0012}")
    assert _without_pointers(adr_0012) == NOT_POINTED_TO_ADR_0019[adr_0012]

    # The phase 3 spec: step 2 names the role and both checks, and says the step is done.
    # It said the Terraform was written and not applied until the apply. Its question on
    # the role is answered where it was asked.
    phase_3 = _read(PHASE_3)
    permission = _table_row(_section(phase_3, "## Scope"), "2")[2]
    for phrase in (
        "It is a role of its own, `backtrack-upload`, that the laptop switches into only for "
        f"the upload ([ADR 0028](../adr/{ADR_0028})).",
        "checks gain two: the laptop can upload to the export prefix, and can't upload "
        "anywhere else or without the header.",
        # It waited for the uploader until the uploader was built, and then it ran.
        "**Done:** the `terraform apply` ran on 23 December 2026, once the uploader (step "
        "3) was built, and both test uploads were refused, as the runbook says they must be.",
    ):
        assert phrase in permission, phrase
    assert "checks gain one" not in phase_3
    (asked,) = [
        line
        for line in _section(phase_3, "## Open questions").splitlines()
        if line.startswith("- Does the upload use the laptop's read role")
    ]
    assert asked.startswith(
        "- Does the upload use the laptop's read role with one more permission, or a "
        "separate upload role? **Answered:** a separate upload role, `backtrack-upload`"
    )
    assert EXPORT_PREFIX in asked
    assert asked.endswith(f"([ADR 0028](../adr/{ADR_0028})).")

    # The architecture and the README: applied, and what was still to come. The uploader
    # was in that list until it was built, and applying the permission until it was
    # applied. The export's table and its loader were what was left of it, then the
    # lookups' first real run and the first real build. Both have happened, so the step
    # ends by saying so.
    flow = _section(_read("docs/architecture.md"), "## Flow").splitlines()
    (load_step,) = [line for line in flow if line.startswith("2. **Extract and load.**")]
    for phrase in (
        "The upload permission is applied: a role of its own, "
        "`backtrack-upload`, that my laptop switches into only for the upload",
        f"can add objects under {EXPORT_PREFIX} and do nothing else",
        f"([ADR 0028](adr/{ADR_0028})).",
        HAPPENED_IN_PHASE_3 + ".",
    ):
        assert phrase in load_step, phrase
    assert STILL_TO_COME_IN_PHASE_3 not in load_step
    run_it = _section(_read("README.md"), "## Run it")
    assert (
        f"The upload permission is applied ([ADR 0028](docs/adr/{ADR_0028})), and the real "
        "export is in the raw zone"
    ) in run_it

    # Until the apply, no doc that describes the plan could say the role was in AWS. It
    # is there now, so the check is turned round: none says it is still to be applied.
    # The test of what the docs say now the role is applied, further down, reads them all.
    for path in _non_adr_docs():
        found = _says_the_upload_role_is_not_applied(path.read_text(encoding="utf-8"))
        assert not found, f"{path.relative_to(ROOT)}: {found}"


def test_aws_runbook_says_what_the_upload_role_is_and_how_to_prove_what_it_refuses():
    runbook = _read(AWS_RUNBOOK)
    section = _upload_role_section(runbook)
    # After the schedule's section, the last of phase 1's.
    assert runbook.index("About the schedule and alarm (PR 6):") < runbook.index(
        "About the upload role (PR 7):"
    )

    def bullet(lead: str) -> str:
        return _bullet(section, lead)

    # Its row in the table of what each pull request adds.
    row = _table_row(runbook, "7")[1]
    for phrase in (
        "one upload-only IAM role for the laptop, `backtrack-upload`",
        f"`s3:PutObject` under {EXPORT_PREFIX}",
        "only for a name that is free",
        "The budget action now stops this role too",
    ):
        assert phrase in row, phrase

    # What it may do, and what it may not.
    may = bullet("What the upload role can do.")
    for phrase in (
        f"Add a file under {EXPORT_PREFIX} (`s3:PutObject`)",
        "only when the upload sends the `If-None-Match: *` header",
        "An upload without the header is refused (AccessDenied)",
        "so is one whose name is taken (412 Precondition Failed)",
        "It can't read, list, overwrite or delete",
        "not under `raw/spotify_api/`, where the sync's files are",
        "`make load` never does",
        f"([ADR 0028](../adr/{ADR_0028}))",
    ):
        assert phrase in may, phrase
    who = bullet("Who can use the upload role.")
    for phrase in (
        "The same as the read-only role",
        "any session of the role `aws login` signs in to",
        "`infra/modules/raw_zone/read_role.tf`",
        "`infra/modules/raw_zone/upload_role.tf`",
        "guards against mistakes, not a stolen session",
    ):
        assert phrase in who, phrase

    # Written, and applied later. The bullet said what that plan should show until the
    # apply, and says what it did show now: the same resources, and nothing destroyed. Its
    # count of changes was one more than the bullet had said, and the test of what a plan
    # shows when the function's code changes, further down, holds why. "Anything else in
    # the plan means stop and do not apply" went with the plan it was about: the same
    # rule for the line that plan gained is held there too.
    later = bullet("Applied.")
    for phrase in (
        "The role is in AWS: the `terraform apply` ran from `main` on 23 December 2026.",
        "It waited until the uploader was merged",
        "ended with 2 to add, 5 to change and 0 to destroy",
        "added two resources, the role and its policy",
        "changed four in place: the budget action, the Budgets role's policy and the "
        "Budgets role's description, which each gained the upload role, and the sync function",
        "got new code because `make package` zips `ingestion/raw_zone.py`",
        "The Budgets role's policy showed as known after apply, and the document it is "
        "built from as read during apply",
        "one new output, `upload_role_arn`",
        "Nothing was destroyed or replaced",
    ):
        assert phrase in later, phrase

    # The profile: set up like the read one, named in `.env`, and never signed in with.
    for phrase in (
        'aws configure set role_arn "$(terraform -chdir=infra output -raw upload_role_arn)" '
        "--profile backtrack-upload",
        "aws configure set source_profile backtrack-admin --profile backtrack-upload",
        "aws configure set region ap-southeast-2 --profile backtrack-upload",
        "Put `UPLOAD_PROFILE=backtrack-upload` in `.env`",
        "`AWS_PROFILE` stays `backtrack-read`",
        "Never `aws login --profile backtrack-upload`",
    ):
        assert phrase in section, phrase
    assert bullet("Its profile.")
    stopped = bullet("The budget action stops it too.")
    assert "an upload is refused until the block is lifted" in stopped

    # What it lets through has no test upload: an object can't be removed again.
    allowed = bullet("What it allows.")
    assert "There is no test upload that should succeed" in allowed
    assert "the first object the role adds is a file of the export" in allowed

    # What it refuses: two uploads of nothing. One is outside the export's prefix and
    # carries the header. The other is inside it and carries none. Neither is where
    # `make load` lists, so even a wrong policy couldn't put a stray object in its way.
    refuses = bullet("What it refuses.")
    commands = re.findall(r"^\s*(aws s3api put-object .+)$", section, re.MULTILINE)
    assert len(commands) == 2
    inside = EXPORT_PREFIX.strip("`")
    keys = []
    for command in commands:
        assert command.endswith("--profile backtrack-upload"), command
        assert '--bucket "$bucket"' in command, command
        assert "--body" not in command, command
        (key,) = re.findall(r"--key (\S+)", command)
        # Both keys are under raw/, the widest prefix a wrong policy is likely to
        # allow, so the first one would get through a policy widened to raw/*.
        assert key.startswith("raw/"), key
        assert not key.startswith("raw/spotify_api/"), key
        keys.append((key.startswith(inside), "--if-none-match '*'" in command))
    assert keys == [(False, True), (True, False)]
    assert 'bucket="$(terraform -chdir=infra output -raw raw_bucket_name)"' in section
    for phrase in (
        "Each must be refused with `AccessDenied` when calling the `PutObject` operation",
        "`AccessDenied` when calling `AssumeRole` proves nothing",
        "An error that says `explicit deny` means the budget action's block is on the role",
        "A role with no policy at all would pass this check too",
        "AWS's error text names the account, so never paste it anywhere",
        "The first is outside the export prefix, and the second has no `If-None-Match` header",
        "shows neither key",
        "If either upload is not refused, stop",
    ):
        assert phrase in section, phrase
    assert refuses

    # The Checks table: the two rows, last, and what each expects.
    checks = _section(runbook, "## Checks")
    rows = [line for line in checks.splitlines() if line.startswith("| ")][1:]
    assert [row.strip("| ").split(" | ")[0] for row in rows][-2:] == list(UPLOAD_ROLE_CHECKS)
    can, cannot = (_table_row(checks, first_cell)[1] for first_cell in UPLOAD_ROLE_CHECKS)
    assert can == (
        f"The export's files appear under {EXPORT_PREFIX} (`aws s3 ls` with the "
        "`backtrack-read` profile)"
    )
    assert cannot == (
        "`AccessDenied` when calling `PutObject` for each, one outside the export prefix "
        "and one without the header, and neither key exists afterwards"
    )
    assert "The last two are for the export's upload (phase 3)" in checks

    # Where I would look when the budget is spent, and after the apply.
    fired = _bullet(_section(runbook, "## If something looks wrong"), "The budget action fired:")
    assert "The laptop's upload role is blocked too" in fired
    assert (
        'After PR 7, set up the `backtrack-upload` profile and prove what the role refuses, '
        'as "About the upload role" gives. Its apply came later than its merge, because it '
        'waited for the uploader. The apply, the profile and the proof are all done ("Applied" '
        "above)."
    ) in runbook
    assert runbook.index("After PR 6, confirm") < runbook.index("After PR 7, set up")
    # How `infra/` is laid out: the module that holds the role, and the file.
    layout = _bullet(runbook, "`raw_zone`")
    assert "the laptop's upload role (`upload_role.tf`)" in layout

    # The repo is public: no address, no ARN, no account ID, no inbox and no bucket name.
    assert "http" not in section
    assert "arn:aws" not in section
    assert "backtrack-raw-" not in section
    assert "@" not in section
    assert not re.search(r"\d{12}", section)


def test_env_example_names_the_upload_profile_and_says_never_to_sign_in_with_it():
    template = _read(".env.example")
    # One active line, with the profile's name filled in, as the read profile's is.
    assert re.findall(r"^#? ?(UPLOAD_PROFILE=.*)$", template, re.MULTILINE) == [
        "UPLOAD_PROFILE=backtrack-upload"
    ]
    assert re.search(r"^UPLOAD_PROFILE=backtrack-upload$", template, re.MULTILINE)
    # It sits in phase 3's block, after the read profile, which keeps its own line.
    phase_1, marker, phase_3 = template.partition("# Phase 3: the export upload")
    assert marker
    assert re.search(r"^AWS_PROFILE=backtrack-read$", phase_1, re.MULTILINE)
    assert "UPLOAD_PROFILE" not in phase_1
    block = phase_3.partition("# Phase 4")[0]
    assert "UPLOAD_PROFILE=backtrack-upload" in block

    # The comment above it: what the profile is for, and never to sign in with it.
    setting = "\nUPLOAD_PROFILE=backtrack-upload"
    paragraphs = [_unwrapped(paragraph).strip() for paragraph in block.split("\n\n")]
    (comment,) = [paragraph for paragraph in paragraphs if paragraph.endswith(setting)]
    for phrase in (
        "The upload-only profile the export's upload uses.",
        "It switches into the upload role using the same sign-in",
        "Never run aws login with this profile.",
        "`make load` keeps AWS_PROFILE",
    ):
        assert phrase in comment, phrase
    # Both profiles carry the warning, each above its own line.
    assert template.count("Never run aws login with this profile") == 2
    # Still no slot for a long-lived key, and no account detail.
    for banned in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "arn:aws", "backtrack-raw-"):
        assert banned not in template, banned
    assert not re.search(r"\d{12}", template)


def test_adr_0030_picks_legacy_evidence_at_pinned_versions_and_the_docs_follow_it():
    adr = _read(f"docs/adr/{ADR_0030}")
    assert adr.startswith("# 0030: Legacy Evidence, pinned\n")
    header = _header(ADR_0030)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-23" in header
    # It changes no older ADR: none had picked a version of Evidence.
    assert not [line for line in header if line.startswith(("- **Changes:**", "- **Changed by:**"))]
    # So no other ADR carries a `Changed by` pointer to it. A later ADR may link to this
    # one, or change it and say so on its own `Changes` line.
    for path in sorted((ROOT / "docs" / "adr").glob("[0-9]*.md")):
        if path.name != ADR_0030:
            pointers = [line for line in _header(path.name) if line.startswith("- **Changed by:**")]
            assert not [line for line in pointers if ADR_0030 in line], path.name
    # No reason of mine about my time or my work is given: the repo is public, and that is
    # not its business.
    for personal in (
        *("employer", "employment", "career", "interview", "boss", "workplace"),
        *("job", "busy", "hours", "deadline", "priorities"),
    ):
        assert not re.search(rf"\b{personal}\b", adr, re.IGNORECASE), personal
    for phrase in ("less time", "short of time", "more time", "my time", "run out"):
        assert phrase not in adr.lower(), phrase

    # The two Evidences, and the question the phase 4 spec left open.
    context = _section(adr, "## Context")
    legacy = _bullet(context, "Legacy Evidence")
    assert "reads a local DuckDB file and builds a static site" in legacy
    assert "It is the version being replaced." in legacy
    core = _bullet(context, "Evidence Core")
    assert "runs each query live against a warehouse through a server" in core
    assert "a MotherDuck connector but none for a local DuckDB file" in core
    for fact in (
        "Evidence has split in two (checked 2026-12-03)",
        "The phase 4 spec left the question open: which Evidence?",
        "I ran one on 2026-12-23, with legacy Evidence, in a scratch folder outside the repo.",
    ):
        assert fact in context, fact

    # The decision, one bullet for each part of it. Every version the trial proved is held
    # here to the character: the ADR is where the pins are written down before the
    # Evidence project exists, and a pin that drifts here would be built wrong.
    decision = _section(adr, "## Decision")
    versions = _bullet(decision, "Legacy Evidence, at exact versions.")
    assert re.findall(r"`(@evidence-dev/[a-z-]+)` (\d+\.\d+\.\d+)", versions) == [
        ("@evidence-dev/evidence", "40.1.8"),
        ("@evidence-dev/core-components", "5.4.2"),
        ("@evidence-dev/duckdb", "2.0.1"),
    ]
    assert "each written without a range, with the lock file committed" in versions
    template = _bullet(decision, "Started from the last legacy template.")
    assert "`evidence-dev/template` at commit `4b13d42e`, of 6 February 2026" in template
    assert "The template's newest commit is Evidence Core" in template
    override = _bullet(decision, "DuckDB's Node package is overridden.")
    assert "`@duckdb/node-api` is held at `2.0.1-r.2` by an npm override" in override
    assert "The connector asks for DuckDB 1.4, which refuses the warehouse file." in override
    typescript = _bullet(decision, "TypeScript is held at `^5`.")
    assert "Without that a fresh install fails on a peer conflict." in typescript
    plugins = _bullet(decision, "Only two plugins are listed.")
    for phrase in (
        "`evidence.config.yaml`",
        "`@evidence-dev/core-components` and `@evidence-dev/duckdb` and nothing else",
        "A datasource that is listed but not installed fails the run.",
    ):
        assert phrase in plugins, phrase
    statistics = _bullet(decision, "Usage statistics are off.")
    assert "Legacy sends anonymous usage statistics by default." in statistics
    assert "Every Evidence command runs with `SEND_ANONYMOUS_USAGE_STATS=no`." in statistics
    frozen = _bullet(decision, "Frozen.")
    assert "The versions move only in a change of their own" in frozen
    assert len(re.findall(r"^- \*\*", decision, re.MULTILINE)) == 7
    # Every version number in the ADR is one of the trial's, so a pin can't be given a
    # second value anywhere else in it.
    assert sorted(set(re.findall(r"\b\d+\.\d+\.\d+(?:-r\.\d+)?", adr))) == [
        "1.4.2",  # the DuckDB that read the fallback's Parquet
        "2.0.1",  # `@evidence-dev/duckdb`, and the DuckDB that wrote the Parquet
        "2.0.1-r.2",  # `@duckdb/node-api`
        "40.1.8",  # `@evidence-dev/evidence`
        "5.4.2",  # `@evidence-dev/core-components`
    ]

    # I gave no reason of my own, and the ADR says so. The reasons are what the trial saw.
    why = _section(adr, "## Why")
    assert "I picked this on 2026-12-23." in why
    assert "I took the recommendation and gave no reason of my own." in why
    assert "The recommendation's reasons:" in why
    for phrase in (
        "a fresh install needed no `--force`",
        "`evidence build` wrote a static site of three pages in about 20 seconds",
        "The pages drew in a browser",
        "the dashboard needs no server and no cloud warehouse",
        "By its docs it has no connector for a local DuckDB file and no static build.",
        "I didn't try it.",
    ):
        assert phrase in why, phrase

    # The one option not picked, and why not.
    alternatives = _section(adr, "## Alternatives considered")
    not_picked = _bullet(alternatives, "Evidence Core:")
    assert "the version that is maintained" in not_picked
    assert "the warehouse on MotherDuck first" in not_picked
    assert "the site would be a server, not a static site" in not_picked
    assert len(re.findall(r"^- \*\*", alternatives, re.MULTILINE)) == 1

    # What follows: the question is answered, when to stop, the fallback and the traps.
    consequences = _section(adr, "## Consequences")
    for phrase in (
        "The phase 4 spec's question on which Evidence is answered.",
        "If an install ever needs `--force` or `--legacy-peer-deps`, or the override stops "
        "working, the work stops there and I decide.",
        "Parquet written from the marts by DuckDB 2.0.1 was read by DuckDB 1.4.2 with its "
        "types intact.",
        "it is a stop and a report, not a quiet switch",
        "Python's `duckdb` and Node's `@duckdb/node-api` must stay on the same version.",
        "842 packages and 684 MB",
        "`dashboard/.evidence/`",
        "`dashboard/build/`",
        "On the real warehouse those are real plays",
        "An absolute path fails.",
        "So the source step always runs with `--strict`.",
        "A page per artist is built only if a link to it exists at build time.",
        "The date picker is a day out with the browser in New Zealand time",
        "a `DATE` arrives as a `TIMESTAMP` at midnight",
        "So no page works out a day or an hour from `played_at`: both come from dbt.",
        "A heatmap draws its axes in the order the rows arrive",
        "`evidence preview` downloads a package when run",
        "Not tried: the live-reload server, the site at a phone's width, any real data, and "
        "Evidence Core.",
    ):
        assert phrase in consequences, phrase

    # The repo is public: no link out of it, no absolute path, no em dash. The trial ran
    # on fake data, and the ADR counts nothing of mine: the only dates are the day the
    # split was checked, the ADR's own day, and the template commit's.
    assert "\u2014" not in adr
    assert not re.search(r"/Users/|/home/", adr)
    assert "notion" not in adr.lower()
    assert "mockup" not in adr.lower()
    assert "http" not in adr
    assert "AGENTS.md" not in adr
    assert set(re.findall(r"\b(?:19|20)\d{2}\b", adr)) == {"2026"}
    assert set(re.findall(r"\d{4}-\d{2}-\d{2}", adr)) == {"2026-12-03", "2026-12-23"}
    assert re.findall(MONTH_NAME, _prose(adr)) == ["February"]

    # The index lists it once, with what was picked, why, and what was not.
    (index_line,) = re.findall(
        rf"^- \[0030\]\({re.escape(ADR_0030)}\): (.*)$", _read(ADR_INDEX), re.MULTILINE
    )
    for phrase in (
        "the dashboard is built on legacy Evidence, pinned at exact versions",
        "it reads the local DuckDB file and builds a static site",
        "Evidence Core has no connector for a local DuckDB file",
        "DuckDB's Node package is overridden",
    ):
        assert phrase in index_line, phrase
    # The index is in number order, so this one sits where its number puts it.
    entries = re.findall(r"^- \[(\d{4})\]", _read(ADR_INDEX), re.MULTILINE)
    assert entries == sorted(entries)

    # The phase 4 spec's question is answered where it was asked, in one bullet, and
    # nothing is left to decide "at the start of phase 4".
    questions = _section(_read(PHASE_4), "## Open questions").splitlines()
    (asked,) = [line for line in questions if line.startswith("- Which Evidence?")]
    assert asked == (
        "- Which Evidence? **Answered:** legacy Evidence, pinned at exact versions "
        f"([ADR 0030](../adr/{ADR_0030})). It reads the local DuckDB file and builds a static "
        "site, and a trial against the fake warehouse proved it. Evidence Core, the current "
        "version, lists no connector for a local DuckDB file."
    )
    assert "at the start of phase 4" not in "\n".join(questions)
    assert "half-day spike" not in _read(PHASE_4)

    # The dashboard plan's first paragraph, word for word: when the site is set up, what
    # it reads, and the ADR. It no longer says the version is still to be decided. Its two
    # other open questions are still listed. The first has been answered since, where it was
    # asked (the ADR 0035 test), and the genres' one stands.
    plan = _read("dashboard/README.md")
    assert plan.split("\n\n")[1] == (
        "Evidence site, set up in phase 4, step 1, after phases 2 and 3 build the marts on "
        "the whole history. It will read only from the `marts` schema. It is built on legacy "
        f"Evidence, pinned at exact versions ([ADR 0030](../docs/adr/{ADR_0030}))."
    )
    assert "Which version of Evidence is decided" not in plan
    still_open = _section(plan, "## Open questions")
    assert "Where is each song's first play worked out" in still_open
    assert "([phase 4](../docs/phases/phase-4-dashboard.md#open-questions))" in still_open
    # No doc pins a version that the ADR doesn't. The Evidence project is set up now, and
    # the versions live in two places: the ADR and `dashboard/package.json`, which must
    # agree. The docs still name none, and point at the ADR and the file.
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        assert "40.1.8" not in text and "2.0.1-r.2" not in text, path.relative_to(ROOT)
    package = json.loads(_read("dashboard/package.json"))
    decision = _section(adr, "## Decision")
    assert sorted(package["dependencies"]) == [
        "@evidence-dev/core-components",
        "@evidence-dev/duckdb",
        "@evidence-dev/evidence",
    ]
    for name, version in package["dependencies"].items():
        assert f"`{name}` {version}" in decision, name
    ((overridden, held_at),) = package["overrides"].items()
    assert f"`{overridden}` is held at `{held_at}` by an npm override" in decision
    assert "TypeScript is held at `^5`" in decision
    assert package["devDependencies"] == {"typescript": "^5"}


def test_the_docs_say_an_interrupted_copy_of_a_delivery_is_marked_and_never_loaded():
    # The export's top-up marks a delivery while it copies it down, and a load refuses a
    # newest delivery that still carries the mark. Both docs that describe the top-up say
    # so, name the file the code names, and say what to run.
    loader = _read("ingestion/export/load_export.py")
    (mark,) = re.findall(r'^INCOMPLETE = "([^"]+)"$', loader, re.MULTILINE)
    assert not mark.endswith(".json")
    assert "Run `make load` again without OFFLINE=1." in loader

    architecture = _read("docs/architecture.md")
    loading = _section(architecture, "## From the bucket to the warehouse")
    steps = [line for line in loading.splitlines() if re.match(r"\d\. ", line)]
    for piece in (
        "A delivery of the export that a top-up left part copied is marked",
        f"`{mark}`",
        "is never loaded",
        "run `make load` again without `OFFLINE=1`",
        "takes the mark away",
        # The mark is the top-up's own file, and the one thing it deletes.
        "it never deletes a file, apart from a mark of its own (below), and never writes",
    ):
        assert piece in steps[1], piece

    runbook = " ".join(_read("docs/runbooks/request-spotify-export.md").split())
    for piece in (
        "If a top-up stops part-way through a delivery, the copy here is marked as incomplete",
        f"`{mark}`",
        "no load reads it",
        "run `make load` again without `OFFLINE=1`",
    ):
        assert piece in runbook, piece

    # ADR 0022 says the top-up never deletes a file. Its header says what the mark is, so
    # the ADR and the code don't disagree without a word.
    (note,) = [line for line in _header(ADR_0022) if line.startswith("- **Note:**")]
    for piece in (
        "the export's top-up leaves a mark of its own on a delivery it is still copying",
        f"`{mark}`",
        "takes it away once the copy is whole",
        "The mark is the top-up's own file and the only one it ever deletes",
        "it still never deletes a file it copied from the bucket, or one that is only on my",
    ):
        assert piece in note, piece
    assert "It never deletes a file" in _section(_read(f"docs/adr/{ADR_0022}"), "## Decision")


def test_the_data_model_gives_plays_exports_grain_as_a_record_not_a_play():
    # A record of the export is a track, a podcast episode or an audiobook chapter, and
    # each gets a row: staging filters, the loader doesn't.
    grain = _table_row(_read("docs/data-model.md"), "`raw.plays_export`")[1]
    assert grain == (
        "One record in the newest delivery of the export: a track, a podcast episode or an "
        "audiobook chapter"
    )
    assert "One row per play in the export" not in _read("docs/data-model.md")


def _schedule_section(runbook: str) -> str:
    """The AWS runbook's section on the schedule and alarm, up to the upload role's."""
    rest = runbook.partition("\nAbout the schedule and alarm (PR 6):\n")[2]
    section = rest.partition("\nAbout the upload role (PR 7):")[0]
    assert rest and section != rest, "the schedule's section should end at the upload role's"
    return section


def _from(text: str, start: str) -> str:
    """`text` from the one place `start` begins, to its end."""
    assert text.count(start) == 1, start
    return start + text.partition(start)[2]


def test_the_upload_role_is_applied_and_no_doc_still_says_it_is_not():
    # The role was written in one pull request and applied after the next, the uploader's.
    # Until the apply the docs said "written and not applied". They say applied now, with
    # the day, and that the profile is set up and the role refused what it must.
    runbook = _read(AWS_RUNBOOK)
    section = _upload_role_section(runbook)
    applied = _bullet(section, "Applied.")
    assert applied.startswith(
        f"- **Applied.** The role is in AWS: the `terraform apply` ran from `main` on {APPLIED_ON}."
    )
    for phrase in (
        "It waited until the uploader was merged, so the role came once there was something "
        "to use it.",
        "The profile below was set up the same day",
        'both test uploads in "What it refuses" were refused, as they must be',
    ):
        assert phrase in applied, phrase
    # The bullet it replaced is gone, and the new one sits where it was.
    assert "Not applied yet" not in runbook
    assert "nothing in AWS has changed" not in section
    assert re.findall(r"^- \*\*(.+?)\*\*", section, re.MULTILINE) == [
        "What the upload role can do.",
        "Who can use the upload role.",
        "Applied.",
        "Its profile.",
        "The budget action stops it too.",
        "What it allows.",
        "What it refuses.",
    ]
    # How to set the profile up and prove the role stays in the runbook: a new laptop
    # needs the first, and a changed policy the second.
    assert "Set it up once, after the apply, from the repo root:" in section
    assert "Prove it once, after the profile is set up, from the repo root." in section
    # What it allows had no test upload: the real upload was the proof, and it has happened.
    assert (
        "the upload itself is the proof (phase 3, step 4). It has been proved: the export's "
        "upload landed and its check passed."
    ) in _bullet(section, "What it allows.")

    # The check reads for each wording the docs used, so it is not passing on nothing.
    for old in (
        "- **Not applied yet.** The Terraform is written, and nothing in AWS has changed.",
        "The `terraform apply` waits until the uploader is merged",
        "Its apply comes later than its merge: it waits for the uploader.",
        "The Terraform is written and not applied yet: the `terraform apply` is the next step",
        "The upload permission is written and not yet applied",
        "The upload permission is written in `infra/` and not yet applied",
        "Applying the upload permission, the real upload and `raw.plays_export` are still to come",
        "It needs the upload permission to be applied first (phase 3, step 2)",
    ):
        assert _says_the_upload_role_is_not_applied(old, about_it=True), old
    # It reads for wordings the docs never used too, in a sentence that names the role.
    for other in (
        "The upload role has not been applied.",
        "The upload permission hasn't been applied.",
        "The upload role has not yet been applied.",
        "The `backtrack-upload` role is yet to be applied.",
        "The upload permission is still to be applied.",
        "The upload role is waiting to be applied.",
        "The upload permission is unapplied.",
        "The upload role is not **yet** applied.",
        "The upload role does not exist in AWS yet.",
    ):
        assert _says_the_upload_role_is_not_applied(other), other
    # And it leaves alone the same words about anything else: the next change to `infra/`
    # is written, merged and then applied, and its docs may say so.
    for unrelated in (
        "The alarm's Terraform is written and not yet applied.",
        "The new schedule is not applied until the pull request merges.",
        "The upload role is applied. The dashboard's bucket is not yet applied.",
    ):
        assert _says_the_upload_role_is_not_applied(unrelated) is None, unrelated
    # No doc that describes the plan says any of it now, and nor does the env template.
    for path in [*_non_adr_docs(), ROOT / ".env.example", ROOT / ADR_INDEX]:
        found = _says_the_upload_role_is_not_applied(path.read_text(encoding="utf-8"))
        assert not found, f"{path.relative_to(ROOT)}: {found}"
    # The passages that are about the role from end to end hold no "not applied" at all.
    about_it = {
        "the AWS runbook, about the upload role": section,
        "the AWS runbook, after PR 7": "\n".join(
            line for line in runbook.splitlines() if line.startswith("After PR 7,")
        ),
        "phase 3, step 2": _table_row(_section(_read(PHASE_3), "## Scope"), "2")[2],
        "the export's runbook, the upload": _section(
            _read("docs/runbooks/request-spotify-export.md"), "## Upload it"
        ),
    }
    for name, passage in about_it.items():
        assert passage.strip(), name
        found = _says_the_upload_role_is_not_applied(passage, about_it=True)
        assert not found, f"{name}: {found}"
    # ADR 0028 is the decision as it was made, on the day the role was written, so it
    # keeps its one bullet that says the apply waits. Nothing else in it says so.
    adr = _read(f"docs/adr/{ADR_0028}")
    said = [
        line
        for line in adr.splitlines()
        if _says_the_upload_role_is_not_applied(line, about_it=True)
    ]
    assert len(said) == 1
    assert said[0].startswith("- Nothing is applied by the change that writes the role.")
    assert said[0] in _section(adr, "## Consequences").splitlines()

    # Where each other doc said it, and what it says now.
    after = (
        'After PR 7, set up the `backtrack-upload` profile and prove what the role refuses, '
        'as "About the upload role" gives. Its apply came later than its merge, because it '
        'waited for the uploader. The apply, the profile and the proof are all done ("Applied" '
        "above)."
    )
    assert after in runbook.splitlines()
    export_runbook = _section(_read("docs/runbooks/request-spotify-export.md"), "## Upload it")
    assert (
        "It uses the upload permission (phase 3, step 2), which is applied, and needs its "
        "profile's name in `.env` as `UPLOAD_PROFILE`"
    ) in export_runbook
    permission = _table_row(_section(_read(PHASE_3), "## Scope"), "2")[2]
    assert permission.endswith(
        f"**Done:** the `terraform apply` ran on {APPLIED_ON}, once the uploader (step 3) was "
        "built, and both test uploads were refused, as the runbook says they must be."
    )
    flow = _section(_read("docs/architecture.md"), "## Flow").splitlines()
    (load_step,) = [line for line in flow if line.startswith("2. **Extract and load.**")]
    assert "The upload permission is applied: a role of its own, `backtrack-upload`" in load_step
    assert f"The upload permission is applied ([ADR 0028](docs/adr/{ADR_0028}))" in _section(
        _read("README.md"), "## Run it"
    )


def test_aws_runbook_says_what_a_plan_shows_when_the_functions_code_changes():
    # The plan for the upload role's apply had one line the runbook had not expected: the
    # schedule's policy, as known after apply. Any plan that changes the function's code
    # shows it, so the runbook says what it is, why it is there and when it is safe.
    runbook = _read(AWS_RUNBOOK)
    schedule = _schedule_section(runbook)
    changes = _bullet(schedule, "When the function's code changes.")
    for phrase in (
        "A plan that changes the function, its code or any of its settings, also lists this "
        "role's policy, "
        "`module.sync.aws_iam_role_policy.sync_schedule_invoke`, as updated in-place, with "
        "its policy known after apply.",
        "The policy is built from a document that names the function.",
        "Terraform reads such a document during the apply whenever the resource it names has "
        "a change pending, though the function's ARN is already known.",
        "The plan lists that document too, "
        "`module.sync.data.aws_iam_policy_document.sync_schedule_invoke`, as read during apply.",
        "The function is updated in place and its ARN stays the same, so the policy comes "
        "out unchanged, and the apply does not count it as changed",
        "the plan counts one more change than the apply reports",
        "It is safe when that document, as the plan prints it, holds exactly one statement, "
        "`lambda:InvokeFunction` on the sync function only, and the policy is the only thing "
        "the plan changes on this role's policy.",
        # The upload role's bullet said this of its whole plan until that plan was applied.
        "Anything else means stop and do not apply.",
        'The apply of the upload role showed it ("Applied" below).',
    ):
        assert phrase in changes, phrase
    # It follows the bullet on the role the policy belongs to.
    leads = re.findall(r"^- \*\*(.+?)\*\*", schedule, re.MULTILINE)
    assert leads.index("When the function's code changes.") == (
        leads.index("The schedule's role") + 1
    )

    # The Terraform is what the bullet says it is: one policy on the schedule's role,
    # built from a document whose one statement lets it start the sync function, by ARN.
    terraform = (ROOT / "infra" / "modules" / "sync" / "sync_schedule.tf").read_text(
        encoding="utf-8"
    )
    document = re.search(
        r'data "aws_iam_policy_document" "sync_schedule_invoke" \{(.*?)\n\}', terraform, re.DOTALL
    ).group(1)
    assert document.count("statement {") == 1
    assert re.search(r'actions\s*=\s*\["lambda:InvokeFunction"\]', document)
    assert re.search(r"resources\s*=\s*\[aws_lambda_function\.sync\.arn\]", document)
    policy = re.search(
        r'resource "aws_iam_role_policy" "sync_schedule_invoke" \{(.*?)\n\}', terraform, re.DOTALL
    ).group(1)
    assert re.search(r"role\s*=\s*aws_iam_role\.sync_schedule\.id", policy)
    assert re.search(
        r"policy\s*=\s*data\.aws_iam_policy_document\.sync_schedule_invoke\.json", policy
    )
    # And `sync` is the module both are in, as the two addresses say.
    assert 'module "sync"' in (ROOT / "infra" / "main.tf").read_text(encoding="utf-8")

    # The steps for each pull request send a reader of a plan there.
    steps = runbook.partition("For each pull request, from `infra/`:")[2].partition(
        "\nAfter PR 4,"
    )[0]
    (plan_step,) = [line for line in steps.splitlines() if line.startswith("3. ")]
    assert (
        "`terraform plan` and read every line. It should add only that pull request's "
        "resources and change or destroy nothing else."
    ) in plan_step
    assert plan_step.endswith(
        "When the function's code changes, the plan also lists the schedule's policy, and "
        'that is expected ("When the function\'s code changes" above).'
    )

    # What the upload role's plan and apply said, as seen. The count the runbook gave
    # before the apply, four to change, is gone from the runbook.
    applied = _bullet(_upload_role_section(runbook), "Applied.")
    for phrase in (
        "The plan also listed one new output, `upload_role_arn`, and ended with 2 to add, 5 "
        "to change and 0 to destroy: the fifth was the schedule's "
        "policy, which a plan lists whenever the function's code changes "
        '("When the function\'s code changes" above).',
        "The apply reported 2 added, 4 changed and 0 destroyed, and a second plan showed no "
        "changes.",
    ):
        assert phrase in applied, phrase
    assert "4 to change" not in runbook
    assert "That plan should end with" not in runbook

    # The repo is public: no address, no ARN, no account ID, no inbox and no bucket name.
    for banned in ("http", "arn:aws", "backtrack-raw-", "@"):
        assert banned not in changes, banned
    assert not re.search(r"\d{12}", changes)


def test_the_docs_say_the_real_export_is_loaded_and_the_lookups_first_real_run_has_happened():
    # The real export went up on the day the role was applied, and its check passed. It
    # is loaded since: the row count and date range equalled the dry run's, and the
    # download is deleted. The README, the architecture and the phase's spec say so. They
    # said what was left too, the track lookups' first real run and the first real build of
    # the union, until both happened: now they say that.
    up = (
        f"real export is in the raw zone: uploaded on {APPLIED_ON} with `ip_addr` dropped, "
        "and checked with `make upload CHECK=1`."
    )
    run_it = _section(_read("README.md"), "## Run it").splitlines()
    (fake_line,) = [line for line in run_it if line.startswith("`make fake` also")]
    assert f", and the {up} {REAL_EXPORT_LOADED} {HAPPENED_IN_PHASE_3} (phase 3)." in (
        fake_line
    )
    assert fake_line.endswith(f"{REAL_EXPORT_LOADED} {HAPPENED_IN_PHASE_3} (phase 3).")
    flow = _section(_read("docs/architecture.md"), "## Flow").splitlines()
    (load_step,) = [line for line in flow if line.startswith("2. **Extract and load.**")]
    assert load_step.endswith(
        f"The {up} The export's part of the load is built too: `make load` builds "
        "`raw.plays_export` from the newest delivery in the raw zone, fake or real, as a full "
        f"refresh. {REAL_EXPORT_LOADED} {HAPPENED_IN_PHASE_3}."
    )
    # What was still to come before the upload, before the load, and before the lookups'
    # first real run and the first real build, is in neither.
    for text in (fake_line, load_step):
        assert STILL_TO_COME_IN_PHASE_3 not in text
        assert "still to come" not in text
        assert "the real upload" not in text
        assert "not yet applied" not in text
        assert "The real export's first load" not in text
        assert "first load and the union" not in text

    # The phase's table: steps 2 and 4 are done, step 3 is built as before, and step 5,
    # the load, is built and done: its first run on the real export was the next thing
    # until it was run. Step 7 is built and its first real run was the next thing until it
    # was made: it is marked done. Step 6, the union, is built since (ADR 0032), and its
    # first real build was the next thing until it ran: its own test reads the rest of its
    # cell. So step 5's cell, which ended "The union (step 6) follows.", now says the union
    # is built on the table, and no cell has a "Next" left.
    scope = _section(_read(PHASE_3), "## Scope")
    cells = {n: _table_row(scope, str(n))[2] for n in range(1, 9)}
    assert cells[2].endswith(
        f"**Done:** the `terraform apply` ran on {APPLIED_ON}, once the uploader (step 3) was "
        "built, and both test uploads were refused, as the runbook says they must be."
    )
    assert cells[4].endswith(
        f"**Done:** uploaded on {APPLIED_ON} with `make upload CONFIRM=1`, under its delivery "
        "date, and the check passed."
    )
    assert cells[5].endswith(
        "Tested on the fake export. **Done:** the real export is loaded into "
        "`raw.plays_export`, its row count and date range equalled the dry run's, and I "
        "deleted the download by hand. The union (step 6) is built on it."
    )
    assert "The union (step 6) follows." not in cells[5]
    assert "**Next:**" not in cells[5]
    assert cells[7].endswith(f"Tested on fake data, with Spotify stubbed. {LOOKUPS_STEP_DONE}")
    assert "no track of mine has been looked up" not in cells[7]
    marks = {n: re.findall(r"\*\*(Built|Done|Next):\*\*", cell) for n, cell in cells.items()}
    # Step 7, the track lookups, is built since: its own test reads the rest of its cell.
    # So is step 6, which had no mark until the union was built, and step 8, which had
    # none until the catalogue read the lookups (ADR 0033): ADR 0033's test reads its cell.
    # Each of the three ended on a "Next" until the real run and the real build: each ends
    # on a "Done" now.
    assert marks == {1: [], 2: ["Done"], 3: ["Built"], 4: ["Done"], 5: ["Built", "Done"]} | {
        6: ["Built", "Done"],
        7: ["Built", "Done"],
        8: ["Built", "Done"],
    }
    for n, cell in cells.items():
        assert "**Next:**" not in cell, n
        assert "still to come" not in cell, n
    # What the step asks of the upload is as it was, ahead of the mark.
    for phrase in (
        "The real export, uploaded once after a dry run.",
        "no object holds `ip_addr`",
        "What proves the upload is this check, not the uploader's exit code.",
    ):
        assert phrase in cells[4].partition("**Done:**")[0], phrase
    assert "Data profiled: date range, podcast share, nulls and exact duplicates." in (
        cells[5].partition("**Built:**")[0]
    )

    # The export runbook: my upload is done, and the steps stay for the one after it.
    upload_it = _section(_read("docs/runbooks/request-spotify-export.md"), "## Upload it")
    assert (
        "The real upload is done once (phase 3, step 4). Mine has landed and passed its check."
    ) in upload_it

    # The export runbook says mine is loaded too, and the phase's answer on the download
    # says it is deleted.
    assert (
        "It still holds `ip_addr`, so it is deleted after that, by hand. My real export has "
        "been loaded, the two matched, and its download is deleted."
    ) in upload_it
    (original,) = [
        line
        for line in _section(_read(PHASE_3), "## Open questions").splitlines()
        if line.startswith("- What happens to the downloaded original")
    ]
    assert original.endswith(
        "Until then it stayed on the laptop, because it was the only way to put a wrong "
        "upload right. Both have happened, and it is deleted "
        "([the runbook](../runbooks/request-spotify-export.md))."
    )

    # The real export's first load is done, and every doc that tells the export's story
    # says so, by name: "once ... the export is loaded" is a condition and not a claim,
    # so the check reads for the real export. Until the load was run this same check
    # held that no doc said so.
    assert (ROOT / "ingestion" / "export" / "load_export.py").is_file()
    loaded = re.compile(
        r"(?:\breal export,? (?:is|was|has been) (?:now |already )?loaded\b"
        r"|first (?:real )?load,? (?:is|was|has been) (?:now |already )?(?:done|run)\b"
        r"|\bloaded the real export\b)",
        re.IGNORECASE,
    )
    for said in (
        "The real export is loaded.",
        "The real export has been loaded into the warehouse.",
        "The real export's first load is done.",
        "The first real load is done.",
        "The first load has been run.",
        "I loaded the real export on that day.",
    ):
        assert loaded.search(said), said
    for rel in (
        "README.md",
        "docs/architecture.md",
        PHASE_3,
        "docs/data-model.md",
        "docs/runbooks/request-spotify-export.md",
    ):
        assert loaded.search(" ".join(_read(rel).split())), rel
    assert "The real export is loaded into it." in _read("docs/data-model.md")
    # No doc still says the load is to come.
    still_to_load = re.compile(
        r"(?:real export's first load|first load,? (?:is|are) still to come"
        r"|real export (?:is|has) not (?:been )?loaded|export is not loaded yet)",
        re.IGNORECASE,
    )
    for said in (
        "The real export's first load and the union are still to come.",
        "The first load is still to come.",
        "The real export has not been loaded.",
    ):
        assert still_to_load.search(said), said
    for path in _non_adr_docs():
        text = " ".join(path.read_text(encoding="utf-8").split())
        assert not still_to_load.search(text), path.relative_to(ROOT)

    # The track lookups' first real run has been made, and every doc that tells the
    # lookups' story says so. Until it was made this same check held that no doc said so:
    # none said a real track had been looked up, or that `raw.tracks` held a real answer.
    # The run was made, so those sentences moved with it and the check is turned round.
    looked_up = re.compile(
        r"(?:first real run(?: of `make enrich(?: CONFIRM=1)?`)?,? "
        r"(?:(?:is|was|has been) (?:now |already )?(?:done|made|run)|(?:has )?happened)\b"
        r"|\b(?:made|ran|did) the first real run\b"
        r"|\breal tracks? (?:is|are|was|were|has been|have been) (?:now |already )?looked up\b"
        r"|\blooked up (?:my|the|every|each) (?:real )?tracks?\b"
        r"|\breal answers?\b"
        r"|`raw\.tracks` (?:now )?(?:holds|has) (?:my|the|every|real)\b"
        r"|\blookups? (?:has|have|was|were) (?:now |already )?(?:been )?run\b)",
        re.IGNORECASE,
    )
    for said in (
        "The first real run is done.",
        "The first real run has been made.",
        "I made the first real run on that day.",
        "My real tracks have been looked up.",
        "`make enrich CONFIRM=1` looked up every track only the export has.",
        "`raw.tracks` holds my real answers.",
        "`raw.tracks` now holds the answers for my tracks.",
        "The track lookups have been run.",
        "The lookups were run overnight.",
        "The first real run has happened.",
        "The first real run of `make enrich CONFIRM=1` happened.",
        "The first real run of `make enrich CONFIRM=1` has happened and stopped on the quota.",
    ):
        assert looked_up.search(said), said
    lookups_docs = (
        "README.md",
        "docs/architecture.md",
        PHASE_3,
        "docs/data-model.md",
        f"docs/adr/{ADR_0031}",
    )
    for rel in lookups_docs:
        assert looked_up.search(" ".join(_read(rel).split())), rel
    # No doc still says the run is to come, that no track of mine has been looked up, or
    # that my `raw.tracks` is empty. The three ADRs of phase 3's last steps are read too.
    # "Not yet", however it is put: "is still to come", "is yet to run", "has not happened
    # yet", "has not been made", "has yet to be run".
    not_yet = (
        r"(?:(?:is|are) (?:still|yet) to (?:come|happen|run|be (?:made|run))"
        r"|(?:has|have) (?:not|yet to) (?:yet )?(?:happen(?:ed)?|run|be(?:en)? (?:made|run)))"
    )
    still_to_look_up = re.compile(
        r"(?:first real run(?: of `make enrich(?: CONFIRM=1)?`)?,? (?:which )?" + not_yet
        + r"|first real run and the first real build\b[^.]*\bare still to come"
        r"|\bno track of mine has been looked up\b"
        r"|\bfirst real lookups,? (?:which )?(?:is|are) (?:not loaded yet|still to come)"
        r"|\bfirst real lookups,? (?:which )?have not (?:yet )?been loaded\b"
        r"|\bload of the first real lookups\b[^.]*\bstill to come"
        r"|\bmy `raw\.tracks` is empty\b"
        r"|\bon my real warehouse the table is empty\b"
        r"|`raw\.tracks` holds no answer\b)",
        re.IGNORECASE,
    )
    for said in (
        "The first real run is still to come.",
        "The first real run of `make enrich` is still to come, so on my real warehouse the "
        "table is empty.",
        "**Next:** the first real run of `make enrich CONFIRM=1`, which is still to come: no "
        "track of mine has been looked up.",
        "No track of mine has been looked up yet.",
        "The first real lookups are not loaded yet.",
        "On my real warehouse `raw.tracks` holds no answer.",
        "The first real build of the whole history and the load of the first real lookups "
        "are still to come.",
        STILL_TO_COME_IN_PHASE_3 + ".",
        LOOKUPS_FIRST_REAL_RUN_TO_COME,
        "The first real run has not happened yet.",
        "The first real run has not been made.",
        "The first real run of `make enrich CONFIRM=1` has yet to be run.",
        "The first real run is yet to come.",
        "The first real lookups have not been loaded.",
    ):
        assert still_to_look_up.search(said), said
    assert not still_to_look_up.search(LOOKUPS_FIRST_REAL_RUN)
    assert not still_to_look_up.search(LOOKUPS_STEP_DONE)
    last_steps_adrs = [ROOT / "docs" / "adr" / name for name in (ADR_0031, ADR_0032, ADR_0033)]
    for path in [*_non_adr_docs(), *last_steps_adrs]:
        text = " ".join(path.read_text(encoding="utf-8").split())
        assert not still_to_look_up.search(text), path.relative_to(ROOT)
    # Each doc that says the lookups are built says how their first real run ended: on
    # Spotify's quota, by design, with the answers it saved kept and loaded and the rest
    # left to later runs. The README and the architecture say it in the same words.
    for rel in ("README.md", "docs/architecture.md"):
        said = " ".join(_read(rel).split())
        assert LOOKUPS_FIRST_REAL_RUN in said, rel
        assert LOOKUPS_FIRST_REAL_RUN_TO_COME not in said, rel
    for rel in lookups_docs:
        said = " ".join(_read(rel).split())
        assert "`QUOTA_EXCEEDED`" in said or "Spotify's quota" in said, rel
        assert "first real run is still to come" not in said, rel
    assert (
        "The first real run of `make enrich CONFIRM=1` has happened and stopped on Spotify's "
        "quota, so on my real warehouse the table holds the answers saved so far."
    ) in _read("docs/data-model.md")
    assert "The first real run of `make enrich` is still to come" not in _read(
        "docs/data-model.md"
    )
    assert "no track of mine has been looked up" not in _read("README.md")

    # Until the union was built (phase 3, step 6, ADR 0032) no doc said it was, or that
    # `stg_plays` reads the export, and the README and the architecture each said "the
    # union of the two sources in `stg_plays` are still to come". It was built on fake data
    # first, and until the first real build of the two sources together had run this same
    # check held that no doc said it had. It has run, so those sentences moved with it and
    # the check is turned round: every doc that tells the union's story says so.
    real_build = re.compile(
        r"(?:first real build(?: of the whole history)?,? "
        r"(?:(?:is|was|has been) (?:now |already )?(?:done|made|run)|has run|ran)\b"
        r"|\b(?:made|ran|did) the first real build\b"
        r"|(?<!no )real `make all` "
        r"(?:(?:has|have) (?:now |already )?(?:been )?(?:run|passed)|passed)\b"
        r"|\bwhole history (?:is|was|has been) (?:now |already )?(?:built|loaded)\b"
        r"|\bunion (?:is|was|has been) (?:now |already )?(?:built|run) on (?:my|the) real\b"
        r"|\b(?:my|the real) export(?:'s)? plays are (?:now )?in `(?:stg|fct)_plays`)",
        re.IGNORECASE,
    )
    for said in (
        "The first real build is done.",
        "The first real build has been run.",
        "I ran the first real build on that day.",
        "A real `make all` has passed on it.",
        "The whole history is built.",
        "The union is built on my real plays.",
        "My export's plays are now in `fct_plays`.",
        "The first real build of the whole history has run.",
        "The first real build of the whole history ran.",
        "A real `make all` passed on it.",
    ):
        assert real_build.search(said), said
    assert not real_build.search("No real `make all` has run on it.")
    for rel in (
        "README.md",
        "docs/architecture.md",
        "docs/data-model.md",
        PHASE_3,
        f"docs/adr/{ADR_0032}",
        f"docs/adr/{ADR_0033}",
    ):
        assert real_build.search(" ".join(_read(rel).split())), rel
    # No doc still says the build is to come, or that no real `make all` has run.
    still_to_build = re.compile(
        r"(?:first real build\b[^.]*\bstill to come"
        r"|first real build(?: of the whole history)?,? (?:which )?" + not_yet
        + r"|\bno real `make all` has run\b"
        r"|real `make all` has not (?:yet )?(?:run|passed|been run)\b)",
        re.IGNORECASE,
    )
    for said in (
        "The first real build of the whole history is still to come: no real `make all` has "
        "run on it.",
        "**Next:** the first real build of the whole history, which is still to come.",
        "The first real build of the whole history and the load of the first real lookups "
        "are still to come.",
        STILL_TO_COME_IN_PHASE_3 + ".",
        "No real `make all` has run on it.",
        "The first real build has not happened yet.",
        "The first real build of the whole history has not been run.",
        "The first real build is yet to run.",
        "A real `make all` has not run on it yet.",
    ):
        assert still_to_build.search(said), said
    assert not still_to_build.search(UNION_ON_REAL_DATA)
    assert not still_to_build.search(PHASE_3_ON_REAL_DATA)
    for path in [*_non_adr_docs(), *last_steps_adrs]:
        text = " ".join(path.read_text(encoding="utf-8").split())
        assert not still_to_build.search(text), path.relative_to(ROOT)
    # Each doc that says the union is built says, in the same words, that its first real
    # build has run and passed. Each said, in the same words, that it was still to come.
    ran = (
        "first real build of the whole history has run: a real `make all` passed on it, every "
        "model and every test."
    )
    to_come = "first real build of the whole history is still to come: no real `make all` has run"
    for rel in ("README.md", "docs/architecture.md", "docs/data-model.md", f"docs/adr/{ADR_0032}"):
        said = " ".join(_read(rel).split())
        assert re.search(r"\bunion\b[^.]* is built\b", said), rel
        assert ran in said, rel
        assert to_come not in said, rel
    for rel in ("README.md", "docs/architecture.md"):
        assert "the union of the two sources in `stg_plays` are still to come" not in _read(rel)
        assert HAPPENED_IN_PHASE_3 in _read(rel), rel
        assert STILL_TO_COME_IN_PHASE_3 not in _read(rel), rel



def test_the_passages_on_the_apply_and_the_upload_hold_nothing_from_the_real_export():
    # The repo is public, and these passages are about my real export and my AWS account.
    # Every number in the prose of each is listed here, as for ADRs 0027 and 0028 and the
    # export's runbook, so a count of files or plays can't come in under any wording. The
    # one date is the day of the apply and the upload: no delivery date, no first or last
    # play, no year of listening. No file of the export is named, and nothing of the
    # account: no ID, no ARN and no bucket name.
    runbook = _read(AWS_RUNBOOK)
    scope = _section(_read(PHASE_3), "## Scope")
    run_it = _section(_read("README.md"), "## Run it").splitlines()
    (fake_line,) = [line for line in run_it if line.startswith("`make fake` also")]
    flow = _section(_read("docs/architecture.md"), "## Flow").splitlines()
    (load_step,) = [line for line in flow if line.startswith("2. **Extract and load.**")]
    steps = runbook.partition("For each pull request, from `infra/`:")[2].partition(
        "\nAfter PR 4,"
    )[0]
    (plan_step,) = [line for line in steps.splitlines() if line.startswith("3. ")]
    (after_pr_7,) = [line for line in runbook.splitlines() if line.startswith("After PR 7,")]

    def one(lines: list[str], start: str) -> str:
        """The one line that begins with `start`: a whole paragraph, bullet or flow step."""
        (found,) = [line for line in lines if line.startswith(start)]
        return found

    # Every passage that says what happened on my real data once the export was loaded: the
    # lookups' first real run, the load of its answers and the first real build. Each is
    # read whole, the paragraph, the bullet or the table cell from its first word to its
    # last, so a count can't come in ahead of the sentence that says what happened, or
    # after it. Each ADR's consequences are read as one passage, so a bullet added beside
    # the ones there now is read too.
    architecture = _read("docs/architecture.md")
    lookups_paragraph = one(run_it, "The track lookups are built")
    lookups_line = one(
        _section(architecture, "## The track lookups").splitlines(),
        "`make fake` writes fake answers",
    )
    data_model = _read("docs/data-model.md").splitlines()
    consequences = {
        name: _section(_read(f"docs/adr/{name}"), "## Consequences")
        for name in (ADR_0031, ADR_0032, ADR_0033)
    }
    the_day = ("23", "2026")
    passages = {
        "the README": (
            _from(fake_line, "The upload permission is applied"),
            [*the_day, "3"],  # "(phase 3)"
        ),
        "the architecture": (_from(load_step, "The upload permission is applied"), [*the_day]),
        "phase 3, step 2": (
            _from(_table_row(scope, "2")[2], "**Done:**"),
            [*the_day, "3"],  # "the uploader (step 3)"
        ),
        "phase 3, step 4": (_from(_table_row(scope, "4")[2], "**Done:**"), [*the_day]),
        # Step 5's passage began at "**Next:**" until the real export's first load was
        # run. It is done, and the passage holds no number of that load: no count, no date.
        "phase 3, step 5": (
            _from(_table_row(scope, "5")[2], "**Done:**"),
            ["6"],  # "the union (step 6)"
        ),
        # Steps 6, 7 and 8 each ended on a "**Next:**" until the lookups' first real run and
        # the first real build. Each is done, and its passage holds no number of the run or
        # of the build: no count of tracks or of plays, no day and no length of the run.
        # The only numbers from the real run are the two 429s, the status Spotify answered.
        # The three cells are read whole, what the step asks and what was built included.
        "phase 3, step 6": (
            _table_row(scope, "6")[2],
            [
                *("30", "1", "30"),  # "30-second stream flag", "within 1 second", "30 seconds"
                "129",  # the dbt checks `make all` passed on fake data at this step
            ],
        ),
        "phase 3, step 7": (
            _table_row(scope, "7")[2],
            ["429", "429"],  # "backs off on a 429", and the one Spotify answered the run with
        ),
        "phase 3, step 8": (
            _table_row(scope, "8")[2],
            ["2", "135"],  # "The marts from phase 2", "passed 135 dbt checks at this step"
        ),
        # How a run goes was reworded once the first real run had stopped on the quota. It
        # says nothing of that run: how long it ran, or how many tracks it reached.
        "phase 3, a run's second step": (
            one(_section(_read(PHASE_3), "### A run").splitlines(), "2. **Call Spotify"),
            ["2"],  # the step's own number
        ),
        "the README, the track lookups": (
            lookups_paragraph,
            # "(phase 3)", "stops itself on a 429", and the 429 Spotify answered the run with
            ["3", "429", "429"],
        ),
        "the README, the union": (
            one(run_it, "The union of the two sources is built"),
            ["3", "1", "30"],  # "(phase 3)", "within 1 second", "30 seconds or more"
        ),
        "the README, the marts rebuilt": (
            one(run_it, "The marts are rebuilt"),
            ["3", "3"],  # "(phase 3)", "every model of phase 3"
        ),
        "the architecture, the track lookups": (
            lookups_line,
            ["429", "3", "8"],  # "(phase 3, step 8", where the catalogue reads the answers
        ),
        "the architecture, the transform step": (
            one(flow, "5. **Transform.**"),
            [
                *("5", "2", "2"),  # the step's own number, "from phase 2", "of phase 2"
                *("4", "4"),  # "The eighteenth is phase 4's", "The last six are phase 4's too"
                "0",  # "position-0 artist"
                *("50", "50", "30"),  # "the last 50 plays", "more than 50", "30 minutes"
                *("3", "6", "30"),  # "phase 3, step 6", "30 seconds or more"
                *("8", "3"),  # "Since step 8", "every model of phase 3"
            ],
        ),
        "the data model, `raw.tracks`": (
            one(data_model, "`raw.tracks` is built"),
            ["404", "3", "8"],  # "answered 404 for", "(phase 3, step 8"
        ),
        "the data model, the match": (one(data_model, "The match has no join"), []),
        "the data model, the match's limits": (
            "\n".join(
                [
                    one(data_model, "Two known limits of the match"),
                    one(data_model, "- When an API play has two records of the same track"),
                    one(data_model, "- The match is one round of nearest picks."),
                ]
            ),
            ["1"],  # "within 1 second of it"
        ),
        "the data model, the catalogue": (
            one(data_model, "This is built and tested on fake data."),
            [],
        ),
        "the data model, phase 3's models": (
            one(data_model, "From phase 3, step 6, `stg_plays` unions the two sources"),
            ["3", "6", "8", "3"],  # "phase 3, step 6", "From step 8", "every model of phase 3"
        ),
        "ADR 0031's consequences": (
            consequences[ADR_0031],
            ["3", "404", "429"],  # "The phase 3 spec's", "A 404 is remembered", "a 429 with"
        ),
        "ADR 0032's consequences": (
            consequences[ADR_0032],
            [
                "30",  # "One track longer than 30 minutes"
                *("3", "8"),  # "(phase 3, step 8)"
                *("1", "1", "1"),  # "within 1 second", of one record, of a play, in a chain
            ],
        ),
        "ADR 0033's consequences": (
            consequences[ADR_0033],
            ["6", "118", "17"],  # "6 more tests", "118 tests and 17 models", on fake data
        ),
        "the AWS runbook, applied": (
            _bullet(_upload_role_section(runbook), "Applied."),
            [
                *the_day,
                *("2", "5", "0"),  # the plan: to add, to change, to destroy
                *("2", "4", "0"),  # the apply: added, changed, destroyed
            ],
        ),
        "the AWS runbook, the function's code": (
            _bullet(_schedule_section(runbook), "When the function's code changes."),
            [],
        ),
        "the AWS runbook, the plan step": (
            _from(plan_step, "When the function's code changes, the plan"),
            [],
        ),
        "the AWS runbook, after PR 7": (after_pr_7, ["7"]),  # "After PR 7"
    }
    for name, (passage, numbers) in passages.items():
        assert _numbers_in_prose(passage) == sorted(numbers), name
        # A month is named only in the one date, and no date is written in digits.
        assert re.findall(MONTH_NAME, passage.replace(APPLIED_ON, "")) == [], name
        assert passage.count(APPLIED_ON) == (1 if "2026" in numbers else 0), name
        assert not re.search(r"\d{4}-\d{2}-\d{2}", passage), name
        assert "delivered=" not in passage, name
        assert "Streaming_History" not in passage, name
        assert not re.search(r"\d{12}", passage), name
        # A year counts wherever it is written, in code marks too: the one date is the only
        # place these passages hold one.
        assert not re.search(r"\b(?:19|20)\d\d\b", passage.replace(APPLIED_ON, "")), name
        for banned in ("arn:aws", "backtrack-raw-", "@", "http", "\u2014"):
            assert banned not in passage, f"{name}: {banned}"
    # Outside those passages too, none of the five docs names a real delivery folder or a
    # real file of the export: a folder is written with its placeholder, never a date.
    for rel in (
        "README.md",
        "docs/architecture.md",
        PHASE_3,
        AWS_RUNBOOK,
        "docs/runbooks/request-spotify-export.md",
    ):
        whole = _read(rel)
        assert not re.search(r"delivered=\d", whole), rel
        assert not re.search(r"Streaming_History_(?:Audio|Video)_\d", whole), rel
    # The export's runbook names no date at all, and its own test holds its numbers. The
    # two sentences it gained have none.
    upload_it = _section(_read("docs/runbooks/request-spotify-export.md"), "## Upload it")
    for sentence in (
        "It uses the upload permission (phase 3, step 2), which is applied",
        "Mine has landed and passed its check.",
    ):
        assert sentence in upload_it, sentence


def test_adr_0031_keeps_the_track_lookups_on_the_laptop_and_the_docs_follow_it():
    from ingestion.lookups import enrich_tracks, load_tracks
    from ingestion.raw_zone import TRACK_DIR, TRACK_FOUND, TRACK_NOT_FOUND, track_path

    adr = _read(f"docs/adr/{ADR_0031}")
    assert adr.startswith(
        "# 0031: The track lookups' answers land on my laptop only, "
        "and the long run may go at any time\n"
    )
    header = _header(ADR_0031)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-24" in header
    # It changes no earlier ADR: it is an exception to the loader contract, said as one.
    assert not [line for line in header if line.startswith(("- **Changes:**", "- **Changed by:**"))]
    for heading in ("## Context", "## Decision", "## Why", "## Alternatives considered"):
        assert f"\n{heading}\n" in adr, heading
    assert adr.rstrip().count("\n## Consequences\n") == 1

    # The two picks, each with the option not picked, and whose pick it was.
    decision = _section(adr, "## Decision")
    found_file = track_path(Path(), "<track id>", found=True).as_posix()
    gone_file = track_path(Path(), "<track id>", found=False).as_posix()
    assert (found_file, gone_file) == (
        "spotify_api/tracks/found/<track id>.json",
        "spotify_api/tracks/not_found/<track id>.json",
    )
    assert (TRACK_DIR.as_posix(), TRACK_FOUND, TRACK_NOT_FOUND) == (
        "spotify_api/tracks",
        "found",
        "not_found",
    )
    pause = enrich_tracks.PAUSE_SECONDS
    for piece in (
        "**The answers land in the raw zone on my laptop, and nowhere else.**",
        "Nothing is uploaded, and `make enrich` makes no AWS client.",
        "**One file per track, named for the ID that was asked for.**",
        f"`{found_file}`",
        f"`{gone_file}`",
        "Each file is the response body as Spotify sent it.",
        "**This is an exception to the loader contract.**",
        "A lookup can be asked again at any time. A play can't.",
        "**`make load` reads the folder into `raw.tracks`, with no top-up.**",
        "**The long run may go at any time, slowly.**",
        f"`make enrich CONFIRM=1` pauses {pause} seconds between requests.",
        "Without `CONFIRM=1` it is a dry run.",
        "the third in a row stops the run",
        "(a 429 whose body says `QUOTA_EXCEEDED`) stops it at once, with no retry",
        f"a wait of more than {enrich_tracks.MAX_RETRY_AFTER} seconds",
        "A saved answer is never asked for twice.",
    ):
        assert piece in decision, piece
    assert (pause, enrich_tracks.MAX_429S, enrich_tracks.MAX_RETRY_AFTER) == (2, 3, 300)
    why = _section(adr, "## Why")
    assert "I picked both on 2026-12-24, each from two options." in why
    assert "I took the recommended option each time and gave no reason of my own." in why
    alternatives = [
        line
        for line in _section(adr, "## Alternatives considered").splitlines()
        if line.startswith("- ")
    ]
    assert len(alternatives) == 2
    assert alternatives[0].startswith("- **S3, through one more prefix on the upload role:**")
    assert alternatives[1].startswith(
        "- **Only in the sync's quiet hours, 2 am to 8 am Auckland:**"
    )
    consequences = _section(adr, "## Consequences")
    for piece in (
        "`ingestion/raw_zone.py` gains the folder and the path of an answer.",
        "That file is in the sync's Lambda zip",
        "What the sync does is unchanged.",
        "the lookups get no permission in AWS",
        "An answer carries no fetch time",
    ):
        assert piece in consequences, piece
    # The first real run: "No track of mine has been looked up yet. The first real run is
    # still to come." until it was made. The bullet says how it ended, with no count of
    # tracks, no day and no length of the run. The one after it says the little that was
    # seen of the sync after the stop, and what was not checked.
    for bullet in (
        "- The first real run has happened. It stopped by design when Spotify answered that "
        "the app's quota was used up (a 429 with `QUOTA_EXCEEDED`), and the answers it saved "
        "are kept. The rest are looked up in later runs, each picking up where the last "
        "stopped.",
        "- The sync's first run after that stop was not refused, going by the function's "
        "invocation and error counts alone. Whether its playlist lookups were refused was "
        "not checked.",
    ):
        assert bullet in consequences.splitlines(), bullet
    assert "No track of mine has been looked up yet." not in adr
    assert "The first real run is still to come." not in adr
    # Nothing real in it: no bucket's name, account, ARN or track.
    for banned in ("arn:aws", "backtrack-raw-", "s3://", "spotify:track:", "\u2014"):
        assert banned not in adr, banned
    assert not re.search(r"\d{12}", adr)
    assert not re.search(r"[A-Za-z0-9]{22}", adr.replace(ADR_0031, ""))

    # The index lists it. It was the last line until ADR 0032 was written, which follows
    # it, then ADR 0033, ADR 0034, ADR 0035, ADR 0036 and ADR 0037 after that: so it is
    # the seventh line from the end now. ADR 0032's test reads the line after it, ADR
    # 0033's the next, ADR 0034's, ADR 0035's and ADR 0036's the three after that, and ADR
    # 0037's the last.
    index = [line for line in _read("docs/adr/README.md").splitlines() if line.startswith("- [")]
    assert index[-2].startswith(f"- [0037]({ADR_0037}): ")
    assert index[-3].startswith(f"- [0036]({ADR_0036}): ")
    assert index[-4].startswith(f"- [0035]({ADR_0035}): ")
    assert index[-5].startswith(f"- [0034]({ADR_0034}): ")
    assert index[-6].startswith(f"- [0033]({ADR_0033}): ")
    assert index[-7].startswith(f"- [0032]({ADR_0032}): ")
    assert index[-8].startswith(f"- [0031]({ADR_0031}): the track lookups' answers land in the ")
    for piece in ("on my laptop only", "`spotify_api/tracks/`", "not in the bucket", "any time"):
        assert piece in index[-8], piece

    # The phase 3 spec: step 7 is built, and its two questions are answered where they
    # were asked, each still ahead of its answer.
    phase_3 = _read(PHASE_3)
    step = _table_row(_section(phase_3, "## Scope"), "7")
    assert step[1] == "Track lookups"
    assert step[2].startswith(
        "`make enrich` calls Spotify `GET /tracks/{id}` for each track that only the export has,"
    )
    for piece in (
        "It is separate from the sync, and backs off on a 429",
        "**Built:** `make enrich` (`ingestion/lookups/enrich_tracks.py`) is a dry run",
        "`make enrich CONFIRM=1` looks them up.",
        "in the raw zone on my laptop only, one file per track "
        f"([ADR 0031](../adr/{ADR_0031})).",
        "`make load` builds `raw.tracks` from the answers (`ingestion/lookups/load_tracks.py`), "
        "in the same transaction as the other raw tables.",
        "`make fake` writes fake answers.",
        "Tested on fake data, with Spotify stubbed.",
    ):
        assert piece in step[2], piece
    # The cell ended on a "Next", the first real run, until the run was made. It ends on
    # what happened: the run stopped on Spotify's quota, and later runs look up the rest.
    assert step[2].endswith(LOOKUPS_STEP_DONE)
    assert "**Next:**" not in step[2]
    assert "still to come" not in step[2]
    assert "no track of mine has been looked up" not in step[2]
    # How a run goes, under the table: step 2 of "A run", the whole line. It said "The first
    # run covers every export-only track and can take hours." until the first real run
    # stopped on the quota. A run ends when there is nothing left to ask or when something
    # stops it: the quota is one stop of several (`enrich_tracks.Stopped`), so it is named
    # as an example and not as the only one.
    a_run = _section(phase_3, "### A run").splitlines()
    assert (
        "2. **Call Spotify within its limits.** A run goes on until every export-only track "
        "has an answer or something stops it, such as Spotify's quota, and the next run "
        "picks up where it stopped. Once every track has an answer, later runs only look up "
        "new tracks. `make enrich` is a dry run, and `make enrich CONFIRM=1` makes the "
        "requests."
    ) in a_run
    for stale in (
        "The first run covers every export-only track",
        "can take hours",
        "or Spotify's quota stops it",
    ):
        assert stale not in phase_3, stale
    assert (ROOT / "ingestion" / "lookups" / "enrich_tracks.py").is_file()
    assert (ROOT / "ingestion" / "lookups" / "load_tracks.py").is_file()
    questions = [
        line
        for line in _section(phase_3, "## Open questions").splitlines()
        if line.startswith("- ")
    ]
    (lands,) = [line for line in questions if line.startswith("- Where do the lookups'")]
    (hours,) = [line for line in questions if line.startswith("- Should the first long lookup")]
    assert lands.startswith(
        "- Where do the lookups' responses land? The laptop can read the bucket and add the "
        "export's files to it, and nothing else, so landing them in the S3 raw zone needs an "
        "upload permission like step 2's. The other choice is the warehouse's `raw` schema "
        "alone. **Answered:** in the raw zone on my laptop only, in a folder of their own, "
        "`spotify_api/tracks/`, one file per track."
    )
    assert "A lookup can be asked again at any time and a play can't" in lands
    assert hours.startswith(
        "- Should the first long lookup run go during the sync's quiet hours, from 2 am to "
        "8 am Auckland time ([ADR 0018](../adr/0018-sync-pauses-from-2-to-8-am.md)), so it "
        "can't use up the quota the sync needs? **Answered:** no. It may go at any time, "
        f"slowly: a {pause} second pause between requests, and it stops itself on a 429."
    )
    for answer in (lands, hours):
        assert answer.count("**Answered:**") == 1
        assert answer.endswith(f"([ADR 0031](../adr/{ADR_0031})).")
    how = _section(phase_3, "## How the track lookups work")
    for piece in (
        "The answers are files in the raw zone on my laptop, and not in the bucket "
        f"([ADR 0031](../adr/{ADR_0031})).",
        "`spotify_api/tracks/found/<track id>.json`",
        "`spotify_api/tracks/not_found/<track id>.json`",
        "A 404 is an answer too, so that track is not asked for again.",
        "Checked against Spotify's docs on 2026-11-29, and again on 2026-12-24",
        "stop at the third 429 in a row",
        "On `QUOTA_EXCEEDED` they stop at once and never retry by themselves",
        f"The lookups pause {pause} seconds between requests",
        "In my terminal they print counts and nothing else",
    ):
        assert piece in how, piece

    # data-sources.md: the docs check, dated, with what it found.
    sources = _read("docs/data-sources.md")
    lookups = _section(sources, "## Spotify Web API: track lookups (phase 3)")
    said = _section(sources, "### What the docs say")
    assert said.lstrip().startswith("Checked against Spotify's developer docs on 2026-12-24.")
    for piece in (
        '`GET /v1/tracks/{id}` ("Get Track"): "Get Spotify catalog information for a single '
        'track identified by its unique Spotify ID."',
        'The batch endpoints ("Get Several ...") were removed in February 2026.',
        "the country associated with the user account will take priority over this parameter",
        "\"can only call endpoints that don't access user information, such as search and "
        'artist, album and track metadata"',
        "This project reuses the user token the sync already has.",
        "`album` (`id`, `name`, `album_type`, `total_tracks`, `images`, `release_date`, "
        "`artists`), `artists` (`id`, `name`), `duration_ms`, `external_ids` (`isrc`, `ean`, "
        "`upc`), `is_playable` and `restrictions`",
        "The reference marks `external_ids` and `available_markets` as Deprecated.",
        "The February 2026 changelog removed `available_markets`, `linked_from` and "
        "`popularity` from the Track object.",
        "It removed `external_ids` too, and that was reverted in March 2026.",
        "So an answer can still carry the ISRC.",
        "That is why each answer is saved under the ID that was asked for.",
        "A rate limit and a quota error both return HTTP 429 with a `Retry-After` header.",
        "A quota error's body holds `\"reason\": \"QUOTA_EXCEEDED\"`. "
        "A rate limit's has no `reason`.",
        '"Personal apps are subject to a quota system that limits the total number of '
        'requests made across all apps belonging to a single developer account."',
        "\"stop sending requests to the affected endpoints and don't retry automatically. "
        "Wait until the time specified in the Retry-After header has passed, which can be "
        'much longer than for a rate limit."',
        "The quota's size is not published, and the lookups share it with the sync.",
        "Checked on 2026-12-24 against the project's recent recently-played responses, as a "
        "yes-or-no check of field names only.",
        "A track in them still carries `external_ids.isrc`, `album.id` and `artists`.",
        "None carries `linked_from`.",
        f"or {enrich_tracks.DEFAULT_WAIT} seconds when the header is missing or isn't a whole "
        "number of seconds",
        f"The wait is never shorter than the {pause} second pause.",
        "The third in a row stops the run.",
        f"a wait of more than {enrich_tracks.MAX_RETRY_AFTER} seconds",
        "Each of these stops says how long Spotify asked for, when it said.",
        "A 401 gets one new access token, and the same track is asked for again. A second "
        "401 for that track stops the run.",
        "An answer is saved only if it is one JSON object in UTF-8, which is what the load "
        "can read.",
        "It prints the status or the kind of error, never the body.",
        f"It pauses {pause} seconds between requests.",
    ):
        assert piece in lookups, piece
    assert enrich_tracks.DEFAULT_WAIT == 30
    assert enrich_tracks.TRACK_URL == "https://api.spotify.com/v1/tracks/"
    assert f"[ADR 0031](adr/{ADR_0031})" in lookups
    # The earlier check keeps its own date, and points at the newer one.
    limits = _section(sources, "### Access and limits")
    assert "Checked against Spotify's developer docs on 2026-11-25." in limits
    assert "Checked again on 2026-12-24 for the track lookups" in limits
    # The section's only dates are the day of the check and the months of the changelog.
    assert set(re.findall(r"\d{4}-\d{2}-\d{2}", lookups)) == {"2026-12-24"}

    # The data model: the table's row, and what the table holds.
    data_model = _read("docs/data-model.md")
    row = _table_row(_section(data_model, "## Phase 2 and 3 models"), "`raw.tracks`")
    assert row[1:] == [
        "One lookup answer per track that only the export has",
        "Phase 3, step 7",
    ]
    (built,) = [
        line for line in data_model.splitlines() if line.startswith("`raw.tracks` is built")
    ]
    for piece in (
        "`make load` builds it as a full refresh, with one row per answer `make enrich` has saved",
        f"([ADR 0031](adr/{ADR_0031}))",
        "The answer is kept whole as JSON in `answer`.",
        "`track_id` (the ID that was asked for, from the file's name",
        "`found` (false for a track Spotify answered 404 for, from the file's folder)",
        "`source_file` and `loaded_at`",
        "It has no `user_id`",
        # "No model reads it yet" until the catalogue's staging models did (ADR 0033).
        "The catalogue's four staging models read its found answers (phase 3, step 8, "
        f"[ADR 0033](adr/{ADR_0033})).",
    ):
        assert piece in built, piece
    assert "No model reads it yet" not in data_model
    assert "`make load` builds the two API raw tables, the export's and the track lookups'." in (
        data_model
    )
    # The line the load prints names the table the docs name.
    assert load_tracks.TRACKS_LINE.startswith("Rows in raw.tracks: ")

    # The architecture: the lookups' own section, the fourth table, and the arrow's caveat.
    architecture = _read("docs/architecture.md")
    section = _section(architecture, "## The track lookups")
    for piece in (
        "`make enrich` (`ingestion/lookups/enrich_tracks.py`, phase 3) asks Spotify for each track "
        "that only the export has, one request per track.",
        "It prints how many tracks have no answer yet and an estimate of the time, and makes "
        "no request.",
        "`make enrich CONFIRM=1` looks them up.",
        "The track IDs among the export's music plays in `raw.plays_export` that "
        "`raw.plays_api` never carried, and that have no answer file yet.",
        f"`{found_file}`",
        f"`{gone_file}`",
        "Nothing goes to the bucket, and `make enrich` makes no AWS client.",
        "This is the one exception to the loader contract",
        f"([ADR 0031](adr/{ADR_0031}))",
        f"It pauses {pause} seconds between requests.",
        "stops at the third 429 in a row, and stops at once when Spotify says the quota is "
        "used up",
        "A stop on a 429 says how long Spotify asked for.",
        "A token that has run out (a 401) is renewed once.",
        "It prints no track name, track ID or ISRC",
        "Its code is not in the Lambda function's zip.",
        "`make load` reads the answers into `raw.tracks` (`ingestion/lookups/load_tracks.py`), "
        "with no top-up",
        "With no answers yet the table is built empty.",
        "An answer that is not one JSON object stops the load with every raw table as it "
        "was.",
        "most are answered, one is not found and one is not looked up yet",
        # "No model reads `raw.tracks` yet (phase 3, step 8)." until the catalogue's
        # staging models did (ADR 0033).
        "The catalogue's four staging models read the found answers in `raw.tracks` "
        f"(phase 3, step 8, [ADR 0033](adr/{ADR_0033})).",
    ):
        assert piece in section, piece
    assert "No model reads `raw.tracks` yet" not in architecture
    overview = _section(architecture, "## Overview")
    assert (
        "the track lookups' answers land in the raw zone's copy on my laptop and never "
        f"reach the bucket ([ADR 0031](adr/{ADR_0031}))."
    ) in overview

    # The three diagrams draw `make enrich` into the raw zone's box, which says S3. They
    # are left as they are, and each has the note right beside it: the first paragraph
    # under the diagram in the README and in the architecture, and the line that links
    # the editable one.
    for rel, note in (
        (
            "README.md",
            "The track lookups' answers stay on my laptop and never reach the bucket "
            f"([ADR 0031](docs/adr/{ADR_0031})).",
        ),
        (
            "docs/architecture.md",
            "One arrow is simpler than what is built: the track lookups' answers land in "
            "the raw zone's copy on my laptop and never reach the bucket "
            f"([ADR 0031](adr/{ADR_0031})).",
        ),
    ):
        lines = _read(rel).splitlines()
        drawn = lines.index("    ENRJ --> RAW")
        assert 'RAW[("Raw zone<br/>S3 bucket")]' in [line.strip() for line in lines]
        closes = drawn + lines[drawn:].index("```")
        after = [line for line in lines[closes + 1 :] if line.strip()]
        assert after[0].startswith("Each box names the phase that builds it"), rel
        assert note in after[0], rel
    (editable,) = [
        line for line in architecture.splitlines() if line.startswith("Editable diagram: ")
    ]
    assert architecture.splitlines().index(editable) == 2
    assert (
        "It draws the arrow from `make enrich` to the raw zone as the diagram below does, "
        "and the same note holds for it: the track lookups' answers stay on my laptop and "
        f"never reach the bucket ([ADR 0031](adr/{ADR_0031}))."
    ) in editable
    labels = _diagram_labels(_read("docs/architecture.excalidraw"))
    assert any(label.startswith("make enrich") for label in labels)

    # One answer a track, and no fetch time: the ADR and the data model both say there is
    # no newest copy to pick among lookups.
    one_answer = (
        "A track has at most one answer, and an answer carries no fetch time, so there is "
        "no newest copy to pick among lookups."
    )
    assert one_answer in built
    assert one_answer in section
    assert (
        "A track has at most one answer: one file, in one of the two folders. An answer "
        "carries no fetch time, in its name or beside it. So there is no newest copy to "
        "pick among lookups, as there is among the API's plays."
    ) in consequences
    assert "fetched_at" not in built
    (warehouse,) = [
        line
        for line in _section(architecture, "## Flow").splitlines()
        if line.startswith("4. **Warehouse.**")
    ]
    assert "and `raw.tracks`, every answer the track lookups have saved." in warehouse

    # The README: the command, and the paragraph that says what it does.
    readme = _read("README.md")
    run_it = _section(readme, "## Run it")
    assert (
        "make enrich     # dry run of the track lookups: how many tracks only the export has "
        "still have no answer (not needed to try the project)"
    ) in run_it.splitlines()
    (paragraph,) = [
        line for line in run_it.splitlines() if line.startswith("The track lookups are built")
    ]
    for piece in (
        "`make enrich` is a dry run: it prints how many tracks have no answer yet and an "
        "estimate of the time, and makes no request.",
        "`make enrich CONFIRM=1` looks them up, slowly, and stops itself on a 429.",
        "a saved answer is never asked for twice",
        "in the raw zone on my laptop only, never in the bucket "
        f"([ADR 0031](docs/adr/{ADR_0031}))",
        "`make load` reads the answers into `raw.tracks`",
        "It prints counts only: no track name, track ID or ISRC.",
        "`make fake` writes fake answers for the fake export's own tracks",
        LOOKUPS_FIRST_REAL_RUN,
    ):
        assert piece in paragraph, piece
    # The paragraph ended "The first real run is still to come ..." until the run was made,
    # and so did the architecture's section on the lookups.
    assert paragraph.endswith(LOOKUPS_FIRST_REAL_RUN)
    assert LOOKUPS_FIRST_REAL_RUN_TO_COME not in readme
    assert LOOKUPS_FIRST_REAL_RUN in section
    assert LOOKUPS_FIRST_REAL_RUN_TO_COME not in architecture
    assert (
        "The track lookups' answers stay on my laptop and never reach the bucket "
        f"([ADR 0031](docs/adr/{ADR_0031}))."
    ) in readme

    # CLAUDE.md's Commands block: one line for the command, after the upload's, and the
    # file names the command nowhere else.
    instructions = _read("CLAUDE.md")
    block = _section(instructions, "## Commands").split("```bash\n", 1)[1].split("```")[0]
    lines = block.splitlines()
    line = (
        "make enrich    # dry run of the track lookups: how many tracks only the export has "
        "still have no answer; `CONFIRM=1` looks them up"
    )
    assert line in lines
    assert lines[lines.index(line) - 1].startswith("make upload ")
    # `make load` was the next line until `make compare` took its place (phase 3, step 8):
    # the comparison's line is next, and the load's is the one after it.
    assert lines[lines.index(line) + 1] == (
        "make compare   # how the two sources compare where they overlap: plays both have, "
        "only the API has, only the export has; counts only, writes nothing"
    )
    assert lines[lines.index(line) + 2].startswith("make load ")
    assert instructions.count("make enrich") == 1
    assert instructions.count("make compare") == 1

    # No setting was added for the lookups: the template names none of theirs.
    template = _read(".env.example")
    for name in ("ENRICH", "PAUSE", "TRACKS"):
        assert name not in template, name

    # Every doc that names the lookups' files names them by the layout, and no doc names
    # another place for them.
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        for wrong in ("raw/spotify_api/tracks", "spotify_tracks/", "s3://"):
            assert wrong not in text, f"{path.relative_to(ROOT)}: {wrong}"


# What every doc that says the union is built said beside it, word for word, while it had
# only run on fake data. The first real build has run since, so no doc holds the sentence.
UNION_ON_FAKE_DATA = (
    "The first real build of the whole history is still to come: no real `make all` has run "
    "on it."
)
# What each of them says in its place, word for word: the build ran on my real warehouse
# and passed. No count of plays, no day and no year is in it.
UNION_ON_REAL_DATA = (
    "The first real build of the whole history has run: a real `make all` passed on it, every "
    "model and every test."
)


def test_adr_0032_makes_a_play_both_sources_have_one_row_and_the_docs_follow_it():
    adr = _read(f"docs/adr/{ADR_0032}")
    assert adr.startswith(
        "# 0032: A play both sources have is one row, the export's duplicates collapse, and a "
        "counted play is 30 seconds or more and not skipped\n"
    )
    header = _header(ADR_0032)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-24" in header
    # It changes three older ADRs, names them, and says what of each still stands.
    (changes,) = [line for line in header if line.startswith("- **Changes:**")]
    assert changes.startswith(
        "- **Changes:** [ADR 0011](0011-count-plays-not-minutes.md), "
        "[ADR 0021](0021-staging-removes-the-repeats.md) and "
        f"[ADR 0024]({ADR_0024})."
    )
    assert changes.endswith(
        "Plays are still counted and not minutes, raw still keeps every copy, and `stg_plays` "
        "still holds the play only, on the same key."
    )

    # The context: the three questions, and what the real overlap answered, as rules and
    # shares only.
    context = _section(adr, "## Context")
    for fact in (
        "When are an API play and an export record the same play, and which copy is kept?",
        "What happens to a record the export holds twice?",
        "What counts as a play, now that the export records skipped and short plays?",
        "Before picking, I measured the real overlap, read-only, on 2026-12-24.",
        "The answers are written here as rules and shares. No count, date or track of mine "
        "is in this repo.",
        "**1. `played_at` marks the end of a play.**",
        "It lines up with the export's `ts`, not with `ts` minus `ms_played`.",
        "A tolerance of 1 second holds at least 99% of the matches found within 120 seconds.",
        "No record is inside the tolerance of two API plays, but some API play has two "
        "records inside it.",
        "**2. The export holds duplicates.**",
        "the largest `ms_played` is tied in more than 1% of those groups.",
        "**3. The API lists a play when 30 seconds or more were played and it was not "
        "skipped.**",
        '"30 seconds or more" alone agrees on under 90%',
        "so the sync had gaps the export fills.",
    ):
        assert fact in context, fact

    # The decision: the three picks, where the match is built, and what goes with it.
    decision = _section(adr, "## Decision")
    for fact in (
        "**1. Match play by play.** An API play and an export record are the same play when "
        "the user and the track ID are the same and the API's `played_at` is within 1 second "
        "of the export's `ts`.",
        "Either may be the later one, and exactly 1 second is a match.",
        "- `source` is `export`, and `played_at` is the export's `ts`.",
        "- `ms_played`, `skipped` and `is_stream` are the export's.",
        "- `context_type`, `context_uri`, `playlist_id` and `album_id` are the API's, because "
        "the export has no context and no album ID.",
        "A play only one source has is kept as it is.",
        "A record matches at most one play, and a play at most one record.",
        "When two are equally near, an API play picks the earlier record and a record picks "
        "the later play.",
        "**2. The export's duplicates collapse to one row.** Records equal in every field "
        "become one.",
        "the one with the largest `ms_played` is kept, then the one in the file whose name "
        "sorts first, then the one earliest in its file.",
        "The key stays `user_id`, `played_at` and `track_id`.",
        "**3. A counted play is 30 seconds or more and not skipped.** Every music record of "
        "the export stays in `fct_plays`, and `fct_plays.is_counted` says whether it counts:",
        "- true for a play only the API has. The API lists a play only when it counts.",
        "- for a play the export has, true when `ms_played` is 30,000 or more and `skipped` is "
        "not true.",
        "`fct_sessions.tracks_played` and `mart_monthly_top.plays` count the rows where "
        "`is_counted` is true.",
        "A session is still made of every row, counted or not, and `fct_sessions.skips` "
        "counts its skipped plays.",
        "**The match is built in `stg_plays`, with no join.**",
        "(`union all`) and window functions",
        "Staging's rule, no joins, stands.",
        "is a podcast episode or an audiobook chapter, and is filtered out in `stg_plays`.",
        "`fetched_at` is the API's fetch time whenever the API has the play, and null for a "
        "play only the export has.",
        "`dim_date` has no new rule. It starts on the export's first day, and it still ends "
        "on the day of the last sync.",
        "The session rule is unchanged",
    ):
        assert fact in decision, fact

    # Why: the picks were mine and the reasons the recommendation's, and the ADR says so.
    why = _section(adr, "## Why")
    assert why.lstrip().startswith(
        "I picked all three on 2026-12-24, the recommended option each time, and gave no "
        "reason of my own. The recommendation's reasons:"
    )
    assert [line.split("**")[1] for line in why.splitlines() if line.startswith("- **")] == [
        "Pick 1.",
        "Pick 2.",
        "Pick 3.",
        "No join.",
    ]

    # The ways it was not made, with the join the match could have been.
    alternatives = _section(adr, "## Alternatives considered")
    assert [
        line.split("**")[1] for line in alternatives.splitlines() if line.startswith("- **")
    ] == [
        "Cut over by date:",
        "Match, but keep the API's `played_at`:",
        "Match in an intermediate model, with a join:",
        "Keep every record and widen the key",
        "Drop short and skipped plays in staging:",
        "Count every row:",
        "Count 30 seconds or more, skipped or not:",
    ]

    # What follows, starting with what had not been done when the ADR was written, the
    # first real build, and has been done since.
    consequences = _section(adr, "## Consequences")
    first = next(line for line in consequences.splitlines() if line.startswith("- "))
    assert first == f"- The union is built and tested on fake data. {UNION_ON_REAL_DATA}"
    assert UNION_ON_FAKE_DATA not in adr
    for fact in (
        "`played_at` of a play both sources have moves to the export's second, so its key in "
        "`stg_plays` and `fct_plays` changes on the first build after the export is loaded.",
        "A play only the export has has no `album_id`, and its track has no artists, until "
        "the track lookups are read into the catalogue (phase 3, step 8).",
        "A warehouse with export plays and no API play at all has no last day in `dim_date`",
        "One track longer than 30 minutes still splits a session in two.",
        # Three limits that are not handled, each said as a rule and with no number of
        # plays: where the calendar ends, which of two records takes a play's context,
        # and what one round of picks leaves of a chain.
        "An export play on a later day than that would have no calendar day, and the build "
        "would fail, loudly, on the `relationships` test from `fct_plays.date_nz` to "
        "`dim_date`.",
        "When an API play has two records of the same track within 1 second of it, at "
        "different seconds, the nearer record takes its context, even when that record is a "
        "skip and the other one is the counted play.",
        # "It is to be checked on the real data at the first real build." until that build
        # ran. The finding is a yes, with no number of plays, and what to do about it is
        # not decided.
        "The count is right either way, and the playlist may sit on the wrong one of the two "
        "rows. Nothing handles this. It does occur in my real history. A play could be made "
        "to prefer a counted record, and that is not decided.",
        "The match is one round of nearest picks. In a chain, two plays and two records of "
        "one track inside two seconds, a play and a record can each pick a row that picked "
        "another, and both are then left unmatched",
        "A test pins what a chain gives, so a change to it is seen.",
    ):
        assert fact in consequences, fact
    assert "It is to be checked on the real data at the first real build." not in adr
    # The test the ADR means is there, by name.
    assert (
        "def test_one_round_of_nearest_picks_leaves_a_chain_of_two_plays_and_two_records_as_"
        "three_rows("
    ) in _read("tests/test_staging_union.py")

    # Nothing real in it: the one date is the day of the measurements and the picks, no
    # other year, no track, no bucket, no address and no em dash. A share is always a
    # bound ("at least", "under", "between", "more than", "at most"), never a figure.
    assert set(re.findall(r"\d{4}-\d{2}-\d{2}", adr)) == {"2026-12-24"}
    assert set(re.findall(r"\b(?:19|20)\d{2}\b", adr)) == {"2026"}
    assert not re.findall(MONTH_NAME, _prose(adr))
    for banned in ("arn:aws", "backtrack-raw-", "s3://", "spotify:track:", "http", "\u2014"):
        assert banned not in adr, banned
    assert not re.search(r"/Users/|/home/", adr)
    assert "notion" not in adr.lower()
    share = r"\d+(?:\.\d+)?%"
    bounded = rf"(?i)\b(?:at least|under|more than|at most|between|and|on|to) {share}"
    assert len(re.findall(share, adr)) == len(re.findall(bounded, adr)) > 0

    # The three ADRs it changes point here from the last line of their headers, each with
    # what changed and what still stands, and no other ADR does.
    pointers = {
        "0011-count-plays-not-minutes.md": (
            "The overlap was compared: the API lists a play when 30 seconds or more were "
            "played and it was not skipped. So a number counts the counted rows of `fct_plays` "
            "(`is_counted`), not every row, and a skipped or a short play stays in `fct_plays` "
            "uncounted. Plays are still counted, not minutes."
        ),
        "0021-staging-removes-the-repeats.md": (
            "`stg_plays` reads the export too. It removes the export's repeats by a rule of "
            "their own, and a play both sources have becomes one row under the export's time. "
            "Raw still keeps every copy, and the API's repeats are removed as before."
        ),
        ADR_0024: (
            "`stg_plays` reads the export as well as the API: `source` is `api` or `export`, "
            "and `ms_played`, `skipped` and `is_stream` join the eleven columns listed below. "
            "It still holds the play only, on the same key."
        ),
    }
    for name, said in pointers.items():
        # ADR 0036 put a pointer below this one on ADR 0011: its test reads that line.
        older = _header_before_adr_0036(name)
        assert "- **Status:** accepted" in older, name
        assert older[-1] == ADR_0032_POINTER + said, name
        assert len([line for line in older if line.startswith(ADR_0032_POINTER)]) == 1, name
    pointed = sorted(
        path.name
        for path in (ROOT / "docs" / "adr").glob("0*.md")
        if any(line.startswith(ADR_0032_POINTER) for line in _header(path.name))
    )
    assert pointed == sorted(pointers)
    # The session rule did not move, so ADR 0026 has no pointer and is as written.
    assert ADR_0026 not in pointed

    # The index lists it with the three picks. It was the last line until ADR 0033 was
    # written, which follows it, then ADR 0034, ADR 0035, ADR 0036 and ADR 0037 after
    # that, whose test reads the last.
    index = [line for line in _read(ADR_INDEX).splitlines() if line.startswith("- [")]
    assert index[-7] == (
        f"- [0032]({ADR_0032}): `stg_plays` holds the API's plays and the export's together. "
        "A play both have, the same track within 1 second, is one row with the export's time "
        "and listen time and the API's context. The export's duplicates collapse to one row, "
        "and a counted play is 30 seconds or more and not skipped."
    )

    # The phase 3 spec: step 6 is built, on fake data, and its first real build, which was
    # next, has run.
    phase_3 = _read(PHASE_3)
    step = _table_row(_section(phase_3, "## Scope"), "6")
    assert step[1] == "The union"
    assert step[2].startswith(
        "`stg_plays` becomes the export and the API unioned, and the export wins where they "
        "overlap."
    )
    for piece in (
        "**Built:** `stg_plays` reads `raw.plays_export` beside `raw.plays_api` and has one "
        f"row per music play ([ADR 0032](../adr/{ADR_0032})).",
        "An API play and an export record of the same track within 1 second are one play: "
        "the row keeps the export's time, `ms_played` and `skipped`, and the API's context "
        "and album.",
        "A play only one source has is kept.",
        "The export's duplicates collapse to one row, the longest listen first.",
        "A counted play is 30 seconds or more and not skipped (`fct_plays.is_counted`)",
        "`fct_sessions` gains `skips`.",
        "A track only the export has is a name-only row of `dim_track`, so every play finds "
        "its track.",
        # "passes 129 dbt checks" until the lookups' answers added six (ADR 0033): 129 is
        # what the build passed at this step. Step 8 gave the count there was until phase 4
        # added `hour_nz`, and now says what it passed at its own step too: the README
        # gives the count there is now.
        "Tested on fake data: the fake export now holds each case, and `make all` passed 129 "
        "dbt checks at this step.",
    ):
        assert piece in step[2], piece
    assert "passes 129" not in phase_3
    assert step[2].endswith(
        "**Done:** the first real build of the whole history ran: a real `make all` passed on "
        "it, every model and every test."
    )
    assert "**Next:**" not in step[2]
    assert "still to come" not in step[2]
    assert "no real `make all` has run" not in step[2]
    # Its three open questions are answered where they were asked, each still ahead of its
    # answer, and each answer ends on the ADR.
    questions = [
        line
        for line in _section(phase_3, "## Open questions").splitlines()
        if line.startswith("- ")
    ]
    for asked, answer in (
        (
            "- What does the export's earliest `ts` look like? That decides the start of "
            "`dim_date`.",
            "it needs no rule of its own. `dim_date` starts on the New Zealand day of the "
            "first play in `stg_plays`",
        ),
        (
            "- Are there exact duplicate plays (same `ts` and track) in the export? Check "
            "during profiling and decide how `stg_plays` handles them.",
            "yes, of two kinds, both rare. Records equal in every field collapse to one row.",
        ),
        (
            "- Does `played_at` mark the start or the end of a play? The union needs the "
            "answer to match plays across the two sources "
            "([phase 2's question](phase-2-duckdb-and-dbt.md#open-questions)).",
            "the end. It lines up with the export's `ts`, which is when a play stopped, and "
            "not with `ts` minus `ms_played`.",
        ),
    ):
        (line,) = [line for line in questions if line.startswith(asked)]
        assert line.startswith(f"{asked} **Answered:** {answer}"), asked
        assert line.count("**Answered:**") == 1
        assert line.endswith(f"([ADR 0032](../adr/{ADR_0032})).")
        # No share and no date of the real export in an answer: those are the ADR's.
        assert "%" not in line and not re.search(r"\d{4}-\d{2}-\d{2}", line)
    # Phase 2 asked the last of them first, and is answered in place too.
    (asked_first,) = [
        line
        for line in _section(_read(PHASE_2), "## Open questions").splitlines()
        if line.startswith("- Does `played_at` mark the start or the end of a play?")
    ]
    assert asked_first.endswith(
        "**Answered** in phase 3: the end, as the export's `ts` is. The session rule is "
        f"unchanged ([ADR 0032](../adr/{ADR_0032}))."
    )

    # data-sources.md: both sources' times are the play's end, and its two questions on
    # the overlap are answered in place, with no share.
    sources = _read("docs/data-sources.md")
    assert _table_row(sources, "Play time") == [
        "Play time",
        "`played_at` (the play's end, to the millisecond)",
        "`ts` (the play's end, to the second)",
    ]
    asked = [
        line
        for line in _section(sources, "## Open questions").splitlines()
        if line.startswith("- ")
    ]
    (end, short) = [line for line in asked if "**Answered:**" in line and ADR_0032 in line]
    assert end.startswith(
        "- Does API `played_at` mark the start or the end of a play? The docs only say when "
        "the track was played."
    )
    assert (
        "**Answered:** the end. I compared the plays both sources have on 2026-12-24, and "
        "`played_at` lines up with the export's `ts`, not with `ts` minus `ms_played`."
    ) in end
    assert short.startswith(
        "- Does the API leave out very short plays that the export keeps? Check the same "
        "way. **Answered:** yes, and skipped plays too, however long they ran."
    )
    assert (
        "So a counted play is 30 seconds or more and not skipped, and every other music "
        "record stays in `fct_plays` uncounted"
    ) in short
    for line in (end, short):
        assert line.count("**Answered:**") == 1
        assert line.endswith(f"([ADR 0032](adr/{ADR_0032})).")
        assert "%" not in line

    # The data model: what `stg_plays` holds, rule by rule, and that the match has no join.
    data_model = _read("docs/data-model.md")
    for said in (
        "`stg_plays` holds the two sources together: the API's plays and the export's music "
        f"records, one row per play ([ADR 0032](adr/{ADR_0032})). The rules:",
        "- **A play both sources have is one row.** An API play and an export record are the "
        "same play when the user and the track ID are the same and the API's `played_at` is "
        "within 1 second of the export's `ts`, either way, exactly 1 second included. Both "
        "times mark the end of the play.",
        "- **A play only one source has is kept.**",
        "- **A record matches at most one play, and a play at most one record.**",
        "- **The export's duplicates collapse.** Records equal in every field become one.",
        "- **Podcasts and audiobooks are filtered out:** a record with no track URI is not a "
        "music play.",
        "The match has no join: the two sources are put one under the other and window "
        "functions look along each user's plays of one track, in time order. The union is "
        f"built and tested on fake data. {UNION_ON_REAL_DATA}",
        "`stg_plays` reads it: its music records join the API's plays there (phase 3, step "
        f"6, [ADR 0032](adr/{ADR_0032})).",
        "`stg_tracks` reads `raw.plays_export` too, for the tracks only the export has "
        f"([ADR 0032](adr/{ADR_0032})).",
        "Every model above reads the union now: the calendar, the sessions, the facts and "
        "the monthly top tracks cover both sources.",
        # The match's two known limits and the calendar's, in the ADR's words. The line
        # ahead of the two said "both to be checked on the real data at that build" until
        # the build ran: it gives the first one's finding now, as a yes with no number.
        f"Two known limits of the match ([ADR 0032](adr/{ADR_0032})). The first one does "
        "occur in my real history:",
        "- When an API play has two records of the same track within 1 second of it, at "
        "different seconds, the nearer record takes its context, even when that record is a "
        "skip and the other one is the counted play. The count is right either way, and the "
        "playlist may sit on the wrong one of the two rows.",
        "- The match is one round of nearest picks. In a chain, two plays and two records of "
        "one track inside two seconds, a play and a record can both be left unmatched, as "
        "rows of their own.",
        "An export play on a later day than the last sync that was loaded would have no day "
        "here either, and the `relationships` test from `fct_plays.date_nz` would fail the "
        "build.",
    ):
        assert said in data_model, said
    assert UNION_ON_FAKE_DATA not in data_model
    assert "both to be checked on the real data at that build" not in data_model
    # The model's own columns are the ones the doc lists for it, in order.
    (holds,) = [line for line in data_model.splitlines() if line.startswith("`stg_plays` is built")]
    listed = holds.partition("It holds the play only: ")[2].partition(". ")[0]
    assert _names_in(listed) == _staging_columns("stg_plays")
    # No doc still says the union, or its answers, are to come.
    for path in _non_adr_docs():
        if "retros" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for stale in (
            "the union of the two sources in `stg_plays` are still to come",
            "the union has to revisit",
            "`played_at` is still open",
            "No model reads `raw.plays_export` yet",
        ):
            assert stale not in text, f"{path.relative_to(ROOT)}: {stale}"

    # The README and the architecture: built, how, and that the first real build has run,
    # in the same words as the ADR. Each said, in the ADR's words, that it was still to come.
    run_it = _section(_read("README.md"), "## Run it")
    (union,) = [line for line in run_it.splitlines() if line.startswith("The union of the two")]
    assert union.startswith(
        "The union of the two sources is built (phase 3): `stg_plays` holds the API's plays "
        "and the export's music records together, one row per play "
        f"([ADR 0032](docs/adr/{ADR_0032}))."
    )
    for piece in (
        "An API play and an export record of the same track within 1 second are one play, "
        "kept with the export's time and listen time and the API's playlist.",
        "a play counts when it ran 30 seconds or more and was not skipped: a skipped or a "
        "short play stays in `fct_plays`, and no count includes it.",
    ):
        assert piece in union, piece
    assert union.endswith(f"It is built and tested on fake data. {UNION_ON_REAL_DATA}")
    assert UNION_ON_FAKE_DATA not in run_it
    # 129 checks and 112 tests until the lookups' answers were read: the fourth raw table
    # brought six tests of its own (ADR 0033), and it is named with the other three. 135
    # checks and 118 tests until `hour_nz` brought four tests of its own (phase 4). 139
    # checks, 122 tests and 17 models until `mart_track_first_play` came with eight tests
    # of its own (phase 4, ADR 0035). 148 checks, 130 tests and 18 models until the sync's
    # six models and their raw table came with 52 tests of their own (phase 4, ADR 0037).
    assert "Since the union, each of them covers both sources." in run_it
    assert (
        "`make build` passes 207 checks on the fake data: 183 tests and the 24 models."
    ) in run_it
    assert "passes 148 checks" not in run_it
    assert "passes 129 checks" not in run_it
    assert "passes 135 checks" not in run_it
    assert "passes 139 checks" not in run_it
    assert (
        "`dbt build` tests the API's three raw tables, the export's and the track lookups'"
    ) in run_it
    assert "the API's two raw tables" not in run_it
    (transform,) = [
        line
        for line in _read("docs/architecture.md").splitlines()
        if line.startswith("5. **Transform.**")
    ]
    for piece in (
        "phase 3, step 6, `stg_plays` reads the export's raw table too, declared as a third "
        "source, and holds the two sources together",
        f"([ADR 0032](adr/{ADR_0032})).",
        "The match is a union and window functions, with no join, so staging's rule stands.",
        "Every model after `stg_plays` covers both sources.",
        "The union is built and tested on fake data, and the first real build of the whole "
        "history has run: a real `make all` passed on it, every model and every test.",
    ):
        assert piece in transform, piece
    assert (
        "the first real build of the whole history is still to come: no real `make all` has "
        "run on it."
    ) not in transform


# What every doc that says phase 3's models are built said beside it, word for word, while
# they had run on fake data only. Both things have happened since, so no doc holds it.
PHASE_3_ON_FAKE_DATA = (
    "The first real build of the whole history and the load of the first real lookups are "
    "still to come."
)
# What each of them says in its place, word for word. The lookups are not all made, so the
# build is said to have passed on the answers saved so far, with no count of them.
PHASE_3_ON_REAL_DATA = (
    "The first real build of the whole history and the load of the first real lookups have "
    "both happened: a real `make all` passed, every model and every test, on the answers "
    "saved so far."
)


# What the README and the architecture say `make compare` does when the marts are older
# than the load.
COMPARE_STOPS_ON_STALE_MARTS = (
    "It stops with no numbers when a play in that window is not in `fct_plays` yet, which is "
    "a `make load` with no `make build` after it, and says to run `make build`."
)


def test_adr_0033_has_the_catalogue_read_the_lookups_and_the_docs_follow_it():
    adr = _read(f"docs/adr/{ADR_0033}")
    assert adr.startswith(
        "# 0033: The catalogue reads the track lookups: the API's copy wins, then a lookup's "
        "answer, then the export's name\n"
    )
    header = _header(ADR_0033)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-24" in header
    # It changes ADR 0032, names it, and says what of it still stands.
    (changes,) = [line for line in header if line.startswith("- **Changes:**")]
    assert changes.startswith(f"- **Changes:** [ADR 0032]({ADR_0032}).")
    assert changes.endswith(
        "The union in `stg_plays`, its key and the rule for a counted play stand."
    )

    # The context: what was fixed already, and the five questions.
    context = _section(adr, "## Context")
    for fact in (
        "The `id` inside the answer can be another one, when Spotify has relinked the track.",
        "An answer carries no fetch time: `raw.tracks` has no `fetched_at`.",
        "Staging has no joins",
        "Which one is kept?",
        "Under which ID is a relinked answer read?",
        "An album can be in the API's plays and in several answers. Which copy is kept?",
        "What becomes of a track with no answer yet, or a not-found one?",
        "Where does a play only the export has get its album?",
    ):
        assert fact in context, fact

    # The decision: the five picks, and how the pick between the sources is built.
    decision = _section(adr, "## Decision")
    for fact in (
        "**1. The API's copy wins, then a lookup's answer, then the export's name.**",
        "- the API's newest copy, when a play the API returned carries the track. `source` is "
        "`api`.",
        "- otherwise the lookup's answer, when Spotify had the track. `source` is `lookup`.",
        "- otherwise the name on the export's newest record, with no ISRC, no length and no "
        "album. `source` is `export`.",
        "The track's credits come from the same copy as its row",
        "**2. A lookup's row is keyed on the ID that was asked for.** That is "
        "`raw.tracks.track_id`, the ID the export's plays carry.",
        "The `id` and the `uri` inside the answer are never read",
        "no row of any model is keyed on the other ID",
        "**3. An album keeps the API's copy, and otherwise one answer's.**",
        "the answer whose file name sorts last is kept",
        "The album's credits come from the same copy as its row.",
        "**4. A track with no answer, or a not-found one, stays a name.**",
        "the test that a track has one primary artist leaves out an `export` track while the "
        "bridge holds nothing for it, and no other track",
        "**5. A play only the export has takes the album of its track, in `fct_plays`.** "
        "`stg_plays` is unchanged: the export gives no album ID, and staging has no joins.",
        "`fct_plays` joins each play to its track in `stg_tracks`, on the track ID",
        "A play the API has keeps the album its own row says, with an export record or "
        "without.",
        "A play of a track that has an album must carry it, and only a play of a track with "
        "no album may have none.",
        "(`union all`), with a number beside each row, `source_rank`: 1 for the API and 2 for "
        "a lookup.",
        "The macro that keeps the newest copy, `keep_newest_copy`, sorts on that number first.",
        "There is no join.",
        "`raw.tracks` is declared as a dbt source, the fourth.",
        "A row read from an answer has no `fetched_at`, in all four models.",
        "so the API's name for an artist wins over a lookup's",
        "A blank name falls back to the export's.",
        "When the kept copy's name is null or blank, the track takes the name its newest "
        "export record gives it, when the export names it, and has no name otherwise.",
        "Every other column stays the kept copy's, and `source` still says whose row it is.",
        "A length of 0 is read as no length.",
        "A found answer is a track whether or not a play points at it.",
    ):
        assert fact in decision, fact

    # Why, with the rule that was not used and the reason.
    why = _section(adr, "## Why")
    for fact in (
        "**Not \"the newest copy wins\".** That is the rule among the API's copies, and it "
        "needs a fetch time on each. An answer has none.",
        "The lookups only ask about tracks the API never carried",
        "**The ID asked for.** It is the ID the plays carry.",
        "**From `stg_tracks`, not `dim_track`.**",
    ):
        assert fact in why, fact
    alternatives = [
        line.partition("**")[2].partition("**")[0]
        for line in _section(adr, "## Alternatives considered").splitlines()
        if line.startswith("- **")
    ]
    assert alternatives == [
        "Add a fetch time to `raw.tracks`",
        "A lookup's answer over the API's copy.",
        "Key a relinked answer on its own `id`.",
        "Join the answers on in an intermediate model.",
        "Fill the album in `stg_plays`.",
        "Leave the play's album empty and reach the album through `dim_track`.",
        "Leave out a found answer no play points at.",
    ]

    # What follows, starting with what had not been done when the ADR was written and has
    # been since: the first real lookups are loaded, and the first real build has run.
    consequences = _section(adr, "## Consequences")
    first = next(line for line in consequences.splitlines() if line.startswith("- "))
    assert first == (
        "- The catalogue is built and tested on fake data. The first real lookups are "
        "loaded, so on my real warehouse `raw.tracks` holds the answers saved so far, and a "
        "track not looked up yet is still a name. The first real build of the whole history "
        "has run: a real `make all` passed, every model and every test, on those answers."
    )
    for stale in (
        "The first real lookups are not loaded yet",
        "`raw.tracks` holds no answer",
        "every track only the export has is still a name",
        "The first real build of the whole history is still to come.",
        "Whether Spotify sends either is not known, and the first real build will show.",
    ):
        assert stale not in adr, stale
    for fact in (
        "`stg_tracks.source` has a third value, `lookup`.",
        "A relinked track is one track here, under the old ID.",
        "the two IDs are not merged. Nothing handles this.",
        "A play only the export has follows its track.",
        # A limit that is not handled, said as a rule and with no number of tracks.
        "A known limit, not handled: a found answer with an empty artist list, or one that "
        "names the same artist twice, would fail the build's tests, loudly.",
        "The first fails the test that a track has one primary artist, and the second the "
        "bridge's key test.",
        "The same shape from the API always would have.",
        # "Whether Spotify sends either is not known, and the first real build will show."
        # until that build ran. What it showed is said of the answers saved so far, with
        # no number of them, and the limit is left standing for the rest.
        "The first real build passed its tests on the answers saved so far, and none of "
        "those answers has an empty artist list or a blank track name.",
        "The limit stands for the answers not fetched yet.",
        "`dbt build` has 6 more tests, all on `raw.tracks`: 118 tests and 17 models, "
        "`PASS=135`.",
    ):
        assert fact in consequences, fact
    # The two tests the limit names are there, by name.
    primary_artist = "assert_dim_track_has_exactly_one_position_0_artist.sql"
    assert (ROOT / "transform" / "tests" / primary_artist).is_file()
    assert "name: bridge_track_artist_key_is_unique" in _read("transform/models/marts/_marts.yml")

    # Nothing real in it: the one date is the day it was written, no other year, no track,
    # no bucket, no address, no share and no em dash.
    assert set(re.findall(r"\d{4}-\d{2}-\d{2}", adr)) == {"2026-12-24"}
    assert set(re.findall(r"\b(?:19|20)\d{2}\b", adr)) == {"2026"}
    assert not re.findall(MONTH_NAME, _prose(adr))
    for banned in ("arn:aws", "backtrack-raw-", "s3://", "http", "%", "\u2014"):
        assert banned not in adr, banned
    assert not re.search(r"/Users/|/home/", adr)
    assert not re.search(r"[A-Za-z0-9]{22}", adr.replace(ADR_0033, "").replace(ADR_0032, ""))
    assert "notion" not in adr.lower()

    # ADR 0032 points here from the last line of its header, with what changed and what
    # still stands, and no other ADR does. Its two lines on the album say so in place.
    # ADR 0036 put a pointer below it since, and its test reads that line.
    older = _header_before_adr_0036(ADR_0032)
    assert older[-1] == ADR_0033_POINTER + (
        "A track only the export has is no longer always a name: with a found lookup answer "
        "it has its ISRC, its length, its album and its artists, and its rows in the bridges. "
        "`stg_tracks.source` is `api`, `lookup` or `export`. A play only the export has "
        "carries the album of its track in `fct_plays`, and the test that a play's album "
        "matches its track's leaves no play out. The union, its key and the rule for a "
        "counted play stand."
    )
    pointed = sorted(
        path.name
        for path in (ROOT / "docs" / "adr").glob("0*.md")
        if any(line.startswith(ADR_0033_POINTER) for line in _header(path.name))
    )
    assert pointed == [ADR_0032]
    union_adr = _read(f"docs/adr/{ADR_0032}")
    for said in (
        f"Changed by [ADR 0033]({ADR_0033}): that play now carries the album of its track in "
        "`fct_plays`, and the album test leaves no play out.",
        # "and the first real lookups are not loaded yet." until they were.
        f"The models read them now ([ADR 0033]({ADR_0033})), and the first real lookups are "
        "loaded. A track not looked up yet still has no album and no artists.",
    ):
        assert said in union_adr, said
    assert "the first real lookups are not loaded yet" not in union_adr

    # The index lists it. It was the last line until ADR 0034 was written, which follows
    # it, then ADR 0035, ADR 0036 and ADR 0037 after that, whose test reads the last.
    index = [line for line in _read(ADR_INDEX).splitlines() if line.startswith("- [")]
    assert index[-6] == (
        f"- [0033]({ADR_0033}): the catalogue's staging models read the track lookups' found "
        "answers. The API's copy of a track wins, then a lookup's answer, then the export's "
        "name, and a lookup's row is keyed on the ID that was asked for."
    )

    # The phase 3 spec: step 8 is built, on fake data, and its first real build, which was
    # next, has run, on the first real lookups.
    step = _table_row(_section(_read(PHASE_3), "## Scope"), "8")
    assert step[1] == "Marts rebuilt"
    assert step[2].startswith("The marts from phase 2, rebuilt on the whole history:")
    for piece in (
        "**Built:** the catalogue's four staging models read the lookups' found answers in "
        "`raw.tracks`",
        "under the ID that was asked for.",
        "The API's copy of a track wins, then a lookup's answer, then the export's name "
        f"([ADR 0033](../adr/{ADR_0033})).",
        "A play only the export has takes the album of its track in `fct_plays`.",
        "A track with no answer yet, or a not-found one, stays a name-only row of `dim_track` "
        "with no bridge rows, and no test fails on it.",
        "`make compare` (`ingestion/compare_sources.py`) prints, for the window both sources "
        "cover, how many plays both have, how many only the API has and how many only the "
        "export has, counted and not counted apart.",
        "It prints counts and shares only, and writes nothing.",
        # "passes 135 dbt checks" until phase 4's `hour_nz` moved the count on: the step
        # says what it passed when it was built, as step 6 does.
        "Tested on fake data: `make all` passed 135 dbt checks at this step.",
    ):
        assert piece in step[2], piece
    assert "passes 135 dbt checks" not in step[2]
    assert step[2].endswith(
        "**Done:** the first real lookups are loaded, and the first real build of the whole "
        "history ran: a real `make all` passed, every model and every test, on the answers "
        "saved so far. The real marts reach back to the export's first play."
    )
    assert "**Next:**" not in step[2]
    assert "still to come" not in step[2]
    assert "no real `make all` has run" not in step[2]
    assert (ROOT / "ingestion" / "compare_sources.py").is_file()

    # The data model: the rules, the three sources of a track, and the album on the fact.
    data_model = _read("docs/data-model.md")
    for said in (
        "All four read the track lookups' found answers in `raw.tracks` as well "
        f"([ADR 0033](adr/{ADR_0033})).",
        "- **The API's copy wins, then a lookup's answer, then the export's name.**",
        "- **A lookup's row is keyed on the ID that was asked for,** `raw.tracks.track_id`",
        "- **An album keeps the API's copy too.**",
        "- **A track and its credits come from one copy, and so do an album and its "
        "credits,**",
        "`source` is `api` for a track the API has returned, `lookup` for a track read from a "
        "lookup's answer and `export` for a track known only by the name the export gives it.",
        "`album_id` is the play's own for a play the API has, and its track's for a play only "
        "the export has, since the export gives no album ID",
        "When the kept copy's name is null or blank, as in an answer for a track Spotify has "
        "pulled, the track takes the name its newest export record gives it, if the export "
        "names it, and has no name otherwise.",
        "That is every model of phase 3, built and tested on fake data. "
        f"{PHASE_3_ON_REAL_DATA}",
        # "The first real lookups are not loaded yet, so on my real warehouse every track
        # only the export has is still a name." until they were loaded.
        "This is built and tested on fake data. The first real lookups are loaded: on my "
        "real warehouse a track only the export has that has a found answer is read from "
        "it, and one not looked up yet is still a name (`stg_tracks.source` is `export`).",
    ):
        assert said in data_model, said
    assert PHASE_3_ON_FAKE_DATA not in data_model
    assert "The first real lookups are not loaded yet" not in data_model

    # The README and the architecture: built, on fake data, with `make compare`, and what
    # has happened on real data since, in the same words. Each said, in the same words, that
    # it was still to come.
    run_it = _section(_read("README.md"), "## Run it")
    (rebuilt,) = [line for line in run_it.splitlines() if line.startswith("The marts are rebuilt")]
    for piece in (
        "The marts are rebuilt on both sources and the lookups (phase 3):",
        f"([ADR 0033](docs/adr/{ADR_0033})).",
        "A track with no answer yet, or one Spotify didn't have, stays a name with no album "
        "and no artists.",
        "`make compare` prints how the two sources compare in the window both cover",
        "opened read-only, and prints counts and shares only: no track, no ID and no date.",
        COMPARE_STOPS_ON_STALE_MARTS,
    ):
        assert piece in rebuilt, piece
    assert rebuilt.endswith(
        f"That is every model of phase 3, built and tested on fake data. {PHASE_3_ON_REAL_DATA}"
    )
    assert PHASE_3_ON_FAKE_DATA not in run_it
    assert (
        "make compare    # how the two sources compare where they overlap, in counts and "
        "shares (reads the warehouse `make build` built, writes nothing)"
    ) in run_it
    (transform,) = [
        line
        for line in _read("docs/architecture.md").splitlines()
        if line.startswith("5. **Transform.**")
    ]
    for piece in (
        "Since step 8 the catalogue's four staging models read the track lookups' found "
        "answers too, in `raw.tracks`, declared as a fourth source",
        f"A play only the export has takes the album of its track in `fct_plays` "
        f"([ADR 0033](adr/{ADR_0033})).",
        "`make compare` (`ingestion/compare_sources.py`) prints how the two sources compare in "
        "the window both cover, from the first play the API has to the last play the export "
        "has",
        "opened read-only, and prints counts and shares only.",
        COMPARE_STOPS_ON_STALE_MARTS,
        f"That is every model of phase 3, built and tested on fake data. {PHASE_3_ON_REAL_DATA}",
    ):
        assert piece in transform, piece
    assert PHASE_3_ON_FAKE_DATA not in transform
    # The stop the docs describe is the one the command makes, in its own words.
    from ingestion import compare_sources

    assert compare_sources.STALE == (
        "The marts are older than the load: a play in the overlap is not in fct_plays. "
        "Run `make build`, then `make compare` again."
    )

    # The target the docs name is the Makefile's, and it runs the module the docs name.
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "\ncompare: ## " in makefile
    assert "\t$(PY) -m ingestion.compare_sources\n" in makefile
    # The phase line stayed at 3 until the first real build, which is what finished the
    # phase. It has run, so the line has moved to 4.
    assert "**Current phase: 4 (dashboard).**" in _read("CLAUDE.md")
    assert "**Current phase: 3 (export backfill).**" not in _read("CLAUDE.md")


def test_the_docs_list_hour_nz_on_stg_plays_and_fct_plays_and_say_hours_are_new_zealand_hours():
    """Phase 4: `stg_plays` works out `hour_nz` beside `date_nz`, and `fct_plays` carries it."""
    data_model = _read("docs/data-model.md")
    lines = data_model.splitlines()

    # The two column lists: the model's own columns, the hour straight after the day.
    (staged,) = [line for line in lines if line.startswith("`stg_plays` is built:")]
    (fact,) = [line for line in lines if line.startswith("- `fct_plays` has one row")]
    for line, opening, columns in (
        (staged, "It holds the play only:", _staging_columns("stg_plays")),
        (fact, "Its columns: ", _marts_columns("fct_plays")),
    ):
        listed = _names_in(line.partition(opening)[2].partition(".")[0])
        assert listed == columns
        assert len(listed) == 15
        assert listed[:5] == ["user_id", "played_at", "date_nz", "hour_nz", "track_id"]
    # And what the column is, where each list is.
    assert (
        "`date_nz` is the play's day in New Zealand, and `hour_nz` its hour of the day there, "
        "from 0 to 23."
    ) in staged
    assert (
        "`hour_nz` is the hour of the day in New Zealand, from 0 to 23, carried from "
        "`stg_plays` as it is: the dashboard's listening clock counts plays by it."
    ) in fact

    # The star schema draws it on fct_plays, under the day, and on no other table.
    entities = dict(
        re.findall(r"^ {4}(\w+) \{\n(.*?)^ {4}\}", _er_diagram(data_model), re.DOTALL | re.M)
    )
    drawn = [line.strip() for line in entities["fct_plays"].splitlines()]
    assert drawn == FCT_PLAYS_DRAWN
    assert drawn[drawn.index("date date_nz FK") + 1] == "int hour_nz"
    assert [name for name, body in entities.items() if "hour_nz" in body] == ["fct_plays"]

    # Conventions: worked out in staging beside the day, and still no local-time timestamp.
    conventions = _section(data_model, "## Conventions").splitlines()
    (timestamps,) = [line for line in conventions if line.startswith("- Timestamps in UTC")]
    assert timestamps == (
        "- Timestamps in UTC, with no local-time timestamp columns. `date_nz`, the "
        "Pacific/Auckland day, is worked out once in staging and joins to `dim_date`. "
        "`hour_nz`, the Pacific/Auckland hour of the day from 0 to 23, is worked out beside "
        "it, and `fct_plays` carries it. It is a whole number, not a timestamp. Other time "
        "zones wait until there's more than one user."
    )

    # The README's line on time, and the dashboard plan's: hours are New Zealand hours.
    readme = _section(_read("README.md"), "## Data model").splitlines()
    (on_time,) = [line for line in readme if line.startswith("- Timestamps are UTC.")]
    assert on_time == (
        "- Timestamps are UTC. `date_nz` is the play's day in New Zealand and joins to "
        "`dim_date`. `hour_nz` is its hour of the day there, from 0 to 23."
    )
    plan = _read("dashboard/README.md")
    picker = _bullet(_section(plan, "## Rules for every page"), "One period picker.")
    assert picker.endswith(
        " Days are NZ days (`date_nz`), hours are NZ hours (`hour_nz`), and weeks start on "
        "Monday."
    )
    habits = _table_row(_section(plan, "## Pages"), "Habits")
    assert "the listening clock (day of week by hour, in NZ time)" in habits[2]

    # ADR 0024, which decided what `stg_plays` holds, is a dated record: its list of columns
    # was not changed for this one, which follows its rule and changes no grain or key.
    assert "hour_nz" not in _read(f"docs/adr/{ADR_0024}")

    # No doc still gives the build's count from before the column's four tests as today's.
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        for stale in (
            "passes 135 checks",
            "passes 135 dbt checks",
            "118 tests and the 17 models",
            "`PASS=135`",
            "PASS=135 ",
        ):
            assert stale not in text, f"{path.relative_to(ROOT)}: {stale}"


# ADR 0034: ingestion/ has one folder per source, and what they share stays in the root.

INGESTION_LAYOUT = {
    "": ["__init__.py", "raw_zone.py", "zones.py", "raw_bucket.py", "raw_files.py", "load.py"]
    + ["fake.py", "warehouse_path.py", "compare_sources.py"],
    "api": ["__init__.py", "auth.py", "sync_recently_played.py", "lambda_handler.py"]
    + ["load_api.py", "fake_api.py"],
    "export": ["__init__.py", "fake_export.py", "upload_export.py", "load_export.py"],
    "lookups": ["__init__.py", "enrich_tracks.py", "load_tracks.py", "fake_tracks.py"],
}


def _ingestion_files() -> list[str]:
    """Every Python file the layout names, as a path from the repo's root, sorted."""
    return sorted(
        "/".join(part for part in ("ingestion", folder, name) if part)
        for folder, names in INGESTION_LAYOUT.items()
        for name in names
    )


def test_ingestion_has_one_folder_per_source_and_no_other_python_file():
    # On disk: every .py file under ingestion/, at any depth, so a stray file that git
    # doesn't track yet is seen too. Sorted, because a folder's order differs by machine.
    folder = ROOT / "ingestion"
    on_disk = sorted(path.relative_to(ROOT).as_posix() for path in folder.rglob("*.py"))
    assert on_disk == _ingestion_files()
    assert len(on_disk) == 23

    # In git: the same files and no other, of any kind.
    listed = subprocess.run(
        ["git", "ls-files", "ingestion"], cwd=ROOT, capture_output=True, text=True, check=True
    )
    assert sorted(listed.stdout.split()) == _ingestion_files()

    # Three folders and no more, and no folder inside a folder.
    folders = sorted(
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*")
        if path.is_dir() and path.name != "__pycache__"
    )
    assert folders == ["api", "export", "lookups"]


def test_each_folder_of_ingestion_is_a_package_that_holds_a_docstring_and_no_code():
    import ast
    import importlib

    for source in ("api", "export", "lookups"):
        tree = ast.parse(_read(f"ingestion/{source}/__init__.py"))
        assert len(tree.body) == 1 and ast.get_docstring(tree), source
    # Each file is imported under its folder's name, and from the place the layout gives
    # it: a name that found some other file would be a second copy of the module.
    for path in _ingestion_files():
        dotted = path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
        module = importlib.import_module(dotted)
        assert Path(module.__file__).resolve() == ROOT / path, dotted


# The nine files that moved, and the two that were split with the API's part of each
# moved into `api/` under the old name: each by the name it had in the flat folder.
MOVED_MODULES = [
    name.removesuffix(".py")
    for folder, names in INGESTION_LAYOUT.items()
    if folder
    for name in names
    if name != "__init__.py"
]
# `ingestion.<name>` in an import or a command, and `ingestion/<name>.py` as a file.
OLD_PATH = re.compile(r"\bingestion[./](" + "|".join(MOVED_MODULES) + r")\b")
# An import of names from the root: all on one line, or a list in brackets over several.
FROM_THE_ROOT = re.compile(r"\bfrom[ \t]+ingestion[ \t]+import[ \t]*(\([^)]*\)|[^\n]*)")


def _old_paths_in(text: str) -> list[str]:
    """Every place a text names a moved file as it was named in the flat folder.

    Two spellings: the path itself, dotted or slashed, and an import of the name from the
    root, alone or in a list (`from ingestion import a, b`), where no path is spelled. A
    name imported from its folder, or a file that stayed in the root, is not one.
    """
    found = [match.group(0) for match in OLD_PATH.finditer(text)]
    # A line that ends in a backslash carries on, so it is read as one line.
    for match in FROM_THE_ROOT.finditer(text.replace("\\\n", " ")):
        names = re.sub(r"#[^\n]*", "", match.group(1)).strip("()")
        for part in names.split(","):
            # The name itself: before any `as`, and before what closes a code span in a doc.
            name = re.match(r"\s*(\w*)", part).group(1)
            if name in MOVED_MODULES:
                found.append(f"from ingestion import {name}")
    return found


def test_no_tracked_file_names_a_moved_file_by_its_old_path():
    assert len(MOVED_MODULES) == 11
    # The check can tell an old path from a new one and from a file that stayed. The old
    # spellings are put together here, so this file doesn't hold one either.
    root = "ingestion"
    for old in (".auth", "/load_export.py", ".enrich_tracks", ".lambda_handler.handler"):
        assert _old_paths_in(root + old), old
    for kept in ("ingestion.api.auth", "ingestion/export/load_export.py", "ingestion.zones"):
        assert not _old_paths_in(kept), kept
    # The two files that were split: each spelling of the old file is caught, and the
    # runner in the root and the API's part in `api/` are not.
    for name, runner in (("load_api", "load"), ("fake_api", "fake")):
        assert _old_paths_in(f"{root}/{name}.py") == [f"{root}/{name}"]
        assert _old_paths_in(f"$(PY) -m {root}.{name}") == [f"{root}.{name}"]
        assert _old_paths_in(f"from {root}.{name} import main") == [f"{root}.{name}"]
        assert _old_paths_in(f"from {root} import {name}") == [f"from ingestion import {name}"]
        for kept in (
            f"{root}/{runner}.py",
            f"$(PY) -m {root}.{runner}",
            f"from {root} import {runner}",
            f"{root}/api/{name}.py",
            f"{root}.api.{name}",
            f"from {root}.api import {name}",
        ):
            assert not _old_paths_in(kept), kept
    # An import from the root spells no path, and is caught for each of the eleven: alone,
    # under another name, inside a longer list, in a list over several lines, on a line
    # that carries on, indented, and in a doc's code span.
    for name in MOVED_MODULES:
        for names in (
            name,
            f"{name} as other",
            f"zones, {name}",
            f"{name}, raw_zone",
            f"(\n    raw_files,\n    {name},  # a comment\n)",
            f"zones, \\\n    {name}",
        ):
            for written in (f"from {root} import {names}", f"    from {root}  import {names}`."):
                assert _old_paths_in(written) == [f"from ingestion import {name}"], written
    # What is true today is not caught: the root's own files, and a moved file imported
    # from its folder.
    for true in (
        "from ingestion import zones",
        "from ingestion import compare_sources, load, warehouse_path",
        "from ingestion import fake as make_fake",
        "from ingestion import raw_bucket, raw_zone",
        "from ingestion import (\n    raw_files,\n    raw_zone,\n)",
        "from ingestion.api import fake_api, load_api",
        "from ingestion.export import upload_export",
        "from ingestion.api import sync_recently_played as sync",
        "from ingestion.lookups import fake_tracks, load_tracks",
        "from ingestion import zones\nfrom ingestion.export import fake_export",
        "`make load` runs the loader. An import names the folder.",
    ):
        assert not _old_paths_in(true), true

    tracked = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split("\n")
    read = 0
    for name in sorted(filter(None, tracked)):
        path = ROOT / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        read += 1
        assert not _old_paths_in(text), f"{name}: {_old_paths_in(text)[0]}"
    assert read > 100


# The function's six files (ADR 0034). The import rule below leaves them alone: they are
# deployed as they are, and a change to one needs a new zip.
DEPLOYED_FILES = [
    "ingestion/__init__.py",
    "ingestion/api/__init__.py",
    "ingestion/api/auth.py",
    "ingestion/api/lambda_handler.py",
    "ingestion/api/sync_recently_played.py",
    "ingestion/raw_zone.py",
]
# The two files that were split, where the API's part of each is now.
API_ONLY = ["ingestion/api/fake_api.py", "ingestion/api/load_api.py"]


def _imports_below_the_top(source: str) -> list[int]:
    """The line of every import of an `ingestion` module that is not at the top of a file.

    The top is the docstring and then the imports, one after another, before any other
    statement. An import inside a function, under `if TYPE_CHECKING:` or under
    `if __name__ == "__main__":` is below it.
    """
    import ast

    def of_ingestion(node: ast.AST) -> bool:
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            return node.level > 0 or module == "ingestion" or module.startswith("ingestion.")
        if isinstance(node, ast.Import):
            return any(alias.name.split(".")[0] == "ingestion" for alias in node.names)
        return False

    tree = ast.parse(source)
    body = tree.body[1:] if ast.get_docstring(tree) is not None else tree.body
    top = []
    for node in body:
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            break
        top.append(node)
    return sorted(
        node.lineno
        for node in ast.walk(tree)
        if of_ingestion(node) and not any(node is each for each in top)
    )


def test_every_import_of_an_ingestion_module_is_at_the_top_of_its_file():
    # The rule can tell the top of a file from each place an import can hide.
    top = '"""A docstring."""\n\nimport os\n\nfrom ingestion import zones\n'
    assert _imports_below_the_top(top) == []
    # An import of something else, inside a function, is not this rule's business.
    assert _imports_below_the_top(top + "\n\ndef late():\n    import json\n") == []
    for hidden in (
        "def late():\n    from ingestion.export import load_export\n",
        "def late():\n    import ingestion.zones\n",
        "def late():\n    from . import zones\n",
        "if TYPE_CHECKING:\n    from ingestion.lookups.load_tracks import Counted\n",
        'if __name__ == "__main__":\n    from ingestion.load import main\n',
        "try:\n    from ingestion import raw_files\nexcept ImportError:\n    raise\n",
        "LIMIT = 1\nfrom ingestion import raw_bucket\n",
    ):
        assert len(_imports_below_the_top(f"{top}\n{hidden}")) == 1, hidden

    # The six deployed files are the Makefile's list, and every other file is held to it.
    sources = re.search(r"^LAMBDA_SOURCES := (.*\\\n.*)$", _read("Makefile"), re.MULTILINE)
    assert sorted(sources.group(1).replace("\\\n", " ").split()) == DEPLOYED_FILES
    held = [name for name in _ingestion_files() if name not in DEPLOYED_FILES]
    assert len(held) == 17
    for name in held:
        assert _imports_below_the_top(_read(name)) == [], name


def test_no_file_of_ingestion_uses_a_relative_import():
    # The rules below follow an import by the module it names. `from ..export import x`
    # names none, so it would pass every one of them. No file has one, the function's
    # six files included.
    from test_package import relative_imports

    assert len(_ingestion_files()) == 23
    for name in _ingestion_files():
        relative = relative_imports(ROOT / name)
        assert not relative, (
            f"{name}: line {relative[0]} is a relative import, which the import rules can't "
            "follow. Spell the module out from `ingestion`."
        )


def _in_a_cycle(imports: dict[str, set[str]]) -> list[str]:
    """The files that can't be imported before a file they import: a cycle, and what needs it.

    A file that imports nothing still waiting is taken out, again and again. A file in a
    cycle is never taken out, and neither is a file that imports one.
    """
    waiting = {name: set(needs) - {name} for name, needs in imports.items()}
    while True:
        free = [name for name, needs in waiting.items() if not needs & waiting.keys()]
        if not free:
            return sorted(waiting)
        for name in free:
            del waiting[name]


def test_no_file_of_ingestion_imports_a_file_that_imports_it():
    # Every import counts, wherever it is in its file: one inside a function hides a
    # cycle from Python, and is still one.
    from test_package import ingestion_imports

    assert _in_a_cycle({"a": {"b"}, "b": {"c"}, "c": set()}) == []
    assert _in_a_cycle({"a": {"b"}, "b": {"a"}, "c": set(), "d": {"c"}}) == ["a", "b"]

    imports = {name: ingestion_imports(ROOT / name) for name in _ingestion_files()}
    assert _in_a_cycle(imports) == []
    # And nothing imports a runner. `python -m` runs each under the name `__main__`, so
    # an import of one would make a second copy of it.
    for name, needs in imports.items():
        assert not needs & {"ingestion/load.py", "ingestion/fake.py"}, name


def test_the_apis_loader_and_its_fake_hold_only_the_apis_part():
    from test_package import ingestion_imports

    # What all three sources share, which is neither runner: `make load` and `make fake`
    # call the sources' parts, and no part calls them back.
    shared = {
        name
        for name in _ingestion_files()
        if name.count("/") == 1 and name not in ("ingestion/load.py", "ingestion/fake.py")
    }
    for name in API_ONLY:
        # Nothing of the export's and nothing of the lookups': a shared name comes from
        # the root, and the sync's own settings from the sync beside it.
        imported = ingestion_imports(ROOT / name)
        assert imported <= shared | set(DEPLOYED_FILES), (name, sorted(imported))
        # Neither can be run by itself: the two runners are the only way in.
        assert "__main__" not in _read(name), name
    # And neither the export nor the lookups import the API's part.
    others = [
        name
        for name in _ingestion_files()
        if name.startswith(("ingestion/export/", "ingestion/lookups/"))
    ]
    assert len(others) == 8
    for name in others:
        assert not ingestion_imports(ROOT / name) & set(API_ONLY), name


def test_what_every_loader_shares_imports_no_loader_and_no_runner():
    # ADR 0034: the three modules split out of the old loader import no source's part
    # and neither runner, so a loader can import them and nothing comes back round.
    from test_package import ingestion_imports

    never = {"ingestion/load.py", "ingestion/fake.py", *API_ONLY} | {
        name
        for name in _ingestion_files()
        if name.startswith(("ingestion/export/", "ingestion/lookups/"))
    }
    assert len(never) == 12
    for name in ("ingestion/zones.py", "ingestion/raw_bucket.py", "ingestion/raw_files.py"):
        imported = ingestion_imports(ROOT / name)
        assert not imported & never, (name, sorted(imported & never))


def test_adr_0034_records_the_layout_and_the_docs_describe_it():
    adr = _read(f"docs/adr/{ADR_0034}")
    assert adr.startswith(
        "# 0034: `ingestion/` has one folder per source, and what they share stays in the root\n"
    )
    assert "- **Status:** accepted" in _header(ADR_0034)
    for heading in ("## Context", "## Decision", "## Alternatives considered", "## Consequences"):
        assert f"\n{heading}\n" in adr, heading

    # The layout it draws is the one on disk, file for file.
    drawn = adr.split("```\n", 1)[1].split("```", 1)[0].splitlines()
    assert drawn[0] == "ingestion/"
    layout = {}
    for line in drawn[1:]:
        # A line of the root's files, or a folder's name and then its files.
        first, *rest = line.split()
        if first.endswith("/"):
            layout[first.removesuffix("/")] = rest
        else:
            layout[""] = [first, *rest]
    assert layout == INGESTION_LAYOUT

    decision = _section(adr, "## Decision")
    for piece in (
        "**One folder per source, and what all three share stays in the root.**",
        "no file was renamed, no file was split",
        "Two files of the root were split afterwards",
        "every function, class and constant keeps its name and its body.",
        "`tests/` keeps its flat layout.",
    ):
        assert piece in decision, piece
    alternatives = _section(adr, "## Alternatives considered")
    for piece in (
        "with the sync's files left in the root.",
        "no `terraform apply` would be needed",
        "**Leave it flat.**",
    ):
        assert piece in alternatives, piece
    consequences = _section(adr, "## Consequences")
    for piece in (
        "one `terraform apply`, which is to follow the merge.",
        "destroys nothing",
        "is caught up by the next one: every run saves the last 50 plays "
        "([ADR 0006](0006-sync-keeps-no-cursor.md)).",
        "Every `make` target keeps its name, its flags and its output.",
        "Since the split, `make load` and `make fake` run the two runners (below).",
        "`load_api.py` ran the whole of `make load`",
        "`fake_api.py` ran the whole of `make fake`",
        "a runner in the root, `load.py` and `fake.py`, and the API's own part in `api/`",
        "`make load` and `make fake` run the runners, and print what they printed.",
        "the split needs no `terraform apply`.",
        "no file imports a file that imports it, and every import is at the top of its file.",
    ):
        assert piece in consequences, piece
    # The split is done, so nothing is left for a next pull request.
    assert "next pull request" not in adr
    for shared in ("zones.py", "raw_bucket.py", "raw_files.py"):
        assert f"`{shared}`" in consequences, shared
    # It doesn't say the apply has happened: that is a later, live step.
    assert not re.search(r"\b(was|is|has been) applied\b", adr)

    # The handler it names is the one Terraform sets and the module's real name.
    from ingestion.api import lambda_handler

    entry = f"{lambda_handler.__name__}.{lambda_handler.handler.__name__}"
    assert f"`{entry}`" in consequences
    assert f'handler = "{entry}"' in _read("infra/modules/sync/sync_function.tf")

    # The index lists it, and the three docs that draw the repo's folders say the same. It
    # was the last line until ADR 0035 came after it, and then ADR 0036 and ADR 0037.
    index = [line for line in _read(ADR_INDEX).splitlines() if line.startswith("- [")]
    assert index[-2].startswith(f"- [0037]({ADR_0037}): ")
    assert index[-3].startswith(f"- [0036]({ADR_0036}): ")
    assert index[-4].startswith(f"- [0035]({ADR_0035}): ")
    assert index[-5] == (
        f"- [0034]({ADR_0034}): `ingestion/` has one folder per source, `api/` for the sync "
        "and the API's loader and fake, `export/` and `lookups/`, and what all three share "
        "stays in the root. A move only: "
        "the Lambda function's handler path gains `api`, and every `make` target is as it was."
    )
    map_line = (
        "ingestion/     Python loaders, one folder per source (api/, export/, lookups/), "
        "with what they share in the root"
    )
    assert map_line in _section(_read("CLAUDE.md"), "## Folder map").splitlines()
    assert map_line in _section(_read("README.md"), "## Repo layout").splitlines()
    architecture = _read("docs/architecture.md")
    (paragraph,) = [
        line for line in architecture.splitlines() if line.startswith("The loaders are in")
    ]
    assert f"one folder per source ([ADR 0034](adr/{ADR_0034}))" in paragraph
    for piece in (
        "`api/` is the sync",
        "The API's part of the load (`load_api.py`) and its fake (`fake_api.py`) are in `api/` "
        "too: they run on my laptop only and are not in the zip.",
        "`export/` is the fake export, the uploader and the export's part of the load.",
        "`lookups/` is the track lookups, their part of the load and their fake answers.",
        "What all three share stays in the root",
    ):
        assert piece in paragraph, piece
    for name in INGESTION_LAYOUT[""][1:]:
        assert f"`{name}`" in paragraph, name


def test_the_docs_say_how_the_dashboard_is_built_and_opened():
    # Phase 4's first build step: the Evidence project, `make dashboard-build` and
    # `make dashboard`. Each doc that describes the dashboard says what is built so far,
    # names the two targets with their switches, and says what the build never does.
    makefile = _read("Makefile")
    (port,) = re.findall(r"^DASHBOARD_PORT \?= (\d+)$", makefile, re.MULTILINE)
    address = f"http://127.0.0.1:{port}"
    for switch in ("REFRESH", "PHONE"):
        assert f'if [ "$({switch})" = "1" ]; then' in makefile, switch

    # CLAUDE.md's Commands block: the two lines after `make all`. They were the last until
    # `make detail-shape` came after them, and its own test reads its line.
    instructions = _read("CLAUDE.md")
    block = _section(instructions, "## Commands").split("```bash\n", 1)[1].split("```")[0]
    assert block.splitlines()[-4:-1] == [
        "make all       # load + build",
        "make dashboard-build  # build the dashboard's static site in dashboard/build from the "
        "warehouse `make load` fills (the first run installs the Node packages from the lock "
        "file)",
        "make dashboard  # build the dashboard, then serve it on this laptop only; `REFRESH=1` "
        "runs `make all` first, `PHONE=1` serves it to the home network",
    ]
    assert instructions.count("make dashboard-build") == 1
    assert instructions.count("make dashboard ") == 1
    # Each target has help text in the Makefile itself.
    for target in ("dashboard-build", "dashboard"):
        (line,) = [line for line in makefile.splitlines() if line.startswith(f"{target}:")]
        assert " ## build the dashboard" in line, target

    # The README: the two commands in the block, and a paragraph on what is built.
    readme = _read("README.md")
    run_it = _section(readme, "## Run it")
    commands = run_it.split("```bash\n", 1)[1].split("```")[0].splitlines()
    assert (
        "make dashboard-build  # build the dashboard's static site in dashboard/build from that "
        "warehouse (needs Node 24; the first run installs the Node packages)"
    ) in commands
    assert (
        f"make dashboard  # build the dashboard, then serve it at {address} (REFRESH=1 runs "
        "make all first, PHONE=1 serves it to the home network)"
    ) in commands
    (built,) = [
        line for line in run_it.splitlines() if line.startswith("The dashboard's pages")
    ]
    for piece in (
        "The dashboard's pages are built (phase 4): an Evidence project in `dashboard/` "
        "with the Overview page, the Charts page, the Habits page, the Data health page, and "
        "a detail page each for an artist, a song and a playlist.",
        "A detail page shows one artist, song or playlist for all time: the one its address "
        "asks for, or the most played one. Each name on the Overview and the Charts page "
        "links to its own, wherever it has one.",
        "The Charts page ranks songs, artists, albums and playlists, each in a tab of its "
        "own: a top 15 with rank movement, covers, share and a trend, the top 4 over time and "
        "the number one of every month.",
        "The Habits page shows how I listen: session totals, the busiest hour and day, the "
        "listening clock, every day for a year, where plays start, how long sessions last and "
        "skips.",
        "It needs Node 24 and npm.",
        "`make dashboard-build` builds a static site in `dashboard/build` from the warehouse "
        "`make build` reads, and stops if there is no warehouse yet.",
        "The first run installs the Node packages from the lock file",
        f"([ADR 0030](docs/adr/{ADR_0030}))",
        f"serves it on this laptop only, at `{address}`, until Ctrl-C.",
        "`make dashboard REFRESH=1` runs `make all` first and stops if it fails.",
        "`make dashboard PHONE=1` serves it to the home network and prints the address to "
        "open on a phone: the site has no login, so anyone on that network can open it.",
        "[dashboard/README.md](dashboard/README.md)",
        " Data health shows whether the sync kept up, the possible gaps, the playlists with "
        "no name, whether playlist answers are still being saved and how the last dbt build "
        "went, and checks that the rows the site was built with match the marts.",
    ):
        assert piece in built, piece
    # What the Data health page checks is the site's rows against the marts. No doc says
    # it checks that the pages count right: it does not run a page's own queries.
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        assert "pages count what the marts hold" not in text, path.relative_to(ROOT)

    # The dashboard plan: what is built so far, then how it is built and opened.
    plan = _read("dashboard/README.md")
    headings = re.findall(r"^## (.+)$", plan, re.MULTILINE)
    assert headings[:3] == ["Built so far", "How it is built and opened", "Rules for every page"]
    so_far = _section(plan, "## Built so far")
    assert so_far.strip().startswith(
        "Four pages in the header and three detail pages, and the two pickers."
    )
    assert _table_row(so_far, "Overview")[1] == "`pages/index.md`"
    assert _table_row(so_far, "Charts")[1] == "`pages/charts.md`"
    assert _table_row(so_far, "Habits")[1] == "`pages/habits.md`"
    assert _table_row(so_far, "Data health")[1] == "`pages/data-health.md`"
    assert '"Data to" the last day of `dim_date`' in so_far
    assert _table_row(so_far, "Artist")[1] == "`pages/artist.md`"
    assert _table_row(so_far, "Song")[1] == "`pages/song.md`"
    assert _table_row(so_far, "Playlist")[1] == "`pages/playlist.md`"
    assert "The detail pages are not built yet." not in plan
    assert (
        "The three detail pages have no link there, and Charts is the one marked on them: each "
        "is opened by its address, and has the list of its kind to pick from. Every artist, song "
        "and playlist named on the Overview and on the Charts page is a link to its detail page."
    ) in so_far
    assert "are not built yet" not in so_far.split("How the pages count:")[0].split("|\n\n")[-1]
    assert "Habits and the detail pages" not in so_far
    how = _section(plan, "## How it is built and opened")
    for piece in (
        "It needs Node 24 and npm.",
        "make dashboard-build            # build the site into dashboard/build",
        f"make dashboard                  # build it, then serve it at {address} until Ctrl-C",
        "make dashboard REFRESH=1        # run `make all` first, and stop if it fails",
        "make dashboard PHONE=1          # serve it to the home network, and print the address "
        "for the phone",
        "**The source step** (`evidence sources --strict`)",
        "`--strict` makes a failed query stop the build.",
        "**The build step** (`evidence build:strict`)",
        "Strict makes the build stop when a component on a page shows an error: one handed no "
        "rows that has no empty state, or a `<Value>` whose query failed.",
        "A query that fails behind a table or a chart only draws an error box there, and "
        "Evidence still exits 0 and writes the site.",
        "So the Makefile reads the build's output, and when it names a failed query it removes "
        "the site and stops.",
        "A component handed no rows counts as an error too, so a page that can have none says "
        "what to show then: `emptySet` on the component, or an `{#if}` around it.",
        "So the site shows the warehouse as it was when the site was built.",
        "With no warehouse it stops and says what to run first. It never builds an empty site.",
        "The first build runs `npm ci`, which installs exactly what `package-lock.json` lists",
        "`make setup` doesn't install them, so the tests need no Node.",
        "`.evidence/` and `build/` hold copies of the marts' rows, which on the real warehouse "
        "are real plays. git ignores both, and `node_modules/`.",
        "Every Evidence command runs with usage statistics off and can't download a package.",
        "The site is served by Python's own web server.",
        "`make dashboard` listens on `127.0.0.1`.",
        "`PHONE=1` listens on the home network, with no login, so anyone on that network can "
        "open it.",
        "CI builds the site from fake data in a job of its own, so a source query that fails, "
        "a page that fails or a build that breaks fails there.",
        f"([ADR 0030](../docs/adr/{ADR_0030}))",
        "([ADR 0023](../docs/adr/0023-one-rule-picks-the-warehouse.md))",
    ):
        assert piece in how, piece
    # The build the docs name is the one the Makefile runs, and no doc still says a page
    # that fails gets through.
    assert "$(EVIDENCE) build:strict" in makefile
    assert "`evidence build`)" not in how
    assert "doesn't catch" not in how
    # What the Makefile reads the output for is Evidence's own line for a failed query, and
    # neither the plan nor the Makefile still says the strict build stops for one.
    assert "\nQUERY_FAILED := Error in Query\n" in makefile
    assert "grep -qF '$(QUERY_FAILED)'" in makefile
    for text in (plan, makefile):
        assert "one of its queries fails" not in text
    # Each file the table names is one the folder has.
    for name in ("package.json", "package-lock.json", "evidence.config.yaml"):
        assert f"`{name}`" in how and (ROOT / "dashboard" / name).is_file(), name
    assert "`sources/backtrack/connection.yaml`" in how
    assert (ROOT / "dashboard" / "sources" / "backtrack" / "connection.yaml").is_file()
    # The plan links nowhere but this repo's own files, and gives one address: this laptop's.
    assert set(re.findall(r"https?://[^\s)`]+", plan)) == {address}
    assert not re.search(r"\]\((?!\.\./docs/)[^)]*\)", plan)

    # The architecture's last step: what a static site is, the two build steps, the one
    # warehouse rule, and where it is served.
    architecture = _read("docs/architecture.md")
    (serve,) = [line for line in architecture.splitlines() if line.startswith("6. **Serve.**")]
    for piece in (
        "An Evidence dashboard, in phase 4, that reads only from `marts`.",
        "[dashboard/README.md](../dashboard/README.md)",
        "The Evidence project in `dashboard/` exists, with all seven pages of step 1: the "
        "Overview, the Charts page, the Habits page, a Data health page that shows the sync's "
        "runs, the possible gaps, the playlists and the last dbt build's results, and checks "
        "that the rows the site was built with match the marts, and a detail page each for an "
        "artist, a song and a playlist, which shows the one its address asks for and which "
        "each name on the Overview and the Charts page links to, wherever it has one.",
        "The build's results come from the file dbt writes, "
        "`transform/target/run_results.json`: the one thing a source query reads that is not "
        f"in `marts` ([ADR 0037](adr/{ADR_0037})).",
        "Another hands them each session with its length in whole minutes, so no page reads "
        "an instant.",
        "Evidence builds a **static site**: plain files that any web server can hand out, with "
        "no database behind them.",
        "The source step runs each query in `dashboard/sources/` on the warehouse and saves "
        "the rows as Parquet files.",
        "the browser runs each page's own SQL on them",
        "So the site shows the warehouse as it was when it was built.",
        "the same rule picks it, so fake data never lands in a site of real plays "
        "([ADR 0023](adr/0023-one-rule-picks-the-warehouse.md))",
        "`make dashboard` builds the site, then serves it on my laptop only.",
        "`REFRESH=1` runs `make all` first, and `PHONE=1` serves it to the home network.",
        f"([ADR 0030](adr/{ADR_0030}))",
        "CI builds the site from fake data in a job of its own.",
    ):
        assert piece in serve, piece

    # The phase 4 spec: what of step 1 is built, above the scope table.
    spec = _read(PHASE_4)
    (built_so_far,) = [
        line for line in spec.splitlines() if line.startswith("**Built so far in step 1:**")
    ]
    for piece in (
        "the Evidence project in `dashboard/`, with the Overview page (the period and grain "
        "pickers, the most played song, five totals, new favourites, the top lists, plays over "
        "time and the listening clock, with covers), the Charts page (tabs for songs, artists, "
        "albums and playlists, each with a top 15, the top 4 over time and the number one of "
        "every month), the Habits page "
        "(session totals, the busiest hour and day, the listening clock, every day for a year, "
        "where plays start, how long sessions last and skips), the Data health page (the "
        "sync's status and its runs per day, possible gaps, playlists with no name, the "
        "playlist answers, the last dbt build's results, and a check that the rows the site "
        "was built with match the marts) and the three detail pages (one page each for an "
        "artist, a song and a playlist, for all time, showing the one its address asks for).",
        "`make dashboard-build` builds the static site from the warehouse `make build` reads",
        "`make dashboard` builds and serves it on my laptop (`REFRESH=1` runs `make all` first, "
        "`PHONE=1` serves it to the home network)",
        "CI builds the site from fake data in a job of its own.",
        " Each artist, song and playlist named on the Overview and the Charts page links to "
        "its detail page, wherever it has one. Every page warns at its top when the last dbt "
        "build had a failure. "
        "Every page of step 1 is built",
    ):
        assert piece in built_so_far, piece
    assert "Habits, the detail pages" not in built_so_far
    assert spec.index("**Built so far in step 1:**") < spec.index("## Scope")

    # No doc gives `make dashboard` a port other than the Makefile's. (The Spotify runbook
    # names another local address, for the one-off sign-in on Spotify's developer
    # dashboard. It is not this one's.)
    for path in _non_adr_docs():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "make dashboard" not in line:
                continue
            for served_at in re.findall(r"http://127\.0\.0\.1:\d+", line):
                assert served_at == address, path.relative_to(ROOT)


# ADR 0035: a song's first play is its first counted play, in a mart of its own.

FIRST_PLAY_MART = "mart_track_first_play"
FIRST_PLAY_COLUMNS = ["user_id", "track_id", "first_played_at", "first_played_date_nz"]
FIRST_PLAY_TEST = "assert_mart_track_first_play_is_the_first_counted_play"


def test_adr_0035_puts_each_songs_first_play_in_a_mart_of_its_own_and_the_docs_follow_it():
    adr = _read(f"docs/adr/{ADR_0035}")
    assert adr.startswith(
        "# 0035: A song's first play is its first counted play, and it is worked out in a mart "
        "of its own\n"
    )
    header = _header(ADR_0035)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-26" in header
    # It changes no older ADR's decision, so it has no pointer and no ADR points to it.
    assert not [line for line in header if line.startswith(("- **Changes:**", "- **Changed by:**"))]
    for path in sorted((ROOT / "docs" / "adr").glob("[0-9]*.md")):
        pointers = [line for line in _header(path.name) if line.startswith("- **Changed by:**")]
        assert not [line for line in pointers if ADR_0035 in line], path.name
    for heading in ("## Context", "## Decision", "## Why", "## Alternatives considered"):
        assert f"\n{heading}\n" in adr, heading

    # The two questions, and the answer to each.
    context = _section(adr, "## Context")
    assert (
        "The questions: where is a song's first play worked out, and which play is the first?"
        in context
    )
    assert "a song's earliest row can be a two-second skip" in context
    decision = _section(adr, "## Decision")
    for piece in (
        f"**A mart of its own, `{FIRST_PLAY_MART}`.**",
        "one row for each `user_id` and `track_id` that has a counted play",
        "`first_played_at` is the earliest `played_at` among the pair's counted rows in "
        "`fct_plays`.",
        "`first_played_date_nz` is the `date_nz` of that same play.",
        "It is carried from `fct_plays` and not worked out again.",
        "It reads `fct_plays` and nothing else, and it carries `user_id` "
        f"([ADR 0025]({ADR_0025})).",
        "**A song's first play is its first counted play.**",
        "A row of `fct_plays` where `is_counted` is false is never a first play.",
        "A track whose plays were all skipped or short has no row in the mart.",
    ):
        assert piece in decision, piece
    # The columns it names are the model's own, in the model's order.
    assert _marts_columns(FIRST_PLAY_MART) == FIRST_PLAY_COLUMNS
    assert [name for name in _names_in(decision) if name in FIRST_PLAY_COLUMNS[2:]] == (
        FIRST_PLAY_COLUMNS[2:]
    )
    assert (ROOT / "transform" / "models" / "marts" / f"{FIRST_PLAY_MART}.sql").is_file()
    assert (ROOT / "transform" / "tests" / f"{FIRST_PLAY_TEST}.sql").is_file()

    # Whose pick it was and when, and the three options not picked.
    why = _section(adr, "## Why")
    assert "I approved the plan that recommended both on 2026-12-26" in why
    assert "The recommendation's reasons:" in why
    assert "A two-second skip is not when I first heard a song." in why
    alternatives = _section(adr, "## Alternatives considered")
    for lead, why_not in (
        ("The first row of any kind.", "the first row could be a two-second skip"),
        ("A column on `fct_plays`,", "the value repeats on every row"),
        ("The page's own query,", "no dbt test would hold either"),
    ):
        assert why_not in _bullet(alternatives, lead), lead
    consequences = _section(adr, "## Consequences")
    assert "18 models and 130 tests, `PASS=148` on the fake data" in consequences
    assert "No first play is stored for an album or an artist." in consequences

    # The repo is public: no link to a private place, no absolute path, no em dash.
    assert "\u2014" not in adr
    assert not re.search(r"/Users/|/home/", adr)
    for private in ("notion", "mockup", "employer", "career"):
        assert private not in adr.lower(), private
    assert set(re.findall(r"\d{4}-\d{2}-\d{2}", adr)) == {"2026-12-26"}

    # The index lists it. It was the last line until ADR 0036 and ADR 0037 came after it.
    index = [line for line in _read(ADR_INDEX).splitlines() if line.startswith("- [")]
    assert index[-4] == (
        f"- [0035]({ADR_0035}): a song's first play is its first counted play, not its first "
        "row of any kind, which could be a two-second skip. It is worked out in a mart of its "
        f"own, `{FIRST_PLAY_MART}`, not in a column on `fct_plays` or in a page's query."
    )

    # The data model: a table of phase 4's models, and the mart named as built with its
    # grain, its key and the columns its .yml lists.
    data_model = _read("docs/data-model.md")
    assert data_model.index("\n## Phase 2 and 3 models\n") < data_model.index(
        "\n## Phase 4 models\n"
    ) < data_model.index("\n## Target star schema")
    models = _section(data_model, "## Phase 4 models")
    assert _table_row(models, f"`{FIRST_PLAY_MART}`") == [
        f"`{FIRST_PLAY_MART}`",
        "One track per user, with the user's first counted play of it",
        "Phase 4, step 1",
    ]
    # The mart was the section's one model until the Data health page's raw table and
    # five models were built (ADR 0037), which are listed after it.
    assert re.findall(r"^\| `([\w.]+)` \|", models, re.MULTILINE) == [
        FIRST_PLAY_MART,
        "raw.responses_api",
        *LISTENING_TABLES[7:],
    ]
    (built,) = [line for line in models.splitlines() if line.startswith(f"`{FIRST_PLAY_MART}`")]
    assert _said_to_be_built(built, FIRST_PLAY_MART)
    assert built.startswith(
        f"`{FIRST_PLAY_MART}` is built: a table in `marts` with one row for each track per "
        "user, a `user_id` and `track_id`. Its columns: "
    )
    assert _names_in(built.partition("Its columns: ")[2].partition(".")[0]) == FIRST_PLAY_COLUMNS
    for said in (
        "It holds every track the user has a counted play of.",
        "`first_played_at` is the earliest `played_at` among the pair's counted rows in "
        f"`fct_plays`: the rows where `is_counted` is true ([ADR 0032](adr/{ADR_0032})).",
        "A song's first play is its first counted play, not its first row of any kind, which "
        f"could be a two-second skip ([ADR 0035](adr/{ADR_0035})).",
        "A track whose plays were all skipped or short has no row.",
        "`first_played_date_nz` is the `date_nz` of that same play, carried from `fct_plays` "
        "and never worked out again from `first_played_at`.",
        "It reads `fct_plays` and nothing else",
        "so the diagram doesn't draw it.",
        "Its key is tested as one expression over the two columns, every column is tested "
        "`not_null`, a `relationships` test checks `track_id` against `dim_track` and another "
        "checks `first_played_date_nz` against `dim_date`",
        "one more test checks every row against its pair's first counted play in `fct_plays`, "
        "and that every pair with a counted play has a row.",
        f"It carries `user_id` ([ADR 0025](adr/{ADR_0025})).",
    ):
        assert said in built, said
    # What the doc says of its tests is what the .yml has under the model.
    marts_yml = _read("transform/models/marts/_marts.yml")
    # The model's own entry: up to the next model's, since the sync's three came after it.
    entry = marts_yml.partition(f"  - name: {FIRST_PLAY_MART}\n")[2].partition("\n  - name: ")[0]
    assert entry.count("- not_null") == len(FIRST_PLAY_COLUMNS)
    assert entry.count("- relationships:") == 2
    assert "to: ref('dim_track')" in entry and "to: ref('dim_date')" in entry
    assert "cast(user_id as varchar) || '|' || track_id" in entry
    assert " ".join(entry.split()).startswith("description: > Grain: one row per track per user.")

    # It carries user_id, so it is on ADR 0025's side of the tables about my listening,
    # in CLAUDE.md, in the data model and in ADR 0025 itself, each with the others it
    # listed before (the ADR 0025 test holds each list whole).
    # It was the list's last until the sync's six models were built (ADR 0037), which
    # follow it.
    assert LISTENING_TABLES[6] == FIRST_PLAY_MART
    assert len(LISTENING_TABLES) == 13
    the_syncs = (
        "and on the tables about my sync: `stg_sync_runs`, `stg_response_plays`, "
        "`fct_sync_runs`, `fct_possible_gaps`, `mart_sync_days` and `mart_playlist_answers`."
    )
    for text in (_read("CLAUDE.md"), data_model):
        (rule,) = [
            line for line in _section(text, "## Conventions").splitlines() if "`user_id`" in line
        ]
        assert f"`mart_monthly_top` and `{FIRST_PLAY_MART}`, {the_syncs}" in rule
    carries = _bullet(_section(_read(f"docs/adr/{ADR_0025}"), "## Decision"), "With `user_id`:")
    assert f"`mart_monthly_top` and `{FIRST_PLAY_MART}`, {the_syncs}" in carries
    # ADR 0025 is a dated record: it says when each table joined its list, and why.
    assert (
        f"`{FIRST_PLAY_MART}` joined the list on 2026-12-26, when it was built "
        f"([ADR 0035]({ADR_0035}))." in carries
    )
    assert carries.endswith(
        "The six about the sync joined it on 2026-12-28, when they were built "
        f"([ADR 0037]({ADR_0037}))."
    )

    # The star schema doesn't draw it: it is a summary, like mart_monthly_top.
    entities = dict(
        re.findall(r"^ {4}(\w+) \{\n(.*?)^ {4}\}", _er_diagram(data_model), re.DOTALL | re.M)
    )
    assert FIRST_PLAY_MART not in entities
    assert FIRST_PLAY_MART not in "\n".join(_er_joins(data_model))
    assert (
        "`mart_monthly_top` is a summary counted from the star, so it is not drawn. "
        f"`{FIRST_PLAY_MART}` is a summary too, so it is not drawn either."
    ) in data_model

    # The dashboard plan: the first play comes from the mart, no page works it out, and the
    # question it left open is answered where it was asked.
    plan = _read("dashboard/README.md")
    favourites = _section(plan, "## New favourites")
    assert (
        f"Each song's first play comes from `{FIRST_PLAY_MART}`: one row per song per user, "
        "with `first_played_at` and its NZ day, `first_played_date_nz`. A song's first play is "
        "its first counted play, so a skipped or a short play is never one "
        f"([ADR 0035](../docs/adr/{ADR_0035})). No page works it out in its own query."
    ) in favourites.split("\n\n")
    assert "window function" not in plan
    assert "min(played_at) over" not in plan
    (asked,) = [
        line
        for line in _section(plan, "## Open questions").splitlines()
        if line.startswith("- Where is each song's first play worked out")
    ]
    assert asked == (
        "- Where is each song's first play worked out: a column on `fct_plays`, a mart of its "
        f"own, or the page's own query? **Answered:** a mart of its own, `{FIRST_PLAY_MART}`, "
        f"and the first play is the first counted play ([ADR 0035](../docs/adr/{ADR_0035}))."
    )
    assert "Decide when the Overview page is built" not in plan

    # The README and the architecture name it as the eighteenth model, after phase 2's.
    run_it = _section(_read("README.md"), "## Run it")
    (transform,) = [
        line
        for line in _read("docs/architecture.md").splitlines()
        if line.startswith("5. **Transform.**")
    ]
    assert (
        f"That is every model of phase 2. Phase 4 adds an eighteenth, `{FIRST_PLAY_MART}`: a "
        "table in `marts` with one row per track per user, with the user's first counted play "
        "of the track and its New Zealand day, and a test fails the build if a row is not that "
        f"play ([ADR 0035](docs/adr/{ADR_0035})). Since the union,"
    ) in run_it
    assert (
        "then builds and tests the twenty-four. That is every model of phase 2. The eighteenth is "
        f"phase 4's: `{FIRST_PLAY_MART}`, a table in `marts` with one row per track per user, "
        "the user's first counted play of the track and its New Zealand day, read from "
        "`fct_plays` alone, and a test holds each row to that play "
        f"([ADR 0035](adr/{ADR_0035})). The last six are phase 4's too,"
    ) in transform
    # The .yml's header counts the marts and the tests in transform/tests/ too.
    marts_header = marts_yml.partition("version: 2")[0]
    # Eleven with this mart, and fifteen since the sync's four (ADR 0037).
    assert "There are fifteen" in marts_header
    assert "mart_track_first_play" in marts_header
    assert "Six more tests live in transform/tests/" in marts_header
    assert FIRST_PLAY_TEST in marts_header

    # No doc that describes the plan still gives the build's count from before the mart
    # and its eight tests as today's, or counts seventeen models.
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        for stale in (
            "passes 139 checks",
            "passes 139 dbt checks",
            "122 tests and the 17 models",
            "the 17 models",
            "`PASS=139`",
            "PASS=139 ",
            "seventeen models",
            "builds and tests the seventeen",
            "ten tables",
        ):
            assert stale not in text, f"{path.relative_to(ROOT)}: {stale}"


def test_the_dashboard_plan_says_how_the_overview_and_data_health_pages_count():
    plan = _read("dashboard/README.md")
    so_far = _section(plan, "## Built so far")

    # What each of the two pages holds, and what it does not hold yet.
    overview = _table_row(so_far, "Overview")[2]
    assert overview == (
        "The period picker and the grain picker, the number one song, the five totals, new "
        "favourites, top songs, artists and playlists, plays over time, and the listening "
        "clock. The number one, the new favourites and the three lists show covers. How each "
        "figure is counted is in one closed section at the end. Rank movement and the genre mix "
        "are not built."
    )
    health = _table_row(so_far, "Data health")[2]
    assert health == (
        "Whether the sync was on schedule as of the last load, its runs on each of the last 30 "
        "days, the possible gaps, the playlists with no name, whether playlist answers have "
        "kept up, and the last dbt build's results. Then one check, that the rows the site was "
        "built with match the marts: three all-time figures counted in the browser from those "
        "rows, the way the pages count, beside the same figures counted by the warehouse from "
        "the marts. It does not check each page's own queries. It has no picker. Dagster's "
        "runs, genre coverage and where the plays come from are not built."
    )

    # The rules this step settled, each in a bullet of its own.
    for lead, pieces in {
        "One query at the grain of a play.": (
            "`sources/backtrack/plays.sql` hands the pages one row per play: exactly the rows "
            "of `fct_plays`, each with its song, its song's album and its primary artist.",
            "A play is counted when `is_counted` is true.",
        ),
        "The pickers are on the Overview page": (
            "The period is a row of buttons, and starts on the last 30 days.",
            "A calendar month is picked from a list of the months the warehouse holds.",
            "A custom range is two typed days, such as `2026-12-25`: a month or a year in "
            "place of a day stands for all of it, an empty box is the first or the last day, "
            "and ends the wrong way round pick no days.",
            "Each box takes a whole day, month or year and nothing else: a day half typed, such "
            "as `2026-12-5`, picks no days too.",
            "So does a month or a day no calendar has, such as `2026-13` or `2026-12-32`.",
            "A day that is well formed but that its month does not have, such as `2026-02-31`, "
            "is not refused: it is compared as text like any day, so a range from it starts on "
            "1 March and a range to it ends on 28 February.",
            "The grain is a second row of buttons: days, weeks or months.",
            "The Charts page carries its own copy of them, word for word, and a test fails "
            "when the two copies differ.",
            "The Habits page carries the period picker the same way, and has no grain picker.",
        ),
        '"Last" counts back from the last day of `dim_date`': (
            "the day in the header, and not from today.",
            "The last 7 days are that day and the six before it.",
            "The last 12 months start the day after the same date a year earlier.",
        ),
        "No day is worked out in the browser.": (
            "The warehouse hands each day over as text and as a count of days",
            "uses neither of Evidence's own date pickers: the range they give ends a day early "
            "in New Zealand.",
        ),
        "A session belongs to the day it started": (
            "(`fct_sessions.date_nz`) and counts when it has a counted play (`tracks_played` "
            "above 0).",
            "A session that runs past midnight at the edge of a period counts once, in the "
            "period it started in.",
        ),
        "An artist's plays are the plays of the songs they are the primary artist of": (
            'in the "different artists" total and in the top artists.',
            "A featured artist gets no play for the feature.",
            "A song with no artist yet is left out of the top artists.",
        ),
        "The first sync is the first play that says where it was started from.": (
            "a note in place of the list when the period ends before that day",
        ),
        "A total's comparison is a line of words": (
            '"About the same as" when the two differ by less than half a percent',
            '"Up from none in" when the period before had none',
            '"No whole period before this one" when the warehouse does not hold every day of '
            "the period before.",
            "A part of a period is never compared with: the 7 days before must all be there, "
            "and a month is compared only with the whole calendar month before it.",
        ),
        "The top lists hold ten rows.": ("A tie goes to the name that sorts first.",),
        "Numbers reach the browser as decimals.": (
            "a page makes a count a whole number again before it shows it.",
        ),
    }.items():
        bullet = _bullet(so_far, lead)
        for piece in pieces:
            assert piece in bullet, piece

    # A song with no artist yet has plays and no artist, so the artists' plays are not said
    # to add up to the total: not in the plan, and not on the page.
    overview_page = _read("dashboard/pages/index.md")
    assert (
        "\nAn artist's plays are the plays of the songs they are the primary artist of. A "
        "featured artist gets no play for the feature.\n"
    ) in overview_page
    for text in (plan, overview_page):
        assert "add up to the total" not in text

    how = _section(plan, "## How it is built and opened")
    always = _bullet(how, "A source query always gives a row.")
    assert (
        "The five that could have none, `playlists.sql`, `first_plays.sql`, `albums.sql`, "
        "`monthly_top.sql` and `covers.sql`, give one row of nulls then"
    ) in always

    # The rule every page keeps, and the new favourites rule as the owner settled it:
    # "Still counting" is no way round the eight plays.
    rules = _section(plan, "## Rules for every page")
    picker = _bullet(rules, "One period picker.")
    assert '"Last" counts back from the last day of `dim_date`, not from today.' in picker
    compared = _bullet(rules, "Compared with the period before.")
    assert (
        "Only a whole period is compared with: when the warehouse does not hold every day of "
        "the period before, the page says so and compares nothing."
    ) in compared
    assert "Nothing before this period" not in plan
    favourites = _section(plan, "## New favourites")
    assert "- It needs at least 8 plays in those 14 days." in favourites.splitlines()
    assert (
        "- A song first played less than 14 days before the last day of `dim_date` shows as "
        '"Still counting", with its plays so far. It needs its 8 plays too: a song with fewer '
        "gets no card, however new it is."
    ) in favourites.splitlines()
    assert (
        "- The top five show as cards, each with a bar for every one of the 14 days. A tie "
        "goes to the song found first."
    ) in favourites.splitlines()
    assert "less than 14 days ago" not in plan

    # The plan names the files that are there, and each page file is in its table.
    pages = sorted(path.name for path in (ROOT / "dashboard" / "pages").glob("*.md"))
    assert pages == [
        "artist.md",
        "charts.md",
        "data-health.md",
        "habits.md",
        "index.md",
        "playlist.md",
        "song.md",
    ]
    for page in pages:
        assert f"`pages/{page}`" in so_far, page
    for source in (
        "plays",
        "playlists",
        "first_plays",
        "albums",
        "monthly_top",
        "sessions",
        "calendar",
    ):
        assert (ROOT / "dashboard" / "sources" / "backtrack" / f"{source}.sql").is_file()
        assert f"`sources/backtrack/{source}.sql`" in plan or f"`{source}.sql`" in plan, source

    # No doc still says the dashboard is one page, or that no page is built.
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        for stale in (
            "with one page",
            "One page, `pages/index.md`",
            "None of the pages in the table below is built yet",
            "The pages themselves come next",
        ):
            assert stale not in text, f"{path.relative_to(ROOT)}: {stale}"


def test_the_dashboard_plan_says_how_the_charts_page_counts():
    plan = _read("dashboard/README.md")
    so_far = _section(plan, "## Built so far")
    page = _read("dashboard/pages/charts.md")

    assert _table_row(so_far, "Charts")[2] == (
        "Its own copy of the two pickers, and four tabs: songs, artists, albums and playlists. "
        "Each tab has a top 15 with rank movement, cover, plays, share and a small trend line; "
        "the top 4 over time; and the number one of every month."
    )
    # The rules this page settled, each in a bullet of its own.
    for lead, pieces in {
        "Four tabs, one set of cards.": (
            "The tabs are a row of buttons: Songs, which the page opens on, then Artists, "
            "Albums and Playlists.",
            "The page has one table, one chart and one list of number ones, and each of their "
            "queries reads which tab is picked.",
            "Every query names all four kinds whichever tab is picked, so a column that is not "
            "there fails the build behind every tab.",
            "Evidence's own tabs draw a tab's contents only once it is opened",
        ),
        "A top 15.": (
            "Each tab ranks its kind by counted plays in the period, most played first, and "
            "shows the first 15, or all of them when there are fewer.",
            "A tie goes to the name that sorts first.",
            "A play's album is its track's album (`dim_track.album_id`)",
            "a song with no album yet is in the Songs tab with no cover and in no row of the "
            "Albums tab.",
            "A song with no artist yet is in no row of the Artists tab.",
            "A playlist's plays are the plays started from it",
            'a playlist Spotify made shows as "Spotify-made playlist".',
            "The plays are counted from the play rows before any name is joined, so no join "
            "can drop or repeat one.",
        ),
        "Moved is the rank against the period before.": (
            '"▲ 3" is up three places, "▼ 2" is down two, and "Same" is no change.',
            '"NEW" means the item had no counted play in the period before.',
            "Every item is ranked in the period before, not only its top 15, so an item that "
            "was 30th then still shows how far it moved.",
            "The marker is an arrow or a word with its number, never a colour alone.",
            "When the warehouse does not hold every day of the period before, no row has a "
            "marker and the page says there is no whole period before.",
            "All time has no markers, and the page says nothing is compared.",
            "On the Playlists tab a row is compared only when the period before has no day "
            "before the first sync.",
        ),
        "Share has two denominators.": (
            "A row's share is its plays out of all the period's counted plays, as a percentage "
            "to one decimal",
            "So the songs' shares add up to 100%",
            "On the Playlists tab it is out of the period's counted plays since the first sync "
            "day, from a playlist or not, counted from the play rows and never through "
            "`dim_playlist`.",
        ),
        "The trend is the period in 12 parts.": (
            "Each row has a small line of its counted plays across the period cut into 12 "
            "parts, as equal as whole days allow, or one part per day when the period is "
            "shorter than 12 days, with 0 where it had none.",
            "On the Playlists tab the trend covers the period from the first sync day on: when "
            "the period starts before that day, the parts are cut by the same rule from the "
            "days since it, so no part lies before the first sync and each has a figure.",
            "A period of one day leaves the Trend cell blank, and so does a Playlists period "
            "with one day since the first sync: the trend is then one point, and Evidence's "
            "small line draws a line between points and no point.",
            "each part is handed a made-up date, 1 to 12 January 2000, that puts the parts in "
            "order and is never shown or read.",
            'Evidence warns at each build that it does not support one ("Evidence does not '
            'support DuckDB Struct or Array")',
            "The mockup's 12 bars are not built.",
        ),
        "The top 4 over time.": (
            "A line chart of the table's first four rows across the period, one line each, by "
            "the grain picked.",
            "Every bucket of the period is on the axis, a bucket where an item had no play is "
            "0, and fewer than four of a kind draws as many lines as there are.",
            "On the Playlists tab a bucket that ends before the first sync day has no point.",
            "The chart has a legend and a tooltip.",
        ),
        "A colour belongs to a rank, not to an item.": (
            "Evidence's stock chart colours its lines in the order they are drawn, so the "
            "first colour is always the line of whatever is ranked first.",
            "When the period or the tab changes and another item takes first place, that item "
            "takes the first colour, and the item that held it changes colour.",
            'Each line\'s name starts with its rank, such as "#1", to say so.',
            "(`seriesColors`)",
        ),
        "The number one of every month.": (
            "For each calendar month from the warehouse's first play to its last, newest "
            "first: the kind's most played item of that New Zealand month, with its plays and "
            "its cover.",
            "It does not follow the period picker.",
            "The songs' number ones are the rows `mart_monthly_top` ranks first, through "
            "`sources/backtrack/monthly_top.sql`.",
            "The mart gives songs that tie the same rank, so the page gives the tie to the "
            "name that sorts first.",
            "Artists, albums and playlists are counted by the page from the play rows",
            "A month with no counted play has a row that says so.",
            "On the Playlists tab the months start at the month of the first sync, and the "
            "page says since when.",
        ),
        "Playlists only since the first sync, here too.": (
            "On the Playlists tab a period that ends before the first sync day shows one "
            "sentence in place of the top 15 and of the top 4 over time, and never a zero.",
            "The number one of every month stays on the page then, since it does not follow "
            "the period.",
            "A period that starts before it says since when it counts.",
            "On a warehouse the sync has not reached, the tab shows such a sentence for every "
            "period, and the number ones say that no month has one yet.",
        ),
        "Covers.": (
            "A cover is the image at the URL the warehouse holds, drawn whole in a small "
            "square and never cropped, with nothing over it, and it opens its album or "
            "playlist on Spotify.",
            "A song's cover is its album's.",
            "The warehouse holds no artist photo, so an artist's row shows an album's cover and "
            "opens that album: of the albums that have an image and that the artist is the "
            "primary artist of, the one with the most counted plays of the artist's songs, in "
            "the whole warehouse and whatever period is picked.",
            "An artist with no such album, whose songs are only on other artists' albums such "
            "as a compilation, gets the most played of those.",
            "A tie goes to the album name that sorts first.",
            "A row with no cover shows a plain grey square, not a broken image.",
            "A cover is drawn as the background of that same square and not as an image "
            "element, so a cover whose address does not load leaves the plain square, in any "
            "browser: nothing is there for a browser to mark as a broken image.",
            "The link holds no text, so it carries words for what it is.",
            "The cover is the one piece of markup the page writes by hand.",
            "Only the image's URL and the ID in the link go into it. The ID has the characters "
            "that mean something in markup written out first. The URL sits in a style, so the "
            "characters that could end it there, or that a style reads as something else, are "
            "written as percent codes",
            "a name is never put in markup.",
        ),
    }.items():
        bullet = _bullet(so_far, lead)
        for piece in pieces:
            assert piece in bullet, piece

    # What the plan says is what the page has: the two sizes, the markers, the share's
    # format, the trend's parts and their made-up dates, and a cover drawn whole.
    for piece in (
        "where rank <= 15",
        "<DataTable data={top} rows=15 ",
        "where rank <= 4",
        "'▲ ' ||",
        "'▼ ' ||",
        "else 'Same'",
        "then 'NEW'",
        "<Column id=share title=\"Share\" fmt=pct1 />",
        "least(12, days_in_period)",
        "(1, date '2000-01-01')",
        "(12, date '2000-01-12')",
        "width: 40px; height: 40px; background: rgba(128, 128, 128, 0.25)\"></span>'",
        "width: 40px; height: 40px; background: rgba(128, 128, 128, 0.25) url('''",
        "''') center / contain no-repeat\"></a>'",
        "'#' || points.rank || ' ' || points.name as line",
        "from backtrack.monthly_top as monthly_top",
    ):
        assert piece in page, piece
    assert "seriesColors" not in page
    playlists = _read("dashboard/sources/backtrack/playlists.sql")
    assert "coalesce(playlist_name, 'Spotify-made playlist') as playlist_name" in playlists
    assert "where rank = 1" in _read("dashboard/sources/backtrack/monthly_top.sql")

    # The pickers are a copy, and the plan says why they are not shared.
    pickers = _bullet(so_far, "The pickers are on the Overview page")
    assert (
        "Evidence can share a query between pages, so the copy is a choice: the rule tests and "
        "the test harness read only the query blocks written on a page itself, and sharing "
        "the pickers' queries would mean teaching both to follow shared files first."
    ) in pickers
    assert "the tests could not run" not in plan
    assert "A page built later carries its own copy" not in plan

    # What is fetched from another server, said where the build's rules are. Building and
    # serving fetch nothing. A browser that opens a page fetches two things: DuckDB's
    # Parquet reader, on every page, in a request that names the site, and the covers, in
    # requests that do not.
    how = _section(plan, "## How it is built and opened")
    built = _bullet(how, "Nothing is sent or fetched to build or serve it.")
    for piece in (
        "Every Evidence command runs with usage statistics off and can't download a package.",
        "The site is served by Python's own web server.",
        "A browser that opens a page is another matter: it fetches from two other servers, "
        "as the next bullet says.",
    ):
        assert piece in built, piece
    for gone in ("the one thing a page fetches", "in everything the page asks another server"):
        assert gone not in plan, gone
    fetched = _bullet(how, "A browser that opens a page fetches from two other servers.")
    for piece in (
        "The first is DuckDB's extension server, on every page.",
        "A page's queries run in the browser, in DuckDB, and that DuckDB does not come with "
        "its Parquet reader, which it needs for the files the site holds its rows in: the "
        "first time a page runs a query it downloads the reader from "
        "`extensions.duckdb.org`.",
        "That request tells that server the address the site was opened by, in its `Origin` "
        "and its `Referer`: `http://127.0.0.1:8000` on the laptop, and with `PHONE=1` the "
        "laptop's address on the home network.",
        "It says nothing about the listening data, and not which page was opened.",
        "The pages need the reader, so the dashboard does not work with no internet: with "
        "that server out of reach, the Overview, the Charts page and the Habits page opened "
        "with the figures saved when the site was built and showed Evidence's error once a "
        "period was picked, and the three detail pages showed it at once.",
        "The second is Spotify's image server: a browser that opens the Overview, the Charts "
        "page or a detail page asks it for each cover.",
        "and nothing about this site is sent with a cover's request: every "
        'page holds `<meta name="referrer" content="no-referrer">`, which tells the '
        "browser to leave out the address of the site and of the page that asked.",
        "The tag covers what the page itself asks for, which is the covers.",
        "It does not reach the reader's request, which DuckDB makes from a worker of its "
        "own: on a page with the tag that request named the site all the same.",
        "The reader's request was read in Chrome on the laptop, from all seven pages.",
        "The tag is written once, in the layout, which puts it in the head of every page.",
        "A cover's request was seen to go out with no `Referer` in Chrome on the laptop, from "
        "the Overview, the Charts page, and an artist's and a playlist's page.",
        "Safari was not looked at, nor was the site opened by its address on the home network "
        "since the tag moved.",
    ):
        assert piece in fetched, piece
    assert "its host and port" not in plan
    assert "<img" not in page and "referrerpolicy" not in page
    # The tag is in the layout, in the head, once, and on no page of its own.
    tag = '<meta name="referrer" content="no-referrer" />'
    head = _read("dashboard/pages/+layout.svelte").split("<svelte:head>")[1]
    assert head.split("</svelte:head>")[0].count(tag) == 1
    for path in sorted((ROOT / "dashboard" / "pages").glob("*.md")):
        assert "<meta" not in path.read_text(encoding="utf-8"), path.name
    always = _bullet(how, "A source query always gives a row.")
    assert "which matches nothing." in always

    # What the page can't do, said in a list of its own under what is built, and the
    # playlist image's limit said where the API's rules are too.
    limits = so_far.split("\nKnown limits:\n", 1)[1]
    online = _bullet(
        limits, "The dashboard needs the internet, and DuckDB's server learns where the site is."
    )
    for piece in (
        "The browser downloads DuckDB's Parquet reader from `extensions.duckdb.org` when a "
        "page first runs a query, and that request carries the address the site was opened "
        "by.",
        "With no internet the Overview, Charts and Habits open with the figures saved when "
        "the site was built and show errors once a period is picked, and a detail page "
        "shows an error at once.",
        "Nothing about the listening data is sent.",
    ):
        assert piece in online, piece
    expires = _bullet(
        limits, "A playlist's cover shows only while the address the last sync saved still works."
    )
    for piece in (
        "Spotify's API reference says the address of a playlist's image is temporary and "
        "expires in less than a day",
        "A page opened later than that shows the grey square for the playlist, and the "
        "Overview its initials.",
        "An album's cover has no such note in the reference.",
    ):
        assert piece in expires, piece
    # A dead cover is the plain square by how the cover is drawn, so it is no limit now.
    assert "A cover that does not load" not in limits
    assert "WebKit" not in plan and "Safari" not in limits
    labels = _bullet(limits, "A chart's axis shows every label after the page is printed.")
    for piece in (
        'each cut down to a character or two, such as "1…", until a picker is next changed.',
        "The Charts page's line chart and the Overview's bar chart both do it.",
        "`showAllXAxisLabels=false`",
    ):
        assert piece in labels, piece
    # Both charts hold the setting the limit is about.
    assert " showAllXAxisLabels=false " in page
    assert " showAllXAxisLabels=false " in _read("dashboard/pages/index.md")
    sources = _read("docs/data-sources.md")
    assert (
        "- The playlist's image is a link, like an album cover. The same rules apply: store "
        "the URL, don't download it. Unlike an album cover's, the address is temporary: "
        "Spotify's API reference says it expires in less than a day. The warehouse holds the "
        "address the last sync saved for the playlist, so the dashboard shows a playlist's "
        "cover only while that address still works.\n"
    ) in sources

    # The rules every page keeps: what is not built of the covers' rule, and what the stock
    # chart does about a line's colour.
    rules = _section(plan, "## Rules for every page")
    images = _bullet(rules, "Images are URLs")
    assert (
        "The covers, on the Overview, the Charts page and the detail pages, are uncropped, with "
        "nothing over them, and open the album or playlist on Spotify. Spotify's logo is at the "
        "foot of every page."
    ) in images
    assert (
        "  - Each series keeps its colour when a filter changes. The Charts page's top 4 does "
        "not yet: the stock chart colours lines in the order drawn, so a colour stays with a "
        "rank and not with an item."
    ) in rules.splitlines()
    # A count is a whole number with separators, on every page: the Overview and the Charts
    # page name a format for each number they show, and write the separators into a sentence.
    assert _bullet(rules, "Whole numbers.") == (
        "- **Whole numbers.** A count or a rank is shown whole, with separators between its "
        "thousands and no decimal: 13,138, and not 13,138.0 or 13.1k. Evidence picks a format "
        "from a column's values when a number names none, so every number a page shows names "
        "its own, and a number in a sentence has its separators written by the query. A share "
        "keeps its one decimal."
    )
    for name in ("index.md", "charts.md"):
        page = _read(f"dashboard/pages/{name}")
        assert "fmt=num0" in page and "format('{:,}', " in page, name
    # The data sources page asks for the logo, and says where the site shows it.
    sources = _read("docs/data-sources.md")
    assert "and show the Spotify logo" in sources
    assert (
        "The dashboard shows the logo at the foot of every page, from Spotify's own file, unaltered"
    ) in sources


# ADR 0036: a session's length is the time from its first play to its last.


def test_adr_0036_makes_a_sessions_length_the_time_between_its_plays_and_the_docs_follow_it():
    adr = _read(f"docs/adr/{ADR_0036}")
    assert adr.startswith(
        "# 0036: A session's length is the time from its first play to its last, in whole "
        "minutes\n"
    )
    header = _header(ADR_0036)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-28" in header
    # It changes what two older ADRs say, and each points back. Their own text stands.
    changes = [line for line in header if line.startswith("- **Changes:**")]
    assert len(changes) == 1
    assert changes[0].startswith(
        f"- **Changes:** [ADR 0011]({ADR_0011}) and [ADR 0032]({ADR_0032}). "
    )
    assert not [line for line in header if line.startswith("- **Changed by:**")]
    pointer = ADR_0036_POINTER
    pointed = {
        path.name
        for path in sorted((ROOT / "docs" / "adr").glob("[0-9]*.md"))
        if any(line.startswith(pointer) for line in _header(path.name))
    }
    assert pointed == {ADR_0011, ADR_0032}
    assert (
        f"{pointer}One page shows time: the Habits page shows how long a session lasted, the "
        "time from its first play to its last. That is not minutes listened, and every count "
        "and every ranking still counts plays."
    ) in _header(ADR_0011)
    assert (
        f"{pointer}A session has a length now: the time from its first play to its last, in "
        "whole minutes, worked out from `started_at` and `ended_at` in the dashboard's "
        "`sessions.sql` source query. `ms_played` is still not used for it."
    ) in _header(ADR_0032)
    # The words each older ADR was written with are still there.
    assert "No page shows minutes or hours listened." in _read(f"docs/adr/{ADR_0011}")
    assert "- A session has no length in minutes yet." in _read(f"docs/adr/{ADR_0032}")
    for heading in (
        "## Context",
        "## Decision",
        "## Why",
        "## Alternatives considered",
        "## Consequences",
    ):
        assert f"\n{heading}\n" in adr, heading

    # The question, and the answer.
    context = _section(adr, "## Context")
    assert (
        "The questions: does the dashboard show how long a session lasted, and if it does, "
        "which length?"
    ) in context
    decision = _section(adr, "## Decision")
    for piece in (
        "**A session's length is the time from its first play to its last.**",
        "It is `ended_at` less `started_at`, the two instants `fct_sessions` holds, in whole "
        "minutes, rounded down.",
        "**It is worked out in the `sessions.sql` source query**",
        "No dbt model changes, and no page reads either instant.",
        "**It is elapsed time, not minutes listened.**",
        "**The Habits page is the one place the dashboard shows time.**",
        "**Every count and every ranking on the dashboard still counts plays.**",
        # What it leaves out, and why.
        "**It leaves out the first song's own playing time.**",
        "A session of one play is 0 minutes long.",
        "**A skipped play at a session's edge still counts towards it.**",
    ):
        assert piece in decision, piece
    # What it names is what the source query and the fact have.
    source = _read("dashboard/sources/backtrack/sessions.sql")
    assert "epoch_us(ended_at) - epoch_us(started_at)" in source
    assert {"started_at", "ended_at"} <= set(_marts_columns("fct_sessions"))
    assert "minutes" not in _marts_columns("fct_sessions")

    # Why not the export's listen time, and the options not picked.
    why = _section(adr, "## Why")
    assert "Only the export has it" in _bullet(why, "`ms_played` is not.")
    assert "would stop where the export stops" in _bullet(why, "`ms_played` is not.")
    alternatives = _section(adr, "## Alternatives considered")
    for lead, why_not in (
        ("No lengths at all,", "as ADR 0011's words read"),
        ("The sum of `ms_played`.", "only the export's plays have it"),
        ("A column on `fct_sessions`.", "one page reads it"),
    ):
        assert why_not in _bullet(alternatives, lead), lead

    # The repo is public: no link to a private place, no absolute path, no em dash, and no
    # date but its own. It holds no figure from my listening: the only numbers are its
    # date, the ADRs it names, the 30 minutes that end a session and the phase 4 spec.
    assert "\u2014" not in adr
    assert not re.search(r"/Users/|/home/", adr)
    for private in ("notion", "mockup", "employer", "career"):
        assert private not in adr.lower(), private
    assert set(re.findall(r"\d{4}-\d{2}-\d{2}", adr)) == {"2026-12-28"}
    body = adr.partition("\n## Context\n")[2]
    numbers = re.findall(r"\d+", re.sub(r"ADR \d{4}|\(\d{4}-[a-z0-9-]+\.md\)", "", body))
    assert set(numbers) == {"0", "30", "4"}
    assert "the phase 4 spec" in body

    # The index lists it. It was the last line until ADR 0037 came after it.
    index = [line for line in _read(ADR_INDEX).splitlines() if line.startswith("- [")]
    assert index[-3] == (
        f"- [0036]({ADR_0036}): a session's length is the time from its first play to its "
        "last, `ended_at` less `started_at` in whole minutes, worked out in the dashboard's "
        "`sessions.sql` source query. It is elapsed time, not minutes listened, which only "
        "the export could give. The Habits page is the one place the dashboard shows time: "
        "every count and ranking still counts plays."
    )

    # The three docs that said there was no length, or that every number counts plays, say
    # the one exception.
    plan = _read("dashboard/README.md")
    assert _bullet(plan, "Plays, not minutes.") == (
        "- **Plays, not minutes.** Every number and ranking counts plays "
        f"([ADR 0011](../docs/adr/{ADR_0011})). The one exception is on the Habits page: how "
        "long a session lasted, the time from its first play to its last, which is not minutes "
        f"listened ([ADR 0036](../docs/adr/{ADR_0036}))."
    )
    assert (
        f"The decision and the options not picked are in [ADR 0036](../docs/adr/{ADR_0036})."
    ) in _bullet(plan, "A session and its length.")
    assert (
        f"Every number counts plays, not minutes ([ADR 0011](../adr/{ADR_0011})). The one "
        "exception is the length of a session on the Habits page, the time from its first play "
        f"to its last ([ADR 0036](../adr/{ADR_0036}))."
    ) in _read(PHASE_4)
    data_model = _read("docs/data-model.md")
    assert "It has no length in minutes" not in data_model
    # The table's own description in dbt says the same: no column, and where the length is
    # worked out.
    marts_yml = " ".join(_read("transform/models/marts/_marts.yml").split())
    assert "It has no length in minutes" not in marts_yml
    assert (
        "It has no length column: `played_at` is the end of a play (ADR 0032), and only the "
        "export says how long a play ran, so the table says when the first and the last play "
        "ended. The dashboard works a session's length out from those two, the time from its "
        "first play to its last (ADR 0036)."
    ) in marts_yml
    assert f"([ADR 0036](adr/{ADR_0036}))" in data_model


def test_the_dashboard_plan_says_how_the_habits_page_counts():
    plan = _read("dashboard/README.md")
    so_far = _section(plan, "## Built so far")
    page = _read("dashboard/pages/habits.md")

    assert _table_row(so_far, "Habits")[2] == (
        "Its own copy of the period picker, and no grain picker. Four session totals, the "
        "busiest hour and day, the listening clock, every day for a year, where plays start, "
        "how long sessions last, and skips. The days of the year that are in the period are "
        "set apart by a gap, not faded."
    )
    assert "\nHow the Habits page counts, on top of that:\n" in so_far
    assert so_far.index("How the Charts page counts") < so_far.index("How the Habits page counts")

    # The rules this page settled, each in a bullet of its own.
    for lead, pieces in {
        "The period picker, and no grain picker.": (
            "The picker's markup and its three queries are the Overview's, word for word, and a "
            "test fails when the copies differ.",
            "Nothing on the page is drawn by days, weeks or months, so no query reads a grain.",
        ),
        "A session and its length.": (
            "A session is a run of plays with no more than 30 minutes between one and the next "
            "(`int_sessions`).",
            "Its length is `ended_at` less `started_at`, worked out by the warehouse in "
            "`sources/backtrack/sessions.sql` and handed over in whole minutes, rounded down.",
            "It is the time that passed between the two, the same whatever zone the site is "
            "built in and whether or not the clocks changed in between.",
            "No page reads either instant.",
            "A play's time marks its end "
            "([ADR 0032](../docs/adr/0032-one-row-per-play-from-the-api-and-the-export.md)), so "
            "the length runs from the end of the session's first play to the end of its last: "
            "it leaves the first song's own length out, and a session of one play is 0 minutes "
            "long.",
            "A session is made of every play, counted or not, so a skipped play at either end "
            "still stretches it.",
        ),
        "Four session totals.": (
            "Sessions is the Overview's figure: the sessions that started in the period and "
            "have a counted play.",
            "Typical session is their median length, in whole minutes, rounded down.",
            "Longest session is the longest of them.",
            "Plays per session is their counted plays over their number, to one decimal.",
            'A length shows as "38 min" under an hour and as "3h 05m" from an hour up.',
        ),
        "All four are compared with the period before, in the Overview's words.": (
            "Each is compared as it is shown: a length in whole minutes, and plays per session "
            "to one decimal.",
            '"No sessions in" the period before is for a length or an average when the period '
            "before had no session",
            # Not "when the sessions before were all of one play": the typical length is 0
            # whenever the middle session before was under a minute long.
            '"Up from 0 min in" is for a length when the length before was 0 minutes.',
            "All time shows no comparison, and a period with no session shows one sentence in "
            "place of the four figures.",
        ),
        "The busiest hour and day.": (
            "The New Zealand hour (`hour_nz`) and the weekday with the most counted plays in "
            "the period.",
            "The day shows its share of the period's counted plays, to one decimal.",
            "A tie goes to the earlier hour, and to the earlier weekday counting from Monday.",
        ),
        "The listening clock is the Overview's.": (
            "counted plays by weekday and hour, all 7 by 24 cells, Monday first.",
            "The page holds a copy of the query, and a test fails when the two differ.",
        ),
        "Every day for a year.": (
            "One cell for each day of the year that ends on the period's last day: that day and "
            "the days back to the day after the same date a year earlier.",
            "That is 365 days, or 366 when a 29 February is among them, and it is the rule the "
            "last 12 months follow.",
            "Each cell has that day's counted plays, zero included.",
            "A column is a week, with Monday at the top.",
        ),
        "A gap sets the period's days apart.": (
            "Evidence's stock grid has no way to fade a cell.",
            "So one empty column stands between the days outside the period and the days in it, "
            "the week the period starts in is drawn as two columns when the period starts after "
            "a Monday, and a column of days in the period says so in its name, which the "
            "tooltip shows.",
            "A sentence above the grid says which days it shows and on which day the period "
            "starts.",
            "A year that is all in the period has no gap and no column that says so, and the "
            "sentence says every day shown is in it.",
            "The faded look is not built.",
        ),
        "A day the warehouse does not hold is blank.": (
            "`sources/backtrack/calendar.sql` hands the page every day from a year before "
            "`dim_date`'s first day to its last, and says which of them `dim_date` holds.",
            "A day it does not hold is drawn with no count, not as zero",
            "A cell's tooltip names its weekday and its week, not its date",
        ),
        "Where plays start: five groups.": (
            "Each counted play of the period, from the first sync day on, is in one group by "
            "its `context_type`.",
            '`playlist` is "Playlists" when `dim_playlist` has the playlist\'s name and '
            '"Spotify-made playlists" when it has none.',
            '`album` is "Albums", `artist` is "Artist pages", and a play with no `context_type` '
            'is "Not recorded".',
            "All five are always listed, in that order, each with its plays and its share of "
            "those plays.",
            "Spotify gives no starting place for Liked Songs, radio, search or the queue, so "
            'those plays are under "Not recorded".',
            "The mockup drew seven groups, with those apart. The data can't tell them apart, so "
            "there are five.",
            "A test reads the values `stg_plays` accepts as `context_type` and fails when one "
            "of them has no group here.",
            "A playlist is looked up in a list that has each one once, so no join can drop or "
            "repeat a play",
            "A period that ends before the first sync day shows a sentence and no rows, never "
            "a zero, and one that starts before it says since when it counts.",
        ),
        "How long sessions last: five lengths.": (
            "under 15 minutes, 15 to 30 minutes, 30 to 60 minutes, 1 to 2 hours, and 2 hours or "
            "more.",
            "A session of exactly 15, 30, 60 or 120 minutes is in the longer of the two.",
            "All five bars are there whenever the period has a session, and they add up to the "
            "Sessions total.",
            "The axis that counts them steps in whole sessions: the chart is handed that one "
            "option through its own `echartsOptions`.",
        ),
        "Skips.": (
            "How many of the period's plays were skipped, and their share of the plays that say "
            "whether they were (`skipped` is not null), to one decimal.",
            "Only the export says, so a play only the sync has is in neither figure.",
            "The share is compared with the period before, as up or down from the share before: "
            "it is out of the plays that say, so it is like with like.",
            "The count is compared, in the Overview's words, only when every play of both "
            "periods says whether it was skipped.",
            "The export stops while the sync carries on, so a period that reaches past the "
            "export's last play has only a part of its skips, and set against a whole period "
            "the same listening would read as a fall.",
            'Then the count shows no comparison, and its line says which period is short: "Not '
            'compared: not every play in this period says", or the same of the period before.',
            "A period with no play that says shows a sentence, and neither a zero nor a share.",
            "The page names the last day a play says, read from the plays.",
            "A skipped play is never a counted play, so it is in no count of plays on the page.",
            # No more than that: a session is made of every play (ADR 0032).
            "It is still a play of its session, so it can join two runs of plays into one "
            "session, start a session on the day before, and stretch a session's length.",
        ),
        # The rule itself is one of the rules for every page, "Whole numbers.": this bullet
        # says which of this page's figures it reaches.
        "The counts are whole numbers.": (
            'By the rule for every page ("Whole numbers", below), each count the page draws '
            "names the format `num0`: the Sessions and Skipped plays figures, the plays of "
            "each starting place, of each day of the year and of each cell of the clock, and "
            "the sessions of each length.",
            "The count in the skips sentence and a percentage in a comparison are inside text, "
            "so their queries write the separators.",
            "A length, plays per session and a skips share are text the query has already "
            "shaped.",
        ),
        'A "No ..." sentence waits for its query.': (
            "While a period's queries run again, a query has no rows for a moment.",
            'So "No session started in this period.", "No plays in this period." and "No play '
            'in this period says whether it was skipped." show only once their query has '
            "answered (`dataLoaded`), and not in the moment before.",
        ),
        "Stock components only.": (
            "The page writes no markup of its own beyond the two wrappers that hold the month "
            "list and the custom range's boxes.",
        ),
    }.items():
        bullet = _bullet(so_far, lead)
        for piece in pieces:
            assert piece in bullet, piece

    # What the plan says is what the page and the models have.
    sessions = _read("transform/models/intermediate/int_sessions.sql")
    assert "more than 30 minutes" in sessions
    assert (
        "A session is a run of plays with no more than 30 minutes between one and the next."
    ) in page
    # One count of microseconds less the other: the time that passed, whatever zone the
    # site is built in. Taking one instant from the other goes by that zone's calendar.
    source = _read("dashboard/sources/backtrack/sessions.sql")
    assert (
        "cast((epoch_us(ended_at) - epoch_us(started_at)) // 60000000 as integer) as minutes"
    ) in source
    assert "ended_at - started_at" not in source
    for words in (
        "'No sessions in '",
        "'Up from 0 min in '",
        "'Up from none in '",
        "'Not compared: not every play in this period says'",
        "'Not compared: not every play in ' || period.compared_with || ' says'",
    ):
        assert words in page, words
    # The plan names the two options the page hands a chart, and there is no third.
    assert page.count("echartsOptions=") == 2
    assert " echartsOptions={{xAxis: {minInterval: 1}}} " in page
    assert page.count("splitArea: {show: false}") == 2
    assert "they are switched off so that the gap is dark." in _bullet(
        so_far, "A gap sets the period's days apart."
    )
    # The five groups and the five lengths, in the page's order.
    for names in (
        ("Playlists", "Albums", "Artist pages", "Spotify-made playlists", "Not recorded"),
        ("Under 15 min", "15 to 30 min", "30 to 60 min", "1 to 2 hours", "2 hours or more"),
    ):
        places = [page.index(f"({number}, '{name}'") for number, name in enumerate(names, start=1)]
        assert places == sorted(places), names
    # The sentence about what Spotify does not say is on the page as it is in the plan.
    not_recorded = (
        "Spotify gives no starting place for Liked Songs, radio, search or the queue, so those "
        'plays are under "Not recorded".'
    )
    assert page.count(not_recorded) == 1 and plan.count(not_recorded) == 1
    # The values the plan names are the ones staging accepts, and no other.
    staging = _read("transform/models/staging/_staging.yml")
    assert 'values: ["playlist", "album", "artist"]' in staging
    # Seven groups were the mockup's. No doc says the page has them, or links to the mockup.
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        assert "seven starting places" not in text, path.relative_to(ROOT)
    assert "Where plays start: seven" not in plan

    # The plan's table of pages still says what the page is for.
    pages = _section(plan, "## Pages")
    assert _table_row(pages, "Habits")[2] == (
        "Session totals, the listening clock (day of week by hour, in NZ time), every day for a "
        "year, where plays start, how long sessions last, and skips. Skips come from the "
        "export, so they stop on the day it was requested."
    )


def test_the_docs_say_every_page_is_built_and_warns_when_the_last_build_failed():
    # The README, the architecture, the data model and the phase 4 spec: every page of
    # step 1 is built, and each warns when the last dbt build had a failure.
    (built,) = [
        line for line in _read("README.md").splitlines() if line.startswith("The dashboard's pages")
    ]
    assert (
        " Every page warns at its top when the last dbt build had a failure, and links to Data "
        "health, which names what failed. It needs Node 24 and npm."
    ) in built
    (serve,) = [
        line for line in _read("docs/architecture.md").splitlines() if line.startswith("6. ")
    ]
    assert "exists, with all seven pages of step 1: " in serve
    assert (
        f"([ADR 0037](adr/{ADR_0037})). Every page reads those results too, and warns at its "
        "top when the last build had a failure. One source query hands the pages a row per play"
    ) in serve
    (so_far,) = [
        line
        for line in _read("docs/phases/phase-4-dashboard.md").splitlines()
        if line.startswith("**Built so far in step 1:**")
    ]
    assert (
        " Every page warns at its top when the last dbt build had a failure. Every page of "
        "step 1 is built ([the dashboard plan](../../dashboard/README.md))."
    ) in so_far
    model = _section(_read("docs/data-model.md"), "## Phase 4 models")
    assert (
        "All seven pages of the dashboard are built on these models: the Overview, Charts, "
        "Habits and Data health, and a detail page each for an artist, a song and a playlist. "
        "Data health shows whether the sync kept up, the possible gaps, the playlists with no "
        "name and whether playlist answers have kept up, each from a model below. How the last "
        "dbt build went comes from dbt's results file, which no model holds."
    ) in model
    # Seven pages are there, and no doc still says a page is to come.
    pages = sorted(path.name for path in (ROOT / "dashboard" / "pages").glob("*.md"))
    assert pages == [
        "artist.md",
        "charts.md",
        "data-health.md",
        "habits.md",
        "index.md",
        "playlist.md",
        "song.md",
    ]
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        for stale in (
            "The dashboard's first pages are built",
            "pages so far",
            "The detail pages come next",
            "The rest of Data health comes next",
            "The detail pages are not built yet.",
        ):
            assert stale not in text, f"{path.relative_to(ROOT)}: {stale}"

    # The plan's rule for every page, and the ADR's consequence.
    rules = _section(_read("dashboard/README.md"), "## Rules for every page")
    assert _bullet(rules, "A warning when the last dbt build failed.") == (
        "- **A warning when the last dbt build failed.** Every page, the detail pages included, "
        "shows a warning straight under its title, above everything else it draws, when the last "
        "dbt build had a failure: an icon and words, how many of its models and tests failed, "
        "and a link to the Data health page, which names them. A test that only warned is not a "
        "failure, and after a build with none no page shows the warning. Each page holds its "
        "own copy of the query and of the block, word for word, outside every other block of "
        "the page, so a detail page shows "
        "it with an item and without one. It is Evidence's own alert. The warning is about the "
        "build the site was built after: `make dashboard-build` reads dbt's results then."
    )
    assert (
        "- Every page reads the results, not only Data health: each shows a warning when the "
        "last build had a failure, and links to Data health."
    ) in _section(_read(f"docs/adr/{ADR_0037}"), "## Consequences").splitlines()
    # What the docs say is what each page holds: the query, the alert and the link.
    for name in pages:
        page = _read(f"dashboard/pages/{name}")
        assert "\n```sql build_warning\n" in page, name
        assert "\n{#if build_warning[0]?.failed > 0}\n\n<Alert status=warning>\n" in page, name
        assert "[Data health](/data-health/) names what failed.\n\n</Alert>\n" in page, name
        assert page.rpartition("\n```\n")[2].startswith("\n{#if build_warning[0]"), name


def test_adr_0037_puts_the_syncs_runs_in_dbt_and_reads_dbts_results_file_and_the_docs_follow_it():
    adr = _read(f"docs/adr/{ADR_0037}")
    assert adr.startswith(
        "# 0037: The sync's runs and gaps are dbt models, and the dashboard reads dbt's results "
        "file\n"
    )
    header = _header(ADR_0037)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-28" in header
    # It changes no older ADR's decision, so it has no pointer and no ADR points to it.
    assert not [line for line in header if line.startswith(("- **Changes:**", "- **Changed by:**"))]
    for path in sorted((ROOT / "docs" / "adr").glob("[0-9]*.md")):
        pointers = [line for line in _header(path.name) if line.startswith("- **Changed by:**")]
        assert not [line for line in pointers if ADR_0037 in line], path.name
    for heading in (
        "## Context",
        "## Decision",
        "## Why",
        "## Alternatives considered",
        "## Consequences",
    ):
        assert f"\n{heading}\n" in adr, heading

    # The six decisions, each under its own lead.
    decision = _section(adr, "## Decision")
    leads = re.findall(r"^\*\*(\d)\. ([^*]+)\*\*", decision, re.MULTILINE)
    assert leads == [
        ("1", "A new raw table, `raw.responses_api`, with one row per saved plays response."),
        ("2", "The runs, the gaps and the days are dbt models."),
        ("3", "The schedule's numbers are dbt vars, in `transform/dbt_project.yml`."),
        (
            "4",
            "One source query reads dbt's results file, and it is the only one that reads "
            "anything but `marts`.",
        ),
        ("5", "The site never says a build passed when it can't know."),
        ("6", "New Zealand text is made in dbt staging, with one exception."),
    ]
    for piece in (
        "An empty response is a row with zero plays.",
        "`raw.plays_api` is not changed: its rows, its key and its columns are as they were.",
        "The gap rule in `fct_possible_gaps` is the loader's rule, written again in SQL",
        "A test runs both on the same crafted syncs and on the fake warehouse and fails when "
        "they differ.",
        "`mart_playlist_answers` compares the two instants, and hands the page the verdict, "
        "the answer's time as staging's text and the play's New Zealand day and hour.",
        f"All six carry `user_id`, as the tables about my listening do ([ADR 0025]({ADR_0025}))",
        "A whole day has 36 runs ([ADR 0018](0018-sync-pauses-from-2-to-8-am.md)), counted "
        "from 2026-12-16, the first whole day under that schedule.",
        "So this table ends on the day of the load, and the days since the last run are in it, "
        "each with a zero, and each but the load's is short.",
        "Every day between is judged, the day the sync stopped included.",
        "`dashboard/sources/backtrack/build_results.sql` reads "
        "`transform/target/run_results.json` with DuckDB's own JSON reader, `read_json`.",
        "dbt's messages, the SQL it ran and its paths never reach the site.",
        "that one query, by its file name, reading that one path with that one function and "
        "those fields, once.",
        "the build stops, says to run `make build`, and leaves no site.",
        "It stops the same way when the build was stopped part way.",
        "dbt stopped with Ctrl-C still writes the file, with a result for each model and test "
        "that had finished and nothing for the rest: every result in it a pass.",
        "The two must be of one run, and every model and test the manifest lists must have a "
        "result.",
        "A file from a build that failed is a whole file: the site is built and says the build "
        "failed.",
        "A build that dbt could not start stops it as well.",
        "So `make build` removes that one file just before it starts dbt, and the look then "
        "finds none.",
        "A load that no build followed stops it too.",
        "So the look, which is Python and not a source query, opens the warehouse read-only, "
        "reads the newest load time in the raw tables, and stops when that is not before the "
        "time the results file was written.",
        "The page judges none of this.",
        "(`last_fetched_at_nz`, one new column on `stg_playlists` and `dim_playlist`, with "
        "their rows and keys unchanged)",
        "It is the single exception, and a test fails if any other source query names a time "
        "zone.",
    ):
        assert piece in decision, piece
    # The six models it lists are the ones built, each in the layer it names, and they are
    # the six that joined the tables with `user_id`.
    listed = re.findall(r"^- `(\w+)` \((staging|marts)\): ", decision, re.MULTILINE)
    assert [name for name, _ in listed] == LISTENING_TABLES[7:]
    for name, layer in listed:
        assert (ROOT / "transform" / "models" / layer / f"{name}.sql").is_file(), name
        columns = _staging_columns(name) if layer == "staging" else _marts_columns(name)
        assert columns[0] == "user_id", name
    # The numbers it gives are the project's own.
    project = _read("transform/dbt_project.yml")
    for setting in (
        "  sync_page_size: 50\n",
        "  sync_runs_per_day: 36\n",
        '  sync_runs_per_day_from: "2026-12-16"\n',
    ):
        assert setting in project, setting
    # Why the runs need a table of their own: what a run is, and not that a quiet run comes
    # back empty. The sync keeps no cursor, so a quiet run gets the last 50 plays again.
    context = _section(adr, "## Context")
    for piece in (
        "so a run with nothing new gets the same 50 again.",
        "Only a table with one row per response counts a run whatever it held, an empty one "
        "included.",
    ):
        assert piece in context, piece
    staged_runs = _read("transform/models/staging/stg_sync_runs.sql")
    for wrong in ("quiet evening are empty", "usual answer", "exactly the quiet days", "overnight"):
        assert wrong not in adr and wrong not in " ".join(staged_runs.split("\n-- ")), wrong
    # The options not picked, each with its lead.
    alternatives = _section(adr, "## Alternatives considered")
    for lead in (
        "Count runs from `raw.plays_api`.",
        "A row of nulls in `raw.plays_api` for an empty response.",
        "Ask AWS how often the function ran.",
        "The loader writes a table of gaps.",
        "An intermediate model for the gap rule.",
        "A seed for the schedule's numbers.",
        "Evidence's JavaScript source for the results file.",
        "Compare a playlist's answer with its last play in a source query.",
        "Load the results into a raw table after `make build`.",
        "A dbt `on-run-end` hook that writes the results to a table.",
        "End the days where `dim_date` ends.",
        "Make `dim_date` run on to the day of the load.",
        "The page says when the results are older than the last load.",
        "Count the results, or trust dbt's exit status.",
        "Have the look compile the project again.",
        "Convert the results file's time on the page.",
        "A results file for each warehouse.",
    ):
        assert f"- **{lead}**" in alternatives, lead
    consequences = _section(adr, "## Consequences")
    for piece in (
        "The build is 24 models and 183 tests: `PASS=207`. It was 18 models and 130 tests.",
        "on a fake build the sync reads as late.",
        "Fake and real builds share one results file, and nothing tells the two apart.",
        "This limit is stated, not caught.",
        "After `make load`, `make dashboard-build` stops until `make build` has run.",
        "Only `make build` removes the old results file.",
        "No source query reads a play's own instant, and that rule stands: the playlist "
        "check's comparison is in dbt, and its source query reads one mart.",
        "If dbt renames a status, the query counts the new word as a failure, never as a pass.",
    ):
        assert piece in consequences, piece
    # Nothing real and nothing private in it.
    for banned in ("arn:aws", "backtrack-raw-", "s3://", "spotify:track:", "\u2014", "notion"):
        assert banned not in adr.lower(), banned
    assert not re.search(r"\d{12}", adr)

    # The index lists it last, and says what it decided.
    index = _read("docs/adr/README.md").strip().splitlines()
    assert index[-2].startswith(f"- [0037]({ADR_0037}): ")
    for piece in (
        "`raw.responses_api`",
        "`transform/target/run_results.json`, the only thing read outside `marts`",
        "the single exception to staging",
        "`make dashboard-build` stops when that file can't say how the last build went.",
    ):
        assert piece in index[-2], piece

    # The data model says what each of the six is, with the columns built.
    data_model = _read("docs/data-model.md")
    for name in LISTENING_TABLES[7:]:
        (built,) = [
            line for line in data_model.splitlines() if line.startswith(f"`{name}` is built")
        ]
        layer = "staging" if name.startswith("stg_") else "marts"
        columns = _staging_columns(name) if layer == "staging" else _marts_columns(name)
        named = built.partition("Its columns: ")[2].partition(".")[0]
        assert _names_in(named) == columns, name
        assert f"in `{layer}`" in built, name
        assert f"It carries `user_id` ([ADR 0025](adr/{ADR_0025}))." in built, name
    (raw,) = [
        line for line in data_model.splitlines() if line.startswith("`raw.responses_api` is built")
    ]
    assert _names_in(raw.partition("Its columns: ")[2].partition(".")[0]) == [
        "user_id",
        "fetched_at",
        "source_file",
        "plays",
        "loaded_at",
    ]
    assert f"([ADR 0037](adr/{ADR_0037}))" in raw
    sources = _read("transform/models/staging/_sources.yml")
    assert "      - name: responses_api\n" in sources

    # The dashboard plan says how the page reads the pipeline, each rule in its own bullet.
    plan = _read("dashboard/README.md")
    for lead, pieces in {
        "No picker.": ("Every time on it is New Zealand time, made text by dbt.",),
        "The sync is judged as of the last load.": (
            '"✓ On schedule" means the last run was no more than 8 hours before that load, and '
            '"✗ Late" that it was more',
            "Exactly 8 hours is not late.",
            "A site built from the fake data always reads as late, and that is not a fault: the "
            "status is as of the load",
        ),
        "Runs per day.": (
            "A run that failed saved nothing, so it is not counted.",
            "`make load OFFLINE=1` asks the bucket for no newer runs and still stamps the load "
            "with the time now, so the days since that copy was last topped up show too few "
            "runs or none, though the sync ran.",
            '"▲ Short day" is a day with fewer',
            '"No verdict" is a day before 2026-12-16',
            "the last 30 New Zealand days up to the day of the last load, zero included",
            'A day with no run has no bar, so its label says so: "▲ 8 Jan: 0".',
            "after a sync that stopped, the day it stopped is judged like any other, and each "
            "day after it but the load's has a zero and is short.",
        ),
        "N of M expected runs.": ("A day with more than 36 counts as 36.",),
        "Possible gaps.": (
            '"⚠ Open" is a gap nothing fills.',
            '"✓ Filled by the export" is one the export covers',
        ),
        "Playlists with no name": (
            "are counted as information, not as a fault",
            "The page counts them and lists none by name; the other pages show each as "
            '"Spotify-made playlist".',
        ),
        "Playlist answers.": (
            "Only playlists that have had an answer are judged.",
            '"✓ Kept up" means each has an answer at least as new as its own last play.',
            "dbt compares the two instants, in `mart_playlist_answers`, and the page is handed "
            "the verdict: no source query reads a play's own instant.",
        ),
        "The last dbt build.": (
            "A warning alone is not a failure",
            "No message, SQL or path from dbt reaches the site.",
            "A build that warned or skipped says how many, and never that every model and test "
            "passed.",
        ),
        "One results file for fake and real builds.": (
            "So after a fake build, run `make build` again before building the real site.",
            "Nothing catches this: a build of the other warehouse that finished after this one's "
            "last load is taken for this one's",
            "Nothing catches dbt run by hand, without `make`, on a model that doesn't compile "
            "either: only `make build` removes the old file.",
            f"([ADR 0037](../docs/adr/{ADR_0037}))",
        ),
        "Each count is a whole number.": (
            'By the rule for every page ("Whole numbers", below), each number a tile, a table '
            "column or the chart shows names the format `num0`",
            "each number in a sentence is written by `printf` with a separator",
            "The line at the expected runs hides its value, which no setting formats, and the "
            "words under the chart's title name it.",
            "The test that holds the rule for every page lists this page's figures too.",
        ),
        "The last build's results must be there.": (
            "it stops, says to run `make build`, and leaves no site",
            "A build stopped part way, with Ctrl-C, leaves a file of passes with nothing for "
            "the models and tests it never reached.",
            "every model and test that lists must have a result, or the build stops the same way.",
            "A build that failed leaves a whole file, so the site is built and says so.",
            "A `make load` that no `make build` followed stops the build too: the look opens the "
            "warehouse read-only, reads the newest load time in its raw tables, and the results "
            "file must have been written after it.",
            "`make build` removes the last build's file before it starts dbt, so there is none "
            "to read.",
            "The page judges none of this.",
        ),
    }.items():
        bullet = _bullet(plan, lead)
        for piece in pieces:
            assert piece in bullet, f"{lead} {piece}"
    assert (
        "| `sources/backtrack/*.sql` | The source queries. Each reads the `marts` schema and "
        "nothing else, but one: `build_results.sql` also reads dbt's results file "
        f"([ADR 0037](../docs/adr/{ADR_0037})) |"
    ) in plan
    assert "| `build_results_check.py` | " in plan
    assert (ROOT / "dashboard" / "build_results_check.py").is_file()

    # CLAUDE.md's rule on where a time is converted names the one exception, and its two
    # changes for this ADR are that clause and the list of tables with `user_id`.
    (timestamps,) = [
        line for line in _read("CLAUDE.md").splitlines() if line.startswith("- **Timestamps:**")
    ]
    assert timestamps == (
        "- **Timestamps:** store in UTC. Convert to `Pacific/Auckland` in dbt staging only. The "
        "one exception is the dashboard's `build_results.sql`, which converts the time in dbt's "
        f"results file, a time no model can reach ([ADR 0037](docs/adr/{ADR_0037}))."
    )
    # The README says when `make dashboard-build` stops for want of a build.
    assert (
        "It stops, too, when `make load` ran after the last `make build`, or that build was "
        "stopped part way or could not start: run `make build` first."
    ) in _read("README.md")
    # The README says why a site built from fake data reads as late.
    assert (
        "On a site built from the fake data it says the sync is late: the status is as of the "
        "load, and the fake responses' fetch times are weeks before any load."
    ) in _read("README.md")

    # No doc that describes the plan still gives the build's count from before the sync's
    # models as today's, or says the Data health page is only a start.
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        for stale in (
            "passes 148 checks",
            "passes 148 dbt checks",
            "130 tests and the 18 models",
            "the 18 models",
            "`PASS=148`",
            "PASS=148 ",
            "eighteen models",
            "builds and tests the eighteen",
            "eleven tables",
            "Saves four tables",
            "passes 200 checks",
            "passes 206 checks",
            "182 tests and the 24 models",
            "177 tests and the 23 models",
            "twenty-three models",
            "builds and tests the twenty-three",
            "the start of the Data health page",
            "the rest of Data health",
            "The rest of the page is not built.",
        ):
            assert stale not in text, f"{path.relative_to(ROOT)}: {stale}"


def test_the_dashboard_plan_says_how_the_detail_pages_count():
    plan = _read("dashboard/README.md")
    so_far = _section(plan, "## Built so far")
    pages = {
        kind: _read(f"dashboard/pages/{kind}.md") for kind in ("artist", "song", "playlist")
    }

    assert _table_row(so_far, "Artist")[2] == (
        "One artist, for all time: the first and the last day played, plays with their share, "
        "the rank among artists, different songs, the most played month, plays per month, the "
        "7 most played songs, and where the plays start. Under them, the list of every artist "
        "to pick from."
    )
    assert _table_row(so_far, "Song")[2] == (
        "One song, for all time: its album and its artist, the first and the last day played, "
        "plays with their share, the rank among songs, the most played month, plays per "
        "month, and where the plays start. Under them, the list of every song to pick from."
    )
    assert _table_row(so_far, "Playlist")[2] == (
        "One playlist, since the first sync: plays with their share, the rank among "
        "playlists, different songs, the most played month, plays per month, and its 7 most "
        "played songs. Under them, the list of every playlist to pick from."
    )
    assert "\nHow the detail pages count, on top of that:\n" in so_far
    assert so_far.index("How the Habits page counts") < so_far.index(
        "How the detail pages count"
    )
    details = so_far[so_far.index("How the detail pages count") :]

    # The rules these pages settled, each in a bullet of its own.
    for lead, pieces in {
        "What gets a page.": (
            "Each song and each playlist with a counted play, and each artist who is the "
            "primary artist of a song with one.",
            "Two with the same name are two, told apart by ID.",
            "Where a name is missing or empty the page shows a word, never a blank: "
            '"(no name)" for a song, an artist, an album or a playlist, as on the Charts '
            "page.",
            '"(no artist yet)" is said only of a song with no artist, and "(no album yet)" '
            "only of a song with no album.",
            'A playlist Spotify made stays "Spotify-made playlist".',
        ),
        "One page for each kind, with a list to pick from.": (
            "The other shape was one built page for every artist, song and playlist.",
            "`make detail-shape` runs `dashboard/detail_pages_shape.py`, which opens the "
            "warehouse read-only, counts the pages that shape would need, and prints `yes` "
            "when they are more than 600 and `no` otherwise.",
            "Only `make` reads `.env`, so the script run by hand would answer for the fake "
            "warehouse: the target is the way to run it.",
            "600 pages took 285 seconds and 1,000 took 400.",
            "The script printed `yes` on my warehouse, so the site has one page for each kind",
        ),
        "The address says which one.": (
            "A page's address carries the ID, as in `/artist/?id=` and the artist's ID, and "
            "never a name.",
            "With no ID the page opens on the most played one.",
            "A text box shortens it to the names that hold what is typed, whatever their "
            "case and accents, and a name in the list opens that one on the same page.",
            "Where a page writes an ID into a link it is percent-encoded, so an ID with `&`, "
            "`#` or `+` in it still opens its own page.",
        ),
        "Nothing is drawn until it is for the address.": (
            "a blank moment under the header, never another one's figures",
            "Each page reads its address in one query, `asked`, which is the one piece of "
            "JavaScript in a page's queries.",
            "A query that fails in the browser, as when a data file does not load, counts as "
            "settled: the page opens and Evidence's own error shows in that query's place, so "
            "a failure is never a page that stays blank.",
            "While the site is built a failed query stops `make dashboard-build`.",
        ),
        "Not found.": (
            "An ID that nothing in the list has shows a sentence saying so and a link back to "
            "Charts, and no figure.",
            "A NUL in the ID is read as a space, because the browser's DuckDB cannot take "
            "one inside a query: `?id=t%00b` asks for the ID `t b`.",
            "No ID of Spotify's holds a space, so such an address is not found too.",
        ),
        "All time, with no pickers.": (
            "A detail page has no period picker and no grain picker, and compares nothing.",
            'A day is shown as a date, never as "yesterday".',
        ),
        "The totals.": (
            "the most played month, which goes to the earlier month on a tie",
            "The first day played is the first-play mart's",
            "A rank tie goes to the name that sorts first, then to the ID, so a rank is the "
            "Charts page's rank for all time.",
            "Every count and every place in a list is drawn in full",
            'A count inside a sentence has its thousands separator, as in "Among 5,996 songs".',
        ),
        "Plays per month.": (
            "One bar for every New Zealand month the warehouse holds, zero included, so the "
            "bars add up to the plays.",
        ),
        "The 7 most played songs": ("A tie goes to the name that sorts first.",),
        "Where an artist's or a song's plays start.": (
            "Each playlist the warehouse has a name for is a group under its own name, most "
            "played first.",
            'Then come four groups that are always listed, zero included: "Albums", "Artist '
            'pages", "Spotify-made playlists" for a playlist with no name in `dim_playlist`, '
            'and "Not recorded".',
            "Albums are one group and not named one by one.",
            "Something not played since the first sync day shows a sentence and never a zero, "
            "and something played before it too says since when the page counts.",
        ),
        "A playlist's page counts since the first sync only": (
            "Its plays, share and rank are the Charts page's Playlists figures for all time.",
        ),
        "Covers follow the Charts page's rule.": (
            "An artist has no photo, so an artist's page shows the cover on that artist's "
            "Charts row.",
            "The markup is the Charts page's, word for word: the cover is the background of a "
            "linked grey square, with no image element.",
        ),
        "Stock components only": (
            "A name in a table is a link column, not the stock table's row link",
            "so the list has a text box and its own query.",
        ),
    }.items():
        bullet = _bullet(details, lead)
        for piece in pieces:
            assert piece in bullet, (lead, piece)

    # The number in the plan is the script's own, and so are the two builds it was read from.
    script = _read("dashboard/detail_pages_shape.py")
    assert "\nTHRESHOLD = 600\n" in script
    assert "600 pages took 285 seconds and 1,000 took 400" in script
    # Each page says what the plan says of it: all time, the 7 songs, and what "Not recorded"
    # holds.
    for kind in ("artist", "song"):
        assert "Every figure is for all time" in pages[kind], kind
        assert (
            "Spotify gives no starting place for Liked Songs, radio, search or the queue, so "
            'those plays are under "Not recorded".'
        ) in pages[kind], kind
    assert "The 7 most played. A tie goes to the name that sorts first." in pages["artist"]
    assert "The 7 most played from this playlist." in pages["playlist"]
    for kind, page in pages.items():
        assert "contentType=link linkLabel=" in page and "link=link" not in page, kind
        assert "<TextInput name=find " in page and "search=" not in page, kind
        assert "\nsidebar_link: false\n" in page, kind
        assert "sidebar_position" not in page, kind
        assert "[Back to Charts](/charts/)" in page, kind
    # The rule for every page says the detail pages have neither picker.
    rules = _section(plan, "## Rules for every page")
    assert (
        "- **The detail pages have neither picker.** Everything on an artist's, a song's or a "
        "playlist's page is for all time, and nothing there is compared."
    ) in rules.splitlines()
    # Nothing here points at the mockup, at private notes or at a real figure.
    for word in ("notion", "mockup link", "~/.claude", "scratch"):
        assert word not in details.lower(), word


def test_the_dashboard_plan_says_how_a_name_links_to_its_page():
    plan = _read("dashboard/README.md")
    so_far = _section(plan, "## Built so far")
    overview = _read("dashboard/pages/index.md")
    charts = _read("dashboard/pages/charts.md")
    for lead, pieces in {
        "A name opens its page.": (
            "Each song, artist and playlist named in the new favourites and in the three top "
            "lists is a link to its detail page, and so is each one on the Charts page.",
            "The link is made from the ID, percent-encoded as the detail pages' own links are, "
            "and never from the name: two songs with one name open two pages.",
            "A song with no artist yet has no artist link.",
            'A name that is missing or empty shows as "(no name)", as on the detail pages, so '
            "a link always has a word to click.",
            "In a table the name is a link column, as on the detail pages, and in the Overview's "
            "cards and lists it is a plain link.",
            "A table with a link column is not sorted by a click on a heading: Evidence would "
            "sort the names by the address under them, which is by ID.",
        ),
        "Names are links, tab by tab.": (
            "In the top 15 and among the number ones, a song's, an artist's and a playlist's "
            "name opens its detail page, and so does the artist beside a song.",
            "The artist beside an album is a link only when that artist has a page: a "
            "compilation's \"Various Artists\" is the primary artist of no song, so has none, "
            "and the name has no address.",
            "An album has no page and a playlist's owner is no artist, so on those tabs the "
            "column is plain text.",
            "The table is drawn afresh when a tab is picked, which keeps its columns in order "
            "when one changes from links to text.",
        ),
        "Back puts the pickers back.": (
            "A name opens its page in the same tab, and the browser's Back returns to the "
            "Overview or the Charts page with the period, the grain and the tab it opens on, "
            "not the ones that were picked.",
            "Evidence keeps a picker's value in the page and not in the address, so it is gone "
            "once another page is opened.",
        ),
        "A cell with no page looks like a link until it is pointed at.": (
            "In a column of links, a row with nothing to open keeps its words and has no "
            'address: "(no artist yet)" beside a song, an album\'s artist who has no page, and '
            "the sentence for a month with no number one.",
            "Pointing at a name with a page underlines it, and pointing at one without does "
            "nothing.",
            "Evidence's link column has no plain cell, and writing the link by hand would put "
            "a name into markup.",
        ),
    }.items():
        bullet = _bullet(so_far, lead)
        for piece in pieces:
            assert piece in bullet, piece
    # The two limits are under "Known limits", and the two rules where the pages' rules are.
    limits = so_far[so_far.index("\nKnown limits:\n") : so_far.index("How the Habits page counts")]
    assert "Back puts the pickers back." in limits
    assert "A cell with no page looks like a link until it is pointed at." in limits
    early = 'After a build that failed early, "As of the last load" can name the load before.'
    assert early in limits
    how = so_far[so_far.index("How the pages count:") : so_far.index("Known limits:")]
    assert "A name opens its page." in how and "Names are links, tab by tab." in how

    # What the plan says is what the pages have.
    for page in (overview, charts):
        assert "url_encode(" in page
        assert "openInNewTab" not in page
        assert "'(no name)'" in page
    assert "contentType=link" in charts and charts.count("sortable=false") == 2
    assert overview.count("<RankedList ") == 3
    assert charts.count("{#key inputs.tab}") == 2
    plain_on_albums = (
        "{#if inputs.tab === 'albums'}\n" '    <Column id=name title="Name" wrap=true />'
    )
    assert charts.count(plain_on_albums) == 2
    assert "{#if song.artist_link}<a href={song.artist_link}>" in overview


def test_adr_0038_makes_the_dashboard_dark_with_a_few_components_and_the_docs_follow_it():
    adr = _read(f"docs/adr/{ADR_0038}")
    assert adr.startswith("# 0038: The dashboard is dark only, with a few components of our own\n")
    header = _header(ADR_0038)
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-30" in header
    # It narrows a rule of the dashboard plan and changes no older ADR.
    assert not [line for line in header if line.startswith(("- **Changes:**", "- **Changed by:**"))]
    for heading in ("Context", "Decision", "Why", "Alternatives considered", "Consequences"):
        assert f"\n## {heading}\n" in adr, heading
    assert "- **Evidence's look with new colours only.**" in _section(
        adr, "## Alternatives considered"
    )
    index = [line for line in _read("docs/adr/README.md").splitlines() if line.startswith("- [")]
    assert index[-1].startswith(f"- [0038]({ADR_0038}): ")

    # Each place that describes the look points at it.
    plan = _read("dashboard/README.md")
    assert f"([ADR 0038](../docs/adr/{ADR_0038}))" in _bullet(
        _section(plan, "## Rules for every page"), "One look."
    )
    assert f"([ADR 0038](adr/{ADR_0038}))" in _read("docs/architecture.md")
    assert f"([ADR 0038](../adr/{ADR_0038}))" in _read("docs/phases/phase-4-dashboard.md")

    # What the plan says of the look is what the files hold.
    how = _section(plan, "## Built so far").split("\nHow the look is made:\n", 1)[1]
    how = how.split("\nHow the pages count:\n", 1)[0]
    config = _read("dashboard/evidence.config.yaml")
    assert "default: dark" in config and "switcher: false" in config
    components = sorted(path.stem for path in (ROOT / "dashboard/components").glob("*.svelte"))
    assert components == ["Card", "Cover", "Header", "RankedList"]
    for name in components:
        assert f"`{name}` is " in _bullet(how, "Four components of our own,"), name
    for path in (
        "pages/+layout.svelte",
        "components/look.css",
        "sources/backtrack/covers.sql",
        "static/spotify-logo.svg",
    ):
        assert f"`{path}`" in how, path
        assert (ROOT / "dashboard" / path).is_file(), path
    assert '<Details title="How this is counted">' in _read("dashboard/pages/index.md")
    # A cover with no image is linked on one page and not on the other, which a reader could
    # take for a mistake. tests/test_dashboard_look.py holds both.
    assert "has no image keeps its link on the Overview" in _section(adr, "## Consequences")
    assert "An album or a playlist that has no image keeps its link here" in _bullet(
        how, "A cover with no image shows the item's initials."
    )
    # Nothing here points at the mockup's address or at private notes.
    for text in (adr, how):
        for word in ("notion", "claude.ai", "~/.claude", "/users/", "scratch"):
            assert word not in text.lower(), word


def test_make_detail_shape_is_in_every_list_of_commands_and_is_the_way_to_run_the_script():
    makefile = _read("Makefile")
    (target,) = [line for line in makefile.splitlines() if line.startswith("detail-shape:")]
    assert "\ndetail-shape: ## " in makefile
    assert "\t$(PY) -m dashboard.detail_pages_shape\n" in makefile
    assert "(reads the warehouse, writes nothing)" in target

    # CLAUDE.md's Commands block: one line, the last, and the file names it nowhere else.
    instructions = _read("CLAUDE.md")
    block = _section(instructions, "## Commands").split("```bash\n", 1)[1].split("```")[0]
    assert block.splitlines()[-1] == (
        "make detail-shape  # print `yes` or `no`: would one built page for each artist, song "
        "and playlist be more pages than build in five minutes? (reads the warehouse, writes "
        "nothing)"
    )
    assert instructions.count("detail-shape") == 1

    # The README's block: after `make compare`, which reads the same warehouse.
    commands = (
        _section(_read("README.md"), "## Run it").split("```bash\n", 1)[1].split("```")[0]
    ).splitlines()
    line = (
        "make detail-shape  # print `yes` or `no`: would one built page for each artist, song "
        "and playlist be more pages than build in five minutes? (reads the warehouse "
        "`make build` built, writes nothing)"
    )
    assert line in commands
    assert commands[commands.index(line) - 1].startswith("make compare ")

    # The dashboard's own plan: in its block of commands, and named as the way to run the
    # script. No document tells anyone to run the file by its path.
    plan = _read("dashboard/README.md")
    how = _section(plan, "## How it is built and opened")
    assert (
        "make detail-shape               # print `yes` or `no`: more detail pages than build "
        "in five minutes?"
    ) in how.split("```bash\n", 1)[1].split("```")[0].splitlines()
    for path in ("README.md", "CLAUDE.md", "dashboard/README.md", "docs/architecture.md"):
        text = _read(path)
        assert "python dashboard/detail_pages_shape.py" not in text, path
        assert "PYTHONPATH=. " not in text, path

