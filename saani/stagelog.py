"""The machine line of a stage change (docs/SAANI.md, "Issue statuses"; .github/COMMENT_KINDS.md). Standard library only.

GitHub's timeline records the labels of an issue with an actor, but the actor is always the owner (Saani uses the owner's `gh` login), and
it records no status change at all. So each comment Saani posts that changes a stage ends with one hidden line:

  <!-- saani:stage v=1 from=todo to=works labels=+in-dev,-in-main status=In progress by=saani cmd=start run=2026-11-27_2036 -->

`from`, `to`: places of saani/profile.py (`from` is `?` when the step does not know it); `labels`: what was added (+) or removed (-);
`status`: the status set, if any; `by`: who (`saani`); `cmd`: the command; `run`: the auto run's id, if one is on. `line()` writes it, `read()`
reads the lines of an issue's comments back, in order, with their time. A line that no longer parses (the owner edited the comment) is
ignored with a warning.
"""
import collections
import re
import sys

from . import profile

VERSION = 1
SUPPORTED = (1,)
UNKNOWN = "?"                                   # `from` when the step does not know the place the issue left
REQUIRED = ("v", "to", "by", "cmd")
KEYS = ("v", "from", "to", "labels", "status", "by", "cmd", "run")
LINE = re.compile(r"<!--\s*saani:stage\s+(.*?)\s*-->", re.S)
PAIR = re.compile(r"(\w+)=(.*?)(?=\s+\w+=|\s*$)", re.S)

# One parsed machine line: the comment's time, the places, the labels (["+in-dev", ...]), the status, who, the command, the run, the version.
Entry = collections.namedtuple("Entry", "time from_ to labels status by cmd run version")


def clean(value):
    """A value that cannot end the HTML comment or break the line: no `--`, `>`, `=` or line break."""
    text = re.sub(r"\s+", " ", str(value)).strip()
    return re.sub(r"-{2,}", "-", text).replace(">", "").replace("=", ":")


def signed(add=None, remove=()):
    """[\"+label\", \"-label\", ...] from the label added (or None) and the labels removed (None entries dropped)."""
    return ([f"+{add}"] if add else []) + [f"-{r}" for r in remove if r]


def line(to, cmd, frm=UNKNOWN, labels=(), status=None, run=None, by="saani"):
    """The machine line. `to` and `frm` are place ids (`frm` may be `?`), `labels` signed names (see `signed`), `status` the status set."""
    if to not in profile.IDS or (frm != UNKNOWN and frm not in profile.IDS):
        raise ValueError(f"unknown place: from={frm} to={to} (one of {', '.join(profile.IDS)})")
    parts = [("v", VERSION), ("from", frm), ("to", to)]
    if labels:
        parts.append(("labels", ",".join(clean(x) for x in labels)))
    if status:
        parts.append(("status", clean(status)))
    parts += [("by", clean(by)), ("cmd", clean(cmd))]
    if run:
        parts.append(("run", clean(run)))
    return "<!-- saani:stage " + " ".join(f"{k}={v}" for k, v in parts) + " -->"


def parse_line(text):
    """The Entry fields of one machine line's inside (the text between `saani:stage` and `-->`), or a reason string when it does not parse."""
    found = {k: v.strip() for k, v in PAIR.findall(text)}
    missing = [k for k in REQUIRED if not found.get(k)]
    if missing:
        return "missing " + ", ".join(missing)
    if not found["v"].isdigit() or int(found["v"]) not in SUPPORTED:
        return f"version {found['v']} is not one Saani reads (v={', '.join(map(str, SUPPORTED))})"
    frm, to = found.get("from") or UNKNOWN, found["to"]
    if to not in profile.IDS or (frm != UNKNOWN and frm not in profile.IDS):
        return f"unknown place (from={frm} to={to})"
    labels = [x for x in (found.get("labels") or "").split(",") if x]
    if any(x[0] not in "+-" or len(x) < 2 for x in labels):
        return f"labels {found.get('labels')!r} are not +name,-name"
    return {"from_": frm, "to": to, "labels": labels, "status": found.get("status") or None, "by": found["by"], "cmd": found["cmd"],
            "run": found.get("run") or None, "version": int(found["v"])}


def read(rows, warn=None):
    """The Entries of an issue's comments, in posting order. `rows`: gh's `comments` rows ({body, createdAt}) or plain bodies. A comment
    without a machine line is skipped; one whose line does not parse is ignored and `warn(message)` says why (default: a line on stderr)."""
    warn = warn or (lambda message: print(message, file=sys.stderr))
    out = []
    for row in rows or []:
        body = row if isinstance(row, str) else (row.get("body") or "")
        when = None if isinstance(row, str) else (row.get("createdAt") or row.get("created_at"))
        matches = list(LINE.finditer(body))
        for m in matches:
            got = parse_line(m.group(1))
            if isinstance(got, str):
                warn(f"saani:stage line ignored ({got}): {m.group(0)[:120]}")
                continue
            out.append(Entry(time=when, **got))
        if body.count("saani:stage") > len(matches):          # a line the owner edited so that it is no longer a comment
            warn(f"saani:stage line ignored (broken, not closed by -->): {body[body.index('saani:stage'):][:120]}")
    return out


def read_issue(number, io=None):
    """The Entries of issue `number` (one `gh issue view`), in order."""
    from . import comments
    io = io or comments.Direct()
    data = io.json("gh", "issue", "view", str(number), "--repo", comments.cfg().repo, "--json", "comments") or {}
    return read(data.get("comments"))
