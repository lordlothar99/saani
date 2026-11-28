"""saani/stagelog.py: the machine line of a stage change, and that the commands write it only when they change a stage. gh is faked."""
import pytest

from saani import ci as fci
from saani import comments, stagelog, status
from tests.test_comments import FakeIo


def test_the_line_round_trips_through_the_parser():
    text = stagelog.line("works", "start", "todo", ["+in-dev", "-in-main", "+help wanted"], "In progress", "2026-11-27_2036")
    assert text == ("<!-- saani:stage v=1 from=todo to=works labels=+in-dev,-in-main,+help wanted status=In progress by=saani cmd=start "
                    "run=2026-11-27_2036 -->")
    [e] = stagelog.read([{"body": "### ▶ Started\n\n" + text, "createdAt": "2026-11-27T20:36:00Z", "authorAssociation": "OWNER"}])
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
    text = stagelog.line("works", "start", status="a --> b = c 100% x=y", labels=["+a,b", "-c>d"])
    assert text.count("-->") == 1
    [e] = stagelog.read([text])
    assert e.status == "a --> b = c 100% x=y" and e.labels == ["+a,b", "-c>d"]        # nothing is dropped or changed on the way


def test_only_the_comments_of_the_owner_a_member_or_a_collaborator_are_read_and_only_a_line_that_ends_the_comment():
    line = stagelog.line("works", "start", "todo")
    row = lambda body, who="OWNER": {"body": body, "createdAt": "t", "authorAssociation": who}  # noqa: E731
    warned = []
    got = stagelog.read([row("x\n\n" + line), row("x\n\n" + line, "NONE"), row("x\n\n" + line, "CONTRIBUTOR"), row("x\n\n" + line, "MEMBER"),
                         {"body": line}], warned.append)
    assert len(got) == 2 and warned == []                                              # a row with no association is not trusted either
    fenced = "The line looks like:\n```\n" + line + "\n```"
    quoted = "> " + line
    prose = "the saani:stage line is hidden; see <!-- saani:stage v=1 --> in the docs\nmore text"
    followed = line + "\nand then some text"
    assert stagelog.read([row(fenced), row(quoted), row(prose)], warned.append) == [] and warned == []      # not one, and nothing to warn of
    assert stagelog.read([row(followed)], warned.append) == [] and len(warned) == 1                          # a line that was cut loose: warned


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


NODES = [{"id": "S2", "name": "Todo", "category": {"key": "planned"}}, {"id": "S3", "name": "In progress", "category": {"key": "started"}},
         {"id": "S4", "name": "In review", "category": {"key": "started"}}, {"id": "S5", "name": "Done", "category": {"key": "completed"}}]


class StatusIo(FakeIo):
    """FakeIo for a repo with issue statuses: the issue is at the status named `current` (None: no status)."""

    def __init__(self, current=None, **kw):
        super().__init__(**kw)
        self.current = current

    def json(self, *cmd):
        if cmd[:3] == ("gh", "api", "graphql"):
            query = next(a for a in cmd if a.startswith("query="))
            if "planningStatuses" in query:
                return {"data": {"repository": {"planningStatuses": {"nodes": NODES}}}}
            return {"data": {"repository": {"issue": {"id": "I_5", "state": "OPEN", "status": next((s for s in NODES if s["name"] == self.current), None)}}}}
        return super().json(*cmd)


@pytest.fixture(autouse=True)
def fresh_statuses():
    status._cache.clear()
    yield
    status._cache.clear()


@pytest.mark.parametrize("kind, current, said", [("review", None, "status=In review"), ("review", "In progress", "status=In review"),
                                                 ("on-dev", "In progress", "status=In review"), ("started", "Todo", "status=In progress")])
def test_the_status_in_the_line_is_the_one_that_will_be_set(kind, current, said):
    io = StatusIo(current)
    comments.post(5, kind, io=io)
    assert said in last_body(io)


@pytest.mark.parametrize("kind, current", [("on-dev", "In review"), ("on-main", "Done"), ("started", "In review"), ("on-main", "In review")])
def test_no_status_is_in_the_line_when_nothing_will_move(kind, current):
    io = StatusIo(current)
    comments.post(5, kind, io=io)
    assert "saani:stage" in last_body(io) and "status=" not in last_body(io)
    assert not [w for w in io.written if "setIssueStatus" in " ".join(w)]


def test_a_review_of_an_issue_already_in_review_moves_nothing_so_it_has_no_line():
    io = StatusIo("In review")
    comments.post(5, "review", io=io)
    assert "saani:stage" not in last_body(io)


def test_the_command_names_itself_and_a_dry_run_prints_the_line_it_would_write(capsys):
    io = StatusIo("In progress")
    io.dry = True
    comments.post(5, "review", io=io, cmd="comment review")
    assert "saani:stage v=1 from=works to=works status=In review by=saani cmd=comment review" in last_body(io)


def test_a_dry_run_through_direct_prints_the_line(monkeypatch, capsys):
    monkeypatch.setattr(comments.Direct, "read", lambda self, *cmd: "")
    comments.post(5, "on-dev", io=comments.Direct(True))
    assert "saani:stage v=1 from=yard to=depot labels=+in-dev by=saani cmd=land" in capsys.readouterr().out


def test_a_status_change_alone_gets_its_stage_comment_with_the_line():
    io = FakeIo()
    issue = {"number": 5, "labels": [], "milestone": "v1"}
    comments.post(5, "stage", {"From": "no status", "To": "In progress", "Why": "a worktree"}, io=io, cmd="status sync",
                  stage=status.stage_of(issue, {5}, None, "In progress"))
    body = last_body(io)
    assert body.startswith("### ↪ Stage\n| From | To | Why |")
    [e] = stagelog.read([body])
    assert (e.from_, e.to, e.status, e.cmd, e.labels) == ("works", "works", "In progress", "status sync", [])
    assert [w for w in io.written if w[:3] == ("gh", "issue", "edit")] == []


def test_a_status_change_alone_does_not_move_an_issue_that_carries_a_stage_label():
    """The place comes from the resolver, not from the status: in-dev keeps an issue in Caravan Depot, in-main in the Launch Pad."""
    dev, main = {"number": 7, "labels": ["in-dev"], "milestone": None}, {"number": 8, "labels": ["in-main"], "milestone": None}
    assert status.stage_of(dev, set(), None, "In review") == {"from": "depot", "to": "depot", "labels": [], "status": "In review"}
    assert status.stage_of(main, set(), "In progress", "In review")["to"] == "pad"
    todo = status.stage_of({"number": 9, "labels": [], "milestone": "v1"}, set(), None, "Todo")
    assert (todo["from"], todo["to"]) == ("backlog", "todo")


def test_an_unwritable_line_only_warns_and_the_comment_goes_out(capsys):
    io = FakeIo()
    assert comments.post(5, "stage", io=io, stage={"from": "nowhere", "to": "works"}) is True
    assert "saani:stage" not in last_body(io) and "no stage line on the comment of #5" in capsys.readouterr().out


def test_a_deployed_issue_that_is_closed_ends_in_the_citadel_and_an_open_one_does_not():
    from saani import deploy
    closed, open_ = deploy.Labels(["in-main", "in-dev"], "CLOSED"), deploy.Labels(["in-main"], "OPEN")
    assert deploy.deployed_stage(closed) == {"from": "pad", "to": "citadel", "labels": ["-in-main", "-in-dev"]}
    stage = deploy.deployed_stage(open_)
    assert stage["from"] == "pad" and stage["to"] != "citadel" and stage["labels"] == ["-in-main"]
    io = FakeIo()
    comments.post(5, "deployed", io=io, labels=False, stage=stage)
    assert stagelog.read([last_body(io)])[0].to == stage["to"]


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
