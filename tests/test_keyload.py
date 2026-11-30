"""saani/keyload.py: the key ladder with the agent, the dialog, the window and the platform faked. No real ssh-add, dialog or window."""
import os
import types

import pytest

from saani import config, keyload

KEY = "/keys/deploy_ed25519"
WINKEY = "D:\\My Keys\\deploy key"


@pytest.fixture(autouse=True)
def bare_tools(monkeypatch):
    """The tests below fake run_tool and look at the tool's name: the lookup of the Windows client is tested on its own (see the end)."""
    monkeypatch.setattr(keyload, "tool", lambda name: name)
    monkeypatch.setattr(keyload.sys, "platform", "linux")          # the Windows cases set their own


@pytest.fixture
def ladder(monkeypatch):
    """Every step recorded and scripted: `agent` is the agent's state, `works` the steps that succeed, `order` what was tried."""
    w = types.SimpleNamespace(agent="missing", works=set(), order=[])
    monkeypatch.delenv(keyload.AUTO_VAR, raising=False)
    monkeypatch.setattr(keyload, "agent_state", lambda key: w.agent)

    def step(name):
        def run(key, seconds):
            w.order.append(name)
            if name not in w.works:
                raise keyload.NoKey(f"{name} unavailable")
            return True
        return run
    monkeypatch.setattr(keyload, "via_dialog", step("gui"))
    monkeypatch.setattr(keyload, "via_terminal", step("terminal"))
    monkeypatch.setattr(keyload, "via_agent", step("agent"))
    return w


def test_a_key_in_the_agent_shows_no_prompt(ladder):
    ladder.agent = "loaded"
    assert keyload.ensure(KEY, "auto", 60) == "present"
    assert ladder.order == []


def test_the_dialog_is_the_first_step(ladder):
    ladder.works = {"gui", "terminal", "agent"}
    assert keyload.ensure(KEY, "auto", 60) == "gui"
    assert ladder.order == ["gui"]


def test_a_missing_dialog_falls_to_the_terminal_window(ladder):
    ladder.works = {"terminal", "agent"}
    assert keyload.ensure(KEY, "auto", 60) == "terminal"
    assert ladder.order == ["gui", "terminal"]


def test_no_desktop_ends_at_the_owners_own_command(ladder):
    ladder.works = {"agent"}
    assert keyload.ensure(KEY, "auto", 60) == "agent"
    assert ladder.order == ["gui", "terminal", "agent"]


def test_every_step_failing_stops_with_the_last_reason(ladder):
    with pytest.raises(keyload.NoKey, match="agent unavailable"):
        keyload.ensure(KEY, "auto", 60)
    assert ladder.order == ["gui", "terminal", "agent"]


@pytest.mark.parametrize("mode", ["gui", "terminal", "agent"])
def test_a_named_mode_uses_only_its_step(ladder, mode):
    ladder.works = {"gui", "terminal", "agent"}
    assert keyload.ensure(KEY, mode, 60) == mode
    assert ladder.order == [mode]


def test_a_named_mode_does_not_fall_to_another_step(ladder):
    ladder.works = {"terminal", "agent"}
    with pytest.raises(keyload.NoKey, match="gui unavailable"):
        keyload.ensure(KEY, "gui", 60)
    assert ladder.order == ["gui"]


def test_an_unknown_mode_is_refused(ladder):
    with pytest.raises(keyload.NoKey, match="key_prompt"):
        keyload.ensure(KEY, "popup", 60)


def test_no_agent_is_said_with_what_to_do(ladder):
    ladder.agent = "no agent"
    with pytest.raises(keyload.NoKey, match="no SSH agent is reachable"):
        keyload.ensure(KEY, "auto", 60)
    assert ladder.order == []


def test_an_auto_run_never_prompts(ladder, monkeypatch):
    monkeypatch.setenv(keyload.AUTO_VAR, "token")
    ladder.works = {"gui", "terminal", "agent"}
    with pytest.raises(keyload.NoKey, match="auto run never prompts"):
        keyload.ensure(KEY, "auto", 60)
    assert ladder.order == []


def test_an_auto_run_with_the_key_already_loaded_needs_no_prompt(ladder, monkeypatch):
    monkeypatch.setenv(keyload.AUTO_VAR, "token")
    ladder.agent = "loaded"
    assert keyload.ensure(KEY, "auto", 60) == "present"


# ---------------------------------------------------------------- the agent and the steps themselves

def fake_tools(monkeypatch, answers):
    calls = []

    def run_tool(args, env=None, timeout=60):
        calls.append((args, env))
        return answers(args)
    monkeypatch.setattr(keyload, "run_tool", run_tool)
    return calls


def test_the_agent_is_asked_with_the_keys_fingerprint(monkeypatch):
    def answers(args):
        if args[0] == "ssh-keygen":
            return 0, "256 SHA256:abc123 comment (ED25519)\n"
        return 0, "256 SHA256:other other (ED25519)\n256 SHA256:abc123 deploy (ED25519)\n"
    fake_tools(monkeypatch, answers)
    assert keyload.agent_state(KEY) == "loaded"


def test_another_key_in_the_agent_is_not_this_key(monkeypatch):
    fake_tools(monkeypatch, lambda a: (0, "256 SHA256:abc123 c (ED25519)\n") if a[0] == "ssh-keygen" else (0, "256 SHA256:zzz c (ED25519)\n"))
    assert keyload.agent_state(KEY) == "missing"


def test_an_agent_that_cannot_be_reached_is_said(monkeypatch):
    fake_tools(monkeypatch, lambda a: (2, "Could not open a connection to your authentication agent."))
    assert keyload.agent_state(KEY) == "no agent"


def test_an_agent_without_identities_is_missing(monkeypatch):
    fake_tools(monkeypatch, lambda a: (0, "256 SHA256:abc c (ED25519)\n") if a[0] == "ssh-keygen" else (1, "The agent has no identities.\n"))
    assert keyload.agent_state(KEY) == "missing"


def test_the_key_is_removed_without_any_prompt(monkeypatch):
    calls = fake_tools(monkeypatch, lambda a: (0, ""))
    monkeypatch.setenv("SSH_ASKPASS", "/some/askpass")
    assert keyload.remove(KEY) is True
    args, env = calls[0]
    assert args == ["ssh-add", "-d", KEY] and env["SSH_ASKPASS_REQUIRE"] == "never" and "SSH_ASKPASS" not in env


def test_the_dialog_runs_ssh_add_with_a_forced_askpass_and_a_lifetime(monkeypatch):
    monkeypatch.setattr(keyload, "desktop", lambda: True)
    monkeypatch.setattr(keyload, "askpass_script", lambda folder: os.path.join(folder, "helper"))
    calls = fake_tools(monkeypatch, lambda a: (0, ""))
    assert keyload.via_dialog(KEY, 900) is True
    args, env = calls[0]
    assert args == ["ssh-add", "-t", "900", KEY]
    assert env["SSH_ASKPASS_REQUIRE"] == "force" and env["SSH_ASKPASS"].endswith("helper")


def test_the_dialog_folder_is_removed_afterwards(monkeypatch):
    seen = []
    monkeypatch.setattr(keyload, "desktop", lambda: True)
    monkeypatch.setattr(keyload, "askpass_script", lambda folder: seen.append(folder) or os.path.join(folder, "helper"))
    fake_tools(monkeypatch, lambda a: (0, ""))
    keyload.via_dialog(KEY, 60)
    assert not os.path.exists(seen[0])


def test_a_cancelled_dialog_is_a_failure_of_the_step(monkeypatch):
    monkeypatch.setattr(keyload, "desktop", lambda: True)
    monkeypatch.setattr(keyload, "askpass_script", lambda folder: "/x/helper")
    fake_tools(monkeypatch, lambda a: (1, "Bad passphrase"))
    with pytest.raises(keyload.NoKey, match="cancelled"):
        keyload.via_dialog(KEY, 60)


def test_on_windows_the_key_is_loaded_without_a_lifetime(monkeypatch):
    monkeypatch.setattr(keyload.sys, "platform", "win32")
    assert keyload.add_command(KEY, 900) == ["ssh-add", KEY]
    assert keyload.terminal_argv(KEY, 900)[-2:] == ["ssh-add", KEY]


def test_an_agent_refusal_is_not_a_cancelled_dialog(monkeypatch):
    monkeypatch.setattr(keyload, "desktop", lambda: True)
    monkeypatch.setattr(keyload, "askpass_script", lambda folder: "/x/helper")
    fake_tools(monkeypatch, lambda a: (1, 'Could not add identity "k": agent refused operation'))
    with pytest.raises(keyload.Refused, match="refused the key"):
        keyload.via_dialog(KEY, 60)


def test_ensure_does_not_go_on_after_a_refusal(ladder, monkeypatch):
    def refuse(key, seconds):
        ladder.order.append("gui")
        raise keyload.Refused("the SSH agent refused the key")
    monkeypatch.setattr(keyload, "via_dialog", refuse)
    with pytest.raises(keyload.Refused):
        keyload.ensure(KEY, "auto", 60)
    assert ladder.order == ["gui"]


def test_no_desktop_is_no_dialog_and_no_window(monkeypatch):
    monkeypatch.setattr(keyload, "desktop", lambda: False)
    with pytest.raises(keyload.NoKey, match="no desktop"):
        keyload.via_dialog(KEY, 60)
    with pytest.raises(keyload.NoKey, match="no desktop"):
        keyload.via_terminal(KEY, 60)


def test_no_dialog_tool_is_unavailable(monkeypatch):
    monkeypatch.setattr(keyload, "desktop", lambda: True)
    monkeypatch.setattr(keyload, "askpass_script", lambda folder: None)
    with pytest.raises(keyload.NoKey, match="no dialog tool"):
        keyload.via_dialog(KEY, 60)


def test_the_terminal_step_waits_for_the_key(monkeypatch):
    monkeypatch.setattr(keyload, "desktop", lambda: True)
    monkeypatch.setattr(keyload, "open_terminal", lambda argv: types.SimpleNamespace(poll=lambda: None))
    monkeypatch.setattr(keyload, "poll", lambda key, proc=None, wait=None: True)
    assert keyload.via_terminal(KEY, 60) is True
    monkeypatch.setattr(keyload, "poll", lambda key, proc=None, wait=None: False)
    with pytest.raises(keyload.NoKey, match="not loaded in the terminal window"):
        keyload.via_terminal(KEY, 60)


def test_the_poll_gives_up_after_its_time(monkeypatch):
    monkeypatch.setattr(keyload, "agent_state", lambda key: "missing")
    monkeypatch.setattr(keyload.time, "sleep", lambda s: None)
    assert keyload.poll(KEY, wait=0) is False


def test_the_poll_ends_when_the_window_failed(monkeypatch):
    monkeypatch.setattr(keyload, "agent_state", lambda key: "missing")
    assert keyload.poll(KEY, types.SimpleNamespace(poll=lambda: 1), wait=60) is False


def test_the_poll_sees_the_key_arrive(monkeypatch):
    states = iter(["missing", "missing", "loaded"])
    monkeypatch.setattr(keyload, "agent_state", lambda key: next(states))
    monkeypatch.setattr(keyload.time, "sleep", lambda s: None)
    assert keyload.poll(KEY, wait=60) is True


def test_the_owners_own_command_is_printed_without_the_passphrase(monkeypatch, capsys):
    monkeypatch.setattr(keyload, "poll", lambda key, proc=None, wait=None: True)
    assert keyload.via_agent(KEY, 300) is True
    assert "ssh-add -t 300" in capsys.readouterr().out


# ---------------------------------------------------------------- the platform pieces

def test_a_remote_shell_has_no_desktop(monkeypatch):
    monkeypatch.setenv("SSH_CONNECTION", "1.2.3.4 5 6.7.8.9 22")
    assert keyload.desktop() is False


def test_linux_needs_a_display(monkeypatch):
    monkeypatch.setattr(keyload.sys, "platform", "linux")
    for var in ("SSH_CONNECTION", "SSH_TTY", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(var, raising=False)
    assert keyload.desktop() is False
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert keyload.desktop() is True


def test_linux_prefers_the_systems_askpass_then_zenity_then_kdialog(monkeypatch, tmp_path):
    monkeypatch.setattr(keyload.sys, "platform", "linux")
    have = {"ksshaskpass": "/usr/bin/ksshaskpass", "zenity": "/usr/bin/zenity", "kdialog": "/usr/bin/kdialog"}
    monkeypatch.setattr(keyload.shutil, "which", lambda n: have.get(n))
    assert keyload.askpass_script(str(tmp_path)) == "/usr/bin/ksshaskpass"
    del have["ksshaskpass"]
    assert "zenity" in open(keyload.askpass_script(str(tmp_path))).read()
    del have["zenity"]
    assert "kdialog" in open(keyload.askpass_script(str(tmp_path))).read()
    del have["kdialog"]
    assert keyload.askpass_script(str(tmp_path)) is None


def test_macos_gives_the_prompt_to_osascript_as_an_argument(monkeypatch, tmp_path):
    monkeypatch.setattr(keyload.sys, "platform", "darwin")
    monkeypatch.setattr(keyload.shutil, "which", lambda n: "/usr/bin/osascript" if n == "osascript" else None)
    text = open(keyload.askpass_script(str(tmp_path))).read()
    assert "osascript" in text and "hidden answer" in text and '"$1"' in text and "item 1 of argv" in text


def test_windows_helper_is_a_powershell_form_behind_a_cmd_wrapper(monkeypatch, tmp_path):
    monkeypatch.setattr(keyload.sys, "platform", "win32")
    monkeypatch.setattr(keyload.shutil, "which", lambda n: "C:/Windows/powershell.exe" if n == "powershell.exe" else None)
    cmd = keyload.askpass_script(str(tmp_path))
    wrapper = open(cmd).read()
    assert cmd.endswith(".cmd") and "powershell.exe" in wrapper and "%*" in wrapper
    ps1 = open(str(tmp_path / "saani-askpass.ps1"), encoding="utf-8-sig").read()
    assert "UseSystemPasswordChar" in ps1 and "ShowDialog" in ps1


def test_no_helper_stores_or_logs_the_answer():
    for text in (keyload.POWERSHELL_HELPER, keyload.MACOS_HELPER, keyload.LINUX_ZENITY, keyload.LINUX_KDIALOG):
        for bad in ("Out-File", "Set-Content", "Add-Content", ">>", "tee ", "Write-Host", "Write-Verbose", "Start-Transcript"):
            assert bad not in text, bad


def test_the_terminal_window_runs_ssh_add_with_a_lifetime():
    argv = keyload.terminal_argv(KEY, 300)
    assert argv[-4:] == ["ssh-add", "-t", "300", KEY] and "-I" in argv


def test_linux_terminal_is_the_first_found(monkeypatch):
    monkeypatch.setattr(keyload.shutil, "which", lambda n: "/usr/bin/" + n if n in ("konsole", "xterm") else None)
    assert keyload.linux_terminal(["a", "b"]) == ["/usr/bin/konsole", "-e", "a", "b"]
    monkeypatch.setattr(keyload.shutil, "which", lambda n: None)
    assert keyload.linux_terminal(["a"]) is None


def test_the_apple_script_quotes_the_command():
    text = keyload.apple_script_text(["/opt/my py/python", "-c", 'print("x")', "ssh-add", KEY])
    assert 'do script "' in text and '\\"x\\"' in text and text.rstrip().endswith('exit"')


@pytest.mark.parametrize("value", ["auto", "gui", "terminal", "agent"])
def test_the_prompt_setting_is_read(value):
    base = {"project": {"repo": "acme/webshop"}}
    assert config.from_toml({**base, "deploy": {"key_prompt": value}}, ".").deploy_key_prompt == value


def test_the_prompt_setting_defaults_to_auto_and_refuses_other_words():
    base = {"project": {"repo": "acme/webshop"}}
    assert config.from_toml(base, ".").deploy_key_prompt == "auto"
    with pytest.raises(SystemExit, match="key_prompt"):
        config.from_toml({**base, "deploy": {"key_prompt": "popup"}}, ".")


def test_a_key_whose_fingerprint_cannot_be_read_is_not_guessed_at(monkeypatch):
    fake_tools(monkeypatch, lambda a: (1, "") if a[0] == "ssh-keygen" else (0, "256 SHA256:abc c (ED25519)\n"))
    assert keyload.agent_state(KEY) == "unreadable"
    with pytest.raises(keyload.NoKey, match=r"\.pub"):
        keyload.ensure(KEY, "auto", 60)


def test_a_windows_path_with_spaces_is_quoted_in_the_printed_command(monkeypatch, capsys):
    monkeypatch.setattr(keyload.sys, "platform", "win32")
    monkeypatch.setattr(keyload, "poll", lambda key, proc=None, wait=None: True)
    keyload.via_agent(WINKEY, 60)
    assert '"' + WINKEY + '"' in capsys.readouterr().out


def test_the_failure_message_names_the_tools_output_not_an_answer(monkeypatch):
    monkeypatch.setattr(keyload, "desktop", lambda: True)
    monkeypatch.setattr(keyload, "askpass_script", lambda folder: "/x/helper")
    fake_tools(monkeypatch, lambda a: (1, "Bad passphrase"))
    with pytest.raises(keyload.NoKey) as e:
        keyload.via_dialog(KEY, 60)
    assert "Bad passphrase" in str(e.value) and "hunter2" not in str(e.value)


# ---------------------------------------------------------------- the Windows OpenSSH client, not Git's copy

def windows_path(monkeypatch, tmp_path, git=True, system=True):
    """A fake Windows: a Git-style usr/bin ssh-add ahead of System32/OpenSSH on the PATH. Returns (git folder, system folder)."""
    git_bin, root = tmp_path / "Git" / "usr" / "bin", tmp_path / "Windows"
    system_dir = root / "System32" / "OpenSSH"
    for folder, wanted in ((git_bin, git), (system_dir, system)):
        folder.mkdir(parents=True)
        if wanted:
            for name in ("ssh-add.exe", "ssh-keygen.exe"):
                (folder / name).write_text("x")
                (folder / name).chmod(0o755)
    monkeypatch.setattr(keyload.os, "name", "nt")
    monkeypatch.setenv("SystemRoot", str(root))
    monkeypatch.setenv("PATH", os.pathsep.join([str(git_bin), str(system_dir)]))
    return git_bin, system_dir


@pytest.mark.parametrize("name", ["ssh-add", "ssh-keygen"])
def test_on_windows_the_tools_are_the_windows_clients_not_gits(monkeypatch, tmp_path, name):
    monkeypatch.undo()          # drop the autouse bare-name fake
    git_bin, system_dir = windows_path(monkeypatch, tmp_path)
    assert keyload.tool(name) == str(system_dir / (name + ".exe"))
    assert str(git_bin) not in keyload.tool(name)


def test_on_windows_a_path_folder_with_the_client_is_used_when_system32_has_none(monkeypatch, tmp_path):
    monkeypatch.undo()
    git_bin, system_dir = windows_path(monkeypatch, tmp_path, system=False)
    other = tmp_path / "other"
    other.mkdir()
    (other / "ssh-add.exe").write_text("x")
    (other / "ssh-add.exe").chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(git_bin), str(other)]))
    assert keyload.tool("ssh-add") == str(other / "ssh-add.exe")


def test_on_windows_only_gits_copy_is_a_missing_client_with_the_fix_named(monkeypatch, tmp_path):
    monkeypatch.undo()
    windows_path(monkeypatch, tmp_path, system=False)
    with pytest.raises(keyload.NoKey, match=r"OpenSSH Client.*ssh-agent"):
        keyload.tool("ssh-add")
    with pytest.raises(keyload.NoKey, match="ssh-add"):
        keyload.ensure(KEY, "auto", 60)
    assert keyload.remove(KEY) is False


def test_elsewhere_the_tools_are_found_through_the_path(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(keyload.os, "name", "posix")
    assert keyload.tool("ssh-add") == "ssh-add" and keyload.tool("ssh-keygen") == "ssh-keygen"
