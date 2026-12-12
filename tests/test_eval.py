"""saani/eval.py and saani/runner.py: the eval's pick, its replay with a fake runner (no model is ever called here), the hidden tests, the
budget stop, the report, the clean, the guard's refusal, and the runner's argv that an away run shares."""
import argparse
import datetime
import json
import pathlib
import subprocess
import sys
import uuid

import pytest

from saani import auto, config, core, cost, guard, runner
from saani import eval as ev
from guard_helpers import sh

BODY = """## At a glance
| Field | Value |
|---|---|
| Size | S |

## Result
The cart shows its total.

## Acceptance criteria
- [ ] the total is the sum of the lines
- [x] a test proves it

## Way
1. Sum.
"""


# ---------------------------------------------------------------- pure functions

def test_test_files_are_told_by_their_path():
    for p in ("tests/test_cart.py", "src/test/CartTest.java", "web/__tests__/cart.js", "cart.test.ts", "cart.spec.js", "pkg/cart_test.go",
              "test_cart.py", "spec/cart_spec.rb"):
        assert ev.is_test_path(p), p
    for p in ("src/cart.py", "docs/testing.md", "attestation.py", "latest/cart.py"):
        assert not ev.is_test_path(p), p


def test_the_result_and_the_acceptance_criteria_are_read_from_the_body():
    assert ev.has_result(BODY) and not ev.has_result("## Context\nx")
    assert ev.criteria_of(BODY) == ["- [ ] the total is the sum of the lines", "- [x] a test proves it"]
    assert ev.criteria_of("## Acceptance criteria\nnone yet\n## Way\n- [ ] not a criterion") == []


def log_chunk(sha, parents, date, message, files):
    return f"\x1e{sha}\x1f{parents}\x1f{date}\x1f{message}\x1d\n\n" + "".join(f"{a}\t{d}\t{p}\n" for p, (a, d) in files.items())


def test_a_landing_is_its_refs_commits_based_on_the_parent_of_the_first():
    text = (log_chunk("a1", "b0", "2026-12-01T10:00:00+01:00", "Cart total\n\nrefs #12\n", {"app.py": (3, 1), "tests/test_cart.py": (10, 0)})
            + log_chunk("c2", "a1", "2026-12-01T11:00:00+01:00", "Other\n\nrefs #13\n", {"docs/x.md": (1, 0)})
            + log_chunk("d3", "c2", "2026-12-02T09:00:00+01:00", "Fixes\n\nrefs #12\n", {"tests/test_cart.py": (2, 2), "img.png": ("-", "-")})
            + log_chunk("e4", "d3", "2026-12-02T10:00:00+01:00", "Generated files rebuilt (refs #12)", {"docs/SPEC.md": (5, 5)}))
    got = ev.landings(ev.parse_log(text))
    assert got[12] == {"commits": ["a1", "d3"], "base": "b0", "landed": "d3", "landed_at": "2026-12-02T09:00:00+01:00",
                       "tests": ["tests/test_cart.py"], "lines": 18}
    assert got[13]["tests"] == [] and got[13]["base"] == "a1"


def test_the_set_takes_closed_issues_with_a_result_criteria_and_tests_the_most_recent_first():
    def land(day, tests=("tests/t.py",)):
        return {"commits": ["x"], "base": "b", "landed": "x", "landed_at": f"2026-12-{day:02d}T10:00:00Z", "tests": list(tests), "lines": 1}
    found = {1: land(1), 2: land(5), 3: land(3), 4: land(4, tests=()), 5: land(6), 6: land(7)}
    closed = {n: {"title": f"t{n}", "body": BODY} for n in (1, 2, 3, 4, 6)}
    closed[6] = {"title": "no criteria", "body": "## Result\nx\n"}
    assert ev.choose(found, closed, 10) == [2, 3, 1]                   # 4: no tests; 5: not closed; 6: no criteria
    assert ev.choose(found, closed, 2) == [2, 3]
    assert ev.choose(found, closed, 10, since=datetime.date(2026, 12, 3)) == [2, 3]


def test_the_brief_is_the_body_as_it_was_at_landing_and_says_where_it_came_from():
    nodes = [{"editedAt": "2026-12-05T10:00:00Z", "diff": "after"}, {"editedAt": "2026-12-01T10:00:00Z", "diff": "first"},
             {"editedAt": "2026-12-02T10:00:00Z", "diff": "at landing"}]
    landed = "2026-12-03T10:00:00+00:00"
    assert ev.body_at(nodes, "now", landed, "2026-12-05T10:00:00Z") == ("at landing", "edit history (the version of 2026-12-02T10:00:00Z)")
    assert ev.body_at(nodes, "now", landed, None) == ("now", "current (never edited)")
    assert ev.body_at(nodes, "now", landed, "2026-12-02T10:00:00Z") == ("now", "current (not edited after landing)")
    assert ev.body_at(None, "now", landed, "2026-12-05T10:00:00Z") == ("now", "current (edit history unreadable)")
    assert ev.body_at([{"editedAt": "2026-12-04T10:00:00Z", "diff": "late"}], "now", landed, "2026-12-04T10:00:00Z")[1].startswith(
        "current (no version before landing")


def test_the_reviewer_s_verdict_is_its_last_criteria_line():
    assert ev.verdict("x\nCriteria: 2 met, 1 not met, 0 uncertain\n...\n**Criteria: 3 met, 0 not met, 1 uncertain**") == {
        "met": 3, "not met": 0, "uncertain": 1}
    assert ev.verdict("no acceptance criteria\nCriteria: none") == {}
    assert ev.verdict("nothing") is None


def test_the_budget_stops_the_run_before_an_issue_once_spent_or_unknown():
    assert ev.budget_stop(4.99, 5, None) is None
    assert ev.budget_stop(5.0, 5, None) == "the budget is spent ($5.00 of $5.00)"
    assert "cannot be kept" in ev.budget_stop(0, 5, "no transcript")
    assert ev.model_priced("haiku") and ev.model_priced("claude-opus-5-5") and not ev.model_priced("claude-unknown-1")
    assert ev.numstat_lines("3\t1\ta.py\n-\t-\timg.png\n") == 4


# ---------------------------------------------------------------- the runner: one argv for away and eval

def test_the_runner_builds_the_claude_argv_and_away_keeps_its_own_byte_for_byte():
    assert runner.claude_argv("hi") == ["claude", "-p", "hi", "--permission-mode", "auto", "--permission-prompts", "none"]
    assert runner.claude_argv("hi", claude="/bin/claude", model="haiku", effort="low", autocompact="400000") == [
        "/bin/claude", "-p", "hi", "--model", "haiku", "--effort", "low", "--autocompact", "400000",
        "--permission-mode", "auto", "--permission-prompts", "none"]
    assert auto.away_command("r1", "/w/auto-r1", [3, 4], True, claude="c", keep_on=True, model="opus", effort="high", autocompact="auto") == [
        "c", "-p", "/saani:auto run r1 --folder /w/auto-r1 --deploy --keep-on 3 4", "--model", "opus", "--effort", "high",
        "--autocompact", "auto", "--permission-mode", "auto", "--permission-prompts", "none"]
    assert auto.away_command("r1", "/f") == ["claude", "-p", "/saani:auto run r1 --folder /f", "--permission-mode", "auto",
                                             "--permission-prompts", "none"]


def test_the_runner_gives_the_brief_on_stdin_writes_the_output_and_stops_at_the_time_limit(tmp_path):
    out = tmp_path / "o" / "out.txt"
    code, late = runner.run([sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"], tmp_path, None, "brief", out, 60)
    assert (code, late) == (0, False) and out.read_text().strip() == "BRIEF"
    code, late = runner.run([sys.executable, "-c", "import time; time.sleep(60)"], tmp_path, None, "", tmp_path / "late.txt", 1)
    assert late is True


# ---------------------------------------------------------------- pick, run, report and clean on a real repository (fake runner)

def commit(root, message, files=(), delete=()):
    for path, text in dict(files).items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
        subprocess.run(["git", "add", path], cwd=root, check=True, capture_output=True)
    for path in delete:
        subprocess.run(["git", "rm", "-q", path], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=root, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def landed(repo_copy, git, tmp_path, monkeypatch):
    """The project's history: #12 landed in two commits (its test file added, then changed, and an old test deleted), #13 with no
    test, and Claude Code's config in a folder of the test's own. A transcript folder is named by a short stand-in for Claude Code's slug
    (the test's temporary paths would pass Windows' 260 characters); the eval and the fake sessions both ask cost.slug."""
    import hashlib
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setattr(cost, "slug", lambda p: "s" + hashlib.sha1(str(p).lower().encode()).hexdigest()[:10])
    base = commit(repo_copy, "Old test", {"tests/test_old.py": "def test_old(): pass\n"})
    commit(repo_copy, "Cart total\n\nrefs #12", {"app.py": "print('total')\n", "tests/test_cart.py": "original v1\n"})
    commit(repo_copy, "Other\n\nrefs #13", {"docs/x.md": "x\n"})
    last = commit(repo_copy, "Cart total, the review's fixes\n\nrefs #12", {"tests/test_cart.py": "original v2\n"}, delete=["tests/test_old.py"])
    closed = {12: {"title": "Cart total", "body": BODY, "rounds": 2}, 13: {"title": "Other", "body": BODY, "rounds": 1}}
    data = ev.make_set(5, ref="dev", closed_fn=lambda: closed, edits_fn=lambda n: ([], None),
                       costs_fn=lambda numbers, since: {12: {"cost": 2.5, "unpriced": False, "messages": 9}})
    return {"root": repo_copy, "base": base, "last": last, "data": data}


def test_pick_records_the_base_the_test_files_and_the_original_cost_and_rounds(landed):
    [item] = landed["data"]["issues"]
    assert item["number"] == 12 and item["base"] == landed["base"] and item["landed"] == landed["last"]
    assert item["tests"] == [{"path": "tests/test_cart.py", "deleted": False}, {"path": "tests/test_old.py", "deleted": True}]
    assert item["original"] == {"cost": 2.5, "unpriced": False, "messages": 9, "review_rounds": 2, "lines": 6}
    assert item["body"] == BODY and item["body_source"] == "current (never edited)"


def transcript(cwd, model, tokens=1_000_000):
    """A session's transcript as Claude Code writes it, in the folder of `cwd`: one assistant message of `tokens` input tokens."""
    folder = cost.claude_dir() / "projects" / cost.slug(pathlib.Path(cwd))
    folder.mkdir(parents=True, exist_ok=True)
    line = {"type": "assistant", "timestamp": "2026-12-12T10:00:00Z",
            "message": {"id": uuid.uuid4().hex, "model": model, "usage": {"input_tokens": tokens, "output_tokens": 0}}}
    (folder / f"{uuid.uuid4()}.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")


def fake_runner(verdicts=("Criteria: 2 met, 0 not met, 0 uncertain",), spend=True, calls=None):
    """The coder writes the change and its own test file and commits; the reviewer hands back the next verdict. No model is called."""
    verdicts = list(verdicts)
    calls = calls if calls is not None else []

    def call(argv, cwd, env, brief, out, timeout):
        model = argv[argv.index("--model") + 1]
        calls.append((model, brief, env))
        out.parent.mkdir(parents=True, exist_ok=True)
        if model == ev.REVIEWER_MODEL:
            out.write_text("findings: the total is wrong\n" + (verdicts.pop(0) if len(verdicts) > 1 else verdicts[0]), encoding="utf-8")
        else:
            n = len([c for c in calls if c[0] != ev.REVIEWER_MODEL])
            commit(pathlib.Path(cwd), f"candidate {n}", {"app.py": f"print('candidate {n}')\n", "tests/test_cart.py": "the candidate's own\n"})
            out.write_text("done", encoding="utf-8")
        if spend:
            transcript(cwd, "claude-opus-5-5" if model == ev.REVIEWER_MODEL else "claude-sonnet-5-5")
        return 0, False
    return call


def run(landed, issues=None, budget=50, **kw):
    data = dict(landed["data"], issues=issues or landed["data"]["issues"])
    seen = []

    def tests(wt, log):
        cart, old = pathlib.Path(wt) / "tests" / "test_cart.py", pathlib.Path(wt) / "tests" / "test_old.py"
        seen.append((cart.read_text(encoding="utf-8"), old.exists()))
        return 0
    kw.setdefault("call", fake_runner())
    result = ev.run_set("build/set.json", data, "sonnet", budget, run_id=kw.pop("run_id", "t1"), tests=tests,
                        which=lambda name: "claude", say=lambda s: None, **kw)
    return result, seen


def test_a_replay_applies_the_original_test_files_after_the_candidate_s_change(landed):
    calls = []
    result, seen = run(landed, call=fake_runner(calls=calls))
    [got] = result["issues"]
    assert seen == [("original v2\n", False)]                     # the landing's version, not the candidate's; its deletion too
    assert got["hidden_tests"] == "pass" and got["criteria"] == {"met": 2, "not met": 0, "uncertain": 0} and got["rounds"] == 1
    assert got["cost"]["coder"] == 2.0 and got["cost"]["reviewer"] == 4.0 and got["cost"]["total"] == 6.0
    assert got["lines"] == 3 and got["uncommitted"] == 0 and got["original"]["cost"] == 2.5 and result["finished"] is True
    assert [c[0] for c in calls] == ["sonnet", "opus"]           # the candidate codes, the fixed reviewer judges
    assert "Issue #12 as it was when it landed" in calls[0][1] and "the sum of the lines" in calls[0][1]
    assert "gh is signed out" in calls[0][1] and f"diff {landed['base']}...HEAD" in calls[1][1]
    wt_shown = pathlib.Path(got["worktree"]).as_posix()                # forward slashes, as the agents' rules ask
    assert f"saani test --worktree {wt_shown} --kind landing -- python -c pass" in calls[0][1] and f"git -C {wt_shown} diff" in calls[1][1]
    env = calls[0][2]
    assert "GH_TOKEN" not in env and env["GH_CONFIG_DIR"].endswith(ev.NO_GH) and env["GIT_CONFIG_KEY_0"] == "remote.origin.pushurl"
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env[auto.WAIT_VAR] == "0"
    wt = pathlib.Path(got["worktree"])
    assert wt.parent.parent == ev.eval_dir() and got["branch"] == "eval/t1/12"
    saved = json.loads((landed["root"] / "build" / "saani-eval-t1.json").read_text(encoding="utf-8"))
    assert saved["issues"][0]["hidden_tests"] == "pass" and (landed["root"] / "build" / "saani-eval-t1.md").is_file()


def test_an_unmet_criterion_goes_back_to_the_coder_with_the_findings(landed):
    calls = []
    result, _ = run(landed, call=fake_runner(verdicts=["Criteria: 1 met, 1 not met, 0 uncertain", "Criteria: 2 met, 0 not met, 0 uncertain"],
                                             calls=calls))
    assert result["issues"][0]["rounds"] == 2 and [c[0] for c in calls] == ["sonnet", "opus", "sonnet", "opus"]
    assert "The reviewer's findings" in calls[2][1] and "the total is wrong" in calls[2][1]
    result, _ = run(landed, run_id="t2", max_rounds=1, call=fake_runner(verdicts=["Criteria: 1 met, 1 not met, 0 uncertain"]))
    assert result["issues"][0]["rounds"] == 1 and result["issues"][0]["criteria"]["not met"] == 1


def test_the_run_stops_before_an_issue_once_the_budget_is_spent(landed):
    item = landed["data"]["issues"][0]
    result, _ = run(landed, issues=[item, dict(item, number=15)], budget=5)
    assert [i["number"] for i in result["issues"]] == [12] and result["finished"] is False
    assert result["stopped"] == {"before": 15, "reason": "the budget is spent ($6.00 of $5.00)"} and result["spent"] == 6.0
    assert "before #15: the budget is spent" in ev.render(result)


def test_a_cost_that_cannot_be_read_stops_the_run_too(landed):
    item = landed["data"]["issues"][0]
    result, _ = run(landed, issues=[item, dict(item, number=15)], call=fake_runner(spend=False))
    assert result["stopped"]["before"] == 15 and "no transcript of a session of #12" in result["stopped"]["reason"]


def test_a_session_that_cannot_start_is_an_error_of_its_issue_and_the_run_goes_on(landed):
    item = landed["data"]["issues"][0]

    def broken(*a, **k):
        raise OSError("no such program")
    result, _ = run(landed, issues=[item, dict(item, number=15)], call=broken)
    assert [i.get("error") for i in result["issues"]] == ["the coder could not start (no such program)"] * 2
    assert result["finished"] is True and "error: the coder could not start" in ev.render(result)


def test_a_run_refuses_a_model_without_a_price_and_no_budget(landed):
    with pytest.raises(SystemExit, match="no price"):
        ev.run_set("s", landed["data"], "claude-unknown-1", 5, which=lambda n: "claude", say=lambda s: None)
    with pytest.raises(SystemExit, match="--budget"):
        ev.run_set("s", landed["data"], "haiku", 0, which=lambda n: "claude", say=lambda s: None)


def test_the_report_has_each_issue_and_the_totals_beside_the_original(landed, capsys):
    result, _ = run(landed)
    text = ev.render(result)
    assert "| #12 Cart total | pass | 2 / 0 / 0 | 1 | $6.00 |" in text and "| $2.50 | 2 | 6 | current (never edited) |" in text
    assert "| Hidden tests passing | 1 of 1 |" in text and "| Review rounds per issue | 1.0 | 2.0 |" in text
    assert "| Reviewer (fixed) | opus" in text and "finished the set" in text
    assert ev.cmd_report(argparse.Namespace(id="t1", json=True)) == 0
    assert json.loads(capsys.readouterr().out)["issues"][0]["number"] == 12


def test_the_auto_machinery_never_sees_an_eval_worktree_and_clean_removes_it(landed):
    result, _ = run(landed)
    wt = pathlib.Path(result["issues"][0]["worktree"])
    c = config.current()
    assert wt.is_dir() and not core.in_wt_dir(wt)                                     # status, pick's running issues, the map's tasks
    assert not c.worker_branch.match("eval/t1/12") and auto.started_issues([], ["eval/t1/12"]) == (set(), set())
    assert ev.cmd_clean(argparse.Namespace(id="t1", dry_run=False)) == 0
    assert not wt.exists() and all(not core.same_path(p, wt) for p, _ in core.worktrees())
    assert core.git("branch", "--list", "eval/*") == ""


def test_the_kpis_cost_leaves_the_eval_sessions_out(tmp_path):
    """`saani kpis` reads the transcript folders of the main checkout and of the worktrees folder: an eval worktree's is neither."""
    main, wt = pathlib.PureWindowsPath("C:/w/webshop"), pathlib.PureWindowsPath("C:/w/webshop-wt")
    names = {cost.slug(p) for p in (main, wt / "12-cart", pathlib.PureWindowsPath("C:/w/webshop-eval/2026-12-12_1530/12"))}
    for name in names:
        (tmp_path / name).mkdir()
    assert {f.name for f in cost.project_folders(tmp_path, main, wt)} == {cost.slug(main), cost.slug(wt / "12-cart")}


def test_the_eval_folder_is_never_inside_the_worktrees_folder(cfg):
    config.use(config.Config(repo="acme/webshop", root=cfg.root, worktree_folder=".."))
    with pytest.raises(SystemExit, match="hold one another"):
        ev.eval_dir()


def test_an_auto_run_is_refused_every_eval_command_without_a_guard_change(ctx):
    assert not any(key[0] == "eval" for key in guard.SAANI_SPEC)
    for command in ("saani eval run --set build/s.json --coder-model haiku --budget 50", "saani eval pick --count 30",
                    "saani eval clean", "saani eval report --id x"):
        decision, reason, code, _ = sh(ctx, command)
        assert (decision, code) == ("deny", "saani command"), (command, reason)
