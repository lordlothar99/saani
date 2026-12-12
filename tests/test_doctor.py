"""saani doctor: the issues whose profile is incorrect, each contradiction in words (saani/doctor.py), on the board, in the kanban and in
`saani status`."""
import json

import pytest

from saani import board_server as fp
from saani import doctor


def issue(n=1, labels=(), state="OPEN", status=None, **more):
    return {"number": n, "title": f"t{n}", "labels": list(labels), "state": state, "status": status, "milestone": "v1", **more}


def words(i, **kw):
    kw.setdefault("statuses_on", bool(i.get("status")))
    signals, found = fp.place_of(i, **kw)
    return doctor.problems(i, signals, found)


STARTED = {"name": "In progress", "category": "started"}


def test_a_clean_issue_has_no_problem():
    assert words(issue()) == []
    assert words(issue(labels=["in-dev"]), landed={1}) == []
    assert words(issue(status=STARTED), worktree={"ahead": 1}) == []


def test_closed_with_in_dev():
    assert words(issue(labels=["in-dev"], state="CLOSED")) == ["closed, yet labelled `in-dev`"]


def test_closed_with_in_main_is_a_problem_only_when_nothing_is_left_to_deploy(cfg):
    assert words(issue(labels=["in-main"], state="CLOSED")) == ["closed, yet labelled `in-main` with nothing to deploy"]
    cfg.deploy_command = ["deploy.sh"]
    assert words(issue(labels=["in-main"], state="CLOSED")) == []
    both = words(issue(labels=["in-dev", "in-main"], state="CLOSED"))
    assert both == ["closed, yet labelled `in-dev`", "`in-dev` and `in-main` together"]
    assert words(issue(labels=["in-main"], state="CLOSED", state_reason="NOT_PLANNED")) == ["closed, yet labelled `in-main` with nothing to deploy"]


def test_in_dev_and_in_main_together():
    assert "`in-dev` and `in-main` together" in words(issue(labels=["in-dev", "in-main"]))


def test_a_done_or_not_planned_status_on_an_open_issue():
    done, dropped = {"name": "Done", "category": "completed"}, {"name": "Not planned", "category": "not_planned"}
    assert words(issue(status=done)) == ["status Done on an open issue"]
    assert words(issue(status=dropped)) == ["status Not planned on an open issue"]
    assert words(issue(status=done, state="CLOSED")) == []


def test_a_started_status_with_no_worktree_branch_or_commit():
    assert words(issue(status=STARTED)) == ["status In progress, no worktree, no branch and no commit"]
    assert words(issue(status={"name": "In review", "category": "started"})) == ["status In review, no worktree, no branch and no commit"]
    assert words(issue(status=STARTED), session=True) == []                       # an agent on it is a worker
    assert words(issue(status=STARTED), worktree={"ahead": 0}) == []              # an empty worktree is a start
    assert words(issue(status=STARTED), landed={1}) != ["status In progress, no worktree, no branch and no commit"]


def test_commits_on_the_integration_branch_and_no_label():
    assert words(issue(), landed={1}) == ["commits `refs #1` on `dev`, yet no `in-dev` label"]
    assert words(issue(labels=["in-dev"]), landed={1}) == []


def test_an_idea_with_a_stage_label_is_off_the_map_but_listed():
    i = issue(labels=["idea", "in-dev"])
    signals, found = fp.place_of(i)
    assert found is None
    assert doctor.problems(i, signals, found) == ["labelled `idea` yet `in-dev`"]
    assert fp.off_map_problems([i, issue(2, ["idea"])]) == [
        {"number": 1, "title": "t1", "state": "OPEN", "place": None, "name": "off the map", "stage": "", "confidence": None,
         "problems": ["labelled `idea` yet `in-dev`"]}]


def test_any_other_contradiction_is_said_as_signal_and_place():
    i = issue(labels=["in-dev"])                               # open, in-dev, no commit on dev: the place found does not fit every signal
    got = words(i, worktree={"ahead": 1})
    assert got and got[0].startswith("Labels: ")


def test_the_board_cards_carry_the_problems_and_the_kanban_badges_them():
    board = fp.build_board([issue(1, ["in-dev"], "CLOSED"), issue(2)], [], set(), [], [])
    cards = {c["number"]: c for col in board for c in col["cards"]}
    assert cards[1]["problems"] == ["closed, yet labelled `in-dev`"] and cards[2]["problems"] == []
    kanban = {c["id"]: c for c in fp.build_kanban(board)["columns"]}
    badge = kanban["citadel"]["cards"][0]["badges"][0]
    assert badge["text"] == "incorrect profile" and badge["kind"] == "warn" and badge["why"] == cards[1]["problems"]
    assert not any(b["text"] == "incorrect profile" for c in kanban["backlog"]["cards"] + kanban["todo"]["cards"] for b in c["badges"])


def test_scan_lists_cards_and_off_map_issues_by_number():
    board = fp.build_board([issue(5, ["in-dev"], "CLOSED"), issue(3), issue(4, ["in-main", "in-dev"])], [], set(), [], [])
    rows = doctor.scan(board, fp.off_map_problems([issue(2, ["idea", "in-main"])]))
    assert [r["number"] for r in rows] == [2, 4, 5]
    assert rows[2]["name"] == "The Citadel" and rows[2]["confidence"] == "probable" and rows[0]["place"] is None


def test_the_hygiene_strip_is_replaced_by_the_problems_in_the_state():
    page = (fp.HERE / "map.html").read_text(encoding="utf-8")
    assert "DATA.problems" in page and "PROBLEMS(c)" in page and "closed_labelled" not in page and "landed_unlabelled" not in page


def test_render_and_summary():
    rows = [{"number": 7, "title": "t", "place": "citadel", "name": "The Citadel", "confidence": "probable", "problems": ["closed, yet labelled `in-dev`"]}]
    text = doctor.render(rows)
    assert text.splitlines() == ["1 issue with an incorrect profile:", "#7 t: probably in The Citadel (probable)", "    - closed, yet labelled `in-dev`"]
    assert doctor.render([]) == "every issue's profile is correct"
    assert doctor.summary(rows) == "1 issue has an incorrect profile: saani doctor" and doctor.summary(rows * 2) == "2 issues have an incorrect profile: saani doctor"
    assert doctor.summary([]) is None


def test_the_command_prints_the_list_and_exits_1_or_0(monkeypatch, capsys):
    rows = [{"number": 7, "title": "t", "place": "citadel", "name": "The Citadel", "confidence": "probable", "problems": ["p"]}]
    monkeypatch.setattr(doctor, "collect", lambda: rows)
    assert doctor.cmd_doctor(type("A", (), {"json": True})()) == 1
    assert json.loads(capsys.readouterr().out) == rows
    assert doctor.cmd_doctor(type("A", (), {"json": False})()) == 1 and "#7 t" in capsys.readouterr().out
    monkeypatch.setattr(doctor, "collect", lambda: [])
    assert doctor.cmd_doctor(type("A", (), {"json": True})()) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_status_says_how_many_issues_have_an_incorrect_profile(monkeypatch):
    rows = [{"number": 7}, {"number": 8}]
    monkeypatch.setattr(doctor, "collect", lambda: rows)
    assert doctor.status_line() == "2 issues have an incorrect profile: saani doctor"

    def refuse():
        raise SystemExit("gh failed")
    monkeypatch.setattr(doctor, "collect", refuse)
    assert doctor.status_line() is None                      # status never fails for it


def test_plain_status_reads_no_github_and_status_doctor_says_the_count(monkeypatch, capsys, repo_copy):
    import argparse
    from saani import core
    seen = []
    monkeypatch.setattr(doctor, "collect", lambda: seen.append(1) or [{"number": 1}])
    monkeypatch.setattr(core.activity, "processes", lambda: [])        # not a real PowerShell/ps listing of the machine: it is slow under load
    core.cmd_status(argparse.Namespace(action=None, stats=False))
    assert seen == [] and "incorrect profile" not in capsys.readouterr().out
    core.cmd_status(argparse.Namespace(action=None, stats=False, doctor=True))
    assert seen == [1] and "1 issue has an incorrect profile: saani doctor" in capsys.readouterr().out


def test_the_doctor_stops_with_gh_s_message_when_github_cannot_be_read(monkeypatch):
    run = lambda rc, out="", err="": (lambda *a, **k: type("R", (), {"returncode": rc, "stdout": out, "stderr": err})())  # noqa: E731
    monkeypatch.setattr(doctor.subprocess, "run", run(0, "[]"))
    doctor.probe("acme/webshop")
    monkeypatch.setattr(doctor.subprocess, "run", run(1, "", "not logged in"))
    with pytest.raises(SystemExit, match="gh failed: not logged in"):
        doctor.probe("acme/webshop")

    def missing(*a, **k):
        raise FileNotFoundError("gh")
    monkeypatch.setattr(doctor.subprocess, "run", missing)
    with pytest.raises(SystemExit, match="cannot run gh"):
        doctor.probe("acme/webshop")


def test_the_doctor_reads_the_issues_once_and_stops_when_gh_fails(monkeypatch):
    monkeypatch.setattr(fp, "tasks", lambda: [])
    monkeypatch.setattr(fp, "landing", lambda: None)
    monkeypatch.setattr(fp, "agents", lambda: [])
    monkeypatch.setattr(fp, "tests", lambda: {"runs": [], "tier1": []})
    monkeypatch.setattr(fp, "milestone_rows", lambda: [])
    monkeypatch.setattr(fp, "fetch_branches", lambda: None)
    monkeypatch.setattr(fp, "landed_refs", lambda: {1})
    monkeypatch.setattr(fp, "main_refs", lambda: None)
    monkeypatch.setattr(fp, "pull_request", lambda titles: {"open": None})
    fp._cache.clear()
    calls = []

    def read():
        calls.append(1)
        return {"board": [issue(1), issue(2, ["in-dev"], "CLOSED")], "open": [issue(1)], "closed": [issue(2, ["in-dev"], "CLOSED")], "settled": []}
    monkeypatch.setattr(fp, "issues", read)
    got = fp.read_board(strict=True)
    rows = doctor.scan(got["board"], got["off"])
    assert len(calls) == 1 and [(r["number"], r["problems"]) for r in rows] == [(1, ["commits `refs #1` on `dev`, yet no `in-dev` label"]),
                                                                                (2, ["closed, yet labelled `in-dev`"])]

    def broken():
        raise RuntimeError("gh failed")
    fp._cache.clear()
    monkeypatch.setattr(fp, "issues", broken)
    with pytest.raises(RuntimeError):
        fp.read_board(strict=True)
    assert not [c for col in fp.read_board()["board"] for c in col["cards"]]       # the page keeps drawing an empty board


TODO = {"name": "Todo", "category": "planned"}


def card(n, place="todo", glance=None, state="OPEN", labels=(), status=TODO):
    return {"number": n, "title": f"t{n}", "place": place, "state": state, "labels": list(labels), "glance": glance if glance is not None else {},
            "status": status}


YES = {"auto": {"fit": "yes", "why": ""}}


def test_a_todo_issue_with_no_readable_row_or_no_auto_row_is_a_warning():
    board = [{"id": "ready", "cards": [card(3), card(2, glance={"size": "M"}), card(4, glance=YES),
                                       card(5, place="backlog"), card(6, state="CLOSED")]}]
    got = doctor.unreadable(board)
    assert [w["number"] for w in got] == [2, 3]                          # by number; a table with an Auto row, other places and closed ones: none
    assert "no Auto row" in got[0]["warning"] and "no At a glance row Saani reads" in got[1]["warning"]
    assert all('flagged "no At a glance"' in w["warning"] and "`refs`" in w["warning"] for w in got)
    assert doctor.unreadable([]) == [] and doctor.render_warnings([]) == ""


def test_the_warning_names_only_what_is_really_missing():
    said = lambda g: doctor.unreadable([{"id": "ready", "cards": [card(1, glance=g)]}])[0]["warning"]       # noqa: E731
    both = said({"size": "M", "blocked_by": {"issues": [], "date": None, "text": ""}})
    gh_only = "only GitHub's own blockers are read"
    assert "default models" not in both and gh_only not in both
    only_blocked = said({"blocked_by": {"issues": [], "date": None, "text": ""}})
    assert "default models" in only_blocked and gh_only not in only_blocked
    assert gh_only in said({"size": "L"}) and "default models" not in said({"size": "L"})
    assert "default models" in said({}) and gh_only in said({})


def test_an_auto_value_that_cannot_be_read_is_a_warning():
    got = doctor.unreadable([{"id": "ready", "cards": [card(1, glance={"auto": {"fit": None, "why": "x"}}), card(2, glance=YES)]}])
    assert [w["number"] for w in got] == [1] and "Auto value cannot be read" in got[0]["warning"]


def test_without_statuses_the_backlog_is_eligible_too_but_never_an_idea_or_an_owner_issue():
    lab = doctor.config.Config().labels
    board = [{"id": "ready", "cards": [card(1, place="backlog"), card(2, place="backlog", labels=[lab["idea"]]), card(3, labels=[lab["answer"]]),
                                       card(4, place="backlog", labels=[lab["act"]]), card(5), card(6, place="tower")]}]
    assert [w["number"] for w in doctor.unreadable(board, statuses_on=False)] == [1, 5]
    assert [w["number"] for w in doctor.unreadable(board, statuses_on=True)] == [5]        # with statuses: Todo only (Backlog is the owner's "not now")


def test_with_statuses_an_issue_with_no_status_is_not_warned_about_as_the_pick_leaves_it():
    board = [{"id": "ready", "cards": [card(1, status=None), card(2), card(3, place="backlog", status=None)]}]
    assert [w["number"] for w in doctor.unreadable(board, statuses_on=True)] == [2]       # `choose`: "no status (Backlog)"
    assert [w["number"] for w in doctor.unreadable(board, statuses_on=False)] == [1, 2, 3]


def test_the_warning_says_what_the_run_does_unless_something_else_holds_it_back():
    said = doctor.unreadable([{"id": "ready", "cards": [card(1)]}])[0]["warning"]
    assert "unless something else holds it back" in said and "an auto run takes it" in said


def test_an_auto_row_left_as_the_templates_text_is_no_fit_and_is_warned_about():
    from saani import glance
    body = "## At a glance\n| Field | Value |\n|---|---|\n| Auto | ✅ Yes / 🟡 Partly: ... / ⛔ No: ... |\n"
    parsed = glance.parse(body)
    assert parsed["auto"]["fit"] is None
    got = doctor.unreadable([{"id": "ready", "cards": [card(1, glance=parsed)]}])
    assert "Auto value cannot be read" in got[0]["warning"]
    fit = lambda v: glance.parse(body.replace("✅ Yes / 🟡 Partly: ... / ⛔ No: ...", v))["auto"]["fit"]      # noqa: E731
    assert fit("🟡 Partly: x") == "partly"
    assert fit("⛔ No: waits for a ✅ from legal") == "no"          # a mark in the free text is only text: the owner's exclusion stands
    assert fit("✅ Yes (not ⛔)") == "yes"
    assert fit("🟡 Partly: the ⛔ part is X") == "partly"
    assert fit("✅ Yes / 🟡 Partly: ... / ⛔ No: ...") is None


def test_statuses_that_cannot_be_read_keep_the_profile_list_and_say_the_check_was_skipped(monkeypatch, capsys):
    from saani import board_server
    monkeypatch.setattr(doctor, "probe", lambda repo: None)
    failed = {"on": False, "error": "could not read the repo's issue statuses: boom"}
    monkeypatch.setattr(board_server, "read_board", lambda strict=False: {"board": [{"id": "ready", "cards": [card(8)]}], "off": [], "statuses": failed})
    rows = doctor.read()
    assert list(rows) == [] and rows.warnings == [] and "At a glance: not checked, the repo's statuses could not be read" in rows.notes[0]
    assert "profiles above used the statuses of the listed issues" in rows.notes[0]
    monkeypatch.setattr(doctor, "collect", lambda: rows)
    monkeypatch.setattr(doctor, "releases", lambda **k: None)
    assert doctor.cmd_doctor(type("A", (), {"json": False})()) == 0
    out = capsys.readouterr().out
    assert out.startswith("every issue's profile is correct") and "At a glance: not checked" in out and "boom" in out


def test_the_pick_and_the_doctor_share_the_answer_to_the_repo_has_statuses(monkeypatch):
    from saani import status
    assert status.has_statuses() is False                       # conftest: the invented repo has none
    status._cache["acme/webshop"] = [{"id": "1", "name": "Todo", "category": "planned"}]
    assert status.has_statuses() is True
    monkeypatch.setattr(status, "enabled", lambda: False)
    assert status.has_statuses() is False


def test_the_warning_is_printed_after_the_list_and_never_changes_the_exit_code(monkeypatch, capsys):
    warnings = doctor.unreadable([{"id": "ready", "cards": [card(3)]}])
    clean = doctor.Rows()
    clean.warnings = warnings
    monkeypatch.setattr(doctor, "collect", lambda: clean)
    assert doctor.cmd_doctor(type("A", (), {"json": False})()) == 0
    out = capsys.readouterr().out
    assert out.startswith("every issue's profile is correct") and "1 warning (not a profile problem):" in out and "#3 t3: it has no At a glance row Saani reads" in out
    assert doctor.cmd_doctor(type("A", (), {"json": True})()) == 0 and json.loads(capsys.readouterr().out) == []   # the JSON list is unchanged


def test_collect_carries_the_warnings_of_the_same_read(monkeypatch):
    monkeypatch.setattr(doctor, "probe", lambda repo: None)
    from saani import board_server
    monkeypatch.setattr(board_server, "read_board", lambda strict=False: {"board": [{"id": "ready", "cards": [card(8)]}], "off": [],
                                                                         "statuses": {"on": False, "error": None}})
    rows = doctor.read()                                  # `collect` is stubbed for every test by the conftest
    assert list(rows) == [] and [w["number"] for w in rows.warnings] == [8]


def test_read_decides_the_statuses_as_the_pick_does_not_from_the_listed_issues(monkeypatch):
    from saani import board_server, status
    monkeypatch.setattr(doctor, "probe", lambda repo: None)
    board = [{"id": "ready", "cards": [card(8, status=None), card(9)]}]
    monkeypatch.setattr(board_server, "read_board", lambda strict=False: {"board": board, "off": [], "iss": {"board": [issue(8)]},
                                                                         "statuses": dict(zip(("on", "error"), board_server.repo_statuses([issue(8)])))})
    assert [w["number"] for w in doctor.read().warnings] == [8, 9]                      # no statuses in the repo: both
    status._cache["acme/webshop"] = [{"id": "1", "name": "Todo", "category": "planned"}]  # statuses on, though no listed issue carries one
    assert [w["number"] for w in doctor.read().warnings] == [9]


def test_the_profiles_place_an_issue_with_no_status_in_backlog_when_the_repo_has_statuses(monkeypatch):
    """#196: the repo has statuses, no issue carries one yet: the doctor's profiles say Backlog (as the pick does), whatever the milestone."""
    from saani import board_server, status
    status._cache["acme/webshop"] = [{"id": "1", "name": "Todo", "category": "planned"}]
    plain = {**issue(4), "milestone": "v1.0.0", "status": None}
    board = board_server.build_board([plain], [], set(), [], [])
    assert [(c["number"], c["place"], c["problems"]) for col in board for c in col["cards"]] == [(4, "backlog", [])]
    status._cache["acme/webshop"] = None                  # the same issue in a repo without statuses: its milestone puts it in Todo
    without = board_server.build_board([plain], [], set(), [], [])
    assert [c["place"] for col in without for c in col["cards"]] == ["todo"]


def test_the_warnings_follow_a_non_empty_profile_list_and_the_exit_code_is_the_profile_s(monkeypatch, capsys):
    rows = doctor.Rows([{"number": 7, "title": "t", "place": "citadel", "name": "The Citadel", "confidence": "probable", "problems": ["p"]}])
    rows.warnings = doctor.unreadable([{"id": "ready", "cards": [card(3)]}])
    monkeypatch.setattr(doctor, "collect", lambda: rows)
    assert doctor.cmd_doctor(type("A", (), {"json": False})()) == 1
    out = capsys.readouterr().out
    assert out.index("1 issue with an incorrect profile:") < out.index("1 warning (not a profile problem):") < out.index("#3 t3:")


def test_the_help_and_the_texts_about_the_doctor_say_it_prints_warnings():
    import argparse
    sub = argparse.ArgumentParser().add_subparsers()
    doctor.add_parsers(sub)
    assert "warnings" in sub.choices["doctor"].format_help().replace("\n", " ")
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1]
    usage = next(l for l in (root / "docs/USAGE.md").read_text(encoding="utf-8").splitlines() if l.startswith("| `saani doctor"))
    assert "After the list it prints warnings" in usage and "At a glance" in usage
    skill = (root / "skills/doctor/SKILL.md").read_text(encoding="utf-8")
    assert "After the list the text output prints warnings" in skill and "At a glance" in skill
    assert "At a glance" in sub.choices["doctor"].format_help().replace("\n", " ")
