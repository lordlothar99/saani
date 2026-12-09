"""saani/ci.py: GitHub Actions within the free minutes, the PC for the rest; a refused run falls back to the PC; the PC tests the pull
request's head in its own worktree, through the test queue."""
import datetime
import pathlib

import pytest

from saani import ci as fci


@pytest.fixture(autouse=True)
def jobs(cfg):
    """A project with one heavy job and two small automatic workflows, and its PC checks."""
    cfg.ci_jobs = {"pr-ci": {"minutes": 24, "heavy": True, "what": "the pull request CI"},
                   "main-ci": {"minutes": 5, "heavy": False, "what": "CI on a push to production"},
                   "relabel": {"minutes": 1, "heavy": False, "what": "in-dev -> in-main after a merge", "workflow": "Relabel merged issues"},
                   "watch": {"minutes": 1, "heavy": False, "what": "a weekly dependency watch", "workflow": "Release watch"}}
    cfg.check = ["{python}", "-I", "scripts/check_repo.py"]
    cfg.full = ["{python}", "scripts/test_all.py"]
    return cfg

DAY = datetime.date(2026, 12, 10)          # day 10 of 31


def b(used, today=DAY):
    return fci.budget(used, today)


def test_only_this_months_actions_minutes_count_and_storage_never_does():
    """Storage gigabyte-hours once added to the minutes gave 2,372 instead of 2,000; only unitType Minutes counts."""
    items = [{"date": "2026-12-01T00:00:00Z", "product": "actions", "sku": "Actions Linux", "quantity": 300, "unitType": "Minutes"},
             {"date": "2026-12-01T00:00:00Z", "product": "actions", "sku": "Actions storage", "quantity": 372, "unitType": "GigabyteHours"},
             {"date": "2026-12-01T00:00:00Z", "product": "actions", "sku": "Actions Linux", "quantity": 20, "unitType": "Minutes",
              "repositoryName": "another-repo"},
             {"date": "2026-11-01T00:00:00Z", "product": "actions", "sku": "Actions Linux", "quantity": 2000, "unitType": "Minutes"},
             {"date": "2026-12-01T00:00:00Z", "product": "packages", "quantity": 99, "unitType": "Minutes"}]
    assert fci.month_used(items, DAY) == 320                  # every repo of the account: the free minutes are one pool


def test_the_budget_knows_what_is_left_and_how_much_of_the_month_passed():
    x = b(500)
    assert x["left"] == 1500 and x["days_left"] == 21
    assert x["share_passed"] == pytest.approx(10 / 31, abs=0.001) and x["share_used"] == 0.25


def test_the_pull_request_ci_runs_on_github_when_minutes_are_left_and_the_month_is_on_pace():
    where, why = fci.place("pr-ci", b(300))
    assert where == "github" and "1700 minutes left" in why


def test_the_pull_request_ci_goes_to_the_pc_when_the_reserve_would_be_touched():
    where, why = fci.place("pr-ci", b(fci.cfg().ci_free_minutes - fci.cfg().ci_reserve_minutes - 10))
    assert where == "pc" and "reserve" in why


def test_the_pull_request_ci_goes_to_the_pc_when_the_month_spends_ahead_of_time():
    where, why = fci.place("pr-ci", b(1200))                  # 60% used on day 10 of 31
    assert where == "pc" and "ahead" in why


def test_a_small_job_still_runs_on_github_when_a_heavy_one_would_not():
    x = b(1200)
    assert fci.place("relabel", x)[0] == "github" and fci.place("pr-ci", x)[0] == "pc"


def test_everything_goes_to_the_pc_when_github_refuses_or_nothing_is_left():
    for x, refused in ((b(300), True), (b(fci.cfg().ci_free_minutes), False)):
        assert all(fci.place(job, x, refused)[0] == "pc" for job in fci.cfg().ci_jobs)


def test_the_small_automatic_workflows_are_switched_off_when_the_month_is_spent():
    assert all(fci.wanted_workflows(b(300)).values())
    assert not any(fci.wanted_workflows(b(fci.cfg().ci_free_minutes - 5)).values())
    assert not any(fci.wanted_workflows(b(300), refused=True).values())
    assert set(fci.wanted_workflows(b(0))) == {"Relabel merged issues", "Release watch"}


def test_a_refused_run_has_no_step_and_a_failed_run_has_some():
    refused = [{"name": "Repo checks", "conclusion": "failure", "steps": []}]
    failed = [{"name": "Unit tests", "conclusion": "failure", "steps": [{"name": "pytest", "conclusion": "failure"}]}]
    assert fci.refused_run(refused) and fci.refused_run([]) and not fci.refused_run(failed)


def test_the_dispatched_run_is_found_by_its_commit_event_and_time():
    runs = [{"databaseId": 1, "headSha": "abc", "event": "workflow_dispatch", "createdAt": "2026-12-10T08:00:00Z"},
            {"databaseId": 2, "headSha": "abc", "event": "push", "createdAt": "2026-12-10T09:00:00Z"},
            {"databaseId": 3, "headSha": "abc", "event": "workflow_dispatch", "createdAt": "2026-12-10T09:01:00Z"},
            {"databaseId": 4, "headSha": "zzz", "event": "workflow_dispatch", "createdAt": "2026-12-10T09:02:00Z"}]
    assert fci.pick_run(runs, "abc", "2026-12-10T09:00:30Z")["databaseId"] == 3
    assert fci.pick_run(runs, "abc", "2026-12-10T10:00:00Z") is None


def test_every_job_has_a_measured_cost_and_the_heavy_one_is_the_pull_request_ci():
    assert {j for j, s in fci.cfg().ci_jobs.items() if s["heavy"]} == {"pr-ci"}
    assert all(s["minutes"] >= 1 for s in fci.cfg().ci_jobs.values())


class FakeProcess:
    def __init__(self, returncode):
        self.returncode = returncode


def pc_run(monkeypatch, tmp_path, check_code=0, full_code=0):
    """on_pc with git, the queue and check_repo replaced: what ran where, in order."""
    calls = []
    main = tmp_path / "webshop"
    fci.cfg().root = main                  # the worktrees sit beside it

    def git(*args, cwd=None, check=True):
        calls.append(("git",) + args)
        if args[:2] == ("worktree", "add"):
            pathlib.Path(args[3]).mkdir(parents=True)
        return ""

    monkeypatch.setattr(fci.core, "main_checkout", lambda cwd=None: main)
    monkeypatch.setattr(fci.core, "latest_timing_report", lambda cwd=None: None)
    monkeypatch.setattr(fci.core, "git", git)
    monkeypatch.setattr(fci.core, "queued_run", lambda kind, command, cwd, fresh=False: calls.append(("queue", kind, command[-1], cwd) + (("fresh",) if fresh else ())) or full_code)
    monkeypatch.setattr(fci.subprocess, "run", lambda cmd, cwd=None: calls.append(("run", cmd[-1], cwd)) or FakeProcess(check_code))
    return fci.on_pc("ab432e0da646abf025f055f1b8f0e920abd2a22b")[0], calls, fci.cfg().wt_dir / "ci-ab432e0da646"


def test_the_pc_tests_the_pull_requests_head_in_its_own_worktree_through_the_queue(monkeypatch, tmp_path):
    """Run from a checkout on another branch, the PC's CI once tested that branch and posted the result on the pull request's commit."""
    result, calls, folder = pc_run(monkeypatch, tmp_path)
    assert result == "passed"
    assert calls[0] == ("git", "worktree", "add", "--detach", str(folder), "ab432e0da646abf025f055f1b8f0e920abd2a22b")
    assert ("run", "scripts/check_repo.py", folder) in calls
    assert ("queue", "full", "scripts/test_all.py", folder, "fresh") in calls   # one test job at a time on the PC; the CI never reuses (#58)
    assert calls[-1] == ("git", "worktree", "remove", "--force", str(folder))


def test_a_failed_check_skips_the_full_run_and_the_worktree_is_still_removed(monkeypatch, tmp_path):
    result, calls, folder = pc_run(monkeypatch, tmp_path, check_code=1)
    assert result == "failed" and not [c for c in calls if c[0] == "queue"]
    assert calls[-1] == ("git", "worktree", "remove", "--force", str(folder))
    result, calls, folder = pc_run(monkeypatch, tmp_path / "again", full_code=1)
    assert result == "failed" and calls[-1][:3] == ("git", "worktree", "remove")


class FakeGh:
    """A Run whose gh calls are answered from a table: no network. `workflow` False: GitHub answers 404 for the workflow file."""
    dry = False

    def __init__(self, workflow):
        self.workflow, self.calls = workflow, []

    def ok(self, *cmd):
        self.calls.append(cmd)
        return self.workflow

    def read(self, *cmd, check=True):
        self.calls.append(cmd)
        return "abc123"

    def json(self, *cmd):
        self.calls.append(cmd)
        return [{"number": 7, "headRefOid": "abc123"}] if cmd[:3] == ("gh", "pr", "list") else None

    def write(self, *cmd):
        self.calls.append(cmd)
        return ""


def pr_run(monkeypatch, workflow, **kw):
    run = FakeGh(workflow)
    statuses, logged = [], []
    monkeypatch.setattr(fci, "current_budget", lambda r: {"left": 1500, "share_used": .1, "share_passed": .5})
    monkeypatch.setattr(fci, "refused_this_month", lambda r: pytest.fail("asks GitHub's runs of a workflow that is not there"))
    monkeypatch.setattr(fci, "on_pc", lambda sha: ("passed", 4))
    monkeypatch.setattr(fci, "on_github", lambda *a: pytest.fail("starts a GitHub run"))
    monkeypatch.setattr(fci, "set_status", lambda r, sha, state, text, url=None: statuses.append((state, text)))
    monkeypatch.setattr(fci, "log", logged.append)
    return fci.cmd_pr(run, **kw), statuses, logged


def test_a_missing_workflow_file_sends_the_pull_request_ci_to_the_pc_and_says_why(monkeypatch):
    """`gh run list` answered HTTP 404 and the command stopped; now the PC runs it, the reason is in the status and in the log."""
    code, statuses, logged = pr_run(monkeypatch, workflow=False)
    assert code == 0 and statuses[-1][0] == "success"
    assert "ci.yml is not on" in statuses[-1][1] and "default branch" in statuses[-1][1]
    assert logged[0]["place"] == "pc" and "ci.yml" in logged[0]["why"]


def test_pc_forces_the_pull_request_ci_onto_the_pc_whatever_the_budget_says(monkeypatch):
    code, statuses, logged = pr_run(monkeypatch, workflow=True, force_pc=True)
    assert code == 0 and logged[0]["place"] == "pc" and logged[0]["why"] == "forced with --pc"


VISIBILITY = ("gh", "api", "repos/acme/webshop")


def where_run(monkeypatch, where="cloud", public=False, left=1500, github="passed", forced=False, refused_before=False):
    """cmd_pr with `[ci] where`, the repository's visibility, the minutes left and GitHub's answer set; what was asked of GitHub is returned
    (`asked`: billing and GitHub runs; `calls`: every gh command, the visibility read included)."""
    fci.cfg().ci_where = where
    asked, logged = [], []
    run = FakeGh(True)
    run_json = run.json

    def answer(*cmd):
        return ({"private": not public} if cmd == VISIBILITY and not run.calls.append(cmd) else run_json(*cmd))
    run.json = answer
    monkeypatch.setattr(fci, "current_budget", lambda r: asked.append("billing") or fci.budget(2000 - left, DAY))
    monkeypatch.setattr(fci, "refused_this_month", lambda r: refused_before)
    monkeypatch.setattr(fci, "on_pc", lambda sha: ("passed", 4))
    monkeypatch.setattr(fci, "on_github", lambda *a: asked.append("github") or (github, None, 3))
    monkeypatch.setattr(fci, "set_status", lambda *a, **k: None)
    monkeypatch.setattr(fci, "log", logged.append)
    assert fci.cmd_pr(run, force_pc=forced) == 0
    return asked, logged[-1]["place"], run.calls


def test_cloud_sends_a_private_repo_with_minutes_to_github_and_one_without_to_the_pc(monkeypatch):
    assert where_run(monkeypatch)[:2] == (["billing", "github"], "github")
    asked, place_, _ = where_run(monkeypatch, left=10)
    assert asked == ["billing"] and place_ == "pc"


def test_a_public_repo_goes_to_github_without_a_budget_check_even_with_no_minutes_left(monkeypatch):
    asked, place_, _ = where_run(monkeypatch, public=True, left=0)
    assert asked == ["github"] and place_ == "github"         # no billing call


def test_a_job_github_refuses_falls_back_to_the_pc_for_a_public_and_a_private_repo(monkeypatch):
    for public in (True, False):
        assert where_run(monkeypatch, public=public, github="refused")[1] == "pc"


def test_local_runs_on_the_pc_and_asks_neither_the_billing_nor_the_workflow(monkeypatch):
    for public in (True, False):
        asked, place_, calls = where_run(monkeypatch, "local", public=public)
        assert asked == [] and place_ == "pc"                  # no billing read, no GitHub run
        assert not [c for c in calls if c[:3] == VISIBILITY or "workflows" in " ".join(c)]   # nor visibility, nor workflow file


def test_the_visibility_is_read_once_with_the_exact_read_only_call(monkeypatch):
    calls = where_run(monkeypatch, public=True)[2]
    assert calls.count(VISIBILITY) == 1
    calls = where_run(monkeypatch, public=False)[2]
    assert calls.count(VISIBILITY) == 1 and not [c for c in calls if "-X" in c and c[:3] == VISIBILITY]


def test_cloud_public_with_a_run_github_refused_this_month_goes_to_the_pc(monkeypatch):
    asked, place_, _ = where_run(monkeypatch, public=True, refused_before=True)
    assert asked == [] and place_ == "pc"


def test_pc_still_forces_the_pc_under_cloud_for_a_public_repo(monkeypatch):
    asked, place_, _ = where_run(monkeypatch, public=True, forced=True)
    assert asked == [] and place_ == "pc"


def test_a_failure_to_read_the_visibility_counts_as_private(monkeypatch):
    class Broken:
        def json(self, *cmd):
            raise SystemExit("gh failed")
    assert not fci.is_public(Broken())
    assert fci.is_public(type("R", (), {"json": lambda self, *c: {"private": False}})())
    assert not fci.is_public(type("R", (), {"json": lambda self, *c: {"private": True}})())


def test_place_and_the_small_workflows_follow_where(cfg):
    cfg.ci_where = "local"
    assert fci.place("pr-ci", None)[0] == "pc" and fci.place("relabel", b(0))[0] == "pc"
    assert not any(fci.wanted_workflows(None).values())
    cfg.ci_where = "cloud"
    assert fci.place("pr-ci", None)[0] == "github" and all(fci.wanted_workflows(None).values())
    assert fci.place("pr-ci", None, refused=True)[0] == "pc"


def test_where_takes_cloud_or_local_and_refuses_the_rest():
    from saani import config
    base = {"project": {"repo": "acme/webshop"}}
    assert config.from_toml(base, ".").ci_where == "cloud"
    assert config.from_toml({**base, "ci": {"where": "local"}}, ".").ci_where == "local"
    with pytest.raises(SystemExit, match='"cloud" or "local"'):
        config.from_toml({**base, "ci": {"where": "both"}}, ".")


class FakeMergeGh:
    """A stand-in for ci.Run: answers the gh reads from `answers` (by the command's words) and records the writes."""
    def __init__(self, answers, dry=False):
        self.answers, self.dry, self.written = answers, dry, []

    def json(self, *cmd):
        for words, answer in self.answers.items():
            if all(w in cmd for w in words):
                return answer
        return None

    def write(self, *cmd):
        self.written.append(cmd)
        return ""


MERGED = {"state": "MERGED", "mergedAt": "2026-11-22T14:26:00Z", "title": "Release (refs #2, #12)", "body": "Closes #15\nrefs #26",
          "commits": [{"messageHeadline": "Board (refs #27)", "messageBody": "Why: x\nUndo: y"}]}


def test_the_issues_a_pull_request_names_come_from_its_title_body_and_commits():
    assert fci.issues_named(MERGED) == [2, 12, 15, 26, 27]
    assert fci.issues_named({}) == []


def test_free_text_with_a_number_names_no_issue_only_the_closes_and_refs_forms_do():
    notes = ("## Release notes\n\n- #7 Fix the year display (#2026): Result: the year 2026 shows, see #99 and issue #100\n\n"
             "Closes #7\nrefs #8")
    assert fci.issues_named({"title": "Release v1.0.0 (#2026)", "body": notes}) == [7, 8]
    assert fci.issues_named({"title": "Release (#2026)", "body": "see #99"}) == []


def test_commit_forms_refs_lists_and_parentheses_name_their_issues():
    commits = [{"messageHeadline": "Cart total (refs #14)", "messageBody": "Why: x\nUndo: y"},
               {"messageHeadline": "Cart", "messageBody": "Refs #12, #13\nsee #99"}]
    assert fci.issues_named({"commits": commits}) == [12, 13, 14]


def test_the_hotfix_pull_request_body_still_names_its_issue(cfg):
    from saani import core
    assert fci.issues_named({"title": "Hotfix", "body": core.hotfix_pr_body(12)}) == [12]


def test_after_a_merge_the_issues_in_dev_swap_to_in_main_by_gh_when_no_relabel_command_is_set(jobs, monkeypatch, capsys):
    from saani import core
    cleaned = []
    monkeypatch.setattr(core, "finished_auto_runs", lambda before=None, cwd=None: [(None, "auto/2026-11-01_1000")])
    monkeypatch.setattr(core, "remove_auto_runs", lambda found, dry=False, cwd=None: cleaned.append(found))
    monkeypatch.setattr(fci, "log", lambda entry: None)
    jobs.relabel = None
    gh = FakeMergeGh({("pr", "view"): MERGED, ("workflow", "list"): [],
                 ("issue", "view", "2"): {"labels": [{"name": "in-dev"}], "state": "OPEN"},
                 ("issue", "view", "12"): {"labels": [{"name": "in-dev"}], "state": "OPEN"},
                 ("issue", "view", "15"): {"labels": [{"name": "ui"}], "state": "OPEN"},      # not in dev: left alone
                 ("issue", "view", "26"): {"labels": [], "state": "OPEN"}})
    assert fci.cmd_merged(gh, 26) == 0
    edited = sorted(int(w[3]) for w in gh.written if w[:3] == ("gh", "issue", "edit"))
    assert edited == [2, 12] and all("--add-label" in w and "in-main" in w for w in gh.written if w[1:3] == ("issue", "edit"))
    assert cleaned == [[(None, "auto/2026-11-01_1000")]]                                        # the finished auto run goes too


RELABEL = "Relabel merged issues"


def relabel_world(jobs, monkeypatch, runs, slept):
    from saani import core
    monkeypatch.setattr(core, "finished_auto_runs", lambda before=None, cwd=None: [])
    monkeypatch.setattr(core, "remove_auto_runs", lambda found, dry=False, cwd=None: None)
    monkeypatch.setattr(fci, "log", lambda entry: None)
    monkeypatch.setattr(fci.time, "sleep", lambda s: slept.append(s))
    jobs.relabel = None
    return FakeMergeGh({("pr", "view"): {**MERGED, "title": "x", "body": "", "commits": []},
                        ("workflow", "list"): [{"name": RELABEL, "state": "active"}], ("run", "list"): runs})


def test_a_relabel_run_from_before_the_merge_does_not_count_and_gh_relabels_itself(jobs, monkeypatch):
    slept = []
    old = [{"databaseId": 1, "conclusion": "success", "createdAt": "2026-11-22T13:00:00Z"}]    # MERGED merged at 14:26
    gh = relabel_world(jobs, monkeypatch, old, slept)
    assert fci.cmd_merged(gh, 26) == 0
    assert len(slept) == 11                                                  # it waited about a minute for a run that never came


def test_a_relabel_run_created_after_the_merge_counts(jobs, monkeypatch, capsys):
    slept = []
    new = [{"databaseId": 2, "conclusion": "success", "createdAt": "2026-11-22T14:27:00Z"}]
    gh = relabel_world(jobs, monkeypatch, new, slept)
    assert fci.cmd_merged(gh, 26) == 0 and slept == []
    assert "ran on GitHub (run 2)" in capsys.readouterr().out


def test_a_pull_request_that_is_not_merged_relabels_nothing(jobs, capsys):
    jobs.relabel = None
    gh = FakeMergeGh({("pr", "view"): {"state": "OPEN"}, ("workflow", "list"): []})
    assert fci.cmd_merged(gh, 30) == 1 and gh.written == []
    assert "not merged" in capsys.readouterr().out


# ---------------------------------------------------------------- #176: the status left pending after the run ended

HEAD = "abc123"
CREATED, ENDED = "2026-03-02T10:00:00Z", "2026-03-02T10:24:30Z"        # invented: a 25-minute run
PENDING_GH = {"statuses": [{"context": "saani/ci", "state": "pending", "description": "running on GitHub Actions"}]}
PENDING_PC = {"statuses": [{"context": "saani/ci", "state": "pending", "description": "running on the owner's PC"}]}
SUCCESS = {"statuses": [{"context": "saani/ci", "state": "success", "description": "passed on GitHub Actions in 25 min"}]}
STEPS = [{"steps": [1]}]


def gh_run(status="completed", conclusion="success", sha=HEAD, event="workflow_dispatch"):
    return {"databaseId": 47, "headSha": sha, "event": event, "createdAt": CREATED, "url": "https://run/47",
            "status": status, "conclusion": conclusion}


def view(status="completed", conclusion="success", jobs=STEPS):
    return {"status": status, "conclusion": conclusion, "jobs": jobs, "createdAt": CREATED, "updatedAt": ENDED}


class StatusGh(FakeGh):
    """FakeGh that also answers the commit's combined status, the CI workflow's runs and a run's views (one per read, the last repeats;
    an exception in the list is raised, as a failed gh read)."""

    def __init__(self, combined, runs, views=None):
        super().__init__(True)
        self.combined, self.runs, self.views = combined, runs, list(views or [view()])

    def answer(self, what):
        return what() if callable(what) else what

    def json(self, *cmd):
        self.calls.append(cmd)
        if cmd[:3] == ("gh", "pr", "list"):
            return [{"number": 7, "headRefOid": HEAD}]
        if cmd[:2] == ("gh", "api") and cmd[2].endswith(f"commits/{HEAD}/status"):
            return self.answer(self.combined)
        if cmd[:3] == ("gh", "run", "list"):
            return self.answer(self.runs)
        if cmd[:3] == ("gh", "run", "view"):
            v = self.views.pop(0) if len(self.views) > 1 else self.views[0]
            if isinstance(v, BaseException):
                raise v
            return v
        return None


def resume_world(monkeypatch, run, where="cloud"):
    fci.cfg().ci_where = where
    statuses, logged, watched, finishers = [], [], [], []
    monkeypatch.setattr(fci, "is_public", lambda r: True)
    monkeypatch.setattr(fci, "refused_this_month", lambda r: False)
    monkeypatch.setattr(fci, "on_pc", lambda sha: ("passed", 4))
    monkeypatch.setattr(fci, "on_github", lambda *a: statuses.append(("dispatched",)) or ("passed", "https://run/new", 25))
    monkeypatch.setattr(fci.subprocess, "run", lambda cmd, **k: watched.append(cmd))
    monkeypatch.setattr(fci.time, "sleep", lambda s: None)
    monkeypatch.setattr(fci, "set_status", lambda r, sha, state, text, url=None: statuses.append((state, text, url)))
    monkeypatch.setattr(fci, "start_finisher", lambda *a: finishers.append(a))
    monkeypatch.setattr(fci, "log", logged.append)
    monkeypatch.setattr(fci, "comment_in_pr", lambda *a: None)
    return statuses, logged, watched, finishers


def test_a_head_left_pending_with_a_finished_github_run_gets_that_runs_result_and_no_new_run(monkeypatch):
    """The run succeeded, saani/ci stayed pending, and only a new full run on the same commit moved it on. Now `ci pr` posts the finished
    run's result."""
    statuses, logged, watched, finishers = resume_world(monkeypatch, run := StatusGh(PENDING_GH, [gh_run()]))
    assert fci.cmd_pr(run) == 0
    assert ("dispatched",) not in statuses and not watched and not finishers   # no new run, nothing to watch: the run is over
    assert statuses == [("success", statuses[0][1], "https://run/47")] and "25 min" in statuses[0][1] and "resumed" in statuses[0][1]
    assert logged[-1]["result"] == "passed" and logged[-1]["place"] == "github"


def test_a_head_left_pending_with_a_failed_github_run_gets_its_failure(monkeypatch):
    run = StatusGh(PENDING_GH, [gh_run(conclusion="failure")], [view(conclusion="failure")])
    statuses, *_ = resume_world(monkeypatch, run)
    assert fci.cmd_pr(run) == 1 and statuses[-1][0] == "failure" and ("dispatched",) not in statuses


def test_a_github_run_still_going_on_the_head_is_watched_with_a_finisher_and_not_started_again(monkeypatch):
    run = StatusGh(PENDING_GH, [gh_run(status="in_progress", conclusion=None)])
    statuses, _, watched, finishers = resume_world(monkeypatch, run)
    assert fci.cmd_pr(run) == 0
    assert ("dispatched",) not in statuses and watched and watched[0][:4] == ["gh", "run", "watch", "47"]
    assert finishers == [(HEAD, CREATED, 7, "dev", finishers[0][4])]           # this command may be stopped too


def test_a_finished_run_is_taken_even_when_a_new_run_would_go_to_the_pc(monkeypatch):
    run = StatusGh(PENDING_GH, [gh_run()])
    statuses, logged, *_ = resume_world(monkeypatch, run)
    monkeypatch.setattr(fci, "is_public", lambda r: False)
    monkeypatch.setattr(fci, "current_budget", lambda r: fci.budget(1990, DAY))     # 10 minutes left: a new run would go to the PC
    assert fci.cmd_pr(run) == 0 and logged[-1]["place"] == "github" and statuses[-1][0] == "success"


@pytest.mark.parametrize("combined, runs", [
    (SUCCESS, [gh_run()]),                                       # already posted: the owner asks for a new run
    (PENDING_PC, [gh_run()]),                                    # the PC's run was stopped: an old GitHub run is not its result
    ({"statuses": []}, [gh_run()]),                              # no status at all
    (PENDING_GH, [gh_run(sha="other")]),                         # the run is on another commit
    (PENDING_GH, [gh_run(event="push")]),                        # not the CI's own dispatch
    (PENDING_GH, [gh_run(conclusion="cancelled")]),              # cancelled by hand: its "failure" is not the commit's result
    (PENDING_GH, [gh_run(conclusion="timed_out")]),
    (None, [gh_run()]),                                          # the status cannot be read: a fresh run is the safe side
])
def test_anything_else_starts_a_new_run(monkeypatch, combined, runs):
    statuses, *_ = resume_world(monkeypatch, run := StatusGh(combined, runs))
    assert fci.cmd_pr(run) == 0 and ("dispatched",) in statuses


def test_local_and_pc_never_read_the_status_nor_the_runs(monkeypatch):
    for where, forced in (("local", False), ("cloud", True)):
        statuses, logged, *_ = resume_world(monkeypatch, run := StatusGh(PENDING_GH, [gh_run()]), where)
        assert fci.cmd_pr(run, force_pc=forced) == 0 and logged[-1]["place"] == "pc"
        assert not [c for c in run.calls if c[:3] == ("gh", "run", "list") or "/status" in " ".join(c)]


# ---- watch: a result only for a run GitHub says is completed

def test_a_watch_that_stops_early_is_not_a_failure_the_run_is_watched_again(monkeypatch):
    """`gh run watch` ended 20 minutes into a run that then passed (a network drop): the run was read as failed and a red status posted
    on a green commit."""
    resume_world(monkeypatch, None)
    run = StatusGh(PENDING_GH, [], [view("in_progress", None), SystemExit("HTTP 502"), view()])
    watched = []
    monkeypatch.setattr(fci.subprocess, "run", lambda cmd, **k: watched.append(cmd))
    assert fci.watch(run, gh_run(status="in_progress", conclusion=None)) == ("passed", "https://run/47", 25)
    assert len(watched) == 3                                     # watched again after the early stop and after the failed read


def test_a_run_that_never_ends_is_unfinished_and_nothing_is_posted(monkeypatch):
    _, logged, *_ = resume_world(monkeypatch, None)
    ticks = iter(range(0, 10**9, 3600))
    run = StatusGh(PENDING_GH, [], [view("in_progress", None)])
    assert fci.watch(run, gh_run(status="in_progress", conclusion=None), hours=2, clock=lambda: next(ticks))[0] == "unfinished"
    assert "has not ended" in logged[-1]["error"]
    with pytest.raises(SystemExit, match="stays pending"):
        fci.finish_pr(run, {"number": 7, "headRefOid": HEAD}, "pr-ci", "github", "why", "unfinished", "https://run/47", 120)


def test_a_failed_read_of_the_runs_is_asked_again(monkeypatch):
    resume_world(monkeypatch, None)
    answers = iter([SystemExit("HTTP 502"), [gh_run(status="queued", conclusion=None)]])

    def runs():
        a = next(answers)
        if isinstance(a, BaseException):
            raise a
        return a
    assert fci.find_run(StatusGh(PENDING_GH, runs), HEAD, CREATED)["databaseId"] == 47


# ---- the pending status: posted before a run, or no run

def test_a_status_github_refuses_is_logged_shown_and_stops_with_what_to_do(monkeypatch, capsys):
    logged = []
    monkeypatch.setattr(fci, "log", logged.append)

    class Refuses(FakeGh):
        def write(self, *cmd):
            raise SystemExit("HTTP 403: Resource not accessible")
    assert fci.set_status(Refuses(True), HEAD, "success", "passed") == "HTTP 403: Resource not accessible"
    assert logged[-1]["error"].startswith("HTTP 403") and "could not post saani/ci=success" in capsys.readouterr().err

    statuses, logged, *_ = resume_world(monkeypatch, run := StatusGh(PENDING_GH, [gh_run()]))
    monkeypatch.setattr(fci, "set_status", lambda *a, **k: "HTTP 403")
    with pytest.raises(SystemExit) as e:
        fci.cmd_pr(run)
    assert "could not be posted: HTTP 403" in str(e.value) and "without a new run" in str(e.value)
    assert logged[-1]["status_error"] == "HTTP 403"


@pytest.mark.parametrize("where", ["github", "pc"])
def test_a_pending_status_github_refuses_stops_ci_pr_before_any_run(monkeypatch, where):
    statuses, *_ = resume_world(monkeypatch, run := StatusGh({"statuses": []}, []), "cloud" if where == "github" else "local")
    ran = []
    monkeypatch.setattr(fci, "on_pc", lambda sha: ran.append("pc") or ("passed", 4))
    monkeypatch.setattr(fci, "on_github", lambda *a: ran.append("github") or ("passed", None, 25))
    monkeypatch.setattr(fci, "set_status", lambda *a, **k: "HTTP 403" if a[2] == "pending" else None)
    with pytest.raises(SystemExit, match="no run was started"):
        fci.cmd_pr(run)
    assert ran == []


# ---- the finisher

def finish_world(monkeypatch, combined, views=None, runs=None, **kw):
    run = StatusGh(combined, [gh_run(status="in_progress", conclusion=None)] if runs is None else runs, views)
    statuses, logged, watched, _ = resume_world(monkeypatch, run)
    return fci.cmd_finish(run, HEAD, CREATED, 7, "dev", "public repository", grace=0, **kw), statuses, logged, watched


def test_the_finisher_posts_the_result_when_ci_pr_ended_before_the_run(monkeypatch):
    code, statuses, logged, watched = finish_world(monkeypatch, PENDING_GH)
    assert code == 0 and watched and statuses == [("success", statuses[0][1], "https://run/47")]
    assert logged[-1]["by"] == "ci finish"


def test_the_finisher_does_nothing_when_ci_pr_posted_the_result(monkeypatch):
    for combined in (SUCCESS, PENDING_PC):                     # posted, or `ci pr` went on to the PC after a refusal
        code, statuses, logged, _ = finish_world(monkeypatch, combined)
        assert code == 0 and statuses == [] and logged == []


def test_the_finisher_marks_a_refused_run_so_the_next_ci_pr_takes_it(monkeypatch):
    fci.cfg().ci_jobs = {"ci": {"minutes": 20, "heavy": True, "what": "the pull request CI"}}       # no `pr-ci` job
    code, statuses, logged, _ = finish_world(monkeypatch, PENDING_GH, runs=[])
    assert code == 1 and statuses[-1][0] == "failure" and "saani ci pr" in statuses[-1][1]
    assert logged[-1]["result"] == "refused" and logged[-1]["job"] == "ci"


def test_the_finisher_asks_an_unreadable_status_again_and_logs_when_it_gives_up(monkeypatch):
    answers = iter([None, PENDING_GH])
    code, statuses, *_ = finish_world(monkeypatch, lambda: next(answers))
    assert code == 0 and statuses[-1][0] == "success"
    code, statuses, logged, _ = finish_world(monkeypatch, None, tries=3)
    assert code == 2 and statuses == [] and "could not be read" in logged[-1]["error"]


def test_a_gh_error_the_finisher_cannot_get_past_is_logged_not_lost(monkeypatch):
    monkeypatch.setattr(fci, "find_run", lambda *a, **k: (_ for _ in ()).throw(SystemExit("gh: not logged in")))
    code, statuses, logged, _ = finish_world(monkeypatch, PENDING_GH)
    assert code == 2 and statuses == [] and logged[-1]["error"] == "gh: not logged in" and logged[-1]["by"] == "ci finish"


def test_ci_pr_starts_the_finisher_right_after_its_dispatch(monkeypatch):
    started = []
    monkeypatch.setattr(fci, "find_run", lambda *a, **k: None)
    monkeypatch.setattr(fci, "start_finisher", lambda *a: started.append(a))
    run = FakeGh(True)
    assert fci.on_github(run, HEAD, "dev", 7, "public repository")[0] == "refused"
    assert started and started[0][0] == HEAD and started[0][2:] == (7, "dev", "public repository")
    dispatch = next(i for i, c in enumerate(run.calls) if c[:3] == ("gh", "workflow", "run"))
    assert dispatch == len(run.calls) - 1                      # nothing asked of GitHub between the dispatch and the finisher


class Popen:
    def __init__(self, refuse_breakaway=False):
        self.calls, self.refuse = [], refuse_breakaway

    def __call__(self, argv, **kw):
        if self.refuse and kw.get("creationflags", 0) & 0x01000000:
            raise OSError("access denied")
        self.calls.append((argv, kw))
        return type("P", (), {"pid": 4242})()


def test_the_finisher_goes_through_a_launcher_that_exits_so_a_kill_of_ci_pr_does_not_reach_it(monkeypatch):
    popen = Popen()
    assert fci.start_finisher(HEAD, CREATED, 7, "dev", "why", popen) == 4242
    argv, _ = popen.calls[0]
    assert argv[3:6] == ["ci", "finish", HEAD] and argv[-1] == "--launch" and argv[argv.index("--pr") + 1] == "7"
    assert fci.launch_finisher(HEAD, CREATED, 7, "dev", "why", popen) == 0     # the launcher starts the finisher itself and returns
    assert "--launch" not in popen.calls[1][0] and popen.calls[1][0][3:6] == ["ci", "finish", HEAD]
    assert popen.calls[1][1]["stdout"].name.endswith("saani-ci-finish.log")


def test_detached_has_no_window_its_own_group_and_leaves_the_job_when_it_may(tmp_path):
    popen = Popen()
    fci.detach(["x"], tmp_path / "f.log", popen, windows=True)
    flags = popen.calls[0][1]["creationflags"]
    assert flags & 0x08000000 and flags & 0x00000200 and flags & 0x01000000           # no window, new group, breakaway
    popen = Popen(refuse_breakaway=True)
    fci.detach(["x"], tmp_path / "f.log", popen, windows=True)
    assert popen.calls and not popen.calls[0][1]["creationflags"] & 0x01000000         # the job allows no breakaway: inside it
    popen = Popen()
    fci.detach(["x"], tmp_path / "f.log", popen, windows=False)
    assert popen.calls[0][1]["start_new_session"] is True


def test_a_finisher_that_cannot_start_is_said_not_fatal(monkeypatch, capsys):
    def broken(*a, **k):
        raise OSError("no")
    assert fci.start_finisher(HEAD, CREATED, 7, "dev", "why", broken) is None
    assert "could not start the finisher" in capsys.readouterr().out


def test_the_minutes_come_from_the_runs_own_times():
    assert fci.run_minutes(CREATED, ENDED) == 25
    assert fci.run_minutes(None, ENDED) is None and fci.run_minutes("x", "y") is None


def test_finish_is_refused_without_its_arguments():
    import argparse
    args = argparse.Namespace(what="finish", job="not-a-sha", since=None, pr=None, head=None, why=None, launch=False, dry_run=False)
    with pytest.raises(SystemExit, match="finish needs"):
        fci.run_command(args)


# ---- the second review: errors that do not clear, cancelled runs, the launcher

ORIGINAL_ON_GITHUB = fci.on_github

def test_reads_that_keep_failing_stop_the_watch_with_ghs_error_not_after_six_hours(monkeypatch):
    _, logged, *_ = resume_world(monkeypatch, None)
    run = StatusGh(PENDING_GH, [], [SystemExit("HTTP 404: Not Found")])
    with pytest.raises(SystemExit, match="could not be read 10 times in a row: HTTP 404") as e:
        fci.watch(run, gh_run(status="in_progress", conclusion=None))
    assert "stays pending" in str(e.value) and "HTTP 404" in logged[-1]["error"]


def test_runs_that_cannot_be_listed_are_not_a_refusal(monkeypatch):
    resume_world(monkeypatch, None)

    def runs():
        raise SystemExit("HTTP 502")
    with pytest.raises(SystemExit, match="could not be read: HTTP 502"):
        fci.find_run(StatusGh(PENDING_GH, runs), HEAD, CREATED, tries=3)
    assert fci.find_run(StatusGh(PENDING_GH, []), HEAD, CREATED, tries=3) is None          # listed, and not there: refused


def test_ci_pr_stops_instead_of_moving_to_the_pc_when_the_runs_cannot_be_listed(monkeypatch):
    statuses, *_ = resume_world(monkeypatch, run := StatusGh({"statuses": []}, []))
    ran = []
    monkeypatch.setattr(fci, "on_pc", lambda sha: ran.append("pc") or ("passed", 4))
    monkeypatch.setattr(fci, "on_github", ORIGINAL_ON_GITHUB)  # the real one: dispatch, finisher, find_run
    monkeypatch.setattr(fci, "find_run", lambda *a, **k: (_ for _ in ()).throw(SystemExit("the runs of ci.yml could not be read")))
    with pytest.raises(SystemExit, match="could not be read"):
        fci.cmd_pr(run)
    assert ran == [] and statuses[-1][0] == "pending"           # left for the finisher, or the next ci pr


def test_a_run_cancelled_while_watched_is_a_failure_that_says_so(monkeypatch):
    statuses, *_ = resume_world(monkeypatch, None)
    run = StatusGh(PENDING_GH, [], [view(conclusion="cancelled")])
    assert fci.watch(run, gh_run(status="in_progress", conclusion=None))[0] == "cancelled"
    assert fci.finish_pr(run, {"number": 7, "headRefOid": HEAD}, "pr-ci", "github", "why", "cancelled", "https://run/47", 9) == 1
    assert statuses[-1][0] == "failure" and "cancelled or timed out" in statuses[-1][1] and "saani ci pr" in statuses[-1][1]


def test_a_launcher_that_cannot_start_the_finisher_logs_it(monkeypatch):
    _, logged, *_ = resume_world(monkeypatch, None)

    def broken(*a, **k):
        raise OSError("access denied")
    assert fci.launch_finisher(HEAD, CREATED, 7, "dev", "why", broken) == 1
    assert "could not start the finisher" in logged[-1]["error"] and logged[-1]["by"] == "ci finish"


def test_the_finisher_logs_a_run_that_never_ends_and_posts_nothing(monkeypatch):
    monkeypatch.setattr(fci, "watch", lambda *a, **k: ("unfinished", "https://run/47", 360))
    code, statuses, logged, _ = finish_world(monkeypatch, PENDING_GH)
    assert code == 2 and statuses == [] and logged[-1]["result"] == "unfinished"


def test_a_resumed_run_that_never_ends_leaves_the_status_pending(monkeypatch):
    statuses, logged, *_ = resume_world(monkeypatch, run := StatusGh(PENDING_GH, [gh_run(status="in_progress", conclusion=None)]))
    monkeypatch.setattr(fci, "watch", lambda *a, **k: ("unfinished", "https://run/47", 360))
    with pytest.raises(SystemExit, match="stays pending"):
        fci.cmd_pr(run)
    assert statuses == [] and logged[-1]["result"] == "unfinished"


def test_the_pc_runs_the_setup_commands_in_its_worktree_before_the_checks(monkeypatch, tmp_path):
    monkeypatch.setattr(fci.cfg(), "setup", [["npm", "ci"]])
    result, calls, folder = pc_run(monkeypatch, tmp_path)
    assert result == "passed"
    runs = [c for c in calls if c[0] == "run"]
    assert runs[0] == ("run", "ci", folder) and runs[1] == ("run", "scripts/check_repo.py", folder)


def test_a_failed_setup_on_the_pc_fails_the_run_without_checks_and_removes_the_worktree(monkeypatch, tmp_path):
    monkeypatch.setattr(fci.cfg(), "setup", [["npm", "ci"]])
    result, calls, folder = pc_run(monkeypatch, tmp_path, check_code=1)            # the fake answers 1 to every run: the setup fails
    assert result == "failed"
    assert [c for c in calls if c[0] == "run"] == [("run", "ci", folder)] and not [c for c in calls if c[0] == "queue"]
    assert calls[-1] == ("git", "worktree", "remove", "--force", str(folder))
