"""Close at release: the merge of the release pull request closes the `Closes #n` issues (GitHub does it), `saani ci merged` relabels and
tells which closed and which stay open, `saani deploy` closes nothing, and the board shows a closed issue still labelled in-main as To
deploy. gh faked, the invented project acme/webshop."""
import pytest

from saani import ci
from saani import board_server as fp
from test_comments import FakeIo

BODY = "### Release v1.3.0\n\nCloses #1\nCloses #3\nrefs #2"


class MergedIo(FakeIo):
    """ci.Run for `ci merged` of a release pull request: #1 and #3 are closed by it, #2 stays open; all three are in-dev."""

    def __init__(self, dry=False):
        super().__init__(labels={1: ["in-dev"], 2: ["in-dev"], 3: ["in-dev"]})
        self.dry = dry

    def json(self, *cmd):
        if cmd[:3] == ("gh", "pr", "view"):
            return {"state": "MERGED", "mergedAt": "2026-11-22T14:26:00Z", "title": "Release v1.3.0", "body": BODY,
                    "commits": [{"messageHeadline": "x (refs #1)", "messageBody": ""}], "mergeCommit": {"oid": "abcdef0123456789"}}
        if cmd[:3] == ("gh", "workflow", "list"):
            return []
        return super().json(*cmd)

    def write(self, *cmd):
        if self.dry:
            print("dry-run: " + " ".join(cmd))
            return ""
        return super().write(*cmd)


@pytest.fixture
def merged(cfg, monkeypatch):
    from saani import core
    monkeypatch.setattr(core, "finished_auto_runs", lambda before=None, cwd=None: [])
    monkeypatch.setattr(core, "remove_auto_runs", lambda found, dry=False, cwd=None: None)
    monkeypatch.setattr(ci, "log", lambda entry: None)
    cfg.relabel = None
    return cfg


def edits(io):
    return {w[3]: w[6:] for w in io.written if w[2] == "edit"}               # after `--repo acme/webshop`


def test_the_keywords_a_pull_request_closes_with_are_read_from_its_body_never_its_title():
    assert ci.closes_named({"title": "x", "body": BODY}) == [1, 3]
    assert ci.closes_named({"title": "Fixes #8", "body": "closed #9, resolves: #10, closes the door, refs #11"}) == [9, 10]   # not the title
    assert ci.closes_named({"body": None}) == []


def test_a_relabel_that_ran_outside_takes_in_main_off_the_closed_issues_of_a_project_without_a_deploy(merged, capsys, monkeypatch):
    class Io(MergedIo):
        def __init__(self):
            super().__init__()
            self.labels = {n: [{"name": "in-main"}] for n in (1, 2, 3)}      # the GitHub workflow already swapped them
        def json(self, *cmd):
            if cmd[:3] == ("gh", "workflow", "list"):
                return [{"name": "Relabel merged issues", "state": "active"}]
            if cmd[:3] == ("gh", "run", "list"):
                return [{"databaseId": 1, "conclusion": "success", "createdAt": "2026-11-22T14:27:00Z"}]
            return super().json(*cmd)
    merged.ci_jobs = {"relabel": {"minutes": 1, "heavy": False, "what": "x", "workflow": "Relabel merged issues"}}
    io = Io()
    assert ci.cmd_merged(io, 9) == 0
    assert edits(io) == {"1": ("--remove-label", "in-main"), "3": ("--remove-label", "in-main")}      # #2 stays open (refs): untouched
    io = Io()
    merged.deploy_command = ["deploy.sh"]
    assert ci.cmd_merged(io, 9) == 0 and edits(io) == {}                                              # with a deploy they wait as To deploy


def test_ci_merged_says_which_issues_closed_and_which_stay_open_and_closes_none_by_hand(merged, capsys):
    merged.deploy_command = ["deploy.sh"]
    io = MergedIo()
    assert ci.cmd_merged(io, 9) == 0
    out = capsys.readouterr().out
    assert "closed by GitHub at the merge (Closes): #1, #3; Saani does not close them by hand" in out
    assert "stay open for the owner (refs): #2" in out
    assert not [w for w in io.written if w[2] == "close"]


def test_with_a_deploy_every_merged_issue_goes_to_in_main_the_closed_ones_wait_there_as_to_deploy(merged):
    merged.deploy_command = ["deploy.sh"]
    io = MergedIo()
    assert ci.cmd_merged(io, 9) == 0
    assert edits(io) == {n: ("--remove-label", "in-dev", "--add-label", "in-main") for n in ("1", "2", "3")}


def test_without_a_deploy_the_merge_s_close_is_the_end_in_main_is_not_set_on_the_closed_issues(merged):
    assert not merged.deploy_command
    io = MergedIo()
    assert ci.cmd_merged(io, 9) == 0
    got = edits(io)
    assert got["1"] == got["3"] == ("--remove-label", "in-dev")                          # closed: in-dev off, no in-main
    assert got["2"] == ("--remove-label", "in-dev", "--add-label", "in-main")            # refs: stays open, relabelled as before


class LiveIo(MergedIo):
    """MergedIo whose `gh issue edit` really changes the labels the next read sees (the relabel runs before the comments)."""

    def write(self, *cmd):
        if cmd[:3] == ("gh", "issue", "edit"):
            n, have, rest = int(cmd[3]), [x["name"] for x in self.labels[int(cmd[3])]], list(cmd[6:])
            while rest:
                flag, label, rest = rest[0], rest[1], rest[2:]
                have = [x for x in have if x != label] + ([label] if flag == "--add-label" else [])
            self.labels[n] = [{"name": x} for x in have]
        return super().write(*cmd)


def bodies(io):
    return {w[3]: w[-1] for w in io.written if w[2] == "comment"}


def test_the_relabel_here_is_logged_even_though_it_removed_the_label_the_comment_looks_for(merged):
    """Without a deploy and without a relabel workflow (Saani's own setup) the relabel takes in-dev off the issues the merge closes before
    `On main` is posted: the comment is posted all the same, with the line that names the label change."""
    from saani import stagelog
    io = LiveIo()
    assert ci.cmd_merged(io, 9, "merge") == 0
    said = bodies(io)
    assert sorted(said) == ["1", "2", "3"]
    for n in ("1", "3"):                                                   # closed by the merge: the Citadel
        [e] = stagelog.read([said[n]])
        assert (e.to, e.cmd, "-in-dev" in e.labels) == ("citadel", "merge", True)
    [e] = stagelog.read([said["2"]])                                       # refs: stays open, in-main
    assert (e.from_, e.to, e.labels) == ("tower", "pad", ["+in-main", "-in-dev"])


def test_the_dry_run_of_the_merge_prints_the_line_of_a_closed_issue_that_will_be_commented(merged, capsys):
    io = MergedIo(dry=True)
    ci.preview_status(io, 9)
    out = capsys.readouterr().out
    assert "dry-run: #1: the comment ends with <!-- saani:stage v=1 from=tower to=citadel" in out and "cmd=merge" in out
    assert "dry-run: #2: the comment ends with <!-- saani:stage v=1 from=tower to=pad labels=+in-main,-in-dev" in out


def test_without_a_deploy_an_issue_the_merge_closes_loses_both_stage_labels_and_the_line_names_them(merged, capsys):
    """The Citadel's profile has no stage label: an issue carrying in-dev and in-main that the merge closes loses both, and says so."""
    io = MergedIo()
    io.labels[1] = [{"name": "in-dev"}, {"name": "in-main"}]
    assert ci.cmd_merged(io, 9) == 0
    assert edits(io)["1"] == ("--remove-label", "in-dev", "--remove-label", "in-main")
    assert edits(io)["2"] == ("--remove-label", "in-dev", "--add-label", "in-main")
    out = capsys.readouterr().out
    assert "#1: in-dev, in-main removed (closed by the merge, nothing to deploy)" in out and "#3: in-dev removed (closed" in out
    assert "#2: in-dev -> in-main" in out


def test_after_an_outside_relabel_a_leftover_in_dev_comes_off_a_closed_issue_too(merged, capsys):
    class Io(MergedIo):
        def __init__(self):
            super().__init__()
            self.labels = {1: [{"name": "in-dev"}], 2: [{"name": "in-main"}], 3: [{"name": "in-main"}, {"name": "in-dev"}]}
    io = Io()
    ci.drop_in_main_from_closed(io, 9, {"body": BODY})
    assert edits(io) == {"1": ("--remove-label", "in-dev"), "3": ("--remove-label", "in-dev", "--remove-label", "in-main")}
    out = capsys.readouterr().out
    assert "#1: in-dev removed" in out and "#3: in-dev, in-main removed" in out


def test_the_dry_run_of_the_merge_prints_the_closes_the_label_changes_and_writes_nothing(merged, capsys):
    merged.deploy_command = ["deploy.sh"]
    io = MergedIo(dry=True)
    ci.preview_status(io, 9)
    out = capsys.readouterr().out
    assert "dry-run: closed by GitHub at the merge (Closes): #1, #3" in out and "dry-run: stay open for the owner (refs): #2" in out
    assert "dry-run: #1: in-dev -> in-main" in out and "dry-run: #2: in-dev -> in-main" in out
    assert io.written == []
    merged.deploy_command = []
    ci.preview_status(io, 9)
    assert "dry-run: #3: in-dev removed (nothing to deploy)" in capsys.readouterr().out


# ---------------------------------------------------------------- the board

def card(n, labels, state="CLOSED", **extra):
    return {"number": n, "title": f"t{n}", "labels": labels, "state": state, "milestone": None, **extra}


def test_a_closed_issue_that_still_carries_in_main_is_to_deploy_not_deployed(cfg):
    cfg.deploy_command = ["deploy.sh"]
    assert fp.column_for(card(1, ["in-main"])) == "main"
    assert fp.column_for(card(2, [])) == "live" and fp.column_for(card(3, ["in-main"], "OPEN")) == "main"
    assert fp.column_for(card(4, ["in-dev"])) == "live"


def test_without_a_deploy_command_a_closed_issue_is_never_to_deploy(cfg):
    """A project without `[deploy] command` never runs a deploy, so nothing would remove in-main: its closed issues are live whatever their
    labels; an open in-main issue stays where it is (#115)."""
    assert not cfg.deploy_command
    assert fp.column_for(card(1, ["in-main"])) == "live" and fp.column_for(card(2, ["in-main"], state_reason="NOT_PLANNED")) == "live"
    assert fp.column_for(card(3, ["in-main"], "OPEN")) == "main"
    board = fp.build_board([card(1, ["in-main"]), card(2, ["in-main"], state_reason="NOT_PLANNED"), card(3, ["in-main"], "OPEN")], [], set(), [], [])
    kanban = {c["id"]: c for c in fp.build_kanban(board)["columns"]}
    assert [c["number"] for c in kanban["pad"]["cards"]] == [3]
    assert sorted((c["number"], c["section"]) for c in kanban["citadel"]["cards"]) == [(1, None), (2, "notplanned")]


def test_the_kanban_puts_it_on_the_launch_pad_until_the_deploy_removes_the_label(cfg):
    cfg.deploy_command = ["deploy.sh"]
    board = fp.build_board([card(1, ["in-main"]), card(2, []), card(3, ["in-main"], "OPEN")], [], set(), [], [])
    kanban = {c["id"]: c for c in fp.build_kanban(board)["columns"]}
    assert sorted(c["number"] for c in kanban["pad"]["cards"]) == [1, 3]                  # closed by the merge but not deployed, and the open one
    assert "#1" in kanban["pad"]["prompt"]
    assert [c["number"] for c in kanban["citadel"]["cards"]] == [2]


def test_a_closed_issue_marked_not_planned_or_duplicate_stays_under_not_planned_in_the_citadel_and_is_flagged(cfg):
    cfg.deploy_command = ["deploy.sh"]
    dropped = [card(1, ["in-main"], state_reason="NOT_PLANNED"), card(2, ["in-main"], state_reason="DUPLICATE"),
               card(3, ["in-main"], status={"name": "Not planned", "category": "not_planned"}), card(4, ["in-main"], state_reason="COMPLETED")]
    assert [fp.column_for(i) for i in dropped] == ["live", "live", "live", "main"]
    board = fp.build_board(dropped, [], set(), [], [])
    kanban = {c["id"]: c for c in fp.build_kanban(board)["columns"]}
    assert sorted(c["number"] for c in kanban["citadel"]["cards"] if c["section"] == "notplanned") == [1, 2, 3]
    assert [c["number"] for c in kanban["pad"]["cards"]] == [4]
    flagged = [c["number"] for col in board for c in col["cards"] if c["problems"]]
    assert flagged == [1, 2, 3]                                                          # the doctor's list, as the hygiene strip was


def test_closed_in_main_issues_are_fetched_without_a_date_limit(cfg, monkeypatch):
    cfg.deploy_command = ["deploy.sh"]
    calls = []

    def fake_run(*cmd, **k):
        if cmd[:3] == ("gh", "issue", "list"):
            calls.append(cmd)
            state = cmd[cmd.index("--state") + 1]
            if "--label" in cmd:                                         # closed long ago, still in-main
                return '[{"number": 5, "title": "old", "labels": [{"name": "in-main"}], "state": "CLOSED", "stateReason": "COMPLETED"}]'
            return '[]' if state == "open" else '[{"number": 6, "title": "new", "labels": [], "state": "CLOSED"}]'
        return ""
    monkeypatch.setattr(fp, "run", fake_run)
    got = fp.issues()
    waiting = [c for c in calls if "--label" in c][0]
    assert "in-main" in waiting and "--search" not in waiting
    assert sorted(i["number"] for i in got["closed"]) == [5, 6] and sorted(i["number"] for i in got["board"]) == [5, 6]


def test_without_a_deploy_command_the_closed_in_main_issues_are_not_fetched(cfg, monkeypatch):
    calls = []

    def fake_run(*cmd, **k):
        if cmd[:3] == ("gh", "issue", "list"):
            calls.append(cmd)
        return "[]"
    monkeypatch.setattr(fp, "run", fake_run)
    fp.issues()
    assert len(calls) == 2 and not any("--label" in c for c in calls)


def test_a_closed_issue_labelled_in_main_is_not_untidy_with_a_deploy_but_is_without_one(cfg):
    def flagged():
        board = fp.build_board([card(7, ["in-main"]), card(8, ["in-dev"])], [], set(), [], [])
        return [c["number"] for col in board for c in col["cards"] if c["problems"]]
    assert flagged() == [7, 8]
    cfg.deploy_command = ["deploy.sh"]
    assert flagged() == [8]


QUOTING = {"oid": "ba38eba0123456789", "messageHeadline": "chore(import): write old references",
           "messageBody": 'The imported commits mention them as bare #n ("Closes\n#11"), which GitHub reads.\n\nrefs #2'}


def test_a_closing_keyword_in_a_commit_message_closes_too_as_github_does_at_the_merge_into_the_default_branch():
    """GitHub closes an issue a commit names with a keyword once the commit reaches the default branch, even split over a line (#182)."""
    pr = {"title": "Release", "body": "refs #2", "commits": [QUOTING, {"oid": "c0ffee0", "messageHeadline": "Fixes #8", "messageBody": ""}]}
    assert ci.closes_named(pr) == [8, 11]
    assert ci.closes_by_commit(pr) == {11: "ba38eba", 8: "c0ffee0"}


def test_the_merge_names_the_issues_only_a_commit_message_closes_with_the_commit_so_a_quoted_keyword_is_caught(capsys):
    pr = {"title": "Release", "body": "Closes #1\nrefs #2", "commits": [QUOTING, {"oid": "1111111", "messageHeadline": "x", "messageBody": "Closes #1"}]}
    ci.print_closing(pr, 9, dry=True)
    out = capsys.readouterr().out
    assert "dry-run: closed by GitHub at the merge (Closes): #1, #11" in out
    assert "#11 (ba38eba)" in out and "commit message" in out and "#1 (" not in out          # #1 is closed by the description as well
    assert "stay open for the owner (refs): #2" in out
