"""saani/merge.py: the green integration -> production pull request is merged with a merge commit, then relabelled and cleaned up; gh is faked."""
import argparse
import json
import sys
import types

import pytest

from saani import ci, merge

SHA = "a" * 40
PR = {"number": 7, "title": "Release", "state": "OPEN", "baseRefName": "main", "headRefName": "dev", "headRefOid": SHA,
      "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "url": "https://github.com/acme/webshop/pull/7"}
GREEN = {"statuses": [{"context": "saani/ci", "state": "success"}]}
CHECKS = {"check_runs": [{"name": "build", "status": "completed", "conclusion": "success"}]}


class FakeGh:
    def __init__(self, pr=None, status=GREEN, checks=CHECKS, prs=None):
        self.dry = False
        self.pr, self.status, self.checks = {**PR, **(pr or {})}, status, checks
        self.prs = [{"number": 7}] if prs is None else prs
        self.written = []
        self.after = "MERGED"                                            # the state read back after gh pr merge
        self.annotations = []                                            # every check run's annotations
        self.milestones, self.releases = [], []                          # the repository's milestones {number, title, state}, release tags
        self.issues = {}                                                 # n -> (state, milestone title) for `gh issue view`
        self.open_in = {}                                                # milestone title -> its open issues [(number, title)]
        self.refuse = None                                               # a write whose words hold this fails

    def read(self, *cmd):
        url = cmd[3]
        if "/milestones?" in url:
            return "\n".join(json.dumps(m) for m in self.milestones)
        if "/releases?" in url:
            return "\n".join(self.releases)
        if "/issues?milestone=" in url:
            number = int(url.split("milestone=")[1].split("&")[0])
            title = next(m["title"] for m in self.milestones if m["number"] == number)
            return "\n".join(json.dumps({"number": n, "title": t}) for n, t in self.open_in.get(title, []))
        raise AssertionError(cmd)

    def json(self, *cmd):
        if cmd[:3] == ("gh", "pr", "list"):
            return self.prs
        if cmd[:3] == ("gh", "pr", "view"):
            return {"state": self.after, "mergeCommit": {"oid": "m" * 40}} if cmd[-1] == "state,mergeCommit" else self.pr
        if cmd[:3] == ("gh", "issue", "view"):
            state, title = self.issues[int(cmd[3])]
            return {"state": state, "milestone": {"title": title} if title else None, "url": f"https://github.com/acme/webshop/issues/{cmd[3]}"}
        if cmd[2].endswith("/status"):
            return self.status
        if cmd[2].endswith("/annotations"):
            return self.annotations
        if "/check-runs" in cmd[2]:
            return self.checks
        raise AssertionError(cmd)

    def write(self, *cmd):
        if self.refuse and self.refuse in " ".join(cmd):
            raise SystemExit(f"failed: {' '.join(cmd[:5])}\nHTTP 502")
        self.written.append(cmd)
        if cmd[:3] == ("gh", "api", "repos/acme/webshop/milestones"):
            number = max([m["number"] for m in self.milestones], default=0) + 1
            self.milestones.append({"number": number, "title": cmd[cmd.index("-f") + 1].split("=", 1)[1], "state": "open"})
            return str(number)
        if cmd[:4] == ("gh", "api", "-X", "PATCH") and "/milestones/" in cmd[4]:
            key, value = cmd[cmd.index("-f") + 1].split("=", 1)
            next(m for m in self.milestones if m["number"] == int(cmd[4].rsplit("/", 1)[1]))[key] = value
        return ""


@pytest.fixture
def world(monkeypatch):
    """merge.run_command with a fake gh; `ci merged` calls are recorded; no deployer."""
    state = types.SimpleNamespace(gh=FakeGh(), merged=[])

    def make(dry):
        state.gh.dry = dry
        return state.gh

    monkeypatch.setattr(ci, "Run", make)
    monkeypatch.setattr(ci, "cmd_merged", lambda run, n, cmd="ci merged": (state.merged.append((n, list(state.gh.written))), 0)[1])
    monkeypatch.setattr(merge, "deployer", lambda: None)
    return state


def args(pr=None, deploy=False, dry=False, skip_ci=None):
    return argparse.Namespace(pr=pr, deploy=deploy, dry_run=dry, skip_ci=skip_ci)


def test_the_one_open_integration_to_production_pull_request_is_found(world):
    assert merge.find_pr(world.gh) == 7
    assert merge.find_pr(world.gh, 12) == 12


def test_no_pull_request_is_refused(world):
    world.gh.prs = []
    with pytest.raises(SystemExit, match="no open dev -> main pull request"):
        merge.find_pr(world.gh)


def test_several_pull_requests_are_refused_and_named(world):
    world.gh.prs = [{"number": 7}, {"number": 9}]
    with pytest.raises(SystemExit, match="#7, #9"):
        merge.find_pr(world.gh)


@pytest.mark.parametrize("pr, status, checks, words", [
    ({"state": "MERGED"}, GREEN, CHECKS, "not OPEN"),
    ({"baseRefName": "dev"}, GREEN, CHECKS, "not dev -> main"),
    ({"headRefName": "hotfix/3"}, GREEN, CHECKS, "not dev -> main"),
    ({"mergeable": "CONFLICTING"}, GREEN, CHECKS, "not mergeable"),
    ({"mergeable": "UNKNOWN"}, GREEN, CHECKS, "still working out"),
    ({}, {"statuses": []}, CHECKS, "saani ci pr"),
    ({}, {"statuses": [{"context": "other", "state": "success"}]}, CHECKS, "saani ci pr"),
    ({}, {"statuses": [{"context": "saani/ci", "state": "pending"}]}, CHECKS, "CI still running"),
    ({}, {"statuses": [{"context": "saani/ci", "state": "failure"}]}, CHECKS, "CI is red"),
    ({}, GREEN, {"check_runs": [{"name": "lint", "status": "completed", "conclusion": "failure"}]}, "lint"),
    ({}, GREEN, {"check_runs": [{"name": "lint", "status": "completed", "conclusion": "cancelled"}]}, "lint"),
    ({}, GREEN, {"check_runs": [{"name": "lint", "status": "completed", "conclusion": "timed_out"}]}, "lint"),
    ({}, GREEN, {"check_runs": [{"name": "lint", "status": "in_progress", "conclusion": None}]}, "CI still running"),
])
def test_each_refusal_merges_nothing_and_says_what_to_do(world, capsys, pr, status, checks, words):
    world.gh = FakeGh(pr=pr, status=status, checks=checks)
    assert merge.run_command(args()) == 1
    assert words in capsys.readouterr().out
    assert world.gh.written == [] and world.merged == []


def test_a_named_pull_request_is_still_checked_for_its_branches(world, capsys):
    world.gh = FakeGh(pr={"number": 12, "headRefName": "feat/1-x"})
    assert merge.run_command(args(12)) == 1
    assert "not dev -> main" in capsys.readouterr().out and world.gh.written == []


def test_a_green_pull_request_is_merged_with_a_merge_commit_then_ci_merged_runs(world):
    assert merge.run_command(args()) == 0
    assert world.gh.written == [("gh", "pr", "merge", "7", "--repo", "acme/webshop", "--merge", "--match-head-commit", SHA)]
    assert world.merged == [(7, world.gh.written)]                      # ci merged ran after the merge
    flat = " ".join(world.gh.written[0])
    assert "--squash" not in flat and "--rebase" not in flat and "--delete-branch" not in flat


def test_the_checked_head_is_the_one_merged(world):
    other = "b" * 40
    world.gh = FakeGh(pr={"headRefOid": other})
    assert merge.run_command(args()) == 0
    assert world.gh.written[0][-2:] == ("--match-head-commit", other)


def test_an_odd_check_conclusion_refuses_and_the_passing_ones_do_not(world):
    for conclusion in ("action_required", "stale", "startup_failure"):
        world.gh = FakeGh(checks={"check_runs": [{"name": "x", "status": "completed", "conclusion": conclusion}]})
        assert merge.run_command(args()) == 1
    ok = [{"name": n, "status": "completed", "conclusion": c} for n, c in (("a", "neutral"), ("b", "skipped"), ("c", "success"))]
    world.gh = FakeGh(checks={"check_runs": ok})
    assert merge.run_command(args()) == 0


def test_check_runs_are_read_whole(world, monkeypatch):
    seen = []
    real = world.gh.json
    monkeypatch.setattr(world.gh, "json", lambda *cmd: seen.append(cmd) or real(*cmd))
    merge.run_command(args())
    runs = [c for c in seen if c[2].endswith("check-runs?per_page=100")]
    assert runs and "--paginate" in runs[0]


def test_an_answer_that_is_not_json_refuses_cleanly(world, capsys):
    import json as _json

    def broken(*cmd):
        raise _json.JSONDecodeError("Expecting value", "", 0)
    world.gh.json = broken
    assert merge.run_command(args()) == 1
    assert "not JSON" in capsys.readouterr().out and world.gh.written == [] and world.merged == []


def test_a_pull_request_that_is_not_merged_after_the_command_stops_before_ci_merged(world, capsys):
    world.gh.after = "OPEN"                                              # a merge queue only enqueued it
    assert merge.run_command(args(deploy=True)) == 1
    assert "not MERGED" in capsys.readouterr().out and len(world.gh.written) == 1 and world.merged == []


def test_a_dry_run_checks_everything_and_merges_nothing(world, capsys):
    assert merge.run_command(args(dry=True, deploy=True)) == 0
    out = capsys.readouterr().out
    assert "dry-run: gh pr merge 7 --merge" in out and "saani ci merged 7" in out and "not available yet" in out
    assert world.gh.written == [] and world.merged == []


def test_a_dry_run_of_a_red_pull_request_is_refused_too(world):
    world.gh = FakeGh(status={"statuses": []})
    assert merge.run_command(args(dry=True)) == 1


def test_deploy_without_a_deployer_exits_2_after_the_merge(world, capsys):
    assert merge.run_command(args(deploy=True)) == 2
    assert len(world.gh.written) == 1 and world.merged                  # the merge itself stood
    assert "not available yet" in capsys.readouterr().out


def test_deploy_hands_over_to_the_deployer_when_there_is_one(world, monkeypatch):
    given = []
    monkeypatch.setattr(merge, "deployer", lambda: lambda a: given.append(a) or 0)
    a = args(deploy=True)
    assert merge.run_command(a) == 0 and given == [a] and world.merged


def test_skip_ci_goes_to_the_deployer_with_the_merge(world, monkeypatch):
    given = []
    monkeypatch.setattr(merge, "deployer", lambda: lambda a: given.append(a.skip_ci) or 0)
    assert merge.run_command(args(deploy=True, skip_ci="no minutes")) == 0
    assert given == ["no minutes"] and world.merged


def test_skip_ci_without_deploy_is_refused_before_anything(world, capsys):
    assert merge.run_command(args(skip_ci="no minutes")) == 1
    assert "goes with --deploy" in capsys.readouterr().out
    assert world.gh.written == [] and not world.merged


def test_skip_ci_does_not_skip_the_pull_requests_own_ci(world, capsys):
    world.gh = FakeGh(status={"statuses": [{"context": "saani/ci", "state": "failure"}]})
    assert merge.run_command(args(deploy=True, skip_ci="no minutes")) == 1
    assert "CI is red" in capsys.readouterr().out and world.gh.written == []


def test_a_dry_run_says_the_deploy_skips_its_gate(world, monkeypatch, capsys):
    monkeypatch.setattr(merge, "deployer", lambda: lambda a: 0)
    assert merge.run_command(args(deploy=True, dry=True, skip_ci="no minutes")) == 0
    assert "then the deploy without its CI gate (--skip-ci)" in capsys.readouterr().out


def test_a_check_run_github_never_started_does_not_refuse_the_merge(world, capsys):
    billing = "The job was not started because recent account payments have failed or your spending limit needs to be increased."
    refused = {"id": 5, "name": "Images build", "status": "completed", "conclusion": "failure", "output": {"annotations_count": 1}}
    world.gh = FakeGh(checks={"check_runs": [refused, *CHECKS["check_runs"]]})
    world.gh.annotations = [{"message": billing}]
    assert merge.run_command(args()) == 0
    assert "not run on aaaaaaa (Images build)" in capsys.readouterr().out
    world.gh = FakeGh(checks={"check_runs": [refused]})
    world.gh.annotations = [{"message": "Process completed with exit code 2."}]
    assert merge.run_command(args()) == 1                                  # any other annotation: a real failure


def test_the_merge_command_line_takes_skip_ci():
    parser = argparse.ArgumentParser()
    merge.add_parsers(parser.add_subparsers())
    assert parser.parse_args(["merge", "--deploy", "--skip-ci", "why"]).skip_ci == "why"


def test_the_deployer_lookup_is_none_while_there_is_no_deploy_module(monkeypatch):
    monkeypatch.setitem(sys.modules, "saani.deploy", None)               # an import of it fails
    assert merge.deployer() is None


# ---------------------------------------------------------------- the GitHub release after the merge (#55)

def test_no_version_file_means_no_release_step(world, monkeypatch):
    monkeypatch.setattr(merge.notes, "release_after_merge", lambda *a: pytest.fail("called"))
    assert merge.run_command(args()) == 0


def test_the_release_step_gets_the_pull_request_and_its_merge_commit(world, monkeypatch, cfg):
    cfg.version_file = "pkg/__init__.py"
    given = []
    monkeypatch.setattr(merge.notes, "release_after_merge", lambda n, sha: given.append((n, sha)) or "v1.0.0")
    assert merge.run_command(args()) == 0
    assert given == [(7, "m" * 40)]


def test_a_failing_release_step_leaves_the_merge_done_and_prints_the_next_command(world, monkeypatch, cfg, capsys):
    cfg.version_file = "pkg/__init__.py"

    def boom(n, sha):
        raise merge.notes.ReleaseFailed("gh release create failed: HTTP 502", "1.2.0")
    monkeypatch.setattr(merge.notes, "release_after_merge", boom)
    assert merge.run_command(args()) == 1
    out = capsys.readouterr().out
    assert world.merged and ("gh", "pr", "merge", "7", "--repo", "acme/webshop", "--merge", "--match-head-commit", SHA) in world.gh.written
    assert f"next: saani release create 1.2.0 --target {'m' * 40} --from-pr 7" in out


def test_a_dry_run_mentions_the_release(world, monkeypatch, cfg, capsys):
    cfg.version_file = "pkg/__init__.py"
    assert merge.run_command(args(dry=True)) == 0
    assert "GitHub release v<version>" in capsys.readouterr().out


def test_any_error_of_the_release_step_keeps_the_merge_and_prints_the_next_command(world, monkeypatch, cfg, capsys):
    cfg.version_file = "pkg/__init__.py"

    def boom(n, sha):
        raise OSError("no space left on device")
    monkeypatch.setattr(merge.notes, "release_after_merge", boom)
    assert merge.run_command(args()) == 1
    out = capsys.readouterr().out
    assert "nothing was merged" not in out and "no space left" in out
    assert f"next: saani release create <version> --target {'m' * 40} --from-pr 7" in out
    assert world.merged


def test_a_failed_release_does_not_stop_the_deploy_and_its_next_line_comes_last(world, monkeypatch, cfg, capsys):
    cfg.version_file = "pkg/__init__.py"

    def boom(n, sha):
        raise merge.notes.ReleaseFailed("HTTP 502", "1.2.0")

    def deploy(a):
        print("deploying...")
        return 0
    monkeypatch.setattr(merge.notes, "release_after_merge", boom)
    monkeypatch.setattr(merge, "deployer", lambda: deploy)
    assert merge.run_command(args(deploy=True)) == 1
    lines = capsys.readouterr().out.strip().splitlines()
    assert "deploying..." in lines
    assert lines[-1] == f"next: saani release create 1.2.0 --target {'m' * 40} --from-pr 7"
    assert lines.index("deploying...") < len(lines) - 1


# ---------------------------------------------------------------- [release] close_on_release (#172): the release is the deploy

class CloseGh(FakeGh):
    """FakeGh that also answers what ci.close_released reads: the open in-main issues and each issue's labels and state."""
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.labels = {5: ["in-main", "infra"], 6: ["in-dev"], 8: ["in-dev"], 9: ["in-main"]}
        self.states = {5: "OPEN", 6: "OPEN", 8: "OPEN", 9: "CLOSED"}
        glance = "## At a glance\n| Field | Value |\n|---|---|\n| Auto | {} |\n"
        self.bodies = {5: glance.format("✅ Yes"), 6: glance.format("✅ Yes"),
                       8: glance.format("🟡 Partly") + "| Needs the owner | Yes |\n"}   # #8: work left
        self.glance = glance
        self.subs = {}                                                   # n -> sub_issues_summary
        self.fails = {}                                                  # n -> the SystemExit text of a read of that issue
        self.listed = [5]                                                # the open in-main issues
        self.pr["body"] = "Notes\n\nrefs #6, #8\n"

    def json(self, *cmd):
        if cmd[:3] == ("gh", "issue", "list"):
            return [{"number": n} for n in self.listed]
        if cmd[:2] == ("gh", "api") and "/issues/" in cmd[2]:
            n = int(cmd[2].rsplit("/", 1)[1])
            if n in self.fails:
                raise SystemExit(self.fails[n])
            return self.subs.get(n)
        if cmd[:3] == ("gh", "issue", "view") and int(cmd[3]) in self.fails:
            raise SystemExit(self.fails[int(cmd[3])])
        if cmd[:3] == ("gh", "issue", "view"):
            n = int(cmd[3])
            if cmd[-1] == "body":
                return {"body": self.bodies.get(n)}
            return {"labels": [{"name": x} for x in self.labels[n]], "state": self.states[n]}
        return super().json(*cmd)


@pytest.fixture
def closing(world, monkeypatch, cfg):
    world.gh = CloseGh()
    cfg.version_file = "pkg/__init__.py"
    cfg.close_on_release = True
    monkeypatch.setattr(merge.notes, "release_after_merge", lambda n, sha: "v1.2.0")
    monkeypatch.setattr(merge.notes, "release_due", lambda before, after: True)       # the merge changes the version: a release will be made
    return world


def closed(world):
    return sorted(int(c[3]) for c in world.gh.written if c[:3] == ("gh", "issue", "close"))


def test_a_release_closes_the_open_issues_it_carries(closing, capsys):
    assert merge.run_command(args()) == 0
    assert closed(closing) == [5, 6]                                  # in-main (#5) and named by refs, Auto yes (#6); #8 has work left, #9 is closed
    written = closing.gh.written
    assert ("gh", "issue", "close", "6", "--repo", "acme/webshop", "--reason", "completed") in written
    assert ("gh", "issue", "edit", "5", "--repo", "acme/webshop", "--remove-label", "in-main") in written
    assert any(c[:4] == ("gh", "issue", "comment", "5") and "v1.2.0" in c[-1] for c in written)
    out = capsys.readouterr().out
    assert "#6: closed as completed" in out
    assert ("gh", "issue", "edit", "8", "--repo", "acme/webshop", "--remove-label", "in-dev") in written     # released: in-dev off, no close
    assert "#8: left open (work left for the owner), in-dev removed" in out
    assert not any(c[:4] == ("gh", "issue", "comment", "8") for c in written)         # no stage change is posted for it


def test_a_left_open_issue_that_already_carried_in_main_keeps_it(closing, capsys):
    closing.gh.labels[8] = ["in-main"]                                # the relabel after the merge had swapped in-dev for in-main
    assert merge.run_command(args()) == 0
    assert not any(c[:3] == ("gh", "issue", "edit") and c[3] == "8" for c in closing.gh.written)     # nothing to change
    assert 8 not in closed(closing)
    assert "#8: left open (work left for the owner), stays in-main" in capsys.readouterr().out


def test_an_in_main_issue_with_work_left_is_not_closed_either_and_keeps_in_main(closing):
    closing.gh.bodies[5] = closing.gh.glance.format("🟡 Partly")
    assert merge.run_command(args()) == 0
    assert closed(closing) == [6]
    assert not any(c[:3] == ("gh", "issue", "edit") and c[3] == "5" for c in closing.gh.written)


def test_a_later_release_closes_the_kept_in_main_issue_once_its_work_is_done(closing):
    closing.gh.bodies[5] = closing.gh.glance.format("✅ Yes")           # the owner finished it
    assert merge.run_command(args()) == 0
    assert 5 in closed(closing)


def test_a_left_open_issue_resolves_to_the_launch_pad_without_a_contradiction(cfg):
    """Open, in-main, git on production, no worktree, status In review: the place the merge leaves it in."""
    from saani import profile
    signals = {"state": "open", "worktree": "none", "checks": "no", "need": "no", "status": "review", "git": "production",
               "labels": "in_main", "pr": "not", "milestone": "no"}
    got = profile.resolve(signals)
    assert got.place == "pad" and got.contradict == ()


def test_a_number_gh_cannot_find_is_skipped_and_the_others_still_close(closing, capsys):
    closing.gh.pr["body"] = "Notes\n\nrefs #6, #8, #77\n"
    closing.gh.fails[77] = "failed: gh issue view 77\nGraphQL: Could not resolve to an issue or pull request with the number of 77."
    assert merge.run_command(args()) == 0
    assert closed(closing) == [5, 6]
    assert "warning: #77 skipped, it cannot be found" in capsys.readouterr().out


def test_an_outage_reading_one_issue_keeps_it_open_and_stops_nothing(closing, capsys):
    closing.gh.fails[6] = "failed: gh issue view 6\nHTTP 502: Bad Gateway"
    assert merge.run_command(args()) == 0
    assert closed(closing) == [5]                                     # #6 is not closed; #5 is; the milestone step still ran
    assert "warning: could not read #6" in capsys.readouterr().out
    assert closing.gh.milestones == [{"number": 1, "title": "v1.2.0", "state": "closed"}]


def test_a_refs_issue_with_an_open_sub_issue_stays_open_even_with_auto_yes(closing):
    closing.gh.subs = {6: {"total": 2, "completed": 1}}
    assert merge.run_command(args()) == 0
    assert closed(closing) == [5]


def test_a_left_open_issue_is_not_moved_into_the_milestone(closing):
    assert merge.run_command(args()) == 0
    moved = sorted(int(c[4].rsplit("/", 1)[1]) for c in closing.gh.written if c[:4] == ("gh", "api", "-X", "PATCH") and "/issues/" in c[4])
    assert 8 not in moved


def test_a_dry_run_prints_the_same_split_before_the_merge(closing, capsys):
    assert merge.run_command(args(dry=True)) == 0
    out = capsys.readouterr().out
    assert "dry-run: closed by the release (refs, nothing left, close_on_release): #6" in out
    assert "dry-run: stay open for the owner (refs): #8" in out
    assert "dry-run: #8: left open (work left for the owner), stays in-main" in out


def test_after_the_merge_the_summary_is_the_same_split(closing, capsys):
    ci.print_closing({"body": "refs #6, #8"}, 7, run=closing.gh)
    out = capsys.readouterr().out
    assert "closed by the release (refs, nothing left, close_on_release): #6" in out
    assert "stay open for the owner (refs): #8" in out and "(refs): #6" not in out


def test_the_summary_says_closed_by_the_release_only_when_a_release_will_be_made(closing, monkeypatch, capsys):
    monkeypatch.setattr(merge.notes, "release_due", lambda before, after: False)      # the version is not changed
    ci.print_closing({"body": "refs #6, #8"}, 7, run=closing.gh)
    out = capsys.readouterr().out
    assert "closed by the release" not in out and "stay open for the owner (refs): #6, #8" in out


def test_no_release_is_due_without_a_version_file_or_with_a_deploy(closing, cfg):
    assert ci.release_due({}) is True
    cfg.version_file = ""
    assert ci.release_due({}) is False
    cfg.version_file, cfg.deploy_command = "pkg/__init__.py", ["deploy-prod"]
    assert ci.release_due({}) is False


def test_a_release_is_due_when_the_version_changes_and_has_no_release_yet(cfg, monkeypatch):
    cfg.version_file = "pkg/__init__.py"
    versions = {"main": '__version__ = "1.1.0"', "dev": '__version__ = "1.2.0"'}
    monkeypatch.setattr(merge.notes, "file_at", lambda ref, path: versions[ref])
    monkeypatch.setattr(merge.notes, "release_exists", lambda tag: tag == "v9.9.9")
    assert merge.notes.release_due("main", "dev") is True
    assert merge.notes.release_due("dev", "dev") is False                 # the version does not change
    versions["dev"] = '__version__ = "9.9.9"'
    assert merge.notes.release_due("main", "dev") is False                # that release exists already


def test_release_due_of_a_merged_pull_request_compares_the_merge_commit_with_its_parent(cfg, monkeypatch):
    cfg.version_file, cfg.close_on_release = "pkg/__init__.py", True
    asked = []
    monkeypatch.setattr(merge.notes, "gh", lambda *a: asked.append(a) or "parent123\n")
    monkeypatch.setattr(merge.notes, "release_due", lambda before, after: asked.append((before, after)) or True)
    assert ci.release_due({"mergeCommit": {"oid": "m" * 40}}) is True
    assert asked[0][:2] == ("api", "repos/acme/webshop/commits/" + "m" * 40) and asked[1] == ("parent123", "m" * 40)


def test_the_dry_run_reads_each_issue_once_and_names_an_unreadable_one_left_as_is(closing, capsys):
    closing.gh.fails[6] = "failed: gh issue view 6\nHTTP 502: Bad Gateway"
    reads = []
    real = closing.gh.json
    closing.gh.json = lambda *cmd: reads.append(cmd) or real(*cmd)
    assert merge.run_command(args(dry=True)) == 0
    out = capsys.readouterr().out
    assert out.count("warning: could not read #6") == 1
    assert sum(1 for c in reads if c[:3] == ("gh", "api", "repos/acme/webshop/issues/8")) == 1
    assert "dry-run: #6: could not read, left as is" in out


def test_a_missing_number_is_skipped_and_an_outage_counts_as_staying_open_in_the_summary(closing, capsys):
    closing.gh.fails[77] = "failed: gh issue view 77\nHTTP 404: Not Found"
    closing.gh.fails[6] = "failed: gh issue view 6\nHTTP 502: Bad Gateway"
    ci.print_closing({"body": "refs #6, #8, #77"}, 7, run=closing.gh)          # nothing raises
    out = capsys.readouterr().out
    assert "warning: #77 skipped, it cannot be found" in out and "warning: could not read #6" in out
    assert "stay open for the owner (refs): #6, #8" in out and "#77" not in out.split("stay open")[1]
    assert "closed by the release" not in out


def test_without_the_setting_every_refs_issue_stays_open_as_before(closing, cfg, capsys):
    cfg.close_on_release = False
    assert merge.run_command(args(dry=True)) == 0
    out = capsys.readouterr().out
    assert "stay open for the owner (refs): #6, #8" in out and "closed by the release" not in out


@pytest.mark.parametrize("setup", ["off", "deploy", "no release"])
def test_nothing_is_closed_without_the_setting_a_release_or_with_a_deploy(closing, cfg, monkeypatch, setup):
    if setup == "off":
        cfg.close_on_release = False
    elif setup == "deploy":
        cfg.deploy_command = ["deploy-prod"]
    else:
        monkeypatch.setattr(merge.notes, "release_after_merge", lambda n, sha: None)
    assert merge.run_command(args()) == 0
    assert closed(closing) == []


def test_a_failing_release_closes_nothing(closing, monkeypatch):
    def boom(n, sha):
        raise merge.notes.ReleaseFailed("gh release create failed", "1.2.0")
    monkeypatch.setattr(merge.notes, "release_after_merge", boom)
    assert merge.run_command(args()) == 1
    assert closed(closing) == []


def test_a_dry_run_says_the_carried_issues_would_be_closed(world, cfg, capsys):
    cfg.version_file = "pkg/__init__.py"
    cfg.close_on_release = True
    assert merge.run_command(args(dry=True)) == 0
    assert "are closed as completed" in capsys.readouterr().out


def test_the_issues_close_on_release_closes_go_into_the_milestone_too(closing):
    assert merge.run_command(args()) == 0
    moved = sorted(int(c[4].rsplit("/", 1)[1]) for c in closing.gh.written if c[:4] == ("gh", "api", "-X", "PATCH") and "/issues/" in c[4])
    assert moved == [5, 6] and closing.gh.milestones == [{"number": 1, "title": "v1.2.0", "state": "closed"}]


# ---------------------------------------------------------------- the release's milestone after the merge (#193)

@pytest.fixture
def released(world, monkeypatch, cfg):
    """A merge that makes the release v1.2.0: the pull request closes #4 (already in v1.2.0) and #5 (added after `release pr`, still in
    Later), and refs #6 (stays open, in v1.3.0)."""
    cfg.version_file = "pkg/__init__.py"
    world.gh.pr["body"] = "Notes\n\nCloses #4\nCloses #5\nrefs #6\n"
    world.gh.milestones = [{"number": 1, "title": "v1.2.0", "state": "open"}, {"number": 2, "title": "Later", "state": "open"},
                           {"number": 3, "title": "v1.3.0", "state": "open"}]
    world.gh.releases = ["v1.1.0"]
    world.gh.issues = {4: ("CLOSED", "v1.2.0"), 5: ("CLOSED", "Later"), 6: ("OPEN", "v1.3.0")}
    monkeypatch.setattr(merge.notes, "release_after_merge", lambda n, sha: "v1.2.0")
    return world


def patches(world, what):
    return [c for c in world.gh.written if c[:4] == ("gh", "api", "-X", "PATCH") and f"/{what}/" in c[4]]


def test_after_the_release_an_issue_added_late_moves_into_the_milestone_which_is_then_closed(released, capsys):
    assert merge.run_command(args()) == 0
    assert patches(released, "issues") == [("gh", "api", "-X", "PATCH", "repos/acme/webshop/issues/5", "-F", "milestone=1", "--silent")]
    assert patches(released, "milestones") == [("gh", "api", "-X", "PATCH", "repos/acme/webshop/milestones/1", "-f", "state=closed", "--silent")]
    out = capsys.readouterr().out
    assert "moved #5 into the milestone v1.2.0 (from Later)" in out and "closed the milestone v1.2.0" in out
    assert "#4 into" not in out and "#6" not in out.split("closed the milestone")[1]          # refs #6 keeps its milestone
    assert released.gh.written[0][:3] == ("gh", "pr", "merge")                               # the merge came first


def test_a_missing_milestone_is_made_then_closed(released, capsys):
    released.gh.milestones = []
    released.gh.issues[4] = ("CLOSED", None)
    assert merge.run_command(args()) == 0
    assert released.gh.milestones == [{"number": 1, "title": "v1.2.0", "state": "closed"}]
    assert sorted(int(c[4].rsplit("/", 1)[1]) for c in patches(released, "issues")) == [4, 5]
    assert "created the milestone v1.2.0" in capsys.readouterr().out


def test_an_open_issue_left_in_the_milestone_is_named_and_the_milestone_still_closes(released, capsys):
    released.gh.open_in = {"v1.2.0": [(9, "Mail the receipt"), (10, "Live checks v1.2.0")]}     # the live checks stay open by design
    assert merge.run_command(args()) == 0
    assert released.gh.milestones[0]["state"] == "closed"
    assert "warning: the milestone v1.2.0 holds open issues (#9), not finished in this release: move them to the next milestone" in capsys.readouterr().out


def test_a_failing_milestone_step_keeps_the_merge_and_the_release_and_prints_the_next_command(released, capsys):
    released.gh.refuse = "milestones/1"
    assert merge.run_command(args()) == 1
    out = capsys.readouterr().out
    assert released.gh.written[0][:3] == ("gh", "pr", "merge") and released.merged                # merged, relabelled: nothing undone
    assert "the merge and the release v1.2.0 are done; the milestone step failed" in out
    assert out.strip().splitlines()[-1] == f"next: saani release create v1.2.0 --target {'m' * 40} --from-pr 7"


def test_any_error_of_the_milestone_step_comes_last_after_the_deploy(released, monkeypatch, capsys):
    def odd(*cmd):
        raise ValueError("odd gh data")
    monkeypatch.setattr(released.gh, "read", odd)                       # the clash check before the merge only warns; the step fails
    monkeypatch.setattr(merge, "deployer", lambda: lambda a: print("deploying...") or 0)
    assert merge.run_command(args(deploy=True)) == 1
    lines = capsys.readouterr().out.strip().splitlines()
    assert any(line.startswith("could not check the milestones before the merge") for line in lines)
    assert "deploying..." in lines and lines[-1] == f"next: saani release create v1.2.0 --target {'m' * 40} --from-pr 7"


def test_no_release_no_milestone_step(released, monkeypatch):
    monkeypatch.setattr(merge.notes, "release_after_merge", lambda n, sha: None)
    assert merge.run_command(args()) == 0
    assert patches(released, "issues") == [] and patches(released, "milestones") == []


@pytest.mark.parametrize("dry", [False, True])
def test_an_open_milestone_named_after_a_release_that_exists_refuses_the_merge_with_the_fix(released, capsys, dry):
    released.gh.releases = ["v1.1.0", "v1.3.0"]                         # v1.3.0 was renamed by hand to a released version
    assert merge.run_command(args(dry=dry)) == 1
    out = capsys.readouterr().out
    assert "refused: the open milestone v1.3.0 carries the name of a release that exists" in out
    assert "next: rename it to an unreleased version" in out and "move its issues to another milestone" in out
    assert released.gh.written == [] and released.merged == []


def test_without_a_version_file_the_milestones_are_not_read_and_the_merge_says_so(world, monkeypatch, capsys):
    monkeypatch.setattr(world.gh, "read", lambda *cmd: pytest.fail("read"))
    world.gh.pr["body"] = "Closes #4"
    world.gh.issues = {4: ("OPEN", None)}
    assert merge.run_command(args()) == 0
    assert world.gh.written == [("gh", "pr", "merge", "7", "--repo", "acme/webshop", "--merge", "--match-head-commit", SHA)]
    assert "no milestone step: [release] version_file is not set (no version, no milestone to name)" in capsys.readouterr().out
    assert merge.run_command(args(dry=True)) == 0
    assert "dry-run: no milestone step: [release] version_file is not set" in capsys.readouterr().out


def test_an_open_milestone_of_an_older_unchecked_release_does_not_block(released, cfg):
    released.gh.releases = ["v1.1.0", "v1.3.0"]
    cfg.milestones_from = "v1.4.0"                                      # v1.3.0 is before the checked releases
    assert merge.run_command(args()) == 0


@pytest.mark.parametrize("error", [KeyError("number"), TypeError("odd"), RuntimeError("gh"), SystemExit("failed: gh api repos/acme/webshop/milestones\nHTTP 502")])
def test_any_error_reading_the_milestones_before_the_merge_never_blocks_it(released, monkeypatch, capsys, error):
    def boom(*cmd):
        raise error
    monkeypatch.setattr(merge.milestones, "read_milestones", boom)
    assert merge.run_command(args()) == 1                               # merged; the milestone step after it fails the same way
    out = capsys.readouterr().out
    assert "could not check the milestones before the merge" in out and released.gh.written[0][:3] == ("gh", "pr", "merge")
    assert out.strip().splitlines()[-1].startswith("next: saani release create v1.2.0")


def test_a_dry_run_mentions_the_milestone_and_writes_nothing(released, capsys):
    assert merge.run_command(args(dry=True)) == 0
    assert "the milestone v<version>: every issue the merge closes moved into it" in capsys.readouterr().out
    assert released.gh.written == []


def test_close_on_release_is_read_and_must_be_true_or_false():
    from saani import config
    assert config.Config().close_on_release is False
    assert config.from_toml({"release": {"close_on_release": True}}, ".").close_on_release is True
    with pytest.raises(SystemExit, match="close_on_release must be true or false"):
        config.from_toml({"release": {"close_on_release": "yes"}}, ".")
