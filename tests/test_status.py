"""GitHub's issue statuses (saani/status.py, #72): read the repo's list, move an issue only forward, the steps that set them, auto pick on
Todo, the map's cards, `saani status sync` and the `[status]` settings. Everything on the invented project acme/webshop, gh faked."""
import argparse
import json
import subprocess

import pytest

from saani import auto, board_server, comments, config, core, status

STATUSES = [{"id": "S1", "name": "Backlog", "category": {"key": "backlog"}}, {"id": "S2", "name": "Todo", "category": {"key": "planned"}},
            {"id": "S3", "name": "In progress", "category": {"key": "started"}},
            {"id": "S4", "name": "In review", "category": {"key": "started"}},
            {"id": "S5", "name": "Done", "category": {"key": "completed"}},
            {"id": "S6", "name": "Not planned", "category": {"key": "not_planned"}},
            {"id": "S7", "name": "Duplicate", "category": {"key": "duplicate"}}]
FLAT = [{"id": s["id"], "name": s["name"], "category": s["category"]["key"]} for s in STATUSES]


class FakeGh:
    """gh as an `io`: the repo's statuses, one issue at a given status; the writes are recorded."""

    def __init__(self, current=None, statuses=STATUSES, dry=False, fail=False, state="OPEN"):
        self.current, self.statuses, self.dry, self.fail, self.state = current, statuses, dry, fail, state
        self.reads, self.writes = [], []

    def json(self, *cmd):
        self.reads.append(cmd)
        if self.fail:
            raise SystemExit("failed: gh api graphql\nHTTP 502")
        query = next(a for a in cmd if a.startswith("query="))
        if "planningStatuses" in query:
            return {"data": {"repository": {"planningStatuses": {"nodes": self.statuses} if self.statuses is not None else None}}}
        cur = next((s for s in STATUSES if s["name"] == self.current), None)
        return {"data": {"repository": {"issue": {"id": "I_72", "state": self.state, "status": cur}}}}

    def write(self, *cmd):
        self.writes.append(cmd)
        return ""


@pytest.fixture
def fresh():
    status._cache.clear()


def set_to(gh):
    """The status id each setIssueStatus write asked for."""
    return [next(a[2:] for a in w if a.startswith("s=")) for w in gh.writes if "setIssueStatus" in " ".join(w)]


# ---------------------------------------------------------------- settings

def test_the_status_settings_default_to_auto_and_github_s_names():
    c = config.Config()
    assert c.status_enabled == "auto"
    assert c.status_names == {"backlog": "Backlog", "todo": "Todo", "started": "In progress", "review": "In review", "done": "Done"}


def test_status_names_merge_with_the_defaults_and_bad_values_are_refused(tmp_path):
    c = config.from_toml({"project": {"repo": "acme/webshop"}, "status": {"enabled": "off", "names": {"review": "Reviewing"}}}, tmp_path)
    assert c.status_enabled == "off" and c.status_names["review"] == "Reviewing" and c.status_names["todo"] == "Todo"
    with pytest.raises(SystemExit, match="enabled"):
        config.from_toml({"project": {"repo": "acme/webshop"}, "status": {"enabled": "yes"}}, tmp_path)
    with pytest.raises(SystemExit, match="unknown: blocked"):
        config.from_toml({"project": {"repo": "acme/webshop"}, "status": {"names": {"blocked": "Blocked"}}}, tmp_path)


# ---------------------------------------------------------------- reading the repo's statuses

def test_the_repo_s_statuses_are_read_once(fresh):
    gh = FakeGh()
    assert status.available(gh) == FLAT
    assert status.available(gh) == FLAT and len(gh.reads) == 1


@pytest.mark.parametrize("gh", [FakeGh(statuses=None), FakeGh(fail=True)], ids=["not available", "gh refused"])
def test_no_statuses_when_the_repo_has_none_or_gh_refuses(fresh, gh):
    assert status.available(gh) is None


def test_off_in_the_settings_never_asks_github(fresh, cfg):
    cfg.status_enabled = "off"
    gh = FakeGh()
    assert status.available(gh) is None and gh.reads == []


def test_a_step_is_matched_by_name_then_by_category(cfg):
    assert status.resolve("started", FLAT)["name"] == "In progress"
    assert status.resolve("review", FLAT)["name"] == "In review"
    renamed = [dict(s, name={"In progress": "Doing", "In review": "Checking"}.get(s["name"], s["name"])) for s in FLAT]
    assert status.resolve("started", renamed)["name"] == "Doing"           # the first started status
    assert status.resolve("review", renamed)["name"] == "Checking"         # the last one
    cfg.status_names = {**cfg.status_names, "review": "Checking"}
    assert status.step_of({"name": "Checking", "category": "started"}, renamed) == "review"


def test_the_step_of_a_status():
    assert [status.step_of({"name": s["name"], "category": s["category"]}, FLAT) for s in FLAT] == \
        ["backlog", "todo", "started", "review", "done", "closed", "closed"]
    assert status.step_of(None, FLAT) is None


# ---------------------------------------------------------------- moving an issue, only forward

@pytest.mark.parametrize("current, step, expected", [
    (None, "started", "S3"), ("Todo", "started", "S3"), ("Backlog", "review", "S4"), ("In progress", "review", "S4"),
    ("In review", "started", None),            # never back to In progress
    ("In review", "review", None), ("Done", "review", None), ("Not planned", "started", None)])
def test_a_status_only_moves_forward(fresh, current, step, expected):
    gh = FakeGh(current)
    assert status.advance(72, step, gh) == (next(s["name"] for s in FLAT if s["id"] == expected) if expected else None)
    assert set_to(gh) == ([expected] if expected else [])


def test_a_dry_run_says_what_it_would_set(fresh, capsys):
    gh = FakeGh("Todo", dry=True)
    status.advance(72, "started", gh)
    assert "#72 status -> In progress" in capsys.readouterr().out


def test_a_refusal_is_printed_and_never_fails_the_command(fresh, capsys):
    status._cache["acme/webshop"] = FLAT
    assert status.advance(72, "started", FakeGh(fail=True)) is None
    assert "could not set the status of #72" in capsys.readouterr().out


# ---------------------------------------------------------------- saani status set (the owner's move, any direction)

@pytest.mark.parametrize("current, step, expected", [
    ("Backlog", "todo", "S2"), ("Todo", "backlog", "S1"), (None, "todo", "S2"), ("Todo", "started", "S3"),
    ("In review", "started", "S3"), ("Todo", "review", "S4"), ("In progress", "backlog", "S1"), ("Todo", "done", "S5")])
def test_status_set_moves_an_open_issue_in_any_direction(fresh, current, step, expected):
    gh = FakeGh(current)
    assert status.set_status(72, step, gh) == 0
    assert set_to(gh) == [expected]


def test_status_set_to_the_status_it_has_writes_nothing(fresh, capsys):
    gh = FakeGh("Todo")
    assert status.set_status(72, "todo", gh) == 0 and gh.writes == []
    assert "already Todo" in capsys.readouterr().out


def test_status_set_dry_run_prints_the_status(fresh, capsys):
    gh = FakeGh("Backlog", dry=True)
    assert status.set_status(72, "todo", gh) == 0 and gh.writes == []
    assert "dry-run: #72 status -> Todo" in capsys.readouterr().out


def test_status_set_refuses_a_closed_issue(fresh, capsys):
    gh = FakeGh("Done", state="CLOSED")
    assert status.set_status(72, "todo", gh) == 1 and gh.writes == []
    assert "closed" in capsys.readouterr().out


def test_status_set_refuses_an_unknown_step(fresh, capsys):
    gh = FakeGh("Todo")
    assert status.set_status(72, "blocked", gh) == 2 and gh.writes == []
    assert "unknown step" in capsys.readouterr().out


def test_status_set_on_a_repo_without_statuses_says_so_and_does_nothing(fresh, capsys):
    gh = FakeGh("Todo", statuses=None)
    assert status.set_status(72, "todo", gh) == 0 and gh.writes == []
    assert "not available" in capsys.readouterr().out


def test_status_set_refuses_a_number_that_is_not_one(fresh, capsys):
    gh = FakeGh("Todo")
    assert status.set_status("abc", "todo", gh) == 2 and gh.writes == []
    assert "usage: saani status set" in capsys.readouterr().out


def test_status_set_when_the_repo_has_no_status_for_the_step(fresh, capsys):
    gh = FakeGh("Todo", statuses=[STATUSES[0], STATUSES[1]])          # no In progress
    assert status.set_status(72, "started", gh) == 1 and gh.writes == []
    assert "no status for started" in capsys.readouterr().out


def test_status_set_on_an_issue_that_is_not_found(fresh, capsys):
    class Missing(FakeGh):
        def json(self, *cmd):
            if "planningStatuses" in next(a for a in cmd if a.startswith("query=")):
                return super().json(*cmd)
            return {"data": {"repository": {"issue": None}}}
    gh = Missing()
    assert status.set_status(72, "todo", gh) == 1 and gh.writes == []
    assert "not found" in capsys.readouterr().out


class ListGh(FakeGh):
    def read(self, *cmd):
        rows = [{"number": 9, "title": "Nine", "type": "Bug", "labels": [], "milestone": "v1.10", "status": {"name": "Backlog", "category": "backlog"}},
                {"number": 3, "title": "Three", "type": None, "labels": [], "milestone": "v1.9", "status": {"name": "Backlog", "category": "backlog"}},
                {"number": 5, "title": "Five", "type": None, "labels": [], "milestone": None, "status": {"name": "Backlog", "category": "backlog"}},
                {"number": 4, "title": "Four", "type": None, "labels": [], "milestone": "v1.9", "status": {"name": "Todo", "category": "planned"}},
                {"number": 2, "title": "Two", "type": None, "labels": [], "milestone": "v1.9", "status": {"name": "Backlog", "category": "backlog"}}]
        return "\n".join(json.dumps(r) for r in rows)


def test_status_list_gives_the_backlog_by_milestone_version_then_number(fresh):
    rows = status.list_step("backlog", ListGh())
    assert [r["number"] for r in rows] == [2, 3, 9, 5]                 # v1.9 before v1.10, no milestone last, Todo left out


def test_status_list_json_and_a_repo_without_statuses(fresh, monkeypatch, capsys):
    monkeypatch.setattr(core.status, "io_default", lambda: ListGh())
    assert status.cmd_list(argparse.Namespace(number=None, json=True)) == 0
    assert [r["number"] for r in json.loads(capsys.readouterr().out)] == [2, 3, 9, 5]
    status._cache.clear()
    monkeypatch.setattr(core.status, "io_default", lambda: ListGh(statuses=None))
    assert status.cmd_list(argparse.Namespace(number=None, json=True)) == 0
    assert "not available" in capsys.readouterr().out


def test_status_set_through_the_command_line(fresh, monkeypatch, capsys):
    gh = FakeGh("Backlog")
    monkeypatch.setattr(core.comments, "Direct", lambda dry=False: gh)
    args = argparse.Namespace(action="set", number="#72", step="todo", dry_run=False)
    assert core.cmd_status(args) == 0
    assert set_to(gh) == ["S2"]


def test_nothing_happens_on_a_repo_without_statuses():
    gh = FakeGh("Todo")                                     # conftest: acme/webshop has none
    assert status.advance(72, "started", gh) is None and gh.writes == []


# ---------------------------------------------------------------- the steps that set it

@pytest.mark.parametrize("kind, expected", [("started", ["S3"]), ("review", ["S4"]), ("on-dev", ["S4"]), ("on-main", ["S4"]),
                                            ("question", []), ("progress", []), ("deployed", [])])
def test_status_comments_move_the_status(fresh, monkeypatch, kind, expected):
    monkeypatch.setattr(auto, "journal", lambda *a: None)
    gh = FakeGh("Todo")
    comments.post(72, kind, {"Commit": "abc1234"}, io=gh)
    assert set_to(gh) == expected


def test_a_comment_whose_label_the_caller_sets_still_moves_the_status(fresh, monkeypatch):
    monkeypatch.setattr(auto, "journal", lambda *a: None)
    gh = FakeGh("In progress")
    comments.post(72, "on-main", {"Pull request": "#9"}, io=gh, labels=False)
    assert set_to(gh) == ["S4"]


# ---------------------------------------------------------------- auto pick: everything but Backlog

def issue(n, status_name=None, **kw):
    cat = next((s["category"] for s in FLAT if s["name"] == status_name), None)
    return {"number": n, "title": f"issue {n}", "labels": [], "milestone": "v1.0.0", "body": "", "type": "Task",
            "status": {"name": status_name, "category": cat} if status_name else None, **kw}


def test_with_statuses_auto_pick_skips_backlog_and_no_status():
    issues = [issue(1, "Todo"), issue(2, "Backlog"), issue(3), issue(4, "In review"), issue(5, "In progress")]
    eligible, skipped = auto.choose(issues, set(), {}, "2026-11-24", statuses=FLAT)
    assert [e["number"] for e in eligible] == [1, 4, 5]
    assert skipped == [{"number": 2, "reason": "in Backlog"}, {"number": 3, "reason": "no status (Backlog)"}]


def test_an_issue_with_no_status_is_skipped_also_with_only():
    eligible, skipped = auto.choose([issue(3)], set(), {}, "2026-11-24", only={3}, statuses=FLAT)
    assert eligible == [] and skipped == [{"number": 3, "reason": "no status (Backlog)"}]


def test_an_open_issue_marked_done_not_planned_or_duplicate_is_not_taken():
    issues = [issue(1, "Done"), issue(2, "Not planned"), issue(3, "Duplicate"), issue(4, "Todo")]
    eligible, skipped = auto.choose(issues, set(), {}, "2026-11-24", statuses=FLAT)
    assert [e["number"] for e in eligible] == [4]
    assert [s["reason"] for s in skipped] == ["status: Done (open, but marked finished)", "status: Not planned (open, but marked finished)",
                                             "status: Duplicate (open, but marked finished)"]


def test_a_renamed_backlog_is_still_backlog():
    statuses = [{"id": "S1", "name": "Icebox", "category": "backlog"}]
    eligible, skipped = auto.choose([issue(1, status={"name": "Icebox", "category": "backlog"})], set(), {}, "2026-11-24", statuses=statuses)
    assert eligible == [] and skipped == [{"number": 1, "reason": "in Backlog"}]


def test_without_statuses_auto_pick_is_as_before():
    eligible, _ = auto.choose([issue(1, "Todo"), issue(2, "Backlog"), issue(3)], set(), {}, "2026-11-24", statuses=None)
    assert [e["number"] for e in eligible] == [1, 2, 3]


def test_the_older_reasons_still_come_first():
    _, skipped = auto.choose([issue(5, "Backlog", labels=["in-dev"])], set(), {}, "2026-11-24", statuses=FLAT)
    assert skipped == [{"number": 5, "reason": "already on dev"}]


def test_auto_reads_types_and_statuses_in_one_listing(monkeypatch):
    monkeypatch.setattr(auto, "gh", lambda *a: "4\tBug\tTodo\tplanned\n5\t\tBacklog\tbacklog\n6\tTask\t\t\n")
    types, statuses = auto.read_types_and_statuses()
    assert types == {4: "Bug", 6: "Task"}
    assert statuses == {4: {"name": "Todo", "category": "planned"}, 5: {"name": "Backlog", "category": "backlog"}}


# ---------------------------------------------------------------- the map

def test_the_map_s_cards_carry_the_status(monkeypatch):
    def fake_run(*args, **kw):
        if args[1] == "issue":
            return json.dumps([{"number": 1, "title": "a", "labels": [], "state": "OPEN"}, {"number": 2, "title": "b", "labels": [], "state": "OPEN"}])
        return "1\tBug\tIn review\tstarted\n2\tTask\t\t\n"
    monkeypatch.setattr(board_server, "run", fake_run)
    rows = board_server.gh_issues("--state", "open", "--limit", "300")
    assert [(r["number"], r["status"]) for r in rows] == [(1, {"name": "In review", "category": "started"}), (2, None)]


def test_the_map_shows_the_status_and_the_sample_has_both_cases():
    page = (board_server.HERE / "map.html").read_text(encoding="utf-8")
    assert "c.status.name" in page
    cards = json.loads(board_server.MOCK_FILE.read_text(encoding="utf-8"))["cards"]
    assert any(c.get("status") for c in cards) and any(not c.get("status") for c in cards)


# ---------------------------------------------------------------- saani status sync

def test_sync_plans_from_what_saani_knows():
    issues = [{"number": 1, "labels": ["in-dev"], "milestone": None, "status": None},
              {"number": 2, "labels": [], "milestone": None, "status": None},
              {"number": 3, "labels": [], "milestone": "v1.0.0", "status": None},
              {"number": 4, "labels": [], "milestone": None, "status": {"name": "Todo", "category": "planned"}},
              {"number": 5, "labels": ["in-main"], "milestone": None, "status": {"name": "Todo", "category": "planned"}},
              {"number": 6, "labels": [], "milestone": "v1.0.0", "status": {"name": "Backlog", "category": "backlog"}},
              {"number": 7, "labels": [], "milestone": None, "status": {"name": "In review", "category": "started"}},
              {"number": 8, "labels": [], "milestone": None, "status": None}]
    rows = status.sync_plan(issues, {8}, FLAT)
    assert [(n, old, new, step) for n, old, new, step, _ in rows] == [
        (1, None, "In review", "review"), (2, None, "Backlog", "backlog"), (3, None, "Todo", "todo"),
        (5, "Todo", "In review", "review"), (8, None, "In progress", "started")]   # 4, 6, 7: the owner's choice, left alone


def test_sync_on_a_repo_without_statuses_does_nothing(capsys):
    assert status.cmd_sync(type("Args", (), {"apply": True})()) == 0
    assert "not available" in capsys.readouterr().out


# ---------------------------------------------------------------- review of #72: failures, edge statuses, sync end to end

def test_a_gh_failure_is_not_cached_and_strict_callers_stop(fresh):
    assert status.available(FakeGh(fail=True)) is None
    assert "acme/webshop" not in status._cache                 # the next call asks again
    with pytest.raises(SystemExit, match="could not read the repo's issue statuses"):
        status.available(FakeGh(fail=True), strict=True)


def test_auto_pick_stops_when_the_statuses_cannot_be_read(fresh, monkeypatch):
    monkeypatch.setattr(status, "io_default", lambda: FakeGh(fail=True))
    with pytest.raises(SystemExit, match="saani auto pick: could not read"):
        auto.pick_statuses()


def test_a_renamed_review_status_is_found_with_the_default_names():
    renamed = [dict(s, name={"In progress": "Doing", "In review": "Checking"}.get(s["name"], s["name"])) for s in FLAT]
    assert status.step_of({"name": "Doing", "category": "started"}, renamed) == "started"
    assert status.step_of({"name": "Checking", "category": "started"}, renamed) == "review"


def test_a_repo_with_one_started_status_settles():
    one = [s for s in FLAT if s["name"] != "In review"]
    assert status.plan({"name": "In progress", "category": "started"}, "review", one) == (None, "already In progress")


def test_a_status_saani_does_not_know_is_left():
    target, why = status.plan({"name": "Blocked", "category": "blocked"}, "started", FLAT)
    assert target is None and "not one of Saani's steps" in why


def test_the_rest_listing_of_open_issues_is_read(monkeypatch):
    class Io(FakeGh):
        def read(self, *cmd):
            return "\n".join(['{"number":3,"labels":["in-dev"],"milestone":"v1","status":{"id":4,"name":"Todo","category":"planned"}}',
                              '{"number":4,"labels":[],"milestone":null,"status":null}', ""])
    assert status.read_open_issues(Io()) == [
        {"number": 3, "labels": ["in-dev"], "milestone": "v1", "status": {"name": "Todo", "category": "planned"}},
        {"number": 4, "labels": [], "milestone": None, "status": None}]


@pytest.mark.parametrize("apply", [False, True])
def test_sync_prints_the_plan_and_applies_only_with_apply(fresh, monkeypatch, capsys, apply):
    gh = FakeGh(None)
    status._cache["acme/webshop"] = FLAT
    monkeypatch.setattr(status, "io_default", lambda: gh)
    monkeypatch.setattr(status, "read_open_issues", lambda io: [{"number": 7, "labels": ["in-main"], "milestone": None, "status": None}])
    monkeypatch.setattr(auto, "started_issues", lambda folders, branches: (set(), set()))
    monkeypatch.setattr(core, "git", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="", stderr=""))
    assert status.cmd_sync(type("Args", (), {"apply": apply})()) == 0
    out = capsys.readouterr().out
    assert "#7" in out and "In review" in out and "on dev or main" in out
    assert set_to(gh) == (["S4"] if apply else []) and (("would move" in out) != apply)
    stage = [w for w in gh.writes if w[:3] == ("gh", "issue", "comment")]          # a status change alone is logged: comment with the line
    assert (len(stage) == 1 and stage[0][-1].startswith("### ↪ Stage") and "from=pad to=pad status=In review by=saani cmd=status sync" in stage[0][-1]) \
        == apply
    assert ("the comment would end with <!-- saani:stage v=1" in out) != apply


def test_saani_status_sync_is_wired(monkeypatch):
    seen = {}
    monkeypatch.setattr(status, "cmd_sync", lambda args: seen.setdefault("apply", args.apply) or 0)
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    core.add_parsers(sub)
    args = parser.parse_args(["status", "sync", "--apply"])
    args.run(args)
    assert seen == {"apply": True}


def test_a_stalled_gh_times_out(monkeypatch):
    def slow(*a, **k):
        assert k["timeout"] == comments.GH_TIMEOUT
        raise subprocess.TimeoutExpired(a[0], k["timeout"])
    monkeypatch.setattr(comments.subprocess, "run", slow)
    with pytest.raises(SystemExit, match="took more than"):
        comments.Direct().read("gh", "api", "graphql")
