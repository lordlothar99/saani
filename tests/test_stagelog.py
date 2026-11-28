"""saani/stagelog.py: the machine line of a stage change, and that the commands write it only when they change a stage. gh is faked."""
import pytest

from saani import ci as fci
from saani import comments, stagelog, status
from tests.test_comments import FakeIo


def test_the_line_round_trips_through_the_parser():
    text = stagelog.line("works", "start", "todo", ["+in-dev", "-in-main", "+help wanted"], "In progress", "2026-11-27_2036")
    assert text == ("<!-- saani:stage v=1 from=todo to=works labels=+in-dev,-in-main,+help wanted status=In progress by=saani cmd=start "
                    "run=2026-11-27_2036 -->")
    [e] = stagelog.read([{"body": "### ▶ Started\n\n" + text, "createdAt": "2026-11-27T20:36:00Z"}])
    assert (e.time, e.from_, e.to, e.labels, e.status, e.by, e.cmd, e.run, e.version) == (
        "2026-11-27T20:36:00Z", "todo", "works", ["+in-dev", "-in-main", "+help wanted"], "In progress", "saani", "start", "2026-11-27_2036", 1)


def test_the_optional_fields_may_be_missing_and_the_required_ones_may_not():
    [e] = stagelog.read(["<!-- saani:stage v=1 to=you by=saani cmd=comment question -->"])
    assert (e.from_, e.labels, e.status, e.run) == ("?", [], None, None) and e.cmd == "comment question"
    warned = []
    assert stagelog.read(["<!-- saani:stage v=1 from=todo by=saani cmd=start -->"], warned.append) == []      # no `to`
    assert len(warned) == 1 and "missing to" in warned[0]


def test_a_line_the_owner_edited_is_ignored_with_a_warning_and_the_others_are_read_in_order():
    good1, good2 = stagelog.line("works", "start", "todo"), stagelog.line("depot", "land", "yard", ["+in-dev"])
    broken = ["<!-- saani:stage v=1 from=todo to=works by=saani cmd=start",                  # the closing --> deleted
              "<!-- saani:stage v=1 from=nowhere to=works by=saani cmd=start -->",           # a place that does not exist
              "<!-- saani:stage v=1 to=works labels=in-dev by=saani cmd=start -->",          # a label without + or -
              "<!-- saani:stage garbage -->"]
    warned = []
    got = stagelog.read([good1, *broken, "no line here", good2], warned.append)
    assert [e.to for e in got] == ["works", "depot"] and len(warned) == 4


def test_an_older_or_newer_version_is_not_read():
    warned = []
    assert stagelog.read(["<!-- saani:stage v=0 to=works by=saani cmd=start -->", "<!-- saani:stage v=2 to=works by=saani cmd=start -->"],
                         warned.append) == []
    assert len(warned) == 2 and "version 0" in warned[0]


def test_the_line_refuses_an_unknown_place_and_cannot_be_broken_by_a_value():
    with pytest.raises(ValueError):
        stagelog.line("nowhere", "start")
    text = stagelog.line("works", "start", status="a --> b = c")
    assert text.count("-->") == 1
    assert stagelog.read([text])[0].status == "a - b : c"


def last_body(io):
    return next(w for w in io.written if w[:3] == ("gh", "issue", "comment"))[-1]


@pytest.mark.parametrize("kind, to, labels", [("started", "works", ""), ("on-dev", "depot", "labels=+in-dev "),
                                               ("on-main", "pad", "labels=+in-main,-in-dev "), ("question", "you", "labels=+help wanted "),
                                               ("in-pr", "tower", ""), ("deployed", "citadel", "")])
def test_a_kind_that_changes_a_stage_ends_with_its_line(kind, to, labels):
    io = FakeIo()
    comments.post(5, kind, io=io)
    body = last_body(io)
    [e] = stagelog.read([body])
    assert e.to == to and body.rstrip().endswith("-->") and labels in body
    assert e.cmd == comments.STAGE[kind][2]


@pytest.mark.parametrize("kind", ["progress", "blocked", "linked"])
def test_a_kind_that_changes_no_stage_has_no_line(kind):
    io = FakeIo()
    comments.post(5, kind, io=io)
    assert "saani:stage" not in last_body(io)


def test_the_command_names_itself_and_a_dry_run_prints_the_line(capsys):
    comments.post(5, "review", io=comments.Direct(True), cmd="comment review")
    out = capsys.readouterr().out
    assert "dry-run: gh issue comment 5" in out and "saani:stage v=1 from=works to=works status=In review by=saani cmd=comment review" in out


def test_a_status_change_alone_gets_its_stage_comment_with_the_line():
    io = FakeIo()
    comments.post(5, "stage", {"From": "no status", "To": "In progress", "Why": "a worktree"}, io=io, cmd="status sync",
                  stage=status.stage_of(None, "started", "In progress"))
    body = last_body(io)
    assert body.startswith("### ↪ Stage\n| From | To | Why |")
    [e] = stagelog.read([body])
    assert (e.from_, e.to, e.status, e.cmd, e.labels) == ("backlog", "works", "In progress", "status sync", [])
    assert [w for w in io.written if w[:3] == ("gh", "issue", "edit")] == []


def test_a_review_with_no_statuses_and_no_label_writes_no_line(cfg):
    cfg.status_enabled = "off"
    io = FakeIo()
    comments.post(5, "review", io=io)
    assert "saani:stage" not in last_body(io)


def test_the_merge_into_a_project_without_a_deploy_ends_in_the_citadel(cfg):
    cfg.deploy_command = ""
    pr = {"body": "Closes #5", "title": "Release", "commits": []}
    stage = fci.merge_stage(5, pr)
    assert stage["to"] == "citadel" and stage["labels"] == ["-in-dev", "-in-main"]
    assert fci.merge_stage(6, pr) is None
    cfg.deploy_command = "deploy.sh"
    assert fci.merge_stage(5, pr) is None
