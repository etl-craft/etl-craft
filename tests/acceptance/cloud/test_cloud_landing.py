"""Atomic landing and actual process loss on both cloud warehouses."""

import os

import pytest

from acceptance.cloud.test_cloud_sql_actions import close_world, cloud_world
from etl_craft.core.enums import TableFormat
from fixtures.cloud import DATABRICKS_VARS, SNOWFLAKE_VARS, require_variables
from fixtures.landing_crashes import (
    check_landing_exit,
    check_landing_inflight,
)
from fixtures.landing_load_rules import (
    LANDING_MATRIX_SECTIONS,
    check_landing_fan_out_and_evolution,
)

pytestmark = [
    pytest.mark.timeout(900),
    pytest.mark.usefixtures("engine_actor"),
    # Each case checks that the shared schema holds no staging table, so none may run alongside.
    pytest.mark.xdist_group("cloud-landing"),
]


@pytest.mark.parametrize(
    "vendor,variables",
    [
        pytest.param("Snowflake", SNOWFLAKE_VARS, marks=pytest.mark.cloud_snowflake),
        pytest.param("Databricks", DATABRICKS_VARS, marks=pytest.mark.cloud_databricks),
    ],
)
@pytest.mark.parametrize(
    "point", ["landing.before_publish", "landing.before_commit", "landing.after_commit", "inflight"]
)
def test_cloud_landing_crash_and_retry(tmp_path, monkeypatch, vendor, variables, point):
    prefix = vendor.upper()
    require_variables(prefix, variables)
    fields = {name.lower(): f"ETL_CRAFT_TEST_{prefix}_{name}" for name in variables}
    schema = os.environ[f"ETL_CRAFT_TEST_{prefix}_SCHEMA"]
    w = cloud_world(tmp_path, vendor, fields, TableFormat.NATIVE, schema, isolated=True)
    w.kind = prefix.lower()
    try:
        if point == "inflight":
            check_landing_inflight(w, monkeypatch)
        else:
            check_landing_exit(w, monkeypatch, point)
    finally:
        close_world(w)


_CLOUD_LANDING_SECTIONS = [
    *LANDING_MATRIX_SECTIONS,
    ("fan_out_evolution", check_landing_fan_out_and_evolution),
]


@pytest.mark.parametrize(
    "vendor,variables",
    [
        pytest.param("Snowflake", SNOWFLAKE_VARS, marks=pytest.mark.cloud_snowflake),
        pytest.param("Databricks", DATABRICKS_VARS, marks=pytest.mark.cloud_databricks),
    ],
)
@pytest.mark.parametrize(
    ("name", "check"), _CLOUD_LANDING_SECTIONS, ids=[n for n, _ in _CLOUD_LANDING_SECTIONS]
)
def test_cloud_landing_load_rules(tmp_path, vendor, variables, name, check):
    prefix = vendor.upper()
    require_variables(prefix, variables)
    fields = {k.lower(): f"ETL_CRAFT_TEST_{prefix}_{k}" for k in variables}
    schema = os.environ[f"ETL_CRAFT_TEST_{prefix}_SCHEMA"]
    w = cloud_world(tmp_path, vendor, fields, TableFormat.NATIVE, schema, isolated=True)
    w.kind = prefix.lower()
    target = f"land_lr_{name}"
    try:
        check(w, target)
    finally:
        w.execute(f"DROP TABLE IF EXISTS {w.name(target)}")
        w.execute(f"DROP TABLE IF EXISTS {w.name(target)}__rejects")
        close_world(w)
