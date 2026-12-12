"""saani/guard.py, [auto] not_secret (#189): the files the owner lists in saani.toml are skipped by the "secret"/"token" name rule (a source
file named after a token is code, not a secret); every other secret rule holds, and a Grep refused for a secret file names it."""
import os
import pathlib

import pytest

from saani import config, guard
from guard_helpers import AUTO_ON, fake_repo, hook, marker, post, ran, run_folder, sh, tool

pytestmark = pytest.mark.usefixtures("home")                                             # never the machine's real ~/.saani

LISTED = ["tests/**/test_*token*.py", "docs/secret-handling.md", "config/.env.example", "deploy/credentials.toml", "keys/token.pem"]


def with_list(ctx, patterns=LISTED, clones=()):
    c = guard.Context(ctx.cwd, wt_dir=ctx.wt_dir, folder=ctx.folder, temp=ctx.temp, main=ctx.main, repo="acme/webshop",
                      integration="dev", production="main", tests=ctx.tests, clones=list(clones), not_secret=patterns)
    c.places = ctx.places
    return c


def put(base, rel, text="x"):
    p = pathlib.Path(base) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


@pytest.mark.parametrize("pattern, path, matches", [
    ("tests/**/test_*token*.py", "tests/test_first_token.py", True),
    ("tests/**/test_*token*.py", "tests/browser/slow/test_first_token_parser.py", True),
    ("tests/**/test_*token*.py", "src/test_first_token.py", False),
    ("tests/**/test_*token*.py", "tests/test_first_token.txt", False),
    ("tests/*token*.py", "tests/a/token.py", False),                                     # * stays inside one part
    ("docs/secret-handling.md", "docs/secret-handling.md", True),
    ("docs/secret-handling.md", "docs/secret-handlingXmd", False),                       # a dot is a dot
    ("src/tok?n.py", "src/token.py", True),
    ("**/token_counter.py", "token_counter.py", True),
    ("**/token_counter.py", "a/b/token_counter.py", True),
    ("src\\token.py", "src/token.py", True),                                             # a backslash is a /
])
def test_a_pattern_matches_paths_inside_the_checkout(pattern, path, matches):
    assert bool(guard.not_secret_rx(pattern).fullmatch(path)) is matches


@pytest.mark.parametrize("bad", ["", "/etc/token", "C:/x/token.py", "c:token.py", "../token.py", "tests/../token.py", "./token.py",
                                 "tests//token.py", "**", "*", "tests/**", "tests/*", "tests/?", "tests/a**b/token.py",
                                 "tests/[ab]token.py", "tests/{a,b}token.py", "token.py:$DATA", 3, None])
def test_a_pattern_that_is_not_a_file_pattern_relative_to_the_checkout_is_refused(bad):
    assert guard.not_secret_rx(bad) is None


def test_without_the_list_a_source_file_named_after_a_token_blocks_grep_and_read_and_the_refusal_names_it(ctx):
    put(ctx.places["work"], "tests/test_first_token.py")
    out = tool(ctx, "Grep", pattern="x", path="{work}", glob="*.py")
    assert out[2] == "secret" and "tests/test_first_token.py" in out[1] and "[auto] not_secret" in out[1]
    assert tool(ctx, "Read", file_path="{work}/tests/test_first_token.py")[2] == "secret"
    assert tool(ctx, "Edit", file_path="{work}/tests/test_first_token.py")[2] == "secret"


def test_a_grep_refused_for_a_secret_file_names_it(ctx):
    put(ctx.places["work"], "config/.env")
    out = tool(ctx, "Grep", pattern="x", path="{work}")
    assert out[2] == "secret" and "config/.env" in out[1]


def test_a_listed_file_is_read_searched_and_edited(ctx):
    c = with_list(ctx)
    put(ctx.places["work"], "tests/browser/test_first_token.py")
    put(ctx.places["work"], "docs/secret-handling.md")
    put(ctx.places["work"], "src/app.py")
    assert tool(c, "Grep", pattern="x", path="{work}", glob="*.py")[0] == "allow"
    assert tool(c, "Grep", pattern="x", path="{work}")[0] == "allow"
    assert tool(c, "Grep", pattern="x", path="{work}/tests/browser/test_first_token.py")[0] == "allow"
    assert tool(c, "Read", file_path="{work}/tests/browser/test_first_token.py")[0] == "allow"
    assert tool(c, "Read", file_path="{work}/docs/secret-handling.md")[0] == "allow"
    assert tool(c, "Edit", file_path="{work}/tests/browser/test_first_token.py")[0] == "allow"
    assert tool(c, "Read", file_path="{run}/tests/test_token.py")[0] == "allow"          # the run's folder is a checkout too


def test_a_file_the_list_does_not_match_stays_a_secret(ctx):
    c = with_list(ctx)
    put(ctx.places["work"], "tests/browser/test_first_token.py")
    put(ctx.places["work"], "src/api_token.py")
    out = tool(c, "Grep", pattern="x", path="{work}", glob="*.py")
    assert out[2] == "secret" and "src/api_token.py" in out[1]
    assert tool(c, "Read", file_path="{work}/src/api_token.py")[2] == "secret"


@pytest.mark.parametrize("rel", ["config/.env.example", "deploy/credentials.toml", "keys/token.pem"])
def test_the_hard_rules_never_yield_to_the_list(ctx, rel):
    c = with_list(ctx)
    put(ctx.places["work"], rel)
    assert tool(c, "Read", file_path="{work}/" + rel)[2] == "secret", rel
    assert tool(c, "Edit", file_path="{work}/" + rel)[2] == "secret", rel
    assert tool(c, "Grep", pattern="x", path="{work}")[2] == "secret", rel


def test_the_list_holds_only_inside_a_worktree_the_run_s_folder_or_a_reference_clone(ctx, tmp_path):
    c = with_list(ctx)
    for base in (ctx.places["home"], ctx.places["main"], ctx.places["temp"], ctx.places["wt"]):
        put(base, "tests/test_first_token.py")
    assert tool(c, "Read", file_path="{home}/tests/test_first_token.py")[2] == "secret"
    assert tool(c, "Read", file_path="{main}/tests/test_first_token.py")[2] == "secret"
    assert tool(c, "Read", file_path="{temp}/tests/test_first_token.py")[2] == "secret"
    assert tool(c, "Read", file_path="{wt}/tests/test_first_token.py")[2] == "secret"    # a folder of the worktrees folder, its own root
    clone = tmp_path / "upstream-lib"
    put(clone, "tests/test_first_token.py")
    cc = with_list(ctx, clones=[str(clone)])
    assert cc.listed(str(clone / "tests" / "test_first_token.py"))
    assert tool(cc, "Read", file_path=str(clone / "tests" / "test_first_token.py"))[0] == "allow"


def test_a_link_with_a_listed_name_is_judged_where_it_leads(ctx, tmp_path):
    c = with_list(ctx)
    outside = put(tmp_path / "elsewhere", "api_token.txt")
    link = pathlib.Path(ctx.places["work"]) / "tests" / "test_first_token.py"
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("this machine cannot make a symbolic link")
    assert not c.listed(str(link))
    assert tool(c, "Read", file_path="{work}/tests/test_first_token.py")[2] == "secret"


def test_a_folder_link_below_a_worktree_is_judged_where_it_leads_by_read_and_by_grep_s_walk(ctx, tmp_path):
    """A junction (no privilege needed on Windows) or a folder symlink: the file below it has a listed path in the worktree, but it lives
    outside every checkout, so the name rule holds."""
    c = with_list(ctx)
    put(tmp_path / "elsewhere", "test_first_token.py")
    src = pathlib.Path(ctx.places["work"]) / "tests" / "linked"
    src.parent.mkdir(parents=True, exist_ok=True)
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(tmp_path / "elsewhere"), str(src))
        else:
            os.symlink(tmp_path / "elsewhere", src, target_is_directory=True)
    except (OSError, NotImplementedError, ImportError, AttributeError):
        pytest.skip("no folder link can be made here")
    assert not c.listed(str(src / "test_first_token.py"))
    assert tool(c, "Read", file_path="{work}/tests/linked/test_first_token.py")[2] == "secret"
    out = tool(c, "Grep", pattern="x", path="{work}", glob="*.py")
    assert out[2] == "secret" and "test_first_token.py" in out[1]


def test_a_stream_of_a_listed_file_is_not_listed(ctx):
    c = with_list(ctx)
    listed = put(ctx.places["work"], "tests/test_first_token.py")
    if os.name == "nt":
        pathlib.Path(str(listed) + ":hidden").write_text("s")                            # a real stream: Windows keeps its name resolved
    assert not c.listed(os.path.join(ctx.places["work"], "tests", "test_first_token.py:hidden"))
    assert tool(c, "Read", file_path="{work}/tests/test_first_token.py:hidden")[0] == "deny"


def test_a_listed_file_can_be_staged_committed_and_tested_in_a_shell_command(ctx):
    c = with_list(ctx)
    put(ctx.places["work"], "tests/test_first_token.py")
    put(ctx.places["work"], "src/api_token.py")
    for command in ("git add tests/test_first_token.py", "git -C {work} add tests/test_first_token.py",
                    "git diff -- tests/test_first_token.py", "rm tests/test_first_token.py",
                    "saani test --worktree {work} -- python -m pytest -q tests/test_first_token.py"):
        assert sh(c, command)[0] == "allow", command
        assert sh(ctx, command)[2] == "secret", command                                  # no list: refused as before
    assert sh(c, "git add src/api_token.py")[2] == "secret"                              # not listed
    assert sh(c, "git add tests/test_other_token.py")[2] == "secret"                     # listed by name, but no such file


def test_no_list_changes_nothing(ctx):
    assert with_list(ctx, patterns=()).not_secret == [] and ctx.not_secret == []
    assert not ctx.listed(os.path.join(ctx.places["work"], "tests", "test_first_token.py"))


def test_saani_toml_reads_and_checks_the_list():
    base = {"project": {"repo": "acme/webshop"}}
    assert config.from_toml(base, ".").not_secret == ()
    assert config.from_toml({**base, "auto": {"not_secret": ["tests/**/test_*token*.py"]}}, ".").not_secret == ("tests/**/test_*token*.py",)
    with pytest.raises(SystemExit, match="must be a list of path patterns"):
        config.from_toml({**base, "auto": {"not_secret": "tests/test_token.py"}}, ".")
    for bad in ("../token.py", "/abs/token.py", "tests/**"):
        with pytest.raises(SystemExit, match="is not a file pattern relative to the checkout"):
            config.from_toml({**base, "auto": {"not_secret": [bad]}}, ".")


def test_a_registered_run_takes_the_list_from_saani_toml_as_it_started(tmp_path, home, monkeypatch):
    import tempfile
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))                     # pytest's tmp_path is inside the real temp
    main, work = fake_repo(tmp_path, toml='[project]\nrepo = "acme/webshop"\n\n[worktrees]\nfolder = "../webshop-wt"\n\n'
                                          '[tests]\nlanding = ["{python}", "-m", "pytest", "-q"]\n\n'
                                          '[auto]\nnot_secret = ["tests/**/test_*token*.py"]\n')
    run = run_folder(tmp_path, main)
    post(home, run, AUTO_ON, ran(marker("run-1", run)))
    assert guard.state("s-1")["not_secret"] == ["tests/**/test_*token*.py"]
    put(work, "tests/test_first_token.py")
    assert hook(home, work, "Read", file_path=str(work / "tests" / "test_first_token.py"))["permissionDecision"] == "allow"
    # The run cannot widen its list: saani.toml is protected, and the record keeps the list it started with.
    assert hook(home, work, "Edit", file_path=str(main / "saani.toml"))["permissionDecision"] == "deny"
    toml = main / "saani.toml"
    toml.write_text(toml.read_text().replace('"tests/**/test_*token*.py"', '"tests/**/test_*token*.py", "src/*token*.py"'))
    assert guard.state("s-1")["not_secret"] == ["tests/**/test_*token*.py"]                # the record, not the file
    put(work, "src/api_token.py")
    assert hook(home, work, "Read", file_path=str(work / "src" / "api_token.py"))["permissionDecision"] == "deny"


def test_an_entry_without_the_list_reads_none(tmp_path):
    guard.turn_on("s-1", "r", tmp_path / "webshop", tmp_path / "webshop-wt")
    assert guard.state("s-1")["not_secret"] == []
    assert guard.context(tmp_path, {"wt_dir": str(tmp_path / "webshop-wt")}).not_secret == []
