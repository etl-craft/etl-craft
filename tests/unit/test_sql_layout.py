import pytest

from fixtures.scripts import load

layout = load("sql_layout")

pytestmark = pytest.mark.unit


def test_a_long_line_is_refused_naming_its_place_and_length(tmp_path):
    path = tmp_path / "wide.sql"
    path.write_text("SELECT a\n" + "SELECT " + ", ".join(f"column_{n}" for n in range(12)) + "\n")
    [problem] = layout.long_lines(path)
    assert problem.startswith(f"{path}:2: ") and "expected at most 100" in problem


def test_only_a_lone_string_literal_may_run_longer(tmp_path):
    words = "x" * 120
    alone = tmp_path / "alone.sql"
    alone.write_text(f"SELECT\n    '{words}',\n    'it''s'\n")
    assert layout.long_lines(alone) == []
    beside = tmp_path / "beside.sql"
    beside.write_text(f"SELECT '{words}' AS note\n")
    assert len(layout.long_lines(beside)) == 1


def test_same_accepts_layout_and_refuses_any_change_to_code_or_comments():
    before = "SELECT a, 'x  y' AS b -- two words\nFROM t WHERE a = 1"
    after = "SELECT\n    a,\n    'x  y' AS b -- two\n-- words\nFROM t\nWHERE a = 1"
    assert layout.same(before, after)
    assert not layout.same(before, after.replace("'x  y'", "'x y'"))  # whitespace in a literal
    assert not layout.same(before, after.replace("a = 1", "a = 2"))
    assert not layout.same(before, after.replace("-- words", "-- word"))
    assert not layout.same("SELECT ab FROM t", "SELECT a b FROM t")  # one name split in two
