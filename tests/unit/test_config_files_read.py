"""Reading the project's config files: every problem named with its file, line and column."""

from datetime import date

import pytest

from etl_craft.cli import main
from etl_craft.core.errors import ExitCode, MetadataFileError
from etl_craft.engine.repository.config_rows import TABLES
from etl_craft.services.config_files import cell, read_config_files

pytestmark = pytest.mark.unit

GOOD = {
    "tables.csv": "CATALOG_NAME,SCHEMA_NAME,TABLE_NAME\n,sales,orders\n",
    "pipelines.csv": "PIPELINE_CODE,PIPELINE_NAME,REFRESH_TYPE,SLA_HOURS,"
    "PIPELINE_PARAMETERS,START_CONDITION\n"
    'SALES,Sales,FULL,1.5,"{""TAGS"": [""sales""]}",\n'
    "MART,Mart,FULL,,,SALES.SUCCESS\n",
    "tasks.csv": "PIPELINE_CODE,TASK_CODE,TASK_TYPE,RUN_CONDITION,"
    "ACTIVE_FLAG\n"
    "SALES,load,SQL,,Y\n"
    "SALES,check,BUSINESS_RULES,load.SUCCESS,Y\n"
    "MART,build,SQL,,N\n",
    "task_parameters.csv": "PIPELINE_CODE,TASK_CODE,PARAMETER_NAME,PARAMETER_VALUE\n"
    'SALES,load,SELECT_QUERY,"SELECT id,\n       name FROM raw.orders"\n',
    "business_rules.csv": "PIPELINE_CODE,TASK_CODE,RULE_NAME,WAVE_NUMBER,"
    "RULE_TYPE,RULE_KEY_COLUMN,TARGET_CATALOG_NAME,TARGET_SCHEMA_NAME,TARGET_TABLE_NAME,RULE_SQL\n"
    "SALES,check,closed,1,REJECT,ROW_ID,,sales,orders,"
    "\"SELECT 1 FROM sales.customers c WHERE c.id = t.customer_id AND c.status = 'closed'\"\n",
}


def folder(tmp_path, **files):
    for name, content in (GOOD | {f"{key}.csv": value for key, value in files.items()}).items():
        if content is not None:
            (tmp_path / name).write_text(content, "utf-8")
    return tmp_path


def problems(tmp_path, **files):
    with pytest.raises(MetadataFileError) as caught:
        read_config_files(folder(tmp_path, **files))
    return str(caught.value)


def test_good_files_read_with_types_defaults_and_quoted_cells(tmp_path):
    read = read_config_files(folder(tmp_path))

    sales = read.rows["pipelines.csv"][("SALES",)].values
    assert (sales["SLA_HOURS"], sales["PIPELINE_PARAMETERS"], sales["CATCHUP_FLAG"]) == (
        1.5,
        {"TAGS": ["sales"]},
        "N",
    )
    assert sales["ACTIVE_FLAG"] == "Y"
    assert read.rows["tasks.csv"][("SALES", "check")].values["RUN_CONDITION"] == "load.SUCCESS"
    assert not read.rows["tasks.csv"][("MART", "build")].active
    query = read.rows["task_parameters.csv"][("SALES", "load", "SELECT_QUERY")]
    assert (query.line, query.values["PARAMETER_VALUE"]) == (
        3,
        "SELECT id,\n       name FROM raw.orders",
    )
    assert len(read.revision) == 12
    assert read_config_files(tmp_path).revision == read.revision
    (tmp_path / "tasks.csv").write_text(GOOD["tasks.csv"] + "SALES,extra,SQL,,Y\n", "utf-8")
    assert read_config_files(tmp_path).revision != read.revision


def test_a_byte_order_mark_is_ignored(tmp_path):
    (folder(tmp_path) / "pipelines.csv").write_text("﻿" + GOOD["pipelines.csv"], "utf-8")
    assert ("SALES",) in read_config_files(tmp_path).rows["pipelines.csv"]


def test_a_missing_folder_and_a_missing_file_are_named(tmp_path):
    with pytest.raises(MetadataFileError, match=r"no config folder at .*config export"):
        read_config_files(tmp_path / "config")
    read = read_config_files(folder(tmp_path, tasks=None))
    assert "tasks.csv" not in read.rows


def test_every_header_problem_is_named(tmp_path):
    found = problems(
        tmp_path,
        tasks="PIPELINE_CODE,TASK_TYPE,OWNER,TASK_TYPE\n",
        pipelines="",
    )
    assert "pipelines.csv is empty: write its header row (PIPELINE_CODE," in found
    assert "tasks.csv line 1: unknown column 'OWNER'; its columns are PIPELINE_CODE," in found
    assert "tasks.csv line 1: column TASK_TYPE appears more than once" in found
    assert "tasks.csv line 1: column TASK_CODE is missing; it needs a value in every row" in found


@pytest.mark.parametrize(
    ("file", "header", "expected"),
    [
        (
            "tasks",
            "PIPELINE_CODE,TASK_CODE,TASK_TYPE,HANDLER",
            "unknown column 'HANDLER'; its columns are PIPELINE_CODE, TASK_CODE, TASK_TYPE, "
            "RUN_CONDITION, TARGET_CATALOG_NAME, TARGET_SCHEMA_NAME, TARGET_TABLE_NAME, "
            "TARGET_ACTIVE_FLAG, ACTIVE_FLAG; HANDLER is now TASK_TYPE; delete the old TASK_TYPE "
            "column (INGESTION or ETL), then rename HANDLER to TASK_TYPE",
        ),
        (
            "pipelines",
            "PIPELINE_CODE,SLA_IN_HOURS",
            "SLA_IN_HOURS is now SLA_HOURS; rename the column",
        ),
        (
            "business_rules",
            "PIPELINE_CODE,TASK_CODE,BUSINESS_RULE_NAME",
            "BUSINESS_RULE_NAME is now RULE_NAME; rename the column",
        ),
    ],
)
def test_an_earlier_column_name_names_the_new_one(tmp_path, file, header, expected):
    assert expected in problems(tmp_path, **{file: header + "\n"})


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ("SALES,load,SQL", "line 2: 3 values for 5 columns; quote a value that holds a comma"),
        ("SALES,2load,SQL,,Y", "column TASK_CODE: '2load' is not a code"),
        ("SALES,load,ETL,,Y", "column TASK_TYPE: 'ETL' is not one of PYTHON, SQL"),
        ("SALES,load,SQL,,y", "column ACTIVE_FLAG: 'y' is not one of Y, N"),
        ("SALES,load,SQL,a.SUCESS,Y", "did you mean SUCCESS"),
        ('SALES,load,SQL,"AT_LEAST(0, a.SUCCESS, b.SUCCESS)",Y', "count from 1 to"),
        ("SALES,load,,,Y", "column TASK_TYPE: is empty; this column needs a value"),
        ("SALES,load,SQL,a.STATUS,Y", "position"),
        ("SALES,load,SQL,a.REJECTED > FAILED,Y", "expected a whole number"),
    ],
)
def test_a_bad_task_row_is_named_with_its_line_and_column(tmp_path, row, expected):
    header = GOOD["tasks.csv"].splitlines()[0]
    found = problems(tmp_path, tasks=f"{header}\n{row}\n")
    assert expected in found


@pytest.mark.parametrize(
    ("cells", "expected"),
    [
        ("SALES,Sales,FULL,1.5x,", "column SLA_HOURS: '1.5x' is not a number"),
        ("SALES,Sales,FULL,inf,", "column SLA_HOURS: 'inf' is not a finite number"),
        ('SALES,Sales,FULL,,"[1, 2]"', "column PIPELINE_PARAMETERS: is not a JSON object"),
        ("SALES,Sales,FULL,,{tags", "column PIPELINE_PARAMETERS: is not JSON"),
    ],
)
def test_a_bad_pipeline_value_is_named(tmp_path, cells, expected):
    header = GOOD["pipelines.csv"].splitlines()[0]
    assert expected in problems(
        tmp_path, pipelines=f"{header}\n{cells},\nMART,Mart,FULL,,,SALES.SUCCESS\n"
    )


def test_a_bad_date_is_named(tmp_path):
    found = problems(
        tmp_path,
        pipelines="PIPELINE_CODE,PIPELINE_NAME,REFRESH_TYPE,SCHEDULE_START_DATE\n"
        "SALES,Sales,FULL,2026-02-30\nMART,Mart,FULL,11/01/2026\n",
    )
    assert "line 2, column SCHEDULE_START_DATE: '2026-02-30' is not a date" in found
    assert (
        "line 3, column SCHEDULE_START_DATE: '11/01/2026' is not a date written YYYY-MM-DD" in found
    )


def test_duplicate_keys_self_dependencies_and_missing_references_are_named(tmp_path):
    found = problems(
        tmp_path,
        task_parameters="PIPELINE_CODE,TASK_CODE,PARAMETER_NAME,PARAMETER_VALUE\n"
        "SALES,load,RETRIES,1\nSALES,load,RETRIES,2\n",
        pipelines="PIPELINE_CODE,START_CONDITION\nMART,MART.ATTEMPTS > 1\n",
    )
    assert (
        "task_parameters.csv lines 2 and 3 both hold SALES.load RETRIES; keep one of them" in found
    )
    assert "pipelines.csv line 2" in found and "START_CONDITION" in found
    assert "ATTEMPTS" in found and "position" in found


def test_every_file_holds_its_table_with_active_flag_last():
    positions = {table.file: position for position, table in enumerate(TABLES)}
    assert set(GOOD) <= positions.keys()
    assert len(positions) == len(TABLES)
    assert all(
        positions[parent] < positions[table.file] for table in TABLES for _, parent in table.parents
    )
    assert all(table.columns[-1].name == "ACTIVE_FLAG" for table in TABLES)
    assert all(set(table.key) <= {column.name for column in table.columns} for table in TABLES)


@pytest.mark.parametrize(
    ("value", "written"),
    [
        (None, ""),
        (2.0, "2"),
        (0.0002, "0.0002"),
        (1e-05, "0.00001"),
        (date(2026, 11, 1), "2026-11-01"),
        ({"TAGS": ["sales"]}, '{"TAGS": ["sales"]}'),
        (3, "3"),
        ("it's", "it's"),
    ],
)
def test_values_are_written_as_the_files_hold_them(value, written):
    assert cell(value) == written


@pytest.mark.parametrize("verb", ["plan", "export"])
def test_the_config_option_after_a_verb_is_refused_not_taken_for_the_folder(verb, capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["config", verb, "--config", "elsewhere/craft-connector.yml"])
    assert stopped.value.code == ExitCode.USAGE
    assert "unrecognized arguments: --config" in capsys.readouterr().err


def test_legacy_source_file_requires_explicit_conversion(tmp_path):
    folder(tmp_path)
    (tmp_path / "source_columns.csv").write_text("TABLE_NAME,COLUMN_NAME\nraw.orders,id\n")
    with pytest.raises(
        MetadataFileError, match=r"unknown config CSV.*source_columns.csv.*columns.csv"
    ):
        read_config_files(tmp_path)


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ("raw,orders,id,INT,0,Y\n", "0 is less than 1"),
        ("raw,orders,id,INT,1,Y\nraw,orders,id,INT,2,Y\n", "both hold raw.orders.id"),
    ],
)
def test_column_file_names_bad_definitions(tmp_path, rows, message):
    folder(tmp_path)
    (tmp_path / "tables.csv").write_text("SCHEMA_NAME,TABLE_NAME\nraw,orders\n")
    (tmp_path / "columns.csv").write_text(
        "SCHEMA_NAME,TABLE_NAME,COLUMN_NAME,DATA_TYPE,COLUMN_POSITION,ACTIVE_FLAG\n" + rows
    )
    with pytest.raises(MetadataFileError, match=message):
        read_config_files(tmp_path)


@pytest.mark.parametrize("components", ["analytics,,orders", ",sales,", ",,orders"])
def test_partial_task_target_is_refused(tmp_path, components):
    message = problems(
        tmp_path,
        tasks="PIPELINE_CODE,TASK_CODE,TASK_TYPE,TARGET_CATALOG_NAME,TARGET_SCHEMA_NAME,TARGET_TABLE_NAME\n"
        f"SALES,load,SQL,{components}\n",
    )
    assert "both TARGET_SCHEMA_NAME and TARGET_TABLE_NAME" in message


@pytest.mark.parametrize("name", ["TARGET_OBJECT", "target_object", " TARGET_OBJECT "])
def test_target_parameter_is_refused_even_when_disabled(tmp_path, name):
    message = problems(
        tmp_path,
        task_parameters="PIPELINE_CODE,TASK_CODE,PARAMETER_NAME,PARAMETER_VALUE,ACTIVE_FLAG\n"
        f"SALES,load,{name},sales.orders,N\n",
    )
    assert "TARGET_OBJECT is derived" in message
    assert "tasks.csv" in message


@pytest.mark.parametrize("name", ["grants.csv", "projects.csv", "pools.csv"])
def test_admin_files_are_refused_as_unknown_files(tmp_path, name):
    path = folder(tmp_path) / name
    path.write_text("deliberately not CSV\n")
    with pytest.raises(MetadataFileError) as caught:
        read_config_files(tmp_path)
    assert name in str(caught.value)
    assert "unknown config CSV" in str(caught.value)


@pytest.mark.parametrize(
    ("rule", "expected"),
    [
        ("UP.ATTEMPTS = 1", "ATTEMPTS is not available"),
        ("UP.ERROR_CLASS = NONE", "ERROR_CLASS is not available"),
        ("project.pipeline.task.SUCCESS", "at most project.pipeline"),
    ],
)
def test_pipeline_config_names_the_position_of_task_only_references(tmp_path, rule, expected):
    found = problems(tmp_path, pipelines=f"PIPELINE_CODE,START_CONDITION\nMART,{rule}\n")
    for part in ("pipelines.csv line 2", "START_CONDITION", "position 1", expected, "correct"):
        assert part in found
