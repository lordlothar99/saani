"""Status comments (.github/COMMENT_KINDS.md): one comment per status change on an issue, and the label change that goes with it.

  saani comment <n> <kind> [--text TEXT | --body-file PATH] [--field KEY=VALUE ...] [--dry-run]

A comment of a kind in STATUS_STEP also moves the issue's GitHub status forward (saani/status.py). A comment is its heading, then the fields as a one-row Markdown table (the keys are the header), then the text. `start`, `land`,
`ci pr` and `ci merged` post theirs with `post()`. Standard library only; `gh` is the only thing it talks to, through `Direct` (or
the `io` a caller hands in: ci.py's `Run`, which has the same `json` and `write`).
"""
import json
import re
import subprocess

from . import config, profile, stagelog, status

# kind: (heading, label key to add, label key to remove)
KINDS = {
    "started": ("### ▶ Started", None, None),
    "review": ("### 🔎 In review", None, None),
    "blocked": ("### ⛔ Blocked", None, None),
    "question": ("### ❓ Question", "answer", None),
    "progress": ("### ⚙ Progress", None, None),
    "on-dev": ("### ✅ On dev", None, None),
    "in-pr": ("### 📦 In PR", None, None),
    "on-main": ("### 🚀 On main", None, None),
    "deployed": ("### ✔ Deployed", None, None),
    "linked": ("### 🔗 Linked", None, None),
    "stage": ("### ↪ Stage", None, None),            # a status change alone: no other comment would say it (`status sync --apply`)
    "fix": ("### 🛠 Fix", None, None),                # `saani doctor --fix` sets an issue's labels and status right (saani/history.py)
}
# kind: (place left, place reached, command) of the stage change the kind reports: the comment ends with its machine line (saani/stagelog.py).
# A kind that is not here (progress, blocked, linked) changes no stage; `stage` is told its places by the caller (`post(stage=...)`).
STAGE = {
    "started": ("todo", "works", "start"),
    "review": ("works", "works", "comment review"),
    "question": (stagelog.UNKNOWN, "you", "comment question"),
    "on-dev": ("yard", "depot", "land"),
    "in-pr": ("depot", "tower", "ci pr"),
    "on-main": ("tower", "pad", "ci merged"),
    "deployed": ("pad", "citadel", "deploy"),
}
# kind: the place a comment of that kind says the issue reached; its label change is that place's arrival (saani/profile.py): On dev ->
# Caravan Depot (in-dev added), On main -> Launch Pad (in-main added, in-dev removed)
ARRIVES = {"on-dev": "depot", "on-main": "pad"}

# kind: the GitHub issue status step it moves the issue to (saani/status.py), only forward; the others leave the status alone.
# Deploy needs none: the merge of the release pull request closes the issue (`Closes #n`), which sets Done.
STATUS_STEP = {"started": "started", "review": "review", "on-dev": "review", "on-main": "review"}
GH_TIMEOUT = 120                     # seconds: a stalled gh never hangs a command


def cfg():
    return config.current()


def render(kind, fields=None, text=""):
    """The comment: heading, the fields as a one-row table, the text."""
    lines = [KINDS[kind][0]]
    if fields:
        cell = lambda v: str(v).replace("|", "\\|").replace("\n", " ")  # noqa: E731
        lines += ["| " + " | ".join(cell(k) for k in fields) + " |", "|" + "---|" * len(fields),
                  "| " + " | ".join(cell(v) for v in fields.values()) + " |"]
    if text:
        lines += [""] if fields else []
        lines.append(text)
    return "\n".join(lines)


def label_changes(kind):
    """(label to add or None, [labels to remove]) for the kind, named as the project's `[issues] labels` has them: the arrival at the place
    the kind reports (ARRIVES), else the kind's own label."""
    labels = cfg().labels
    if kind in ARRIVES:
        add, remove = profile.arrival(ARRIVES[kind])
    else:
        _, add, one = KINDS[kind]
        remove = [one] if one else []
    return (labels.get(add) if add else None), [labels.get(k) for k in remove]


def run_id():
    """The id of the auto run that is on, or None (never an error)."""
    try:
        from . import auto
        return (auto.read_record() or {}).get("id")
    except (Exception, SystemExit):
        return None


def machine_line(kind, stage=None, cmd=None, number=None, io=None):
    """The hidden machine line (saani/stagelog.py) of a comment of `kind` on issue `number`, or None when the kind changes no stage (or
    the line cannot be written: that only warns). The labels are the kind's label change; the status is the one the step will set
    (`status.planned`, a read of the issue's current status through `io`), left out when nothing will move: statuses off or unreadable, the
    issue already at or past the step. `stage`: {from, to, labels (signed names), status} overrides what the caller knows better; `cmd`:
    the command (default: the one that posts the kind)."""
    base = STAGE.get(kind)
    if not base and not stage:
        return None
    frm, to, default_cmd = base or (stagelog.UNKNOWN, None, kind)
    stage = stage or {}
    add, remove = label_changes(kind)
    step = STATUS_STEP.get(kind)
    will_set = status.planned(number, step, io) if step and number is not None else None
    to, frm = stage.get("to", to), stage.get("from", frm)
    labels, set_status = stage.get("labels", stagelog.signed(add, remove)), stage.get("status", will_set)
    if frm == to and not labels and not set_status:               # nothing moved: no line
        return None
    try:
        return stagelog.line(to, cmd or default_cmd, frm, labels, set_status, run_id())
    except ValueError as e:                                       # never undo the step the comment reports
        print(f"warning: no stage line on the comment of #{number} ({e})")
        return None


def parse_fields(pairs):
    """{key: value} from `KEY=VALUE` strings, in order."""
    fields = {}
    for pair in pairs or []:
        key, sep, value = pair.partition("=")
        if not sep or not key.strip():
            raise SystemExit(f"--field {pair!r}: use KEY=VALUE")
        fields[key.strip()] = value.strip()
    return fields


class Direct:
    """gh run for real (or printed, in a dry run). A failing or missing gh stops with a SystemExit that says why."""

    def __init__(self, dry=False):
        self.dry = dry

    def read(self, *cmd):
        try:
            r = subprocess.run(list(cmd), cwd=cfg().root, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL,
                               timeout=GH_TIMEOUT)
        except OSError as e:
            raise SystemExit(f"cannot run {cmd[0]}: {e}")
        except subprocess.TimeoutExpired:
            raise SystemExit(f"{' '.join(cmd[:3])} took more than {GH_TIMEOUT} s")
        if r.returncode:
            raise SystemExit("failed: " + " ".join(cmd[:4]) + "\n" + (getattr(r, "stderr", "") or "").strip())
        return (getattr(r, "stdout", "") or "").strip()

    def json(self, *cmd):
        out = self.read(*cmd)
        return json.loads(out) if out else None

    def write(self, *cmd):
        if self.dry:
            print("dry-run: " + " ".join(cmd))
            return ""
        return self.read(*cmd)


def issue_state(number, io=None):
    """({labels}, [comment bodies]) of the issue, in one read."""
    io = io or Direct()
    data = io.json("gh", "issue", "view", str(number), "--repo", cfg().repo, "--json", "labels,comments") or {}
    return ({x.get("name") for x in data.get("labels") or []}, [c.get("body") or "" for c in data.get("comments") or []])


def has_comment(bodies, kind, needle):
    """True when one of the comment bodies has the kind's heading and `needle` (a pull request as `#12`, not as a prefix of `#120`)."""
    pattern = re.compile(re.escape(needle) + r"(?!\d)")
    return any(KINDS[kind][0] in b and pattern.search(b) for b in bodies)


TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")   # the authorAssociation of a comment a decision may come from


def trusted_bodies(rows):
    """The bodies of the comments (gh's `comments` rows, in posting order) written by the repo's owner or a collaborator: any GitHub user can
    comment a public repo, and a decision is passed on to coders, so the others' comments are never read as decisions."""
    return [r.get("body") or "" for r in rows or [] if r.get("authorAssociation") in TRUSTED]


def decision_of(bodies):
    """The text of the latest `Decision` of an issue (#102): the last Progress comment (bodies are in posting order) whose one-row table has
    a `Decision` column (`saani comment <n> progress --field Decision=<text>`), None when there is none or its cell is empty."""
    found = None
    heading = KINDS["progress"][0]
    for body in bodies:
        lines = body.splitlines()
        if not lines or lines[0].strip() != heading or len(lines) < 3:
            continue
        split = lambda line: [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]]  # noqa: E731
        head, row = split(lines[1]), split(lines[3] if len(lines) > 3 else "")
        if "Decision" in head and len(row) == len(head) and row[head.index("Decision")]:
            found = row[head.index("Decision")]
    return found


def apply_labels(number, kind, io=None):
    """The kind's label change, one `gh issue edit` (nothing when the kind has none)."""
    add, remove = label_changes(kind)
    if add or remove:
        cmd = ["gh", "issue", "edit", str(number), "--repo", cfg().repo]
        for label in remove:
            cmd += ["--remove-label", label]
        if add:
            cmd += ["--add-label", add]
        (io or Direct()).write(*cmd)


def post(number, kind, fields=None, text="", io=None, labels=True, once=None, needs=None, stage=None, cmd=None):
    """Comment issue `number` with a comment of `kind`, then apply the kind's label change (`labels=False`: the caller did).
    `once`: a needle; nothing is posted (False returned) when a comment of the issue already has the heading and the needle.
    `needs`: label names; nothing is posted unless the issue carries one of them. Both share one read of the issue.
    A kind that changes a stage ends with its machine line (`machine_line`; `stage` and `cmd` as there), also in a dry run.
    Returns True when posted. A refusal by gh raises SystemExit."""
    io = io or Direct()
    if once or needs:
        have, bodies = issue_state(number, io)
        if (needs and not have & set(needs)) or (once and has_comment(bodies, kind, once)):
            return False
    body = render(kind, fields, text)
    mark = machine_line(kind, stage, cmd, number, io)
    io.write("gh", "issue", "comment", str(number), "--repo", cfg().repo, "--body", body + "\n\n" + mark if mark else body)
    if labels:
        apply_labels(number, kind, io)
    if kind in STATUS_STEP:
        status.advance(number, STATUS_STEP[kind], io)
    if kind not in ("on-dev", "fix") and not getattr(io, "dry", False):      # a landing is journaled by `saani land`, a fix by `saani doctor --fix`
        from . import auto
        auto.journal(number, kind)
    return True


def try_post(number, kind, fields=None, text="", io=None, **kw):
    """`post`, but a refusal only prints a warning: a status comment never undoes the work it reports. True when posted."""
    try:
        return post(number, kind, fields, text, io, **kw)
    except SystemExit as e:
        print(f"could not comment #{number} ({KINDS[kind][0].split(' ', 1)[1]}): {e}")
        return False


def review_fields(fields, issue, worktree):
    """The fields of a `review` comment plus the record of the review cache (saani/review.py): the commit at HEAD of the issue's worktree
    (`--worktree`, else the worktree of the issue's branch) and the hash of its whole diff. A given field wins; no worktree found: the
    fields as they are (a review comment without a record). A `Criteria` field (the verdict counts of the acceptance criteria, key in any case) is checked, and
    that comment records no commit and no diff hash."""
    from . import review
    keys = [k for k in fields if k.lower() == review.CRITERIA.lower()]
    if len(keys) > 1:
        raise SystemExit(f"more than one --field {review.CRITERIA} ({', '.join(keys)}): give the reviewer's one line")
    for key in keys:
        review.check_criteria(fields[key])
        fields = {(review.CRITERIA if k == key else k): v for k, v in fields.items()}
        return fields                    # the verdict, not the start of a review: it records no commit and no diff hash
    cwd = review.worktree_of(issue, worktree)
    return {**review.record_fields(cwd), **fields} if cwd else fields


def read_body_file(path):
    """The text of `--body-file` (UTF-8, a BOM stripped); a missing or unreadable file stops the command with a message, nothing posted."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise SystemExit(f"cannot read --body-file {path}: {e}")


def cmd_comment(args):
    body_file = getattr(args, "body_file", None)
    if body_file is not None and args.text is not None:
        raise SystemExit("give --text or --body-file, not both")
    text = read_body_file(body_file) if body_file is not None else args.text
    if args.kind == "review":
        from . import review
        given = [p.partition("=")[0].strip() for p in args.field or [] if p.partition("=")[0].strip().lower() == review.CRITERIA.lower()]
        if len(given) > 1:        # counted before parse_fields folds a repeated key: nothing is posted
            raise SystemExit(f"more than one --field {review.CRITERIA} ({', '.join(given)}): give the reviewer's one line")
    fields = parse_fields(args.field)
    worktree = getattr(args, "worktree", None)
    if worktree and args.kind != "review":
        raise SystemExit("--worktree is for the review kind only (it names the worktree whose commit the comment records)")
    if args.kind == "review":
        fields = review_fields(fields, args.issue, worktree)
    post(args.issue, args.kind, fields, text or "", Direct(args.dry_run), cmd=f"comment {args.kind}")
    if args.kind == "review" and review.CRITERIA not in fields:      # a verdict is not the start of a review: no model line, no second read of the issue
        from . import review
        print(review.model_line(review.worktree_of(args.issue, worktree), issue_state(args.issue)[0]))
    return 0


def add_parsers(sub):
    p = sub.add_parser("comment", help="comment an issue with a status kind (.github/COMMENT_KINDS.md) and set its label")
    p.add_argument("issue", type=int)
    p.add_argument("kind", choices=[k for k in KINDS if k not in ("stage", "fix")])      # `stage` is posted by `status sync`, `fix` by `doctor --fix`: with their places
    p.add_argument("--text", help="the body, under the fields")
    p.add_argument("--body-file", metavar="PATH", help="the body read from a UTF-8 file, instead of --text (safe for a long, multi-line body)")
    p.add_argument("--field", action="append", metavar="KEY=VALUE", help="a column of the one-row table (repeatable)")
    p.add_argument("--worktree", help="review only: the worktree whose HEAD and diff hash the comment records (saani review diff reads them)")
    p.add_argument("--dry-run", action="store_true", help="print the gh commands, post nothing")
    p.set_defaults(run=cmd_comment)
