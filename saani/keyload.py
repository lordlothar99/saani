"""saani/keyload.py: get the deploy key into the SSH agent from inside the session (docs/SAANI.md, "Deploy", "The key"). Standard library only.

Saani never sees the passphrase. It needs the key to be in the agent when the deploy's commands run, so it asks the agent (`ssh-add -l`),
and when the key is not there it gets the owner to load it, on a ladder (`[deploy] key_prompt`, default `auto`):
  1. gui:      `ssh-add` with SSH_ASKPASS (SSH_ASKPASS_REQUIRE=force) pointing at a small helper that draws the platform's own dialog:
               Windows a PowerShell (WinForms) box, macOS `osascript`, Linux the system's askpass, else `zenity`, else `kdialog`. The helper's
               output goes to ssh-add only, through the pipe ssh-add made; it does not pass through Saani.
  2. terminal: a new terminal window that runs `ssh-add` itself, the owner types in it (Windows a new console, macOS Terminal.app, Linux the
               first terminal found); Saani then polls the agent.
  3. agent:    no desktop: print the one command to run and poll the agent for a bounded time.
`gui`, `terminal` and `agent` use only that step. The key is loaded with `ssh-add -t <seconds>` (the run only; on Windows without `-t`, the agent refuses a
lifetime) and removed at the end when Saani loaded it. An agent's refusal stops the ladder with its message. A run that must not prompt (an auto run: its environment has the watch variable) fails at once when the key is not loaded.
Nothing here reads a key file, a passphrase or an ssh-add prompt; the commands' output (no secret in it) is kept only to say why one failed.
"""
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

MODES = ("auto", "gui", "terminal", "agent")
WAIT_SECONDS = 180               # how long a window or the owner's own command may take
POLL_SECONDS = 2
AUTO_VAR = "SAANI_AUTO_WATCH"    # auto.WATCH_VAR: set in the environment of a headless auto run
PROMPT_TITLE = "Saani: deploy key"


class NoKey(Exception):
    """The key could not be loaded: the message says why and what the owner can do."""


class Refused(NoKey):
    """The agent itself refused the key (not a cancelled dialog): another prompt would fail the same way, so the ladder stops."""


# ---------------------------------------------------------------- the agent

def tool(name):
    """The command for `ssh-add` or `ssh-keygen`. Elsewhere the bare name (the PATH). On Windows the Windows OpenSSH client's `<name>.exe`:
    the first absolute PATH folder that holds it, but never a folder of Git's `usr/bin` (or any MSYS/Cygwin copy), whose `ssh-add` cannot
    reach the Windows OpenSSH Authentication Agent (`ssh-add -l` exits 2 there). System32/OpenSSH is tried first. Raises NoKey when missing."""
    if os.name != "nt":
        return name
    exe = name + ".exe"
    folders = [os.path.join(os.environ.get("SystemRoot") or os.environ.get("windir") or "C:/Windows", "System32", "OpenSSH")]
    folders += [f.strip().strip('"') for f in os.environ.get("PATH", "").split(os.pathsep)]
    for folder in folders:
        if not folder or not os.path.isabs(folder) or is_msys_folder(folder):
            continue
        candidate = os.path.join(folder, exe)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    raise NoKey(f"the Windows OpenSSH client's {exe} was not found (Git's copy cannot reach the Windows agent): install the OpenSSH Client "
                f"(Settings > Apps > Optional features) and start the agent (Start-Service ssh-agent), then run saani deploy again")


def is_msys_folder(folder):
    """True for a folder of Git for Windows' or another MSYS/Cygwin ssh-add, which cannot see the Windows agent."""
    parts = [x for x in folder.replace("\\", "/").lower().split("/") if x]
    return any(a == "usr" and b == "bin" for a, b in zip(parts, parts[1:]))


def run_tool(args, env=None, timeout=60):
    """(exit code, output) of a tool with no input. Never a prompt on Saani's own terminal (stdin is closed)."""
    try:
        p = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, f"{args[0]}: {e}"
    return p.returncode, p.stdout or ""


def fingerprint(key):
    """The SHA256 fingerprint of the key (from its public part: the private part is not read, nothing is decrypted), or None."""
    code, out = run_tool([tool("ssh-keygen"), "-l", "-E", "sha256", "-f", key])
    parts = out.split()
    return parts[1] if code == 0 and len(parts) > 1 and parts[1].startswith("SHA256:") else None


def agent_state(key):
    """'loaded' (the agent has the key), 'missing' (a reachable agent without it), 'unreadable' (the key's fingerprint cannot be read, so
    nobody can tell) or 'no agent'."""
    code, out = run_tool([tool("ssh-add"), "-l", "-E", "sha256"])
    if code == 2 or code == 127:
        return "no agent"
    want = fingerprint(key)
    if not want:
        return "unreadable"
    if code == 0 and want and any(want in line.split() for line in out.splitlines()):
        return "loaded"
    return "missing"


def add_command(key, seconds):
    """`ssh-add [-t seconds] key`. The Windows OpenSSH agent refuses a key lifetime ("agent refused operation"), so there the key is loaded
    without `-t` and Saani removes it at the end (`remove`)."""
    if platform() == "windows":
        return [tool("ssh-add"), key]
    return [tool("ssh-add"), "-t", str(int(seconds)), key]


def remove(key):
    """Takes the key out of the agent. True when ssh-add says it did. Never asks for anything."""
    env = {**os.environ, "SSH_ASKPASS_REQUIRE": "never"}
    env.pop("SSH_ASKPASS", None)
    try:
        code, _ = run_tool([tool("ssh-add"), "-d", key], env=env)
    except NoKey:
        return False
    return code == 0


# ---------------------------------------------------------------- where the owner is

def desktop():
    """True when a window can be shown to the owner: a graphical session, not a remote shell or a container."""
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return False
    if sys.platform in ("win32", "darwin"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def platform():
    return "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"


# ---------------------------------------------------------------- step 1: the dialog

POWERSHELL_HELPER = r'''param([string]$Prompt)
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()
$form = New-Object System.Windows.Forms.Form
$form.Text = $env:SAANI_ASKPASS_TITLE
$form.StartPosition = 'CenterScreen'
$form.TopMost = $true
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.ClientSize = New-Object System.Drawing.Size(460, 120)
$label = New-Object System.Windows.Forms.Label
$label.Text = $Prompt
$label.AutoSize = $false
$label.Location = New-Object System.Drawing.Point(12, 10)
$label.Size = New-Object System.Drawing.Size(436, 36)
$box = New-Object System.Windows.Forms.TextBox
$box.UseSystemPasswordChar = $true
$box.Location = New-Object System.Drawing.Point(12, 52)
$box.Size = New-Object System.Drawing.Size(436, 24)
$ok = New-Object System.Windows.Forms.Button
$ok.Text = 'OK'
$ok.DialogResult = [System.Windows.Forms.DialogResult]::OK
$ok.Location = New-Object System.Drawing.Point(292, 86)
$cancel = New-Object System.Windows.Forms.Button
$cancel.Text = 'Cancel'
$cancel.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
$cancel.Location = New-Object System.Drawing.Point(373, 86)
$form.AcceptButton = $ok
$form.CancelButton = $cancel
$form.Controls.AddRange(@($label, $box, $ok, $cancel))
if ($form.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
    [Console]::Out.Write($box.Text)
    exit 0
}
exit 1
'''

WINDOWS_WRAPPER = '@echo off\r\npowershell.exe -NoProfile -NonInteractive -STA -ExecutionPolicy Bypass -File "{ps1}" %*\r\n'

MACOS_HELPER = '''#!/bin/sh
exec osascript -e 'on run argv' -e 'text returned of (display dialog (item 1 of argv) default answer "" with hidden answer with title "Saani: deploy key")' -e 'end run' -- "$1"
'''

LINUX_ZENITY = '''#!/bin/sh
exec zenity --password --title="Saani: deploy key" --text="$1" 2>/dev/null
'''

LINUX_KDIALOG = '''#!/bin/sh
exec kdialog --title "Saani: deploy key" --password "$1"
'''

LINUX_ASKPASS = ("ssh-askpass", "ksshaskpass", "lxqt-openssh-askpass", "x11-ssh-askpass")


def askpass_script(folder):
    """The path of an executable askpass helper written in `folder` for this platform, or None when the platform has no dialog tool. The
    helper only draws the dialog and prints the answer to the pipe ssh-add made; it stores nothing."""
    which = platform()
    if which == "windows":
        if not shutil.which("powershell.exe") and not shutil.which("powershell"):
            return None
        ps1 = os.path.join(folder, "saani-askpass.ps1")
        cmd = os.path.join(folder, "saani-askpass.cmd")
        with open(ps1, "w", encoding="utf-8-sig", newline="\r\n") as f:
            f.write(POWERSHELL_HELPER)
        with open(cmd, "w", encoding="ascii", newline="") as f:
            f.write(WINDOWS_WRAPPER.format(ps1=ps1))
        return cmd
    if which == "macos":
        body = MACOS_HELPER if shutil.which("osascript") else None
    else:
        for name in LINUX_ASKPASS:                          # the system's own askpass is used as it is
            found = shutil.which(name)
            if found:
                return found
        body = (LINUX_ZENITY if shutil.which("zenity") else LINUX_KDIALOG if shutil.which("kdialog") else None)
    if body is None:
        return None
    path = os.path.join(folder, "saani-askpass.sh")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(body)
    os.chmod(path, 0o700)
    return path


def via_dialog(key, seconds):
    """Step 1. True when ssh-add loaded the key through a dialog; raises NoKey when the dialog is unavailable or failed (the message says
    which, so the ladder can go on)."""
    if not desktop():
        raise NoKey("no desktop session for a dialog")
    folder = tempfile.mkdtemp(prefix="saani-askpass-")
    try:
        script = askpass_script(folder)
        if not script:
            raise NoKey(f"no dialog tool found for {platform()}")
        env = {**os.environ, "SSH_ASKPASS": script, "SSH_ASKPASS_REQUIRE": "force", "SAANI_ASKPASS_TITLE": PROMPT_TITLE}
        code, out = run_tool(add_command(key, seconds), env=env, timeout=WAIT_SECONDS)
        if code != 0 and "agent refused operation" in out:
            raise Refused(f"the SSH agent refused the key ({out.strip()[-200:]}): another prompt would fail the same way")
        if code != 0:
            raise NoKey("the dialog was cancelled or ssh-add refused the key" + (f" ({out.strip()[-200:]})" if out.strip() else ""))
        return True
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ---------------------------------------------------------------- step 2: a terminal window

# Run inside the new window: ssh-add on the window's own terminal (the owner types the passphrase there), a pause on a failure.
TERMINAL_SCRIPT = ("import subprocess, sys\n"
                   "code = subprocess.call(sys.argv[1:])\n"
                   "if code:\n"
                   "    input('ssh-add failed (exit %d): press Enter to close ' % code)\n"
                   "sys.exit(code)\n")


def terminal_argv(key, seconds):
    return [sys.executable, "-I", "-c", TERMINAL_SCRIPT, *add_command(key, seconds)]


def linux_terminal(argv):
    """The command that opens the first terminal found running `argv`, or None."""
    for name, lead in (("x-terminal-emulator", ["-e"]), ("gnome-terminal", ["--"]), ("konsole", ["-e"]), ("xterm", ["-e"])):
        found = shutil.which(name)
        if found:
            return [found, *lead, *argv]
    return None


def apple_script_text(argv):
    """The AppleScript that opens Terminal.app running `argv` (quoted for the shell, then for AppleScript)."""
    line = shlex.join(argv) + "; exit"
    return 'tell application "Terminal" to activate\ntell application "Terminal" to do script "' + line.replace("\\", "\\\\").replace('"', '\\"') + '"'


def open_terminal(argv):
    """Opens a new terminal window running `argv`; the Popen, or raises NoKey. On macOS the Popen is osascript's (it ends at once)."""
    which = platform()
    try:
        if which == "windows":
            return subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_CONSOLE)
        if which == "macos":
            if not shutil.which("osascript"):
                raise NoKey("no osascript to open Terminal.app")
            return subprocess.Popen(["osascript", "-e", apple_script_text(argv)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
        command = linux_terminal(argv)
        if not command:
            raise NoKey("no terminal found (x-terminal-emulator, gnome-terminal, konsole, xterm)")
        return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        raise NoKey(f"could not open a terminal window: {e}")


def via_terminal(key, seconds):
    """Step 2. True when the key is in the agent after the owner used the new window; raises NoKey when no window opens or the key does not
    arrive within WAIT_SECONDS."""
    if not desktop():
        raise NoKey("no desktop session for a terminal window")
    proc = open_terminal(terminal_argv(key, seconds))
    print("   a terminal window opened: type the key's passphrase there (it does not pass through Saani or this session)", flush=True)
    if poll(key, proc):
        return True
    raise NoKey("the key was not loaded in the terminal window in time")


# ---------------------------------------------------------------- step 3: the owner's own command

def poll(key, proc=None, wait=None):
    """True as soon as the agent has the key; False after `wait` seconds (WAIT_SECONDS), or when `proc` (the window) ended with a failure."""
    deadline = time.monotonic() + (WAIT_SECONDS if wait is None else wait)
    while True:
        if agent_state(key) == "loaded":
            return True
        if proc is not None and proc.poll() not in (None, 0):
            return False
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_SECONDS)


def via_agent(key, seconds):
    """Step 3. Prints the one command and waits for the agent to have the key; raises NoKey when it does not come."""
    shown = subprocess.list2cmdline(add_command(key, seconds)) if sys.platform == "win32" else shlex.join(add_command(key, seconds))
    print(f"   load the key from a terminal of your own, then Saani goes on (waiting up to {WAIT_SECONDS} s):\n     {shown}", flush=True)
    if poll(key):
        return True
    raise NoKey(f"the key was not in the agent after {WAIT_SECONDS} s: run `{shown}` and then saani deploy again")


# ---------------------------------------------------------------- the ladder

def ensure(key, mode, seconds):
    """Makes sure the agent holds `key`. Returns 'present' (it already did: no prompt), or the step that loaded it ('gui', 'terminal' or
    'agent'): the caller then removes the key at the end. Raises NoKey."""
    if mode not in MODES:
        raise NoKey(f"[deploy] key_prompt must be one of {', '.join(MODES)}, not {mode!r}")
    state = agent_state(key)
    if state == "loaded":
        return "present"
    if state == "no agent":
        raise NoKey("no SSH agent is reachable (ssh-add -l could not connect): start it (Windows: Start-Service ssh-agent; elsewhere "
                    "eval \"$(ssh-agent)\") and run saani deploy again")
    if state == "unreadable":
        raise NoKey(f"the fingerprint of {key} cannot be read (ssh-keygen -l -f), so Saani cannot tell whether the agent holds it: put the public "
                    f"key next to it ({key}.pub, from ssh-keygen -y -f) and run saani deploy again")
    if os.environ.get(AUTO_VAR):
        raise NoKey("the deploy key is not in the SSH agent and an auto run never prompts: only the owner loads it, from their own session")
    steps = {"auto": ("gui", "terminal", "agent"), "gui": ("gui",), "terminal": ("terminal",), "agent": ("agent",)}[mode]
    last = ""
    for step in steps:
        try:
            {"gui": via_dialog, "terminal": via_terminal, "agent": via_agent}[step](key, seconds)
            return step
        except Refused:
            raise
        except NoKey as e:
            last = str(e)
            if step != steps[-1]:
                print(f"   {step}: {e}; trying the next way", flush=True)
    raise NoKey(last)
