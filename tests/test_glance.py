"""saani/glance.py: the At a glance table of an issue, read the same way for the map and the auto run."""
import pathlib

from saani import glance

BODY = """## At a glance
| Field | Value |
|---|---|
| Auto | 🟡 Partly: the data model yes; the layout follows the owner's review |
| Deploy | None (Saani itself is a tool on the owner's PC) |
| Needs the owner | Act: choose the notification channel |
| Blocked by | #13, #17 |
| Parent | #6 |

## Context
| Auto | ✅ Yes |
"""


def test_the_table_is_read_row_by_row():
    p = glance.parse(BODY)
    assert p["auto"] == {"fit": "partly", "why": "the data model yes; the layout follows the owner's review"}
    assert p["deploy"] is None
    assert p["needs_owner"] == {"kind": "act", "what": "choose the notification channel"}
    assert p["blocked_by"] == {"issues": [13, 17], "date": None, "text": "#13, #17"}
    assert p["parent"] == 6                                  # a later table or row named like one never overrides the first


def test_each_answer_of_each_row_has_its_meaning():
    row = lambda name, value: glance.parse(f"## At a glance\n| Field | Value |\n|---|---|\n| {name} | {value} |\n")
    assert row("Auto", "✅ Yes")["auto"]["fit"] == "yes"
    assert row("Auto", "⛔ No: changes the guard")["auto"] == {"fit": "no", "why": "changes the guard"}
    assert row("Long run", "🟡 Partly: the old row name")["auto"] == {"fit": "partly", "why": "the old row name"}      # issues written before the rename
    assert row("Deploy", "restart the server")["deploy"] == "restart the server"
    assert row("Needs the owner", "No (decided)")["needs_owner"] == {"kind": "none", "what": ""}
    assert row("Needs the owner", "Answer: which channel?")["needs_owner"] == {"kind": "answer", "what": "which channel?"}
    assert row("Blocked by", "—")["blocked_by"] == {"issues": [], "date": None, "text": ""}
    assert row("Blocked by", "2026-12-01")["blocked_by"]["date"] == "2026-12-01"
    assert row("Parent", "—")["parent"] is None


def test_the_size_row_is_s_m_or_l_in_any_case_and_anything_else_is_none():
    row = lambda value: glance.size_of(f"## At a glance\n| Field | Value |\n|---|---|\n| Size | {value} |\n")
    assert [row(v) for v in ("S", "M", "L")] == ["S", "M", "L"]
    assert [row(v) for v in ("s", "m", "l", " m ")] == ["S", "M", "L", "M"]
    assert row("M (one area, several files)") == "M" and row("L: several modules") == "L"
    assert [row(v) for v in ("", "XL", "big", "—", "none", "2", "S / M / L")] == [None] * 7      # unknown, or the template left as it is
    assert glance.parse("## At a glance\n| Field | Value |\n|---|---|\n| Size | huge |\n")["size"] is None
    assert glance.size_of(BODY) is None and glance.size_of("no table") is None and glance.size_of(None) is None   # no row: no size, no error
    assert glance.size_of("## At a glance\n| Field | Value |\n|---|---|\n| SIZE | l |\n") == "L"


def test_the_issue_templates_as_shipped_carry_no_size():
    root = pathlib.Path(__file__).resolve().parent.parent / ".github" / "ISSUE_TEMPLATE"
    for name in ("feature.md", "bug.md", "task.md"):
        text = (root / name).read_text(encoding="utf-8")
        assert "| Size |" in text, name
        assert glance.size_of(text) is None, name


def test_a_size_with_a_note_in_brackets_is_that_size():
    row = lambda value: glance.size_of(f"## At a glance\n| Field | Value |\n|---|---|\n| Size | {value} |\n")
    assert row("M (one area, several files)") == "M" and row("S") == "S" and row("L (guard code and/or CI)") == "L"


def test_an_issue_without_the_table_says_nothing():
    assert glance.parse("Just some words\n| a | b |") == {} and glance.parse(None) == {}


def test_blocked_while_a_named_issue_is_open_or_the_date_is_ahead():
    p = glance.parse(BODY)
    assert glance.is_blocked(p, {17, 20}) and not glance.is_blocked(p, {20})
    dated = glance.parse("## At a glance\n| Field | Value |\n|---|---|\n| Blocked by | 2026-12-01 |\n")
    assert glance.is_blocked(dated, set(), "2026-11-22") and not glance.is_blocked(dated, set(), "2026-12-02")
    assert not glance.is_blocked({}, {1})


def test_deploy_blocked_only_by_the_marker():
    def body(v):
        return "## At a glance\n| Field | Value |\n|---|---|\n| Deploy | " + v + " |\n"
    for v in ("⛔ Do not deploy: migration first", "Do not deploy yet", "Don't deploy", "don’t deploy"):
        assert glance.deploy_blocked(body(v)), v
    for v in ("None", "No", "—", "restart the server", "Nothing"):
        assert glance.deploy_blocked(body(v)) is None, v
    assert glance.deploy_blocked("no table") is None
