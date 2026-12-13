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
                       "tests": {"tests/test_cart.py": "d3"}, "lines": 18}
    assert got[13]["tests"] == {} and got[13]["base"] == "a1"


def test_a_release_s_version_bump_is_no_issue_s_own_commit():
    """A bump names every issue of its release: it never becomes an issue's landing, its base or the version of a test file."""
    text = (log_chunk("a1", "b0", "2026-12-01T10:00:00Z", "Cart total\n\nrefs #12\n", {"app.py": (3, 1), "tests/test_cart.py": (10, 0)})
            + log_chunk("c2", "a1", "2026-12-02T10:00:00Z", "Release 1.4.0: version bump (refs #12, refs #13)",
                        {"pyproject.toml": (1, 1), "README.md": (1, 1)})
            + log_chunk("d3", "c2", "2026-12-03T10:00:00Z", "Version and a test\n\nrefs #12", {"pyproject.toml": (1, 1), "tests/conf.py": (0, 0)})
            + log_chunk("e4", "d3", "2026-12-04T10:00:00Z", "Bump\n\nrefs #12, refs #13", {"pyproject.toml": (1, 1), "CHANGES.md": (1, 0)})
            + log_chunk("f5", "e4", "2026-12-05T10:00:00Z", "Other\n\nrefs #13", {"tests/test_cart.py": (1, 1)}))
    got = ev.landings(ev.parse_log(text), "pyproject.toml")
    assert got[12]["commits"] == ["a1", "d3"] and got[12]["tests"] == {"tests/conf.py": "d3", "tests/test_cart.py": "a1"}
    assert got[13] == {"commits": ["f5"], "base": "e4", "landed": "f5", "landed_at": "2026-12-05T10:00:00Z",
                       "tests": {"tests/test_cart.py": "f5"}, "lines": 2}   # e4 (the version line and one more line) is a bump too
    assert ev.landings(ev.parse_log(text))[12]["commits"] == ["a1", "d3", "e4"]  # no version_file: only the subject tells a bump
    for subject in ("Release 1.4.0: version bump", "release v2.0.0-rc1: Version bump (refs #1)", "Release 10.2: version bump"):
        assert ev.is_version_bump({"message": subject, "files": {"x.py": 40}}), subject
    assert not ev.is_version_bump({"message": "Release notes for 1.4.0", "files": {"docs/notes.md": 1}}, "pyproject.toml")


def test_the_set_takes_closed_issues_with_a_result_criteria_and_tests_the_most_recent_first():
    def land(day, tests=("tests/t.py",)):
        return {"commits": ["x"], "base": "b", "landed": "x", "landed_at": f"2026-12-{day:02d}T10:00:00Z", "tests": dict.fromkeys(tests, "x"),
                "lines": 1}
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


def test_an_eval_session_runs_with_no_mcp_server_the_user_s_settings_only_and_the_deny_rules(tmp_path):
    """The eval's argv (away's stays as it was, above): no MCP server, the project's settings not loaded, the deny rules, Claude Code's own
    cap at the budget left; never --bare (it would ignore a subscription's sign-in)."""
    settings = tmp_path / "coder-settings.json"
    assert ev.session_argv("claude", "sonnet", "high", settings, 12.345) == [
        "claude", "-p", ev.PROMPT, "--model", "sonnet", "--effort", "high", "--strict-mcp-config", "--setting-sources", "user",
        "--settings", str(settings), "--max-budget-usd", "12.35", "--permission-mode", "auto", "--permission-prompts", "none"]
    spent = ev.session_argv("c", "opus", "", settings, 0.0)
    assert spent[spent.index("--max-budget-usd") + 1] == "0.01"                  # never 0.00 (no cap at all)
    plain = ev.session_argv("c", "opus", "", settings)
    assert "--max-budget-usd" not in plain and "--bare" not in plain and "--mcp-config" not in plain
    coder, reviewer = ev.session_settings("coder")["permissions"]["deny"], ev.session_settings("reviewer")["permissions"]["deny"]
    for rule in ("WebFetch", "WebSearch", "Bash(gh *)", "Bash(git push*)", "Bash(git remote*)", "Bash(curl *)", "Bash(Invoke-WebRequest*)",
                 "Bash(saani land*)", "Bash(saani comment*)", "PowerShell(gh *)", "PowerShell(git push*)"):
        assert rule in coder and rule in reviewer, rule
    assert "Edit" not in coder and {"Edit", "Write", "Bash(git commit*)", "PowerShell(git commit*)"} <= set(reviewer)


def test_every_shell_deny_rule_has_its_twin_in_the_other_shell():
    fenced = [pathlib.PureWindowsPath("C:/w/webshop"), pathlib.PurePosixPath("/srv/claude/projects")]
    for role in ("coder", "reviewer"):
        deny = ev.session_settings(role, fenced)["permissions"]["deny"]
        bash = {r[5:-1] for r in deny if r.startswith("Bash(")}
        power = {r[11:-1] for r in deny if r.startswith("PowerShell(")}
        assert bash == power and bash, role
        assert {"git fetch*", "git pull*", "git clone*", "git * remote*", "ssh *", "scp *", "gh", "wget *", "curl.exe *",
                "saani land*", "saani eval*"} <= bash
        assert len(deny) == len(set(deny))


def test_a_session_is_kept_out_of_the_folders_that_hold_the_original_change():
    """Claude Code's rule syntax for an absolute path: `//` and the path with forward slashes, a Windows drive as `/c`."""
    assert ev.rule_path(pathlib.PureWindowsPath("C:/work/projects/webshop")) == "//c/work/projects/webshop"
    assert ev.rule_path("C:\\w\\webshop\\") == "//c/w/webshop" and ev.rule_path("/srv/work/webshop") == "//srv/work/webshop"
    assert ev.command_spellings("C:\\w\\webshop") == ["C:/w/webshop", "c:/w/webshop", "/c/w/webshop"]
    deny = ev.session_settings("coder", [pathlib.PureWindowsPath("C:/w/webshop")])["permissions"]["deny"]
    for rule in ("Read(//c/w/webshop/**)", "Edit(//c/w/webshop/**)", "Bash(git -C C:/w/webshop *)", "PowerShell(git -C c:/w/webshop/*)",
                 "Bash(git -C /c/w/webshop *)", 'Bash(git -C "C:/w/webshop"*)', "Bash(cd C:/w/webshop)", "PowerShell(cd /c/w/webshop *)"):
        assert rule in deny, rule
    # a folder is never denied as a bare prefix: the eval repositories beside it (webshop-eval) stay open to their own session
    assert not any(r.endswith("webshop*)") for r in deny if "webshop" in r and '"' not in r)
    assert not any(("Read(" in r or "Edit(" in r) and "webshop-eval" in r for r in deny)


def test_an_eval_session_s_environment_has_gh_signed_out_and_no_push_to_github(tmp_path):
    names = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GITHUB_PERSONAL_ACCESS_TOKEN")
    env = ev.session_env(tmp_path, {"PATH": "p", auto.WATCH_VAR: "w", **dict.fromkeys(names, "not-a-real-value")})
    assert not any(n in env for n in names) and env["PATH"] == "p" and auto.WATCH_VAR not in env and env[auto.WAIT_VAR] == "0"
    assert env["GH_CONFIG_DIR"] == str(tmp_path / ev.NO_GH) and env["GIT_TERMINAL_PROMPT"] == "0"
    nowhere = (tmp_path / ev.NO_PUSH).as_posix()
    pairs = [(env[f"GIT_CONFIG_KEY_{k}"], env[f"GIT_CONFIG_VALUE_{k}"]) for k in range(int(env["GIT_CONFIG_COUNT"]))]
    assert pairs == [("credential.helper", ""), ("remote.origin.pushurl", nowhere),
                     (f"url.{nowhere}.pushInsteadOf", "https://github.com/"), (f"url.{nowhere}.pushInsteadOf", "git@github.com:"),
                     (f"url.{nowhere}.pushInsteadOf", "ssh://")]


def test_the_hidden_tests_environment_leaves_origin_s_push_url_alone_and_still_refuses_github(tmp_path):
    env = ev.session_env(tmp_path, {"PATH": "p"}, tests=True)
    nowhere = (tmp_path / ev.NO_PUSH).as_posix()
    pairs = [(env[f"GIT_CONFIG_KEY_{k}"], env[f"GIT_CONFIG_VALUE_{k}"]) for k in range(int(env["GIT_CONFIG_COUNT"]))]
    assert ("remote.origin.pushurl", nowhere) not in pairs and ("credential.helper", "") in pairs
    assert [p for k, p in pairs if k.endswith(".pushInsteadOf")] == ["https://github.com/", "git@github.com:", "ssh://"]
    assert ev.session_env(tmp_path, {"PATH": "p"})["GIT_CONFIG_KEY_1"] == "remote.origin.pushurl"      # the sessions' stays


CONTROL = """FAILED tests/test_core.py::test_start_pushes
FAILED tests/test_core.py::test_land
E   SystemExit: cannot claim #7
E   SystemExit: cannot claim #8
"""


def test_the_verdict_is_read_against_the_control():
    # nothing but what the control fails: pass, whatever the exit code
    same = ev.hidden_verdict(1, CONTROL, CONTROL)
    assert same["verdict"] == "pass" and same["new"] == [] and len(same["control_failures"]) == 2
    assert ev.hidden_verdict(0, "", CONTROL)["verdict"] == "pass"
    # a new failing test that is a wrong value: fail
    wrong = ev.hidden_verdict(1, CONTROL + "FAILED tests/test_x.py::test_a\nE   assert 1 == 2\n", CONTROL)
    assert wrong["verdict"] == "fail (1 new)" and wrong["new"] == ["tests/test_x.py::test_a"]
    # new failures that are only a name the candidate lacks: inconclusive
    names = ev.hidden_verdict(1, CONTROL + "ERROR tests/test_native.py\nE   ImportError: cannot import name 'native'\n", CONTROL)
    assert names["verdict"] == "inconclusive" and names["new"] == ["tests/test_native.py"]
    mixed = ev.hidden_verdict(1, CONTROL + "ERROR tests/a.py\nE   ImportError: x\nFAILED tests/b.py::t\nE   assert 1 == 2\n", CONTROL)
    assert mixed["verdict"] == "fail (2 new)"
    assert ev.hidden_verdict(1, "no list at all", CONTROL)["verdict"] == "fail (output not readable)"


def test_a_retest_scores_the_replays_again_against_a_control_and_spends_nothing(landed):
    (landed["root"] / "build").mkdir(exist_ok=True)
    (landed["root"] / "build" / "set.json").write_text(json.dumps(landed["data"]), encoding="utf-8")
    result, _ = run(landed)
    first = result["issues"][0]["hidden_tests"]
    seen = []

    def tests(wt, log, env):
        seen.append((pathlib.Path(wt).name, env))
        failing = "FAILED tests/test_core.py::test_start\nE   SystemExit: x\n"
        log.write_text(failing + ("FAILED tests/test_new.py::t\nE   assert 1 == 2\n" if not pathlib.Path(wt).name.startswith("control") else ""))
        return 1
    got = ev.retest("t1", tests=tests, say=lambda s: None)
    [issue] = got["issues"]
    assert issue["hidden_tests"] == "fail (1 new)" and issue["hidden_tests_first"] == first and issue["hidden_new_failures"] == ["tests/test_new.py::t"]
    assert len(issue["control_failures"]) == 1 and [n.startswith("control") for n, _ in seen] == [True, False]
    assert all(("remote.origin.pushurl" not in env.values()) for _, env in seen)
    assert json.loads((landed["root"] / "build" / "saani-eval-t1.json").read_text(encoding="utf-8"))["retested"]
    assert "## Hidden tests against the control" in (landed["root"] / "build" / "saani-eval-t1.md").read_text(encoding="utf-8")
    # a repository that is gone is skipped and said
    assert core.force_remove_folder(pathlib.Path(issue["worktree"]))
    said = []
    ev.retest("t1", tests=tests, say=said.append)
    assert any("skipped" in s for s in said)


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
    first = commit(repo_copy, "Cart total\n\nrefs #12", {"app.py": "print('total')\n", "tests/test_cart.py": "original v1\n",
                                                          "tests/test_util.py": "util v1\n"})
    commit(repo_copy, "Other\n\nrefs #13", {"docs/x.md": "x\n"})
    last = commit(repo_copy, "Cart total, the review's fixes\n\nrefs #12", {"tests/test_cart.py": "original v2\n"}, delete=["tests/test_old.py"])
    commit(repo_copy, "Release 1.2.0: version bump (refs #12, refs #13)", {"VERSION": "1.2.0\n"})     # names #12: never its landing
    commit(repo_copy, "Other, later\n\nrefs #13", {"tests/test_cart.py": "changed by another issue\n"})  # never #12's hidden test
    closed = {12: {"title": "Cart total", "body": BODY, "rounds": 2}, 13: {"title": "Other", "body": "## Context\nno result", "rounds": 1}}
    data = ev.make_set(5, ref="dev", closed_fn=lambda: closed, edits_fn=lambda n: ([], None),
                       costs_fn=lambda numbers, since: {12: {"cost": 2.5, "unpriced": False, "messages": 9}})
    return {"root": repo_copy, "base": base, "first": first, "last": last, "data": data}


def test_pick_records_the_base_the_test_files_and_the_original_cost_and_rounds(landed):
    [item] = landed["data"]["issues"]
    assert item["number"] == 12 and item["base"] == landed["base"] and item["landed"] == landed["last"]
    assert item["tests"] == [{"path": "tests/test_cart.py", "sha": landed["last"], "deleted": False},
                             {"path": "tests/test_old.py", "sha": landed["last"], "deleted": True},
                             {"path": "tests/test_util.py", "sha": landed["first"], "deleted": False}]   # its last own commit
    assert item["landed_at"] == core.git("log", "-1", "--format=%cI", landed["last"])             # the bump after it left out
    assert item["original"] == {"cost": 2.5, "unpriced": False, "messages": 9, "review_rounds": 2, "lines": 7}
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
        calls.append((model, brief, env, argv))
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

    def tests(wt, log, env):
        cart, old = pathlib.Path(wt) / "tests" / "test_cart.py", pathlib.Path(wt) / "tests" / "test_old.py"
        seen.append((cart.read_text(encoding="utf-8"), old.exists(), (pathlib.Path(wt) / "tests" / "test_util.py").read_text(encoding="utf-8"),
                     env))
        return 0
    kw.setdefault("call", fake_runner())
    result = ev.run_set("build/set.json", data, "sonnet", budget, run_id=kw.pop("run_id", "t1"), tests=tests,
                        which=lambda name: "claude", say=lambda s: None, **kw)
    return result, seen


def test_a_replay_applies_the_original_test_files_after_the_candidate_s_change(landed):
    calls = []
    result, seen = run(landed, call=fake_runner(calls=calls))
    [got] = result["issues"]
    # the landing's version (not the candidate's, nor the later issue's), each file at its own last commit; the deletion too
    assert [s[:3] for s in seen] == [("original v2\n", False, "util v1\n")]
    assert seen[0][3] == ev.session_env(ev.eval_dir(), tests=True)          # the tests' env: the sessions' without origin's push URL
    assert "GH_TOKEN" not in seen[0][3] and seen[0][3]["GIT_TERMINAL_PROMPT"] == "0"
    assert got["hidden_tests"] == "pass" and got["criteria"] == {"met": 2, "not met": 0, "uncertain": 0} and got["rounds"] == 1
    assert got["cost"]["coder"] == 2.0 and got["cost"]["reviewer"] == 4.0 and got["cost"]["total"] == 6.0
    assert got["lines"] == 3 and got["uncommitted"] == 0 and got["original"]["cost"] == 2.5 and result["finished"] is True
    assert [c[0] for c in calls] == ["sonnet", "opus"]           # the candidate codes, the fixed reviewer judges
    assert "Issue #12 as it was when it landed" in calls[0][1] and "the sum of the lines" in calls[0][1]
    assert "a repository of its own" in calls[0][1] and f"diff {landed['base']} HEAD" in calls[1][1]
    wt_shown = pathlib.Path(got["worktree"]).as_posix()                # forward slashes, as the agents' rules ask
    assert f"saani test --worktree {wt_shown} --kind landing -- python -c pass" in calls[0][1] and f"git -C {wt_shown} diff" in calls[1][1]
    env = calls[0][2]
    assert "GH_TOKEN" not in env and env["GH_CONFIG_DIR"].endswith(ev.NO_GH) and env["GIT_CONFIG_KEY_1"] == "remote.origin.pushurl"
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env[auto.WAIT_VAR] == "0"
    argv = {model: a for model, a in zip([c[0] for c in calls], [c[3] for c in calls])}
    assert argv["opus"][argv["opus"].index("--effort") + 1] == ev.REVIEWER_EFFORT                # the judge's effort, pinned
    coder_settings = pathlib.Path(argv["sonnet"][argv["sonnet"].index("--settings") + 1])
    assert coder_settings.name == "12-coder.json" and not config.holds_path(pathlib.Path(got["worktree"]), coder_settings)
    assert argv["opus"][argv["opus"].index("--settings") + 1].endswith("12-reviewer.json")
    deny = json.loads(coder_settings.read_text(encoding="utf-8"))["permissions"]["deny"]
    root_rule, claude_rule = ev.rule_path(landed["root"]), ev.rule_path(cost.claude_dir() / "projects")
    assert f"Read({root_rule}/**)" in deny and f"Read({claude_rule}/**)" in deny and f"Edit({root_rule}/**)" in deny
    assert not any(ev.rule_path(got["worktree"]) in r for r in deny)                # its own repository stays open
    assert "outside this repository" in calls[0][1] and "outside this repository" in calls[1][1]
    assert float(argv["sonnet"][argv["sonnet"].index("--max-budget-usd") + 1]) == 50.0             # the budget left, Claude Code's cap
    assert float(argv["opus"][argv["opus"].index("--max-budget-usd") + 1]) == 48.0
    assert got["reviewer_models"] == ["claude-opus-5-5"] and result["reviewer_effort"] == ev.REVIEWER_EFFORT
    wt = pathlib.Path(got["worktree"])
    assert wt.parent.parent == ev.eval_dir() and "branch" not in got
    saved = json.loads((landed["root"] / "build" / "saani-eval-t1.json").read_text(encoding="utf-8"))
    assert saved["issues"][0]["hidden_tests"] == "pass" and (landed["root"] / "build" / "saani-eval-t1.md").is_file()


def test_a_later_issue_is_kept_out_of_the_earlier_issues_repositories_and_of_the_other_runs(landed):
    """A later issue's base can hold an earlier one's change, so each issue's sessions are fenced off the other repositories."""
    run(landed, run_id="t0")
    item = landed["data"]["issues"][0]
    result, _ = run(landed, issues=[item, dict(item, number=15)])
    deny = json.loads((ev.eval_dir() / "t1" / ev.SETTINGS / "15-coder.json").read_text(encoding="utf-8"))["permissions"]["deny"]
    for other in (ev.eval_dir() / "t1" / "12", ev.eval_dir() / "t0"):
        assert f"Read({ev.rule_path(other)}/**)" in deny, other
    assert not any(ev.rule_path(ev.eval_dir() / "t1" / "15") in r for r in deny)
    assert result["finished"] is True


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
    assert result["stopped"] == {"issue": 15, "when": "before the issue", "reason": "the budget is spent ($6.00 of $5.00)"}
    assert result["spent"] == 6.0 and "#15, before the issue: the budget is spent" in ev.render(result)


def test_the_budget_is_checked_before_each_session_not_only_between_issues(landed):
    """The coder spends $2.00 of $1.50: the reviewer of the same round never starts, the issue and the run stop there."""
    item = landed["data"]["issues"][0]
    calls = []
    result, seen = run(landed, issues=[item, dict(item, number=15)], budget=1.5, call=fake_runner(calls=calls))
    [got] = result["issues"]
    assert [c[0] for c in calls] == ["sonnet"] and seen == [] and result["finished"] is False
    assert got["stopped"] == result["stopped"] == {"issue": 12, "when": "before its reviewer session of round 1",
                                                   "reason": "the budget is spent ($2.00 of $1.50)"}
    assert got["rounds"] == 0 and got["hidden_tests"] == "not run (stopped before a review)" and got["cost"]["total"] == 2.0
    assert "#12, before its reviewer session of round 1: the budget is spent" in ev.render(result)
    result, _ = run(landed, run_id="t2", budget=6, max_rounds=3,
                    call=fake_runner(verdicts=["Criteria: 1 met, 1 not met, 0 uncertain"] * 3))
    assert result["stopped"]["when"] == "before its coder session of round 2" and result["issues"][0]["rounds"] == 1
    assert result["issues"][0]["hidden_tests"] == "pass"                     # a review was done: the hidden tests still run


def test_a_cost_that_cannot_be_read_stops_the_run_too(landed):
    item = landed["data"]["issues"][0]
    result, _ = run(landed, issues=[item, dict(item, number=15)], call=fake_runner(spend=False))
    assert result["stopped"]["issue"] == 12 and result["stopped"]["when"] == "before its reviewer session of round 1"
    assert "no transcript of a session of #12" in result["stopped"]["reason"] and len(result["issues"]) == 1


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
    assert "| #12 Cart total | pass | 2 / 0 / 0 | 1 | $6.00 |" in text and "| $2.50 | 2 | 7 | current (never edited) |" in text
    assert "| Hidden tests passing | 1 of 1 |" in text and "| Review rounds per issue | 1.0 | 2.0 |" in text
    assert "| Reviewer (fixed) | opus" in text and "finished the set" in text
    assert ev.cmd_report(argparse.Namespace(id="t1", json=True)) == 0
    assert json.loads(capsys.readouterr().out)["issues"][0]["number"] == 12


def test_an_eval_repository_is_its_own_and_holds_only_the_base_commit(landed):
    """No remote, no worktree or branch of the project's, none of the original change's objects: the base and the candidate's commits."""
    branches = core.git("branch", "--list")
    result, _ = run(landed)
    wt = pathlib.Path(result["issues"][0]["worktree"])
    assert core.git("rev-list", "--all", "--count", cwd=wt) == "2"                     # the base and the candidate's one commit
    assert core.git("rev-list", "--max-parents=0", "HEAD", cwd=wt) == landed["base"]
    assert core.git("remote", cwd=wt) == "" and core.git("branch", "--show-current", cwd=wt) == ev.BRANCH
    assert core.git("cat-file", "-e", landed["last"], cwd=wt, check=False).returncode != 0
    assert core.git("cat-file", "-e", f"{landed['first']}:tests/test_util.py", cwd=wt, check=False).returncode != 0
    assert core.git("branch", "--list") == branches and all(not core.same_path(p, wt) for p, _ in core.worktrees())
    assert core.same_path(core.git("rev-parse", "--absolute-git-dir", cwd=wt), wt / ".git")         # its own .git, no worktree link


def test_the_base_is_fetched_by_its_id_under_protocol_v0_too(landed, tmp_path, monkeypatch):
    """The base is no branch tip: protocol v2 gives it anyway, v0 only when the main checkout's upload-pack allows any id (`--upload-pack`,
    since a `-c` on the fetch does not reach it)."""
    for k, v in {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "protocol.version", "GIT_CONFIG_VALUE_0": "0"}.items():
        monkeypatch.setenv(k, v)
    wt = tmp_path / "v0" / "12"
    ev.make_repo(wt, landed["base"], landed["root"])
    assert core.git("rev-parse", "HEAD", cwd=wt) == landed["base"] and core.git("rev-list", "--all", "--count", cwd=wt) == "1"
    monkeypatch.setattr(ev, "UPLOAD_PACK", "git upload-pack")                   # the check is real: v0 refuses it without the option
    with pytest.raises(SystemExit, match="not our ref|unadvertised|not valid"):
        ev.make_repo(tmp_path / "v0" / "13", landed["base"], landed["root"])


def test_the_auto_machinery_never_sees_an_eval_repository_and_clean_removes_only_the_eval_s_run_folders(landed):
    branches = core.git("branch", "--list")
    result, _ = run(landed)
    wt = pathlib.Path(result["issues"][0]["worktree"])
    assert wt.is_dir() and not core.in_wt_dir(wt)                                     # status, pick's running issues, the map's tasks
    assert not config.current().worker_branch.match(ev.BRANCH) and auto.started_issues([], [ev.BRANCH]) == (set(), set())
    other = ev.eval_dir() / "notes"                                                    # no mark: never the eval's
    other.mkdir()
    stray = ev.eval_dir() / "t9"
    stray.mkdir()
    assert ev.cmd_clean(argparse.Namespace(id=None, dry_run=True)) == 0 and wt.exists()
    assert ev.cmd_clean(argparse.Namespace(id="t1", dry_run=False)) == 0
    assert not wt.exists() and not (ev.eval_dir() / "t1").exists() and other.is_dir() and stray.is_dir()
    assert ev.cmd_clean(argparse.Namespace(id=None, dry_run=False)) == 0
    assert other.is_dir() and stray.is_dir() and core.git("branch", "--list") == branches


def test_the_kpis_cost_leaves_the_eval_sessions_out(tmp_path):
    """`saani kpis` reads the transcript folders of the main checkout and of the worktrees folder: an eval repository's is neither."""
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
