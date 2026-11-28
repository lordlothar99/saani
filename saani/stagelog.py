"""The machine line of a stage change (docs/SAANI.md, "Issue statuses"; .github/COMMENT_KINDS.md). Standard library only.

GitHub's timeline records the labels of an issue with an actor, but the actor is always the owner (Saani uses the owner's `gh` login), and
it records no status change at all. So each comment Saani posts that changes a stage ends with one hidden line:

  <!-- saani:stage v=1 from=todo to=works status=In progress by=saani cmd=start run=2026-11-27_2036 -->

`from`, `to`: places of saani/profile.py (`from` is `?` when the step does not know it); `labels`: what was added (+) or removed (-);
`status`: the status set, if any; `by`: who (`saani`); `cmd`: the command; `run`: the auto run's id, if one is on. `line()` writes it, `read()`
reads the lines of an issue's comments back, in order, with their time. A line that no longer parses (the owner edited the comment) is
ignored with a warning.
"""
import collections
import re
import sys
import urllib.parse

from . import profile

VERSION = 1
SUPPORTED = (1,)
UNKNOWN = "?"                                   # `from` when the step does not know the place the issue left
REQUIRED = ("v", "to", "by", "cmd")
KEYS = ("v", "from", "to", "labels", "status", "by", "cmd", "run")
TAIL = re.compile(r"^<!--[ \t]*saani:stage[ \t]+([^\n]*?)[ \t]*-->\Z", re.M)       # the machine line is the last line of the comment
LOOKS = re.compile(r"^<!--[ \t]*saani:stage\b", re.M)                              # a line that was meant to be one
PAIR = re.compile(r"(\w+)=(.*?)(?=\s+\w+=|\s*$)", re.S)
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")                                      # the authorAssociation of a comment the log may be read from

# One parsed machine line: the comment's time, the places, the labels (["+in-dev", ...]), the status, who, the command, the run, the version.
Entry = collections.namedtuple("Entry", "time from_ to labels status by cmd run version")


def clean(value):
    """A value that cannot end the HTML comment or break the line: line breaks become a space; `%`, `>`, `=` and `--` are percent-encoded
    (`parse_line` decodes them), so a value round-trips as it is."""
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text.replace("%", "%25").replace(">", "%3E").replace("=", "%3D").replace("--", "-%2D")


def signed(add=None, remove=()):
    """[\"+label\", \"-label\", ...] from the label added (or None) and the labels removed (None entries dropped)."""
    return ([f"+{add}"] if add else []) + [f"-{r}" for r in remove if r]


def line(to, cmd, frm=UNKNOWN, labels=(), status=None, run=None, by="saani"):
    """The machine line. `to` and `frm` are place ids (`frm` may be `?`), `labels` signed names (see `signed`), `status` the status set."""
    if to not in profile.IDS or (frm != UNKNOWN and frm not in profile.IDS):
        raise ValueError(f"unknown place: from={frm} to={to} (one of {', '.join(profile.IDS)})")
    parts = [("v", VERSION), ("from", frm), ("to", to)]
    if labels:
        parts.append(("labels", ",".join(clean(x).replace(",", "%2C") for x in labels)))
    if status:
        parts.append(("status", clean(status)))
    parts += [("by", clean(by)), ("cmd", clean(cmd))]
    if run:
        parts.append(("run", clean(run)))
    return "<!-- saani:stage " + " ".join(f"{k}={v}" for k, v in parts) + " -->"


def parse_line(text):
    """The Entry fields of one machine line's inside (the text between `saani:stage` and `-->`), or a reason string when it does not parse."""
    raw = {k: v.strip() for k, v in PAIR.findall(text)}
    found = {k: (v if k == "labels" else urllib.parse.unquote(v)) for k, v in raw.items()}
    missing = [k for k in REQUIRED if not found.get(k)]
    if missing:
        return "missing " + ", ".join(missing)
    if not found["v"].isdigit() or int(found["v"]) not in SUPPORTED:
        return f"version {found['v']} is not one Saani reads (v={', '.join(map(str, SUPPORTED))})"
    frm, to = found.get("from") or UNKNOWN, found["to"]
    if to not in profile.IDS or (frm != UNKNOWN and frm not in profile.IDS):
        return f"unknown place (from={frm} to={to})"
    labels = [urllib.parse.unquote(x) for x in (found.get("labels") or "").split(",") if x]
    if any(x[0] not in "+-" or len(x) < 2 for x in labels):
        return f"labels {found.get('labels')!r} are not +name,-name"
    return {"from_": frm, "to": to, "labels": labels, "status": found.get("status") or None, "by": found["by"], "cmd": found["cmd"],
            "run": found.get("run") or None, "version": int(found["v"])}


def read(rows, warn=None):
    """The Entries of an issue's comments, in posting order. `rows`: gh's `comments` rows ({body, createdAt, authorAssociation}) or plain
    bodies (the caller has filtered them). Only the comments of the owner, a member or a collaborator are read: any GitHub user can comment a
    public repo. The machine line is the last line of the comment, so an example quoted in a code block is not one. A comment without a
    line is skipped; a line that does not parse is ignored and `warn(message)` says why (default: a line on stderr)."""
    warn = warn or (lambda message: print(message, file=sys.stderr))
    out = []
    for row in rows or []:
        if not isinstance(row, str) and row.get("authorAssociation") not in TRUSTED:
            continue
        body = (row if isinstance(row, str) else (row.get("body") or "")).rstrip()
        when = None if isinstance(row, str) else (row.get("createdAt") or row.get("created_at"))
        m = TAIL.search(body)
        if not m:
            outside = re.sub(r"```.*?```", "", body, flags=re.S)       # an example in a code block is a quotation, not a line
            looks = LOOKS.search(outside)
            if looks:                                               # meant as a line, but cut, or not at the end: the owner edited it
                warn(f"saani:stage line ignored (broken, or not the last line of the comment): {outside[looks.start():][:120]}")
            continue
        got = parse_line(m.group(1))
        if isinstance(got, str):
            warn(f"saani:stage line ignored ({got}): {m.group(0)[:120]}")
            continue
        out.append(Entry(time=when, **got))
    return out


def read_issue(number, io=None):
    """The Entries of issue `number` (one `gh issue view`), in order."""
    from . import comments
    io = io or comments.Direct()
    data = io.json("gh", "issue", "view", str(number), "--repo", comments.cfg().repo, "--json", "comments") or {}
    return read(data.get("comments"))
