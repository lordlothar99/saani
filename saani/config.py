"""Saani's settings for one project: read from `saani.toml` at the project's root (docs/CONFIG.md). Standard library only.

Every module asks `current()` for the settings at call time, so a test can put its own with `use(Config(...))`. The project is the git
checkout of the current folder; its main checkout (the first worktree) holds the logs (`build/`), the worktrees sit beside it.
"""
import dataclasses
import os
import pathlib
import re
import subprocess
import sys
import tomllib

FILE = "saani.toml"
MAX_PARALLEL = 10         # [auto] parallel: the most issues a project may ask an auto run to keep in flight
WARN_PARALLEL = 5         # above this the slots work, with a warning where they are shown (saani auto pick, the start of a run)


@dataclasses.dataclass
class Config:
    repo: str = "owner/name"                     # GitHub owner/name
    owner: str = ""                              # GitHub login of the person Saani works for: assigned when work starts
    integration: str = "dev"                     # where work lands, one landing at a time
    production: str = "main"                     # what is released
    prod_tag: str = "prod"                       # the tag that marks what is live (a hotfix starts there)
    worktree_folder: str = ""                    # where the workers' worktrees go; default ../<name>-wt beside the main checkout
    setup: list = dataclasses.field(default_factory=list)       # [worktrees] setup: commands run in a new worktree (start, the PC's CI)
    types: dict = dataclasses.field(default_factory=lambda: {"Task": "task", "Feature": "feat", "Bug": "bug"})
    hotfix_default_type: str = "bug"             # an urgent fix is never refused for a missing issue Type
    trailers: tuple = ("Why", "Undo")            # each commit on a worker's branch or the integration branch carries them
    landing: list = dataclasses.field(default_factory=list)     # the tests a change can affect, before every landing
    full: list = dataclasses.field(default_factory=list)        # everything, before a release
    check: list = dataclasses.field(default_factory=list)       # quick repository checks run before the full run on the PC
    generated: tuple = ()                        # files rebuilt by `land`, never by hand (a conflict there takes the integration copy)
    rebuild: list = dataclasses.field(default_factory=list)     # commands that rebuild them, in order
    frozen: dict = dataclasses.field(default_factory=dict)      # path -> mark: once the mark is on the integration branch, no change
    timing_reports: tuple = ()                   # copied into a new worktree so its first test estimate is not blind
    review_whole: tuple = ("saani/guard.py", "saani/core.py", "saani/ci.py", "saani/deploy.py", "saani/merge.py", "hooks/*", "bin/*",
                           ".githooks/*", ".github/workflows/*")   # paths (globs) a re-review always reads whole: guard, landing, CI, deploy
    lock_stale_hours: float = 2
    push_attempts: int = 3
    labels: dict = dataclasses.field(default_factory=lambda: {"in_dev": "in-dev", "in_main": "in-main", "answer": "help wanted",
                                                              "act": "owner-action", "idea": "idea"})
    status_enabled: str = "auto"                 # GitHub's issue statuses: "auto" = used when the repo has them, "off" = labels only (saani/status.py)
    status_names: dict = dataclasses.field(default_factory=lambda: {"backlog": "Backlog", "todo": "Todo", "started": "In progress",
                                                                    "review": "In review", "done": "Done"})
    trust: tuple = ("status", "git", "labels")  # [pipeline] trust: which signal wins when they disagree on an issue's place (saani/profile.py)
    trust_by_place: dict = dataclasses.field(default_factory=dict)   # [pipeline] place: place -> its own order of trust
    folders: dict = dataclasses.field(default_factory=dict)     # work / deploy / auto: the folders named in the map's prompts
    session_match: str = ""                      # the map lists Claude Code sessions whose project folder name contains this
    deploy_paths: tuple = ()                     # path prefixes a served project deploys; an open issue on production touching none of them is flagged (hygiene)
    deploy_command: list = dataclasses.field(default_factory=list)    # the deploy (`saani deploy`); {key} and {python} expanded
    deploy_dry_run: list = dataclasses.field(default_factory=list)    # the same with a dry-run flag; empty: skipped
    deploy_checks: list = dataclasses.field(default_factory=list)     # command lists run before the deploy; each must exit 0
    deploy_log_ok: str = ""                      # a regex the deploy's output must match to count as a success
    deploy_key: str = ""                         # the PATH of the deploy key, never its content: only passed through
    deploy_key_prompt: str = "auto"              # how `saani deploy` gets the key into the SSH agent: auto (dialog, terminal window, own command), gui, terminal, agent
    deploy_timeout_minutes: float = 30
    deploy_environment: str = "production"       # the GitHub Deployment's environment, recorded by `saani deploy`
    deploy_ci_jobs: str = "deploy"               # a regex: the jobs (check runs, Actions jobs) of the project's own CI that deploy; `saani deploy` waits for them
    version_file: str = ""                       # the file whose version a merged pull request may change: then `saani merge` creates the GitHub release; empty: never
    close_on_release: bool = False               # no [deploy] command: the release `saani merge` creates is the deploy, so it closes the issues the release carries
    milestones_from: str = ""                    # `saani doctor` checks the milestones of the releases from this tag on (v1.4.4); empty: every release
    board_port: int = 8771
    parallel: int = 0                            # issues an auto run keeps in flight: 0 = sized from the cores and free memory (at most 2); n up to 10, a warning above 5
    ci_attempts: int = 3                         # an auto run: the most `saani ci pr` rounds (fix, land, again) before it leaves the pull request open
    keep_on_quiet_minutes: float = 60            # an auto run started with --keep-on: the quiet time (nothing running, nothing eligible) that ends it
    model: str = ""                              # an away run's main session: sonnet, opus, haiku or a full id `claude-...`; empty = no --model (the machine's default)
    effort: str = ""                             # an away run's main session: low, medium, high, xhigh or max; empty = no --effort
    autocompact: str = ""                        # an away run's main session: `auto` or a token count of 100000 or more (as text); empty = no --autocompact
    reference_clones: tuple = ()                 # an auto run reads these clones' code at a tag, never changes them (relative to the main checkout)
    not_secret: tuple = ()                       # an auto run: path patterns (relative to a checkout) the guard's "secret"/"token" name rule skips (#189)
    reference_clone_problems: dict = dataclasses.field(default_factory=dict)   # clone -> why git could not read it (set when read)
    ci_where: str = "cloud"                      # where the CI runs: "cloud" (GitHub, the PC as fallback) or "local" (always the PC)
    ci_workflow: str = "ci.yml"
    ci_free_minutes: int = 2000
    ci_reserve_minutes: int = 50
    ci_pace_slack: float = 0.15
    ci_status_context: str = "saani/ci"
    ci_jobs: dict = dataclasses.field(default_factory=lambda: {
        "pr-ci": {"minutes": 20, "heavy": True, "what": "the CI of the integration -> production pull request"}})
    relabel: list = dataclasses.field(default_factory=list)     # command that swaps in-dev for in-main after a merge, run on the PC
    hints: dict = dataclasses.field(default_factory=dict)       # free texts: hotfix_after_merge, deploy
    root: pathlib.Path = dataclasses.field(default_factory=pathlib.Path.cwd)   # the project's main checkout
    base: pathlib.Path = None                    # the folder holding the saani.toml that was read: relative paths in it resolve against it (None: root)
    deploy_folder: str = ""                      # [deploy] folder: the deploy checkout (the folder on production), `{deploy_dir}` in commands and hints
    sentinel_host: str = ""                      # [sentinel]: the server `saani sentinel <name>` runs a named diagnostic on (saani/sentinel.py)
    sentinel_user: str = ""
    sentinel_port: int = 22
    sentinel_key: str = ""                       # the PATH of the Sentinel's key (absolute or ~/...), never its content; empty: the command refuses
    sentinel_known_hosts: str = ""               # a file holding the server's host key; empty: ssh's own known_hosts
    sentinel_timeout_seconds: float = 60
    sentinel_max_output_kb: int = 256
    sentinel_scripts: dict = dataclasses.field(default_factory=dict)  # name -> a one-line description; only these names run
    sentinel_redact_emails: bool = True
    sentinel_redact_ips: bool = True
    sentinel_redact_extra: tuple = ()            # the project's own patterns (saani/redact.py `extra`)

    @property
    def name(self):
        return self.repo.split("/")[-1]

    @property
    def wt_dir(self):
        """The folder of the workers' worktrees."""
        if self.worktree_folder:
            p = pathlib.Path(self.worktree_folder)
            return p if p.is_absolute() else (self.root / p).resolve()
        return self.root.parent / f"{self.name}-wt"

    @property
    def reference_clone_paths(self):
        """The reference clones ([auto] reference_clones) as absolute, resolved paths."""
        return [(self.root / p).resolve() for p in self.reference_clones]

    @property
    def deploy_dir(self):
        """The deploy checkout: [deploy] folder, else [board] folders.deploy, else the main checkout; relative paths and `~` already resolved."""
        raw = self.deploy_folder or self.folders.get("deploy", "")
        return resolve_folder(raw, self.base or self.root) if raw else str(self.root)

    def expand_text(self, text):
        """`text` with `{root}` (the main checkout) and `{deploy_dir}` (the deploy checkout) replaced."""
        return text.replace("{root}", str(self.root)).replace("{deploy_dir}", self.deploy_dir)

    @property
    def worker_branch(self):
        """`task/12-some-words`: a worker's branch, its prefix one of the issue types'."""
        return re.compile(r"^(" + "|".join(map(re.escape, sorted(set(self.types.values())))) + r")/(\d+)-[a-z0-9-]+$")

    @property
    def hotfix_branch(self):
        return re.compile(r"^(" + "|".join(map(re.escape, sorted(set(self.types.values())))) + r")/(\d+)-hotfix(-[a-z0-9-]+)?$")

    def command(self, name):
        """A command list from the settings, `{python}` replaced by this interpreter."""
        return [sys.executable if part == "{python}" else part for part in getattr(self, name)]

    def setup_commands(self):
        """[worktrees] setup: the commands a new worktree runs, in order, `{python}` replaced by this interpreter."""
        return [[sys.executable if part == "{python}" else part for part in command] for command in self.setup]


def resolve_folder(raw, base):
    """A folder from the settings: an absolute path is returned as written; `~` is the home folder; a relative path is resolved against
    `base` (the folder holding the saani.toml that was read)."""
    p = pathlib.Path(raw).expanduser()
    return raw if p.is_absolute() and not raw.startswith("~") else str((pathlib.Path(base) / p).resolve())


FOLDER_KEYS = ("work", "deploy", "auto")                     # [board] folders: the folders the map's prompts name
RENAMED_FOLDERS = {"longrun": "auto"}                       # old keys, refused with the new name
RENAMED_TESTS = {"tier1": "landing"}                        # old [tests] keys, still read, with a message naming the new one
MODEL_ALIASES = ("sonnet", "opus", "haiku")                  # [auto] model / --model: an alias, or a full id starting `claude-`
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")      # [auto] effort / --effort: what `claude --effort` takes
AUTOCOMPACT_MIN = 100_000                                      # [auto] autocompact / --autocompact: `auto`, or at least this many tokens
_warned = set()


def check_model(value, where):
    """The model of an away run's main session, checked: an alias, a full id `claude-...` (letters, digits, `.`, `-`, `_`, `[`, `]`
    only, so it is one safe word on a command line), or empty (no --model). Anything else: SystemExit naming the allowed forms."""
    import re
    if value is None:
        return ""
    if isinstance(value, str) and value.strip() == "":
        return ""
    if isinstance(value, str) and (value in MODEL_ALIASES or re.fullmatch(r"claude-[A-Za-z0-9._\[\]-]+", value)):
        return value
    raise SystemExit(f"{where} must be {', '.join(MODEL_ALIASES)} or a full model id starting with `claude-` (not {value!r}); "
                     "empty or missing: no --model, the machine's default")


def check_effort(value, where):
    """The effort of an away run's main session, checked: one of EFFORT_LEVELS, or empty (no --effort)."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return ""
    if isinstance(value, str) and value in EFFORT_LEVELS:
        return value
    raise SystemExit(f"{where} must be {', '.join(EFFORT_LEVELS)} (not {value!r}); empty or missing: no --effort, the machine's default")


def check_autocompact(value, where):
    """The auto-compact window of an away run's main session, checked: `auto`, or a whole number of tokens, at least
    AUTOCOMPACT_MIN (a number or a string of digits), returned as a string; empty: no --autocompact."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return ""
    if value == "auto":
        return "auto"
    if isinstance(value, bool):
        pass
    elif isinstance(value, int) and value >= AUTOCOMPACT_MIN:
        return str(value)
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value) and int(value) >= AUTOCOMPACT_MIN:
        return str(int(value))
    raise SystemExit(f"{where} must be `auto` or a whole number of tokens, {AUTOCOMPACT_MIN} or more (not {value!r}); "
                     "empty or missing: no --autocompact, the machine's default")


def warn(message):
    """A message on stderr, once per process (a setting still read under its old name)."""
    if message not in _warned:
        _warned.add(message)
        print(message, file=sys.stderr)


def from_toml(data, root, base=None):
    """A Config from the parsed TOML (docs/CONFIG.md for the tables). Unknown keys are refused, so a typo is never silent."""
    flat = {}
    maps = {("project", "repo"): "repo", ("project", "owner"): "owner",
            ("branches", "integration"): "integration", ("branches", "production"): "production", ("branches", "prod_tag"): "prod_tag",
            ("worktrees", "folder"): "worktree_folder", ("worktrees", "setup"): "setup",
            ("issues", "types"): "types", ("issues", "hotfix_default_type"): "hotfix_default_type", ("issues", "labels"): "labels",
            ("status", "enabled"): "status_enabled", ("status", "names"): "status_names",
            ("pipeline", "trust"): "trust", ("pipeline", "place"): "trust_by_place",
            ("commits", "trailers"): "trailers",
            ("tests", "landing"): "landing", ("tests", "full"): "full", ("tests", "check"): "check",
            ("tests", "timing_reports"): "timing_reports",
            ("land", "generated"): "generated", ("land", "rebuild"): "rebuild", ("land", "frozen"): "frozen",
            ("land", "lock_stale_hours"): "lock_stale_hours", ("land", "push_attempts"): "push_attempts",
            ("deploy", "paths"): "deploy_paths", ("deploy", "command"): "deploy_command", ("deploy", "dry_run"): "deploy_dry_run",
            ("deploy", "checks"): "deploy_checks", ("deploy", "log_ok"): "deploy_log_ok", ("deploy", "key"): "deploy_key", ("deploy", "key_prompt"): "deploy_key_prompt",
            ("deploy", "timeout_minutes"): "deploy_timeout_minutes", ("deploy", "environment"): "deploy_environment", ("deploy", "ci_deploy_jobs"): "deploy_ci_jobs", ("deploy", "folder"): "deploy_folder", ("board", "folders"): "folders", ("board", "session_match"): "session_match", ("board", "port"): "board_port",
            ("ci", "where"): "ci_where", ("ci", "workflow"): "ci_workflow", ("ci", "free_minutes"): "ci_free_minutes", ("ci", "reserve_minutes"): "ci_reserve_minutes",
            ("ci", "pace_slack"): "ci_pace_slack", ("ci", "status_context"): "ci_status_context", ("ci", "jobs"): "ci_jobs",
            ("release", "version_file"): "version_file", ("release", "close_on_release"): "close_on_release", ("release", "milestones_from"): "milestones_from",("auto", "parallel"): "parallel", ("auto", "ci_attempts"): "ci_attempts", ("auto", "keep_on_quiet_minutes"): "keep_on_quiet_minutes", ("auto", "reference_clones"): "reference_clones", ("auto", "not_secret"): "not_secret", ("auto", "model"): "model", ("auto", "effort"): "effort", ("auto", "autocompact"): "autocompact", ("ci", "relabel"): "relabel", ("review", "always_whole"): "review_whole", ("hints",): "hints",
            **{("sentinel", k): f"sentinel_{k}" for k in SENTINEL_KEYS}}
    for table, values in data.items():
        if table == "hints":
            flat["hints"] = dict(values)
            continue
        if not isinstance(values, dict):
            raise SystemExit(f"{FILE}: `{table}` must be a table")
        for key, value in values.items():
            if table == "tests" and key in RENAMED_TESTS:
                new = RENAMED_TESTS[key]
                if new in values:
                    raise SystemExit(f"{FILE}: [tests] {key} is now [tests] {new}: keep only {new}")
                warn(f"{FILE}: [tests] {key} is now [tests] {new} (rename the key; read as {new} meanwhile)")
                key = new
            field = maps.get((table, key))
            if not field:
                raise SystemExit(f"{FILE}: unknown setting [{table}] {key} (docs/CONFIG.md lists them)")
            flat[field] = value
    folders = flat.get("folders", {})
    if not isinstance(folders, dict):
        raise SystemExit(f"{FILE}: [board] folders must be a table, e.g. {{ work = \"...\", deploy = \"...\", auto = \"...\" }}")
    for key, value in folders.items():
        if key in RENAMED_FOLDERS:
            raise SystemExit(f"{FILE}: [board] folders: `{key}` is now `{RENAMED_FOLDERS[key]}` (rename the key)")
        if key not in FOLDER_KEYS:
            raise SystemExit(f"{FILE}: unknown [board] folders key `{key}` (allowed: {', '.join(FOLDER_KEYS)}; docs/CONFIG.md)")
        if not isinstance(value, str):
            raise SystemExit(f"{FILE}: [board] folders {key} must be a path (a string)")
    setup = flat.get("setup", [])
    if not (isinstance(setup, list) and all(isinstance(c, list) and c and all(isinstance(x, str) for x in c) for c in setup)):
        raise SystemExit(f'{FILE}: [worktrees] setup must be a list of commands, each a list of strings, e.g. [["npm", "ci"]]')
    if "review_whole" in flat and not (isinstance(flat["review_whole"], list) and all(isinstance(p, str) for p in flat["review_whole"])):
        raise SystemExit(f'{FILE}: [review] always_whole must be a list of path globs, e.g. ["src/auth/*"]')
    for key in ("trailers", "generated", "timing_reports", "deploy_paths", "review_whole"):
        if key in flat:
            flat[key] = tuple(flat[key])
    if "labels" in flat:
        flat["labels"] = {**Config().labels, **flat["labels"]}
    if flat.get("ci_where", "cloud") not in ("cloud", "local"):
        raise SystemExit(f'{FILE}: [ci] where must be "cloud" or "local", not {flat["ci_where"]!r}')
    if flat.get("deploy_key_prompt", "auto") not in ("auto", "gui", "terminal", "agent"):
        raise SystemExit(f'{FILE}: [deploy] key_prompt must be "auto", "gui", "terminal" or "agent", not {flat["deploy_key_prompt"]!r}')
    if flat.get("status_enabled", "auto") not in ("auto", "off"):
        raise SystemExit(f'{FILE}: [status] enabled must be "auto" or "off"')
    if "status_names" in flat:
        names = flat["status_names"]
        unknown = set(names) - set(Config().status_names) if isinstance(names, dict) else None
        if unknown is None or unknown or not all(isinstance(v, str) for v in names.values()):
            raise SystemExit(f"{FILE}: [status] names maps steps to status names; steps: {', '.join(Config().status_names)}"
                             + (f" (unknown: {', '.join(sorted(unknown))})" if unknown else ""))
        flat["status_names"] = {**Config().status_names, **names}
    if "trust" in flat or "trust_by_place" in flat:
        from . import profile                                  # the places and signals are the profile's (it reads these settings)
        if "trust" in flat:
            flat["trust"] = profile.check_trust(flat["trust"], "[pipeline] trust")
        if "trust_by_place" in flat:
            flat["trust_by_place"] = profile.check_places(flat["trust_by_place"], "[pipeline] place")
    par = flat.get("parallel", 0)
    if not isinstance(par, int) or isinstance(par, bool) or not 0 <= par <= MAX_PARALLEL:
        raise SystemExit(f"{FILE}: [auto] parallel must be a whole number from 0 to {MAX_PARALLEL}")
    if not isinstance(flat.get("close_on_release", False), bool):
        raise SystemExit(f"{FILE}: [release] close_on_release must be true or false")
    since = flat.get("milestones_from", "")
    if not isinstance(since, str) or (since and not re.fullmatch(r"v?\d+\.\d+\.\d+", since)):
        raise SystemExit(f'{FILE}: [release] milestones_from must be a release tag like "v1.2.3" (no pre-release), or empty (every release)')
    att = flat.get("ci_attempts", 3)
    if not isinstance(att, int) or isinstance(att, bool) or att < 1:
        raise SystemExit(f"{FILE}: [auto] ci_attempts must be a whole number, 1 or more")
    quiet = flat.get("keep_on_quiet_minutes", 60)
    if not isinstance(quiet, (int, float)) or isinstance(quiet, bool) or quiet <= 0:
        raise SystemExit(f"{FILE}: [auto] keep_on_quiet_minutes must be a number of minutes, more than 0")
    if "model" in flat:
        flat["model"] = check_model(flat["model"], f"{FILE}: [auto] model")
    if "effort" in flat:
        flat["effort"] = check_effort(flat["effort"], f"{FILE}: [auto] effort")
    if "autocompact" in flat:
        flat["autocompact"] = check_autocompact(flat["autocompact"], f"{FILE}: [auto] autocompact")
    clones = flat.get("reference_clones", [])
    if not isinstance(clones, list) or not all(isinstance(c, str) and c.strip() for c in clones):
        raise SystemExit(f'{FILE}: [auto] reference_clones must be a list of folders, e.g. ["../upstream-lib"]')
    flat["reference_clones"] = tuple(clones)
    listed = flat.get("not_secret", [])
    if not isinstance(listed, list) or not all(isinstance(p, str) for p in listed):
        raise SystemExit(f'{FILE}: [auto] not_secret must be a list of path patterns, e.g. ["tests/**/test_*token*.py"]')
    from . import guard
    for p in listed:
        if guard.not_secret_rx(p) is None:
            raise SystemExit(f"{FILE}: [auto] not_secret {p!r} is not a file pattern relative to the checkout: `/` between parts, `*` and "
                             "`?` in a part, `**` as a whole part; no absolute path, `..`, `.`, empty part, `:`, brackets or braces; "
                             "it names files, so its last part holds a character other than `*` and `?`")
    flat["not_secret"] = tuple(listed)
    if not isinstance(flat.get("deploy_folder", ""), str):
        raise SystemExit(f"{FILE}: [deploy] folder must be a path (a string)")
    jobs = flat.get("deploy_ci_jobs", "deploy")
    try:
        re.compile(jobs if isinstance(jobs, str) else "(")
    except re.error:
        raise SystemExit(f'{FILE}: [deploy] ci_deploy_jobs must be a regex (a string), e.g. "deploy"') from None
    cfg = Config(**flat, root=pathlib.Path(root), base=pathlib.Path(base or root))
    cfg.folders = {k: resolve_folder(v, cfg.base) for k, v in cfg.folders.items()}
    if "/" not in cfg.repo:
        raise SystemExit(f"{FILE}: [project] repo must be owner/name")
    check_reference_clones(cfg)
    check_sentinel(cfg)
    return cfg


SENTINEL_KEYS = ("host", "user", "port", "key", "known_hosts", "timeout_seconds", "max_output_kb", "scripts", "redact_emails",
                 "redact_ips", "redact_extra")
SENTINEL_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
SENTINEL_BANNED = ("secret", "token", "credential")          # the guard reads a command word like that as a secret path
SENTINEL_MAX_TIMEOUT = 300
SENTINEL_MAX_OUTPUT_KB = 10240


def holds_path(outer, inner):
    """True when `inner` is `outer` or inside it (resolved, case-folded on Windows)."""
    a = pathlib.PurePath(os.path.normcase(str(pathlib.Path(outer).resolve())))
    b = pathlib.PurePath(os.path.normcase(str(pathlib.Path(inner).resolve())))
    return a == b or a in b.parents


SENTINEL_PATH_EXAMPLES = {"key": "~/.ssh/webshop-sentinel", "known_hosts": "~/.ssh/webshop_known_hosts"}


def sentinel_path_problem(value, places, setting="key"):
    """Why the path of [sentinel] `setting` (key or known_hosts) is refused ("" when it is fine; empty is fine here: the command refuses
    an empty key, an empty known_hosts is ssh's own): absolute or `~/...`, with no `%` or `$` (ssh expands both in these file names), and
    outside each of `places` (neither the key nor the file that says which host to trust lives in a repo, where a change could swap
    it). The file itself is not looked at: only the command checks the key, and never reads it."""
    if not value:
        return ""
    example = SENTINEL_PATH_EXAMPLES[setting]
    if "%" in value or "$" in value:
        return "must not hold % or $ (ssh would expand them)"
    p = pathlib.Path(value).expanduser()
    if not p.is_absolute():
        return f"must be an absolute path or ~/... (outside every repo, e.g. {example})"
    for place in places:
        if holds_path(place, p):
            return f"is inside {place}: it never lives in a repo or a worktree; keep it outside, e.g. {example}"
    return ""


def check_sentinel(cfg):
    """The [sentinel] settings, each refusal saying what to change (docs/CONFIG.md, [sentinel])."""
    where = f"{FILE}: [sentinel]"
    for name in ("host", "user"):
        value = getattr(cfg, f"sentinel_{name}")
        if not isinstance(value, str) or (value and (value.startswith("-") or re.search(r"[\s\x00-\x1f\x7f]", value))):
            raise SystemExit(f"{where} {name} must be one word: no space and no leading - (e.g. {name} = "
                             f"\"{'shop.example.com' if name == 'host' else 'webshop'}\")")
    port = cfg.sentinel_port
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise SystemExit(f"{where} port must be a whole number from 1 to 65535 (default 22)")
    if not isinstance(cfg.sentinel_key, str):
        raise SystemExit(f"{where} key must be the path of the key (a string), never its content")
    problem = sentinel_path_problem(cfg.sentinel_key, (cfg.root, cfg.wt_dir), "key")
    if problem:
        raise SystemExit(f"{where} key {problem}")
    kh = cfg.sentinel_known_hosts
    if not isinstance(kh, str) or re.search(r"[\s\"']", kh):
        raise SystemExit(f"{where} known_hosts must be a path with no space or quote (ssh reads the value as a list of files)")
    problem = sentinel_path_problem(kh, (cfg.root, cfg.wt_dir), "known_hosts")
    if problem:
        raise SystemExit(f"{where} known_hosts {problem}")
    t = cfg.sentinel_timeout_seconds
    if not isinstance(t, (int, float)) or isinstance(t, bool) or not 0 < t <= SENTINEL_MAX_TIMEOUT:
        raise SystemExit(f"{where} timeout_seconds must be a number of seconds, more than 0 and at most {SENTINEL_MAX_TIMEOUT} (default 60)")
    kb = cfg.sentinel_max_output_kb
    if not isinstance(kb, int) or isinstance(kb, bool) or not 1 <= kb <= SENTINEL_MAX_OUTPUT_KB:
        raise SystemExit(f"{where} max_output_kb must be a whole number from 1 to {SENTINEL_MAX_OUTPUT_KB} (default 256)")
    scripts = cfg.sentinel_scripts
    if not isinstance(scripts, dict):
        raise SystemExit(f'{where} scripts must be a table of name = "description", e.g. {{ disk = "disk space and inventory" }}')
    for name, what in scripts.items():
        if not SENTINEL_NAME.fullmatch(name):
            raise SystemExit(f"{where} scripts: {name!r} is not a plain name: lower-case letters, digits, - and _, starting with a letter "
                             "or a digit, at most 40 characters")
        banned = [w for w in SENTINEL_BANNED if w in name]
        if banned:
            raise SystemExit(f"{where} scripts: {name!r} holds {banned[0]!r}: the auto run's guard reads such a word as a secret path; "
                             "rename the script (e.g. app-errors, disk)")
        from . import guard
        if guard.secret_name(name):
            raise SystemExit(f"{where} scripts: {name!r} reads as a secret file name to the auto run's guard (like id_rsa..., npmrc, "
                             "credentials): rename the script (e.g. app-errors, disk)")
        if not isinstance(what, str) or "\n" in what or "\r" in what:
            raise SystemExit(f"{where} scripts: {name} needs a one-line description (a string)")
    for name in ("redact_emails", "redact_ips"):
        if not isinstance(getattr(cfg, f"sentinel_{name}"), bool):
            raise SystemExit(f"{where} {name} must be true or false (default true)")
    extra = cfg.sentinel_redact_extra
    if not isinstance(extra, (list, tuple)):
        raise SystemExit(f'{where} redact_extra must be a list of regular expressions, e.g. ["ORD-[0-9]{{6}}"]')
    from . import redact
    try:
        redact.compile_extra(extra)
    except redact.RedactError as e:
        raise SystemExit(f"{where} redact_extra: {e}") from None
    cfg.sentinel_redact_extra = tuple(extra)


def check_reference_clones(cfg):
    """Each reference clone is relative to the main checkout and outside the project and its worktrees folder (neither holds the other):
    an auto run only reads it, so it must never be one of the run's own places. When the folder is there, it must be a git clone of
    another repository than the project's (its git folder, through a worktree's .git file too, is not the project's) with a
    remote.origin.url (so `git fetch --tags origin` never falls back to a local folder named origin). A folder that is not there (moved,
    another machine) is no error here: `saani auto on` warns and the run goes without it (present_reference_clones)."""
    if not cfg.reference_clones:
        return
    from .guard import git_dirs
    root, wt = cfg.root.resolve(), pathlib.Path(cfg.wt_dir).resolve()

    def holds(a, b):
        return a == b or a in b.parents

    def common(p):
        try:
            dirs = git_dirs(p)
        except (OSError, UnicodeDecodeError):
            return None
        return pathlib.Path(dirs[1]).resolve() if dirs else None
    own = common(root)
    for raw, path in zip(cfg.reference_clones, cfg.reference_clone_paths):
        where = f"{FILE}: [auto] reference_clones {raw!r}"
        if pathlib.Path(raw).is_absolute() or pathlib.PureWindowsPath(raw).drive or raw.startswith(("\\", "/")):
            raise SystemExit(f"{where}: give it relative to the project's main checkout (like ../upstream-lib)")
        if holds(path, root) or holds(root, path) or holds(path, wt) or holds(wt, path):
            raise SystemExit(f"{where}: must be outside the project and its worktrees folder ({path})")
        if not path.exists():
            continue                                         # missing here: a warning when a run starts, never a refusal
        if not path.is_dir() or not (path / ".git").exists():
            raise SystemExit(f"{where}: not a git clone (no .git in {path})")
        theirs = common(path)
        if theirs is None:
            raise SystemExit(f"{where}: its .git cannot be read ({path})")
        if own is not None and theirs == own:
            raise SystemExit(f"{where}: it is the project's own repository (a worktree of it), not an upstream's clone ({path})")
        url, problem = origin_url(path)
        if problem:
            cfg.reference_clone_problems[raw] = problem      # git cannot read it here: a warning at `saani auto on`, never a refusal
        elif not url:
            raise SystemExit(f"{where}: it has no remote.origin.url (git fetch --tags origin needs the upstream as origin) ({path})")


GIT_READ_SECONDS = 5


def origin_url(path):
    """(the clone's remote.origin.url or "", why git could not read the clone or ""). git must first read the repository (a "dubious
    ownership", a slow drive, no git: the problem, git's own words, short); then a missing key is "" with no problem."""
    def run(*args):
        return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=GIT_READ_SECONDS)

    def short(text):
        line = " ".join(text.split())
        return line[:160] + ("..." if len(line) > 160 else "")
    try:
        r = run("rev-parse", "--git-dir")
        if r.returncode != 0:
            return "", "git cannot read it: " + (short(r.stderr) or f"exit code {r.returncode}")
        r = run("config", "--get", "remote.origin.url")
    except subprocess.TimeoutExpired:
        return "", f"git did not answer within {GIT_READ_SECONDS} s"
    except (OSError, subprocess.SubprocessError) as e:
        return "", f"git could not run ({type(e).__name__})"
    if r.returncode == 0:
        return r.stdout.strip(), ""
    if r.returncode == 1 and not r.stderr.strip():
        return "", ""                                        # read fine, no such key: no origin
    return "", "git cannot read its remote.origin.url: " + (short(r.stderr) or f"exit code {r.returncode}")


def present_reference_clones(cfg):
    """(the reference clones usable on this machine, a warning naming the others and why, or ""): a missing folder, or one git could not
    read when saani.toml was read (cfg.reference_clone_problems)."""
    here, notes = [], []
    for raw, p in zip(cfg.reference_clones, cfg.reference_clone_paths):
        if not p.is_dir():
            notes.append(f"{raw}: not found from {cfg.root}")
        elif raw in cfg.reference_clone_problems:
            notes.append(f"{raw}: {cfg.reference_clone_problems[raw]}")
        else:
            here.append(p)
    warning = (f"warning: [auto] reference_clones {'; '.join(notes)}; this run goes without "
               f"{'it' if len(notes) == 1 else 'them'}") if notes else ""
    return here, warning


def main_checkout(start=None):
    """The main checkout of the git repository holding `start` (the first worktree), or None outside git."""
    r = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=start or os.getcwd(), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    for line in r.stdout.splitlines() if r.returncode == 0 else []:
        if line.startswith("worktree "):
            return pathlib.Path(line[9:])
    return None


def load(start=None):
    """The settings of the project holding `start`: its checkout's saani.toml (a worktree has it too), else the main checkout's."""
    here = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=start or os.getcwd(), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    main = main_checkout(start)
    if here.returncode != 0 or main is None:
        raise SystemExit("saani runs inside a git checkout of the project (no git repository here)")
    for folder in (pathlib.Path(here.stdout.strip()), main):
        path = folder / FILE
        if path.is_file():
            return from_toml(tomllib.loads(path.read_text(encoding="utf-8")), main, folder)
    raise SystemExit(f"no {FILE} at the project's root ({main}): copy examples/saani.toml from Saani and fill it (docs/CONFIG.md)")


_current = None


def current():
    global _current
    if _current is None:
        _current = load()
    return _current


def use(cfg):
    """Put these settings in place (tests, or a caller that loaded them itself)."""
    global _current
    _current = cfg
    return cfg
