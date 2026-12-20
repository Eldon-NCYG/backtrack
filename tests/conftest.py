"""Fixtures more than one test file uses."""

import pytest
from dbt_runs import (
    TRANSFORM,
    duckdb_files_under,
    python_module,
    raw_snapshot,
    run_dbt,
    transform_listing,
)


@pytest.fixture(scope="session")
def built(tmp_path_factory):
    """One clean `dbt build` on the fake week, in a temp folder: fake data, the loader, dbt.

    Built once for the whole run, since each dbt run takes a few seconds. Tests only read
    its warehouse: one that needs to change the rows copies the file first.
    """
    work = tmp_path_factory.mktemp("dbt")
    python_module("ingestion.fake_api", work)
    python_module("ingestion.load_api", work)
    warehouse = work / "data" / "fake" / "listening.duckdb"
    before = duckdb_files_under(TRANSFORM)
    listing = transform_listing()
    raw_before = raw_snapshot(warehouse)
    result, target = run_dbt(work, warehouse, "clean")
    return {
        "work": work,
        "warehouse": warehouse,
        "result": result,
        "target": target,
        "duckdb_files_before": before,
        "transform_before": listing,
        "raw_before": raw_before,
    }
