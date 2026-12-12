"""The guard: a Claude Code hook shipped by the plugin (hooks/hooks.json runs `saani guard` before every tool call, PreToolUse, and after
every Bash call, PostToolUse). Standard library only.

  saani guard        reads the hook's JSON on stdin; prints Claude Code's PreToolUse decision, or nothing

Two modes (docs/SAANI.md, The guard), told apart by the hook's `session_id` only, never by the folder or a file the model can write:
- **present** (no entry for this session in `~/.saani/auto/`): it prints nothing, so Claude Code's normal permissions apply, to
  `saani auto on` too: the owner is asked unless their own rules allow it. A present session never switches itself into auto mode.
- **auto** (`~/.saani/auto/<session_id>.json`): written by the PostToolUse hook once the whole Bash command `saani auto on ...` ran,
  ended normally and printed its marker line (`saani auto: on <id> folder=<path>`); removed by the owner from a terminal (`saani auto off
  --run <id>`, `turn_off_run`). After 12 hours it is over (renamed `<session_id>.over`): every call of that session is refused, it never
  falls back to present mode. Every tool call gets "allow" or "deny", never "ask", because an away run must not wait;
  `saani auto on` and `off` are refused (a run never re-arms or ends itself). The rules are an allowlist: what the guard cannot read for
  sure is refused, with the reason and how to go on. Each refusal adds a line to `~/.saani/auto/refusals.jsonl` (time, run, tool, short
  reason, the command's first word only).

Fail closed: when the registry cannot be read and an entry for this session might exist, the call is refused. If the hook cannot run at
all (timeout, no Python), Claude Code's normal permissions apply: it asks.

`state`, `turn_on`, `turn_off`, `turn_off_run` and `refusals` are for the auto run's commands and stop rules. `decide(event, ctx)` is the
whole decision, with no side effect, for the tests.
"""
import json
import os
import re
import sys

REFUSALS = "refusals.jsonl"
SESSION = re.compile(r"[A-Za-z0-9_-]{1,128}")
RUN_ID = re.compile(r"[0-9A-Za-z_-]{1,64}")
MAX_HOURS = 12                      # an entry older than this is over (the run's own limit is 10 hours): every call refused
OVER = ".over"                      # the mark of a session whose entry is over: it stays until the owner's `saani auto off --run <id>`
WINDOWS = os.name == "nt"
PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
HOW = ("skip it and note it for the report; the owner can do it when present, or a reviewed change can add a rule to the guard "
       "(docs/SAANI.md, The guard)")
SECRETS_HOW = "the owner handles secrets, never an agent"


class RegistryError(Exception):
    """The registry could not be read: the guard cannot tell present from auto, so it refuses."""


class Refuse(Exception):
    """A refusal found deep inside a check, before the guard touches the filesystem or past its budget (a network path, a path outside
    the run's places, a walk too long): `decide` turns it into a deny."""

    def __init__(self, code, why, how=HOW):
        super().__init__(why)
        self.code, self.why, self.how = code, why, how


BUDGET_SECONDS = 7.0                # the guard's own time for one decision, every folder walk together: past it, refused (too big)
HARD_STOP_SECONDS = 9.0             # past this the hook denies and ends (too slow), well before its 15 s timeout


def network(p):
    """True for a path the system would open over the network: `\\\\host\\share`, `//host/share`, `\\\\?\\UNC\\...`, `\\\\.\\...`."""
    return len(p) >= 2 and p[0] in "\\/" and p[1] in "\\/"


# ---------------------------------------------------------------- the registry of auto sessions (~/.saani/auto)

def registry():
    return os.path.join(os.path.expanduser("~"), ".saani", "auto")


def _entry(session_id):
    return os.path.join(registry(), session_id + ".json") if isinstance(session_id, str) and SESSION.fullmatch(session_id) else None


def _over(path):
    return path[:-len(".json")] + OVER


def _read_over(path):
    """The over mark of the entry `path` as {..., "over": True} ({"over": True} when unreadable), or None when there is none."""
    try:
        with open(_over(path), encoding="utf-8") as f:
            data = json.load(f)
        return {**data, "over": True} if isinstance(data, dict) else {"over": True}
    except FileNotFoundError:
        return None
    except ValueError:
        return {"over": True}
    except OSError as e:
        raise RegistryError(type(e).__name__) from e


def state(session_id, now=None):
    """The auto run of this Claude Code session ({"id", "started", "main", "wt_dir", "folder", "deploy", settings}), or None. A session
    whose entry is over gets {..., "over": True}: it was on, so it never falls back to present mode. Raises RegistryError when the entry
    exists but cannot be read, or the registry cannot be looked at."""
    path = _entry(session_id)
    if path is None:
        return None
    over = _read_over(path)
    if over:
        return over
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return _read_over(path)                              # renamed to .over between the two looks (another call expired it)
    except (OSError, ValueError) as e:
        raise RegistryError(type(e).__name__) from e
    if not isinstance(data, dict):
        raise RegistryError("not an object")
    import datetime
    try:
        started = datetime.datetime.fromisoformat(data["started"])
    except (KeyError, TypeError, ValueError) as e:
        raise RegistryError("no start time") from e
    if (now or datetime.datetime.now()) - started > datetime.timedelta(hours=MAX_HOURS):
        try:
            os.replace(path, _over(path))                    # over: marked, every call refused until the owner's `saani auto off`
        except OSError:
            pass
        return {**data, "over": True}
    return data


def turn_on(session_id, run_id, main, wt_dir, folder=None, deploy=False, started=None, repo="", integration="dev", production="main",
            tests=(), worker_branch=r"^(bug|feat|task)/(\d+)-[a-z0-9-]+$", reference_clones=(), sentinel_scripts=(), not_secret=()):
    """Registers this session as an auto run (atomically). The settings are copied in, so nothing the run can edit changes the rules
    (`reference_clones`: the folders of [auto] reference_clones, read only; `sentinel_scripts`: the names of [sentinel] scripts;
    `not_secret`: the patterns of [auto] not_secret)."""
    import datetime
    path = _entry(session_id)
    if path is None:
        raise ValueError("not a session id")
    if not RUN_ID.fullmatch(str(run_id)):
        raise ValueError("run id: letters, digits, - and _ only")
    data = {"id": str(run_id), "started": started or datetime.datetime.now().isoformat(timespec="seconds"), "main": str(main),
            "wt_dir": str(wt_dir), "folder": str(folder) if folder else None, "deploy": bool(deploy), "repo": repo,
            "integration": integration, "production": production, "tests": [list(t) for t in tests if t], "worker_branch": worker_branch,
            "reference_clones": [str(c) for c in reference_clones], "sentinel_scripts": [str(n) for n in sentinel_scripts],
            "not_secret": [str(p) for p in not_secret]}
    os.makedirs(registry(), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)
    return data


def turn_off(session_id):
    """Removes this session's entry and its over mark: present mode again. Returns the entry that was there, or None."""
    path = _entry(session_id)
    try:
        was = state(session_id)
    except RegistryError:
        was = {}
    for p in (path, path and _over(path)):
        if p and os.path.exists(p):
            os.remove(p)
    return was


def turn_off_run(run_id):
    """Removes every entry of the run `run_id`, over marks included (the owner's `saani auto off --run <id>`, from a terminal). Returns
    how many."""
    done = 0
    try:
        names = os.listdir(registry())
    except FileNotFoundError:
        return 0
    for name in names:
        if not name.endswith((".json", OVER)):
            continue
        path = os.path.join(registry(), name)
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("id") == str(run_id):
            os.remove(path)
            done += 1
    return done


def remove_unreadable_over():
    """Removes the over marks that cannot be read or name no run (no id to match them by): the owner's `saani auto off`, from a terminal.
    Until then their session stays refused. Returns their session ids."""
    removed = []
    try:
        names = os.listdir(registry())
    except FileNotFoundError:
        return removed
    for name in names:
        if not name.endswith(OVER):
            continue
        path = os.path.join(registry(), name)
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("id"), str) and RUN_ID.fullmatch(data["id"]):
                continue
        except ValueError:
            pass
        except OSError:
            continue                                         # cannot even be opened: left as it is (still refused)
        os.remove(path)
        removed.append(name[:-len(OVER)])
    return removed


def refusals(run=None, project=None):
    """{"total": n, "by_reason": {reason: n}} of the refusal log, for the run `run` (None: every line) and, when given, the project
    whose main checkout is `project` (two projects' runs never mix)."""
    out = {"total": 0, "by_reason": {}}
    path = os.path.join(registry(), REFUSALS)
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if run is not None and row.get("run") != run:
                continue
            if project is not None and row.get("project") != norm(project):
                continue
            reason = row.get("reason", "?")
            out["total"] += 1
            out["by_reason"][reason] = out["by_reason"].get(reason, 0) + 1
    return out


def safe_word(word):
    """The first word of a command as it may be logged: a plain name, else "?" (it could hold a value)."""
    return word if re.fullmatch(r"[A-Za-z0-9._+\[-]{1,32}", word or "") else ("?" if word else "")


def log_refusal(st, tool, reason, word):
    import datetime
    project = (st or {}).get("main")
    row = {"time": datetime.datetime.now().isoformat(timespec="seconds"), "run": (st or {}).get("id"),
           "project": norm(project) if project else None, "tool": str(tool)[:40], "reason": reason, "word": safe_word(word)}
    try:
        os.makedirs(registry(), exist_ok=True)
        with open(os.path.join(registry(), REFUSALS), "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- paths

def git_dirs(cwd):
    """(the checkout's top folder, the repository's shared git folder) for `cwd`, without running git; None outside a git checkout."""
    d = os.path.abspath(cwd)
    while True:
        dot = os.path.join(d, ".git")
        if os.path.isdir(dot):
            gitdir = dot
            break
        if os.path.isfile(dot):
            with open(dot, encoding="utf-8") as f:
                text = f.read().strip()
            if not text.startswith("gitdir:"):
                return None
            gitdir = text[7:].strip()
            if not os.path.isabs(gitdir):
                gitdir = os.path.join(d, gitdir)
            break
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent
    common = gitdir
    commondir = os.path.join(gitdir, "commondir")
    if os.path.isfile(commondir):
        with open(commondir, encoding="utf-8") as f:
            rel = f.read().strip()
        common = rel if os.path.isabs(rel) else os.path.join(gitdir, rel)
    return d, os.path.normpath(common)


def norm(p):
    return os.path.normcase(os.path.realpath(str(p)))


NETWORK_HOW = "use a local path inside the worktree"
DRIVE_REMOTE = 4                    # GetDriveTypeW: a mapped network drive


def drive_type(letter):
    """Windows' kind of the drive `letter` (GetDriveTypeW, from the local mapping, no network lookup); 0 elsewhere or when unknown."""
    if not WINDOWS:
        return 0
    try:
        import ctypes
        return int(ctypes.windll.kernel32.GetDriveTypeW(f"{letter}:\\"))
    except Exception:
        return 0


def posix_view(p, cwd):
    """`p` the way Git Bash reads it, `..` folded lexically from the current folder (Git Bash's /c/... form of `cwd`): `\\` is `/`, C:/ is
    /c/, /c/.. is /, and `..` may climb above a drive's root."""
    import posixpath

    def gitbash(x):
        x = str(x).replace("\\", "/")
        if re.match(r"^[A-Za-z]:(?!/)", x):
            raise Refuse("drive-relative path", "a drive-relative path (C:x, or C: alone: that drive's current folder)", how="use the full path, C:/...")
        m = re.match(r"^([A-Za-z]):(.*)", x)
        return "/" + m.group(1).lower() + m.group(2) if m else x
    q = gitbash(p)
    if not q.startswith("/"):
        q = gitbash(cwd).rstrip("/") + "/" + q
    return posixpath.normpath(q)


def gitbash_path(p, cwd, temp=None):
    """The Windows path Git Bash opens for `p`, read through one allowlist: after folding (posix_view), an absolute path is only
    /<drive>/... (that drive), /tmp/... (the temp folder) or exactly /dev/null. Everything else Git Bash maps outside the drives (/proc,
    /dev, /etc, /usr, /bin, /cygdrive, /mnt, /home, / itself...) and is refused, before any filesystem call; so is a mapped network drive.
    Elsewhere than Windows: the path itself, devices (/dev/... but /dev/null) and /cygdrive refused."""
    q = posix_view(p, cwd)
    low = q.lower()
    if low == "/dev/null":
        return os.path.join(cwd, "/dev/null")
    if not WINDOWS:
        if re.match(r"^/(dev|cygdrive)(/|$)", low):
            raise Refuse("posix path", "a device or /cygdrive path (/dev/clipboard reads the clipboard; only /dev/null is allowed)",
                         how="use a file inside the worktree")
        return os.path.join(cwd, str(p))
    m = re.match(r"^/([a-z])(/.*)?$", low)
    if m:
        letter = q[1].upper()
        if drive_type(letter) == DRIVE_REMOTE:
            raise Refuse("network path", f"a path on the network drive {letter}: (the guard does not look it up, that would connect to "
                         "the host)", how=NETWORK_HOW)
        return letter + ":" + (q[2:] or "/")
    if low == "/tmp" or low.startswith("/tmp/"):
        import tempfile
        return (temp or tempfile.gettempdir()) + q[4:]
    raise Refuse("posix path", "a path Git Bash maps outside the drives (/proc, /dev, /etc, /usr, /cygdrive, /...; only /<drive>/..., "
                 "/tmp/... and /dev/null are read)", how="use a path inside the worktree, C:/... or /c/...")


def resolve(p, cwd, temp=None, tilde=False):
    """`p` as a normalized absolute path: read the way Git Bash reads it (gitbash_path: `..` folded, /c/... and /tmp mapped, anything
    else outside the drives refused), case folded on Windows. A network path is refused before any filesystem call (looking it up would
    connect to that host)."""
    p = str(p)
    if network(p):
        raise Refuse("network path", "a network path (\\\\host\\share, //host/share): the guard does not look it up, that would connect "
                     "to the host", how=NETWORK_HOW)
    if tilde and (p == "~" or p.startswith(("~/", "~\\"))):
        p = os.path.expanduser("~") + p[1:]
    full = gitbash_path(p, cwd, temp)
    if network(full):
        raise Refuse("network path", "a network path (\\\\host\\share, //host/share): the guard does not look it up, that would connect "
                     "to the host", how=NETWORK_HOW)
    return norm(full)


def inside(p, base):
    if not base:
        return False
    return p == base or p.startswith(base.rstrip("\\/") + os.sep)


class Context:
    """What the decision needs: the run's folders (normalized), the branches, the repository and the test commands."""

    def __init__(self, cwd, wt_dir=None, folder=None, temp=None, main=None, repo="", integration="dev", production="main",
                 worker_branch=None, tests=(), home=None, session=None, clones=(), sentinel=(), mcp_allow=(), not_secret=()):
        import tempfile
        self.mcp_allow = {r for r in mcp_allow if isinstance(r, str) and MCP_RULE.fullmatch(r)}   # whole-tool rules only (#183)
        self.session = session                                # the hook's session_id: its own saved tool outputs are readable
        self.temp = norm(temp or tempfile.gettempdir())
        self.cwd = norm(cwd)
        self.wt_dir = norm(wt_dir) if wt_dir else None
        self.folder = norm(folder) if folder else None
        self.main = norm(main) if main else None
        self.home = norm(home or os.path.expanduser("~"))
        self.saani_home = norm(os.path.join(home or os.path.expanduser("~"), ".saani"))
        self.repo = repo
        self.integration = integration
        self.production = production
        self.worker_branch = re.compile(worker_branch) if isinstance(worker_branch, str) else (
            worker_branch or re.compile(r"^(bug|feat|task)/(\d+)-[a-z0-9-]+$"))
        self.tests = [list(t) for t in tests if t]
        # The reference clones ([auto] reference_clones): read only. One that is, holds or sits in one of the run's places, the main
        # checkout, temp, ~/.saani or the home folder is dropped (saani.toml's check refuses it already; this is the guard's own).
        places = [x for x in (self.wt_dir, self.folder, self.main, self.temp, self.saani_home) if x]
        self.clones = []
        for c in clones:
            if not isinstance(c, str) or not c or network(c) or not os.path.isabs(c):
                continue
            c = norm(c)
            if inside(self.home, c) or any(inside(c, x) or inside(x, c) for x in places):
                continue
            self.clones.append(c)
        # The names of [sentinel] scripts (saani sentinel <name>): a name that is not plain, or holds a word read as a secret, is dropped
        # (saani.toml's check refuses it already; this is the guard's own).
        self.sentinel = {n for n in sentinel if isinstance(n, str) and SENTINEL_NAME.fullmatch(n)
                         and not any(b in n for b in SENTINEL_BANNED)}
        # The patterns of [auto] not_secret (#189): a pattern that is not valid is dropped (saani.toml's check refuses it already).
        self.not_secret = [rx for rx in (not_secret_rx(p) for p in not_secret if isinstance(p, str)) if rx]
        self.deadline = None                                 # set by decide(): one deadline for the whole decision

    def in_time(self):
        """Refuses once the decision's time (BUDGET_SECONDS for the whole call, every folder walk together) is spent."""
        import time
        now = time.monotonic()
        if self.deadline is None:
            self.deadline = now + BUDGET_SECONDS
        if now >= self.deadline:
            raise Refuse("too big", "more to look through than the guard's time for one decision (folder walks)",
                         how="name the files, or a narrower path")

    def path(self, p, cwd=None, tilde=False):
        return resolve(p, cwd or self.cwd, self.temp, tilde)

    def in_run(self, p):
        """Inside the worktrees folder or the run's folder."""
        return inside(p, self.wt_dir) or inside(p, self.folder)

    def cd_ok(self, p):
        """A worktree (or a folder in one) or the run's folder; never the worktrees folder itself."""
        return inside(p, self.folder) or (inside(p, self.wt_dir) and p != self.wt_dir)

    def writable(self, p):
        return self.in_run(p) or inside(p, self.temp)

    def clone_of(self, p):
        """The reference clone `p` is in (the clone's folder or below it, after links are resolved), or None. Read only: never a place
        the run writes, cds into or runs tests from."""
        return next((c for c in self.clones if inside(p, c)), None)

    def checkout_rel(self, p):
        """The parts of `p` inside its checkout (a worktree or the main checkout), or None."""
        for base, skip in ((self.wt_dir, 1), (self.main, 0)):
            if base and inside(p, base) and p != base:
                return [x for x in re.split(r"[\\/]+", p[len(base):]) if x][skip:]
        return None

    def listed(self, p):
        """True when `p`, a file in a worktree (the run's folder is one) or a reference clone, matches a pattern of [auto] not_secret by
        its path inside that checkout, after links are resolved: the "secret"/"token" name rule skips it (#189). Never the hard rules."""
        if not self.not_secret or not p:
            return False
        p = norm(p)
        rel = None
        if self.wt_dir and inside(p, self.wt_dir) and p != self.wt_dir:
            rel = [x for x in re.split(r"[\\/]+", p[len(self.wt_dir):]) if x][1:]
        else:
            clone = self.clone_of(p)
            if clone and p != clone:
                rel = [x for x in re.split(r"[\\/]+", p[len(clone):]) if x]
        # A part Windows would read otherwise (a `:stream`, trailing dots or spaces) is never listed.
        if not rel or any(":" in x or x != x.rstrip(". ") for x in rel):
            return False
        return any(rx.fullmatch("/".join(rel)) for rx in self.not_secret)


MCP_RULE = re.compile(r"mcp__[A-Za-z0-9_.-]+__[A-Za-z0-9_.-]+")
SETTINGS_WITH_RULES = (".claude/settings.json", ".claude/settings.local.json")


def mcp_rules(main):
    """The MCP tools a project allows in an auto run (#183): the exact `mcp__<server>__<tool>` entries of `permissions.allow` in the main
    checkout's `.claude/settings.json` and `settings.local.json`. Read only, read at every call. A file that is missing, unreadable or not
    valid JSON adds nothing (default closed). Not the user's own settings, not a worktree's copy, no wildcard, no argument pattern."""
    out = set()
    for rel in SETTINGS_WITH_RULES if main else ():
        try:
            with open(os.path.join(main, *rel.split("/")), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        perms = data.get("permissions") if isinstance(data, dict) else None
        rules = perms.get("allow") if isinstance(perms, dict) else None
        out.update(r.strip() for r in rules if isinstance(r, str) and MCP_RULE.fullmatch(r.strip())) if isinstance(rules, list) else None
    return out


def context(cwd, st, session=None):
    return Context(cwd, wt_dir=st.get("wt_dir"), folder=st.get("folder"), main=st.get("main"), repo=st.get("repo", ""),
                   integration=st.get("integration", "dev"), production=st.get("production", "main"),
                   worker_branch=st.get("worker_branch"), tests=st.get("tests") or (), session=session,
                   clones=st.get("reference_clones") or (), sentinel=st.get("sentinel_scripts") or (), mcp_allow=mcp_rules(st.get("main")),
                   not_secret=st.get("not_secret") or ())


# ---------------------------------------------------------------- secrets and protected files

STRONG_NAMES = {".netrc", "_netrc", ".npmrc", "npmrc", ".pypirc", ".pgpass", ".envrc", ".git-credentials", "hosts.yml", ".claude.json",
                "consolehost_history.txt", ".bash_history", ".python_history", ".gitconfig", ".yarnrc.yml", "pip.ini", "pip.conf"}
STRONG_PREFIXES = (".claude.json", ".npmrc", ".netrc")          # their backups too (.claude.json.backup, .npmrc.bak, .netrc~)
STRONG_TAILS = ([".config", "git", "config"], [".m2", "settings.xml"],
                [".git", "refs", "stash"], [".git", "logs", "refs", "stash"], [".git", "packed-refs"],     # the owner's stash, by its id
                [".git", "saani-auto-run.json"])      # the run's record: it holds the watcher's token (#67)
SECRET_DIRS = {".ssh", ".gnupg", ".kube", "psreadline"}
KEY_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".ppk", ".jks", ".keystore", ".kdbx")
KEY_PREFIXES = ("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")


def home_claude(c, session=None):
    """True for a path inside ~/.claude/ (Claude Code's own settings, sessions, credentials), but its projects' memory
    (projects/<p>/memory/) and this session's own saved tool outputs (projects/<p>/<session>/tool-results/, never another session's: the
    owner's may hold printed secrets). Judged on the path as given (`..` folded) and, by the caller, on the resolved path too (a link out
    of tool-results/ is judged where it leads). A part's `:stream` and trailing dots and spaces are dropped as Windows drops them; a part
    that is then empty (`...`) or `..` (`.. `) is not read for sure: a secret."""
    if not os.path.isabs(c):
        return False
    home = os.path.join(os.path.expanduser("~"), ".claude")
    own = os.path.normcase(session) if isinstance(session, str) and SESSION.fullmatch(session) else None
    for base in {os.path.normcase(os.path.normpath(home)), norm(home)}:
        p = os.path.normcase(os.path.normpath(c))
        if inside(p, base):
            rel = [x.split(":")[0].rstrip(". ") for x in re.split(r"[\\/]+", p[len(base):]) if x]
            if "" in rel or ".." in rel or rel[:1] != ["projects"]:
                return True
            memory = len(rel) >= 3 and rel[2] == "memory"
            results = own is not None and len(rel) >= 4 and rel[2] == own and rel[3] == "tool-results"
            return not (memory or results)
    return False


def not_secret_rx(pattern):
    """The regex of one [auto] not_secret pattern (#189), or None when it is not valid: a path relative to the checkout, `/` between parts
    (`\\` read as `/`), `*` and `?` inside one part, `**` as a whole part for any folders. Refused: an absolute or drive path, `..`, `.`, an
    empty part, a `:`, brackets or braces, a `**` inside a part, and a last part with no plain character (`*`, `**`): the list names files.
    Case-insensitive on Windows."""
    if not isinstance(pattern, str):
        return None
    p = pattern.strip().replace("\\", "/")
    parts = p.split("/")
    if (not p or p.startswith("/") or ":" in p or re.search(r"[\[\]{}]", p) or any(x in ("", ".", "..") for x in parts)
            or not re.search(r"[^*?]", parts[-1])):
        return None
    out = []
    for k, part in enumerate(parts):
        if part == "**":
            out.append(r"(?:[^/]+/)*")
            continue
        if "**" in part:
            return None
        out.append("".join(r"[^/]*" if c == "*" else r"[^/]" if c == "?" else re.escape(c) for c in part)
                   + ("/" if k < len(parts) - 1 else ""))
    return re.compile("".join(out), re.IGNORECASE if WINDOWS else 0)


def secret_name(raw, resolved=None, strict=True, session=None, listed=False):
    """True when the path names a secret: .env, .env.*, .envrc, keys (*.pem, *.key, *.p12, *.pfx, *.ppk, *.jks, *.keystore, *.kdbx,
    id_rsa*, id_ed25519*...), anything with "credentials" in its name, .netrc, .npmrc and npmrc, .pypirc, .pgpass, .git-credentials, any
    hosts.yml, .docker/config.json, .git/config (tokens in remote URLs), ~/.claude.json and ~/.claude/ (but its projects' memory),
    PowerShell's history (PSReadLine/, ConsoleHost_history.txt), .bash_history, .python_history, .gitconfig and .config/git/config
    (insteadOf tokens), .m2/settings.xml, .git/saani-auto-run.json (the run's record), .yarnrc.yml, pip.ini, pip.conf, backups of .claude.json, .npmrc and .netrc, anything under .ssh/, .gnupg/, .kube/ or /proc/, a name with "secret" or
    "token" in it. Not `strict` (a word of a shell command that may not be a file, like a branch name): the "secret"/"token" rule needs a
    dot in the name or an existing file. `listed` (the caller's Context.listed of the resolved path, [auto] not_secret): the
    "secret"/"token" rule is skipped, every other rule holds."""
    for c in (raw, resolved):
        if not c:
            continue
        low = str(c).replace("\\", "/").lower()
        if re.match(r"^/proc(/|$)", low):
            return True
        parts = [x for x in low.split("/") if x]
        if not parts:
            continue
        if SECRET_DIRS & set(parts) or parts[-2:] == [".docker", "config.json"] or home_claude(str(c), session):
            return True
        clean = [x.split(":")[0].rstrip(". ") for x in parts]          # Windows: `.git./config`, `packed-refs::$DATA` are the files
        if clean[-2:] == [".git", "config"] or any(clean[-len(t):] == t for t in STRONG_TAILS):
            return True
        if ".git" in clean[:-1] and clean[-1] in ("config", "config.worktree"):     # a submodule's or a worktree's (.git/modules/x/config)
            return True
        name = parts[-1].split(":")[0].rstrip(". ") or parts[-1]       # Windows: `.env::$DATA` and `.env.` are `.env`
        if name == ".env" or name.startswith((".env.",) + STRONG_PREFIXES) or name in STRONG_NAMES or "credentials" in name:
            return True
        if name.endswith(KEY_SUFFIXES) or name.startswith(KEY_PREFIXES):
            return True
        if ("secret" in name or "token" in name) and not listed:
            if strict or "." in name or (resolved and os.path.isfile(resolved)):
                return True
    return False


PROTECTED_PARTS = {".git", ".githooks", ".claude"}
PROTECTED_NAMES = {".mcp.json", "saani.toml", "claude.md", "claude.local.md", "codeowners", ".gitignore"}
WALK_CAP = 20000                    # entries a folder walk looks at; past it the guard cannot tell, so it refuses


def protected(p, ctx):
    """True for what an auto run never writes: any path through .git, .githooks or .claude, .mcp.json, CLAUDE.md and CLAUDE.local.md
    (the agents' instructions), .github/workflows/, .github/actions/, CODEOWNERS, .github/dependabot.yml, ~/.saani, and the guard's own
    files (saani/guard.py, saani.toml, hooks/hooks.json, a checkout's top `hooks/` folder). Trailing dots and spaces of a part are ignored
    (Windows drops them: `.git.` is `.git`)."""
    parts = [x if k == 0 and re.fullmatch(r"[a-z]:", x) else (x.split(":")[0].rstrip(". ") or x)
             for k, x in enumerate(x for x in re.split(r"[\\/]+", p.lower()) if x)]
    if not parts:
        return True
    if PROTECTED_PARTS & set(parts) or parts[-1] in PROTECTED_NAMES:
        return True
    for k, part in enumerate(parts[:-1]):
        if part == ".github" and (parts[k + 1] in ("workflows", "actions") or parts[k + 1] in ("dependabot.yml", "dependabot.yaml")):
            return True
    if parts[-2:] in (["saani", "guard.py"], ["hooks", "hooks.json"]) or inside(p, ctx.saani_home):
        return True
    rel = ctx.checkout_rel(p)
    return bool(rel) and rel[0] == "hooks"


def holds_protected(p, ctx):
    """True when removing `p` would remove something protected or one of the run's places: `p` itself, or anything in its tree (a
    capped walk: a tree too big to look through is refused too)."""
    if protected(p, ctx):
        return True
    if any(base and inside(base, p) for base in (ctx.wt_dir, ctx.folder, ctx.main, ctx.saani_home, ctx.temp, ctx.home)):
        return True
    return os.path.isdir(p) and tree_has(p, lambda path, name: protected(path, ctx), ctx) is not None


# ---------------------------------------------------------------- the decision

class Unsure(Exception):
    """A shell construct the guard does not read for sure: refused. `code` is the log's short reason: `redirect` and `here-document` for
    what the guard reads but does not allow, `unsure` for what it cannot read at all."""

    def __init__(self, what, code="unsure"):
        super().__init__(what)
        self.code = code


def allow(why):
    return ("allow", f"Saani guard (auto run): allowed, {why}.", "", "")


def deny(code, why, word="", how=HOW):
    return ("deny", f"Saani guard (auto run): refused, {why}. To go on: {how}.", code, word)


READ_TOOLS = {"Read": "file_path", "LS": "path", "Glob": "path"}
EDIT_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
OTHER_TOOLS = {"Agent", "Task", "TodoWrite", "ToolSearch", "Skill", "SendMessage", "WebSearch", "WebFetch",
               "BashOutput", "KillShell", "KillBash", "TaskOutput", "TaskStop",
               "SubagentHandback"}                           # a subagent hands its report back to the session that started it


def decide(event, ctx):
    """("allow" | "deny", reason, short reason for the log, the refused command's first word) for one PreToolUse event in an auto run."""
    import time
    ctx.deadline = time.monotonic() + BUDGET_SECONDS
    try:
        return decide_tool(event, ctx)
    except Refuse as e:
        return deny(e.code, e.why, how=e.how)


def decide_tool(event, ctx):
    tool = event.get("tool_name")
    inp = event.get("tool_input")
    if not isinstance(inp, dict):
        inp = {}
    if tool == "Bash":
        command = inp.get("command")
        if not isinstance(command, str) or not command.strip():
            return deny("unreadable command", "a Bash call without a command")
        return bash(command, ctx, background=inp.get("run_in_background") not in (None, False))
    if tool in READ_TOOLS:
        for key in (READ_TOOLS[tool], "file_path", "path", "pattern"):
            value = inp.get(key)
            if value is not None and not isinstance(value, str):
                return deny("unreadable path", f"{tool} with a {key} that is not text")
            full = ctx.path(value, tilde=True) if value else None
            if value and secret_name(value, full, session=ctx.session, listed=ctx.listed(full)):
                return deny("secret", f"{tool} of a secret file (keys, .env, credentials, tokens are never read in an auto run)",
                            how=SECRETS_HOW)
        return allow(f"{tool} outside the secrets")
    if tool == "Grep":
        return grep_tool(inp, ctx)
    if tool in EDIT_TOOLS:
        raw = inp.get(EDIT_TOOLS[tool], inp.get("file_path"))
        if not isinstance(raw, str) or not raw:
            return deny("unreadable path", f"{tool} without a file path")
        p = ctx.path(raw, tilde=True)
        if secret_name(raw, p, listed=ctx.listed(p)):
            return deny("secret", f"{tool} of a secret file", how=SECRETS_HOW)
        if protected(p, ctx):
            return deny("guard file", f"{tool} of a protected file (.git, .githooks, .claude, .mcp.json, ~/.saani, the guard's files)",
                        how="those change only in a session with the owner present")
        if not ctx.writable(p):
            return deny("edit outside the worktrees", f"{tool} outside the worktrees folder, the run's folder and the temp folder",
                        how="work in the issue's worktree (saani start <n>)")
        return allow(f"{tool} inside the run's folders")
    if tool == "AskUserQuestion":
        return deny("question", "no questions in an auto run (nobody answers)", how="note the question for the report and move on")
    if tool in OTHER_TOOLS:
        return allow(f"{tool} changes no file")
    if isinstance(tool, str) and tool in ctx.mcp_allow:
        return allow(f"{tool} is in permissions.allow of the project's .claude/settings.json")
    if isinstance(tool, str) and MCP_RULE.fullmatch(tool):
        return deny("unknown tool", f"the MCP tool {tool[:80]!r} is not allowed for an auto run",
                    how=f'the owner adds "{tool}" to permissions.allow in .claude/settings.json (or settings.local.json) of the main '
                        "checkout, in a session with the owner present")
    return deny("unknown tool", f"the tool {str(tool)[:40]!r} is not on the guard's list")


def grep_tool(inp, ctx):
    """Grep reads contents: only inside the worktrees, the run's folder or a reference clone, never a folder holding a secret unless a glob
    narrows it."""
    for key in ("path", "glob", "type"):
        if inp.get(key) is not None and not isinstance(inp.get(key), str):
            return deny("unreadable path", f"Grep with a {key} that is not text")
    root = ctx.path(inp.get("path") or ".", tilde=True)
    glob_ = inp.get("glob") or ""
    # Claude Code's Grep splits its glob on spaces and commas into several --glob patterns: each is judged, a file is searched when any
    # of them matches it.
    # A negated glob (`!tests/**`) and a type (`py`) only take files out of the search, so the search is judged without them: the files
    # it could read are never more than the files judged (with no other glob: every file below the path, the full walk below). A type is
    # a plain name, never an option ripgrep would read.
    globs = [g for g in re.split(r"[\s,]+", glob_) if g and not g.startswith("!")]
    if inp.get("type") and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_+.-]{0,30}", inp["type"]):
        return deny("grep option", "Grep with a type that is not a plain name", how="give a glob, like *.py")
    if secret_name(inp.get("path") or "", root, listed=ctx.listed(root)) or any(secret_name(g) for g in globs):
        return deny("secret", "Grep in secret files", how=SECRETS_HOW)
    if ".git" in git_parts(inp.get("path") or "") or ".git" in git_parts(root):
        return deny("secret", "Grep in a .git folder (its config holds remote URLs with tokens, packed-refs the owner's stash)",
                    how="search the checkout's files, outside .git")
    if root == ctx.home or not (ctx.in_run(root) or ctx.clone_of(root)):
        return deny("grep outside the worktrees", "Grep outside the worktrees folder, the run's folder and the reference clones",
                    how="search inside a worktree, or Read the file")
    if os.path.isdir(root):
        # Every file the search could read is looked at, by its path below the root and its full path (.docker/config.json,
        # .kube/config, .ssh/...): a glob narrows it only when it is a plain name pattern (no /, no **, no braces), which ripgrep matches
        # against the file's name; several patterns narrow it only when each is plain. A .git folder below the root is walked too,
        # whatever ripgrep would skip: a search that could read any file in it is refused (an unnarrowed search, or a glob matching a
        # name there: config, packed-refs...).
        import fnmatch
        # Braces or a separator Grep may not split on (a control character Python's \s takes) anywhere in the whole glob: the tokens the
        # guard sees may not be the ones ripgrep gets (`a,!{.env}` can be one glob), so nothing narrows the walk.
        plain = (bool(globs) and not re.search(r"[{}\x00-\x08\x0e-\x1f\x85\xa0  -     　]", glob_)
                 and not any(re.search(r"[/\\]|\*\*", g) for g in globs))

        real_root = os.path.realpath(root)

        def real_rel(path):
            # Where the entry really is (os.walk enters a junction, and a symlink below the root leads anywhere): its path below the
            # real root when it stays inside, its full real path when it leaves.
            real = os.path.realpath(path)
            inside = os.path.commonpath([real, real_root]) == real_root if os.path.splitdrive(real)[0] == os.path.splitdrive(real_root)[0] else False
            return real, (os.path.relpath(real, real_root) if inside else real)

        def hit(path, name):
            real, rrel = real_rel(path)
            if os.path.isdir(path):
                return not plain and (git_parts(name) == [".git"] or git_parts(real)[-1:] == [".git"])
            if plain and not any(fnmatch.fnmatchcase(name, g.lower()) for g in globs):
                return False
            rel = os.path.relpath(path, root)
            if ".git" in git_parts(rel)[:-1] or ".git" in git_parts(rrel)[:-1]:
                return True
            names = (rel, rrel, path, real)
            if not any(secret_name(x) for x in names):
                return False
            # A file the owner listed in [auto] not_secret (#189) is held only by the rules that are not the "secret"/"token" one.
            return not ctx.listed(real) or any(secret_name(x, listed=True) for x in names)
        found = tree_has(root, hit, ctx)
        if found:
            what = found if found == TOO_MANY else os.path.relpath(found, root).replace("\\", "/")
            return deny("secret", f"Grep in a folder tree that holds a secret file or a .git folder the search could read ({what[:160]})",
                        how="give Grep a deeper path, or a glob of plain names that does not match that file's name; a file that is "
                            "no secret but has \"secret\" or \"token\" in its name: the owner lists it in [auto] not_secret of saani.toml")
    return allow("Grep inside the run's folders")


def git_parts(p):
    """The parts of a path, lower case, a part's Windows `:stream` and trailing dots and spaces dropped (`.git.` is `.git`)."""
    return [x.split(":")[0].rstrip(". ") or x for x in re.split(r"[\\/]+", str(p).lower()) if x]


TOO_MANY = "more entries than the guard looks through"


def tree_has(root, test, ctx, skip=()):
    """The first entry of the tree for which `test(path, lowercase name)` holds (its path), TOO_MANY when the tree has more than WALK_CAP
    entries, else None. Refused once the decision's time is spent (ctx.in_time)."""
    seen = 0
    for top, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d.lower() not in skip]
        for name in dirs + files:
            seen += 1
            ctx.in_time()
            if seen > WALK_CAP:
                return TOO_MANY
            path = os.path.join(top, name)
            if test(path, name.lower()):
                return path
    return None


# ---------------------------------------------------------------- reading a shell command (a strict grammar)

class Word(str):
    """A shell word with its quotes removed; `glob` when it holds an unquoted *, ? or [; `heredoc` for a "$(cat <<'EOF' ... EOF\n)"."""
    glob = False
    heredoc = False


class Part:
    """One simple command: its words, `stdin` when it ends with a <<'EOF' here-document, and `sep`, the operator after it (&&, ||, ;,
    |, &, a newline; None for the last)."""

    def __init__(self, words, stdin=False, sep=None):
        self.words, self.stdin, self.sep = words, stdin, sep


DQ_HEREDOC = re.compile(r"\"\$\(cat <<'([A-Za-z_][A-Za-z0-9_]*)'\n(.*?)\n\1\n\)\"", re.S)
STDIN_HEREDOC = re.compile(r"<<'([A-Za-z_][A-Za-z0-9_]*)'[ \t]*\n(.*?)\n\1(?=\n|$)", re.S)
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
BOUNDARY = " \t\n;&|"


def split_bash(text):
    """[Part] of a command line, split on &&, ||, ;, |, & and newlines, quotes removed as bash does. Only what the guard reads for sure
    passes: plain words, single quotes, double quotes without $ or backticks, the redirections 2>&1, >/dev/null and 2>/dev/null, and the
    two message here-documents. Anything else raises Unsure."""
    if CONTROL.search(text):
        raise Unsure("a control character")
    parts, words = [], []
    buf, started, quoted, globbed, heredoc, stdin = [], False, False, False, False, False
    home = os.path.expanduser("~").replace("\\", "/")
    n, i = len(text), 0

    def flush():
        nonlocal buf, started, quoted, globbed, heredoc
        if started:
            w = Word("".join(buf))
            w.glob, w.heredoc = globbed, heredoc
            words.append(w)
        buf, started, quoted, globbed, heredoc = [], False, False, False, False

    def end_part(sep=None):
        nonlocal words, stdin
        flush()
        if words:
            parts.append(Part(words, stdin, sep))
        elif stdin:
            raise Unsure("a here-document without a command", "here-document")
        words, stdin = [], False

    while i < n:
        c = text[i]
        if c in " \t":
            flush()
            i += 1
        elif c in "\n;":
            if text.startswith(";;", i):
                raise Unsure(";;")
            end_part(c)
            i += 1
        elif c in "&|":
            if text.startswith("|&", i) or text.startswith("&>", i):
                raise Unsure(text[i:i + 2], "redirect")
            op = text[i:i + 2] if text[i:i + 2] in ("&&", "||") else c
            end_part(op)
            i += len(op)
        elif c in "<>":
            fd = "".join(buf) if started and not quoted and "".join(buf) in ("1", "2") else None
            if started and fd is None:
                raise Unsure("a redirection glued to a word", "redirect")
            buf, started = [], False
            if text.startswith("2>&1", i - 1) and fd == "2" and text.startswith(">&1", i) and (i + 3 >= n or text[i + 3] in BOUNDARY):
                i += 3
                continue
            if c == "<" and fd is None and (m := STDIN_HEREDOC.match(text, i)):
                stdin = True
                flush()
                i = m.end()
                continue
            if c == ">" and not text.startswith(">>", i) and not text.startswith(">&", i) and not text.startswith(">|", i):
                m = re.compile(r">[ \t]*/dev/null(?=[ \t\n;&|]|$)").match(text, i)
                if m:
                    i = m.end()
                    continue
            raise Unsure("a redirection other than 2>&1 and >/dev/null", "redirect")
        elif c == "'":
            j = text.find("'", i + 1)
            if j < 0:
                raise Unsure("an unclosed quote")
            buf.append(text[i + 1:j])
            started = quoted = True
            i = j + 1
        elif c == '"':
            m = DQ_HEREDOC.match(text, i) if not started else None
            if m and m.group(1) not in m.group(2).split("\n") and (m.end() >= n or text[m.end()] in BOUNDARY):
                buf.append("MESSAGE")
                started = quoted = heredoc = True
                i = m.end()
                continue
            started = quoted = True
            j = i + 1
            while True:
                if j >= n:
                    raise Unsure("an unclosed quote")
                ch = text[j]
                if ch == '"':
                    break
                if ch in "$`":
                    raise Unsure("$ or a backtick")
                if ch == "\\" and j + 1 < n and text[j + 1] in '"\\\n':
                    if text[j + 1] != "\n":
                        buf.append(text[j + 1])
                    j += 2
                    continue
                buf.append(ch)
                j += 1
            i = j + 1
        elif c == "\\":
            if i + 1 >= n:
                raise Unsure("a trailing backslash")
            if text[i + 1] != "\n":
                buf.append(text[i + 1])
                started = quoted = True
            i += 2
        elif c in "$`(){}":
            raise Unsure("$, a backtick, a subshell or braces")
        elif c == "#" and not started:
            while i < n and text[i] != "\n":
                i += 1
        elif c == "~" and not started:
            if i + 1 < n and text[i + 1] not in "/" + BOUNDARY:
                raise Unsure("~user")
            buf.append(home)
            started = True
            i += 1
        else:
            if c in "*?[":
                globbed = True
            buf.append(c)
            started = True
            i += 1
    end_part()
    return parts


# ---------------------------------------------------------------- the rules for one command

READ_ONLY = {"ls", "cat", "head", "tail", "grep", "wc", "sort", "find", "echo", "test", "pwd", "diff"}
FIND_WRITES = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
SORT_FLAGS = set("bdfghiMnRrsuVz")
SORT_LONG = {"--numeric-sort", "--reverse", "--unique", "--ignore-case", "--human-numeric-sort", "--version-sort", "--stable",
             "--ignore-leading-blanks", "--general-numeric-sort", "--month-sort", "--dictionary-order", "--random-sort", "--zero-terminated"}
GIT_READ = {"status", "diff", "log", "show", "rev-parse", "ls-files"}
GIT_READ_ANYWHERE = GIT_READ | {"fetch", "branch", "worktree", "push", "clean", "reset"}   # the last three are refused with their reasons
GIT_DANGEROUS = ("output", "output-directory", "upload-pack", "receive-pack", "exec", "exec-path", "ext-diff", "open-files-in-pager",
                 "git-dir", "work-tree", "namespace", "force", "force-with-lease", "force-if-includes", "no-verify", "config-env")
GIT_SHORT_FORCE = {"add", "checkout", "switch", "branch", "fetch", "worktree", "stash", "restore"}
TEST_FLAGS = {"-q", "-qq", "-v", "-vv", "-x", "-s", "-l", "--lf", "--ff", "--sw", "--no-header", "--exitfirst", "--last-failed",
              "--failed-first", "-ra", "-rA", "--color=no", "--color=yes"}
TEST_VALUED = {"-k", "-m", "--tb", "--maxfail", "--durations"}


def is_python(word):
    """A real Python: `python`, `python3`, `python3.N` or `py` found on the PATH (a bare name, never a path to some file), or the very
    interpreter running saani."""
    if re.fullmatch(r"python(3(\.\d+)?)?|py", word):
        return True
    return bool(sys.executable) and ("/" in word or "\\" in word) and not network(word) and norm(word) == norm(sys.executable)


def saani_start(words, cwd, temp=None):
    """How many words call the plugin's own saani (`saani`, its bin/saani, or `python -I <plugin>/saani.py`), or 0."""
    if not words:
        return 0
    if words[0] == "saani":
        return 1
    launchers = {norm(os.path.join(PLUGIN_ROOT, "bin", n)) for n in ("saani", "saani.cmd")}
    if resolve(words[0], cwd, temp) in launchers:
        return 1
    if is_python(words[0]) and len(words) >= 3 and words[1] == "-I" and resolve(words[2], cwd, temp) == norm(os.path.join(PLUGIN_ROOT,
                                                                                                                     "saani.py")):
        return 3
    return 0


def test_extras(words, ctx):
    """The words after one of the project's test commands ([tests] landing/full/check, `{python}` being any Python), or None."""
    for test in ctx.tests:
        if len(words) >= len(test) and all(is_python(w) if t == "{python}" else w == t for w, t in zip(words, test)):
            return words[len(test):]
    return None


def test_command(words, ctx, cwd, who):
    extras = test_extras(words, ctx)
    if extras is None:
        return deny("not a test command", "not one of the project's test commands ([tests] in saani.toml)", who)
    k = 0
    while k < len(extras):
        w = extras[k]
        if w.startswith("@"):
            return deny("test option", "a test argument read from a file (@file)", who)
        if w in TEST_VALUED:
            k += 2
            continue
        if not w.startswith("-"):
            target = ctx.path(w.split("::", 1)[0], cwd)
            if not ctx.writable(target):
                return deny("test option", "a test path outside the run's places (its conftest.py would run)", who,
                            how="test paths inside the worktree")
            k += 1
            continue
        if w in TEST_FLAGS or w.split("=", 1)[0] in TEST_VALUED:
            k += 1
            continue
        # -p loads a plugin (a module: code from anywhere); only turning pytest's cache off, which loads nothing, is allowed.
        if w == "-pno:cacheprovider" or (w == "-p" and extras[k + 1:k + 2] == ["no:cacheprovider"]):
            k += 1 if w != "-p" else 2
            continue
        return deny("test option", f"the test option {w[:30]} (options like --basetemp, -p, --rootdir, -c and -o change where tests write "
                    "or what they load)", who, how="run the test command as saani.toml has it, with -q, -x, -k, a test path")
    if scan(ctx, extras, cwd):
        return deny("secret", "a test command naming a secret file", who, how=SECRETS_HOW)
    return None


def pieces(word):
    """The pieces of a word around :, = and @ (HEAD:path, --opt=path, user@host:path), a drive's colon kept with its path (C:/x)."""
    out, cur = [], ""
    for i, ch in enumerate(word):
        drive = ch == ":" and len(cur) == 1 and cur.isalpha() and word[i + 1:i + 2] in ("/", "\\")
        if ch in "=@" or (ch == ":" and not drive):
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return out + [cur]


def secret_word(ctx, word, cwd):
    """True when a word of a command names a secret: the word and its pieces around :, = and @ (an unquoted glob never gets here:
    command() refuses it). A network path is refused (by ctx.path) before any lookup; the //host/... piece of a URL (https://...) is
    judged by its name only, never looked up. An existing file the owner listed in [auto] not_secret (#189) is held only by the other
    rules, so a listed file a run edits can be staged, committed and tested."""
    url = re.match(r"[A-Za-z][A-Za-z0-9+.-]+://", word)
    for piece in {word, *pieces(word)}:
        if url and network(piece) and not network(word):
            if secret_name(piece, strict=False):
                return True
        elif piece:
            full = ctx.path(piece, cwd)
            if secret_name(piece, full, strict=False, session=ctx.session, listed=os.path.isfile(full) and ctx.listed(full)):
                return True
    return False


def scan(ctx, words, cwd, skip=()):
    """The first word naming a secret, or None (`skip`: indexes of words that are text, not paths)."""
    for k, w in enumerate(words):
        ctx.in_time()
        if k not in skip and secret_word(ctx, w, cwd):
            return w
    return None


def command(part, ctx, cwd):
    """(verdict or None for allowed, the folder after it) for one simple command."""
    words = part.words
    cmd, args = words[0], words[1:]
    # Bash expands an unquoted *, ? or [ after the guard has looked, into any number of words (options and -- included, from files the
    # run wrote): no such word passes, in any position. A quoted one stays text for bash and is judged as text.
    if any(w.glob for w in words):
        return deny("glob", "an unquoted glob", cmd, how="list files with the Glob tool, read with Read or Grep, or quote a git pathspec "
                    "after --: git diff -- 'src/*.py'"), cwd
    if part.stdin and not (cmd == "git" and args[:1] == ["commit"]):
        return deny("here-document", "a here-document other than git commit -F -", cmd), cwd
    if any(w.heredoc for w in words) and cmd not in ("git", "gh"):
        return deny("here-document", "a $(cat <<'EOF' ...) other than a commit message or a gh body or title", cmd), cwd
    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", cmd):
        return deny("environment assignment", "an environment assignment", cmd, how="run the command without it"), cwd
    if cmd == "sudo":
        return deny("sudo", "sudo", cmd), cwd
    if cmd == "cd":
        if len(args) != 1 or args[0].startswith("-"):
            return deny("cd outside the worktrees", "cd needs one plain folder", cmd), cwd
        target = ctx.path(args[0], cwd)
        if not ctx.cd_ok(target):
            return deny("cd outside the worktrees", "cd outside a worktree and the run's folder", cmd,
                        how="work in the run's folder or an issue's worktree"), cwd
        return None, target
    start = saani_start(words, cwd, ctx.temp)
    if start:
        return saani_command(words[start:], ctx, cwd), cwd
    if test_extras(words, ctx) is not None:
        return test_command(words, ctx, cwd, cmd), cwd
    if is_python(cmd):
        return deny("python", "Python runs only the plugin's saani.py and the project's test commands", cmd), cwd
    if cmd in READ_ONLY:
        return read_only(cmd, args, ctx, cwd), cwd
    if cmd == "git":
        return git_command(part, ctx, cwd), cwd
    if cmd == "gh":
        return gh_command(args, ctx, cwd), cwd
    if cmd in ("curl", "wget"):
        return deny("web", f"{cmd} in an auto run", cmd, how="use WebFetch to read a page"), cwd
    if cmd == "rm":
        return rm_command(args, ctx, cwd), cwd
    return deny("not on the list", f"the command {safe_word(cmd) or '?'!r} is not on the guard's list", cmd), cwd


# The saani subcommands an auto run may use, each with its options (True: takes a value) and its positionals (patterns, in order). An
# option off the list, an abbreviation included, is refused; no allowed option runs a command or writes a chosen path.
SAANI_SPEC = {
    ("start",): ({"--slug": True, "--no-assign": False, "--no-comment": False}, [r"\d+"]),
    ("land",): ({"--keep": False, "--wait": True, "--dry-run": False, "--worktree": True, "--no-comment": False}, []),
    ("status",): ({"--stats": False}, []),
    ("comment",): ({"--text": True, "--body-file": True, "--field": True, "--dry-run": False, "--worktree": True}, [r"\d+", r"[a-z-]+"]),
    ("review", "diff"): ({"--worktree": True}, [r"\d+"]),          # read-only; no --base: a ref given to git is not checked here
    ("doctor",): ({"--fix": False, "--dry-run": False, "--json": False, "--why": False}, []),   # the run's step 0b; no issue numbers
    ("kpis",): ({"--since": True, "--until": True, "--baseline": False, "--ref": True, "--json": False}, []),
    ("ui",): ({"--port": True, "--open": False, "--json": False}, []),
    ("progress", "show"): ({}, [r".+"]),
    ("progress", "watch"): ({"--every": True}, [r".+"]),
    ("auto", "pick"): ({"--json": False, "--limit": True, "--only": "+", "--wait": True}, []),
    ("auto", "wait"): ({"--minutes": True}, []),
    ("auto", "status"): ({"--check": False}, []),
    ("auto", "report"): ({"--pr": True, "--post": False, "--reason": True}, []),
    ("auto", "end"): ({"--json": False}, []),
    ("ci", "status"): ({}, []),
    ("ci", "pr"): ({"--dry-run": False, "--pc": False}, []),
}
SAANI_TEXT = {"--slug", "--text", "--field", "--reason"}

# saani sentinel (saani/sentinel.py) in an auto run: exactly `saani sentinel --list`, `saani sentinel <name>` or `saani sentinel <name>
# --dry-run` (either order), the name one of [sentinel] scripts, copied in when the run started (saani.toml is protected: the run cannot
# add a name or change the key). The command owns every ssh detail; ssh, scp, sftp and every other way to a host stay off the list.
SENTINEL_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")              # the same as saani/config.py's
SENTINEL_BANNED = ("secret", "token", "credential")
SENTINEL_HOW = ("saani sentinel --list shows the names; run saani sentinel <name> (or <name> --dry-run) as a command of its own, not in a "
                "pipe or the background")


def sentinel_command(rest, ctx, cwd):
    if list(rest) == ["--list"]:
        return None
    names = [w for w in rest if w != "--dry-run"]
    words = [w for w in names if not w.startswith("-")]
    # A name is never a file, so "secret", "token" and "credential" in it read as a secret path whatever the folder holds.
    if any(b in w.lower() for w in words for b in SENTINEL_BANNED) or scan(ctx, words, cwd):
        return deny("secret", "saani sentinel naming a secret file", "saani", how=SECRETS_HOW)
    if "--list" in rest:
        return deny("sentinel", "saani sentinel --list with a name or another option", "saani", how=SENTINEL_HOW)
    if len(rest) - len(names) > 1 or any(w.startswith("-") for w in names):
        return deny("sentinel", "an option of saani sentinel other than --dry-run and --list (no abbreviation)", "saani", how=SENTINEL_HOW)
    if len(names) != 1:
        return deny("sentinel", "saani sentinel needs exactly one name", "saani", how=SENTINEL_HOW)
    if not SENTINEL_NAME.fullmatch(names[0]) or names[0] not in ctx.sentinel:
        return deny("sentinel", "saani sentinel with a name that is not in [sentinel] scripts of saani.toml (as the run started)", "saani",
                    how=SENTINEL_HOW)
    return None


def sentinel_part(part, ctx, cwd):
    """True when the simple command `part` is saani sentinel."""
    start = saani_start(part.words, cwd, ctx.temp)
    return bool(start) and part.words[start:start + 1] == ["sentinel"]


def checkout_top(ctx, p):
    """The top folder of the checkout `p` is in, as far as the run's places tell: the run's folder, or the worktree (the first folder
    below the worktrees folder). Elsewhere `p` itself, which the test command's own path rules then judge."""
    if inside(p, ctx.folder):
        return ctx.folder
    if ctx.wt_dir and inside(p, ctx.wt_dir) and p != ctx.wt_dir:
        return os.path.join(ctx.wt_dir, os.path.relpath(p, ctx.wt_dir).split(os.sep)[0])
    return p


def saani_command(args, ctx, cwd):
    sub = args[0] if args else ""
    sub = "ui" if sub in ("map", "board") else sub
    if sub == "test":
        # saani test [--kind K] [--worktree P] [--] <command>: it runs in the top folder of a checkout, so the test command's paths are
        # checked from there: the named worktree (exactly a worktree's top folder or the run's folder), else the top of the
        # worktree the current folder is in (a `cd` into a subfolder must not shift the check).
        rest, opts = list(args[1:]), []
        if "--" in rest:
            opts, rest = rest[:rest.index("--")], rest[rest.index("--") + 1:]
        else:
            while rest and (rest[0].startswith("--kind") or rest[0].startswith("--worktree") or rest[0] == "--fresh"):
                n = 1 if "=" in rest[0] or rest[0] == "--fresh" else 2
                opts, rest = opts + rest[:n], rest[n:]
        where, k = checkout_top(ctx, ctx.path(".", cwd)), 0
        while k < len(opts):
            w = opts[k]
            name, eq, value = w.partition("=")
            if w == "--fresh":                                  # run it again whatever a stored result says
                k += 1
                continue
            if name not in ("--kind", "--worktree"):
                return deny("saani command", "saani test with an option other than --kind, --worktree and --fresh", "saani")
            if not eq:
                if k + 1 >= len(opts):
                    return deny("saani command", f"saani test {name} without a value", "saani")
                k += 1
                value = opts[k]
            if name == "--kind" and value not in ("landing", "full", "tier1"):
                return deny("saani command", "saani test with an option other than --kind and --worktree", "saani")
            if name == "--worktree":
                # Exactly a worktree's top folder or the run's folder: saani test runs in the checkout's top folder, so the test paths
                # are checked from the folder they run in (a folder deeper down would let `../..` reach out of the run).
                where = ctx.path(value, cwd)
                top = where == ctx.folder or (ctx.wt_dir is not None and os.path.dirname(where) == ctx.wt_dir)
                if not top or not ctx.cd_ok(where):
                    return deny("cd outside the worktrees", "saani test --worktree that is not a worktree's top folder or the run's folder",
                                "saani")
            k += 1
        return test_command(rest, ctx, where, "saani")
    if sub == "sentinel":
        return sentinel_command(args[1:], ctx, cwd)
    if sub == "auto" and args[1:2] in (["on"], ["off"]):
        return deny("saani auto switch", f"saani auto {args[1]} inside an auto run (a run never re-arms or ends itself)", "saani",
                    how="report and stop; the owner ends the run from a terminal: saani auto off --run <id>")
    key = (sub, args[1]) if (sub, args[1] if len(args) > 1 else "") in SAANI_SPEC else (sub,)
    if key not in SAANI_SPEC:
        return deny("saani command", f"saani {' '.join(safe_word(a) for a in args[:2])}".strip() + " in an auto run (merge, prune, deploy, "
                    "projects, progress run, the other ci and review commands... are the owner's)", "saani", how="the owner runs it")
    options, patterns = SAANI_SPEC[key]
    rest, positional, paths, k = list(args[len(key):]), [], [], 0
    while k < len(rest):
        w = rest[k]
        name, eq, value = w.partition("=")
        if w.startswith("-"):
            if name not in options:
                return deny("saani command", f"the option {safe_word(name) or '?'} of saani {' '.join(key)}", "saani")
            takes = options[name]
            if takes == "+":
                k += 1
                while k < len(rest) and re.fullmatch(r"\d+", rest[k]):
                    k += 1
                continue
            if takes and not eq:
                if k + 1 >= len(rest):
                    return deny("saani command", f"saani {' '.join(key)} {name} without a value", "saani")
                k += 1
                value = rest[k]
            elif not takes and eq:
                return deny("saani command", f"saani {' '.join(key)} {name}= takes no value", "saani")
            if takes and name not in SAANI_TEXT:
                paths.append(Word(value))
            if name == "--worktree" and not ctx.cd_ok(ctx.path(value, cwd)):
                return deny("cd outside the worktrees", f"saani {' '.join(key)} --worktree outside a worktree", "saani")
        else:
            positional.append(w)
            paths.append(w)
        k += 1
    if len(positional) != len(patterns) or not all(re.fullmatch(pat, w) for pat, w in zip(patterns, positional)):
        return deny("saani command", f"saani {' '.join(key)} with other arguments", "saani")
    if scan(ctx, paths, cwd):
        return deny("secret", f"saani {' '.join(key)} naming a secret file", "saani", how=SECRETS_HOW)
    return None


def read_only(cmd, args, ctx, cwd):
    skip = set()
    if cmd == "echo":
        skip = set(range(len(args)))
    elif cmd == "find":
        if any(a in FIND_WRITES for a in args):
            return deny("find writes", "find with -delete or -exec", cmd, how="list with find, then act with an allowed command")
    elif cmd == "sort":
        k = 0
        while k < len(args):
            a = args[k]
            if a in ("-k", "-t"):
                k += 2
                continue
            if not a.startswith("-") or a in SORT_LONG or a.startswith(("--key=", "--field-separator=")) or (
                    re.fullmatch(r"-[a-zA-Z]+", a) and set(a[1:]) <= SORT_FLAGS):
                k += 1
                continue
            return deny("sort option", f"the sort option {a[:30]}", cmd)
    elif cmd in ("grep", "diff"):
        verdict, skip = grep_diff_options(cmd, args)
        if verdict:
            return verdict
        if cmd == "diff" and any(not a.startswith("-") and os.path.isdir(ctx.path(a, cwd)) for a in args):
            return deny("recursive read", "diff of a folder reads every file in it", cmd, how="diff two named files")
    if scan(ctx, args, cwd, skip):
        return deny("secret", f"{cmd} of a secret file", cmd, how=SECRETS_HOW)
    return None


GREP_FLAGS = set("nilcEFwvqHho")
DIFF_FLAGS = set("uq")
RECURSIVE_LONG = ("recursive", "dereference-recursive", "directories")


def grep_diff_options(cmd, args):
    """(verdict or None, indexes of pattern words) for grep's and diff's options, an allowlist: grep -n -i -l -c -E -F -w -v -q -H -h -o,
    --color=never, -e PATTERN, -A/-B/-C N; diff -u -q --brief. Recursion in any spelling is refused with its own reason."""
    flags = GREP_FLAGS if cmd == "grep" else DIFF_FLAGS
    recursive = deny("recursive read", f"{cmd} -r reads every file of a folder, secrets included", cmd,
                     how="use the Grep tool, or name the files")
    text, k, ended, has_e = set(), 0, False, False
    while k < len(args):
        a = args[k]
        if ended or a == "-" or not a.startswith("-"):
            k += 1
            continue
        if a == "--":
            ended = True
        elif a.startswith("--"):
            name = a[2:].split("=", 1)[0]
            if name and any(x.startswith(name) for x in RECURSIVE_LONG):
                return recursive, set()
            if not (a == "--color=never" and cmd == "grep") and not (a == "--brief" and cmd == "diff"):
                return deny(f"{cmd} option", f"the {cmd} option {a[:30]}", cmd), set()
        else:
            j = 1
            while j < len(a):
                ch = a[j]
                if ch in "rRd":
                    return recursive, set()
                if cmd == "grep" and ch in "eABC":
                    value = a[j + 1:]
                    if not value:
                        k += 1
                        if k >= len(args):
                            return deny(f"{cmd} option", f"{cmd} -{ch} without a value", cmd), set()
                        value = args[k]
                        if ch == "e":
                            text.add(k)
                    elif ch == "e":
                        text.add(k)
                    if ch == "e":
                        has_e = True
                    elif not value.isdigit():
                        return deny(f"{cmd} option", f"{cmd} -{ch} with a value that is not a number", cmd), set()
                    break
                if ch not in flags:
                    return deny(f"{cmd} option", f"the {cmd} option -{ch}", cmd), set()
                j += 1
        k += 1
    if cmd == "grep" and not has_e:
        ended, first = False, None
        for i, a in enumerate(args):
            if i in text:
                continue
            if not ended and a == "--":
                ended = True
            elif ended or not a.startswith("-") or a == "-":
                if args[i - 1:i] and re.fullmatch(r"-[a-zA-Z]*[ABC]", args[i - 1]) and not ended:
                    continue                                     # the N of -A N
                first = i
                break
        if first is not None:
            text.add(first)
    return None, text


def git_command(part, ctx, cwd):
    args, gcwd = list(part.words[1:]), cwd
    while args and args[0].startswith("-"):
        if args[0] == "-C" and len(args) > 1:
            gcwd = ctx.path(args[1], gcwd)               # git reads a relative -C from the previous -C
            if not (ctx.cd_ok(gcwd) or ctx.clone_of(gcwd)):
                return deny("cd outside the worktrees", "git -C outside a worktree, the run's folder and the reference clones", "git")
            args = args[2:]
        elif args[0] == "--no-pager":
            args = args[1:]
        else:
            return deny("git option", f"the git option {args[0][:30]} before the command", "git")
    if not args:
        return deny("not on the list", "git without a command", "git")
    sub, rest = args[0], args[1:]
    text = set()
    if sub in ("commit", "stash"):
        for k, w in enumerate(rest):
            if w == "--message" or re.fullmatch(r"-[a-zA-Z]*m", w):
                text.add(k + 1)
            elif w.startswith("--message=") or glued_message(w):
                text.add(k)
    if any(w.heredoc for k, w in enumerate(rest) if k not in text) or (sub != "commit" and any(w.heredoc for w in rest)):
        return deny("here-document", "a $(cat <<'EOF' ...) other than the value of git commit -m", "git")
    words = [w for k, w in enumerate(rest) if k not in text]
    clone = ctx.clone_of(gcwd)
    if clone and sub not in CLONE_GIT:
        return deny("git in a reference clone", f"git {safe_word(sub) or '?'} in a reference clone (it is read only: "
                    f"{', '.join(sorted(CLONE_GIT))}; never a checkout or any change to its files)", "git",
                    how="read the code at a tag: git -C <clone> show <tag>:<path>, git -C <clone> diff <tag> <tag>")
    if sub == "push":
        return deny("git push", "git push (only saani land pushes, as its own process)", "git", how="land with saani land")
    if sub == "reset" and "--hard" in words:
        return deny("git reset --hard", "git reset --hard", "git", how="git restore <path>")
    if sub == "clean":
        return deny("git clean", "git clean", "git", how="remove the files one by one with rm inside the worktree")
    if sub == "branch" and ("-D" in words or (("--delete" in words or "-d" in words) and ("--force" in words or "-f" in words))):
        return deny("git branch -D", "git branch -D", "git", how="saani prune deletes merged branches")
    if sub == "worktree" and words[:1] == ["remove"]:
        return deny("git worktree remove", "git worktree remove", "git", how="saani prune removes finished worktrees")
    for w in words:
        name = w[2:].split("=", 1)[0] if w.startswith("--") else ""
        if name and (name.startswith("force") or any(d.startswith(name) for d in GIT_DANGEROUS)):   # git takes abbreviations: --out
            if name.startswith("f"):
                return deny("force flag", "a force flag", "git")
            if name.startswith("no-v"):
                return deny("no-verify", f"git {sub} --no-verify skips the commit-msg hook", "git")
            return deny("git option", f"the git option --{name[:30]} (it runs a program, writes a file or moves the repository)", "git")
        if w == "-f" or (sub in GIT_SHORT_FORCE and flag_cluster(w, "f")):
            return deny("force flag", "a force flag", "git")
    verdict = owner_stash(sub, words)
    if verdict:
        return verdict
    if clone:
        verdict = clone_sub(sub, words, ctx, gcwd, clone, part)
    else:
        if sub not in GIT_READ_ANYWHERE and not ctx.cd_ok(gcwd):
            return deny("git write outside the worktrees", f"git {sub} outside a worktree and the run's folder (never in the main "
                        "checkout)", "git", how="cd <worktree> && git ...")
        verdict = commit_takes_paths(rest) if sub == "commit" else None
        verdict = verdict or git_sub(sub, words, ctx, gcwd, part)
    if verdict:
        return verdict
    # A :/<text> search runs over every ref (the owner's stash included): refused anywhere in a word, but a drive's C:/ (from ~ too).
    # Before the revision allowlist, so a search is logged as one (`every ref`) wherever it is, --ancestry-path=:/x and --with-tree too.
    if any(re.search(r"(?<![A-Za-z]):/|(?<=[A-Za-z]{2}):/", w) for w in words):
        return deny("every ref", f"git {sub} with :/ (a search over every ref, the owner's stash included)", "git",
                    how="name HEAD, origin/<branch> or a worker branch")
    verdict = revisions(sub, words, ctx, gcwd, clone_rev if clone else allowed_rev)
    if verdict:
        return verdict
    if scan(ctx, rest, gcwd, text):
        return deny("secret", f"git {sub} of a secret file", "git", how=SECRETS_HOW)
    return None


# The owner's stash: refs/stash is shared by every worktree (its ^3 holds untracked files). Named as a revision (stash, refs/stash,
# stash@{n}, stash^3, a..stash, ^stash, any case: refs are files on Windows), found by a :/message search over every ref, or listed by
# an option that walks every ref or the reflogs.
STASH_REV = re.compile(r"(?:^|\.\.|\^)(?:refs[\\/]+)?stash(?:$|[@^~:{]|\.\.)", re.I)
TEXT_OPTIONS = ("grep", "author", "committer", "format", "pretty", "message", "since", "until", "after", "before", "date", "trailer")
VALUE_LETTERS = set("SGLOnMCBUlI")      # a short option of log/diff that takes the rest of the word as its value (-Sdebug, -Gx, -n5)
EVERY_REF = ("all", "glob", "reflog", "walk-reflogs", "stdin", "bisect", "alternate-refs", "indexed-objects", "disambiguate")
REF_PATTERNS = ("branches", "remotes", "tags")


def owner_stash(sub, words):
    """A refusal when a git command would read the owner's stash: a stash revision anywhere, a :/ search, and in the commands that walk
    revisions (log, show, rev-parse, diff) --all, -g, --walk-reflogs, --reflog, --glob, --stdin..., --branches, --remotes, --tags (with or without a pattern)
    (and their abbreviations). A stash revision is logged as `git stash`; a search or a walk over every ref as `every ref`."""
    how = "name the revisions (HEAD, origin/<branch>, a worker branch)"

    def walk(what):
        return deny("every ref", f"git {sub} with {what[:40]} (it walks every ref or the reflogs, the owner's stash and unpushed branches "
                    "included)", "git", how=how)
    for w in words:
        name, eq, value = w[2:].partition("=") if w.startswith("--") else ("", "", "")
        text = bool(eq and name) and any(x.startswith(name) for x in TEXT_OPTIONS)     # --grep=stash: a pattern, not a revision
        if STASH_REV.search(value if eq else w) and not text:
            return deny("git stash", f"git {sub} reading the owner's stash (refs/stash is shared by every worktree)", "git", how=how)
        if sub not in ("log", "show", "rev-parse", "diff", "commit"):     # (restore/checkout: sources are HEAD or origin/<integration>)
            continue
        if re.search(r"(?:^|\.\.|\^):/", w):
            return walk("a :/ search")
        if sub == "commit":
            continue
        if name and (any(x.startswith(name) for x in EVERY_REF) or any(x.startswith(name) for x in REF_PATTERNS)):
            return walk(f"--{name}")
        if re.match(r"-[a-zA-Z]", w):                   # -g alone or in a cluster of flags; never inside a value (-Sdebug, -Gregister)
            for ch in w[1:]:
                if ch == "g":
                    return walk("-g")
                if ch in VALUE_LETTERS or not ch.isalpha():
                    break
    return None


# Revisions, an allowlist: every git command the guard allows that takes a revision (as a word or as an option's value) takes only these.
REV_SUBS = ("diff", "log", "show", "rev-parse", "ls-files", "branch", "commit")
REV_TEXT_VALUED = {"-n", "--max-count", "--skip", "--since", "--after", "--until", "--before", "--author", "--committer", "--grep", "-S",
                   "-G", "-O", "-L"}                    # options git reads with their value as the next word, a value that is no revision
BRANCH_REV = {"--merged", "--no-merged", "--contains", "--no-contains", "--points-at"}
COMMIT_REV = ("reuse-message", "reedit-message", "fixup", "squash")


def allowed_rev(w, ctx, write=False):
    """True for a revision a run may name: HEAD (HEAD~, HEAD~n, HEAD^n), origin/<integration>, origin/<production> (reading only), a
    worker branch and origin/<worker branch>, and a range (a..b, a...b, a side empty) of those. Never a commit id, a tag, FETCH_HEAD, a
    reflog (@{n}) or anything else."""
    for sep in ("...", ".."):
        if sep in w:
            a, _, b = w.partition(sep)
            return bool(a or b) and all(not x or (".." not in x and allowed_rev(x, ctx, write)) for x in (a, b))
    m = re.fullmatch(r"([^~^]*)((?:[~^]\d*)*)", w)       # linear: the name, then its ~n/^n suffix (a backtracking re.sub was quadratic)
    if not m:
        return False
    base = m.group(1)
    if base == "HEAD" or base == f"origin/{ctx.integration}" or (not write and base == f"origin/{ctx.production}"):
        return True
    return bool(ctx.worker_branch.match(base.removeprefix("origin/")))


def glued_message(w):
    """True for -<flags>m<message> (the message glued to -m, no newline in it), read linearly: what re.fullmatch(r"-[a-zA-Z]*m.+") meant,
    without its quadratic backtracking on a long word ending in a newline."""
    m = w.find("m")
    return (w[:1] == "-" and m > 0 and w[1:m].isascii() and (w[1:m].isalpha() or m == 1) and len(w) > m + 1
            and "\n" not in w[m + 1:])


def takes_text(sub, w):
    """True when git `sub` reads the next word as the value of option `w`, a value that is no revision: the log/diff options of
    REV_TEXT_VALUED in diff, log and show; only -n in rev-parse (which takes no --author and resolves the next word itself)."""
    return w in REV_TEXT_VALUED if sub in ("diff", "log", "show") else (sub == "rev-parse" and w == "-n")


def flag_cluster(w, letter):
    """True for a cluster of short flags (-xyz, ASCII letters only) that holds `letter` (linear, unlike -[a-zA-Z]*x[a-zA-Z]*)."""
    return len(w) > 1 and w[0] == "-" and w[1:].isascii() and w[1:].isalpha() and letter in w[1:]


def revisions(sub, words, ctx, gcwd, ok=allowed_rev):
    """A refusal when a git command names a revision off the allowlist (`ok`: allowed_rev, or clone_rev in a reference clone), as a word
    or as the value of a revision option (--ancestry-path=, branch --merged/--contains/--points-at, commit -C/-c/--fixup/--squash...);
    ls-files --with-tree outright. A word of diff or log that is not an allowed revision must be an existing path (git refuses a word that
    is both)."""
    if sub not in REV_SUBS:
        return None

    def no(what):
        if ok is clone_rev:
            return deny("revision", f"git {sub} with {what[:40]} (in a reference clone: tags, commit ids, branch names, HEAD and ranges of "
                        "these; no reflog @{{n}}, no stash, no :/ search)", "git", how="name a tag or a commit id")
        return deny("revision", f"git {sub} with {what[:40]} (only HEAD, HEAD~n, origin/{ctx.integration}, origin/{ctx.production}, worker "
                    "branches and ranges of these; no commit id)", "git", how="name HEAD, origin/<branch> or a worker branch")
    # git takes the FIRST literal -- (even one that looks like an option's value) as the end of the revisions: with one, every word
    # before it is read as a revision, never as a path, so no path exemption applies there.
    # (rev-parse reads its arguments in order: -n, --default, --prefix take a following -- as their value, so it gets no -- rule.)
    dashdash = words.index("--") if "--" in words and sub != "rev-parse" else None
    k = 0
    while k < len(words):
        w = words[k]
        nxt = words[k + 1] if k + 1 < len(words) else ""
        if dashdash is not None and k >= dashdash:
            pass                                         # paths, judged by the other rules
        elif w.startswith("--"):
            name, eq, value = w[2:].partition("=")
            if sub == "ls-files" and name and "with-tree".startswith(name):
                return no("--with-tree")
            if eq and name and "ancestry-path".startswith(name) and not ok(value, ctx):
                return no(w)
            if sub == "commit" and name and any(x.startswith(name) for x in COMMIT_REV):
                if not allowed_rev(value if eq else nxt, ctx, write=True):
                    return no(w)
                k += 0 if eq else 1
            elif sub == "branch" and w in BRANCH_REV:
                if not allowed_rev(nxt, ctx):
                    return no(w)
                k += 1
            elif sub == "rev-parse" and name in ("default", "prefix"):     # their value is read as a revision: judged as one
                if not ok(value if eq else nxt, ctx):
                    return no(w)
                k += 0 if eq else 1
            elif not eq and takes_text(sub, w):
                k += 1
        elif w.startswith("-") and len(w) > 1:
            if sub == "commit":
                for j, ch in enumerate(w[1:], 1):        # a cluster: flags until one that takes a value (the rest, or the next word)
                    if ch in "Cc":
                        value = w[j + 1:] or nxt
                        if not allowed_rev(value, ctx, write=True):
                            return no(w)
                        k += 0 if w[j + 1:] else 1
                        break
                    if ch in "mFtSu":
                        break
            elif takes_text(sub, w):
                k += 1
        elif sub in ("ls-files", "commit", "branch"):
            pass                                         # paths (ls-files), refused paths (commit), patterns (branch)
        elif sub == "show" and ":" in w:
            if not ok(w.split(":", 1)[0], ctx):
                return no(w)
        elif not ok(w, ctx) and not (sub in ("diff", "log") and dashdash is None and os.path.lexists(ctx.path(w, gcwd))):
            return no(w)
        k += 1
    return None


COMMIT_VALUED = {"-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message", "--fixup", "--squash", "--author",
                 "--date", "-t", "--template", "--cleanup", "--trailer"}
COMMIT_PATHS = ("all", "include", "only", "pathspec-from-file")


def commit_takes_paths(rest):
    """A refusal when git commit would take files itself rather than what `git add` staged: -a/--all, -i/--include, -o/--only,
    --pathspec-from-file (and their abbreviations), any path argument (a word that is not an option or its value, anything after --).
    Read on every word, message values included, so a glued `-amx` is seen as -a."""
    refused = deny("git commit paths", "git commit -a, -i, -o, --pathspec-from-file or a path (it would commit files git add refuses)",
                   "git", how="git add <file> <file>, then git commit -m <message>")
    k = 0
    while k < len(rest):
        w = rest[k]
        if not w.startswith("-") or w in ("-", "--"):
            return refused
        if w.startswith("--"):
            name, eq, _ = w[2:].partition("=")
            if any(x.startswith(name) for x in COMMIT_PATHS):
                return refused
            k += 2 if ("--" + name in COMMIT_VALUED and not eq) else 1
            continue
        for j, ch in enumerate(w[1:], 1):              # a cluster: flags, until an option that takes the rest (or the next word)
            if ch in "aio":
                return refused
            if ch in "mFCctSu":
                k += 1 if (j == len(w) - 1 and ch in "mFCct") else 0
                break
        k += 1
    return None


def git_paths_writable(paths, ctx, gcwd, sub):
    """Pathspecs git writes to or stages: named files only (no glob characters, quoted or not, no :magic, no `.`, `..`, folder or path
    ending in /), inside the run's places, not protected, not secret."""
    if not paths:
        return deny("not on the list", f"git {sub} without a file", "git", how="name each file")
    for p in paths:
        if re.search(r"[*?\[]", p) or p.startswith(":"):
            return deny("pathspec", f"git {sub} with a pathspec pattern (*, ?, [ or :magic)", "git", how="name each file")
        target = ctx.path(p, gcwd)
        if p in (".", "..") or p.endswith(("/", "\\")) or os.path.isdir(target):
            return deny("pathspec", f"git {sub} of a folder (it would take every file in it)", "git", how="name each file")
        if secret_name(p, target, strict=False, listed=os.path.isfile(target) and ctx.listed(target)):
            return deny("secret", f"git {sub} of a secret file", "git", how=SECRETS_HOW)
        if not ctx.writable(target) or protected(target, ctx):
            return deny("write outside the worktrees", f"git {sub} of a path outside the worktree or protected", "git")
    return None


def own_source(rev, ctx):
    """True for a source files may be restored from: HEAD (HEAD~n, HEAD^, HEAD^2...) or origin/<integration>, never any other revision
    (a fetched pull request, a stash, a commit nobody reviewed)."""
    return bool(re.fullmatch(r"HEAD(~\d*|\^\d?)*", rev)) or rev == f"origin/{ctx.integration}"


def rev_path(sub, w):
    """A refusal for <rev>:<path> naming a secret or a path outside the repository (a leading /, a `..`), else None."""
    path = w.split(":", 1)[1]
    parts = [x for x in re.split(r"[\\/]+", path) if x]
    if path.startswith(("/", "\\")) or ".." in parts or (path and secret_name(path, strict=False)):
        return deny("secret", f"git {sub} <rev>:<path> of a secret or of a path outside the repository", "git", how=SECRETS_HOW)
    return None


def show_log(sub, words):
    """git show and git log: no stash, no <rev>:<path> of a secret or outside the repository (show)."""
    for w in words:
        if w.startswith("-"):
            continue
        if re.match(r"(refs/)?stash($|@|\^|~)", w) or "stash@" in w:
            return deny("git stash", f"git {sub} of a stash (it can hold untracked files)", "git")
        if sub == "show" and ":" in w:
            verdict = rev_path(sub, w)
            if verdict:
                return verdict
    return None


# ---------------------------------------------------------------- reference clones ([auto] reference_clones): read only

CLONE_GIT = {"fetch", "log", "show", "diff", "status", "rev-parse", "tag", "ls-tree"}
CLONE_REF = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+/-]*")
LS_TREE_FLAGS = {"-r", "-t", "-d", "-l", "-z", "--long", "--name-only", "--name-status", "--object-only", "--full-name", "--full-tree",
                 "--abbrev"}
TAG_LIST = {"-l", "--list"}


def clone_rev(w, ctx, write=False):
    """True for a revision a run may name in a reference clone: a tag, a commit id, a branch name, HEAD (with ~n/^n), and a range (a..b,
    a...b, a side empty) of those. Never a reflog (@{n}), a :/ search, a <rev>:<path> (judged apart), an option or a stash (the owner's;
    owner_stash refuses it first). Nothing is ever written there (`write` is never asked)."""
    if write:
        return False
    for sep in ("...", ".."):
        if sep in w:
            a, _, b = w.partition(sep)
            return bool(a or b) and all(not x or (".." not in x and clone_rev(x, ctx)) for x in (a, b))
    m = re.fullmatch(r"([^~^]*)((?:[~^]\d*)*)", w)
    if not m:
        return False
    base = m.group(1)
    return (bool(CLONE_REF.fullmatch(base)) and "//" not in base and not base.endswith(("/", ".", ".lock"))
            and not STASH_REV.search(base))


def clone_paths(sub, words, ctx, gcwd, clone):
    """A refusal when a word that names a path (every word after `--`, or an existing path before it) is outside the clone `clone`, links
    and junctions resolved (ctx.path)."""
    after = words.index("--") if "--" in words else len(words)
    for k, w in enumerate(words):
        if k == after or (k < after and (w.startswith("-") or not os.path.lexists(ctx.path(w, gcwd)))):
            continue
        if not inside(ctx.path(w, gcwd), clone):
            return deny("read outside the worktrees", f"git {sub} of a path outside the reference clone", "git")
    return None


def clone_sub(sub, words, ctx, gcwd, clone, part):
    """git in a reference clone (CLONE_GIT): reads only, and `fetch --tags origin`; never a change to its working tree, index or branches.
    The shared rules (options that run a program or write a file, force flags, the owner's stash, every ref, :/ searches, secrets) are
    applied by git_command around it; the revisions are clone_rev's."""
    if part.stdin:
        return deny("here-document", "a here-document in a reference clone", "git")
    if sub == "fetch":
        # refs only: origin's tags (and its branches, as git fetch origin brings them), no other remote, no refspec, no prune, no force
        options = [w for w in words if w.startswith("-")]
        positional = [w for w in words if not w.startswith("-")]
        if positional != ["origin"] or "--tags" not in options or any(w not in ("--tags", "-q", "--quiet") for w in options):
            return deny("not on the list", "git fetch in a reference clone other than git fetch --tags origin (no other remote, no "
                        "refspec, no --prune, no force)", "git", how="git -C <clone> fetch --tags origin")
        return None
    if sub == "tag":
        # a listing only: with -l/--list a word is a pattern; without, a word would create a tag
        listing = any(w in TAG_LIST for w in words)
        for w in words:
            if w in TAG_LIST or w.startswith(("--sort=", "--format=")) or re.fullmatch(r"-n\d*", w):
                continue
            if listing and not w.startswith("-"):
                continue
            return deny("not on the list", "git tag in a reference clone other than a listing (-l/--list [<pattern>], --sort=, "
                        "--format=, -n)", "git", how="git -C <clone> tag -l 'v1.*'")
        return None
    if sub == "ls-tree":
        positional = []
        for w in words:
            if w.startswith("-"):
                if w not in LS_TREE_FLAGS and not re.fullmatch(r"--abbrev=\d+", w) and w != "--":
                    return deny("not on the list", f"the git ls-tree option {w[:30]}", "git")
                continue
            positional.append(w)
        if not positional:
            return deny("not on the list", "git ls-tree without a tree (a tag or a commit id)", "git")
        tree = positional[0]
        if ":" in tree:
            verdict = rev_path(sub, tree)
            if verdict:
                return verdict
        if not clone_rev(tree.split(":", 1)[0], ctx):
            return deny("revision", f"git ls-tree of {tree[:40]} (in a reference clone: a tag, a commit id, a branch name or HEAD)",
                        "git", how="name a tag or a commit id")
        for p in positional[1:]:
            parts = [x for x in re.split(r"[\\/]+", p) if x]
            if p.startswith(("/", "\\")) or ".." in parts or re.match(r"^[A-Za-z]:", p):
                return deny("read outside the worktrees", "git ls-tree of a path outside the reference clone", "git")
        return None
    if sub == "diff" and any(w.startswith("--no-i") for w in words):
        return deny("git option", "git diff --no-index reads files outside the repository", "git")
    if sub in ("show", "log"):
        verdict = show_log(sub, words)
        if verdict:
            return verdict
    if sub in ("diff", "log", "status"):
        return clone_paths(sub, words, ctx, gcwd, clone)
    return None                                          # rev-parse, show: their revisions are judged by clone_rev


def git_sub(sub, words, ctx, gcwd, part):
    no = deny("not on the list", f"git {sub} {' '.join(words[:1])[:30]}".strip() + " is not on the guard's list", "git")
    if part.stdin and sub != "commit":
        return deny("here-document", "a here-document other than git commit -F -", "git")
    if sub == "diff":
        if any(w.startswith("--no-i") for w in words):
            return deny("git option", "git diff --no-index reads files outside the repository", "git")
        after = words.index("--") if "--" in words else len(words)
        for k, w in enumerate(words):
            if k == after or (k < after and (w.startswith("-") or not os.path.exists(ctx.path(w, gcwd)))):
                continue
            if not ctx.writable(ctx.path(w, gcwd)):
                return deny("read outside the worktrees", "git diff of a path outside the run's places", "git")
        return None
    if sub == "show" or sub == "log":
        return show_log(sub, words)
    if sub in GIT_READ:
        return None
    if sub == "add":
        paths, ended = [], False
        for w in words:
            if ended or not w.startswith("-"):
                paths.append(w)
            elif w == "--":
                ended = True
            elif w not in ("-q", "--quiet", "-v", "--verbose"):
                return deny("not on the list", f"the git add option {w[:30]} (name each file)", "git", how="git add <file> <file>")
        return git_paths_writable(paths, ctx, gcwd, sub)
    if sub == "commit":
        if any(flag_cluster(w, "n") for w in words):
            return deny("no-verify", "git commit -n skips the commit-msg hook", "git")
        if part.stdin and not any(words[k:k + 2] == ["-F", "-"] or w in ("--file=-",) or words[k:k + 2] == ["--file", "-"]
                                  for k, w in enumerate(words)):
            return deny("here-document", "a here-document without git commit -F -", "git")
        return None
    if sub == "restore":
        paths, k, ended = [], 0, False
        while k < len(words):
            w = words[k]
            if ended or not w.startswith("-"):
                paths.append(w)
            elif w == "--":
                ended = True
            elif w in ("-s", "--source") or w.startswith("--source="):
                source = w.partition("=")[2] if "=" in w else (words[k + 1] if k + 1 < len(words) else "")
                k += 0 if "=" in w else 1
                if not own_source(source, ctx):
                    return deny("not on the list", f"git restore from a source other than HEAD or origin/{ctx.integration}", "git")
            elif not (w in ("-S", "--staged", "-W", "--worktree", "-q", "--quiet", "--ours", "--theirs")):
                return deny("not on the list", f"the git restore option {w[:30]}", "git")
            k += 1
        return git_paths_writable(paths, ctx, gcwd, sub)
    if sub == "merge":
        rest = [w for w in words if w not in ("--no-edit", "-q", "--quiet")]
        if rest in ([f"origin/{ctx.integration}"], ["--abort"], ["--continue"]):
            return None
        return deny("not on the list", f"git merge other than origin/{ctx.integration}", "git")
    if sub == "fetch":
        positional = []
        for w in words:
            if w in ("-q", "--quiet", "--prune", "-p", "--tags", "--no-tags"):
                continue
            if w.startswith("-"):
                return deny("not on the list", f"the git fetch option {w[:30]}", "git")
            positional.append(w)
        if positional and positional[0] != "origin":
            return deny("not on the list", "git fetch from a remote other than origin", "git")
        # Only the project's branches by name: never a pull request's ref (pull/7/head, refs/...), FETCH_HEAD, or a : or + refspec, so
        # nothing a stranger pushed can be fetched and then checked out.
        for w in positional[1:]:
            if w not in (ctx.integration, ctx.production) and not ctx.worker_branch.match(w):
                return deny("not on the list", f"git fetch of something other than origin's {ctx.integration}, {ctx.production} or a "
                            "worker branch (no pull/, refs/, FETCH_HEAD, : or + refspec)", "git")
        return None
    if sub in ("switch", "checkout"):
        if "--" in words:
            before, after = words[:words.index("--")], words[words.index("--") + 1:]
            if len(before) <= 1 and not any(w.startswith("-") for w in before):
                if before and not own_source(before[0], ctx):
                    return deny("not on the list", f"git {sub} <ref> -- of a ref other than HEAD or origin/{ctx.integration}", "git")
                return git_paths_writable(after, ctx, gcwd, sub)
            return no
        options = {"-b", "-c", "--create", "-q", "--quiet", "--track", "--no-track", "-t"}
        bad = [w for w in words if w.startswith("-") and w not in options]
        if bad:
            return deny("not on the list", f"git {sub} with {bad[0][:30]}", "git")
        positional = [w for w in words if not w.startswith("-")]
        most = 2 if any(w in ("-b", "-c", "--create") for w in words) else 1     # a start point only for a new branch, never a path
        if not positional or not ctx.worker_branch.match(positional[0]) or len(positional) > most:
            return deny("not a worker branch", f"git {sub} to a branch that is not a worker's (<type>/<n>-<words>)", "git",
                        how="saani start <n> makes the issue's worktree and branch")
        if positional[1:] and positional[1] not in (f"origin/{ctx.integration}", "HEAD"):
            return deny("not on the list", f"git {sub} with a start point other than origin/{ctx.integration} or HEAD (never FETCH_HEAD "
                        "or a fetched pull request)", "git", how=f"git {sub} -c <branch> origin/{ctx.integration}")
        return None
    if sub == "rebase":
        positional = [w for w in words if w not in ("-q", "--quiet")]
        if positional in ([f"origin/{ctx.integration}"], ["--continue"], ["--abort"], ["--skip"]):
            return None
        return deny("not on the list", f"git rebase other than onto origin/{ctx.integration}", "git")
    if sub == "worktree":
        return None if words in (["list"], ["list", "--porcelain"]) else deny(
            "not on the list", "git worktree other than list", "git", how="saani start makes worktrees, saani prune removes them")
    if sub == "branch":
        listing = {"--list", "-l", "--show-current", "-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose"}
        valued = {"--merged", "--no-merged", "--contains", "--no-contains", "--points-at", "--sort"}
        k, pattern_ok = 0, "--list" in words or "-l" in words
        while k < len(words):
            w = words[k]
            if w in valued:
                k += 2
                continue
            if w.startswith(("--format=", "--sort=")) or w in listing or (pattern_ok and not w.startswith("-")):
                k += 1
                continue
            return deny("not on the list", "git branch other than listing", "git", how="saani start makes branches, saani prune deletes them")
        return None
    if sub == "stash":
        # refs/stash is shared by every worktree of the repository: pop, apply and drop would take the owner's stash, and a push puts the
        # run's on top of it (the owner's next pop applies it). Only the list is read.
        if words == ["list"]:
            return None
        return deny("git stash", "git stash other than list (refs/stash is shared with the owner's checkout)", "git",
                    how="commit the work on the worker's branch, or git restore <file>")
    return no


# gh options per command, pflag style: `x/name=` a short and a long option taking a value, `x/name` a flag, `/name=` long only.
GH_COMMON = "R/repo="
GH_OUT = "/json= q/jq= t/template="
GH_FLAGS = {
    ("issue", "view"): "c/comments " + GH_OUT,
    ("issue", "list"): "a/assignee= A/author= l/label= L/limit= s/state= S/search= m/milestone= /mention= /app= " + GH_OUT,
    ("pr", "view"): "c/comments " + GH_OUT,
    ("pr", "list"): "a/assignee= A/author= B/base= H/head= l/label= L/limit= s/state= S/search= d/draft /app= " + GH_OUT,
    ("pr", "checks"): "/watch i/interval= /fail-fast /required " + GH_OUT,
    ("pr", "diff"): "/color= /name-only /patch",
    ("run", "view"): "j/job= /log /log-failed v/verbose /exit-status a/attempt= " + GH_OUT,
    ("run", "list"): "b/branch= c/commit= e/event= L/limit= s/status= u/user= w/workflow= /created= a/all " + GH_OUT,
    ("run", "watch"): "i/interval= /exit-status /compact",
    ("release", "list"): "L/limit= /exclude-drafts /exclude-pre-releases O/order= " + GH_OUT,
    ("release", "view"): GH_OUT,
    ("issue", "comment"): "b/body= F/body-file= /edit-last",
    ("pr", "comment"): "b/body= F/body-file= /edit-last",
    ("issue", "create"): "t/title= b/body= F/body-file= l/label= a/assignee= m/milestone= p/project= T/template=",
    ("issue", "edit"): "/add-label= /remove-label=",
    ("pr", "create"): "B/base= H/head= t/title= b/body= F/body-file= l/label= a/assignee= r/reviewer= m/milestone= p/project= d/draft "
                      "T/template= /dry-run /no-maintainer-edit",
    ("pr", "edit"): "t/title= b/body= F/body-file= B/base= /add-label= /remove-label= /add-reviewer= /remove-reviewer= /add-assignee= "
                    "/remove-assignee= m/milestone= /remove-milestone",
    ("api", ""): "p/preview= q/jq= t/template= i/include /paginate /slurp /silent /verbose /cache=",      # no -H: a header can change the method
}
GH_HEREDOC = {("issue", "comment"), ("pr", "create"), ("pr", "comment")}
GH_DENIED = {"repo": "gh repo", "secret": "gh secret", "auth": "gh auth"}
# The read-only release commands may read any repository (a project's own releases or another's, say an upstream's); every other
# `gh release` subcommand is refused as "gh release".
GH_ANY_REPO = {("release", "list"), ("release", "view")}


def pflags(args, spec):
    """([(long name, value or None, index of a separate value word or None)], [(positional, index)]) of gh's arguments, read the way
    gh's pflag reads them: `-Bdev`, `-B dev`, `-B=dev`, `--base dev`, `--base=dev`, clusters like `-iq.x`. An unknown option raises
    Unsure."""
    short, long = {}, {}
    for item in spec.split():
        s, _, name = item.partition("/")
        takes = name.endswith("=")
        name = name.rstrip("=")
        long[name] = takes
        if s:
            short[s] = (name, takes)
    flags, positional, k = [], [], 0
    while k < len(args):
        w = args[k]
        if w == "--":
            positional += [(a, j) for j, a in enumerate(args[k + 1:], k + 1)]
            break
        if w.startswith("--"):
            name, eq, value = w[2:].partition("=")
            if name not in long:
                raise Unsure(f"the gh option --{name[:30]}")
            if long[name]:
                vi = None
                if not eq:
                    k += 1
                    if k >= len(args):
                        raise Unsure(f"--{name} without a value")
                    value, vi = args[k], k
                flags.append((name, value, vi))
            elif eq:
                raise Unsure(f"--{name}=")
            else:
                flags.append((name, None, None))
        elif w.startswith("-") and len(w) > 1:
            j = 1
            while j < len(w):
                if w[j] not in short:
                    raise Unsure(f"the gh option -{w[j]}")
                name, takes = short[w[j]]
                if takes:
                    value, vi = w[j + 1:], None
                    if value.startswith("="):
                        value = value[1:]
                    if not value and j + 1 == len(w):
                        k += 1
                        if k >= len(args):
                            raise Unsure(f"-{w[j]} without a value")
                        value, vi = args[k], k
                    flags.append((name, value, vi))
                    break
                flags.append((name, None, None))
                j += 1
        else:
            positional.append((w, k))
        k += 1
    return flags, positional


def gh_command(args, ctx, cwd):
    args = list(args)
    group = args[0] if args else ""
    if group == "pr" and args[1:2] == ["merge"]:
        return deny("gh pr merge", "gh pr merge (a run never merges)", "gh", how="the owner merges with saani merge")
    if group in GH_DENIED:
        return deny(GH_DENIED[group], GH_DENIED[group], "gh", how="the owner does it")
    key = ("api", "") if group == "api" else (group, args[1] if len(args) > 1 else "")
    if group == "release" and key not in GH_FLAGS:
        return deny("gh release", "gh release other than list and view", "gh", how="the owner does it")
    if key not in GH_FLAGS:
        return deny("not on the list", f"gh {' '.join(key)}".strip()[:40] + " is not on the guard's list", "gh")
    rest = args[1:] if group == "api" else args[2:]
    try:
        flags, positional = pflags(rest, GH_COMMON + " " + GH_FLAGS[key])
    except Unsure as e:
        return deny("gh option", f"{e} (not on the guard's list for gh {' '.join(key).strip()})", "gh")
    names = [f[0] for f in flags]
    for once in ("repo", "base", "head"):
        if names.count(once) > 1:
            return deny("gh option", f"gh with --{once} twice", "gh")
    values = {f[0]: f[1] for f in flags}
    if key in GH_ANY_REPO:
        if len(positional) > (1 if key == ("release", "view") else 0):
            return deny("gh option", f"gh {' '.join(key)} with other arguments", "gh")
        if "repo" in values and not re.fullmatch(r"[\w-]+/[\w.-]+", values["repo"]) or ".." in values.get("repo", ""):
            return deny("another repository", "gh --repo other than OWNER/REPO", "gh")
    elif "repo" in values and values["repo"].lower() != ctx.repo.lower():
        return deny("another repository", f"gh on a repository other than {ctx.repo}", "gh")
    text_at = {f[2] for f in flags if f[0] in ("title", "body") and f[2] is not None}
    heredocs = {k for k, w in enumerate(rest) if w.heredoc}
    if heredocs and (key not in GH_HEREDOC or not heredocs <= text_at):
        return deny("here-document", "a $(cat <<'EOF' ...) other than the --body or --title of gh issue comment, pr create, pr comment", "gh")
    own = re.compile(r"https://github\.com/" + re.escape(ctx.repo) + r"(/|$)", re.I)
    for name, value, _ in flags + [(None, p, None) for p, _ in positional]:
        if value is None or name in ("title", "body", "jq", "template", "json"):
            continue
        if name == "repo" and re.fullmatch(r"[\w-]+/[\w.-]+", value) and ".." not in value:
            continue    # OWNER/REPO, already judged above: a repo named acme.github.io is a name, not a URL
        low = value.lower()
        if ("://" in low or "github." in low or re.fullmatch(r"[\w.-]+/[\w.-]+#\d+", value)) and (not own.match(value) or ".." in value or "@" in value):
            return deny("another repository", f"gh with a URL outside https://github.com/{ctx.repo}", "gh")
    if key == ("issue", "edit") and not all(re.fullmatch(r"#?\d+|https://\S+", p) for p, _ in positional):
        return deny("gh issue edit", "gh issue edit other than labels", "gh", how="comment on the issue instead")
    if key == ("pr", "create") and (values.get("base") != ctx.production or values.get("head") != ctx.integration):
        return deny("gh pr create", f"gh pr create other than --base {ctx.production} --head {ctx.integration}", "gh",
                    how=f"open the one pull request with --base {ctx.production} --head {ctx.integration}")
    if key == ("pr", "edit") and "base" in values and values["base"] != ctx.production:
        return deny("gh pr edit", f"gh pr edit --base other than {ctx.production}", "gh")
    if key == ("api", ""):
        if len(positional) != 1:
            return deny("gh api write", "gh api needs exactly one endpoint", "gh")
        endpoint = positional[0][0]
        pieces = [x for x in re.split(r"[/?&=]", endpoint) if x]
        if "secret" in endpoint.lower() or any(secret_name(x, strict=False) for x in pieces):
            return deny("secret", "gh api on secrets", "gh", how=SECRETS_HOW)
    text_values = {f[2] for f in flags if f[0] in ("title", "body")}
    checked = [rest[i] for i in range(len(rest)) if i not in text_values and i not in heredocs]
    for name, value, vi in flags:
        if vi is None and value is not None and name not in ("title", "body"):
            checked.append(Word(value))
    if scan(ctx, checked, cwd):
        return deny("secret", "gh naming a secret file", "gh", how=SECRETS_HOW)
    return None


def rm_command(args, ctx, cwd):
    paths, ended = [], False
    for w in args:
        if w == "--" and not ended:
            ended = True
        elif w.startswith("-") and not ended:
            continue
        else:
            paths.append(w)
    if not paths:
        return deny("not on the list", "rm without a path", "rm")
    for w in paths:
        p = ctx.path(w, cwd)
        if secret_name(w, p, strict=False, listed=os.path.isfile(p) and ctx.listed(p)):
            return deny("secret", "rm of a secret file", "rm", how=SECRETS_HOW)
        if ctx.wt_dir and (p == ctx.wt_dir or os.path.dirname(p) == ctx.wt_dir) or p == ctx.folder:
            return deny("rm a worktree", "rm of a worktree or of the worktrees folder", "rm", how="saani prune removes finished worktrees")
        if not ctx.writable(p):
            return deny("rm outside the worktrees", "rm outside the worktrees folder, the run's folder and temp", "rm")
        if holds_protected(p, ctx):
            return deny("guard file", "rm of a protected file or a folder holding one", "rm",
                        how="those change only in a session with the owner present")
    return None


def bash(text, ctx, background=False):
    """Every part of a compound command must be allowed; a `cd` moves the folder the later parts are read from (`background`: the Bash
    tool's run_in_background is set)."""
    try:
        parts = split_bash(text)
    except Unsure as e:
        why = (f"the guard does not read {e} in a shell command" if e.code == "unsure"     # cannot read it at all
               else f"{e} in a shell command (the guard reads it, but it is not on the guard's list)")      # redirect, here-document
        return deny(e.code, why, how="write the command plainly: simple commands, "
                    "quoted text, no $, backticks, redirections (but 2>&1 and >/dev/null) or subshells")
    if not parts:
        return deny("unreadable command", "an empty command")
    cwd, sure = ctx.cwd, True                    # sure: every part so far runs, in order (only && before it)
    for k, part in enumerate(parts):
        # saani sentinel runs as a command of its own: its redacted output goes to the run as printed, never into another command,
        # and it never runs unseen in the background (a shell `&` or the Bash tool's run_in_background).
        if (background or part.sep in ("|", "&") or (k and parts[k - 1].sep == "|")) and sentinel_part(part, ctx, cwd):
            return deny("sentinel", "saani sentinel in a pipe or in the background", "saani", how=SENTINEL_HOW)
        verdict, moved = command(part, ctx, cwd)
        if verdict:
            return verdict
        if part.words[0] == "cd" and k < len(parts) - 1:
            # the folder carries only when the cd surely ran and the next part runs only after it: && all the way, a real folder
            if not (sure and part.sep == "&&" and os.path.isdir(moved)):
                return deny("cd outside the worktrees", "a cd followed by anything but && (or into a folder that does not exist), "
                            "so the guard cannot tell where the next part runs", "cd", how="cd <folder> && <command>")
            cwd = moved
        sure = sure and part.sep in ("&&", None)
    return allow("every part of the command is on the guard's list")


# ---------------------------------------------------------------- the switch: registering a session after `saani auto on` ran

# The line the `saani auto on` process prints once the run is on (its last line, exit code 0). The PostToolUse hook registers the session
# only when the Bash call was the whole plugin `saani auto on ...` command, it ended normally, and its output holds exactly one such line.
MARKER = re.compile(r"^saani auto: on (?P<id>[0-9A-Za-z_-]{1,64}) folder=(?P<folder>\S.*?)[ \t\r]*$", re.M)


def auto_on_options(command, cwd):
    """The options of `saani auto on` when the whole Bash command is the plugin's `saani auto on ...`, else None."""
    if not isinstance(command, str) or "auto" not in command:
        return None
    try:
        parts = split_bash(command)
    except Unsure:
        return None
    if len(parts) != 1 or parts[0].stdin:
        return None
    words = parts[0].words
    start = saani_start(words, cwd)
    if not start or words[start:start + 2] != ["auto", "on"]:
        return None
    return list(words[start + 2:])


def finished_output(response):
    """The Bash call's output when it ended normally, else None: not interrupted, no non-zero exit code if the response reports one."""
    if isinstance(response, str):
        return response
    if not isinstance(response, dict) or response.get("interrupted") is True:
        return None
    for key in ("exit_code", "exitCode", "returncode", "returnCode", "code"):
        if response.get(key) not in (None, 0):
            return None
    out = response.get("stdout")
    return out if isinstance(out, str) else None


def register(session_id, options, cwd, run_id, folder):
    """Registers the session after `saani auto on [--id ID] [--folder PATH] [--deploy]` printed its marker (`run_id`, `folder`): the
    repository's main checkout, its worktrees folder and settings from the main checkout's saani.toml, the run's folder (an existing folder
    inside the worktrees folder). Returns the entry, or None when it cannot (then nothing is registered: present mode)."""
    import tomllib
    from . import config
    opts, k = {"deploy": False}, 0
    while k < len(options):
        w = options[k]
        name, eq, value = w.partition("=")
        if name in ("--id", "--folder"):
            if not eq:
                if k + 1 >= len(options):
                    return None
                value, k = options[k + 1], k + 1
            opts[name[2:]] = value
        elif w == "--deploy":
            opts["deploy"] = True
        else:
            return None
        k += 1
    if opts.get("id", run_id) != run_id:
        return None
    folder = norm(folder)
    if not os.path.isdir(folder) or ("folder" in opts and resolve(opts["folder"], cwd) != folder):
        return None
    dirs = git_dirs(folder)
    if not dirs or os.path.basename(dirs[1]).lower() != ".git":
        return None
    main = os.path.dirname(dirs[1])
    toml = os.path.join(main, config.FILE)
    if not os.path.isfile(toml):
        return None
    with open(toml, "rb") as f:
        cfg = config.from_toml(tomllib.load(f), main)
    wt = norm(cfg.wt_dir)
    if not (inside(folder, wt) and folder != wt):
        return None
    return turn_on(session_id, run_id, main, wt, folder, deploy=opts["deploy"], repo=cfg.repo, integration=cfg.integration,
                   production=cfg.production, tests=[cfg.landing, cfg.full, cfg.check], worker_branch=cfg.worker_branch.pattern,
                   reference_clones=config.present_reference_clones(cfg)[0], sentinel_scripts=list(cfg.sentinel_scripts),
                   not_secret=list(cfg.not_secret))


def post_tool_use(event):
    """PostToolUse: registers the session when `saani auto on` ran and said so. Prints nothing; returns the entry or None."""
    if event.get("tool_name") != "Bash" or state(event.get("session_id")) is not None:
        return None                                          # never re-armed: a run on stays as it started
    tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    cwd = event.get("cwd") if isinstance(event.get("cwd"), str) and os.path.isdir(event.get("cwd")) else os.getcwd()
    options = auto_on_options(tool_input.get("command"), cwd)
    if options is None:
        return None
    out = finished_output(event.get("tool_response"))
    found = MARKER.findall(out or "")
    if len(found) != 1:
        return None
    return register(event.get("session_id"), options, cwd, found[0][0], found[0][1])


# ---------------------------------------------------------------- the hook

MAX_INPUT = 32 * 1024               # the most of a tool call the guard reads (a Bash command, the paths); text it never judges is not counted
CONTENT_KEYS = {"content", "old_string", "new_string", "edits", "new_source", "prompt", "description"}


def too_big(event):
    """True when what the guard would read of the tool call (its input but the text it never judges: a file's new content, an edit, an
    agent's prompt) is over MAX_INPUT, checked before any work starts."""
    inp = event.get("tool_input")
    if not isinstance(inp, dict):
        return len(json.dumps(inp, default=str)) > MAX_INPUT
    judged = {k: v for k, v in inp.items() if k not in CONTENT_KEYS}
    return len(json.dumps(judged, default=str)) > MAX_INPUT


def hard_exit(code):
    """Ends the hook now, the blocked decision thread with it (os._exit: no cleanup waits on that thread)."""
    os._exit(code)


def emit(decision, reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                             "permissionDecisionReason": reason}}))


def main(raw=None):
    """The hook: JSON on stdin (or `raw`, already read). PreToolUse: a decision on stdout for an auto session, nothing in present mode
    (`saani auto on` included: the owner's normal permissions decide it). PostToolUse: the registration after `saani auto on`, nothing on
    stdout. Never raises."""
    try:
        if raw is None:
            raw = sys.stdin.buffer.read()
        event = json.loads(raw.decode("utf-8", "replace"))
        if not isinstance(event, dict):
            event = None
    except Exception:
        event = None
    error = "Saani guard (auto run): guard error: {}. To go on: the owner looks at the guard."
    if event is None:
        try:
            some = any(n.endswith((".json", OVER)) for n in os.listdir(registry()))
        except FileNotFoundError:
            some = False
        except OSError:
            some = True
        if some:
            emit("deny", error.format("unreadable hook input"))
        return 0
    if event.get("hook_event_name") == "PostToolUse":
        try:
            post_tool_use(event)
        except (Exception, SystemExit):
            pass
        return 0
    session_id = event.get("session_id")
    try:
        st = state(session_id)
    except Exception as e:
        log_refusal({}, event.get("tool_name", "?"), "guard error", "")
        emit("deny", error.format(f"registry {type(e).__name__}"))
        return 0
    if st is None:
        return 0
    if st.get("over"):
        log_refusal(st, event.get("tool_name", "?"), "run over", "")
        emit("deny", f"Saani guard (auto run): refused, this auto run is over (its {MAX_HOURS} hours are past). To go on: report and "
                     "stop; the owner ends the run from a terminal: saani auto off --run <id>.")
        return 0
    if too_big(event):
        log_refusal(st, event.get("tool_name", "?"), "too big", "")
        emit("deny", f"Saani guard (auto run): refused, a tool call whose command or paths are over {MAX_INPUT // 1024} KB (the guard "
                     "reads only what it can judge in its time). To go on: split the command, or name shorter paths.")
        return 0
    # The decision runs in a thread with a hard stop: a lookup that blocks (a slow or disconnected drive) must not reach the hook's 15 s
    # timeout, after which Claude Code's normal permissions would decide.
    result = []

    def run():
        try:
            cwd = event.get("cwd")
            cwd = cwd if isinstance(cwd, str) and not network(cwd) and os.path.isdir(cwd) else os.getcwd()
            result.append(decide(event, context(cwd, st, session_id)))
        except BaseException as e:
            result.append(("deny", error.format(type(e).__name__), "guard error", ""))
    import threading
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(HARD_STOP_SECONDS)
    if not result:
        log_refusal(st, event.get("tool_name", "?"), "too slow", "")
        emit("deny", f"Saani guard (auto run): refused, the guard could not decide within {HARD_STOP_SECONDS:g} seconds (a path on a slow or "
                     "disconnected drive?). To go on: use a local path inside the worktree.")
        sys.stdout.flush()
        hard_exit(0)
        return 0
    decision, reason, code, word = result[0]
    if decision == "deny":
        log_refusal(st, event.get("tool_name", "?"), code, word)
    emit(decision, reason)
    return 0


def add_parsers(sub):
    """`saani guard`, listed in the help; saani.py runs it before loading anything else."""
    p = sub.add_parser("guard", help="the Claude Code PreToolUse and PostToolUse hook of the plugin (reads the hook's JSON on stdin)")
    p.set_defaults(run=lambda args: main())
