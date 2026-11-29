"""saani sentinel <name> | --list | <name> --dry-run: one named diagnostic on the project's server, its output redacted (docs/SAANI.md,
"Sentinel"). Standard library only.

The command owns every ssh detail, so an agent never builds an ssh command line: only a name listed in `[sentinel] scripts` runs, as the
remote command of a restricted key (the server's dispatcher reads it as SSH_ORIGINAL_COMMAND). Every setting comes from the main checkout's saani.toml,
whichever checkout the command runs in (`cfg`). The key's path is only passed on (`-i`); its content is never read. Before connecting, the key file must exist and be readable by this process (the one
that starts ssh): it is opened and closed again, not a byte read. `--list` and `--dry-run` never touch it.

ssh is the first `ssh` in an absolute folder of the PATH, run by its absolute path (never one in the current folder), with `-F none`: no
ssh config file is read.

stdout and stderr are each capped at `max_output_kb` (the rest is read and dropped, and the output says so); a stream cut by the cap or
by a timeout's kill loses its unfinished last line too (a value cut in two would escape the redaction). Then both go through
saani/redact.py with the project's switches before anything is printed. The raw output is kept nowhere: no log, no temp file, not in an
error message. If the redaction refuses, nothing of the output is printed.

Exit codes, each with a one-line message on stderr:
  0 the script ran and exited 0         1 the script ran and exited non-zero (its redacted output is printed)
  2 refused before ssh (name, config, key)  3 could not connect, authenticate or verify the host (ssh's 255), or ssh could not start
  4 timeout (the process is killed)     5 the redaction refused: nothing of the output is printed
A remote script that itself exits 255 reads as 3: ssh gives no way to tell them apart.
"""
import os
import pathlib
import subprocess
import sys
import threading
import tomllib

from . import config, redact

OK, FAILED, REFUSED, NO_CONNECTION, TIMEOUT, REDACTION = 0, 1, 2, 3, 4, 5
CONNECT_TIMEOUT = 10                 # seconds for ssh to connect, within timeout_seconds
CHUNK = 65536


class Refused(Exception):
    """Refused before ssh: the message says what to change (it never holds the key's content)."""


def same_folder(a, b):
    return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))


def cfg():
    """The settings of the MAIN checkout's saani.toml, whichever checkout the command runs in: an older worktree's saani.toml could name
    another host or key, or weaker redaction, and an auto run chooses the folder it runs from (the guard copies only the names in)."""
    c = config.current()
    if c.base is None or same_folder(c.base, c.root):
        return c
    path = pathlib.Path(c.root) / config.FILE
    if not path.is_file():
        raise SystemExit(f"saani sentinel reads [sentinel] from the main checkout's {config.FILE} ({c.root}), and there is none there")
    return config.from_toml(tomllib.loads(path.read_text(encoding="utf-8")), c.root)


# ---------------------------------------------------------------- pure functions

def ssh_argv(host, user, port, key, name, known_hosts="", ssh="ssh"):
    """The ssh command that runs the script `name`, as a list (never a shell string). `key` is the key's path, or `<key>` to print it;
    `ssh` the client's absolute path (find_ssh). `-F none`: OpenSSH reads no config file at all (neither the user's nor the system's),
    checked before any file is opened, the same on every OS (a null device's name is not: an MSYS ssh takes `nul` for a file)."""
    argv = [ssh, "-F", "none", "-i", key,
            "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
            "-o", "BatchMode=yes", "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
            "-T", "-a", "-o", "ForwardAgent=no", "-x", "-o", "ClearAllForwardings=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no"]
    if known_hosts:
        argv += ["-o", f"UserKnownHostsFile={known_hosts}"]
    argv += ["-o", f"ConnectTimeout={CONNECT_TIMEOUT}", "-p", str(port), "-l", user, "--", host, name]
    return argv


def name_problem(names, scripts):
    """Why the names given on the command line are refused ("" when there is exactly one, plain, listed in `scripts`)."""
    if not names:
        return "name the script to run (saani sentinel --list shows them)"
    if len(names) > 1:
        return "one name only, nothing after it (saani sentinel <name>)"
    name = names[0]
    if not isinstance(name, str) or not config.SENTINEL_NAME.fullmatch(name):
        return "not a plain name (lower-case letters, digits, - and _): saani sentinel --list shows the names"
    if name not in scripts:
        return f"{name} is not in [sentinel] scripts of saani.toml (saani sentinel --list shows the names)"
    return ""


def exit_for(code):
    """The command's exit code for ssh's return code."""
    if code == 0:
        return OK
    if code == 255:
        return NO_CONNECTION
    return FAILED


# ---------------------------------------------------------------- checks

def key_path(c):
    return str(pathlib.Path(c.sentinel_key).expanduser())


def known_hosts_path(c):
    return str(pathlib.Path(c.sentinel_known_hosts).expanduser()) if c.sentinel_known_hosts else ""


def inside(folder, places):
    """Whether `folder` is one of `places` or under one of them (paths resolved; a place that cannot be resolved is skipped)."""
    try:
        f = pathlib.Path(folder).resolve()
    except (OSError, RuntimeError):
        return True                                   # cannot tell: treat it as inside, it is not searched
    for p in places:
        try:
            if f.is_relative_to(pathlib.Path(p).resolve()):
                return True
        except (OSError, RuntimeError, TypeError):
            continue
    return False


def find_ssh(skip=()):
    """The absolute path of the first ssh on the PATH, or "". Only absolute PATH folders are searched, never the current folder (which
    Windows' CreateProcess, and shutil.which there, would try first), and never a folder inside `skip` (the main checkout, the worktrees
    folder, every worktree: an activated virtual environment there must not supply an ssh). On Windows only `ssh.exe`: a `.cmd` or
    `.bat` would run through cmd.exe, whose quoting Python's argument list does not follow."""
    name = "ssh.exe" if os.name == "nt" else "ssh"
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip().strip('"')
        if not folder or not os.path.isabs(folder) or inside(folder, skip):
            continue
        candidate = os.path.join(folder, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return ""


def worktrees(root):
    """The project's worktrees as git lists them (the main checkout first); [] when git cannot say."""
    try:
        r = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=root, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    return [line[9:] for line in r.stdout.splitlines() if line.startswith("worktree ")] if r.returncode == 0 else []


def check_settings(c):
    """The settings the command needs, before anything else; Refused names the [sentinel] setting to set."""
    if not c.sentinel_host:
        raise Refused("[sentinel] host is empty: set the server in saani.toml (docs/CONFIG.md, [sentinel])")
    if not c.sentinel_user:
        raise Refused("[sentinel] user is empty: set the ssh user in saani.toml (docs/CONFIG.md, [sentinel])")
    if not c.sentinel_key:
        raise Refused("[sentinel] key is empty: set the path of the Sentinel's key in saani.toml, outside every repo "
                      "(e.g. ~/.ssh/webshop-sentinel)")
    places = (c.root, c.wt_dir, *worktrees(c.root))
    for setting in ("key", "known_hosts"):
        problem = config.sentinel_path_problem(getattr(c, f"sentinel_{setting}"), places, setting)
        if problem:
            raise Refused(f"[sentinel] {setting} {problem}")
    return places


def check_key_file(path):
    """The key file exists and this process can open it for reading (what ssh, its child, needs): opened and closed again, not a byte
    read. Refused names the setting, never the path's content."""
    if not os.path.isfile(path):
        raise Refused("[sentinel] key: no such file here: create the key there, or set the right path in saani.toml")
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        raise Refused("[sentinel] key: the file cannot be read by this process (the one that runs ssh, a headless run's too): give it "
                      "read access, or set another path in saani.toml") from None
    os.close(fd)


# ---------------------------------------------------------------- running

def capped_reader(stream, limit, sink):
    """Read the stream to its end; keep its first `limit` bytes in sink["data"], count the rest in sink["dropped"]."""
    kept = bytearray()
    dropped = 0
    try:
        while True:
            chunk = stream.read(CHUNK)
            if not chunk:
                break
            room = limit - len(kept)
            if room > 0:
                kept += chunk[:room]
            dropped += max(0, len(chunk) - max(room, 0))
    except (OSError, ValueError):
        pass
    sink["data"], sink["dropped"] = bytes(kept), dropped


def without_unfinished_line(data):
    """(data without its last, unterminated line, the bytes taken off): a stream cut by the cap or by a kill may end inside a value
    (`ann@exam`, `203.0.113`) that no longer looks like one to the redaction, or inside a UTF-8 character; that line goes whole."""
    end = data.rfind(b"\n") + 1
    return data[:end], len(data) - end


def run_ssh(argv, timeout, limit):
    """(return code or None on a timeout, stdout bytes, stderr bytes, stdout bytes dropped, stderr bytes dropped) of ssh; each stream
    kept up to `limit` bytes. No shell; stdin is the null device."""
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
    out, err = {}, {}
    readers = [threading.Thread(target=capped_reader, args=(proc.stdout, limit, out), daemon=True),
               threading.Thread(target=capped_reader, args=(proc.stderr, limit, err), daemon=True)]
    for r in readers:
        r.start()
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        code = None
    for r in readers:
        r.join(5)
    return code, out.get("data", b""), err.get("data", b""), out.get("dropped", 0), err.get("dropped", 0)


def clean(c, data):
    """The redacted text (redact.RedactError when it refuses)."""
    return redact.redact(data, emails=c.sentinel_redact_emails, ips=c.sentinel_redact_ips, extra=c.sentinel_redact_extra)


def say(message):
    print(f"saani sentinel: {message}", file=sys.stderr, flush=True)


def show_list(c):
    if not c.sentinel_scripts:
        print("no [sentinel] scripts in saani.toml (docs/CONFIG.md, [sentinel])")
        return OK
    width = max(len(n) for n in c.sentinel_scripts)
    for name, what in c.sentinel_scripts.items():
        print(f"{name.ljust(width)}  {what}")
    return OK


def run(args):
    c = cfg()
    names = list(args.name or [])
    if args.list:
        if names or args.dry_run:
            say("refused: --list takes no name and no other option")
            return REFUSED
        return show_list(c)
    try:
        problem = name_problem(names, c.sentinel_scripts)
        if problem:
            raise Refused(problem)
        name = names[0]
        places = check_settings(c)
        ssh = find_ssh(skip=places)
        if args.dry_run:
            print("dry-run: " + " ".join(ssh_argv(c.sentinel_host, c.sentinel_user, c.sentinel_port, "<key>", name,
                                                  known_hosts_path(c), ssh or "ssh")))
            return OK
        key = key_path(c)
        check_key_file(key)
    except Refused as e:
        say(f"refused: {e}")
        return REFUSED
    if not ssh:
        say("ssh could not start: no ssh in the folders of the PATH (is OpenSSH's client installed?)")
        return NO_CONNECTION
    argv = ssh_argv(c.sentinel_host, c.sentinel_user, c.sentinel_port, key, name, known_hosts_path(c), ssh)
    limit = c.sentinel_max_output_kb * 1024
    try:
        code, out, err, out_dropped, err_dropped = run_ssh(argv, c.sentinel_timeout_seconds, limit)
    except OSError as e:
        try:
            why = clean(c, e.strerror or type(e).__name__)
        except redact.RedactError:
            why = type(e).__name__
        say(f"ssh could not start ({why}): is OpenSSH's client installed and on the PATH?")
        return NO_CONNECTION
    cut = 0                                  # bytes of unfinished last lines taken off streams cut by the cap or the kill
    if out_dropped or code is None:
        out, n = without_unfinished_line(out)
        cut += n
    if err_dropped or code is None:
        err, n = without_unfinished_line(err)
        cut += n
    try:
        shown_out, shown_err = clean(c, out), clean(c, err)
    except redact.RedactError as e:
        said = f" (ssh exited {code})" if code == 255 else ""
        say(f"the redaction refused ({e}): nothing of the output of {name} is shown{said}")
        if code is None:
            say(f"{name} timed out after {c.sentinel_timeout_seconds:g} s and was stopped ([sentinel] timeout_seconds)")
            return TIMEOUT
        return REDACTION
    del out, err
    if shown_out:
        sys.stdout.write(shown_out if shown_out.endswith("\n") else shown_out + "\n")
        sys.stdout.flush()
    if shown_err:
        sys.stderr.write(shown_err if shown_err.endswith("\n") else shown_err + "\n")
        sys.stderr.flush()
    unfinished = f", and {cut} bytes of the unfinished last line dropped" if cut else ""
    if out_dropped or err_dropped:
        say(f"output capped at {c.sentinel_max_output_kb} KB per stream: {out_dropped + err_dropped} bytes dropped{unfinished} "
            "([sentinel] max_output_kb)")
    if code is None:
        say(f"{name} timed out after {c.sentinel_timeout_seconds:g} s and was stopped ([sentinel] timeout_seconds)"
            + (f"; {cut} bytes of the unfinished last line dropped" if cut and not (out_dropped or err_dropped) else ""))
        return TIMEOUT
    result = exit_for(code)
    if result == OK:
        say(f"{name} ran and exited 0")
    elif result == NO_CONNECTION:
        say(f"could not connect, authenticate or verify the host of {name} (ssh exit 255): check [sentinel] host, user, port, key and "
            "known_hosts, and the server's key restriction")
    else:
        say(f"{name} ran and exited {code}")
    return result


def add_parsers(sub):
    what = ("run one named diagnostic on the project's server through its restricted key ([sentinel] in saani.toml) and print its "
            "output, redacted; --list: the names")
    p = sub.add_parser("sentinel", help=what, description=what[0].upper() + what[1:] + ". Exit codes: 0 ran and exited 0, 1 ran and "
                       "exited non-zero, 2 refused before ssh, 3 could not connect, authenticate or verify the host, 4 timeout, 5 the "
                       "redaction refused.")
    p.add_argument("name", nargs="*", help="the script's name, one of [sentinel] scripts")
    p.add_argument("--list", action="store_true", help="print the names and descriptions; starts no ssh")
    p.add_argument("--dry-run", action="store_true", help="print the ssh command (the key shown as <key>); starts nothing")
    p.set_defaults(run=run)
