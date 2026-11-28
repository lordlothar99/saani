"""#138: after a landing the main checkout is fast-forwarded to the landed commit, only when it is clean on the integration branch with no
commit of its own; otherwise it is left as it is, with one line naming the reason. Real git, in a temporary clone."""
import pytest

from saani import auto, comments, config, core, status

IDENT = ("-c", "user.name=Someone", "-c", "user.email=someone@example.com")


@pytest.fixture
def landed(origin_clone, git, tmp_path, monkeypatch):
    """(main, wt, target): the main checkout on dev, and a worker's worktree one commit ahead of it (adds cart.py, changes app.py): the
    commit a landing just pushed."""
    origin, main = origin_clone
    monkeypatch.setattr(config, "_current", config.Config(repo="acme/webshop", root=main))
    wt = tmp_path / "webshop-wt" / "12-cart"
    git("worktree", "add", "-q", "-b", "task/12-cart", str(wt), "dev", cwd=main)
    (wt / "cart.py").write_text("cart\n", encoding="utf-8")
    (wt / "app.py").write_text("changed\n", encoding="utf-8")
    git("add", ".", cwd=wt)
    git(*IDENT, "commit", "-q", "-m", "Cart (refs #12)\n\nWhy: x\nUndo: y", cwd=wt)
    return main, wt, core.git("rev-parse", "HEAD", cwd=wt)


def head(path):
    return core.git("rev-parse", "HEAD", cwd=path)


def test_a_clean_main_checkout_on_dev_is_fast_forwarded(landed, capsys):
    main, _, target = landed
    (main / "notes.txt").write_text("mine\n", encoding="utf-8")          # untracked but not in the way: no matter
    assert core.fast_forward_main(main, target) is True
    assert head(main) == target and (main / "cart.py").read_text(encoding="utf-8") == "cart\n"
    assert (main / "notes.txt").read_text(encoding="utf-8") == "mine\n"
    assert "is fast-forwarded to " + target[:8] in capsys.readouterr().out


def test_a_main_checkout_already_at_the_landed_commit_is_quiet(landed, capsys):
    main, _, target = landed
    core.fast_forward_main(main, target)
    capsys.readouterr()
    assert core.fast_forward_main(main, target) is False and capsys.readouterr().out == ""


def _left(main, target, capsys):
    before = head(main)
    assert core.fast_forward_main(main, target) is False
    assert head(main) == before
    out = capsys.readouterr().out
    assert "is left as it is" in out
    return out


def test_a_local_change_is_left(landed, capsys):
    main, _, target = landed
    (main / "SPEC.md").write_text("the owner's edit\n", encoding="utf-8")
    assert "local changes (1 file(s), e.g. SPEC.md)" in _left(main, target, capsys)
    assert (main / "SPEC.md").read_text(encoding="utf-8") == "the owner's edit\n"


def test_a_staged_change_is_left(landed, git, capsys):
    main, _, target = landed
    (main / "draft.md").write_text("draft\n", encoding="utf-8")
    git("add", "draft.md", cwd=main)
    assert "local changes" in _left(main, target, capsys)


def test_an_untracked_file_in_the_way_is_left(landed, capsys):
    main, _, target = landed
    (main / "cart.py").write_text("the owner's cart\n", encoding="utf-8")
    assert "an untracked or ignored file is in the way (cart.py)" in _left(main, target, capsys)
    assert (main / "cart.py").read_text(encoding="utf-8") == "the owner's cart\n"


def test_a_commit_of_its_own_is_left(landed, git, capsys):
    main, _, target = landed
    (main / "local.txt").write_text("x\n", encoding="utf-8")
    git("add", "local.txt", cwd=main)
    git(*IDENT, "commit", "-q", "-m", "local", cwd=main)
    assert "1 commit(s) of its own, not on dev" in _left(main, target, capsys)


def test_another_branch_is_left(landed, git, capsys):
    main, _, target = landed
    git("checkout", "-q", "-b", "experiment", cwd=main)
    assert "it is on experiment, not dev" in _left(main, target, capsys)


def test_a_detached_head_is_left(landed, git, capsys):
    main, _, target = landed
    git("checkout", "-q", "--detach", cwd=main)
    assert "a detached HEAD, not dev" in _left(main, target, capsys)


def _ignore(main, *patterns):
    """Patterns ignored in the main checkout (and its worktrees: info/exclude is in the shared git folder)."""
    with (main / ".git" / "info" / "exclude").open("a", encoding="utf-8") as f:
        f.write("".join(p + "\n" for p in patterns))


def _next_commit(git, wt, *steps):
    """One more commit on the worker's branch, after `steps` (git argument lists run in the worktree, or (path, text) files written)."""
    for step in steps:
        if isinstance(step[0], str) and step[0] in ("mv", "rm", "add"):
            git(*step, cwd=wt)
        else:
            path, text = step
            (wt / path).parent.mkdir(parents=True, exist_ok=True)
            (wt / path).write_text(text, encoding="utf-8")
            git("add", "-f", path, cwd=wt)
    git(*IDENT, "commit", "-q", "-m", "More (refs #12)\n\nWhy: x\nUndo: y", cwd=wt)
    return core.git("rev-parse", "HEAD", cwd=wt)


def test_an_ignored_file_in_the_way_of_an_added_file_is_left(landed, capsys):
    main, _, target = landed
    _ignore(main, "cart.py")
    (main / "cart.py").write_text("the owner's ignored cart\n", encoding="utf-8")
    assert "is in the way (cart.py)" in _left(main, target, capsys)
    assert (main / "cart.py").read_text(encoding="utf-8") == "the owner's ignored cart\n"


def test_an_ignored_file_in_the_way_of_a_renamed_to_path_is_left(landed, git, capsys):
    main, wt, _ = landed
    target = _next_commit(git, wt, ("mv", "SPEC.md", "config.local.toml"))
    _ignore(main, "config.local.toml")
    (main / "config.local.toml").write_text("secret = 'local'\n", encoding="utf-8")
    assert "is in the way (config.local.toml)" in _left(main, target, capsys)
    assert (main / "config.local.toml").read_text(encoding="utf-8") == "secret = 'local'\n"


def test_an_ignored_file_where_the_landing_adds_a_folder_is_left(landed, git, capsys):
    main, wt, _ = landed
    target = _next_commit(git, wt, ("logs/x.txt", "x\n"))
    _ignore(main, "logs")
    (main / "logs").write_text("the owner's log\n", encoding="utf-8")
    out = _left(main, target, capsys)
    assert "is in the way (logs)" in out and out.count("is left as it is") == 1
    assert (main / "logs").read_text(encoding="utf-8") == "the owner's log\n"


def test_a_tracked_file_the_landing_turns_into_a_folder_is_not_in_the_way(landed, git, capsys):
    main, wt, _ = landed
    target = _next_commit(git, wt, ("rm", "-q", "app.py"), ("app.py/main.py", "main\n"))
    assert core.fast_forward_main(main, target) is True and head(main) == target
    assert (main / "app.py" / "main.py").read_text(encoding="utf-8") == "main\n"


def test_git_itself_refuses_to_overwrite_an_ignored_file(landed, monkeypatch, capsys):
    """The merge carries --no-overwrite-ignore: even if the check above missed a path, the ignored file is kept."""
    main, _, target = landed
    _ignore(main, "cart.py")
    (main / "cart.py").write_text("the owner's ignored cart\n", encoding="utf-8")
    monkeypatch.setattr(core, "paths_in_the_way", lambda home, name_status: [])
    out = _left(main, target, capsys)
    assert "git merge --ff-only refused" in out
    assert (main / "cart.py").read_text(encoding="utf-8") == "the owner's ignored cart\n"


def test_a_main_checkout_that_already_holds_the_landed_commit_is_quiet(landed, git, capsys):
    main, _, target = landed
    core.fast_forward_main(main, target)
    (main / "later.txt").write_text("x\n", encoding="utf-8")
    git("add", "later.txt", cwd=main)
    git(*IDENT, "commit", "-q", "-m", "later", cwd=main)
    capsys.readouterr()
    before = head(main)
    assert core.fast_forward_main(main, target) is False
    assert head(main) == before and capsys.readouterr().out == ""


def test_a_failed_git_status_leaves_the_checkout_and_names_the_error(landed, monkeypatch, capsys):
    import subprocess
    main, _, target = landed
    real = core.git

    def git(*a, cwd=None, check=True):
        if a[0] == "status":
            return subprocess.CompletedProcess(a, 128, stdout="", stderr="fatal: index file corrupt")
        return real(*a, cwd=cwd, check=check)
    monkeypatch.setattr(core, "git", git)
    out = _left(main, target, capsys)
    assert "git status failed: fatal: index file corrupt" in out
    assert f'git -C "{main}" merge --ff-only origin/dev' in out                  # the by-hand command, its path quoted


def test_the_reasons_come_in_order():
    assert core.fast_forward_refusal("dev", "dev", [], [], 0) is None
    assert core.fast_forward_refusal("main", "dev", ["a"], ["b"], 2) == "it is on main, not dev"
    assert core.fast_forward_refusal("dev", "dev", ["a"], ["b"], 2).startswith("it has local changes")
    assert core.fast_forward_refusal("dev", "dev", ["a"], ["b"], 2, "boom") == "git status failed: boom"
    assert core.fast_forward_refusal("dev", "dev", [], ["b"], 2) == "an untracked or ignored file is in the way (b)"
    assert core.fast_forward_refusal("dev", "dev", [], [], 2) == "it has 2 commit(s) of its own, not on dev"


def test_ahead_of_origin_gives_no_stale_warning_and_behind_does(landed, git):
    main, wt, target = landed
    git("push", "-q", "origin", "HEAD:dev", cwd=wt)
    git("fetch", "-q", "origin", cwd=main)
    assert "behind origin/dev" in auto.stale_checkout_warning()                   # behind: warns
    core.fast_forward_main(main, target)
    (main / "mine.txt").write_text("x\n", encoding="utf-8")
    git("add", "mine.txt", cwd=main)
    git(*IDENT, "commit", "-q", "-m", "an unpushed commit", cwd=main)
    assert auto.stale_checkout_warning() is None                                 # ahead: no warning


def test_the_stale_warning_reads_the_real_main_checkout(landed, git):
    main, wt, target = landed
    assert auto.stale_checkout_warning() is None
    git("push", "-q", "origin", "HEAD:dev", cwd=wt)
    git("fetch", "-q", "origin", cwd=main)
    assert "origin/dev at " + target[:8] in auto.stale_checkout_warning()
    core.fast_forward_main(main, target)
    assert auto.stale_checkout_warning() is None


def test_saani_land_fast_forwards_the_main_checkout_after_the_push(landed, git, monkeypatch, capsys):
    main, wt, target = landed
    monkeypatch.setattr(core, "queued_run", lambda *a, **k: 0)
    monkeypatch.setattr(core, "merge_and_rebuild", lambda *a, **k: None)
    monkeypatch.setattr(status, "advance", lambda *a, **k: None)
    monkeypatch.setattr(comments, "try_post", lambda *a, **k: True)
    ns = type("A", (), {"worktree": str(wt), "keep": True, "dry_run": False, "wait": 1, "no_comment": True})()
    assert core.cmd_land(ns) == 0
    out = capsys.readouterr().out
    assert "LANDED: task/12-cart" in out and "is fast-forwarded to " + target[:8] in out
    assert head(main) == target


def test_saani_land_leaves_a_main_checkout_with_the_owners_work(landed, git, monkeypatch, capsys):
    main, wt, target = landed
    monkeypatch.setattr(core, "queued_run", lambda *a, **k: 0)
    monkeypatch.setattr(core, "merge_and_rebuild", lambda *a, **k: None)
    monkeypatch.setattr(status, "advance", lambda *a, **k: None)
    (main / "SPEC.md").write_text("the owner's edit\n", encoding="utf-8")
    before = head(main)
    ns = type("A", (), {"worktree": str(wt), "keep": True, "dry_run": False, "wait": 1, "no_comment": True})()
    assert core.cmd_land(ns) == 0
    out = capsys.readouterr().out
    assert "LANDED: task/12-cart" in out and "is left as it is (it has local changes" in out
    assert head(main) == before and (main / "SPEC.md").read_text(encoding="utf-8") == "the owner's edit\n"
