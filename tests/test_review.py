"""saani/review.py: the review cache. Real temporary git repositories, gh faked: no network."""
import subprocess
from types import SimpleNamespace

import pytest

from saani import comments, review


def commit(repo, git, name, text="x\n"):
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8")
    git("add", ".", cwd=repo)
    git("commit", "-q", "-m", f"add {name}", cwd=repo)


def head(repo):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def branch(repo_copy, git):
    git("checkout", "-q", "-b", "task/5-cart", cwd=repo_copy)
    commit(repo_copy, git, "a.py", "a\n")
    return repo_copy


def review_comment(sha):
    return comments.render("review", {review.COMMIT: sha, review.DIGEST: "0123456789abcdef"})


def test_no_record_is_the_whole_diff(branch, git):
    commit(branch, git, "b.py")
    p = review.plan(branch, ["### ▶ Started\n| Branch |\n|---|\n| task/5-cart |", "### 🔎 In review"], "dev")
    assert p["mode"] == "whole" and p["since"] is None and "no earlier review" in p["why"]
    assert "a.py" in p["diff"] and "b.py" in p["diff"]


def test_a_record_then_two_new_commits_reviews_only_those(branch, git):
    fields = review.record_fields(branch, "dev")
    assert len(fields[review.DIGEST]) == 16 and head(branch).startswith(fields[review.COMMIT])
    body = review_comment(fields[review.COMMIT])
    commit(branch, git, "b.py")
    commit(branch, git, "c.py")
    p = review.plan(branch, [body], "dev")
    assert p["mode"] == "since" and p["since"] == fields[review.COMMIT]
    assert "b.py" in p["diff"] and "c.py" in p["diff"] and "a.py" not in p["diff"]
    text = review.render(p)
    assert "Review range: since" in text and "Not re-read" in text


def test_the_latest_record_counts(branch, git):
    first = review.record_fields(branch, "dev")[review.COMMIT]
    commit(branch, git, "b.py")
    second = review.record_fields(branch, "dev")[review.COMMIT]
    commit(branch, git, "c.py")
    p = review.plan(branch, [review_comment(first), review_comment(second)], "dev")
    assert p["since"] == second and "c.py" in p["diff"] and "b.py" not in p["diff"]


def test_a_record_whose_commit_is_gone_is_the_whole_diff(branch, git):
    commit(branch, git, "b.py")
    gone = review.record_fields(branch, "dev")[review.COMMIT]
    git("reset", "-q", "--hard", "HEAD~1", cwd=branch)                  # the reviewed commit is no longer in the branch
    commit(branch, git, "d.py")
    p = review.plan(branch, [review_comment(gone)], "dev")
    assert p["mode"] == "whole" and "no longer in the branch" in p["why"]
    assert "a.py" in p["diff"] and "d.py" in p["diff"]
    p = review.plan(branch, [review_comment("deadbeefdead")], "dev")      # a commit that never existed
    assert p["mode"] == "whole"


def test_a_record_at_head_is_the_review_being_done_now_not_an_earlier_one(branch, git):
    """The comment is posted when a review begins: review A (record at A), fixes B, the comment again (record at B), then `review diff`."""
    first = review.record_fields(branch, "dev")[review.COMMIT]
    only = review.plan(branch, [review_comment(first)], "dev")          # the first review: its own record is at HEAD
    assert only["mode"] == "whole"
    commit(branch, git, "b.py")
    second = review.record_fields(branch, "dev")[review.COMMIT]
    p = review.plan(branch, [review_comment(first), review_comment(second)], "dev")
    assert p["mode"] == "since" and p["since"] == first
    assert "b.py" in p["diff"] and "a.py" not in p["diff"]
    p = review.plan(branch, [review_comment(first)], "dev")             # the diff read before the comment: the same range
    assert p["since"] == first and "b.py" in p["diff"]


def test_guard_landing_ci_and_deploy_code_is_always_read_whole(branch, git):
    commit(branch, git, "saani/guard.py", "g = 1\n")
    sha = review.record_fields(branch, "dev")[review.COMMIT]
    commit(branch, git, "z.py")
    p = review.plan(branch, [review_comment(sha)], "dev")
    assert p["mode"] == "since" and "guard.py" not in p["diff"]
    assert p["whole"] == ["saani/guard.py"] and "g = 1" in p["whole_diff"]
    assert "Always reviewed whole" in review.render(p)


def test_the_whole_list_is_precise_paths_and_the_project_can_change_it(cfg):
    for path in ("saani/core.py", "hooks/hooks.json", "bin/saani", ".githooks/commit-msg", ".github/workflows/ci.yml", "saani/guard.py"):
        assert review.always_whole([path]) == [path]
    for path in ("saani/emergency.py", "saani/island.py", "src/landing_page.py", "src/cart.py", "tests/test_guard.py"):
        assert review.always_whole([path]) == []
    cfg.review_whole = ("src/auth/*",)
    assert review.always_whole(["src/auth/login.py", "saani/guard.py"]) == ["src/auth/login.py"]


def test_the_toml_setting_is_read_and_checked():
    from saani import config
    got = config.from_toml({"project": {"repo": "acme/webshop"}, "review": {"always_whole": ["src/auth/*"]}}, ".")
    assert got.review_whole == ("src/auth/*",)
    with pytest.raises(SystemExit):
        config.from_toml({"project": {"repo": "acme/webshop"}, "review": {"always_whole": "src"}}, ".")


def test_a_routine_diff_is_reviewed_by_sonnet(branch, monkeypatch):
    monkeypatch.setattr(review, "base_ref", lambda: "dev")
    assert review.model(branch, {"bug"}) == ("sonnet", None)
    assert review.model_line(branch, set()) == "reviewer model: sonnet"


def test_a_diff_touching_an_always_whole_path_is_reviewed_by_opus(branch, git, cfg, monkeypatch):
    monkeypatch.setattr(review, "base_ref", lambda: "dev")
    commit(branch, git, "saani/guard.py", "g = 1\n")
    assert review.model(branch, set()) == ("opus", "saani/guard.py")
    assert review.model_line(branch, set()) == "reviewer model: opus (saani/guard.py)"
    cfg.review_whole = ("src/auth/*",)                                  # the project's own list replaces the default
    assert review.model(branch, set()) == ("sonnet", None)
    commit(branch, git, "src/auth/login.py")
    assert review.model(branch, set()) == ("opus", "src/auth/login.py")


def test_the_label_security_is_reviewed_by_opus(branch, monkeypatch):
    monkeypatch.setattr(review, "base_ref", lambda: "dev")
    assert review.model(branch, {"security"}) == ("opus", "label security")
    assert review.model(None, {"security"}) == ("opus", "label security")


def test_the_review_comment_prints_the_model(branch, monkeypatch, capsys):
    monkeypatch.setattr(review, "base_ref", lambda: "dev")
    monkeypatch.setattr(comments, "post", lambda *a, **k: True)
    monkeypatch.setattr(comments, "issue_state", lambda n, io=None: ({"security"}, []))
    comments.cmd_comment(SimpleNamespace(issue=5, kind="review", field=[], text="", worktree=None, dry_run=True))
    assert "reviewer model: opus (label security)" in capsys.readouterr().out


def test_no_worktree_says_the_diff_was_not_checked():
    assert review.model(None, set()) == ("sonnet", "no worktree found, diff not checked")
    assert review.model_line(None, set()) == "reviewer model: sonnet (no worktree found, diff not checked)"


@pytest.mark.parametrize("dry_run", [True, False])
def test_the_review_comment_prints_opus_for_a_worktree_with_an_always_whole_file(branch, git, monkeypatch, capsys, dry_run):
    monkeypatch.setattr(review, "base_ref", lambda: "dev")
    monkeypatch.setattr(comments, "post", lambda *a, **k: True)
    monkeypatch.setattr(comments, "issue_state", lambda n, io=None: (set(), []))
    commit(branch, git, "saani/guard.py", "g = 1\n")
    comments.cmd_comment(SimpleNamespace(issue=5, kind="review", field=[], text="", worktree=None, dry_run=dry_run))   # found by the issue's number
    assert "reviewer model: opus (saani/guard.py)" in capsys.readouterr().out


def test_a_worktree_is_for_the_review_kind_only():
    args = SimpleNamespace(issue=5, kind="progress", field=[], text="", worktree="x", dry_run=True)
    with pytest.raises(SystemExit, match="review kind only"):
        comments.cmd_comment(args)


def test_a_criteria_comment_is_the_verdict_and_records_no_review(branch, monkeypatch):
    """One review = one record (kpis counts review rounds with review.records): the verdict comment adds none, so it counts once."""
    monkeypatch.setattr(review, "base_ref", lambda: "dev")
    start = comments.render("review", comments.review_fields({}, 5, None))
    fields = comments.review_fields({"criteria": "2 met, 1 not met, 0 uncertain"}, 5, None)     # any case of the key
    assert fields == {review.CRITERIA: "2 met, 1 not met, 0 uncertain"}
    verdict = comments.render("review", fields, "1. met (a.py:1)\n2. not met (no test)")
    assert len(review.records([start, verdict])) == 1                   # the round count stays 1 for one review
    assert review.criteria_of([start, verdict]) == {"met": 2, "not met": 1, "uncertain": 0}
    assert review.criteria_of([comments.render("review", {"criteria": "1 met, 0 not met, 0 uncertain"})]) == {"met": 1, "not met": 0, "uncertain": 0}
    assert comments.review_fields({review.CRITERIA: "none"}, 6, None) == {review.CRITERIA: "none"}
    for bad in ("all met", "2 met", ""):
        for key in (review.CRITERIA, "criteria"):
            with pytest.raises(SystemExit, match="Criteria"):
                comments.review_fields({key: bad}, 5, None)


def test_the_latest_review_with_criteria_counts():
    one = comments.render("review", {review.CRITERIA: "1 met, 1 not met, 0 uncertain"})
    two = comments.render("review", {review.CRITERIA: "2 met, 0 not met, 0 uncertain"})
    plain = comments.render("review", {"Who": "reviewer"})
    none = comments.render("review", {review.CRITERIA: "none"})
    assert review.criteria_of([one, two, plain]) == {"met": 2, "not met": 0, "uncertain": 0}
    assert review.criteria_of([one, none]) == {}
    assert review.criteria_of([plain, "### ▶ Started"]) is None


def test_two_criteria_keys_are_refused_whatever_the_case():
    for fields in ({"criteria": "1 met, 0 not met, 0 uncertain", "Criteria": "garbage"},
                   {"Criteria": "garbage", "criteria": "1 met, 0 not met, 0 uncertain"},
                   {"Criteria": "none", "CRITERIA": "none"}):
        with pytest.raises(SystemExit, match="more than one"):
            comments.review_fields(fields, 5, None)


@pytest.mark.parametrize("pairs", [["Criteria=garbage", "Criteria=1 met, 0 not met, 0 uncertain"],
                                   ["Criteria=none", "criteria=none"]])
def test_a_repeated_criteria_key_is_refused_through_the_command(pairs, monkeypatch):
    posted = []
    monkeypatch.setattr(comments, "post", lambda *a, **k: posted.append(a))
    args = SimpleNamespace(issue=5, kind="review", field=pairs, text="", worktree=None, dry_run=True)
    with pytest.raises(SystemExit, match="more than one"):
        comments.cmd_comment(args)
    assert posted == []


def test_a_newer_review_without_a_verdict_gives_no_verdict():
    start = comments.render("review", {review.COMMIT: "0123456789ab", review.DIGEST: "0123456789abcdef"})
    verdict = comments.render("review", {review.CRITERIA: "3 met, 0 not met, 0 uncertain"})
    assert review.criteria_of([start, verdict]) == {"met": 3, "not met": 0, "uncertain": 0}
    assert review.criteria_of([start, verdict, start]) is None          # the second review has no verdict yet
    assert review.criteria_of([start, verdict, start, verdict]) == {"met": 3, "not met": 0, "uncertain": 0}


def test_the_cli_path_posts_the_reviewers_line_without_a_record(branch, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(review, "base_ref", lambda: "dev")
    writes, reads = [], []

    class Fake:
        def __init__(self, dry=False):
            self.dry = True

        def read(self, *cmd):
            reads.append(cmd)
            return ""

        def json(self, *cmd):
            reads.append(cmd)
            return None

        def write(self, *cmd):
            writes.append(cmd)

    monkeypatch.setattr(comments, "Direct", Fake)
    monkeypatch.setattr(comments, "machine_line", lambda *a, **k: "")
    monkeypatch.setattr(comments.status, "advance", lambda *a, **k: None)
    body_file = tmp_path / "criteria.md"
    body_file.write_text("1. met (a.py:1)\n", encoding="utf-8")
    args = SimpleNamespace(issue=5, kind="review", field=["Criteria=1 met, 0 not met, 0 uncertain"], text=None, body_file=str(body_file),
                           worktree=str(branch), dry_run=True)
    assert comments.cmd_comment(args) == 0
    body = writes[0][writes[0].index("--body") + 1]
    assert "Criteria" in body and "1 met, 0 not met, 0 uncertain" in body and "1. met (a.py:1)" in body
    assert "Reviewed commit" not in body and "Diff hash" not in body
    assert "reviewer model" not in capsys.readouterr().out
    assert reads == []


def test_review_diff_refuses_when_the_issue_has_no_worktree(branch):
    with pytest.raises(SystemExit, match="no worktree"):
        review.cmd_review_diff(SimpleNamespace(issue=6, worktree=None, base="dev"))


def test_a_review_comment_records_the_commit_and_the_diff_hash(branch, monkeypatch):
    monkeypatch.setattr(review, "base_ref", lambda: "dev")
    fields = comments.review_fields({"Who": "reviewer"}, 5, None)                   # found by the issue's number
    assert list(fields) == [review.COMMIT, review.DIGEST, "Who"]
    assert review.records([comments.render("review", fields)]) == [fields[review.COMMIT]]
    assert review.worktree_of(5) == branch                              # found by the issue's number
    assert comments.review_fields({}, 6, None) == {}                    # no worktree of the issue: a comment without a record
