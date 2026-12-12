"""A pull request commit's whole message: GitHub cuts a long headline, and every reader joins it back before reading a #n (#198)."""
from saani import board_server, ci, core, notes

CUT = "…"
WHOLE = "Release 1.4.0: version bump (refs #12, refs #13, refs #14, refs #157, refs #160)"
CUT_COMMIT = {"oid": "c" * 40,
              "messageHeadline": WHOLE[:66] + CUT,                  # GitHub cuts at about 70 characters, here inside "#157"
              "messageBody": CUT + WHOLE[66:] + "\n\nWhy: a release.\nUndo: revert it."}
PLAIN_COMMIT = {"oid": "d" * 40, "messageHeadline": "Cart: total (refs #3)", "messageBody": "Why: shown.\nUndo: revert it."}


def test_the_cut_is_where_this_test_means_it():
    assert CUT_COMMIT["messageHeadline"].endswith("#1" + CUT)


def test_a_cut_headline_is_joined_back_without_a_line_break():
    assert core.commit_message(CUT_COMMIT).split("\n", 1)[0] == WHOLE
    assert core.commit_message(CUT_COMMIT).endswith("Undo: revert it.")


def test_an_uncut_message_is_read_as_before():
    assert core.commit_message(PLAIN_COMMIT) == "Cart: total (refs #3)\nWhy: shown.\nUndo: revert it."
    assert core.commit_message({"messageHeadline": "Only a headline"}) == "Only a headline"
    assert core.commit_message({}) == ""


def test_a_cut_mark_on_one_side_only_is_not_a_cut():
    one = {"messageHeadline": "Wait for it" + CUT, "messageBody": "Why: nothing."}
    assert core.commit_message(one) == "Wait for it" + CUT + "\nWhy: nothing."


def test_issues_named_reads_the_whole_number_never_its_first_digits():
    assert ci.issues_named({"commits": [CUT_COMMIT, PLAIN_COMMIT]}) == [3, 12, 13, 14, 157, 160]


def test_closes_by_commit_reads_a_cut_keyword_line_whole():
    commit = {"oid": "e" * 40, "messageHeadline": "Cart: the total is shown on every page of the shop, closes #1" + CUT,
              "messageBody": CUT + "57\n\nWhy: shown."}
    assert ci.closes_by_commit({"commits": [commit]}) == {157: "eeeeeee"}


def test_release_notes_read_the_whole_subject_and_message(monkeypatch):
    monkeypatch.setattr(notes, "git", lambda *a: None)
    got = notes.pr_commits({"commits": [CUT_COMMIT]})
    assert got[0]["subject"] == WHOLE
    assert got[0]["message"].startswith(WHOLE + "\n")


def test_the_maps_pull_request_contents_group_by_the_whole_number():
    commit = {"oid": "f" * 40, "messageHeadline": "Cart: the total is shown on every page of the shop, every time (refs #1" + CUT,
              "messageBody": CUT + "57)\n\nWhy: shown."}
    got = board_server.pr_contents([commit, CUT_COMMIT], {})
    assert [g["issue"] for g in got] == [157, 12]
    assert got[1]["commits"][0]["text"] == WHOLE
