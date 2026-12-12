"""saani release pr (saani/notes.py): the integration -> production pull request, made by a script; gh and git are faked."""
import argparse
import dataclasses
import json

import pytest

from saani import config, notes

GLANCE_YES = "## At a glance\n| Field | Value |\n|---|---|\n| Auto | ✅ Yes (small) |\n\n## Result\nThe cart shows the total. More."
GLANCE_PARTLY = "## At a glance\n| Field | Value |\n|---|---|\n| Auto | 🟡 Partly: the owner checks it |\n\n## Result\nThe mail is sent."


class Fake:
    def __init__(self, open_pr=None, versions=("1.3.0", "1.2.0"), milestones=("v1.3", "v1.3"), known=(), releases=()):
        self.open_pr, self.versions, self.calls, self.body = open_pr, versions, [], None
        self.milestones = milestones
        self.parents, self.parent_reads = [], 0
        self.issues = {1: ("OPEN", GLANCE_YES, milestones[0]), 2: ("OPEN", GLANCE_PARTLY, milestones[1]), 3: ("CLOSED", GLANCE_YES, None)}
        self.known = [dict(m) for m in known]                            # the repository's milestones {number, title, state}
        self.releases = list(releases)                                   # the tags of its releases
        self.moved = {}                                                  # issue -> the milestone number it was put in

    def writes(self):
        return [c for c in self.calls if c[:2] in (("pr", "create"), ("pr", "edit")) or c[:3] == ("api", "-X", "PATCH")
                or (c[0] == "api" and c[1].endswith("/milestones"))]

    def milestone_call(self, args):
        if args[:2] == ("api", "--paginate") and "/milestones?" in args[2]:
            return "".join(json.dumps(m) + "\n" for m in self.known)
        if args[:2] == ("api", "--paginate") and "/releases?" in args[2]:
            return "".join(f"{t}\n" for t in self.releases)
        if args[0] == "api" and args[1].endswith("/milestones"):         # create
            number = max([m["number"] for m in self.known], default=0) + 1
            self.known.append({"number": number, "title": args[args.index("-f") + 1].split("=", 1)[1], "state": "open"})
            return f"{number}\n"
        if args[:3] == ("api", "-X", "PATCH") and "/issues/" in args[3]:
            self.moved[int(args[3].rsplit("/", 1)[1])] = int(args[args.index("-F") + 1].split("=", 1)[1])
            return ""
        if args[:3] == ("api", "-X", "PATCH") and "/milestones/" in args[3]:
            key, value = args[args.index("-f") + 1].split("=", 1)
            next(m for m in self.known if m["number"] == int(args[3].rsplit("/", 1)[1]))[key] = value
            return ""
        return None

    def __call__(self, *args):
        self.calls.append(args)
        answer = self.milestone_call(args)
        if answer is not None:
            return answer
        if args[0] == "api" and args[1] == "-H":
            ref = args[3].rsplit("ref=", 1)[1]
            version = self.versions[0] if ref == "dev" else self.versions[1]
            return "" if version is None else f'version = "{version}"\n'
        if args[:2] == ("issue", "view"):
            state, body, milestone = self.issues[int(args[2])]
            return json.dumps({"number": int(args[2]), "title": f"Issue {args[2]}", "state": state, "body": body, "labels": [], "comments": [],
                               "milestone": {"title": milestone} if milestone else None, "url": f"https://github.com/acme/webshop/issues/{args[2]}"})
        if args[:2] == ("api", "--paginate") and "sub_issues_summary" in args[-1]:
            self.parent_reads += 1
            return "".join(f"{n}\n" for n in self.parents)
        if args[:2] == ("api", "--paginate"):
            return "1\tFeature\n2\tFeature\n3\tBug\n"
        if args[:2] == ("pr", "list"):
            return json.dumps([{"number": self.open_pr, "url": "u"}] if self.open_pr else [])
        if args[:2] in (("pr", "create"), ("pr", "edit")):
            self.body = open(args[args.index("--body-file") + 1], encoding="utf-8").read()
            return "https://github.com/acme/webshop/pull/9\n"
        raise AssertionError(args)


LOG = ("a" * 40 + "\x1fCart total\x1fCart total\n\nrefs #1\x1e" + "b" * 40 + "\x1fMail\x1fMail\n\nrefs #2\x1e"
       + "c" * 40 + "\x1fDone one\x1fDone one\n\nrefs #3\x1e")


@pytest.fixture
def world(monkeypatch):
    def make(**kw):
        fake = Fake(**kw)
        monkeypatch.setattr(notes, "gh", fake)
        monkeypatch.setattr(notes, "git", lambda *a: "" if a[0] == "fetch" else LOG)
        config.use(dataclasses.replace(config.current(), version_file="saani/__init__.py"))
        return fake
    return make


def run(*argv):
    p = argparse.ArgumentParser()
    notes.add_parsers(p.add_subparsers(dest="cmd"))
    args = p.parse_args(["release", "pr", *argv])
    return args.run(args)


def test_opens_the_pull_request_with_notes_and_closes_and_refs_lines(world, capsys):
    fake = world()
    assert run() == 0
    create = next(c for c in fake.calls if c[:2] == ("pr", "create"))
    assert create[create.index("--title") + 1] == "Release v1.3.0"
    assert create[create.index("--milestone") + 1] == "v1.3.0"                # the release's milestone (#193), not a planned one
    assert create[create.index("--base") + 1] == "main" and create[create.index("--head") + 1] == "dev"
    assert fake.body.startswith("## Release notes\n")
    assert "- #1 Issue 1: The cart shows the total." in fake.body
    assert fake.body.rstrip().endswith("Closes #1\nrefs #2")                  # the closed #3 is left out; Partly: refs only
    assert "#3" not in fake.body
    assert "opened https://github.com/acme/webshop/pull/9" in capsys.readouterr().out


def test_updates_the_open_pull_request_and_never_opens_a_second(world):
    fake = world(open_pr=7)
    assert run() == 0
    assert not any(c[:2] == ("pr", "create") for c in fake.calls)
    edit = next(c for c in fake.calls if c[:2] == ("pr", "edit"))
    assert edit[2] == "7" and edit[edit.index("--title") + 1] == "Release v1.3.0"


def without_version_file():
    config.use(dataclasses.replace(config.current(), version_file=""))


def test_no_milestone_when_the_issues_do_not_share_one(world):
    """Without `[release] version_file` there is no release milestone: the pull request gets the one its issues share, as before #193."""
    fake = world(milestones=("v1.3", "v1.4"))
    without_version_file()
    run()
    assert "--milestone" not in next(c for c in fake.calls if c[:2] == ("pr", "create"))
    fake = world()
    without_version_file()
    run()
    create = next(c for c in fake.calls if c[:2] == ("pr", "create"))
    assert create[create.index("--milestone") + 1] == "v1.3" and fake.moved == {} and fake.known == []


@pytest.mark.parametrize("versions", [("1.2.0", "1.2.0"), ("1.2.0", "1.10.0"), (None, "1.2.0")])
def test_refuses_unless_the_version_is_higher_than_productions(world, versions):
    fake = world(versions=versions)
    with pytest.raises(SystemExit) as e:
        run()
    assert "next:" in str(e.value)
    assert not any(c[:2] in (("pr", "create"), ("pr", "edit")) for c in fake.calls)


@pytest.mark.parametrize("new,old,ok", [("1.3.0", "1.3.0-rc.1", True), ("1.3.0-rc.2", "1.3.0-rc.1", True), ("1.3.0rc1", "1.3.0", False),
                                        ("1.3.0", "1.3", False), ("1.3", "1.3.0", False), ("1.3.1", "1.3", True),
                                        ("1.3.0+build5", "1.3.0", False), ("1.3.0-rc.1", "1.3.0-rc.1", False), ("1.10.0", "1.9.0", True)])
def test_version_order(new, old, ok):
    assert (notes.version_key(new) > notes.version_key(old)) is ok


def test_updating_sets_or_removes_the_milestone(world):
    fake = world(open_pr=7)
    without_version_file()
    run()
    edit = next(c for c in fake.calls if c[:2] == ("pr", "edit"))
    assert edit[edit.index("--milestone") + 1] == "v1.3" and "--remove-milestone" not in edit
    fake = world(open_pr=7, milestones=("v1.3", "v1.4"))
    without_version_file()
    run()
    edit = next(c for c in fake.calls if c[:2] == ("pr", "edit"))
    assert "--remove-milestone" in edit and "--milestone" not in edit
    fake = world(open_pr=7, milestones=("v1.3", "v1.4"))                     # with a version: always the release's milestone
    run()
    edit = next(c for c in fake.calls if c[:2] == ("pr", "edit"))
    assert edit[edit.index("--milestone") + 1] == "v1.3.0" and "--remove-milestone" not in edit


def test_a_version_compares_by_its_numbers(world):
    world(versions=("1.10.0", "1.9.0"))
    assert run("--dry-run") == 0


def test_without_version_file_there_is_no_check_and_it_says_so(world, capsys):
    world(versions=("1.2.0", "1.2.0"))
    config.use(dataclasses.replace(config.current(), version_file=""))
    assert run("--dry-run") == 0
    out = capsys.readouterr().out
    assert "no version check: [release] version_file is not set" in out
    assert "title: Release: dev to main" in out
    assert "no milestone step: [release] version_file is not set (no version, no milestone to name)" in out


def test_dry_run_prints_and_writes_nothing(world, capsys):
    fake = world(open_pr=7)
    assert run("--dry-run") == 0
    out = capsys.readouterr().out
    assert "title: Release v1.3.0" in out and "issues: #1, #2" in out and "Closes #1" in out and "refs #2" in out
    assert not any(c[:2] in (("pr", "create"), ("pr", "edit")) for c in fake.calls)
    assert fake.writes() == []


def test_nothing_to_release_is_refused(world, monkeypatch):
    world()
    monkeypatch.setattr(notes, "git", lambda *a: "")
    with pytest.raises(SystemExit) as e:
        run()
    assert "nothing to release" in str(e.value)


# ---------------------------------------------------------------- the release's milestone (#193)

def test_the_milestone_of_the_version_is_created_and_the_issues_the_pull_request_closes_move_into_it(world, capsys):
    fake = world(known=[{"number": 1, "title": "v1.3", "state": "open"}])
    assert run() == 0
    made = next(m for m in fake.known if m["title"] == "v1.3.0")
    assert made["state"] == "open" and fake.moved == {1: made["number"]}      # Closes #1 moves; refs #2 keeps its milestone
    out = capsys.readouterr().out
    assert "created the milestone v1.3.0 (open)" in out and "moved #1 into the milestone v1.3.0 (from v1.3)" in out
    create = next(c for c in fake.calls if c[:2] == ("pr", "create"))
    assert create[create.index("--milestone") + 1] == "v1.3.0"
    assert fake.calls.index(next(c for c in fake.calls if c[0] == "api" and c[1].endswith("/milestones"))) < fake.calls.index(create)


def test_the_dry_run_prints_the_moves_and_writes_nothing(world, capsys):
    fake = world()
    assert run("--dry-run") == 0
    out = capsys.readouterr().out
    assert "milestone: v1.3.0" in out and "would create the milestone v1.3.0" in out
    assert "would move #1 into the milestone v1.3.0 (from v1.3)" in out and "#2 into" not in out
    assert fake.writes() == [] and fake.moved == {} and fake.known == []


def test_an_issue_already_in_the_open_milestone_is_not_moved_and_nothing_is_created(world, capsys):
    fake = world(milestones=("v1.3.0", "Later"), known=[{"number": 4, "title": "v1.3.0", "state": "open"}])
    assert run() == 0
    assert fake.moved == {} and len(fake.known) == 1
    assert "created the milestone" not in capsys.readouterr().out


def test_a_closed_milestone_of_an_unreleased_version_is_reopened(world, capsys):
    fake = world(known=[{"number": 4, "title": "v1.3.0", "state": "closed"}])
    assert run() == 0
    assert fake.known[0]["state"] == "open" and fake.moved == {1: 4}
    assert "reopened the milestone v1.3.0" in capsys.readouterr().out


@pytest.mark.parametrize("dry", [False, True])
def test_an_open_milestone_named_after_a_release_that_exists_is_refused_with_the_fix(world, dry):
    fake = world(known=[{"number": 2, "title": "v1.2.0", "state": "open"}], releases=["v1.2.0"])
    with pytest.raises(SystemExit) as e:
        run(*(["--dry-run"] if dry else []))
    text = str(e.value)
    assert text.startswith("saani release pr: the open milestone v1.2.0 carries the name of a release that exists")
    assert "never reused" in text and "next: rename it" in text and "move its issues" in text and "v1.3.0" in text
    assert fake.writes() == []


@pytest.mark.parametrize("state", ["closed", "open"])
def test_the_milestone_of_a_version_already_released_is_never_reopened_or_reused(world, state):
    fake = world(known=[{"number": 4, "title": "v1.3.0", "state": state}], releases=["v1.3.0"])
    with pytest.raises(SystemExit) as e:
        run()
    assert "the release v1.3.0 already exists" in str(e.value) and "next: bump the version" in str(e.value)
    assert fake.writes() == [] and fake.known[0]["state"] == state


def test_an_open_milestone_of_an_older_unchecked_release_does_not_block(world):
    fake = world(known=[{"number": 2, "title": "v1.0.0", "state": "open"}], releases=["v1.0.0"])
    config.use(dataclasses.replace(config.current(), milestones_from="v1.2.0"))
    assert run() == 0 and fake.moved == {1: 3}


def test_a_closed_milestone_of_a_release_is_no_clash(world):
    fake = world(known=[{"number": 2, "title": "v1.2.0", "state": "closed"}], releases=["v1.2.0"])
    assert run() == 0 and fake.moved == {1: 3}
