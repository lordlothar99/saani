"""saani/sentinel.py and the [sentinel] settings: ssh is never started for real (a fake process stands in), no network, no real key."""
import argparse
import builtins
import io
import os
import subprocess

import pytest

from saani import config, sentinel

SCRIPTS = {"disk": "disk space and inventory", "app-errors": "the last application errors"}
KEY_TEXT = "PRIVATE-KEY-CONTENT-never-shown"
SSH = "/usr/bin/ssh"


def fwd(p):
    return str(p).replace("\\", "/")


def setup(tmp_path, write_key=True, **settings):
    """The settings of acme/webshop with a [sentinel] section (the key outside the main checkout and the worktrees folder)."""
    key = tmp_path / "keys" / "webshop-sentinel"
    if write_key:
        key.parent.mkdir(parents=True, exist_ok=True)
        key.write_text(KEY_TEXT, encoding="utf-8")
    s = {"host": "shop.example.com", "user": "webshop", "key": fwd(key), "scripts": dict(SCRIPTS), **settings}
    return config.use(config.from_toml({"project": {"repo": "acme/webshop"}, "sentinel": s}, tmp_path / "webshop")), key


def refused(tmp_path, **settings):
    with pytest.raises(SystemExit) as e:
        setup(tmp_path, **settings)
    return str(e.value)


def args(*names, list=False, dry_run=False):                 # noqa: A002 - the option's own name
    return argparse.Namespace(name=[*names], list=list, dry_run=dry_run)


class FakeProc:
    """What subprocess.Popen gives: stdout and stderr as bytes, a return code, or a timeout on the first wait."""
    made = []

    def __init__(self, argv, out=b"", err=b"", code=0, hang=False, **kwargs):
        self.argv, self.kwargs = argv, kwargs
        self.stdout, self.stderr = io.BytesIO(out), io.BytesIO(err)
        self.code, self.hang, self.killed = code, hang, False

    def wait(self, timeout=None):
        if self.hang and not self.killed:
            raise subprocess.TimeoutExpired(self.argv, timeout)
        return -9 if self.killed else self.code

    def kill(self):
        self.killed = True


@pytest.fixture
def fake(monkeypatch):
    """fake(out=..., err=..., code=..., hang=...): the next ssh is this fake process; the list of those made is returned."""
    made = []
    monkeypatch.setattr(sentinel, "worktrees", lambda root: [])
    monkeypatch.setattr(sentinel, "find_ssh", lambda skip=(): SSH)

    def install(**behaviour):
        def popen(argv, **kwargs):
            p = FakeProc(argv, **behaviour, **kwargs)
            made.append(p)
            return p
        monkeypatch.setattr(sentinel.subprocess, "Popen", popen)
        return made
    return install


@pytest.fixture
def no_ssh(monkeypatch):
    monkeypatch.setattr(sentinel, "worktrees", lambda root: [])
    monkeypatch.setattr(sentinel, "find_ssh", lambda skip=(): SSH)

    def popen(*a, **k):
        raise AssertionError("ssh must not start")
    monkeypatch.setattr(sentinel.subprocess, "Popen", popen)


# ---------------------------------------------------------------- the settings

def test_defaults_and_a_full_section_are_read(tmp_path):
    c = config.Config()
    assert (c.sentinel_port, c.sentinel_timeout_seconds, c.sentinel_max_output_kb) == (22, 60, 256)
    assert c.sentinel_redact_emails is True and c.sentinel_redact_ips is True and c.sentinel_key == ""
    c, key = setup(tmp_path, port=2222, known_hosts="~/.ssh/webshop_known_hosts", timeout_seconds=300, max_output_kb=64,
                   redact_emails=False, redact_ips=False, redact_extra=["ORD-[0-9]{6}"])
    assert (c.sentinel_host, c.sentinel_user, c.sentinel_port) == ("shop.example.com", "webshop", 2222)
    assert c.sentinel_scripts == SCRIPTS and c.sentinel_redact_extra == ("ORD-[0-9]{6}",)
    assert c.sentinel_known_hosts == "~/.ssh/webshop_known_hosts"
    assert os.path.isabs(sentinel.known_hosts_path(c)) and sentinel.known_hosts_path(c).endswith("webshop_known_hosts")


def test_known_hosts_is_treated_like_the_key(tmp_path):
    assert "absolute path or ~/" in refused(tmp_path, known_hosts="config/known_hosts")
    for inside in (tmp_path / "webshop" / "known_hosts", tmp_path / "webshop-wt" / "12-cart" / "known_hosts"):
        message = refused(tmp_path, known_hosts=fwd(inside))
        assert "[sentinel] known_hosts is inside" in message and "never lives in a repo" in message
    c, _ = setup(tmp_path, known_hosts=fwd(tmp_path / "ssh" / "known_hosts"))
    assert c.sentinel_known_hosts == fwd(tmp_path / "ssh" / "known_hosts")


def test_a_known_hosts_inside_a_worktree_git_lists_is_refused_at_run_time(tmp_path, no_ssh, capsys, monkeypatch):
    setup(tmp_path, known_hosts=fwd(tmp_path / "elsewhere" / "known_hosts"))
    monkeypatch.setattr(sentinel, "worktrees", lambda root: [str(tmp_path / "elsewhere")])
    assert sentinel.run(args("disk")) == sentinel.REFUSED
    assert "[sentinel] known_hosts is inside" in capsys.readouterr().err


def test_an_unknown_sentinel_setting_is_refused(tmp_path):
    assert "unknown setting [sentinel] hosts" in refused(tmp_path, hosts="x")


@pytest.mark.parametrize("name", ["Disk", "-disk", "_disk", "a b", "../x", "x;ls", "", "a" * 41, "dïsk"])
def test_a_script_name_that_is_not_plain_is_refused(tmp_path, name):
    message = refused(tmp_path, scripts={name: "x"})
    assert "[sentinel] scripts" in message and "not a plain name" in message


@pytest.mark.parametrize("name", ["db-secrets", "token-list", "credentials", "my_secret", "id_rsa", "id_ed25519-check", "npmrc"])
def test_a_script_name_the_guard_reads_as_a_secret_path_is_refused(tmp_path, name):
    message = refused(tmp_path, scripts={name: "x"})
    assert "guard" in message and "rename the script" in message


def test_a_script_needs_a_one_line_description(tmp_path):
    assert "one-line description" in refused(tmp_path, scripts={"disk": "two\nlines"})
    assert "one-line description" in refused(tmp_path, scripts={"disk": 3})
    assert "table of name" in refused(tmp_path, scripts=["disk"])


@pytest.mark.parametrize("field,value", [("host", "-oProxyCommand=x"), ("host", "shop example.com"), ("user", "-l"),
                                         ("user", "web shop"), ("host", "shop\texample"), ("user", 5)])
def test_host_and_user_are_one_word_without_a_leading_dash(tmp_path, field, value):
    assert f"[sentinel] {field} must be one word" in refused(tmp_path, **{field: value})


@pytest.mark.parametrize("field,value,words", [
    ("port", 0, "port must be"), ("port", "22", "port must be"), ("port", True, "port must be"),
    ("timeout_seconds", 301, "at most 300"), ("timeout_seconds", 0, "more than 0"),
    ("max_output_kb", 0, "max_output_kb"), ("max_output_kb", 1.5, "max_output_kb"),
    ("redact_emails", "yes", "true or false"), ("redact_ips", 1, "true or false"),
    ("redact_extra", "ORD-1", "list of regular expressions"), ("redact_extra", ["(a+)+"], "backtrack"),
    ("redact_extra", ["[unclosed"], "not a valid regular expression"),
    ("known_hosts", "C:/my files/known", "known_hosts"), ("known_hosts", "~/%h_known", "known_hosts")])
def test_the_other_settings_are_checked(tmp_path, field, value, words):
    assert words in refused(tmp_path, **{field: value})


def test_a_key_inside_the_main_checkout_or_the_worktrees_folder_is_refused(tmp_path):
    for inside in (tmp_path / "webshop" / "keys" / "k", tmp_path / "webshop-wt" / "12-cart" / "k"):
        message = refused(tmp_path, key=fwd(inside))
        assert "[sentinel] key is inside" in message and "never lives in a repo" in message


def test_a_key_must_be_absolute_or_home_relative_and_never_expandable(tmp_path):
    assert "absolute path or ~/" in refused(tmp_path, key="keys/webshop-sentinel")
    assert "% or $" in refused(tmp_path, key="~/.ssh/%u-sentinel")
    assert "never its content" in refused(tmp_path, key=["-----BEGIN"])
    c, _ = setup(tmp_path, key="~/.ssh/webshop-sentinel")
    assert c.sentinel_key == "~/.ssh/webshop-sentinel"
    c, _ = setup(tmp_path, key="")
    assert c.sentinel_key == ""


# ---------------------------------------------------------------- the ssh command

def test_the_ssh_command_without_known_hosts():
    assert sentinel.ssh_argv("shop.example.com", "webshop", 22, "/keys/webshop-sentinel", "disk", ssh=SSH) == [
        SSH, "-F", "none", "-i", "/keys/webshop-sentinel",
        "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
        "-o", "BatchMode=yes", "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
        "-T", "-a", "-o", "ForwardAgent=no", "-x", "-o", "ClearAllForwardings=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
        "-o", "ConnectTimeout=10", "-p", "22", "-l", "webshop", "--", "shop.example.com", "disk"]


def test_the_ssh_command_with_known_hosts():
    argv = sentinel.ssh_argv("shop.example.com", "webshop", 2222, "<key>", "app-errors", "/etc/webshop/known_hosts")
    assert argv == [
        "ssh", "-F", "none", "-i", "<key>",
        "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
        "-o", "BatchMode=yes", "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
        "-T", "-a", "-o", "ForwardAgent=no", "-x", "-o", "ClearAllForwardings=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no", "-o", "UserKnownHostsFile=/etc/webshop/known_hosts",
        "-o", "ConnectTimeout=10", "-p", "2222", "-l", "webshop", "--", "shop.example.com", "app-errors"]


def test_no_ssh_config_file_is_read():
    assert sentinel.ssh_argv("h", "u", 22, "k", "disk")[1:3] == ["-F", "none"]
    assert "devnull" not in open(sentinel.__file__, encoding="utf-8").read()


def test_ssh_is_found_only_in_absolute_path_folders_never_the_current_one(tmp_path, monkeypatch):
    here, bin_dir = tmp_path / "here", tmp_path / "bin"
    here.mkdir()
    bin_dir.mkdir()
    name = "ssh.exe" if os.name == "nt" else "ssh"
    for folder in (here, bin_dir):
        (folder / name).write_text("")
        (folder / name).chmod(0o755)
    monkeypatch.chdir(here)
    monkeypatch.setenv("PATHEXT", ".EXE")
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", "here", str(bin_dir)]))
    assert os.path.normcase(sentinel.find_ssh()) == os.path.normcase(str(bin_dir / name))
    monkeypatch.setenv("PATH", os.pathsep.join([".", "here"]))
    assert sentinel.find_ssh() == ""


def test_ssh_in_a_folder_inside_a_worktree_is_not_taken(tmp_path, monkeypatch):
    worktree, system = tmp_path / "wt", tmp_path / "system"
    venv = worktree / ".venv" / "Scripts"
    venv.mkdir(parents=True)
    system.mkdir()
    name = "ssh.exe" if os.name == "nt" else "ssh"
    for folder in (venv, system):
        (folder / name).write_text("")
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(venv), str(system)]))
    assert os.path.normcase(sentinel.find_ssh(skip=(worktree,))) == os.path.normcase(str(system / name))
    monkeypatch.setenv("PATH", str(venv))
    assert sentinel.find_ssh(skip=(worktree,)) == ""


@pytest.mark.skipif(os.name != "nt", reason="PATHEXT and cmd.exe are Windows only")
def test_on_windows_only_ssh_exe_is_taken_never_a_cmd_or_bat(tmp_path, monkeypatch):
    early, late = tmp_path / "early", tmp_path / "late"
    early.mkdir()
    late.mkdir()
    for n in ("ssh.cmd", "ssh.bat", "ssh.com"):
        (early / n).write_text("")
    (late / "ssh.exe").write_text("")
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    monkeypatch.setenv("PATH", os.pathsep.join([str(early), str(late)]))
    assert os.path.normcase(sentinel.find_ssh()) == os.path.normcase(str(late / "ssh.exe"))


def test_no_ssh_on_the_path_is_3_and_starts_nothing(tmp_path, no_ssh, monkeypatch, capsys):
    setup(tmp_path)
    monkeypatch.setattr(sentinel, "find_ssh", lambda skip=(): "")
    assert sentinel.run(args("disk")) == sentinel.NO_CONNECTION
    assert "no ssh in the folders of the PATH" in capsys.readouterr().err


# ---------------------------------------------------------------- the name

@pytest.mark.parametrize("names,words", [
    ([], "name the script"), (["nope"], "not in [sentinel] scripts"), (["../x"], "not a plain name"), (["a b"], "not a plain name"),
    ([";ls"], "not a plain name"), (["-o"], "not a plain name"), ([""], "not a plain name"), (["disk", "extra"], "one name only"),
    (["disk\n"], "not a plain name"), (["DISK"], "not a plain name")])
def test_only_one_plain_listed_name_passes(names, words):
    assert words in sentinel.name_problem(names, SCRIPTS)


def test_a_listed_name_passes():
    assert sentinel.name_problem(["disk"], SCRIPTS) == "" and sentinel.name_problem(["app-errors"], SCRIPTS) == ""


@pytest.mark.parametrize("names", [["nope"], ["../x"], ["a b"], [";ls"], [""], ["disk", "extra"], []])
def test_a_refused_name_starts_no_ssh(tmp_path, no_ssh, capsys, names):
    setup(tmp_path)
    assert sentinel.run(args(*names)) == sentinel.REFUSED
    assert "refused" in capsys.readouterr().err


def parser():
    p = argparse.ArgumentParser(prog="saani")
    sentinel.add_parsers(p.add_subparsers(dest="cmd", required=True))
    return p


def test_an_option_like_name_or_an_unknown_option_is_refused_by_the_command_line(tmp_path, no_ssh):
    setup(tmp_path)
    for argv in (["sentinel", "-o"], ["sentinel", "disk", "-o", "ProxyCommand=x"], ["sentinel", "--", "-o"]):
        try:
            parsed = parser().parse_args(argv)
        except SystemExit as e:
            assert e.code == 2
            continue
        assert parsed.run(parsed) == sentinel.REFUSED


def test_a_trailing_argument_is_refused(tmp_path, no_ssh):
    setup(tmp_path)
    parsed = parser().parse_args(["sentinel", "disk", "ls"])
    assert parsed.run(parsed) == sentinel.REFUSED


def test_help_says_what_it_does(capsys):
    with pytest.raises(SystemExit) as e:
        parser().parse_args(["sentinel", "--help"])
    assert e.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "named diagnostic" in out and "redacted" in out and "--list" in out and "--dry-run" in out


# ---------------------------------------------------------------- --list, --dry-run, the key

def test_list_prints_the_names_and_starts_no_ssh(tmp_path, no_ssh, capsys):
    setup(tmp_path, write_key=False)
    assert sentinel.run(args(list=True)) == 0
    out = capsys.readouterr().out
    assert "disk" in out and "disk space and inventory" in out and "app-errors" in out and "the last application errors" in out
    assert sentinel.run(args("disk", list=True)) == sentinel.REFUSED


def test_dry_run_prints_the_command_with_key_shown_and_never_opens_the_key(tmp_path, no_ssh, capsys, monkeypatch):
    c, key = setup(tmp_path, write_key=False)               # the key file does not exist
    opened = []
    real_open, real_os_open = builtins.open, os.open
    monkeypatch.setattr(builtins, "open", lambda f, *a, **k: opened.append(f) or real_open(f, *a, **k))
    monkeypatch.setattr(os, "open", lambda f, *a, **k: opened.append(f) or real_os_open(f, *a, **k))
    assert sentinel.run(args("disk", dry_run=True)) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"dry-run: {SSH} -F none ") and "-i <key>" in out and "UpdateHostKeys=no" in out and out.rstrip().endswith("-- shop.example.com disk")
    assert fwd(key) not in out and str(key) not in out and "webshop-sentinel" not in out
    assert not [f for f in opened if "webshop-sentinel" in str(f)]


def test_the_run_searches_ssh_outside_the_checkout_and_the_worktrees(tmp_path, no_ssh, monkeypatch):
    c, _ = setup(tmp_path)
    seen = []
    monkeypatch.setattr(sentinel, "find_ssh", lambda skip=(): seen.append(tuple(skip)) or SSH)
    assert sentinel.run(args("disk", dry_run=True)) == 0
    assert seen and c.root in seen[0] and c.wt_dir in seen[0]


def test_an_empty_key_is_refused_with_what_to_set(tmp_path, no_ssh, capsys):
    setup(tmp_path, key="")
    assert sentinel.run(args("disk")) == sentinel.REFUSED
    assert "[sentinel] key is empty" in capsys.readouterr().err
    assert sentinel.run(args("disk", dry_run=True)) == sentinel.REFUSED


def test_an_empty_host_or_user_is_refused(tmp_path, no_ssh, capsys):
    setup(tmp_path, host="")
    assert sentinel.run(args("disk")) == sentinel.REFUSED
    assert "[sentinel] host is empty" in capsys.readouterr().err
    setup(tmp_path, user="")
    assert sentinel.run(args("disk")) == sentinel.REFUSED
    assert "[sentinel] user is empty" in capsys.readouterr().err


def test_a_missing_key_file_is_refused_before_ssh_naming_the_setting(tmp_path, no_ssh, capsys):
    setup(tmp_path, write_key=False)
    assert sentinel.run(args("disk")) == sentinel.REFUSED
    err = capsys.readouterr().err
    assert "[sentinel] key: no such file" in err and "webshop-sentinel" not in err


def test_an_unreadable_key_file_is_refused_before_ssh_naming_the_setting(tmp_path, no_ssh, capsys, monkeypatch):
    _, key = setup(tmp_path)
    real = os.open

    def deny(path, *a, **k):
        if os.path.abspath(path) == os.path.abspath(key):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *a, **k)
    monkeypatch.setattr(os, "open", deny)
    assert sentinel.run(args("disk")) == sentinel.REFUSED
    err = capsys.readouterr().err
    assert "[sentinel] key: the file cannot be read by this process" in err and KEY_TEXT not in err and "webshop-sentinel" not in err


def test_a_key_inside_a_worktree_git_lists_is_refused_at_run_time(tmp_path, no_ssh, capsys, monkeypatch):
    _, key = setup(tmp_path)
    monkeypatch.setattr(sentinel, "worktrees", lambda root: [str(key.parent)])
    assert sentinel.run(args("disk")) == sentinel.REFUSED
    assert "never lives in a repo" in capsys.readouterr().err


def test_the_key_file_is_opened_and_closed_but_never_read(tmp_path, fake, monkeypatch, capsys):
    _, key = setup(tmp_path)
    fake(out=b"ok\n")
    fds, real_open, real_read = [], os.open, os.read

    def tracked_open(path, *a, **k):
        fd = real_open(path, *a, **k)
        if os.path.abspath(path) == os.path.abspath(key):
            fds.append(fd)
        return fd

    def tracked_read(fd, n):
        assert fd not in fds, "the key was read"
        return real_read(fd, n)
    monkeypatch.setattr(os, "open", tracked_open)
    monkeypatch.setattr(os, "read", tracked_read)
    assert sentinel.run(args("disk")) == 0
    assert len(fds) == 1
    assert KEY_TEXT not in capsys.readouterr().out


# ---------------------------------------------------------------- running ssh (faked)

def test_ssh_runs_as_a_list_without_a_shell_and_with_the_key_path(tmp_path, fake, capsys):
    c, key = setup(tmp_path)
    made = fake(out=b"Filesystem 50G used 20G\n")
    assert sentinel.run(args("disk")) == 0
    p = made[0]
    assert isinstance(p.argv, list) and p.kwargs.get("shell") is False
    assert p.kwargs.get("stdin") == subprocess.DEVNULL
    assert p.argv == sentinel.ssh_argv("shop.example.com", "webshop", 22, str(key), "disk", ssh=SSH)
    captured = capsys.readouterr()
    assert "Filesystem 50G used 20G" in captured.out and "disk ran and exited 0" in captured.err


def test_no_shell_true_in_the_source():
    source = open(sentinel.__file__, encoding="utf-8").read()
    assert "shell=True" not in source and "os.system" not in source


@pytest.mark.parametrize("code,expected,words", [(0, 0, "exited 0"), (3, 1, "exited 3"), (255, 3, "could not connect")])
def test_each_exit_code_of_the_process(tmp_path, fake, capsys, code, expected, words):
    setup(tmp_path)
    fake(out=b"some output\n", err=b"a warning\n", code=code)
    assert sentinel.run(args("disk")) == expected
    captured = capsys.readouterr()
    assert words in captured.err and "some output" in captured.out and "a warning" in captured.err


def test_a_255_names_the_settings_but_never_the_key_path(tmp_path, fake, capsys):
    _, key = setup(tmp_path)
    fake(err=f"Load key \"{fwd(key)}\": bad permissions\nPermission denied (publickey).\n".encode(), code=255)
    assert sentinel.run(args("disk")) == sentinel.NO_CONNECTION
    err = capsys.readouterr().err
    assert "[sentinel] host, user, port, key" in err
    assert fwd(key) not in err and "webshop-sentinel" not in err


def test_ssh_that_cannot_start_is_3_and_its_error_text_is_redacted(tmp_path, monkeypatch, capsys):
    setup(tmp_path)
    monkeypatch.setattr(sentinel, "worktrees", lambda root: [])
    monkeypatch.setattr(sentinel, "find_ssh", lambda skip=(): SSH)

    def popen(*a, **k):
        raise FileNotFoundError(2, "not found: /srv/webshop/bin/ssh for ops@shop.example.com")
    monkeypatch.setattr(sentinel.subprocess, "Popen", popen)
    assert sentinel.run(args("disk")) == sentinel.NO_CONNECTION
    err = capsys.readouterr().err
    assert "ssh could not start" in err and "[redacted:" in err
    assert "/srv/webshop" not in err and "ops@shop.example.com" not in err


def test_a_timeout_kills_the_process_and_is_4(tmp_path, fake, capsys):
    setup(tmp_path, timeout_seconds=1)
    made = fake(out=b"partial\n", hang=True)
    assert sentinel.run(args("disk")) == sentinel.TIMEOUT
    assert made[0].killed
    captured = capsys.readouterr()
    assert "timed out after 1 s" in captured.err and "partial" in captured.out


def test_the_output_is_capped_and_says_so(tmp_path, fake, capsys):
    setup(tmp_path, max_output_kb=1)
    fake(out=b"a" * 700 + b"\n" + b"b" * 3000, err=b"c" * 1500)
    assert sentinel.run(args("disk")) == 0
    captured = capsys.readouterr()
    assert "a" * 700 in captured.out and "b" not in captured.out      # the cut line of b's goes whole
    assert "ccc" not in captured.err                                  # stderr was one unfinished line
    assert "output capped at 1 KB" in captured.err and f"{(3701 - 1024) + (1500 - 1024)} bytes dropped" in captured.err
    assert f"and {(1024 - 701) + 1024} bytes of the unfinished last line dropped" in captured.err


def test_a_value_cut_by_the_cap_never_prints_in_part(tmp_path, fake, capsys):
    setup(tmp_path, max_output_kb=1)
    head = b"x" * 999 + b"\n"
    line = b"user ann.lindqvist@example.com from 203.0.113.7\n"
    assert (head + line)[:1024].endswith(b"ann.lindqvist@examp")  # the cap falls inside the email
    fake(out=head + line + b"more\n" * 100)
    assert sentinel.run(args("disk")) == 0
    captured = capsys.readouterr()
    for part in ("ann.lindqvist", "ann", "lindqvist", "@exam", "user "):
        assert part not in captured.out, part


def test_a_value_cut_by_the_timeout_never_prints_in_part(tmp_path, fake, capsys):
    setup(tmp_path, timeout_seconds=1)
    fake(out=b"started\nuser ann.lindqvist@exam", err=b"seen 203.0.113", hang=True)
    assert sentinel.run(args("disk")) == sentinel.TIMEOUT
    captured = capsys.readouterr()
    assert "started" in captured.out
    for part in ("ann.lindqvist", "@exam", "203.0.113"):
        assert part not in captured.out + captured.err, part
    assert "timed out after 1 s" in captured.err and "bytes of the unfinished last line dropped" in captured.err


def test_a_refused_redaction_after_ssh_255_says_so(tmp_path, fake, capsys):
    setup(tmp_path)
    fake(err=b"kex error\x00", code=255)
    assert sentinel.run(args("disk")) == sentinel.REDACTION
    err = capsys.readouterr().err
    assert "the redaction refused" in err and "ssh exited 255" in err and "kex error" not in err


def test_both_streams_are_redacted_with_the_project_switches_and_extras(tmp_path, fake, capsys):
    setup(tmp_path, redact_extra=["ORD-[0-9]{6}"])
    fake(out=b"DB_PASSWORD=hunter2hunter2\norder ORD-123456 by ann@example.com from 203.0.113.7\n",
         err=b"Authorization: Bearer abcdefabcdef123456\nseen at ops@example.com\n", code=1)
    assert sentinel.run(args("disk")) == sentinel.FAILED
    captured = capsys.readouterr()
    for raw in ("hunter2hunter2", "ORD-123456", "ann@example.com", "203.0.113.7", "abcdefabcdef123456", "ops@example.com"):
        assert raw not in captured.out and raw not in captured.err, raw
    assert "[redacted:secret]" in captured.out and "[redacted:custom]" in captured.out and "[redacted:email]" in captured.out
    assert "[redacted:ip]" in captured.out and "[redacted:header]" in captured.err and "[redacted:email]" in captured.err


def test_the_switches_turn_emails_and_ips_off(tmp_path, fake, capsys):
    setup(tmp_path, redact_emails=False, redact_ips=False)
    fake(out=b"ann@example.com from 203.0.113.7\n")
    assert sentinel.run(args("disk")) == 0
    out = capsys.readouterr().out
    assert "ann@example.com" in out and "203.0.113.7" in out


def test_a_refused_redaction_prints_nothing_and_is_5(tmp_path, fake, capsys):
    setup(tmp_path)
    fake(out=b"visible line\nDB_PASSWORD=hunter2\n\x00binary", err=b"stderr line\n", code=0)
    assert sentinel.run(args("disk")) == sentinel.REDACTION
    captured = capsys.readouterr()
    assert "visible line" not in captured.out + captured.err and "hunter2" not in captured.out + captured.err
    assert "stderr line" not in captured.err and "the redaction refused" in captured.err and captured.out == ""


def test_a_refused_redaction_on_a_timeout_is_still_4_and_prints_nothing(tmp_path, fake, capsys):
    setup(tmp_path, timeout_seconds=1)
    fake(out=b"secret stuff\x00", hang=True)
    assert sentinel.run(args("disk")) == sentinel.TIMEOUT
    captured = capsys.readouterr()
    assert "secret stuff" not in captured.out + captured.err


def test_the_raw_output_is_written_nowhere(tmp_path, fake, capsys, monkeypatch):
    setup(tmp_path)
    fake(out=b"DB_PASSWORD=hunter2hunter2\n")
    written = []
    real_open = builtins.open

    def tracked(f, mode="r", *a, **k):
        if any(m in mode for m in "wax+"):
            written.append(f)
        return real_open(f, mode, *a, **k)
    monkeypatch.setattr(builtins, "open", tracked)
    assert sentinel.run(args("disk")) == 0
    assert written == []
    assert "hunter2hunter2" not in capsys.readouterr().out


def test_every_setting_comes_from_the_main_checkout_whichever_checkout_runs_it(tmp_path, fake, capsys):
    """An older worktree's saani.toml (another host, no redact_extra) is never what the command uses: the main checkout's is."""
    _, key = setup(tmp_path)
    main, wt = tmp_path / "webshop", tmp_path / "webshop-wt" / "12-old"
    main.mkdir()
    wt.mkdir(parents=True)
    (main / config.FILE).write_text('[project]\nrepo = "acme/webshop"\n\n[sentinel]\nhost = "shop.example.com"\nuser = "webshop"\n'
                                    f'key = "{fwd(key)}"\nredact_extra = ["ORD-[0-9]{{6}}"]\n'
                                    'scripts = { disk = "disk space" }\n', encoding="utf-8")
    old = {"host": "old.example.org", "user": "someone-else", "key": fwd(key), "scripts": {"disk": "x"}}
    config.use(config.from_toml({"project": {"repo": "acme/webshop"}, "sentinel": old}, main, wt))   # as config.load reads a worktree
    c = sentinel.cfg()
    assert c.sentinel_host == "shop.example.com" and c.sentinel_user == "webshop" and list(c.sentinel_redact_extra) == ["ORD-[0-9]{6}"]
    made = fake(out=b"order ORD-123456\n")
    assert sentinel.run(args("disk")) == 0
    assert "shop.example.com" in made[0].argv and "old.example.org" not in made[0].argv
    assert "ORD-123456" not in capsys.readouterr().out
    (main / config.FILE).unlink()
    with pytest.raises(SystemExit, match="main checkout's saani.toml"):
        sentinel.cfg()


def test_the_command_is_registered_in_saani_py(capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location("saani_cli", os.path.join(os.path.dirname(sentinel.__file__), "..", "saani.py"))
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    with pytest.raises(SystemExit) as e:
        cli.main(["sentinel", "--help"])
    assert e.value.code == 0
    assert "named diagnostic" in " ".join(capsys.readouterr().out.split())
