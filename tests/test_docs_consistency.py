"""The docs must agree on the phase plan recorded in ADR 0004 and ADR 0005.

Phase 1 is built on the Spotify Web API, and its sync runs on GitHub Actions every 30
minutes and lands in S3. The export is a phase 2 backfill. These tests fail if a doc, a
diagram or the env template drifts back to an older plan.
"""

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PHASE_1 = "docs/phases/phase-1-local-mvp.md"
PHASE_2 = "docs/phases/phase-2-automated-cloud.md"
# The list of every ADR, and the roadmap. Neither is in the README.
ADR_INDEX = "docs/adr/README.md"
ADR_0014 = "0014-sync-runs-every-30-minutes.md"
ADR_0015 = "0015-heartbeat-from-a-ping-service.md"
ADR_0016 = "0016-scheduler-and-lambda-run-the-sync.md"
ADR_0017 = "0017-terraform-grouped-into-modules.md"
PHASES_INDEX = "docs/phases/README.md"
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


def _mermaid_dashed(text: str) -> dict[str, bool]:
    """Node id -> True when the node carries the phase 2 class, which must draw a dashed line."""
    block = re.search(r"```mermaid\n(.*?)```", text, re.DOTALL)
    assert block, "no mermaid diagram"
    assert re.search(r"classDef p2 .*stroke-dasharray", block.group(1)), "p2 is not dashed"
    nodes = re.findall(r'^\s*(\w+)\[\(?"[^"]*"\)?\](:::\w+)?', block.group(1), re.MULTILINE)
    return {node_id: css == ":::p2" for node_id, css in nodes}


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
    assert "export" not in goal.lower()

    scope = _section(spec, "## Scope")
    assert "`raw.plays_api`" in scope
    assert "export" not in scope.lower()

    out_of_scope = _section(spec, "## Out of scope").splitlines()
    assert any(line.startswith("- The export") and "phase 2" in line for line in out_of_scope)


def test_phase_1_done_when_needs_no_history_before_the_first_sync():
    done_when = _section(_read(PHASE_1), "## Done when")
    assert "2022" not in done_when
    assert "export" not in done_when.lower()
    assert "fake API data" in done_when


def test_phase_2_holds_the_export_backfill_and_june_2022():
    spec = _read(PHASE_2)
    scope = _section(spec, "## Scope")
    assert "`raw.plays_export`" in scope
    assert "unions export and API" in scope
    assert "export wins" in scope
    # The sync is built in phase 1, and already runs in the cloud there.
    assert "`raw.plays_api`" not in scope

    assert "June 2022" in _section(spec, "## Done when")


def test_phase_1_sync_runs_in_the_cloud_and_the_rest_stays_local():
    spec = _read(PHASE_1)
    scope = _section(spec, "## Scope")
    cloud = _table_row(scope, "2")
    assert "Terraform" in cloud[2]
    assert "aws-setup.md" in cloud[2]
    sync = _table_row(scope, "3")
    assert sync[1] == "Sync"
    assert "GitHub Actions" in sync[2]
    assert "S3" in sync[2]
    assert "logs say nothing about plays" in sync[2]
    assert "MotherDuck" in _section(spec, "## Out of scope")

    # Phase 2 keeps the rest of the cloud work, and no longer creates the bucket.
    phase_2_scope = _section(_read(PHASE_2), "## Scope")
    assert "MotherDuck" in phase_2_scope
    assert "Dagster" in phase_2_scope
    assert "S3 raw zone created" not in phase_2_scope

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
    phase_1_scope = _table_row(roadmap, "1. Local MVP")[1]
    assert "API" in phase_1_scope
    assert "export" not in phase_1_scope.lower()
    phase_2_row = next(line for line in roadmap.splitlines() if line.startswith("| 2."))
    assert "export backfill" in phase_2_row

    assert "Phase 1 is API-first" in _read("CLAUDE.md")

    sources_row = _table_row(_read("docs/architecture.md"), "Sources")
    assert sources_row[1] == "API"
    assert "export" in sources_row[2]

    phase_1_models = _section(_read("docs/data-model.md"), "## Phase 1 models")
    model_rows = [line for line in phase_1_models.splitlines() if line.startswith("|")]
    assert any("`raw.plays_api`" in row for row in model_rows)
    assert not any("plays_export" in row for row in model_rows)

    sources = _read("docs/data-sources.md")
    headings = [line for line in sources.splitlines() if line.startswith("## ")]
    api_heading = next(line for line in headings if "Web API" in line)
    export_heading = next(line for line in headings if "export" in line)
    assert "phase 1" in api_heading
    assert "phase 2" in export_heading


def test_no_doc_still_carries_the_export_first_wording():
    # Phrases the export-first plan used. The ADRs are left out: they describe the old plan.
    stale = [
        r"from the (Spotify )?export alone",
        r"export only",
        r"fake export",
        r"recently played \(phase 2\)",
        r"phase 2 sync",
        r"hourly sync \(phase 2\)",
        r"API sync in phase 2",
    ]
    for path in _non_adr_docs():
        text = path.read_text(encoding="utf-8")
        for pattern in stale:
            assert not re.search(pattern, text, re.IGNORECASE), f"{path.name}: {pattern}"


def test_diagrams_draw_the_api_solid_and_the_export_dashed():
    for path in ("README.md", "docs/architecture.md"):
        dashed = _mermaid_dashed(_read(path))
        assert dashed["API"] is False, path
        assert dashed["SYNC"] is False, path
        assert dashed["EXP"] is True, path
        assert dashed["LOAD"] is True, path

    elements = json.loads(_read("docs/architecture.excalidraw"))["elements"]
    by_id = {element["id"]: element for element in elements}
    expected = {
        "Spotify Web API": "solid",
        "sync_recently_played.py": "solid",
        "Spotify export": "dashed",
        "load_export.py": "dashed",
    }
    style_of_box: dict[str, str] = {}
    for label, style in expected.items():
        text = next(
            element
            for element in elements
            if element["type"] == "text" and element["text"].startswith(label)
        )
        box = by_id[text["containerId"]]
        assert box["strokeStyle"] == style, label
        style_of_box[box["id"]] = style

    # An arrow leaving one of those boxes is drawn the same way as the box.
    arrows = [
        element
        for element in elements
        if element["type"] == "arrow"
        and (element.get("startBinding") or {}).get("elementId") in style_of_box
    ]
    assert len(arrows) == len(expected)
    for arrow in arrows:
        assert arrow["strokeStyle"] == style_of_box[arrow["startBinding"]["elementId"]]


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

    # No doc may still treat the cursor as undecided.
    questions = _section(_read(PHASE_1), "## Open questions")
    assert "Does the sync need a cursor" not in questions
    assert "The sync keeps no cursor ([ADR 0006](../adr/0006-sync-keeps-no-cursor.md))" in questions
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

    # The phase 2 plan keeps its rule, and names the one exception beside it.
    (separate,) = (
        line
        for line in _read(PHASE_2).splitlines()
        if line.startswith("- **Separate from the sync.**")
    )
    assert "never part of the sync" in separate
    assert "The one exception is playlist details" in separate
    assert f"([ADR 0008](../{link}))" in separate
    assert "playlist names" not in _section(_read(PHASE_2), "## Open questions")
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
    sync = _read("ingestion/sync_recently_played.py")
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
    from ingestion.auth import SCOPE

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
        "OIDC",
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
        # The workflow's role: its own pull request, who it trusts and what it may do.
        "| 3a | the GitHub OIDC provider and one IAM role for the workflow",
        "| 3b | the budget action",
        "`repo:Eldon-NCYG@71125829/backtrack@1471143370:ref:refs/heads/main`",
        "actions/oidc/customization/sub",
        "never add a workflow that runs on `pull_request_target`",
        "`If-None-Match: *`",
        "`terraform output -raw sync_role_arn`",
    ):
        assert phrase in runbook, phrase
    # The budget action: what it attaches, what it can't promise, and how to lift it.
    # Looked for inside its own section, so the section can't be emptied.
    _, found, rest = runbook.partition("About the budget action (PR 3b):")
    assert found
    budget_action = rest.partition("\nAbout the read-only role (PR 4):")[0]
    assert budget_action != rest, "the budget action section should end at the read-only role's"
    for phrase in (
        "attaches the policy `backtrack-sync-stop` to the workflow's role",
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
    spec = _read("docs/phases/phase-1-local-mvp.md")
    assert "**One sign-in on the laptop.**" in spec
    assert "**No access log.**" in spec
    # Neither the spec nor the ADR promises the block lasts until I lift it by hand, and
    # the spec owns up to the action being untested.
    assert "it has not been seen firing" in spec
    for path in ("docs/phases/phase-1-local-mvp.md", "docs/adr/0005-cloud-sync-in-phase-1.md"):
        assert "until I lift it" not in _read(path), path
    assert "possibly by AWS when the next month's budget starts" in _read(
        "docs/adr/0005-cloud-sync-in-phase-1.md"
    )

    assert "GitHub Actions secrets" in _read("docs/runbooks/spotify-api-setup.md")

    env = _read(".env.example")
    phase_1 = env.partition("# Phase 2")[0]
    assert re.search(r"^AWS_PROFILE=", phase_1, re.MULTILINE)
    assert re.search(r"^RAW_BUCKET=$", phase_1, re.MULTILINE)
    # Sign-in is short-lived. A long-lived key must never have a slot in the template.
    assert "AWS_ACCESS_KEY_ID" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env


def test_aws_runbook_says_how_to_deploy_the_sync_function_and_fill_its_parameters():
    from ingestion.lambda_handler import PARAMETERS

    runbook = _read("docs/runbooks/aws-setup.md")
    # The function has its own pull request, after the others, and the count in words is
    # the number of rows. Row 5 stays as the record of what that pull request added: the
    # schedule came in the next one.
    rows = re.findall(r"^\| (\d[ab]?) \|", runbook, re.MULTILINE)
    assert rows == ["1", "2", "3a", "3b", "4", "5", "6"]
    assert "| 5 | the sync's Lambda function, `backtrack-sync`, started by hand only" in runbook
    assert "It is built in seven pull requests" in runbook
    assert "six pull requests" not in runbook
    assert "five pull requests" not in runbook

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
    # What starts it changed in the next pull request, and the workflow's cron runs too
    # until the cutover. "Past the hour", so the ban on the old cadence's wording holds.
    starts = bullet("What starts it.")
    for phrase in (
        "From PR 6, EventBridge Scheduler starts it at :17 and :47 past the hour (UTC)",
        "The sync workflow's cron still runs too, until the cutover",
    ):
        assert phrase in starts, phrase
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
    assert "Sync ok: saved 1 response." in _read("ingestion/sync_recently_played.py")

    plan_again = bullet(order[3])
    assert "A second `terraform plan` must show no changes" in plan_again
    assert "don't apply" in plan_again

    # Two things to remember later: where a new refresh token goes, and the one number
    # that would put the placeholder back.
    assert "replace `/backtrack/sync/spotify_refresh_token` the same way" in bullet(
        "After `make auth`"
    )
    never = bullet("Never raise `value_wo_version`")
    assert "`infra/modules/sync/sync_secrets.tf`" in never
    assert "puts the placeholder back over the real value" in never

    # The repo is public: no value, no address, no ARN, no account ID and no bucket name.
    assert "http" not in function
    assert "arn:aws" not in function
    assert "backtrack-raw-" not in function
    assert not re.search(r"\d{12}", function)

    # The budget action stops the function's role and the schedule's as well as the
    # workflow's: three roles, each named with the pull request that added it.
    budget_action = runbook.partition("About the budget action (PR 3b):")[2].partition(
        "\nAbout the read-only role (PR 4):"
    )[0]
    for phrase in (
        "to the workflow's role, from PR 5 to the sync function's role and from PR 6 to the "
        "schedule's role",
        "on the workflow's role, from PR 5 the function's and from PR 6 the schedule's",
        "From PR 6 that means all three roles",
    ):
        assert phrase in budget_action, phrase
    assert "both roles" not in runbook

    # The workflow's cron runs until the cutover, so the runbook still sends a stopped
    # schedule to GitHub. This runbook, the README and the architecture doc are the three
    # docs that name the new scheduler: the cutover's pull request updates every other doc
    # that says GitHub schedules the sync.
    assert "**The schedule stopped:** GitHub disables schedules" in runbook
    named_in = (
        ROOT / "docs" / "runbooks" / "aws-setup.md",
        ROOT / "README.md",
        ROOT / "docs" / "architecture.md",
    )
    others = [path for path in _non_adr_docs() if path not in named_in]
    assert len(others) == len(_non_adr_docs()) - 3
    for path in others:
        assert "eventbridge" not in path.read_text(encoding="utf-8").lower(), path.name


def test_architecture_doc_and_its_diagrams_say_scheduler_and_lambda_run_the_sync():
    architecture = _read("docs/architecture.md")

    # The flow: what starts the sync now, and that the workflow is still on beside it.
    flow = _section(architecture, "## Flow")
    for phrase in (
        "The API sync runs every 30 minutes: EventBridge Scheduler starts a Lambda function "
        f"that runs it ([ADR 0016](adr/{ADR_0016}), "
        "[ADR 0014](adr/0014-sync-runs-every-30-minutes.md)).",
        "A scheduled GitHub Actions workflow ran it first and stays on beside it until the "
        "cutover ([ADR 0005](adr/0005-cloud-sync-in-phase-1.md)).",
        f"A heartbeat alerts me when it has stopped ([ADR 0015](adr/{ADR_0015})).",
        "The workflow's logs are public, so the sync prints nothing about plays",
    ):
        assert phrase in flow, phrase

    # The table: the new scheduler first, the workflow only until the cutover.
    today = _table_row(architecture, "Scheduling")[1]
    assert today.startswith(
        "EventBridge Scheduler starts the sync's Lambda function every 30 minutes"
    )
    assert "the GitHub Actions workflow's schedule runs beside it until the cutover" in today
    assert "`make all` by hand on my laptop" in today

    # No old wording that says GitHub Actions is what runs the sync, and no new one: every
    # line that names GitHub Actions says the workflow only runs until the cutover.
    for stale in (
        "every 30 min, GitHub Actions",
        "GitHub Actions sync + make",
        "runs every 30 minutes in GitHub Actions",
        "GitHub Actions runs the sync",
    ):
        assert stale not in architecture, stale
    mentions = [s for s in re.split(r"(?<=[.!?])\s+|\n", architecture) if "GitHub Actions" in s]
    assert len(mentions) == 2
    for sentence in mentions:
        assert "until the cutover" in sentence, sentence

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
    assert any(
        text.startswith("Orchestration:  AWS Scheduler sync + make (phase 1)") for text in words
    )
    assert not any("on GitHub" in text or "GitHub Actions sync" in text for text in words)
    # GitHub Actions still runs CI, and the diagram still says so.
    assert any("GitHub Actions CI on fake API data" in text for text in words)


def test_readme_says_scheduler_and_lambda_run_the_sync_beside_the_workflow_until_the_cutover():
    readme = _read("README.md")

    # What collects plays now, and the decision behind it.
    assert (
        "EventBridge Scheduler starts a Lambda function that runs it every 30 minutes "
        f"([ADR 0016](docs/adr/{ADR_0016}))"
    ) in readme
    # Both diagram boxes that say what runs the sync.
    assert (
        'SYNC["sync_recently_played.py<br/>every 30 min, EventBridge Scheduler + Lambda"]' in readme
    )
    assert "EventBridge Scheduler sync + make (P1)" in readme
    stack = next(line for line in readme.splitlines() if line.startswith("**Stack:**"))
    assert "AWS Lambda, EventBridge Scheduler" in stack
    assert "GitHub Actions (CI)" in stack
    assert "EventBridge Scheduler starts the sync every 30 minutes" in _section(readme, "## Run it")

    # The workflow's cron is still on, so the README must not say it is gone.
    assert "The workflow's schedule stays on beside it until the cutover" in readme
    # Nothing says GitHub Actions is what runs or schedules the sync today.
    for stale in (
        "it runs on GitHub Actions every 30 minutes",
        "every 30 min, GitHub Actions",
        "GitHub Actions sync + make",
        "a scheduled GitHub Actions workflow runs the sync",
        "the sync workflow ([docs/runbooks/aws-setup.md]",
    ):
        assert stale not in readme, stale
    # A list of old wordings can't catch a new one. So every sentence that names GitHub
    # Actions has to say which of its three parts it means: where the sync first ran, CI,
    # or the secrets it holds until the cutover.
    mentions = [s for s in re.split(r"(?<=[.!?])\s+|\n", readme) if "GitHub Actions" in s]
    assert len(mentions) == 3
    for sentence in mentions:
        assert any(
            marker in sentence for marker in ("It first ran on", "(CI)", "until the cutover")
        ), sentence

    # Where the credentials live now. The function reads its own from Parameter Store.
    # The whole sentence, so a fourth place can't be added to it unseen.
    privacy = _section(readme, "## Privacy")
    assert (
        "Spotify credentials live in three places only: `.env`, which is gitignored; "
        "AWS Parameter Store, encrypted; and, until the cutover, GitHub Actions secrets."
    ) in privacy
    for phrase in ("The sync prints nothing about plays",):
        assert phrase in privacy, phrase


def test_aws_runbook_says_what_starts_the_sync_function_and_what_emails_when_a_run_fails():
    runbook = _read("docs/runbooks/aws-setup.md")
    assert (
        "| 6 | one EventBridge Scheduler schedule, `backtrack-sync`, that starts the function "
        "at :17 and :47 past the hour (UTC)"
    ) in runbook

    # Its own section, between the function's and the tfvars step.
    heading = "About the schedule and alarm (PR 6):"
    assert runbook.index("About the sync function (PR 5):") < runbook.index(heading)
    rest = runbook.partition(heading)[2]
    section = rest.partition("\nOnce, before the first plan")[0]
    assert section != rest, "the schedule and alarm section should end before the tfvars step"

    def bullet(lead: str) -> str:
        return _bullet(section, lead)

    # What starts the function and when. The expression is the one ADR 0016 decided.
    decided = re.search(
        r"`cron\(\d+,\d+ \* \* \* \? \*\)`", _section(_read(f"docs/adr/{ADR_0016}"), "## Decision")
    ).group(0)
    assert decided == "`cron(17,47 * * * ? *)`"
    schedule = bullet("What starts the function.")
    for phrase in (
        "An EventBridge Scheduler schedule, `backtrack-sync`",
        "EventBridge Scheduler is AWS's managed cron",
        f"{decided} in UTC",
        "at :17 and :47 past the hour",
        "The flexible time window is off",
        "It sends the function no input",
    ):
        assert phrase in schedule, phrase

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

    # Two collectors until the cutover, and why that is safe.
    both = bullet("Until the cutover")
    for phrase in (
        "the sync workflow's cron keeps running too",
        "Both collecting at once is harmless",
        "([ADR 0006](../adr/0006-sync-keeps-no-cursor.md))",
    ):
        assert phrase in both, phrase

    # The steps list sends me here after the apply, after the line for the function.
    after = "After PR 6, confirm the alert email's subscription, run the fire drill, then watch"
    assert after in runbook
    assert runbook.index("After PR 5, do the first runs") < runbook.index(after)

    # A spent budget: the third role is named where I would look when the action fires.
    wrong = _section(runbook, "## If something looks wrong")
    assert "from PR 6 Scheduler can't start the function" in _bullet(
        wrong, "The budget action fired:"
    )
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


def test_env_example_puts_spotify_in_phase_1_and_the_export_in_phase_2():
    phase_1, marker, phase_2 = _read(".env.example").partition("# Phase 2")
    assert marker, "no '# Phase 2' section"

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
    assert "EXPORT_GLOB" in phase_2


def test_claude_md_sends_every_dated_note_to_the_learning_log():
    notes = _section(_read("CLAUDE.md"), "## Notes in Notion")
    log = _section(notes, "### The learning log")
    assert "to the `Learning Log` page" in log
    assert "Append only" in log
    # The old instruction appended dated notes to the phase page.
    assert "phase page" not in log
    assert "every dated note goes here" in notes
    assert "No dated notes" in notes
    # And nothing in the phase page instructions may ask for dated or appended notes.
    phase = _section(notes, "### The phase pages").lower()
    assert "dated" not in phase
    assert "append" not in phase


def test_claude_md_caps_each_learning_log_entry_at_one_or_two_one_line_bullets():
    notes = _section(_read("CLAUDE.md"), "## Notes in Notion")
    log = _section(notes, "### The learning log")
    cap = "then one or two bullets of one line each, each labelled as one of the kinds above"
    assert cap in log
    # No kind of note asks for more than its one line.
    assert "a line or two" not in log
    # The earlier cap, which still wrote too much.
    for looser in ("3 to 5", "three to five", "one or two sentences"):
        assert looser not in log, looser
    assert "Then add a `Noted in Notion:` line" in log
    # The cap shortens new entries; it doesn't license rewriting old ones.
    assert "never rewrite or delete what's already there" in log
    # The old wording set no limit.
    assert "a few bullets" not in log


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
        "same step that changes what it describes",
        # Decisions live in ADRs; the page changes only when one changes a stage.
        "a decision changes how a stage works",
        "source of truth",
        "edit it in place",
        "keep its status lines current",
        "must not contradict",
    ):
        assert phrase in phase, phrase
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


def test_claude_md_has_me_decide_and_explain_back_instead_of_writing_code():
    work = _section(_read("CLAUDE.md"), "## How to work with me")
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
        # The choices come before any code.
        "Wait for my pick and my reason before writing the code",
        "If there's no real choice, say so.",
    ):
        assert phrase in before, phrase
    after = bullet("Once the PR is open")
    for phrase in (
        "new or changed pipeline step",
        "three to five short questions",
        "correct what I get wrong",
        "A small fix gets one question or none",
        # The entry keeps the Learning Log's own worth-keeping test, and records the
        # corrected understanding, not a wrong answer.
        "If the step is worth a `Learning Log` entry",
        "after the quiz, from my corrected answers",
        # The change summary is already given by then, so the quiz carries this line.
        "end the quiz with its `Noted in Notion:` line",
    ):
        assert phrase in after, phrase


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
    assert "`make fake`" in live

    # The phase spec must not still ask a question the live check answered.
    questions = _section(_read(PHASE_1), "## Open questions")
    assert "two different tracks with the same `played_at`" in questions
    assert "Check on real data before choosing the key" not in questions


def test_env_example_says_the_local_raw_zone_must_be_inside_data():
    template = _read(".env.example")
    assert "Must be a folder inside data/, which git ignores." in template
    assert re.search(r"^RAW_ROOT=data/raw$", template, re.MULTILINE)
    # The same rule, in the words the sync fails with.
    assert "RAW_ROOT must be a folder inside data/." in _read("ingestion/sync_recently_played.py")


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

    # The ADRs, the runbooks and the workflow name the same six secrets: the five in this
    # ADR, and the heartbeat's, which ADR 0015 added.
    workflow = _read(".github/workflows/sync.yml")
    used = sorted(set(re.findall(r"secrets\.(\w+)", workflow)))
    assert len(used) == 6
    heartbeat = _section(_read(f"docs/adr/{ADR_0015}"), "## Decision")
    runbooks = "".join(
        _read(f"docs/runbooks/{runbook}.md")
        for runbook in ("aws-setup", "spotify-api-setup", "heartbeat-setup")
    )
    for secret in used:
        home = heartbeat if secret == "HEARTBEAT_URL" else decision
        assert f"`{secret}`" in home, secret
        assert secret in runbooks, secret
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
    assert re.search(r"^    timeout-minutes: 15$", workflow, re.MULTILINE)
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
    phases = _read(PHASES_INDEX)
    assert len([line for line in phases.splitlines() if re.match(r"\| \d\. ", line)]) == 5
    for spec in ("phase-1-local-mvp.md", "phase-2-automated-cloud.md", "later-phases.md"):
        assert f"]({spec})" in phases, spec
        assert (ROOT / "docs" / "phases" / spec).is_file()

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
    # same two minutes: read from each ADR and compared, not typed twice. tests/test_infra.py
    # ties Terraform's expression to ADR 0016's, so the three can't drift apart.
    cadence = re.search(r"at minutes (\d+) and (\d+) of every hour, UTC", decision)
    scheduled = re.search(
        r"`cron\((\d+),(\d+) \* \* \* \? \*\)` in UTC",
        _section(_read(f"docs/adr/{ADR_0016}"), "## Decision"),
    )
    assert cadence.groups() == scheduled.groups() == ("17", "47")
    # The cutover took the cron line out of the workflow, and nothing may put one back:
    # a second scheduler would be a second collector.
    workflow = _read(".github/workflows/sync.yml")
    assert "cron:" not in workflow
    assert "schedule:" not in workflow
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
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    assert len(workflows) >= 2
    checked = [
        *_non_adr_docs(),
        *workflows,
        ROOT / ".env.example",
        ROOT / "ingestion" / "sync_recently_played.py",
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

    # The runbook sets the check up to the ADR's numbers: 30 and 90 minutes make the
    # spec's two hours.
    runbook = _read("docs/runbooks/heartbeat-setup.md")
    assert "**period 30 minutes, grace 90 minutes**" in runbook
    assert "`gh secret set HEARTBEAT_URL` and paste the URL at the prompt, which doesn't echo" in (
        runbook
    )
    assert "Fire drill, before the schedule is merged." in runbook
    alert = _section(runbook, "## When the alert email arrives")
    for step in ("gh run list --workflow sync", "invalid_grant", "gh workflow enable sync"):
        assert step in alert, step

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
    # way the workflow's test does. A 429 that names a longer wait is not counted, which
    # is what "at the usual waits" says.
    from ingestion import sync_recently_played as sync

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
    # new bullet is the last one, so an earlier `Changed by` is still the first.
    earlier = {"0005": ADR_0014, "0013": ADR_0015}
    for number, name in changed.items():
        older = _read(f"docs/adr/{name}").partition("\n## Context\n")[0].splitlines()
        assert "- **Status:** accepted" in older, number
        pointers = [line for line in older if line.startswith("- **Changed by:**")]
        assert older[-1].startswith(f"- **Changed by:** [ADR 0016]({ADR_0016}). "), number
        assert pointers[-1] == older[-1], number
        if number in earlier:
            first_pointer = f"- **Changed by:** [ADR {earlier[number][:4]}]({earlier[number]})"
            assert len(pointers) == 2, number
            assert pointers[0].startswith(first_pointer), number
        else:
            assert len(pointers) == 1, number
            assert older[-2].startswith("- **Changes:**"), number


def test_adr_0017_groups_the_terraform_into_three_modules_with_a_moved_block_per_resource():
    adr = _read(f"docs/adr/{ADR_0017}")
    assert adr.startswith("# 0017: ")
    header = adr.partition("\n## Context\n")[0].splitlines()
    assert "- **Status:** accepted" in header
    assert "- **Date:** 2026-12-14" in header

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

    # The nine files are where the ADR says, and no longer where they were.
    for module, names in MOVED_TERRAFORM.items():
        for name in names:
            assert (ROOT / "infra" / "modules" / module / name).is_file(), name
            assert not (ROOT / "infra" / name).exists(), name
    # And the ADR's count of `moved` blocks is the number in the file.
    moved = _read("infra/moved.tf")
    assert len(re.findall(r"^moved \{", moved, re.MULTILINE)) == 32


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
    assert len(re.findall(r"^\| \d[ab]? \|", runbook, re.MULTILINE)) == 7

    # Each module's bullet names its folder and every file in it.
    for module, names in MOVED_TERRAFORM.items():
        holds = bullet(f"`{module}`")
        assert f"(`infra/modules/{module}/`)" in holds, module
        for name in names:
            assert f"(`{name}`)" in holds, name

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
    assert "`sync` gives `cost` the three roles the budget action stops" in wiring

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
        "For all 32 resources, reading the plan is the only check",
    ):
        assert phrase in plan, phrase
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
