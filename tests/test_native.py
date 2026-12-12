"""GitHub's own parent and blockers next to the At a glance rows (#188): the read, the merge, the pick, the map and `saani doctor`."""
import pytest

from saani import auto, board_server, config, doctor, glance, native

REPO = "acme/webshop"


@pytest.fixture(autouse=True)
def _config():
    config.use(config.Config(repo=REPO))


def table(blocked="—", parent="—"):
    return (f"## At a glance\n| Field | Value |\n|---|---|\n| Auto | ✅ Yes |\n| Needs the owner | No |\n| Blocked by | {blocked} |\n"
            f"| Parent | {parent} |\n\n## Context\nx\n")


def issue(n, blocked="—", parent="—", nat=None):
    return {"number": n, "title": f"issue {n}", "labels": [], "milestone": None, "body": table(blocked, parent), "type": "Task",
            **({"native": nat} if nat is not None else {})}


# ---------------------------------------------------------------- the read

LISTING = (f"1\tTask\t\t\t\t0\n"
           f"2\tTask\tTodo\tunstarted\thttps://api.github.com/repos/{REPO}/issues/9\t2\n"
           f"3\tTask\t\t\thttps://api.github.com/repos/other/repo/issues/9\t0\n")


def test_the_listing_gives_the_parent_and_the_blocker_count():
    types, statuses, links = native.parse_listing(LISTING, REPO)
    assert types == {1: "Task", 2: "Task", 3: "Task"} and statuses == {2: {"name": "Todo", "category": "unstarted"}}
    assert links == {2: {"parent": 9, "blocked": 2}}              # a parent in another repository is not read; no link, no entry


def test_only_an_issue_with_a_native_blocker_costs_a_call_and_only_open_blockers_count():
    calls = []

    def read(*args):
        calls.append(args)
        return "".join(f"{n}\t{s}\thttps://api.github.com/repos/{REPO}\n" for n, s in ((5, "open"), (6, "closed"), (7, "open")))
    got = native.read_native({2: {"parent": 9, "blocked": 3}, 4: {"parent": 8, "blocked": 0}}, REPO, read)
    assert got == {2: {"blocked_by": [5, 7], "other": [], "unreadable": False, "parent": 9},
                   4: {"blocked_by": [], "other": [], "unreadable": False, "parent": 8}}
    assert len(calls) == 1 and f"repos/{REPO}/issues/2/dependencies/blocked_by" in calls[0][2]


def test_the_pick_reads_the_listing_once_and_one_call_per_blocked_issue(monkeypatch):
    calls = []

    def fake_gh(*args):
        calls.append(args)
        return f"5\topen\thttps://api.github.com/repos/{REPO}\n" if "dependencies" in args[2] else LISTING
    monkeypatch.setattr(auto, "gh", fake_gh)
    types, statuses, links = auto.read_listing()
    assert links == {2: {"blocked_by": [5], "other": [], "unreadable": False, "parent": 9}}
    assert len(calls) == 2 and "state=open" in calls[0][2]


# ---------------------------------------------------------------- the merge

def test_native_only_row_only_both_agreeing_and_both_disagreeing():
    row = glance.parse(table(blocked="#5", parent="#9"))
    assert glance.merge(row, None)["blocked_by"]["issues"] == [5] and glance.merge(row, None)["parent"] == 9      # row only
    bare = glance.parse("no table")
    got = glance.merge(bare, {"blocked_by": [5], "parent": 9})                                                      # native only
    assert got["blocked_by"]["issues"] == [5] and got["parent"] == 9 and not glance.conflicts(bare, {"blocked_by": [5], "parent": 9}, {5, 9})
    nat = {"blocked_by": [5], "parent": 9}                                                                          # agreeing
    assert glance.merge(row, nat)["blocked_by"]["issues"] == [5] and glance.conflicts(row, nat, {5, 9}) == []
    other = {"blocked_by": [6], "parent": 8}                                                                        # disagreeing
    got = glance.merge(row, other)
    assert got["blocked_by"]["issues"] == [5, 6] and got["parent"] == 8
    said = glance.conflicts(row, other, {5, 6, 8, 9})
    assert len(said) == 2 and "#9" in said[0] and "#8" in said[0] and "#5" in said[1] and "#6" in said[1]


def test_a_row_naming_a_closed_blocker_is_no_conflict_and_the_row_keeps_its_date():
    row = glance.parse(table(blocked="#5 until 2026-12-30"))
    assert glance.conflicts(row, {"blocked_by": [6], "parent": None}, {6}) == []
    assert glance.merge(row, {"blocked_by": [6]})["blocked_by"]["date"] == "2026-12-30"


# ---------------------------------------------------------------- the pick, the map, doctor

def test_the_pick_leaves_an_issue_with_a_native_blocker_and_takes_it_when_that_is_on_dev(monkeypatch):
    issues = [issue(1, nat={"blocked_by": [2], "parent": None}), issue(2), issue(3, blocked="#2")]
    eligible, skipped = auto.choose(issues, set(), {}, "2026-12-12")
    assert [e["number"] for e in eligible] == [2]
    assert {s["number"]: s["reason"] for s in skipped} == {1: "blocked by #2", 3: "blocked by #2"}
    only_native, _ = auto.choose([issue(1, nat={"blocked_by": [4], "parent": None})], set(), {}, "2026-12-12")
    assert [e["number"] for e in only_native] == [1]               # the blocker #4 is not open: nothing holds it


def test_the_map_card_uses_the_merged_blockers():
    card = {"title": "x", "glance": glance.parse(table(blocked="#5")), "native": {"blocked_by": [6], "parent": None}}
    got = board_server.lifecycle(card, {6})
    assert got["blocked"] is True and got["blocked_by"] == [5, 6]
    assert board_server.lifecycle(card, {7})["blocked"] is False


def test_doctor_warns_for_a_disagreement_and_for_nothing_else():
    def card(n, blocked, parent, nat, state="OPEN"):
        return {"number": n, "title": f"t{n}", "state": state, "glance": glance.parse(table(blocked, parent)), "native": nat}
    board = [{"cards": [card(1, "#5", "#9", {"blocked_by": [6], "parent": 8}), card(2, "#5", "#9", {"blocked_by": [5], "parent": 9}),
                        card(3, "—", "—", {"blocked_by": [5], "parent": 9}), card(4, "#5", "#9", None),
                        card(5, "—", "—", None), card(6, "—", "—", None), card(7, "#5", "#9", {"blocked_by": [6], "parent": 8}, "CLOSED")]}]
    got = doctor.link_conflicts(board)
    assert [w["number"] for w in got] == [1, 1] and "Parent row names #9" in got[0]["warning"] and "Blocked by row names #5" in got[1]["warning"]
    assert "#1 t1: the Parent row" in doctor.render_warnings(got)
