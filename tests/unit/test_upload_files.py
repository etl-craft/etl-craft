"""Streamed upload verification and hostile workbook boundaries."""

import hashlib
import re
import zipfile

import pytest

from etl_craft.core.errors import HandlerError
from etl_craft.core.upload_copy import verified_upload
from etl_craft.core.upload_reader import UploadReader, check_file
from etl_craft.core.uploads import UploadFile, UploadInfo

pytestmark = pytest.mark.unit


def file_info(path, name=None):
    data = path.read_bytes()
    return UploadFile(
        1,
        "alice",
        name or path.name,
        len(data),
        hashlib.sha256(data).hexdigest(),
        path,
        stored_name="1-data.csv",
    )


def test_copy_verifies_stream_before_publishing(tmp_path):
    expected = UploadInfo(
        7, "alice", "input.csv", 4, hashlib.sha256(b"a|b\n").hexdigest(), stored_name="7-input.csv"
    )
    copied = verified_upload(tmp_path, expected, iter([b"a|", b"b\n"]))
    assert copied.path.read_bytes() == b"a|b\n"
    assert copied.account == "alice"


def test_hash_mismatch_publishes_no_script_input(tmp_path):
    expected = UploadInfo(
        7, "alice", "input.csv", 4, hashlib.sha256(b"a|b\n").hexdigest(), stored_name="7-input.csv"
    )
    with pytest.raises(HandlerError) as failure:
        verified_upload(tmp_path, expected, iter([b"a|c\n"]))
    for value in ("upload 7", expected.sha256, hashlib.sha256(b"a|c\n").hexdigest(), "restore"):
        assert value in str(failure.value)
    assert not (tmp_path / "7/content").exists()
    assert not list((tmp_path / "7").iterdir())


def test_text_reader_preserves_quoted_pipes_and_encoding(tmp_path):
    path = tmp_path / "data.txt"
    path.write_bytes('id|name\n1|"André|team"\n'.encode("latin-1"))
    upload = file_info(path)
    check_file(upload, "TXT", 1000, "latin-1")
    assert list(UploadReader(upload, "TXT", "latin-1").rows()) == [
        ("id", "name"),
        ("1", "André|team"),
    ]


@pytest.mark.parametrize("name", ["input.xls", "input.xlsm", "input.csv"])
def test_binary_or_unsupported_extension_is_refused(tmp_path, name):
    path = tmp_path / name
    path.write_bytes(b"PK\x03\x04\0binary")
    with pytest.raises(HandlerError, match="corrected file"):
        check_file(file_info(path), "CSV", 1000)


def test_macro_part_is_refused_before_excel_import(tmp_path):
    path = tmp_path / "data.xlsx"
    with zipfile.ZipFile(path, "w") as archive:
        for name in ("[Content_Types].xml", "xl/workbook.xml"):
            archive.writestr(name, "<root/>")
        archive.writestr("xl/vbaProject.bin", b"macro")
    with pytest.raises(HandlerError, match=r"vbaProject\.bin"):
        check_file(file_info(path), "XLSX", 10000)


def test_utf16_entity_definition_is_refused(tmp_path):
    path = tmp_path / "data.xlsx"
    xml = (
        '<?xml version="1.0" encoding="utf-16"?><!DOCTYPE root [<!ENTITY x "bad">]><root>&x;</root>'
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", xml.encode("utf-16"))
        archive.writestr("xl/workbook.xml", "<root/>")
    with pytest.raises(HandlerError, match="DTD"):
        check_file(file_info(path), "XLSX", 10000)


def staged_workbook(tmp_path, path):
    upload = verified_upload(tmp_path / "uploads", file_info(path), iter([path.read_bytes()]))
    assert upload.path.name == "content"
    check_file(upload, "XLSX", 10000)
    return upload


def test_staged_workbook_reads_typed_cells(tmp_path):
    import openpyxl

    path = tmp_path / "corrections.xlsx"
    workbook = openpyxl.Workbook()
    workbook.active.append(("id", "name", "LOCKED"))
    workbook.active.append((1, "Ada", True))
    workbook.save(path)
    workbook.close()
    upload = staged_workbook(tmp_path, path)
    assert list(UploadReader(upload, "XLSX").rows(schema={"LOCKED": bool})) == [
        ("id", "name", "LOCKED"),
        (1, "Ada", True),
    ]


def test_staged_unsaved_formula_names_sheet_and_cell(tmp_path):
    import openpyxl

    path = tmp_path / "formula.xlsx"
    workbook = openpyxl.Workbook()
    workbook.active.title = "Corrections"
    workbook.active["B2"] = "=1+1"
    workbook.save(path)
    workbook.close()
    upload = staged_workbook(tmp_path, path)
    with pytest.raises(HandlerError) as failure:
        list(UploadReader(upload, "XLSX", sheet_name="Corrections").rows())
    for value in ("Corrections", "B2", "no saved value", "recalculate"):
        assert value in str(failure.value)


def test_workbook_expansion_is_bounded_before_excel_import(tmp_path, monkeypatch):
    import etl_craft.core.upload_reader as reader

    path = tmp_path / "oversize.xlsx"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<root/>" * 50)
        archive.writestr("xl/workbook.xml", "<root/>")
    monkeypatch.setattr(reader, "MAX_EXPANDED_BYTES", 50)
    with pytest.raises(HandlerError, match=r"expanded bytes=.*expected"):
        check_file(file_info(path), "XLSX", 10000)


def test_xlsx_missing_extra_fails_before_team_script(tmp_path, monkeypatch):
    import etl_craft.core.upload_reader as reader

    path = tmp_path / "data.xlsx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", "<root/>")
        archive.writestr("xl/workbook.xml", "<root/>")

    def missing(name):
        raise ImportError(name)

    monkeypatch.setattr(reader.importlib, "import_module", missing)
    with pytest.raises(HandlerError, match=r"pip install etl-craft\[excel\]"):
        check_file(file_info(path), "XLSX", 10000)


@pytest.mark.parametrize("sheet", ["", "Corrections"])
def test_workbook_reader_uses_selected_sheet_and_saved_formula_values(tmp_path, sheet):
    import openpyxl

    path = tmp_path / "saved.xlsx"
    workbook = openpyxl.Workbook()
    workbook.active.title = "Corrections"
    workbook.active.append(["id", "amount"])
    workbook.active.append([1, "=1+1"])
    workbook.save(path)
    workbook.close()
    with zipfile.ZipFile(path) as archive:
        parts = [(item, archive.read(item)) for item in archive.infolist()]
    with zipfile.ZipFile(path, "w") as archive:
        for item, data in parts:
            if item.filename == "xl/worksheets/sheet1.xml":
                data = re.sub(rb"<f>1\+1</f><v\s*(?:/>|></v>)", b"<f>1+1</f><v>2</v>", data)
                assert b"<v>2</v>" in data
            archive.writestr(item, data)
    upload = file_info(path)
    check_file(upload, "XLSX", 100000)
    assert list(UploadReader(upload, "XLSX", sheet_name=sheet).rows()) == [
        ("id", "amount"),
        (1, 2),
    ]


def test_text_fields_are_bounded_by_the_file_ceiling_not_csvs_small_default(tmp_path):
    path = tmp_path / "large.csv"
    value = "x" * 200000
    path.write_text("id|value\n1|" + value + "\n")
    upload = file_info(path)
    check_file(upload, "CSV", 1024 * 1024)
    assert list(UploadReader(upload, "CSV").rows()) == [("id", "value"), ("1", value)]


@pytest.mark.parametrize(("value", "expected"), [(" true ", True), ("FALSE", False), ("", None)])
def test_upload_schema_types_declared_booleans_without_changing_other_fields(
    tmp_path, value, expected
):
    path = tmp_path / "data.csv"
    path.write_text(f"id|LOCKED\n1|{value}\n", encoding="utf-8")
    reader = UploadReader(file_info(path), "CSV")
    assert list(reader.rows(schema={"LOCKED": bool})) == [("id", "LOCKED"), ("1", expected)]
    assert list(reader.rows()) == [("id", "LOCKED"), ("1", value)]


@pytest.mark.parametrize("value", ["maybe", "1", "0", "NULL", "yes"])
def test_boolean_upload_schema_reports_the_file_row_column_value_and_remedy(tmp_path, value):
    path = tmp_path / "data.csv"
    path.write_text(f"id|LOCKED\n1|{value}\n", encoding="utf-8")
    with pytest.raises(HandlerError) as refusal:
        list(UploadReader(file_info(path), "CSV").rows(schema={"LOCKED": bool}))
    for part in (
        "upload 1",
        "data.csv",
        "row 2",
        "LOCKED",
        repr(value),
        "true, false",
        "corrected file",
    ):
        assert part in str(refusal.value)


@pytest.mark.parametrize("value", [True, False, None, "true", 1])
def test_workbook_boolean_schema_requires_boolean_cells_not_text_or_numbers(tmp_path, value):
    import openpyxl

    path = tmp_path / "data.xlsx"
    book = openpyxl.Workbook()
    book.active.append(("id", "LOCKED"))
    book.active.append((1, value))
    book.save(path)
    book.close()
    reader = UploadReader(file_info(path), "XLSX")
    if value is None or isinstance(value, bool):
        assert list(reader.rows(schema={"LOCKED": bool})) == [("id", "LOCKED"), (1, value)]
    else:
        with pytest.raises(HandlerError, match="boolean cells or empty"):
            list(reader.rows(schema={"LOCKED": bool}))


def test_workbook_whole_exponent_numbers_are_read_as_int_preserving_decimals_and_text(tmp_path):
    """Part B: whole numeric cells stored with an exponent become int, not float."""
    import zipfile

    import openpyxl

    raw = tmp_path / "raw.xlsx"
    path = tmp_path / "phones.xlsx"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(("phone_num", "fraction", "phone_text", "flag"))
    sheet.append((919876543210, 1.5, "9.1987654321E+11", True))
    book.save(raw)
    book.close()

    # Rewrite the numeric cell XML as Excel saves large numbers (scientific notation).
    with zipfile.ZipFile(raw, "r") as zin, zipfile.ZipFile(path, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "xl/worksheets/sheet1.xml":
                data = data.replace(b"<v>919876543210</v>", b"<v>9.1987654321E+11</v>")
            zout.writestr(info, data)

    rows = list(UploadReader(file_info(path), "XLSX").rows())
    assert rows[0] == ("phone_num", "fraction", "phone_text", "flag")
    phone_num, fraction, phone_text, flag = rows[1]
    assert type(phone_num) is int and phone_num == 919876543210
    assert type(fraction) is float and fraction == 1.5
    assert type(phone_text) is str and phone_text == "9.1987654321E+11"
    assert type(flag) is bool and flag is True


def test_workbook_numbers_above_2_to_53_use_shortest_decimal_form(tmp_path):
    """Whole workbook numbers above 2**53 never pick up IEEE-754 binary noise."""
    import zipfile

    import openpyxl

    raw = tmp_path / "raw_big.xlsx"
    path = tmp_path / "big.xlsx"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(("big_pos", "phone", "big_neg", "frac"))
    sheet.append((1.23456789012345e17, 919876543210, -1.23456789012345e17, 1.5))
    book.save(raw)
    book.close()

    with zipfile.ZipFile(raw, "r") as zin, zipfile.ZipFile(path, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "xl/worksheets/sheet1.xml":
                data = data.replace(b"<v>919876543210</v>", b"<v>9.1987654321E+11</v>")
            zout.writestr(info, data)

    rows = list(UploadReader(file_info(path), "XLSX").rows())
    big_pos, phone, big_neg, frac = rows[1]
    assert type(big_pos) is int and big_pos == 123456789012345000
    assert type(phone) is int and phone == 919876543210
    assert type(big_neg) is int and big_neg == -123456789012345000
    assert type(frac) is float and frac == 1.5
