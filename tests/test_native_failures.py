"""A failed or odd read of GitHub's blockers, and blockers in another repository (#188): the issue is held, never read as free."""
import pytest

from saani import auto, board_server, config, glance, native

REPO = "acme/webshop"
LISTING = "2\tTask\t\t\t\t1\n"


@pytest.fixture(autouse=True)
def _config():
    config.use(config.Config(repo=REPO))


def issue(n, nat=None):
    body = "## At a glance\n| Field | Value |\n|---|---|\n| Auto | ✅ Yes |\n| Needs the owner | No |\n| Blocked by | — |\n"
    return {"number": n, "title": f"issue {n}", "labels": [], "milestone": None, "body": body, "type": "Task", "native": nat}


def listing_with(answer, monkeypatch):
    def fake_gh(*args):
        if "dependencies" in args[2]:
            if isinstance(answer, BaseException):
                raise answer
            return answer
        return LISTING
    monkeypatch.setattr(auto, "gh", fake_gh)
    return auto.read_listing()[2]


@pytest.mark.parametrize("answer", [SystemExit("saani auto pick: gh api failed: HTTP 502"), "!\n", "garbage\n"])
def test_a_failed_or_odd_blockers_call_holds_the_issue_and_stops_nothing(monkeypatch, answer):
    links = listing_with(answer, monkeypatch)
    assert links[2]["unreadable"] is True and links[2]["blocked_by"] == []
    eligible, skipped = auto.choose([issue(2, links[2])], set(), {}, "2026-12-12")
    assert eligible == [] and skipped[0]["reason"] == "blockers unreadable"
    card = board_server.lifecycle({"title": "x", "glance": {}, "native": links[2]}, set())
    assert card["blocked"] is True and card["blocked_unreadable"] is True


def test_an_open_blocker_in_another_repository_holds_and_a_closed_one_does_not(monkeypatch):
    out = ("5\topen\thttps://api.github.com/repos/other/lib\n6\tclosed\thttps://api.github.com/repos/other/lib\n"
           "7\topen\thttps://api.github.com/repos/acme/webshop\n")
    links = listing_with(out, monkeypatch)
    assert links[2]["blocked_by"] == [7] and links[2]["other"] == ["other/lib#5"]
    eligible, skipped = auto.choose([issue(2, {**links[2], "blocked_by": []})], set(), {}, "2026-12-12")
    assert eligible == [] and skipped[0]["reason"] == "blocked by other/lib#5"
    card = board_server.lifecycle({"title": "x", "glance": {}, "native": links[2]}, set())
    assert card["blocked"] is True and card["blocked_other"] == ["other/lib#5"]
    closed_only = listing_with("6\tclosed\thttps://api.github.com/repos/other/lib\n", monkeypatch)
    assert closed_only[2]["other"] == [] and not glance.is_blocked(glance.merge({}, closed_only[2]), set())


def test_the_jq_only_iterates_an_array():
    assert 'type == "array"' in native.BLOCKERS_JQ and "repository_url" in native.BLOCKERS_JQ
