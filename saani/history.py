"""The history of an issue says where its path went wrong, and `saani doctor --fix` sets its profile right (docs/SAANI.md, "Where an
issue's path went wrong"). Standard library only.

The diagnosis reads three histories in time order:
  - GitHub's timeline (labels, close and reopen, milestone, the commits that reference the issue): `timeline_events`;
  - the comments: the machine lines of saani/stagelog.py, and for an older issue (no machine line) the comment's heading, which says the
    same thing less exactly: `comment_events`;
  - git: the commits `refs #n` on the integration and production branches, and the release pull requests that listed the issue.
`attribute` says who did each change. A label event of the timeline is Saani's when a machine line (or an older comment's heading) of the
issue names that label within WINDOW seconds, else the owner's (or another tool's); an issue closed by a commit is closed by the release
merge. GitHub records no status change, so a status is the owner's when it differs from the last status Saani logged. `diagnose` says,
in plain words, where the path went wrong.

The fix (`plan`, decided by the owner on 2026-11-28): the owner's latest manual change wins, the other signals are aligned with it, and what
is left follows the place's order of trust (saani/profile.py). It sets labels and the status only: it never reopens a closed issue, never
closes an open one, never changes a milestone, never adds a label git does not back (`in-main` is never added: the git signal for
production is not read). When the plan would leave the profile contradictory, or the owner's manual changes cannot be put in order, the
issue is left as it is and commented as a question with both readings and a recommendation. `apply` writes: the labels, then the status
(the labels put back when the status is refused), then one comment with the diagnosis, the change, the machine line (`by=saani cmd=fix`)
and how to undo it. A dry run prints it all and writes nothing.
"""
import collections
import dataclasses
import datetime
import json
import re

from . import comments, config, doctor, profile, stagelog
from . import status as issue_status

WINDOW = 120                                   # seconds between a timeline event and the machine line (or heading) that explains it
STAGE = ("in_dev", "in_main")
# the status a place expects when the one it has is not accepted (an open issue only; never done, never closed)
STATUS_OF_PLACE = {"backlog": "backlog", "todo": "todo", "works": "started", "depot": "review", "tower": "review", "pad": "review",
                   "archive": "review"}
MARK = "Profile question (saani doctor)"       # the needle of the question comment: asked once per issue

Plan = collections.namedtuple("Plan", "add remove step reason place_before place_after left")
Diagnosis = collections.namedtuple("Diagnosis", "events anchors anchor text")


def cfg():
    return config.current()


def labels_of(c=None):
    c = c or cfg()
    return {**config.Config().labels, **(c.labels or {})}


def moment(text):
    """A datetime from GitHub's ISO time, or None."""
    try:
        return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def day(text):
    return str(text)[:10] if text else "an unknown date"


# ---------------------------------------------------------------- the three histories

def timeline_events(raw):
    """Events {time, kind, name, by, cmd, legacy, source} from GitHub's timeline items (`event`, `created_at`, `label`, `commit_id`...).
    `kind`: label+, label-, closed, reopened, milestone, referenced (a commit that names the issue). `by` is filled in by `attribute`."""
    out = []
    for r in raw or []:
        ev, when = r.get("event"), r.get("created_at") or r.get("time")
        base = {"time": when, "by": None, "cmd": None, "legacy": False, "source": "timeline", "name": None}
        if ev in ("labeled", "unlabeled"):
            name = r.get("label") if isinstance(r.get("label"), str) else (r.get("label") or {}).get("name")
            out.append({**base, "kind": "label+" if ev == "labeled" else "label-", "name": name})
        elif ev == "closed":
            out.append({**base, "kind": "closed", "name": r.get("state_reason") or "completed", "commit": r.get("commit_id")})
        elif ev == "reopened":
            out.append({**base, "kind": "reopened"})
        elif ev in ("milestoned", "demilestoned"):
            title = r.get("milestone") if isinstance(r.get("milestone"), str) else (r.get("milestone") or {}).get("title")
            out.append({**base, "kind": "milestone", "name": f"{'+' if ev == 'milestoned' else '-'}{title}"})
        elif ev == "referenced" and r.get("commit_id"):
            out.append({**base, "kind": "referenced", "name": str(r["commit_id"])[:7]})
    return out


def legacy_labels(kind, lab):
    """The signed label names an older comment of `kind` (no machine line) stood for: its heading's label change."""
    if kind in comments.ARRIVES:
        add, remove = profile.arrival(comments.ARRIVES[kind])
        return stagelog.signed(lab[add] if add else None, [lab[k] for k in remove])
    if kind == "question":
        return stagelog.signed(lab["answer"])
    return []


def comment_events(rows, c=None):
    """The Saani lines of an issue's comments, in order: {time, kind: "saani", cmd, labels (signed), status, to, legacy}. A comment with a
    machine line is read as it says; an older trusted comment with only a heading (a kind of comments.KINDS that changes a label or a
    stage) is `legacy`: its label change is the heading's. Only the owner's, a member's or a collaborator's comments are read."""
    c = c or cfg()
    lab = labels_of(c)
    rows = [r for r in rows or [] if not isinstance(r, dict) or r.get("authorAssociation") in stagelog.TRUSTED]
    out = [{"time": e.time, "kind": "saani", "cmd": e.cmd, "labels": list(e.labels), "status": e.status, "to": e.to, "by": e.by,
            "legacy": False, "source": "comment"} for e in stagelog.read(rows, warn=lambda m: None)]
    have = {e["time"] for e in out}
    heading = {v[0]: k for k, v in comments.KINDS.items()}
    for r in rows:
        if not isinstance(r, dict) or r.get("createdAt") in have:
            continue
        first = (r.get("body") or "").strip().splitlines()[:1]
        kind = heading.get(first[0].strip()) if first else None
        if kind in comments.STAGE or kind in comments.ARRIVES:
            out.append({"time": r.get("createdAt"), "kind": "saani", "cmd": f"comment {kind}", "labels": legacy_labels(kind, lab),
                        "status": None, "to": (comments.STAGE.get(kind) or (None, None))[1], "by": "saani", "legacy": True, "source": "comment"})
    return sorted(out, key=lambda e: e["time"] or "")


def git_events(commits, prs=()):
    """Events from git: `commits` [{time, branch ("integration" | "production"), subject}] that say `refs #n`, `prs` [{number, time}] the
    release pull requests that listed the issue."""
    out = [{"time": x.get("time"), "kind": "commit", "name": x.get("branch"), "by": None, "cmd": None, "legacy": False, "source": "git",
            "subject": x.get("subject", "")} for x in commits or []]
    out += [{"time": p.get("time"), "kind": "release-pr", "name": f"#{p.get('number')}", "by": None, "cmd": None, "legacy": False, "source": "git"}
            for p in prs or []]
    return out


def attribute(timeline, lines, window=WINDOW):
    """The timeline's events with `by` set: "saani" (and the command) when a Saani line names the label within `window` seconds, "merge" for
    an issue closed by a commit (the release merge's `Closes #n`), else "owner". Each line explains one event only. Returns all events
    (timeline, Saani lines, git ones are added by the caller) sorted by time."""
    free = [{**e, "left": list(e["labels"])} for e in lines]       # a line explains each label it names, once
    out = []
    for e in timeline:
        e = dict(e)
        if e["kind"] in ("label+", "label-"):
            want = ("+" if e["kind"] == "label+" else "-") + (e["name"] or "")
            when = moment(e["time"])
            for ln in free:
                got = moment(ln["time"])
                if want in ln["left"] and when and got and abs((when - got).total_seconds()) <= window:
                    e.update(by="saani", cmd=ln["cmd"], legacy=ln["legacy"])
                    ln["left"].remove(want)
                    break
            else:
                e["by"] = "owner"
        elif e["kind"] == "closed":
            e["by"] = "merge" if e.get("commit") else "owner"
        elif e["kind"] in ("reopened", "milestone"):
            e["by"] = "owner"
        out.append(e)
    return sorted(out, key=lambda e: e["time"] or "")


def status_change(issue_status_name, lines, closed=False, category=None):
    """The event of a status moved by hand: the status the issue has differs from the last one Saani logged (GitHub records no status
    change). {time: None, after: the time of that Saani line, name: the status now, was: the logged one}; None when it agrees, when Saani
    logged no status (an older issue: nothing to compare with), or when the issue is closed and the status is the one closing sets (Done,
    Not planned, Duplicate: GitHub sets it, the owner did not move it)."""
    logged = [ln for ln in lines if ln.get("status")]
    if not logged or not issue_status_name:
        return None
    if closed and (category in issue_status.CLOSED or (issue_status_name or "").casefold() in ("done", "not planned", "duplicate")):
        return None
    last = logged[-1]
    if (last["status"] or "").casefold() == issue_status_name.casefold():
        return None
    return {"time": None, "after": last["time"], "kind": "status", "name": issue_status_name, "was": last["status"], "by": "owner", "cmd": None,
            "legacy": False, "source": "log"}



def utc(when):
    """An ISO time with an offset (git's %cI, `2026-11-28T21:05:00+01:00`) as GitHub writes times (`2026-11-28T20:05:00Z`), so the
    events of the three sources sort and compare as text; a time that does not parse is kept as it is."""
    try:
        t = datetime.datetime.fromisoformat(when.replace("Z", "+00:00"))
    except ValueError:
        return when
    if t.tzinfo is None:
        return when
    return t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

# ---------------------------------------------------------------- the diagnosis

def manual_anchors(events, lines, state, status_event, c=None):
    """{signal: time} of the owner's changes that still stand: "labels" (an owner label change after the last Saani line that names a label),
    "state" (the issue is closed, and the owner closed it; or it is open, and the owner reopened it), "status" (moved by hand: untimed)."""
    out = {}
    lab = labels_of(c)
    last_label_line = max([ln["time"] or "" for ln in lines if ln["labels"]] or [""])
    own = [e for e in events if e["by"] == "owner" and e["kind"] in ("label+", "label-") and (e["time"] or "") > last_label_line
           and e["name"] in (set(lab.values()) - {lab["idea"]})]
    if own:
        out["labels"] = own[-1]["time"]
    shut = [e for e in events if e["kind"] in ("closed", "reopened")]
    if shut and ((state != "open" and shut[-1]["kind"] == "closed" and shut[-1]["by"] == "owner") or
                 (state == "open" and shut[-1]["kind"] == "reopened")):
        out["state"] = shut[-1]["time"]
    if status_event:
        out["status"] = None
    return out


def anchor_of(anchors):
    """The owner's latest manual change: "labels", "state" or "status", None when there is none, "ambiguous" when a status moved by hand
    (no time) stands next to another manual change: the order of the two is not known."""
    if not anchors:
        return None
    if len(anchors) == 1:
        return next(iter(anchors))
    if "status" in anchors:
        return "ambiguous"
    return max(anchors, key=lambda s: anchors[s] or "")


def by_words(e):
    if e["by"] == "saani":
        return f"by `saani {e['cmd']}`" + (" (an older comment: no machine line)" if e.get("legacy") else "")
    return {"owner": "by the owner", "merge": "by the release merge"}.get(e["by"], "")


def narrative(events, lines, n, c=None):
    """The steps of the path in time order, in words: the stage labels, the close and reopen, the first commit on each branch (and whether
    Saani's land or merge line explains it), the status moved by hand."""
    c = c or cfg()
    lab = labels_of(c)
    stage = {lab[k]: k for k in STAGE}
    names = profile.names(c)
    steps, seen = [], set()
    for e in events:
        k, d = e["kind"], day(e["time"])
        if k in ("label+", "label-") and e["name"] in stage:
            verb = "set" if k == "label+" else "removed"
            steps.append(f"`{e['name']}` {verb} {by_words(e)} on {d}".replace("  ", " "))
        elif k == "closed":
            steps.append(f"closed {by_words(e)}{' by hand' if e['by'] == 'owner' else ''} on {d}")
        elif k == "reopened":
            steps.append(f"reopened by the owner on {d}")
        elif k == "commit" and e["name"] not in seen:
            seen.add(e["name"])
            on = names["int"] if e["name"] == "integration" else names["prod"]
            wanted = "land" if e["name"] == "integration" else "ci merged"
            ours = any(ln["cmd"] == wanted or (ln["legacy"] and ln["to"] == ("depot" if e["name"] == "integration" else "pad")) for ln in lines)
            steps.append(f"commits `refs #{n}` on {on} on {d}" + ("" if ours else f", with no `saani {wanted}` line (outside Saani)"))
        elif k == "status":
            steps.append(f"status moved by hand to {e['name']} after Saani set {e['was']} on {day(e['after'])}")
    return steps


def flaws(issue, signals, events, lines, problems, c=None):
    """Where the path went wrong, in words, from the attributed events and the doctor's problems."""
    c = c or cfg()
    lab = labels_of(c)
    n = profile.names(c)
    have = set(issue.get("labels") or [])
    out = []
    shut = [e for e in events if e["kind"] == "closed"]
    if signals.get("state") != "open" and shut and shut[-1]["by"] == "owner":
        for k in STAGE:
            if lab[k] in have and any(f"closed, yet labelled {n[k]}" in p for p in problems):
                out.append(f"{n[k]} never removed")
    gone = [e for e in events if e["kind"] == "label-" and e["by"] == "owner" and e["name"] in (lab["in_dev"], lab["in_main"])]
    if gone and signals.get("git") == "integration" and signals.get("labels") == "none":
        out.append(f"`{gone[-1]['name']}` removed by hand while its commits are still on the integration branch")
    if any(e["kind"] == "status" for e in events):
        out.append("a status moved by hand that its labels and commits do not back")
    if signals.get("git") == "integration" and not any(ln["cmd"] == "land" or (ln["legacy"] and ln["to"] == "depot") for ln in lines):
        out.append("landed outside Saani (no `saani land` line)")
    if signals.get("git") == "integration" and lab["in_dev"] not in have and not gone and signals.get("state") == "open":
        out.append(f"{n['in_dev']} never set")
    return out


def diagnose(issue, signals, history, problems, c=None):
    """The Diagnosis of an issue: `history` {timeline, comments, commits, prs} as read (`read_history`), `problems` the doctor's words for the
    issue. `events`: the attributed events, in order; `anchors`: {signal: time} of the owner's manual changes still standing; `anchor`:
    the latest one (anchor_of); `text`: the path and where it went wrong, in plain words."""
    c = c or cfg()
    lines = comment_events(history.get("comments"), c)
    got = attribute(timeline_events(history.get("timeline")), lines)
    status = issue.get("status") or {}
    moved = status_change(status.get("name"), lines, signals.get("state") != "open", status.get("category"))
    events = sorted(got + git_events(history.get("commits"), history.get("prs")), key=lambda e: e["time"] or "")
    if moved:                                              # untimed: it stands after the Saani line it differs from
        pos = next((i for i, e in enumerate(events) if (e["time"] or "") > (moved["after"] or "")), len(events))
        events.insert(pos, moved)
    anchors = manual_anchors(events, lines, signals.get("state"), moved, c)
    steps = narrative(events, lines, issue.get("number"), c)
    bad = flaws(issue, signals, events, lines, problems, c)
    if not problems:
        text = "the path is clean" + (": " + "; ".join(steps) if steps else "")
    else:
        text = ("; ".join(steps) if steps else "no stage change is recorded") + ("; where it went wrong: " + ", ".join(bad) if bad else
                                                                                  "; where it went wrong: " + "; ".join(problems))
    return Diagnosis(events, anchors, anchor_of(anchors), text[0:1].upper() + text[1:] + ".")


# ---------------------------------------------------------------- the fix

def stage_names(have, lab):
    return [lab[k] for k in STAGE if lab[k] in have]


def settle(issue, signals, order, statuses, anchor, c=None):
    """A Plan for an open or closed issue when the signals are trusted in `order` (a tuple of signals); the field of the `anchor` (the owner's
    latest change) is never touched. Pure: nothing is read or written."""
    c = c or cfg()
    lab = labels_of(c)
    have = set(issue.get("labels") or [])
    cc = dataclasses.replace(c, trust=tuple(order), trust_by_place={})
    found = profile.resolve(signals, cc)
    if found is None:
        return Plan([], [], None, "an idea is off the map", None, None, [])
    before = profile.resolve(signals, c).place
    statuses_on = signals.get("status") is not None
    place, add, remove, step = found.place, [], [], None
    expected = profile.cell(place, "labels", cc, statuses_on)
    if anchor != "labels" and expected is not profile.ANY:
        cur = signals.get("labels")
        target = cur if cur in expected else expected[0]
        if target == "in_dev" and signals.get("git") != "integration":
            target = None                                         # no label is added that git does not back
        elif target == "in_main":
            target = None if cur != "in_main" else target       # `in-main` is never added: the production signal is not read
        if target is not None:
            final = {lab[target]} if target != "none" else set()
            add = sorted(final - have)
            remove = [x for x in stage_names(have, lab) if x not in final]
    if (anchor != "status" and signals.get("state") == "open" and signals.get("status") is not None and place in STATUS_OF_PLACE
            and not profile.accepts(place, "status", signals["status"], cc, statuses_on)):
        want = STATUS_OF_PLACE[place]
        if issue_status.resolve(want, statuses):
            step = want
    after_labels = (have - set(remove)) | set(add)
    after_issue = {**issue, "labels": sorted(after_labels)}
    after = {**signals, "labels": "in_main" if lab["in_main"] in after_labels else "in_dev" if lab["in_dev"] in after_labels else "none"}
    if step:
        after["status"] = step
        after_issue["status"] = {"name": step, "category": None}
    left = doctor.problems(after_issue, after, profile.resolve(after, c), c)
    placed = profile.resolve(after, c).place
    return Plan(add, remove, step, None, before, placed, left)


def words_of(plan, statuses=None):
    """One reading in words: the change, the place it leads to, and what is still wrong."""
    parts = [f"add `{x}`" for x in plan.add] + [f"remove `{x}`" for x in plan.remove]
    if plan.step:
        parts.append(f"status {(issue_status.resolve(plan.step, statuses) or {}).get('name', plan.step)}")
    change = ", ".join(parts) or "change nothing"
    where = profile.NAME.get(plan.place_after, "off the map")
    return f"{change} (it then sits in {where}" + (f"; still wrong: {'; '.join(plan.left)}" if plan.left else "; nothing left wrong") + ")"


def question(issue, signals, diag, statuses, c=None):
    """(text, recommendation) for an issue the order cannot settle: both readings and a recommendation."""
    c = c or cfg()
    order = tuple(c.trust)
    if diag.anchor == "ambiguous":
        one = settle(issue, signals, ("labels",) + tuple(s for s in order if s != "labels"), statuses, "labels", c)
        two = settle(issue, signals, ("status",) + tuple(s for s in order if s != "status"), statuses, "status", c)
        reading = [("Reading 1, the label change by hand is the latest", one), ("Reading 2, the status moved by hand is the latest", two)]
        pick = one if not one.left else two if not two.left else None
        rec = ("reading 1 (labels)" if pick is one else "reading 2 (status)") if pick else "neither settles it: set the labels and the status by hand"
    else:
        mine = settle(issue, signals, ((diag.anchor,) if diag.anchor in profile.TRUSTED else ()) + tuple(s for s in order if s != diag.anchor),
                      statuses, diag.anchor, c)
        trust = settle(issue, signals, order, statuses, None, c)
        reading = [("Reading 1, your latest manual change wins", mine), ("Reading 2, the order of trust alone " +
                                                                       f"({profile.trust_words(order)})", trust)]
        rec = ("reading 2: the order of trust settles the profile" if not trust.left else
               "reading 1: it is your latest change" if not mine.left else "neither settles it: fix it by hand")
    lines = [f"{head}: {words_of(p, statuses)}." for head, p in reading]
    return lines, rec


def plan(issue, signals, diag, statuses, c=None):
    """What to do for an issue with a problem: ("fix", Plan), ("ask", [readings], recommendation) or ("skip", why). The owner's latest manual
    change wins; nothing manual: the order of trust; a plan that leaves the profile wrong, or manual changes in an unknown order: ask."""
    c = c or cfg()
    if signals.get("idea") and signals.get("worktree") in (None, "none", "session"):
        return "skip", "an idea is off the map: left as it is"
    if diag.anchor == "ambiguous":
        lines, rec = question(issue, signals, diag, statuses, c)
        return "ask", lines, rec
    order = tuple(c.trust)
    first = (diag.anchor,) if diag.anchor in profile.TRUSTED else ()
    got = settle(issue, signals, first + tuple(s for s in order if s not in first), statuses, diag.anchor, c)
    if got.left or not (got.add or got.remove or got.step):
        lines, rec = question(issue, signals, diag, statuses, c)
        return ("ask", lines, rec) if got.left else ("skip", "nothing Saani may change (labels and status only)")
    return "fix", got


def fix_comment(number, issue, diag, got, statuses, c=None):
    """(fields, text, stage) of the comment of a fix: the diagnosis, what was changed, why, how to undo it; `stage` for its machine line."""
    c = c or cfg()
    signed = [f"+{x}" for x in got.add] + [f"-{x}" for x in got.remove]
    name = (issue_status.resolve(got.step, statuses) or {}).get("name") if got.step else None
    fields = {"Labels": " ".join(signed) or "unchanged", "Status": name or "unchanged"}
    why = ("the owner's latest manual change wins" if diag.anchor else "no manual change found: the order of trust") + \
          f"; the rest follows the order of trust ({profile.trust_words(tuple(c.trust))})"
    undo = []
    if got.add or got.remove:
        undo.append(f"`gh issue edit {number} --repo {c.repo}" + "".join(f" --remove-label {x}" for x in got.add) +
                    "".join(f" --add-label {x}" for x in got.remove) + "`")
    if got.step:
        undo.append(f"the status back with `saani status set {number} <step>` (it was {(issue.get('status') or {}).get('name') or 'not set'})")
    text = f"{diag.text}\n\nWhy: {why}.\n\nTo undo: " + " and ".join(undo) + "."
    stage = {"from": got.place_before, "to": got.place_after, "labels": signed, "status": name}
    return fields, text, stage


def ask_comment(diag, lines, rec):
    """(fields, text) of the question comment of an issue left as it is."""
    return {"Question": MARK}, "\n".join([diag.text, "", *[f"- {x}" for x in lines], "", f"**Recommendation:** {rec}."])


# ---------------------------------------------------------------- reading and writing GitHub and git

def read_history(number, io=None, c=None, shared=None):
    """{timeline, comments, commits, prs} of issue `number` as GitHub and git give them (a few reads). `shared` {prs}: the release pull
    requests, read once for all the issues."""
    c = c or cfg()
    io = io or comments.Direct()
    out = io.read("gh", "api", "--paginate", f"repos/{c.repo}/issues/{number}/timeline?per_page=100", "--jq",
                  '.[] | {event, created_at, state_reason, commit_id, label: .label.name, milestone: .milestone.title}')
    timeline = [json.loads(x) for x in out.splitlines() if x.strip()]
    data = io.json("gh", "issue", "view", str(number), "--repo", c.repo, "--json", "comments") or {}
    commits = []
    for branch, rng in (("production", f"origin/{c.production}"), ("integration", f"origin/{c.production}..origin/{c.integration}")):
        try:
            raw = io.read("git", "log", rng, "-E", "-i", f"--grep=refs #{number}\\b", "--format=%cI|%s")
        except SystemExit:
            continue
        for ln in raw.splitlines():
            when, _, subject = ln.partition("|")
            if when:
                commits.append({"time": utc(when), "branch": branch, "subject": subject})
    prs = [{"number": p["number"], "time": p.get("mergedAt")} for p in (shared or {}).get("prs", [])
           if re.search(rf"#{number}(?!\d)", (p.get("title") or "") + " " + (p.get("body") or ""))]
    return {"timeline": timeline, "comments": data.get("comments") or [], "commits": commits, "prs": prs}


def read_prs(io=None, c=None):
    """{prs}: the merged pull requests into production (the release ones), read once."""
    c = c or cfg()
    io = io or comments.Direct()
    try:
        return {"prs": io.json("gh", "pr", "list", "--repo", c.repo, "--base", c.production, "--state", "merged", "--limit", "300", "--json",
                               "number,mergedAt,title,body") or []}
    except SystemExit:
        return {"prs": []}


def apply(number, issue, diag, got, statuses, io, c=None):
    """Write one fix: the labels (one `gh issue edit`), then the status, then the comment with the machine line. A refusal by gh is a
    warning, never a half-written state: the labels are put back when the status is refused. Returns True when the fix is written."""
    c = c or cfg()
    edit = ["gh", "issue", "edit", str(number), "--repo", c.repo]
    do = edit + [x for a in got.add for x in ("--add-label", a)] + [x for r in got.remove for x in ("--remove-label", r)]
    undo = edit + [x for a in got.add for x in ("--remove-label", a)] + [x for r in got.remove for x in ("--add-label", r)]
    changed = bool(got.add or got.remove)
    try:
        if changed:
            io.write(*do)
    except SystemExit as e:
        print(f"warning: could not fix #{number}: {e} (nothing was changed)")
        return False
    if got.step:
        try:
            code = issue_status.set_status(number, got.step, io)
            why = "the status was refused" if code != 0 else None
        except (SystemExit, Exception) as e:          # set_status stops with a SystemExit when gh fails
            why = f"the status could not be set: {e}"
        if why:
            back = "the labels were put back"
            if changed:
                try:
                    io.write(*undo)
                except (SystemExit, Exception) as e:
                    back = f"the labels could not be put back ({e}); to undo by hand: `{' '.join(undo)}`"
            print(f"warning: could not fix #{number}: {why} ({back})")
            return False
    fields, text, stage = fix_comment(number, issue, diag, got, statuses, c)
    if not comments.try_post(number, "fix", fields, text, io=io, labels=False, stage=stage, cmd="fix"):
        print(f"warning: #{number} was fixed but the comment was refused; to undo: {text.rsplit('To undo: ', 1)[-1]}")
    return True


def collect_cards():
    """(cards, off): the board's cards that carry `problems` (each with its `signals`), and the entries of issues the map leaves out. A gh
    failure stops (saani/doctor.py `collect`)."""
    from . import board_server
    doctor.probe(board_server.cfg().repo)
    got = board_server.read_board(strict=True)
    return [card for column in got["board"] for card in column["cards"] if card.get("problems")], got["off"]


def journal(number, note, dry):
    """The auto run's journal line of a fix (or a question): `fix` lines are listed in the run's report."""
    if not dry:
        from . import auto
        auto.journal(number, "fix", note=note)


def handle(number, card, history, statuses, io, fix, dry, c=None):
    """One issue: its diagnosis, and with `fix` what is done about it. Returns (outcome, text): outcome is "report", "fixed", "asked",
    "left" (nothing Saani may change) or "failed"."""
    c = c or cfg()
    diag = diagnose(card, card["signals"], history, card["problems"], c)
    if not fix:
        return "report", diag.text
    got = plan(card, card["signals"], diag, statuses, c)
    if got[0] == "skip":
        return "left", f"{diag.text}\n  left as it is: {got[1]}"
    if got[0] == "ask":
        fields, text = ask_comment(diag, got[1], got[2])
        # labels=False: asking must not change the profile (the `question` kind would add the answer label); and its machine line says
        # so (labels []): a line naming `+answer` would read as Saani's last label change and hide the owner's, so a later run would
        # settle the issue without the owner's answer.
        posted = comments.try_post(number, "question", fields, text, io=io, once=MARK, cmd="fix", labels=False, stage={"labels": []})
        if posted:
            journal(number, "asked the owner (profile)", dry)
        return "asked", f"{diag.text}\n  left as it is, " + (("would ask on the issue" if dry else "asked on the issue") if posted else "already asked") + ": " + " ".join(got[1]) + f" Recommendation: {got[2]}."
    changes = words_of(got[1], statuses)
    if not apply(number, card, diag, got[1], statuses, io, c):
        return "failed", f"{diag.text}\n  not fixed (see the warning)"
    journal(number, f"fixed the profile: {changes}", dry)
    return ("would-fix" if dry else "fixed"), f"{diag.text}\n  {'would fix' if dry else 'fixed'}: {changes}"


def run(args):
    """`saani doctor [N ...] [--why] [--fix] [--dry-run]`: the diagnosis of the issues with an incorrect profile (those named, or all),
    and with `--fix` their fix. Exit code 1 when an issue still has an incorrect profile (asked, left, failed, or only dry-run), 0 otherwise."""
    cards, off = collect_cards()
    by_number = {c["number"]: c for c in cards}
    wanted = sorted(set(args.numbers)) if args.numbers else sorted(by_number)
    dry = bool(getattr(args, "dry_run", False))
    io = comments.Direct(dry)
    statuses = issue_status.available(io) if args.fix else None
    shared = read_prs(io) if wanted else None
    left = 0
    for n in wanted:
        card = by_number.get(n)
        if card is None:
            print(f"#{n}: its profile is correct (or it is not on the board)")
            continue
        try:
            outcome, text = handle(n, card, read_history(n, io, shared=shared), statuses, io, args.fix, dry)
        except SystemExit as e:
            outcome, text = "failed", f"could not read its history: {e}"
        print(f"#{n} {card.get('title', '')} [{outcome}]\n  {text}")
        left += outcome in ("asked", "left", "failed", "report", "would-fix")      # a dry run fixed nothing: the profile is still incorrect
    if off:
        print(f"{len(off)} issue(s) off the map (an `idea` with a stage label) are left as they are: " + ", ".join(f"#{o['number']}" for o in off))
    if not wanted:
        print("every issue's profile is correct")
    return 1 if left else 0
