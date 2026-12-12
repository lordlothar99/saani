"""saani.toml: every table read into the settings, the defaults kept, a typo refused, the shipped example valid. No git, no gh."""
import pathlib
import sys
import tomllib

import pytest

from saani import config

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_the_shipped_example_is_a_valid_saani_toml():
    data = tomllib.loads((ROOT / "examples" / "saani.toml").read_text(encoding="utf-8"))
    cfg = config.from_toml(data, ROOT)
    assert cfg.repo == "acme/webshop"
    assert (cfg.integration, cfg.production, cfg.prod_tag) == ("dev", "main", "prod")
    assert cfg.trailers == ("Why", "Undo")
    assert "pr-ci" in cfg.ci_jobs


def test_saani_own_settings_are_valid():
    cfg = config.from_toml(tomllib.loads((ROOT / "saani.toml").read_text(encoding="utf-8")), ROOT)
    assert cfg.name == "saani"


def test_an_unknown_setting_is_refused_so_a_typo_is_never_silent():
    with pytest.raises(SystemExit, match=r"unknown setting \[tests\] teir1"):
        config.from_toml({"project": {"repo": "acme/webshop"}, "tests": {"teir1": []}}, ".")


def test_a_setting_outside_a_table_is_refused():
    with pytest.raises(SystemExit, match="must be a table"):
        config.from_toml({"project": {"repo": "acme/webshop"}, "repo": "acme/webshop"}, ".")


def test_auto_keep_on_quiet_minutes_is_read_and_validated():
    base = {"project": {"repo": "acme/webshop"}}
    assert config.from_toml({**base, "auto": {"keep_on_quiet_minutes": 30}}, ".").keep_on_quiet_minutes == 30
    assert config.from_toml({**base, "auto": {"keep_on_quiet_minutes": 2.5}}, ".").keep_on_quiet_minutes == 2.5
    assert config.from_toml(base, ".").keep_on_quiet_minutes == 60
    for bad in (True, 0, -5, "60"):
        with pytest.raises(SystemExit, match="keep_on_quiet_minutes must be a number of minutes"):
            config.from_toml({**base, "auto": {"keep_on_quiet_minutes": bad}}, ".")


def test_auto_model_is_an_alias_or_a_full_id_and_empty_means_none():
    base = {"project": {"repo": "acme/webshop"}}
    assert config.from_toml(base, ".").model == ""
    for good in ("sonnet", "opus", "haiku", "claude-opus-4-1", "claude-sonnet-4-5-20250929", "claude-opus-4-1[1m]"):
        assert config.from_toml({**base, "auto": {"model": good}}, ".").model == good
    assert config.from_toml({**base, "auto": {"model": ""}}, ".").model == ""
    for bad in ("gpt-4", "Opus", "claude", "claude-", "claude-opus 4", "claude-x;rm", 5, True, ["opus"]):
        with pytest.raises(SystemExit, match=r"\[auto\] model must be sonnet, opus, haiku or a full model id starting with `claude-`"):
            config.from_toml({**base, "auto": {"model": bad}}, ".")


def test_auto_effort_is_one_of_five_levels_and_empty_means_none():
    base = {"project": {"repo": "acme/webshop"}}
    assert config.from_toml(base, ".").effort == ""
    for good in ("low", "medium", "high", "xhigh", "max"):
        assert config.from_toml({**base, "auto": {"effort": good}}, ".").effort == good
    assert config.from_toml({**base, "auto": {"effort": ""}}, ".").effort == ""
    for bad in ("Medium", "extreme", "1", 3, True, ["low"]):
        with pytest.raises(SystemExit, match=r"saani.toml: \[auto\] effort must be low, medium, high, xhigh, max"):
            config.from_toml({**base, "auto": {"effort": bad}}, ".")


def test_auto_autocompact_is_auto_or_at_least_100000_and_empty_means_none():
    base = {"project": {"repo": "acme/webshop"}}
    assert config.from_toml(base, ".").autocompact == ""
    for given, kept in (("auto", "auto"), ("400000", "400000"), (400000, "400000"), ("100000", "100000"), ("", "")):
        assert config.from_toml({**base, "auto": {"autocompact": given}}, ".").autocompact == kept
    for bad in ("99999", 99999, 0, -1, "Auto", "400k", "4e5", "1.5", True, ["auto"], 1.5e5):
        with pytest.raises(SystemExit, match=r"saani.toml: \[auto\] autocompact must be `auto` or a whole number of tokens, 100000 or more"):
            config.from_toml({**base, "auto": {"autocompact": bad}}, ".")


def test_auto_reference_clones_are_read_and_validated(tmp_path, git):
    base = {"project": {"repo": "acme/webshop"}, "worktrees": {"folder": "../webshop-wt"}}
    main, upstream = tmp_path / "webshop", tmp_path / "upstream-lib"
    for d in (main, upstream, tmp_path / "no-origin", tmp_path / "webshop-wt" / "lib" / ".git", tmp_path / "plain"):
        d.mkdir(parents=True)
    for d in (main, upstream, tmp_path / "no-origin"):
        git("init", "-q", cwd=d)
    git("remote", "add", "origin", "https://example.com/upstream-lib.git", cwd=upstream)
    git("remote", "add", "origin", "https://example.com/webshop.git", cwd=main)
    cfg = config.from_toml({**base, "auto": {"reference_clones": ["../upstream-lib"]}}, main)
    assert cfg.reference_clones == ("../upstream-lib",) and cfg.reference_clone_paths == [upstream.resolve()]
    assert config.from_toml(base, main).reference_clones == ()
    # A worktree of the project itself, beside it: its .git file leads to the project's own repository.
    git("-c", "user.name=x", "-c", "user.email=x@example.com", "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "start", cwd=main)
    git("worktree", "add", "-q", "--detach", str(tmp_path / "own-wt"), cwd=main)
    for bad, why in ((["../plain"], "not a git clone"), (["vendor/lib"], "outside the project"),
                     (["../webshop-wt/lib"], "outside the project"), ([".."], "outside the project"), ([str(upstream)], "relative"),
                     (["C:/upstream-lib"], "relative"), (["/upstream-lib"], "relative"), ("../upstream-lib", "a list of folders"),
                     ([""], "a list of folders"), ([5], "a list of folders"), (["../no-origin"], "no remote.origin.url"),
                     (["../own-wt"], "the project's own repository"), (["../upstream-lib", "../own-wt"], "the project's own repository")):
        with pytest.raises(SystemExit, match=why):
            config.from_toml({**base, "auto": {"reference_clones": bad}}, main)


def test_a_missing_reference_clone_is_a_warning_when_a_run_starts_not_a_refusal(tmp_path, git):
    base = {"project": {"repo": "acme/webshop"}, "worktrees": {"folder": "../webshop-wt"}}
    main, upstream = tmp_path / "webshop", tmp_path / "upstream-lib"
    main.mkdir()
    upstream.mkdir()
    git("init", "-q", cwd=upstream)
    git("remote", "add", "origin", "https://example.com/upstream-lib.git", cwd=upstream)
    cfg = config.from_toml({**base, "auto": {"reference_clones": ["../upstream-lib", "../moved-lib"]}}, main)   # read, no refusal
    here, warning = config.present_reference_clones(cfg)
    assert here == [upstream.resolve()]
    assert "../moved-lib" in warning and "../upstream-lib" not in warning and "goes without it" in warning
    assert config.present_reference_clones(config.from_toml(base, main)) == ([], "")
    with pytest.raises(SystemExit, match="outside the project"):                         # structural errors stay refusals, even missing
        config.from_toml({**base, "auto": {"reference_clones": ["../webshop-wt/nope"]}}, main)


def test_a_clone_git_cannot_read_is_a_warning_with_git_s_reason_not_a_refusal(tmp_path, git, monkeypatch):
    import subprocess
    base = {"project": {"repo": "acme/webshop"}, "worktrees": {"folder": "../webshop-wt"}}
    main, upstream = tmp_path / "webshop", tmp_path / "upstream-lib"
    main.mkdir()
    upstream.mkdir()
    git("init", "-q", cwd=upstream)
    real = subprocess.run

    def dubious(cmd, *a, **k):
        if cmd[:1] == ["git"] and "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 128, "", "fatal: detected dubious ownership in repository at 'x'\n"
                                               "To add an exception for this directory, call: ...\n")
        return real(cmd, *a, **k)
    monkeypatch.setattr(subprocess, "run", dubious)
    cfg = config.from_toml({**base, "auto": {"reference_clones": ["../upstream-lib"]}}, main)        # read, no refusal
    here, warning = config.present_reference_clones(cfg)
    assert here == [] and "dubious ownership" in warning and "no remote.origin.url" not in warning

    def slow(cmd, *a, **k):
        if cmd[:1] == ["git"]:
            assert k.get("timeout") == config.GIT_READ_SECONDS <= 5
            raise subprocess.TimeoutExpired(cmd, k["timeout"])
        return real(cmd, *a, **k)
    monkeypatch.setattr(subprocess, "run", slow)
    cfg = config.from_toml({**base, "auto": {"reference_clones": ["../upstream-lib"]}}, main)
    assert config.present_reference_clones(cfg) == ([], f"warning: [auto] reference_clones ../upstream-lib: git did not answer "
                                                         f"within {config.GIT_READ_SECONDS} s; this run goes without it")
    monkeypatch.setattr(subprocess, "run", real)                                         # read fine, no origin: still refused
    with pytest.raises(SystemExit, match="no remote.origin.url"):
        config.from_toml({**base, "auto": {"reference_clones": ["../upstream-lib"]}}, main)


def test_the_old_wait_quiet_minutes_key_is_refused_as_unknown():
    with pytest.raises(SystemExit):
        config.from_toml({"project": {"repo": "acme/webshop"}, "auto": {"wait_quiet_minutes": 30}}, ".")


def test_repo_must_be_owner_slash_name():
    with pytest.raises(SystemExit, match="owner/name"):
        config.from_toml({"project": {"repo": "webshop"}}, ".")


def test_labels_given_in_part_keep_the_other_defaults():
    cfg = config.from_toml({"project": {"repo": "acme/webshop"}, "issues": {"labels": {"in_dev": "on-dev"}}}, ".")
    assert cfg.labels["in_dev"] == "on-dev"
    assert cfg.labels["in_main"] == "in-main"
    assert cfg.labels["idea"] == "idea"


def test_lists_that_must_not_change_become_tuples_and_hints_are_free_text():
    cfg = config.from_toml({"project": {"repo": "acme/webshop"}, "commits": {"trailers": ["Why"]},
                            "land": {"generated": ["docs/SPEC.md"]}, "hints": {"deploy": "run deploy.ps1"}}, ".")
    assert cfg.trailers == ("Why",)
    assert cfg.generated == ("docs/SPEC.md",)
    assert cfg.hints == {"deploy": "run deploy.ps1"}


def test_the_worktrees_sit_beside_the_main_checkout_unless_a_folder_is_set(tmp_path):
    root = tmp_path / "webshop"
    assert config.Config(repo="acme/webshop", root=root).wt_dir == tmp_path / "webshop-wt"
    assert config.Config(repo="acme/webshop", root=root, worktree_folder="../wt").wt_dir == (root / "../wt").resolve()
    absolute = tmp_path / "elsewhere"
    assert config.Config(repo="acme/webshop", root=root, worktree_folder=str(absolute)).wt_dir == absolute


def test_python_in_a_command_is_the_interpreter_that_runs_saani():
    cfg = config.Config(landing=["{python}", "-m", "pytest", "-q"])
    assert cfg.command("landing") == [sys.executable, "-m", "pytest", "-q"]


def test_worker_branches_follow_the_issue_types():
    cfg = config.Config(types={"Task": "task", "Bug": "bug", "Chore": "chore"})
    assert cfg.worker_branch.match("chore/12-bump-deps")
    assert not cfg.worker_branch.match("feat/12-bump-deps")      # not a type of this project
    assert not cfg.worker_branch.match("chore/12-Bump")          # slugs are lower case
    assert cfg.hotfix_branch.match("bug/3-hotfix-login")


def test_load_outside_git_says_so(tmp_path):
    with pytest.raises(SystemExit, match="git checkout"):
        config.load(tmp_path)


def test_board_folders_accepts_only_work_deploy_and_auto():
    """#47: [board] folders is a table of known keys, so a typo or an old key is never silently ignored."""
    ok = config.from_toml({"project": {"repo": "acme/webshop"}, "board": {"folders": {"work": "w", "deploy": "d", "auto": "a"}}}, ".")
    assert ok.folders == {k: str((pathlib.Path(".").resolve() / v).resolve()) for k, v in {"work": "w", "deploy": "d", "auto": "a"}.items()}   # #154: relative -> resolved
    for folders, says in (({"longrun": "x"}, "`longrun` is now `auto`"), ({"wrok": "x"}, "unknown [board] folders key `wrok`"),
                          ({"auto": 3}, "must be a path"), ("C:/work", "must be a table")):
        with pytest.raises(SystemExit) as e:
            config.from_toml({"project": {"repo": "acme/webshop"}, "board": {"folders": folders}}, ".")
        assert says in str(e.value), (folders, str(e.value))


def test_tests_landing_is_the_key_and_the_old_tier1_is_still_read_with_a_message(capsys):
    """#48: [tests] tier1 is now [tests] landing; the old key keeps working and says so, both at once are refused."""
    cmd = ["{python}", "-m", "pytest", "-q"]
    assert config.from_toml({"project": {"repo": "acme/webshop"}, "tests": {"landing": cmd}}, ".").landing == cmd
    assert "tier1" not in capsys.readouterr().err
    config._warned.clear()
    assert config.from_toml({"project": {"repo": "acme/webshop"}, "tests": {"tier1": cmd}}, ".").landing == cmd
    assert "[tests] tier1 is now [tests] landing" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="keep only landing"):
        config.from_toml({"project": {"repo": "acme/webshop"}, "tests": {"tier1": cmd, "landing": cmd}}, ".")
    assert not hasattr(config.Config(), "tier1")


def test_relative_and_home_paths_and_placeholders(tmp_path, monkeypatch):
    from saani import deploy
    base = {"project": {"repo": "acme/webshop"}}
    main, here = tmp_path / "webshop", tmp_path / "webshop"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    data = {**base, "board": {"folders": {"work": ".", "deploy": "../webshop-main", "auto": "~/auto"}},
            "deploy": {"command": ["{python}", "{root}", "{deploy_dir}", "{sha}"]},
            "hints": {"hotfix_after_merge": "deploy from {deploy_dir} in {root}"}}
    cfg = config.from_toml(data, main, here)
    assert cfg.folders["work"] == str(here.resolve())
    assert cfg.folders["deploy"] == str((tmp_path / "webshop-main").resolve())
    assert cfg.folders["auto"] == str((tmp_path / "home" / "auto").resolve())
    assert cfg.deploy_dir == cfg.folders["deploy"]                       # [board] folders.deploy when [deploy] folder is empty
    cfg = config.from_toml({**data, "deploy": {**data["deploy"], "folder": "../elsewhere"}}, main, here)
    assert cfg.deploy_dir == str((tmp_path / "elsewhere").resolve())     # [deploy] folder wins
    assert config.from_toml(base, main).deploy_dir == str(main)          # neither set: the main checkout
    monkeypatch.setattr(config, "_current", cfg)
    assert deploy.expand(cfg.deploy_command, sha="abc")[1:] == [str(main), cfg.deploy_dir, "abc"]
    assert cfg.expand_text(cfg.hints["hotfix_after_merge"]) == f"deploy from {cfg.deploy_dir} in {main}"


def test_relative_paths_resolve_against_the_read_file_not_the_root(tmp_path):
    cfg = config.from_toml({"project": {"repo": "acme/webshop"}, "deploy": {"folder": "out"}}, tmp_path / "main", tmp_path / "wt")
    assert cfg.deploy_dir == str((tmp_path / "wt" / "out").resolve())


def test_absolute_paths_stay_as_written():
    cfg = config.from_toml({"project": {"repo": "acme/webshop"}, "board": {"folders": {"deploy": "C:/work/webshop-main"}},
                            "deploy": {"folder": "/srv/webshop"}}, ".")
    assert cfg.folders["deploy"] == "C:/work/webshop-main" and cfg.deploy_folder == "/srv/webshop"


def test_worktrees_setup_is_a_list_of_commands_read_with_python_expanded_and_empty_by_default():
    base = {"project": {"repo": "acme/webshop"}}
    assert config.from_toml(base, ".").setup == []
    cfg = config.from_toml({**base, "worktrees": {"setup": [["npm", "ci"], ["{python}", "-m", "pip", "install", "-e", "."]]}}, ".")
    assert cfg.setup == [["npm", "ci"], ["{python}", "-m", "pip", "install", "-e", "."]]
    assert cfg.setup_commands() == [["npm", "ci"], [sys.executable, "-m", "pip", "install", "-e", "."]]


@pytest.mark.parametrize("value", ["npm ci", ["npm", "ci"], [[]], [["npm", 3]]])
def test_a_worktrees_setup_that_is_not_a_list_of_commands_is_refused(value):
    with pytest.raises(SystemExit, match=r"\[worktrees\] setup"):
        config.from_toml({"project": {"repo": "acme/webshop"}, "worktrees": {"setup": value}}, ".")
