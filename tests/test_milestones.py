"""saani/milestones.py: every release leaves a closed milestone of its name holding exactly the issues it closed, and `saani doctor` reports
the drift (#193). gh and git are faked; the invented project acme/webshop."""
import argparse
import json
import re

import pytest

from saani import config, doctor, milestones, notes


def ms(*rows):
    """Milestones from (number, title, state) tuples."""
    return [{"number": n, "title": t, "state": s} for n, t, s in rows]


class Io:
    """The milestone step's io over a fake repository: its milestones, releases, issues {n: (STATE, milestone title)}, merged pull requests."""

    def __init__(self, milestones=(), releases=(), issues=None, prs=None, titles=None):
        self.milestones = [dict(m) for m in milestones]
        self.releases = list(releases)
        self.issues = dict(issues or {})
        self.prs = dict(prs or {})                                       # pull request -> {body, base}
        self.pr_reads = []
        self.comments = {}                                               # issue -> its comments' bodies
        self.titles = dict(titles or {})                                 # issue -> title (default "Issue n")
        self.written = []
        self.refuse = None

    def title(self, n):
        return self.titles.get(n, f"Issue {n}")

    def title_of(self, number):
        return next(m["title"] for m in self.milestones if m["number"] == number)

    def read(self, *cmd):
        url = cmd[3] if len(cmd) > 3 else ""
        if "/milestones?" in url:
            return "\n".join(json.dumps(m) for m in self.milestones)
        if "/releases?" in url:
            return "\n".join(self.releases)
        if "/issues?milestone=" in url:
            title = self.title_of(int(re.search(r"milestone=(\d+)", url).group(1)))
            return "\n".join(json.dumps({"number": n, "title": self.title(n)}) for n, (s, t) in sorted(self.issues.items()) if t == title and s == "OPEN")
        if "/issues?state=all" in url:
            return "\n".join(json.dumps({"number": n, "state": s.lower(), "title": self.title(n), "milestone": t}) for n, (s, t) in self.issues.items())
        if "/comments?" in url:                                          # the comments of an issue: ids of those starting with the prefix
            n = int(re.search(r"/issues/(\d+)/comments", url).group(1))
            prefix = re.search(r'startswith\("([^"]*)"\)', cmd[-1]).group(1)
            return "\n".join(str(i) for i, b in enumerate(self.comments.get(n, [])) if b.startswith(prefix))
        if "/pulls/" in cmd[2] and cmd[1] == "api":                      # one REST read per release pull request: its body and base
            number = int(cmd[2].rsplit("/", 1)[1])
            self.pr_reads.append(number)
            if number not in self.prs:
                raise SystemExit(f"failed: gh api {cmd[2]}\nHTTP 404: Not Found")
            return json.dumps(self.prs[number])
        raise AssertionError(cmd)

    def json(self, *cmd):
        if cmd[:3] == ("gh", "issue", "view"):
            if int(cmd[3]) not in self.issues:
                raise SystemExit(f"failed: gh issue view {cmd[3]}\nGraphQL: Could not resolve to an issue or pull request with the number of {cmd[3]}.")
            state, title = self.issues[int(cmd[3])]
            kind = "pull" if int(cmd[3]) >= 100 else "issues"
            return {"state": state, "milestone": {"title": title} if title else None, "url": f"https://github.com/acme/webshop/{kind}/{cmd[3]}"}
        raise AssertionError(cmd)

    def write(self, *cmd):
        if self.refuse and self.refuse in " ".join(cmd):
            raise SystemExit("failed: HTTP 502")
        self.written.append(cmd)
        if cmd[:3] == ("gh", "api", "repos/acme/webshop/milestones"):
            number = max([m["number"] for m in self.milestones], default=0) + 1
            self.milestones.append({"number": number, "title": cmd[cmd.index("-f") + 1].split("=", 1)[1], "state": "open"})
            return str(number)
        if cmd[:4] == ("gh", "api", "-X", "PATCH"):
            number = int(cmd[4].rsplit("/", 1)[1])
            if "/milestones/" in cmd[4]:
                key, value = cmd[cmd.index("-f") + 1].split("=", 1)
                next(m for m in self.milestones if m["number"] == number)[key] = value
            else:
                self.issues[number] = (self.issues[number][0], self.title_of(int(cmd[cmd.index("-F") + 1].split("=", 1)[1])))
        return ""


@pytest.fixture
def released(cfg):
    cfg.version_file = "pkg/__init__.py"
    return cfg


# ---------------------------------------------------------------- the pure functions

def test_a_clash_is_an_open_milestone_named_after_a_release_that_exists():
    known = ms((1, "v1.5.1", "open"), (2, "v1.6.0", "open"), (3, "v1.5.0", "closed"), (4, "Later", "open"))
    assert [m["title"] for m in milestones.clashes(known, ["v1.5.0", "v1.6.0"])] == ["v1.6.0"]
    text = milestones.clash_text(milestones.clashes(known, ["v1.5.0", "v1.6.0"]), "v1.7.0")
    assert "the open milestone v1.6.0 carries the name of a release that exists" in text and "this release is v1.7.0" in text
    assert "carry" in milestones.clash_text(ms((1, "v1", "open"), (2, "v2", "open")))


def test_the_checked_releases_start_at_milestones_from_by_version_and_a_pre_release_is_never_one():
    tags = ["v1.10.0", "v1.4.3", "v1.4.4", "v1.9.0", "nightly", "v1.11.0-rc.1", "v1.9.0b2"]
    assert milestones.checked_tags(tags, "v1.4.4") == ["v1.4.4", "v1.9.0", "v1.10.0"]
    assert milestones.checked_tags(tags) == ["v1.4.3", "v1.4.4", "v1.9.0", "v1.10.0"]


def test_the_clash_has_the_doctor_s_scope():
    """An open milestone named after an older, unchecked release (before milestones_from) or a pre-release blocks nothing."""
    known = ms((1, "v1.2.0", "open"), (2, "v1.5.0", "open"), (3, "v1.6.0-rc.1", "open"))
    tags = ["v1.2.0", "v1.5.0", "v1.6.0-rc.1"]
    assert [m["title"] for m in milestones.clashes(known, tags, "v1.4.4")] == ["v1.5.0"]
    assert [m["title"] for m in milestones.clashes(known, tags)] == ["v1.2.0", "v1.5.0"]


def test_a_release_closed_the_keywords_of_its_commits_and_of_its_pull_requests_into_production():
    subjects = ["Merge pull request #20 from acme/dev", "Merge remote-tracking branch 'origin/dev' into feat/3-x", "Cart total (refs #3)",
                "Merge pull request #21 from acme/feat-9"]
    assert milestones.merged_prs(subjects) == [20, 21]
    messages = ["Merge pull request #20 from acme/dev\n\nRelease v1.1.0", "Cart total\n\nrefs #3", "Import\n\nFixes #8"]
    bodies = {20: {"body": "Notes: closes the door\n\nCloses #1\nCloses #2\nrefs #4", "base": "main"},
              21: {"body": "Closes #9", "base": "dev"}}                                  # into dev: GitHub closes nothing at its merge
    assert milestones.release_issues(messages, bodies, "main") == {1, 2, 8}
    # close_on_release without a deploy: the release closes what the description names with refs too, as `saani merge` does
    assert milestones.release_issues(messages, bodies, "main", refs_close=True) == {1, 2, 4, 8}
    # with `credit`: only the refs issues the release really closed
    assert milestones.release_issues(messages, bodies, "main", refs_close=True, credit=lambda n: False) == {1, 2, 8}
    assert milestones.release_issues(messages, bodies, "main", refs_close=True, credit=lambda n: n == 4) == {1, 2, 4, 8}


def test_an_issue_landed_in_the_last_release_that_closed_it():
    assert milestones.landings([("v1.0.0", {1, 2}), ("v1.1.0", {1, 3})]) == {1: "v1.1.0", 2: "v1.0.0", 3: "v1.1.0"}


def test_drift_finds_each_case():
    tags = ["v1.0.0", "v1.1.0", "v1.2.0", "v1.3.0", "v1.4.0"]
    known = ms((1, "v1.1.0", "open"), (2, "v1.2.0", "open"), (3, "v1.3.0", "closed"), (4, "Later", "open"), (5, "v1.5.0", "open"))
    issues = {10: {"state": "closed", "milestone": "Later"},                  # closed in v1.1.0 from Later: move
              11: {"state": "closed", "milestone": "v1.1.0"},
              12: {"state": "open", "milestone": "v1.2.0"},                   # v1.2.0 is open and holds unreleased work: listed
              13: {"state": "open", "milestone": "v1.3.0"},                   # a closed release milestone with an open issue: listed
              14: {"state": "closed", "milestone": None},                     # closed in v1.0.0, before milestones_from: not checked
              15: {"state": "open", "milestone": "v1.5.0"}}
    landed = {10: "v1.1.0", 11: "v1.1.0"}
    found = milestones.drift(tags, known, issues, landed, since="v1.1.0")
    texts = [f["text"] for f in found]
    assert [f["fix"] for f in found] == [("create", "v1.4.0"), ("move", 10, "v1.1.0"), ("close", "v1.1.0"), None, None]
    assert texts[0] == "the release v1.4.0 has no milestone v1.4.0"
    assert texts[1] == "#10 was closed by the release v1.1.0, yet its milestone is Later"
    assert texts[2] == "the milestone v1.1.0 is still open, yet its release exists"
    assert "the open milestone v1.2.0 is named after the release v1.2.0 and holds open issues (#12)" in texts[3]
    assert "the closed milestone v1.3.0 holds open issues (#13)" in texts[4]
    assert milestones.drift(tags, known, issues, landed, since="v1.5.0") == []


def test_the_open_live_checks_issue_of_a_release_is_no_drift():
    """The Far Outpost: an open "Live checks ..." issue stays in its release's milestone after the merge, by design."""
    issues = {1: {"state": "open", "milestone": "v1.0.0", "title": "Live checks v1.0.0"}}
    assert milestones.drift(["v1.0.0"], ms((1, "v1.0.0", "closed")), issues, {}) == []
    assert [f["fix"] for f in milestones.drift(["v1.0.0"], ms((1, "v1.0.0", "open")), issues, {})] == [("close", "v1.0.0")]


def test_a_planned_milestone_that_shipped_under_another_version_is_renamed():
    """A milestone v1.5.1 (a planned patch) shipped as v1.6.0: it holds only issues closed in v1.6.0, so it becomes v1.6.0; its issues
    need no move."""
    known = ms((1, "v1.5.1", "open"), (2, "Later", "open"))
    issues = {1: {"state": "closed", "milestone": "v1.5.1"}, 2: {"state": "closed", "milestone": "v1.5.1"}, 3: {"state": "closed", "milestone": "Later"},
              4: {"state": "open", "milestone": "Later"}}
    found = milestones.drift(["v1.6.0"], known, issues, {1: "v1.6.0", 2: "v1.6.0", 3: "v1.6.0"})
    assert [f["fix"] for f in found] == [("rename", 1, "v1.5.1", "v1.6.0"), ("move", 3, "v1.6.0")]
    issues[5] = {"state": "open", "milestone": "v1.5.1"}                      # unreleased work in it: no rename, a new milestone
    assert [f["fix"] for f in milestones.drift(["v1.6.0"], known, issues, {1: "v1.6.0", 2: "v1.6.0", 3: "v1.6.0"})][0] == ("create", "v1.6.0")


@pytest.mark.parametrize("title", ["Later", "Next", "Sprint 12", "v1.6", "2026-12"])
def test_only_a_milestone_titled_like_a_version_is_ever_renamed(title):
    issues = {1: {"state": "closed", "milestone": title}}
    found = milestones.drift(["v1.6.0"], ms((1, title, "open")), issues, {1: "v1.6.0"})
    assert [f["fix"] for f in found] == [("create", "v1.6.0"), ("move", 1, "v1.6.0")]


def test_render_says_in_line_or_lists_the_warnings():
    assert milestones.render([], "v1.4.4") == "releases and milestones (the releases from v1.4.4): in line"
    text = milestones.render([{"text": "a", "fix": None}], "", ["v2.0.0"])
    assert text.splitlines()[0].startswith("releases and milestones: 1 warning") and "  - a" in text and "v2.0.0" in text


# ---------------------------------------------------------------- the fix

def test_apply_makes_the_safe_moves_and_lists_the_rest():
    io = Io(ms((1, "v1.5.1", "open"), (2, "v1.1.0", "open"), (3, "Later", "open")),
            issues={7: ("CLOSED", "Later"), 8: ("CLOSED", "Later"), 9: ("OPEN", "v1.2.0")})
    found = [{"text": "missing", "fix": ("create", "v1.4.0")}, {"text": "rename", "fix": ("rename", 1, "v1.5.1", "v1.6.0")},
             {"text": "move", "fix": ("move", 7, "v1.4.0")}, {"text": "move", "fix": ("move", 8, "v1.1.0")},
             {"text": "open", "fix": ("close", "v1.1.0")}, {"text": "listed", "fix": None}]
    done, left = milestones.apply(io, found, io.milestones)
    assert {m["title"]: m["state"] for m in io.milestones} == {"v1.6.0": "closed", "v1.1.0": "closed", "Later": "open", "v1.4.0": "closed"}
    assert io.issues[7][1] == "v1.4.0" and io.issues[8][1] == "v1.1.0"
    assert "renamed the milestone v1.5.1 to v1.6.0" in done and "moved #7 into the milestone v1.4.0" in done
    assert [f["text"] for f in left] == ["listed"]


def test_apply_in_a_dry_run_writes_nothing_and_a_refused_write_is_left():
    io = Io(ms((2, "v1.1.0", "open")), issues={8: ("CLOSED", None)})
    found = [{"text": "move", "fix": ("move", 8, "v1.1.0")}, {"text": "open", "fix": ("close", "v1.1.0")}]
    done, left = milestones.apply(io, found, io.milestones, dry=True)
    assert io.written == [] and done == ["would move #8 into the milestone v1.1.0", "would close the milestone v1.1.0"] and left == []
    io.refuse = "issues/8"
    done, left = milestones.apply(io, found, io.milestones)
    assert done == ["closed the milestone v1.1.0"] and "not fixed" in left[0]["text"]


# ---------------------------------------------------------------- the step after a release (release create)

def test_after_release_moves_only_closed_issues_with_only_closed_and_never_a_pull_request(released, capsys):
    io = Io(ms((1, "Later", "open")), issues={3: ("CLOSED", "Later"), 4: ("OPEN", "Later"), 100: ("MERGED", None), 5: ("CLOSED", "v1.0.0")})
    io.milestones.append({"number": 2, "title": "v1.0.0", "state": "open"})
    assert milestones.after_release(io, "v1.0.0", [3, 4, 100, 5], only_closed=True) == []
    assert io.issues[3][1] == "v1.0.0" and io.issues[4][1] == "Later" and io.milestones[1]["state"] == "closed"
    out = capsys.readouterr().out
    assert "moved #3 into the milestone v1.0.0 (from Later)" in out and "#100" not in out and "#5 into" not in out


def test_an_issue_number_that_cannot_be_read_is_skipped_with_a_warning(released, capsys):
    io = Io(ms((1, "v1.0.0", "open")), issues={3: ("CLOSED", None)})
    assert milestones.after_release(io, "v1.0.0", [3, 9999]) == []
    out = capsys.readouterr().out
    assert "warning: #9999 skipped, it cannot be read (GraphQL: Could not resolve to an issue" in out
    assert io.issues[3][1] == "v1.0.0" and io.milestones[0]["state"] == "closed"


def release_gh(io, pr_body="Closes #3\nrefs #4"):
    """notes.gh over the Io above, plus what `release create --from-pr` reads."""
    def gh(*args):
        cmd = ("gh", *args)
        if args[:2] == ("pr", "view"):
            return json.dumps({"body": pr_body, "commits": []})
        if args[:2] == ("release", "view"):
            return json.dumps({"tagName": args[2]})                     # the release exists: only its notes are edited
        if args[:2] == ("release", "edit"):
            return ""
        if args[:2] == ("issue", "view"):                                # the notes' read, or the milestone step's
            if "milestone" in args[-1]:
                return json.dumps(io.json(*cmd))
            return json.dumps({"number": int(args[2]), "title": "T", "state": "CLOSED", "body": "", "labels": [], "comments": [],
                               "url": f"https://github.com/acme/webshop/issues/{args[2]}"})
        if args[:2] == ("api", "--paginate"):
            return "" if "issues?state=all" in args[2] else io.read(*cmd)     # the issue Types: none
        if args[:2] == ("api", "-X") or (args[0] == "api" and args[1].endswith("/milestones")):
            return io.write(*cmd) or ""
        raise AssertionError(args)
    return gh


def create(*argv):
    p = argparse.ArgumentParser()
    notes.add_parsers(p.add_subparsers(dest="cmd"))
    args = p.parse_args(["release", "create", *argv])
    return args.run(args)


def test_release_create_puts_the_closed_issues_of_a_pull_request_into_the_milestone_and_closes_it(released, monkeypatch, tmp_path, capsys):
    io = Io(ms((1, "v1.0.0", "open"), (2, "Later", "open")), issues={3: ("CLOSED", "Later"), 4: ("CLOSED", "Later")})
    monkeypatch.setattr(notes, "gh", release_gh(io))
    monkeypatch.setattr(notes, "git", lambda *a: None)
    assert create("1.0.0", "--from-pr", "9") == 0
    assert io.issues[3][1] == io.issues[4][1] == "v1.0.0" and io.milestones[0]["state"] == "closed"   # refs #4 closed by the release too
    text = tmp_path / "n.md"
    text.write_text("## Notes\n\n- #4 T\n- #3 T: x #12\n", encoding="utf-8")
    io = Io(ms((2, "Later", "open")), issues={3: ("CLOSED", "Later"), 4: ("OPEN", "Later")})
    monkeypatch.setattr(notes, "gh", release_gh(io))
    assert create("v1.1.0", "--notes-file", str(text)) == 0
    assert io.issues == {3: ("CLOSED", "v1.1.0"), 4: ("OPEN", "Later")}
    assert io.milestones[-1] == {"number": 3, "title": "v1.1.0", "state": "closed"}
    assert "created the milestone v1.1.0" in capsys.readouterr().out


def test_release_create_skips_an_issue_number_that_cannot_be_read(released, monkeypatch, tmp_path, capsys):
    io = Io(ms((1, "v1.0.0", "open")), issues={3: ("CLOSED", None)})
    monkeypatch.setattr(notes, "gh", release_gh(io))
    text = tmp_path / "n.md"
    text.write_text("- #3 T\n- #9999 a typo\n", encoding="utf-8")
    assert create("1.0.0", "--notes-file", str(text)) == 0
    assert io.issues[3][1] == "v1.0.0" and io.milestones[0]["state"] == "closed"
    assert "#9999 skipped" in capsys.readouterr().out


def test_release_create_without_a_version_file_says_there_is_no_milestone_step(monkeypatch, tmp_path, capsys):
    io = Io()
    monkeypatch.setattr(notes, "gh", release_gh(io))
    text = tmp_path / "n.md"
    text.write_text("- #3 T\n", encoding="utf-8")
    assert create("1.0.0", "--notes-file", str(text)) == 0
    assert milestones.NO_VERSION in capsys.readouterr().out and io.written == []


def test_a_failing_milestone_step_of_release_create_says_the_release_is_done(released, monkeypatch, tmp_path):
    io = Io(ms((1, "v1.0.0", "open")), issues={3: ("CLOSED", None)})
    io.refuse = "milestones/1"
    monkeypatch.setattr(notes, "gh", release_gh(io))
    text = tmp_path / "n.md"
    text.write_text("- #3 T\n", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        create("1.0.0", "--notes-file", str(text))
    assert "the release v1.0.0 is done; its milestone step failed" in str(e.value) and "run this command again" in str(e.value)


# ---------------------------------------------------------------- saani doctor

def git_with(ranges, seen=None):
    """git over named ranges of (message, on the first-parent line) commits: `log --format=%B%x1e <span>` gives every message; `log
    --first-parent --merges --format=%s <span>` the subjects of the first-parent merges."""
    def git(*a):
        if seen is not None:
            seen.append(a)
        if a[0] == "fetch":
            return ""
        tag = next(x for x in a if x.startswith("refs/tags/")).removeprefix("refs/tags/")
        if tag not in ranges:
            return None
        if "--first-parent" in a:
            return "\n".join(m.splitlines()[0] for m, fp in ranges[tag] if fp and m.startswith("Merge "))
        return "".join(f"{m}\x1e\n" for m, _ in ranges[tag])
    return git


RANGES = {"v1.0.0": [],
          "v1.1.0": [("Merge pull request #50 from acme/dev\n\nRelease v1.1.0", True),
                     ("Merge pull request #60 from acme/feat-2\n\nCart, into dev", False),          # into dev: never read
                     ("Cart (refs #1)\n\nrefs #1", False)],
          "v1.2.0": [("Merge pull request #51 from acme/dev\n\nRelease v1.2.0", True)]}


def drifted():
    prs = {50: {"body": "Closes #1\nCloses #2", "base": "main"}, 51: {"body": "Closes #3\nrefs #4", "base": "main"}}
    return Io(ms((1, "v1.1.0", "open"), (2, "Later", "open")), ["v1.0.0", "v1.1.0", "v1.2.0"],
              {1: ("CLOSED", "v1.1.0"), 2: ("CLOSED", "Later"), 3: ("CLOSED", None), 4: ("OPEN", "Later")}, prs)


def test_the_doctor_reads_each_release_range_from_git_and_only_its_pull_requests_bodies(released):
    released.milestones_from = "v1.1.0"
    io, seen = drifted(), []
    milestones.doctor(io=io, git=git_with(RANGES, seen))
    logs = [a for a in seen if a[0] == "log"]
    assert [a[-2:] for a in logs] == [("refs/tags/v1.1.0", "^refs/tags/v1.0.0")] * 2 + [("refs/tags/v1.2.0", "^refs/tags/v1.1.0")] * 2
    assert all("--first-parent" in a and "--merges" in a for a in logs[1::2])
    assert io.pr_reads == [50, 51]                                       # one REST read per release pull request; #60 (into dev) never


def test_the_doctor_reports_the_drift_as_a_warning(released, capsys):
    released.milestones_from = "v1.1.0"
    io = drifted()
    milestones.doctor(io=io, git=git_with(RANGES))
    out = capsys.readouterr().out
    assert "releases and milestones (the releases from v1.1.0): 4 warnings" in out
    assert "the release v1.2.0 has no milestone v1.2.0" in out and "#2 was closed by the release v1.1.0" in out
    assert "#3 was closed by the release v1.2.0" in out and "saani doctor --fix-milestones` makes the safe moves" in out
    assert "the milestone v1.1.0 is still open, yet its release exists" in out and io.written == []


def test_with_close_on_release_and_no_deploy_a_refs_issue_counts_as_closed_by_the_release(released, capsys):
    """`saani merge` closes the issues the release pull request names with refs (close_on_release): the doctor agrees."""
    io = drifted()
    io.issues[4] = ("CLOSED", "Later")                                  # PR #51 names it with refs; the release closed it
    io.comments[4] = ["Released in v1.2.0 (pull request #51). The release is this project's deploy, so the issue is closed."]
    milestones.doctor(io=io, git=git_with(RANGES))
    assert "#4 was closed" not in capsys.readouterr().out
    released.close_on_release = True
    milestones.doctor(io=io, git=git_with(RANGES))
    assert "#4 was closed by the release v1.2.0, yet its milestone is Later" in capsys.readouterr().out
    released.deploy_command = ["deploy.sh"]                              # with a deploy the release closes nothing itself
    milestones.doctor(io=io, git=git_with(RANGES))
    assert "#4 was closed" not in capsys.readouterr().out


def test_with_close_on_release_a_refs_issue_left_open_with_work_left_is_not_expected_in_the_release_milestone(released, capsys):
    """The merge leaves a refs issue with work left open and out of the milestone: the doctor says nothing of it."""
    released.close_on_release = True
    io = drifted()
    io.issues[4] = ("OPEN", "Later")
    milestones.doctor(io=io, git=git_with(RANGES))
    out = capsys.readouterr().out
    assert "#4" not in out.replace("#40", "")


def test_a_refs_issue_left_open_by_the_release_and_closed_by_hand_later_is_no_drift(released, capsys):
    """The release left #4 open (no "Released in" comment); the owner closed it by hand afterwards: not in the release's milestone, no finding."""
    released.close_on_release = True
    io = drifted()
    io.issues[4] = ("CLOSED", "Later")
    io.comments[4] = ["Released in v1.1.0 (pull request #50). ..."]       # an older release's comment is no proof for v1.2.0
    milestones.doctor(io=io, git=git_with(RANGES))
    out = capsys.readouterr().out
    assert "#4 was closed" not in out
    milestones.doctor(fix=True, io=io, git=git_with(RANGES))
    assert io.issues[4] == ("CLOSED", "Later")                           # --fix-milestones never moves it


def test_the_doctor_fix_makes_the_safe_moves_and_a_dry_run_only_prints_them(released, capsys):
    io = drifted()
    git = git_with(RANGES)
    milestones.doctor(fix=True, dry=True, io=io, git=git)
    assert io.written == [] and "would create the milestone v1.2.0" in capsys.readouterr().out
    milestones.doctor(fix=True, io=io, git=git)
    assert {m["title"]: m["state"] for m in io.milestones} == {"v1.1.0": "closed", "Later": "open", "v1.0.0": "closed", "v1.2.0": "closed"}
    assert io.issues[2][1] == "v1.1.0" and io.issues[3][1] == "v1.2.0" and io.issues[4] == ("OPEN", "Later")
    capsys.readouterr()
    milestones.doctor(io=io, git=git)
    assert "releases and milestones: in line" in capsys.readouterr().out


def test_a_tag_git_cannot_read_is_said_and_its_issues_are_not_checked(released, capsys):
    milestones.doctor(io=drifted(), git=git_with({k: v for k, v in RANGES.items() if k != "v1.2.0"}))
    out = capsys.readouterr().out
    assert "git could not read the release v1.2.0" in out and "#3 was closed" not in out


def test_a_release_pull_request_that_cannot_be_read_is_skipped_and_named_and_the_check_goes_on(released, capsys):
    io = drifted()
    del io.prs[51]
    milestones.doctor(io=io, git=git_with(RANGES))
    out = capsys.readouterr().out
    assert "the pull request #51 could not be read: the issues its description closed are not checked" in out
    assert "#2 was closed by the release v1.1.0" in out and "#3 was closed" not in out and "not checked, GitHub" not in out


def test_without_a_version_file_the_doctor_says_it_checks_nothing(capsys):
    milestones.doctor(io=Io(), git=lambda *a: pytest.fail("git"))
    assert "releases and milestones: not checked, [release] version_file is not set" in capsys.readouterr().out


def test_a_read_that_fails_never_fails_the_doctor(released, capsys, monkeypatch):
    io = Io()
    monkeypatch.setattr(io, "read", lambda *cmd: (_ for _ in ()).throw(SystemExit("gh: HTTP 502")))
    milestones.doctor(io=io, git=lambda *a: "")
    assert "releases and milestones: not checked, GitHub or git could not be read: gh: HTTP 502" in capsys.readouterr().out


def test_the_doctor_command_prints_the_section_after_the_list_and_keeps_its_exit_code(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(milestones, "doctor", lambda fix=False, dry=False: seen.append((fix, dry)) or print("releases and milestones: x"))
    assert doctor.cmd_doctor(type("A", (), {"json": False})()) == 0
    assert seen == [(False, False)] and capsys.readouterr().out.rstrip().endswith("releases and milestones: x")
    assert doctor.cmd_doctor(type("A", (), {"json": True})()) == 0 and json.loads(capsys.readouterr().out) == [] and len(seen) == 1
    monkeypatch.setattr(milestones, "doctor", lambda **k: (_ for _ in ()).throw(KeyError("number")))
    assert doctor.cmd_doctor(type("A", (), {"json": False})()) == 0
    assert "releases and milestones: not checked (KeyError" in capsys.readouterr().out


def doctor_args(*argv):
    p = argparse.ArgumentParser()
    doctor.add_parsers(p.add_subparsers(dest="cmd"))
    return p.parse_args(["doctor", *argv])


def test_fix_only_reports_the_milestones_and_fix_milestones_moves_them(monkeypatch):
    """The auto run's `--fix` never writes a milestone; the owner's `--fix-milestones` is the only flag that does."""
    from saani import history
    seen = []
    monkeypatch.setattr(history, "run", lambda args: seen.append("profiles") or 1)
    monkeypatch.setattr(milestones, "doctor", lambda fix=False, dry=False: seen.append(("milestones", fix, dry)))
    assert doctor.cmd_doctor(doctor_args("--fix", "--dry-run")) == 1 and seen == ["profiles", ("milestones", False, True)]
    seen.clear()
    assert doctor.cmd_doctor(doctor_args("--fix")) == 1 and seen == ["profiles", ("milestones", False, False)]
    seen.clear()
    assert doctor.cmd_doctor(doctor_args("--fix", "4")) == 1 and seen == ["profiles"]
    seen.clear()
    assert doctor.cmd_doctor(doctor_args("--fix-milestones", "--dry-run")) == 0 and seen == [("milestones", True, True)]   # the list is clean
    seen.clear()
    assert doctor.cmd_doctor(doctor_args("--fix", "--fix-milestones")) == 1 and seen == ["profiles", ("milestones", True, False)]


@pytest.mark.parametrize("argv, words", [(("--fix-milestones", "4"), "not on issue numbers"), (("--dry-run",), "--dry-run goes with"),
                                         (("--json", "--fix-milestones"), "--json lists the issues")])
def test_fix_milestones_refusals(argv, words):
    with pytest.raises(SystemExit, match=words):
        doctor.cmd_doctor(doctor_args(*argv))


# ---------------------------------------------------------------- the setting

def test_milestones_from_is_read_and_must_be_a_tag():
    assert config.Config().milestones_from == ""
    assert config.from_toml({"release": {"milestones_from": "v1.4.4"}}, ".").milestones_from == "v1.4.4"
    assert config.from_toml({"release": {"milestones_from": ""}}, ".").milestones_from == ""
    assert config.from_toml({"release": {"milestones_from": "1.2.3"}}, ".").milestones_from == "1.2.3"
    for bad in ("latest", 144, "v1.4.4; rm", "v1.4", "v1.3.0-rc.1", "v1.3.0+build"):
        with pytest.raises(SystemExit, match="milestones_from must be a release tag"):
            config.from_toml({"release": {"milestones_from": bad}}, ".")


def test_an_outage_while_moving_an_issue_fails_the_step_instead_of_skipping_it(monkeypatch):
    class Down:
        def json(self, *cmd):
            if cmd[:3] == ("gh", "issue", "view"):
                raise SystemExit(f"failed: gh issue view {cmd[3]}\nHTTP 502: Bad Gateway")
            return []
        def read(self, *cmd):
            return ""
        def write(self, *cmd):
            raise AssertionError("nothing is written during an outage")
    monkeypatch.setattr(milestones, "read_milestones", lambda io: [{"number": 7, "title": "v1.0.0", "state": "open"}])
    with pytest.raises(SystemExit, match="502"):
        milestones.after_release(Down(), "v1.0.0", [3])
