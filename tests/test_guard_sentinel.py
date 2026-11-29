"""saani/guard.py, saani sentinel in an auto run (docs/SAANI.md, The guard): exactly `saani sentinel --list`, `saani sentinel <name>` and
`saani sentinel <name> --dry-run`, the name one of [sentinel] scripts as the run started; everything else after `saani sentinel` is
refused, and ssh, scp, sftp and the other ways to reach a host stay refused."""
import json

import pytest

from saani import config, guard
from guard_helpers import AUTO_ON, fake_repo, hook, marker, post, ran, run_folder, sh, tool

pytestmark = pytest.mark.usefixtures("home")                                             # never the machine's real ~/.saani


@pytest.fixture
def sctx(ctx):
    """The `ctx` auto run, with two [sentinel] scripts: disk and app-errors."""
    c = guard.Context(ctx.cwd, wt_dir=ctx.wt_dir, folder=ctx.folder, temp=ctx.temp, main=ctx.main, repo="acme/webshop",
                      integration="dev", production="main", tests=ctx.tests, sentinel=["disk", "app-errors"])
    c.places = ctx.places
    return c


ALLOWED = [
    "saani sentinel disk", "saani sentinel app-errors", "saani sentinel --list", "saani sentinel disk --dry-run",
    "saani sentinel --dry-run disk", "python -I {plugin}/saani.py sentinel disk", "{plugin}/bin/saani sentinel --list",
    "saani sentinel disk 2>&1", "cd {work} && saani sentinel disk", "saani sentinel disk; saani status",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_the_allowed_forms_of_saani_sentinel(sctx, command):
    assert sh(sctx, command)[0] == "allow", command


REFUSED = [
    ("saani sentinel", "sentinel"),                                            # no name
    ("saani sentinel uptime", "sentinel"),                                     # not in [sentinel] scripts
    ("saani sentinel disk app-errors", "sentinel"),                            # two names
    ("saani sentinel disk disk", "sentinel"),
    ("saani sentinel --list --dry-run", "sentinel"),
    ("saani sentinel --dry-run --list", "sentinel"),
    ("saani sentinel --list disk", "sentinel"),
    ("saani sentinel --list --list", "sentinel"),
    ("saani sentinel disk --dry-run --dry-run", "sentinel"),
    ("saani sentinel --dry-run", "sentinel"),                                  # dry-run without a name
    ("saani sentinel disk --dry", "sentinel"),                                 # an abbreviation (argparse would take it)
    ("saani sentinel --li", "sentinel"),
    ("saani sentinel --list=yes", "sentinel"),
    ("saani sentinel disk --dry-run=1", "sentinel"),
    ("saani sentinel disk --host evil.example.com", "sentinel"),               # an option off the list
    ("saani sentinel disk -v", "sentinel"),
    ("saani sentinel -- disk", "sentinel"),
    ("saani sentinel Disk", "sentinel"),                                       # not a plain name
    ("saani sentinel 'disk x'", "sentinel"),                                   # a quoted name with a space
    ("saani sentinel 'disk;id'", "sentinel"),
    ("saani sentinel src/app.py", "sentinel"),                                 # a path
    ("saani sentinel {work}/src", "sentinel"),
    ("saani sentinel disk {work}/src", "sentinel"),
    ("saani sentinel {home}/.ssh/id_rsa", "secret"),                           # the key's kind of path: a secret, as everywhere
    ("saani sentinel disk ~/.ssh/id_rsa", "secret"),
    ("saani sentinel db-token", "secret"),                                     # a name read as a secret path
    ("saani sentinel my-secret", "secret"),
    ("saani sentinel credentials", "secret"),
    ("saani sentinel dis*", "glob"),                                           # a name with a glob
    ("saani sentinel disk | head", "sentinel"),                                # in a pipe
    ("saani status | saani sentinel disk", "sentinel"),
    ("saani sentinel disk &", "sentinel"),                                     # in the background
    ("saani sentinel disk & saani status", "sentinel"),
    ("saani sentinel disk > out.txt", "redirect"),                             # a redirection
    ("saani sentinel disk >> out.txt", "redirect"),
    ("saani sentinel $(echo disk)", "unsure"),                                 # shell metacharacters
    ("saani sentinel `echo disk`", "unsure"),
    ("saani sentinel disk && ssh shop.example.com", "not on the list"),
]


@pytest.mark.parametrize("command, code", REFUSED)
def test_every_other_form_of_saani_sentinel_is_refused(sctx, command, code):
    verdict = sh(sctx, command)
    assert verdict[0] == "deny" and verdict[2] == code, (command, verdict)


@pytest.mark.parametrize("command", [
    "ssh shop.example.com", "ssh -i {home}/.ssh/id_rsa -l webshop shop.example.com disk", "ssh.exe shop.example.com disk",
    "scp shop.example.com:/var/log/app.log .", "sftp shop.example.com", "rsync -e ssh shop.example.com:/x .", "plink shop.example.com",
    "C:/Windows/System32/OpenSSH/ssh.exe shop.example.com", "telnet shop.example.com", "nc shop.example.com 22",
])
def test_ssh_and_every_other_way_to_a_host_stay_refused(sctx, command):
    verdict = sh(sctx, command)
    assert verdict[0] == "deny", command
    assert verdict[2] in ("not on the list", "secret"), (command, verdict)


def test_the_refusal_says_how_to_go_on(sctx):
    reason = sh(sctx, "saani sentinel uptime")[1]
    assert "[sentinel] scripts" in reason and "saani sentinel --list" in reason


def test_without_sentinel_scripts_only_the_list_passes(ctx):
    assert sh(ctx, "saani sentinel --list")[0] == "allow"
    assert sh(ctx, "saani sentinel disk")[2] == "sentinel"
    assert sh(ctx, "saani sentinel disk --dry-run")[2] == "sentinel"


def test_the_guard_drops_a_name_saani_toml_would_refuse(ctx):
    c = guard.Context(ctx.cwd, wt_dir=ctx.wt_dir, folder=ctx.folder, temp=ctx.temp, main=ctx.main,
                      sentinel=["disk", "db-token", "Upper", "../x", 5, "x" * 41])
    assert c.sentinel == {"disk"}


def test_the_guard_s_name_rules_are_saani_toml_s():
    assert guard.SENTINEL_NAME.pattern == config.SENTINEL_NAME.pattern
    assert guard.SENTINEL_BANNED == config.SENTINEL_BANNED


def test_the_key_stays_a_secret_for_every_other_command_and_tool(sctx):
    assert sh(sctx, "cat {home}/.ssh/id_rsa")[2] == "secret"
    assert tool(sctx, "Read", file_path="{home}/.ssh/id_rsa")[2] == "secret"
    assert tool(sctx, "Grep", pattern="KEY", path="{home}/.ssh")[0] == "deny"


def test_the_run_cannot_add_a_name_to_saani_toml(sctx):
    assert tool(sctx, "Edit", file_path="{main}/saani.toml", old_string="x", new_string="y")[0] == "deny"
    assert tool(sctx, "Write", file_path="{work}/saani.toml", content="[sentinel]\n")[0] == "deny"


def registered(tmp_path, home, monkeypatch):
    """A registered auto run of acme/webshop whose saani.toml lists disk and app-errors; returns the issue's worktree."""
    import tempfile
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))                     # pytest's tmp_path is inside the real temp
    main, work = fake_repo(tmp_path, toml='[project]\nrepo = "acme/webshop"\n\n[worktrees]\nfolder = "../webshop-wt"\n\n'
                                          '[tests]\nlanding = ["{python}", "-m", "pytest", "-q"]\n\n'
                                          '[sentinel]\nhost = "shop.example.com"\nuser = "webshop"\n'
                                          'scripts = { disk = "disk space", app-errors = "the last errors" }\n')
    run = run_folder(tmp_path, main)
    post(home, run, AUTO_ON, ran(marker("run-1", run)))
    return work


def test_the_bash_tool_s_run_in_background_is_refused_for_saani_sentinel(sctx):
    assert tool(sctx, "Bash", command="saani sentinel disk", run_in_background=True)[2] == "sentinel"
    assert tool(sctx, "Bash", command="saani sentinel --list", run_in_background=True)[2] == "sentinel"
    assert tool(sctx, "Bash", command="saani status && saani sentinel disk", run_in_background=True)[2] == "sentinel"
    assert tool(sctx, "Bash", command="saani sentinel disk", run_in_background="yes")[2] == "sentinel"
    assert tool(sctx, "Bash", command="saani sentinel disk", run_in_background=False)[0] == "allow"
    assert tool(sctx, "Bash", command="saani status", run_in_background=True)[0] == "allow"        # only the Sentinel


def test_run_in_background_is_refused_through_the_hook_and_logged(tmp_path, home, monkeypatch):
    work = registered(tmp_path, home, monkeypatch)
    out = hook(home, work, "Bash", command="saani sentinel disk", run_in_background=True)
    assert out["permissionDecision"] == "deny" and "background" in out["permissionDecisionReason"]
    rows = [json.loads(line) for line in (home / ".saani" / "auto" / guard.REFUSALS).read_text().splitlines()]
    assert rows[-1]["reason"] == "sentinel" and rows[-1]["word"] == "saani"
    assert hook(home, work, "Bash", command="saani sentinel disk")["permissionDecision"] == "allow"


def test_a_registered_run_takes_the_names_from_saani_toml_and_logs_the_refusal(tmp_path, home, monkeypatch):
    work = registered(tmp_path, home, monkeypatch)
    assert sorted(guard.state("s-1")["sentinel_scripts"]) == ["app-errors", "disk"]
    assert hook(home, work, "Bash", command="saani sentinel disk")["permissionDecision"] == "allow"
    out = hook(home, work, "Bash", command="saani sentinel uptime")
    assert out["permissionDecision"] == "deny" and "[sentinel] scripts" in out["permissionDecisionReason"]
    rows = [json.loads(line) for line in (home / ".saani" / "auto" / guard.REFUSALS).read_text().splitlines()]
    assert rows[-1]["reason"] == "sentinel" and rows[-1]["word"] == "saani"
    out = hook(home, work, "Bash", command="ssh shop.example.com disk")
    assert out["permissionDecision"] == "deny"
    rows = [json.loads(line) for line in (home / ".saani" / "auto" / guard.REFUSALS).read_text().splitlines()]
    assert rows[-1]["reason"] == "not on the list"


def test_an_entry_without_sentinel_scripts_reads_none(tmp_path, home):
    guard.turn_on("s-1", "r", tmp_path / "webshop", tmp_path / "webshop-wt")
    assert guard.state("s-1")["sentinel_scripts"] == []
    assert guard.context(tmp_path, {"wt_dir": str(tmp_path / "webshop-wt")}).sentinel == set()
