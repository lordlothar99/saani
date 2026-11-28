"""saani/history.py: the history of an issue (timeline, comments, git) says where its path went wrong, and `saani doctor --fix` sets its
profile right. Recorded fixtures: the lists gh and git gave for an issue; no network."""
import argparse

import pytest

from saani import board_server as fp
from saani import comments, doctor, history, stagelog
from saani import status as issue_status

D27, D28 = "2026-11-27T10:00:00Z", "2026-11-28T09:00:00Z"
IN_REVIEW = {"name": "In review", "category": "started"}
IN_PROGRESS = {"name": "In progress", "category": "started"}
TODO = {"name": "Todo", "category": "planned"}
STATUSES = [{"id": "1", "name": "Backlog", "category": "backlog"}, {"id": "2", "name": "Todo", "category": "planned"},
            {"id": "3", "name": "In progress", "category": "started"}, {"id": "4", "name": "In review", "category": "started"},
            {"id": "5", "name": "Done", "category": "completed"}]


def issue(n=7, labels=(), state="OPEN", status=None, **more):
    return {"number": n, "title": f"t{n}", "labels": list(labels), "state": state, "status": status, "milestone": "v1", **more}


def line_comment(at, to="depot", cmd="land", labels=("+in-dev",), status=None, frm="yard"):
    return {"body": "### x\n\n" + stagelog.line(to, cmd, frm, list(labels), status), "createdAt": at, "authorAssociation": "OWNER"}


def label(at, name, added=True):
    return {"event": "labeled" if added else "unlabeled", "created_at": at, "label": name}


def closed(at, commit=None):
    return {"event": "closed", "created_at": at, "state_reason": "completed", "commit_id": commit}


def commit(at, branch="integration"):
    return {"time": at, "branch": branch, "subject": "Do it (refs #7)"}


def diag_of(i, h, **kw):
    kw.setdefault("statuses_on", bool(i.get("status")))
    signals, found = fp.place_of(i, **kw)
    problems = doctor.problems(i, signals, found)
    return signals, history.diagnose(i, signals, h, problems), problems


# ---------------------------------------------------------------- the reader and the attribution

def test_a_clean_path_says_so():
    i = issue(labels=["in-dev"])
    h = {"timeline": [label("2026-11-27T10:00:30Z", "in-dev")], "comments": [line_comment(D27)], "commits": [commit(D27)]}
    _, diag, problems = diag_of(i, h, landed={7})
    assert problems == [] and diag.anchor is None
    assert diag.text == "The path is clean: commits `refs #7` on `dev` on 2026-11-27; `in-dev` set by `saani land` on 2026-11-27."


def test_closed_by_hand_with_in_dev_is_told_in_plain_words():
    i = issue(labels=["in-dev"], state="CLOSED")
    h = {"timeline": [label("2026-11-27T10:00:30Z", "in-dev"), closed(D28)], "comments": [line_comment(D27)], "commits": []}
    _, diag, problems = diag_of(i, h)
    assert problems == ["closed, yet labelled `in-dev`"]
    assert diag.anchor == "state" and set(diag.anchors) == {"state"}
    assert diag.text == ("`in-dev` set by `saani land` on 2026-11-27; closed by the owner by hand on 2026-11-28; "
                         "where it went wrong: `in-dev` never removed.")


def test_a_close_by_a_commit_is_the_release_merge_not_the_owner():
    i = issue(labels=["in-main"], state="CLOSED")
    h = {"timeline": [closed(D28, commit="abc1234def")], "comments": [], "commits": []}
    _, diag, _ = diag_of(i, h)
    assert "losed by the release merge on 2026-11-28" in diag.text and diag.anchors == {}


def test_a_label_removed_by_hand_is_the_owners_latest_change():
    i = issue(status=IN_REVIEW)
    h = {"timeline": [label("2026-11-27T10:00:30Z", "in-dev"), label(D28, "in-dev", added=False)],
         "comments": [line_comment(D27, status="In review")], "commits": [commit(D27)]}
    _, diag, problems = diag_of(i, h, landed={7})
    assert problems == ["commits `refs #7` on `dev`, yet no `in-dev` label"]
    assert diag.anchor == "labels"
    assert "`in-dev` removed by the owner on 2026-11-28" in diag.text
    assert "removed by hand while its commits are still on the integration branch" in diag.text


def test_a_status_moved_by_hand_differs_from_the_last_one_saani_logged():
    i = issue(labels=["in-dev"], status=TODO)
    h = {"timeline": [label("2026-11-27T10:00:30Z", "in-dev")], "comments": [line_comment(D27, status="In review")], "commits": [commit(D27)]}
    _, diag, _ = diag_of(i, h, landed={7})
    assert diag.anchor == "status" and "status moved by hand to Todo after Saani set In review on 2026-11-27" in diag.text
    assert history.status_change("In review", history.comment_events([line_comment(D27, status="In review")])) is None
    assert history.status_change("Todo", history.comment_events([line_comment(D27)])) is None          # Saani logged no status: nothing to compare


def test_a_command_run_outside_saani_has_no_saani_line():
    i = issue()
    h = {"timeline": [], "comments": [], "commits": [commit(D27)]}
    _, diag, problems = diag_of(i, h, landed={7})
    assert problems and diag.anchor is None
    assert "ommits `refs #7` on `dev` on 2026-11-27, with no `saani land` line (outside Saani)" in diag.text
    assert "landed outside Saani (no `saani land` line)" in diag.text


def test_an_older_issue_is_read_from_the_comment_headings():
    i = issue(labels=["in-dev"], state="CLOSED")
    old = {"body": "### ✅ On dev\n| Commit |\n|---|\n| abc |", "createdAt": D27, "authorAssociation": "OWNER"}
    h = {"timeline": [label("2026-11-27T10:00:40Z", "in-dev"), closed(D28)], "comments": [old], "commits": []}
    _, diag, _ = diag_of(i, h)
    assert "`in-dev` set by `saani comment on-dev` (an older comment: no machine line) on 2026-11-27" in diag.text
    assert "closed by the owner by hand" in diag.text


def test_a_label_outside_the_window_or_in_a_stranger_comment_is_not_saanis():
    lines = history.comment_events([line_comment(D27)])
    near = history.attribute(history.timeline_events([label("2026-11-27T10:01:00Z", "in-dev")]), lines)
    far = history.attribute(history.timeline_events([label("2026-11-27T11:00:00Z", "in-dev")]), lines)
    assert near[0]["by"] == "saani" and far[0]["by"] == "owner"
    stranger = [{**line_comment(D27), "authorAssociation": "NONE"}]
    assert history.comment_events(stranger) == []
    twice = history.attribute(history.timeline_events([label(D27, "in-dev"), label(D27, "in-dev")]), lines)
    assert [e["by"] for e in twice] == ["saani", "owner"]                      # one line explains one event


def test_git_events_name_the_commits_and_the_release_pull_requests():
    got = history.git_events([commit(D27)], [{"number": 9, "time": D28}])
    assert [(e["kind"], e["name"]) for e in got] == [("commit", "integration"), ("release-pr", "#9")]


# ---------------------------------------------------------------- the fix

def plan_of(i, h, statuses=None, **kw):
    signals, diag, _ = diag_of(i, h, **kw)
    return history.plan(i, signals, diag, statuses)


def test_a_closed_issue_loses_its_stage_label_and_is_never_reopened():
    i = issue(labels=["in-dev"], state="CLOSED")
    h = {"timeline": [label("2026-11-27T10:00:30Z", "in-dev"), closed(D28)], "comments": [line_comment(D27)], "commits": []}
    got = plan_of(i, h)
    assert got[0] == "fix" and got[1].add == [] and got[1].remove == ["in-dev"] and got[1].step is None and got[1].left == []
    assert got[1].place_after == "citadel"


def test_commits_on_dev_without_the_label_get_it_back_by_the_order_of_trust():
    got = plan_of(issue(), {"timeline": [], "comments": [], "commits": [commit(D27)]}, landed={7})
    assert got[0] == "fix" and got[1].add == ["in-dev"] and got[1].remove == [] and got[1].place_after == "depot"


def test_in_main_is_never_added_and_a_stage_label_git_does_not_back_is_never_added():
    i = issue(labels=["in-dev"], state="OPEN")
    signals, diag, _ = diag_of(i, {"timeline": [], "comments": [], "commits": []})        # no commit on dev: git is not integration
    got = history.settle(i, {**signals, "git": "production"}, ("labels", "status", "git"), None, None)
    assert "in-main" not in got.add


def test_a_label_removed_by_hand_is_asked_with_both_readings_and_a_recommendation():
    i = issue(status=IN_REVIEW)
    h = {"timeline": [label("2026-11-27T10:00:30Z", "in-dev"), label(D28, "in-dev", added=False)],
         "comments": [line_comment(D27, status="In review")], "commits": [commit(D27)]}
    got = plan_of(i, h, STATUSES, landed={7})
    assert got[0] == "ask"
    assert got[1][0].startswith("Reading 1, your latest manual change wins:") and got[1][1].startswith("Reading 2, the order of trust alone")
    assert "still wrong: commits `refs #7` on `dev`, yet no `in-dev` label" in got[1][0]
    assert "add `in-dev`" in got[1][1] and "nothing left wrong" in got[1][1]
    assert got[2] == "reading 2: the order of trust settles the profile"


def test_a_label_and_a_status_both_changed_by_hand_are_in_an_unknown_order_and_asked():
    i = issue(status=TODO)
    h = {"timeline": [label("2026-11-27T10:00:30Z", "in-dev"), label(D28, "in-dev", added=False)],
         "comments": [line_comment(D27, status="In review")], "commits": [commit(D27)]}
    signals, diag, _ = diag_of(i, h, landed={7})
    assert set(diag.anchors) == {"labels", "status"} and diag.anchor == "ambiguous"
    got = history.plan(i, signals, diag, STATUSES)
    assert got[0] == "ask" and got[1][0].startswith("Reading 1, the label change by hand is the latest")
    assert got[1][1].startswith("Reading 2, the status moved by hand is the latest")


def test_an_idea_is_left_as_it_is():
    i = issue(labels=["idea", "in-dev"])
    signals, _ = fp.place_of(i)
    assert history.plan(i, signals, history.Diagnosis([], {}, None, ""), None)[0] == "skip"


def test_the_fix_comment_says_the_diagnosis_the_change_the_machine_line_and_how_to_undo():
    i = issue(labels=["in-dev"], state="CLOSED")
    h = {"timeline": [label("2026-11-27T10:00:30Z", "in-dev"), closed(D28)], "comments": [line_comment(D27)], "commits": []}
    signals, diag, _ = diag_of(i, h)
    got = history.plan(i, signals, diag, None)[1]
    fields, text, stage = history.fix_comment(7, i, diag, got, None)
    assert fields == {"Labels": "-in-dev", "Status": "unchanged"}
    assert diag.text in text and "the owner's latest manual change wins" in text
    assert "To undo: `gh issue edit 7 --repo acme/webshop --add-label in-dev`." in text
    line = comments.machine_line("fix", stage=stage, cmd="fix", number=7)
    assert "by=saani cmd=fix" in line and "labels=-in-dev" in line and "from=" in line and "to=citadel" in line
    assert stagelog.read([{"body": "x\n\n" + line, "createdAt": D28, "authorAssociation": "OWNER"}])[0].cmd == "fix"


class FakeIo:
    """Records the writes; `refuse` names a gh subcommand that fails."""
    def __init__(self, refuse=None, dry=False):
        self.written, self.refuse, self.dry = [], refuse, dry

    def write(self, *cmd):
        if self.refuse and self.refuse in cmd[:3]:
            raise SystemExit("gh: 403")
        self.written.append(cmd)
        return ""

    def json(self, *cmd):
        return {"comments": [], "labels": []}


def closed_in_dev():
    i = issue(labels=["in-dev"], state="CLOSED")
    h = {"timeline": [label("2026-11-27T10:00:30Z", "in-dev"), closed(D28)], "comments": [line_comment(D27)], "commits": []}
    signals, diag, _ = diag_of(i, h)
    return i, diag, history.plan(i, signals, diag, None)[1]


def test_apply_edits_the_labels_then_comments_with_the_machine_line():
    i, diag, got = closed_in_dev()
    io = FakeIo()
    assert history.apply(7, i, diag, got, None, io) is True
    assert io.written[0] == ("gh", "issue", "edit", "7", "--repo", "acme/webshop", "--remove-label", "in-dev")
    assert io.written[1][:3] == ("gh", "issue", "comment") and io.written[1][-1].startswith("### 🛠 Fix")
    assert "<!-- saani:stage v=1 " in io.written[1][-1] and "cmd=fix" in io.written[1][-1]
    assert len(io.written) == 2                                 # no reopen, no close, no milestone: nothing else was written


def test_a_label_edit_gh_refuses_is_a_warning_and_nothing_is_written(capsys):
    i, diag, got = closed_in_dev()
    io = FakeIo(refuse="edit")
    assert history.apply(7, i, diag, got, None, io) is False and io.written == []
    assert "could not fix #7" in capsys.readouterr().out


def test_a_status_gh_refuses_puts_the_labels_back(monkeypatch, capsys):
    i, diag, _ = closed_in_dev()
    got = history.Plan(["in-dev"], ["in-main"], "review", None, "todo", "depot", [])
    monkeypatch.setattr(issue_status, "set_status", lambda n, step, io=None: 1)
    io = FakeIo()
    assert history.apply(7, i, diag, got, STATUSES, io) is False
    assert io.written[0][6:] == ("--add-label", "in-dev", "--remove-label", "in-main")
    assert io.written[1][6:] == ("--remove-label", "in-dev", "--add-label", "in-main")       # put back
    assert len(io.written) == 2 and "the labels were put back" in capsys.readouterr().out


def test_a_comment_gh_refuses_after_the_fix_is_a_warning_with_the_undo(capsys):
    i, diag, got = closed_in_dev()
    io = FakeIo(refuse="comment")
    assert history.apply(7, i, diag, got, None, io) is True
    assert "was fixed but the comment was refused; to undo: `gh issue edit 7" in capsys.readouterr().out


# ---------------------------------------------------------------- the command

def args(**kw):
    return argparse.Namespace(**{"numbers": [], "why": False, "fix": False, "dry_run": False, "json": False, **kw})


@pytest.fixture
def one_closed_in_dev(monkeypatch):
    i = issue(labels=["in-dev"], state="CLOSED")
    h = {"timeline": [label("2026-11-27T10:00:30Z", "in-dev"), closed(D28)], "comments": [line_comment(D27)], "commits": []}
    signals, found = fp.place_of(i, statuses_on=False)
    card = {**i, "signals": signals, "problems": doctor.problems(i, signals, found)}
    monkeypatch.setattr(history, "collect_cards", lambda: ([card], []))
    monkeypatch.setattr(history, "read_history", lambda n, io=None, c=None, shared=None: h)
    monkeypatch.setattr(history, "read_prs", lambda io=None, c=None: {"prs": []})
    return card


def test_why_prints_the_diagnosis_and_writes_nothing(one_closed_in_dev, capsys):
    assert doctor.cmd_doctor(args(why=True)) == 1
    out = capsys.readouterr().out
    assert "#7 t7 [report]" in out and "closed by the owner by hand on 2026-11-28" in out and "dry-run" not in out


def test_fix_dry_run_prints_the_commands_and_writes_nothing(one_closed_in_dev, capsys, monkeypatch):
    ran = []
    monkeypatch.setattr(comments.subprocess, "run", lambda *a, **k: ran.append(a) or (_ for _ in ()).throw(AssertionError("gh was run")))
    assert doctor.cmd_doctor(args(fix=True, dry_run=True)) == 1                 # nothing was fixed: the profile is still incorrect
    out = capsys.readouterr().out
    assert "[would-fix]" in out and "[fixed]" not in out and "would fix: remove `in-dev`" in out
    assert "dry-run: gh issue edit 7 --repo acme/webshop --remove-label in-dev" in out
    assert "dry-run: gh issue comment 7" in out and "cmd=fix" in out and ran == []


def test_fix_names_only_the_asked_issues_and_says_when_one_is_correct(one_closed_in_dev, capsys):
    assert doctor.cmd_doctor(args(numbers=[99], why=True)) == 0
    assert "#99: its profile is correct" in capsys.readouterr().out


def test_dry_run_needs_fix_and_json_does_not_mix_with_it():
    with pytest.raises(SystemExit):
        doctor.cmd_doctor(args(dry_run=True))
    with pytest.raises(SystemExit):
        doctor.cmd_doctor(args(json=True, fix=True))


def test_the_parser_reads_numbers_and_the_flags():
    p = argparse.ArgumentParser()
    doctor.add_parsers(p.add_subparsers())
    got = p.parse_args(["doctor", "12", "15", "--fix", "--dry-run"])
    assert got.numbers == [12, 15] and got.fix and got.dry_run
    assert p.parse_args(["doctor"]).numbers == []


def test_a_fix_is_journaled_and_listed_in_the_report(monkeypatch):
    from saani import auto
    rows = []
    monkeypatch.setattr(auto, "journal", lambda n, kind, now=None, note=None: rows.append((n, kind, note)))
    history.journal(7, "fixed the profile: remove `in-dev`", dry=False)
    history.journal(8, "x", dry=True)
    assert rows == [(7, "fix", "fixed the profile: remove `in-dev`")]
    rec = {"id": "r1", "started": auto.stamp(auto.utc_now()), "folder": "x"}
    text = auto.render_report(rec, auto.utc_now(), [], {}, {}, [{"time": "t", "issue": 7, "kind": "fix", "note": "fixed the profile: remove `in-dev`"}], "c")
    assert "## Profiles fixed or asked at the start (1)" in text and "- #7: fixed the profile: remove `in-dev`" in text
    assert "Profiles fixed" not in auto.render_report(rec, auto.utc_now(), [], {}, {}, [], "c")


# ---------------------------------------------------------------- review fixes

DONE = {"name": "Done", "category": "completed"}


def test_a_closed_issue_with_done_status_is_not_a_status_moved_by_hand():
    i = issue(labels=["in-dev"], state="CLOSED", status=DONE)
    h = {"timeline": [label("2026-11-27T10:00:30Z", "in-dev"), closed(D28)], "comments": [line_comment(D27, status="In review")], "commits": []}
    signals, diag, _ = diag_of(i, h)
    assert diag.anchors == {"state": D28} and diag.anchor == "state"
    got = history.plan(i, signals, diag, STATUSES)
    assert got[0] == "fix" and got[1].remove == ["in-dev"] and got[1].step is None
    assert history.status_change("Done", history.comment_events([line_comment(D27, status="In review")]), closed=True) is None
    assert history.status_change("In progress", history.comment_events([line_comment(D27, status="In review")]), closed=True) is not None


def test_one_machine_line_explains_each_label_it_names():
    lines = history.comment_events([line_comment(D27, to="pad", cmd="ci merged", labels=("+in-main", "-in-dev"))])
    got = history.attribute(history.timeline_events([label("2026-11-27T10:00:10Z", "in-main"), label("2026-11-27T10:00:11Z", "in-dev", added=False),
                                                      label("2026-11-27T10:00:12Z", "in-main")]), lines)
    assert [e["by"] for e in got] == ["saani", "saani", "owner"]


def test_a_status_that_raises_puts_the_labels_back_and_says_the_undo(monkeypatch, capsys):
    i, diag, _ = closed_in_dev()
    got = history.Plan(["in-dev"], ["in-main"], "review", None, "todo", "depot", [])

    def boom(n, step, io=None):
        raise SystemExit("gh api failed")
    monkeypatch.setattr(issue_status, "set_status", boom)
    io = FakeIo()
    assert history.apply(7, i, diag, got, STATUSES, io) is False
    assert [w[6:] for w in io.written] == [("--add-label", "in-dev", "--remove-label", "in-main"), ("--remove-label", "in-dev", "--add-label", "in-main")]
    assert "the status could not be set: gh api failed (the labels were put back)" in capsys.readouterr().out


def test_labels_that_cannot_be_put_back_are_told_with_the_undo(monkeypatch, capsys):
    i, diag, _ = closed_in_dev()
    got = history.Plan(["in-dev"], [], "review", None, "todo", "depot", [])
    monkeypatch.setattr(issue_status, "set_status", lambda n, step, io=None: 1)

    class Flaky(FakeIo):
        def write(self, *cmd):
            if self.written:
                raise SystemExit("gh: 500")
            return super().write(*cmd)
    assert history.apply(7, i, diag, got, STATUSES, Flaky()) is False
    assert "to undo by hand: `gh issue edit 7" in capsys.readouterr().out


def test_a_question_adds_no_label_and_is_journaled_only_when_posted(monkeypatch):
    i = issue(status=IN_REVIEW)
    h = {"timeline": [label("2026-11-27T10:00:30Z", "in-dev"), label(D28, "in-dev", added=False)],
         "comments": [line_comment(D27, status="In review")], "commits": [commit(D27)]}
    signals, found = fp.place_of(i, landed={7}, statuses_on=True)
    card = {**i, "signals": signals, "problems": doctor.problems(i, signals, found)}
    rows = []
    monkeypatch.setattr(history, "journal", lambda n, note, dry: rows.append(n))
    io = FakeIo()
    assert history.handle(7, card, h, STATUSES, io, True, False)[0] == "asked"
    assert [w[:3] for w in io.written] == [("gh", "issue", "comment")] and rows == [7]       # no label edit
    again = FakeIo()
    again.json = lambda *cmd: {"comments": [{"body": "### ❓ Question\n" + history.MARK}], "labels": []}
    assert history.handle(7, card, h, STATUSES, again, True, False)[0] == "asked" and again.written == [] and rows == [7]


def test_the_question_s_machine_line_names_no_label_so_the_next_run_still_asks(monkeypatch):
    """The review of #129: a question whose line said `+answer` read as Saani's last label change, so the owner's removal stopped being an
    anchor and the next `--fix` re-added the label while the question was unanswered."""
    i = issue(status=IN_REVIEW)
    h = {"timeline": [label("2026-11-27T10:00:30Z", "in-dev"), label(D28, "in-dev", added=False)],
         "comments": [line_comment(D27, status="In review")], "commits": [commit(D27)]}
    signals, found = fp.place_of(i, landed={7}, statuses_on=True)
    card = {**i, "signals": signals, "problems": doctor.problems(i, signals, found)}
    monkeypatch.setattr(history, "journal", lambda n, note, dry: None)
    io = FakeIo()
    assert history.handle(7, card, h, STATUSES, io, True, False)[0] == "asked"
    body = io.written[0][io.written[0].index("--body") + 1]
    line = next(ln for ln in body.splitlines() if ln.startswith("<!-- saani:stage"))
    assert "labels=" not in line and "cmd=fix" in line, line
    later = {**h, "comments": h["comments"] + [{"body": body, "createdAt": "2026-11-29T09:00:00Z", "authorAssociation": "OWNER"}]}
    assert plan_of(i, later, STATUSES, landed={7})[0] == "ask"                       # still the owner's call, never settled by itself


def test_git_times_are_compared_in_utc():
    assert history.utc("2026-11-28T21:05:00+01:00") == "2026-11-28T20:05:00Z"
    assert history.utc("2026-11-28T20:05:00Z") == "2026-11-28T20:05:00Z"
    assert history.utc("not a time") == "not a time"


def test_the_git_read_ignores_case_and_the_pull_requests_are_listed_deeply():
    seen = []

    class Io:
        def read(self, *cmd):
            seen.append(cmd)
            return ""

        def json(self, *cmd):
            seen.append(cmd)
            return {}
    history.read_history(7, Io())
    history.read_prs(Io())
    assert all("-i" in c for c in seen if c[0] == "git") and any(c[0] == "git" for c in seen)
    assert "300" in next(c for c in seen if c[:3] == ("gh", "pr", "list"))


def test_a_fix_line_is_journaled_only_from_the_runs_folder_and_never_hides_a_question(monkeypatch, tmp_path):
    from saani import auto
    rec = {"id": "r1", "started": auto.stamp(auto.utc_now()), "folder": str(tmp_path)}
    monkeypatch.setattr(auto, "read_record", lambda: rec)
    monkeypatch.setattr(auto, "journal_path", lambda run_id: tmp_path / "j.jsonl")
    monkeypatch.setattr(auto, "in_run_folder", lambda r: False)
    auto.journal(7, "fix", note="x")
    assert auto.read_journal("r1") == []                                       # the owner's attended run is not the run's
    monkeypatch.setattr(auto, "in_run_folder", lambda r: True)
    auto.journal(7, "fix", note="x")
    assert [r["kind"] for r in auto.read_journal("r1")] == ["fix"]
    monkeypatch.setattr(auto, "gh", lambda *a: "[]")
    rows = [{"time": "t", "issue": 7, "kind": "question"}, {"time": "t", "issue": 7, "kind": "fix", "note": "x"}]
    monkeypatch.setattr(auto, "issue_title", lambda n: "t")
    assert auto.left_issues(rec, rows) == {7: ("question", "t")}
