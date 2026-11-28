"""The Archive is the release record (#147): the server reads the project's GitHub releases and the issues of each release's milestone,
serves them as `releases` (and in the kanban's Done column), and the map draws them. The invented project acme/webshop; no gh."""
import json
import pathlib

import pytest

from saani import board_server as fp
from saani import config

ROOT = pathlib.Path(__file__).resolve().parents[1]
REPO = "acme/webshop"


@pytest.fixture(autouse=True)
def cfg(monkeypatch):
    c = config.Config(repo=REPO)
    monkeypatch.setattr(config, "_current", c)
    fp._cache.clear()
    yield c
    fp._cache.clear()


def release(tag, date, draft=False, name=None):
    return {"tagName": tag, "name": name or tag, "publishedAt": f"{date}T10:00:00Z", "isDraft": draft, "isPrerelease": False}


def issue(n, kind=None, state="closed", reason="completed"):
    return {"number": n, "title": f"Issue {n}", "state": state, "state_reason": reason if state == "closed" else None, "type": kind,
            "url": f"https://github.com/{REPO}/issues/{n}"}


MILESTONES = [{"number": 3, "title": "v1.2.0"}, {"number": 4, "title": "1.3.0"}]


def test_no_release_is_an_empty_record():
    assert fp.build_releases([], MILESTONES, lambda m: pytest.fail("no listing without a release"), REPO) == []
    assert fp.build_releases([release("v1.0.0", "2026-01-01", draft=True)], MILESTONES, lambda m: [], REPO) == []   # a draft is not released


def test_one_release_lists_its_milestone_s_issues_by_type():
    asked = []
    items = [issue(12, "Bug"), issue(10, "Feature"), issue(14), issue(11, "Task"), issue(13, "Feature"), issue(15, "Chore")]
    got = fp.build_releases([release("v1.2.0", "2026-03-04")], MILESTONES, lambda m: asked.append(m) or items, REPO)
    assert asked == [3]
    r, = got
    assert (r["tag"], r["name"], r["date"], r["milestone"]) == ("v1.2.0", "v1.2.0", "2026-03-04", "v1.2.0")
    assert r["url"] == f"https://github.com/{REPO}/releases/tag/v1.2.0"
    assert [(g["type"], [i["number"] for i in g["issues"]]) for g in r["types"]] == [
        ("Feature", [10, 13]), ("Bug", [12]), ("Task", [11]), ("Chore", [15]), ("No type", [14])]
    assert r["types"][0]["issues"][0] == {"number": 10, "title": "Issue 10", "url": f"https://github.com/{REPO}/issues/10"}
    assert r["not_planned"] == [] and r["open"] == []


def test_a_release_keeps_its_not_planned_duplicate_and_open_issues_apart():
    items = [issue(20, "Feature"), issue(21, "Bug", reason="not_planned"), issue(22, reason="duplicate"), issue(23, "Task", state="open")]
    r, = fp.build_releases([release("v1.3.0", "2026-04-01")], MILESTONES, lambda m: items, REPO)
    assert r["milestone"] == "1.3.0"                                              # v1.3.0 matches the milestone 1.3.0
    assert [g["type"] for g in r["types"]] == ["Feature"]
    assert [i["number"] for i in r["not_planned"]] == [21, 22] and [i["number"] for i in r["open"]] == [23]


def test_releases_are_newest_first_and_one_without_a_milestone_has_no_issues():
    rows = [release("v1.2.0", "2026-03-04"), release("v1.2.1", "2026-03-09"), release("v1.3.0", "2026-04-01")]
    got = fp.build_releases(rows, MILESTONES, lambda m: [issue(m * 10, "Bug")], REPO)
    assert [r["tag"] for r in got] == ["v1.3.0", "v1.2.1", "v1.2.0"]
    hotfix = got[1]
    assert hotfix["milestone"] is None and hotfix["types"] == [] and hotfix["not_planned"] == [] and hotfix["open"] == []


def fake_gh(listing, calls, fail=()):
    """A fake `run` for gh: the release list, the milestones and each milestone's issues (one JSON object per line, as `--jq` prints them
    with `--paginate`); a call whose kind is in `fail` gives "" (gh failed)."""
    def run(*a, **k):
        calls.append(a)
        if a[:3] == ("gh", "release", "list"):
            assert "--repo" in a and REPO in a and "--json" in a and "--exclude-drafts" in a
            return "" if "list" in fail else json.dumps(listing)
        if a[2] == "--paginate" and "milestones?" in a[3]:
            return "" if "milestones" in fail else "\n".join(json.dumps(m) for m in MILESTONES)
        if a[2] == "--paginate":
            m = {f"repos/{REPO}/issues?milestone={m}&state=all&per_page=100": m for m in (3, 4)}[a[3]]
            assert "select(.pull_request | not)" in a[5]
            return "" if "issues" in fail else json.dumps(issue(10 if m == 3 else 20, "Feature"))
        return "" if "issues" in fail else "3"                                     # milestones/<n>: the milestone exists
    return run


def test_the_record_is_read_with_gh_and_cached_with_the_release_list(monkeypatch):
    calls = []
    listing = [release("v1.2.0", "2026-03-04")]
    monkeypatch.setattr(fp, "run", fake_gh(listing, calls))
    first = fp.releases()
    assert [g["type"] for g in first[0]["types"]] == ["Feature"] and len(calls) == 3
    assert fp.releases() == first and len(calls) == 3                            # cached: nothing read again
    fp._cache.pop((REPO, "release_list"))                                       # the list is read again (5 minutes later), unchanged:
    assert fp.releases() == first and len(calls) == 4                            # the issues are not
    listing[0] = {**listing[0], "name": "v1.2.0 Spring"}                         # a release renamed: read again
    fp._cache.pop((REPO, "release_list"))
    assert fp.releases()[0]["name"] == "v1.2.0 Spring" and len(calls) == 7
    listing.append(release("v1.3.0", "2026-04-01"))                              # a new release: the record is read again
    fp._cache.pop((REPO, "release_list"))
    assert [r["tag"] for r in fp.releases()] == ["v1.3.0", "v1.2.0"]


@pytest.mark.parametrize("fail", ["list", "milestones", "issues"])
def test_a_failed_read_is_not_cached(monkeypatch, fail):
    """gh gives nothing (offline, rate-limited): the record raises (the state shows it empty) and caches nothing, so the next read, once
    GitHub answers, has every issue."""
    calls = []
    monkeypatch.setattr(fp, "run", fake_gh([release("v1.2.0", "2026-03-04")], calls, fail=(fail,)))
    with pytest.raises(OSError, match="GitHub could not be read"):
        fp.releases()
    fp._cache.pop((REPO, "release_list"), None)
    monkeypatch.setattr(fp, "run", fake_gh([release("v1.2.0", "2026-03-04")], calls))
    assert [i["number"] for g in fp.releases()[0]["types"] for i in g["issues"]] == [10]


def test_a_milestone_with_no_issue_is_an_empty_release_not_a_failure(monkeypatch):
    monkeypatch.setattr(fp, "run", lambda *a, **k: "3" if a[2].startswith("repos/") else "")
    assert fp.milestone_issues(3) == []
    monkeypatch.setattr(fp, "run", lambda *a, **k: "")
    with pytest.raises(OSError):
        fp.milestone_issues(3)


def test_the_live_checks_of_a_released_milestone_are_not_partly_done():
    checks = {**issue(30, "Task", state="open"), "title": "Live checks v1.2.0"}
    r, = fp.build_releases([release("v1.2.0", "2026-03-04")], MILESTONES, lambda m: [checks, issue(31, state="open")], REPO)
    assert [i["number"] for i in r["open"]] == [31]


def test_the_kanban_s_done_column_has_the_released_section():
    record = fp.build_releases([release("v1.2.0", "2026-03-04")], MILESTONES, lambda m: [issue(10, "Feature")], REPO)
    board = fp.build_board([{"number": 10, "title": "a", "labels": [], "state": "CLOSED", "milestone": "v1.2.0"}], [], set(), [], [])
    cols = {c["id"]: c for c in fp.build_kanban(board, releases=record)["columns"]}
    released = [s for s in cols["citadel"]["sections"] if s["id"] == "released"]
    assert released and released[0]["title"] == "Released" and released[0]["releases"] == record and released[0]["count"] == 1
    assert "archive" not in cols
    assert not [s for c in fp.build_kanban(board)["columns"] for s in c["sections"] if s["id"] == "released"]   # no release: no section


def test_the_state_carries_the_release_record(monkeypatch, tmp_path):
    monkeypatch.setenv("SAANI_HOME", str(tmp_path / "home"))
    record = fp.build_releases([release("v1.2.0", "2026-03-04")], MILESTONES, lambda m: [issue(10, "Feature")], REPO)
    monkeypatch.setattr(fp, "releases", lambda: record)
    listing = {"board": [], "open": [], "closed": []}
    monkeypatch.setattr(fp, "cached", lambda key, seconds, fn: listing if key == "issues" else fn())
    for name, value in (("tasks", []), ("landing", None), ("agents", []), ("tests", {"runs": [], "tier1": []})):
        monkeypatch.setattr(fp, name, lambda value=value: value)
    monkeypatch.setattr(fp, "run", lambda *a, **k: "")
    state = fp.state()
    assert state["releases"] == record
    monkeypatch.setattr(fp, "releases", lambda: (_ for _ in ()).throw(OSError("offline")))
    assert fp.state()["releases"] == []                                          # GitHub could not be read: an empty record


def test_the_sample_has_two_invented_releases_in_the_served_shape():
    sample = json.loads((ROOT / "saani" / "samples" / "map-sample.json").read_text(encoding="utf-8"))
    rel = sample["releases"]
    assert len(rel) == 2 and rel[0]["date"] > rel[1]["date"]
    keys = {"tag", "name", "date", "url", "milestone", "types", "not_planned", "open"}
    assert all(set(r) == keys for r in rel)
    assert all(r["url"].startswith("https://github.com/acme/webshop/") for r in rel)
    assert any(r["not_planned"] for r in rel)
    for r in rel:
        for i in [i for g in r["types"] for i in g["issues"]] + r["not_planned"] + r["open"]:
            assert set(i) == {"number", "title", "url"} and i["url"] == f"https://github.com/acme/webshop/issues/{i['number']}"


def test_the_map_draws_the_archive_from_the_releases_not_from_cards():
    page = (ROOT / "saani" / "map.html").read_text(encoding="utf-8")
    assert 'z.id === "archive" ? RELEASES().length' in page                       # its count is the number of releases
    assert 'if (z.id === "archive") return releasePanel(z);' in page
    assert "const RELEASES = () => (DATA && DATA.releases) || [];" in page
    zones = page.split("const ZONES = [", 1)[1].split("\n];", 1)[0]
    archive = next(line for line in zones.splitlines() if 'id: "archive"' in line)
    assert 'stage: "Released"' in archive and "cmd:" not in archive and "To close" not in page
    assert 'open_on_main: "On main, still open"' in page


def test_the_kanban_page_draws_the_released_section():
    page = fp.page()
    assert "function releasedBody(s)" in page and "if(s.releases){const b=releasedBody(s)" in page
