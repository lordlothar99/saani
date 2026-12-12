"""`saani doctor`: the issues whose profile is incorrect (docs/SAANI.md, "Issues with an incorrect profile"). The list is read-only; only
`--fix` writes (saani/history.py: the diagnosis from the issue's history, and the fix).

The one resolver (saani/profile.py) gives each issue its place, a confidence and the signals that contradict the place. `problems` turns
those into plain words, with the contradictions the owner named:
  - closed, yet labelled in-dev (or in-main, when nothing is left to deploy);
  - in-dev and in-main together;
  - a done or not-planned status on an open issue;
  - a started or in-review status with no worktree, no branch and no commit;
  - commits `refs #n` on the integration branch and no in-dev label;
  - an `idea` that carries a stage label;
  - any other signal the place of the issue does not accept (the resolver's own contradiction, said as signal and place).
The board (saani/board_server.py `build_board`) puts them on every card (`problems`), so the map and the kanban show each such issue at its
probable place with a warning badge; this command and `saani status` read the same list.
Beside the list, a warning (`unreadable`) for each issue in Todo whose At a glance table is missing or has no Auto row; it never changes the
list or the exit code.
Pure functions (tests/test_doctor.py); only `collect` and the command read GitHub.
"""
import json
import subprocess

from . import config, profile

STATUS_NAME = {"done": "Done", "closed": "Not planned or Duplicate", "started": "In progress", "review": "In review"}


def problems(issue, signals, found, c=None):
    """[words] for each contradiction of an issue's profile, in a fixed order; empty when the profile is correct. `signals` and `found`
    are the resolver's (`profile.read`, `profile.resolve`); `found` is None for an issue off the map (an `idea`)."""
    c = c or profile.cfg()
    n = profile.names(c)
    lab = {**config.Config().labels, **(c.labels or {})}
    have = set(issue.get("labels") or [])
    stage = [k for k in profile.STAGE_LABELS if lab[k] in have]
    contradict = set(found.contradict) if found else set()
    place = found.place if found else None
    out, covered = [], set()
    if signals.get("state") != "open":
        nothing_to_deploy = not c.deploy_command or signals.get("state") == "not_planned"
        for k in stage:
            if k == "in_main" and not nothing_to_deploy:         # closed and still in-main: it waits for the deploy (To deploy)
                continue
            out.append(f"closed, yet labelled {n[k]}" + (" with nothing to deploy" if k == "in_main" else ""))
            covered.add("labels")
    if len(stage) == len(profile.STAGE_LABELS):
        out.append(" and ".join(n[k] for k in stage) + " together")
        covered.add("labels")
    status = signals.get("status")
    name = (issue.get("status") or {}).get("name") or STATUS_NAME.get(status, "")
    if signals.get("state") == "open" and status in ("done", "closed") and place != "pad":
        out.append(f"status {name} on an open issue")
        covered.add("status")
    if (signals.get("state") == "open" and status in ("started", "review") and place in ("todo", "backlog") and signals.get("worktree") == "none"
            and signals.get("git") != "integration" and signals.get("labels") == "none" and signals.get("need") == "no"):
        out.append(f"status {name}, no worktree, no branch and no commit")
        covered.add("status")
    if signals.get("git") == "integration" and signals.get("labels") == "none" and contradict & {"git", "labels"}:
        out.append(f"commits `refs #{issue.get('number')}` on {n['int']}, yet no {n['in_dev']} label")
        covered |= {"git", "labels"}
    if lab["idea"] in have:
        for k in stage:
            out.append(f"labelled {n['idea']} yet {n[k]}")
    statuses = status is not None
    for s in profile.SIGNAL_IDS:
        if s in contradict and s not in covered:
            out.append(f"{profile.TITLE[s]}: {profile.words(s, (signals[s],), n)}, where {profile.NAME[place]} expects "
                       f"{profile.cell_words(place, s, n, c, statuses)}")
    return out


def entry(card):
    """One issue of the list from a board card: number, title, state, probable place (id, name, stage), confidence and its problems."""
    place = card.get("place")
    names = {p[0]: (p[1], p[2]) for p in profile.PLACES}
    name, stage = names.get(place, ("off the map", ""))
    return {"number": card["number"], "title": card.get("title", ""), "state": card.get("state", "OPEN"), "place": place, "name": name,
            "stage": stage, "confidence": card.get("confidence"), "problems": list(card.get("problems") or [])}


def scan(board, off=()):
    """The issues with an incorrect profile, by number: the board's cards that carry `problems`, and `off` (entries for issues the map
    leaves out, from `board_server.off_map_problems`)."""
    rows = [entry(card) for column in board for card in column["cards"] if card.get("problems")]
    rows += [dict(o) for o in off]
    return sorted(rows, key=lambda r: r["number"])


def render(rows):
    """The list as the command prints it."""
    if not rows:
        return "every issue's profile is correct"
    lines = [f"{len(rows)} issue{'s' if len(rows) != 1 else ''} with an incorrect profile:"]
    for r in rows:
        where = f"{r['name']}" + (f" ({r['confidence']})" if r.get("confidence") else "")
        lines.append(f"#{r['number']} {r['title']}: probably in {where}" if r["place"] else f"#{r['number']} {r['title']}: {where}")
        lines += [f"    - {p}" for p in r["problems"]]
    return "\n".join(lines)


class Rows(list):
    """The list of `collect`, with the warnings of the same read in `.warnings` (they are not profile problems: they never change the list
    or the exit code)."""
    warnings = ()


def unreadable(board):
    """The warnings for the open issues of the Todo place (an auto run's next picks; without statuses, the ready ones with a milestone) whose
    At a glance table is missing, or has no Auto row: [{number, title, warning}] by number. Saani reads the issue's facts from that table
    (docs/SAANI.md, "The issue contract"); without it, the issue is still eligible for an auto run (the move to Todo is the gate), with the
    default models and no blockers read. A warning, never a refusal. Pure: `board` is the board's columns (each card carries `glance`)."""
    out = []
    for column in board:
        for card in column["cards"]:
            if card.get("place") != "todo" or card.get("state", "OPEN") != "OPEN":
                continue
            g = card.get("glance") or {}
            if "auto" in g:
                continue
            why = "its At a glance table has no Auto row" if g else "it has no At a glance table"
            out.append({"number": card["number"], "title": card.get("title", ""),
                        "warning": f"{why}: an auto run still takes it, with the default models (no Size) and no blockers read"})
    return sorted(out, key=lambda w: w["number"])


def render_warnings(warnings):
    """The warnings as the command prints them (empty text for none)."""
    if not warnings:
        return ""
    lines = [f"{len(warnings)} warning{'s' if len(warnings) != 1 else ''} (not a profile problem):"]
    lines += [f"#{w['number']} {w['title']}: {w['warning']}" for w in warnings]
    return "\n".join(lines)


def probe(repo):
    """Stops the command with gh's own message when GitHub cannot be read: the board reads a refused call as no issues, and `saani doctor`
    must never say every profile is correct because it could not look."""
    try:
        r = subprocess.run(["gh", "issue", "list", "--repo", repo, "--limit", "1", "--json", "number"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise SystemExit(f"saani doctor: cannot run gh: {e}")
    if r.returncode != 0:
        raise SystemExit(f"saani doctor: gh failed: {(r.stderr or r.stdout).strip()}")


def collect():
    """The issues with an incorrect profile now (`read`), the warnings of the same read in `.warnings`."""
    return read()


def read():
    """The board's issues read once from GitHub, like the map (a gh failure stops the command): the issues with an incorrect profile, and
    the warnings (`unreadable`) of the same read."""
    from . import board_server
    probe(board_server.cfg().repo)
    got = board_server.read_board(strict=True)
    rows = Rows(scan(got["board"], got["off"]))
    rows.warnings = unreadable(got["board"])
    return rows


def summary(rows):
    """The line `saani status` prints: how many issues have an incorrect profile, and the command to see them; None when none."""
    if not rows:
        return None
    return f"{len(rows)} issue{'s have' if len(rows) != 1 else ' has'} an incorrect profile: saani doctor"


def status_line():
    """`summary` of the issues now, for `saani status`; None when none, or when GitHub cannot be read (status never fails for it)."""
    try:
        return summary(collect())
    except (Exception, SystemExit):
        return None


def cmd_doctor(args):
    fix, why, numbers = (getattr(args, k, d) for k, d in (("fix", False), ("why", False), ("numbers", None)))
    if getattr(args, "dry_run", False) and not fix:
        raise SystemExit("saani doctor: --dry-run goes with --fix")
    if args.json and (fix or why or numbers):
        raise SystemExit("saani doctor: --json lists the issues; it does not go with --fix, --why or issue numbers")
    if fix or why or numbers:                                 # the history of each issue, and with --fix its fix (saani/history.py)
        from . import history
        return history.run(args)
    rows = collect()
    print(json.dumps(rows, indent=1, ensure_ascii=False) if args.json else render(rows))
    if not args.json and getattr(rows, "warnings", None):      # after the list; the exit code stays the profile's
        print("\n" + render_warnings(rows.warnings))
    return 1 if rows else 0


def add_parsers(sub):
    p = sub.add_parser("doctor", help="list the issues whose profile is incorrect (read-only unless --fix): the issue, its probable place and each contradiction; "
                                      "exit code 1 when one is not correct. With issue numbers or --why: where each one's path went wrong, from its "
                                      "history. --fix: set the labels and the status right (--dry-run prints it, writes nothing)")
    p.add_argument("numbers", nargs="*", type=int, metavar="N", help="only these issues (default: every issue with an incorrect profile)")
    p.add_argument("--json", action="store_true", help="print the list as JSON")
    p.add_argument("--why", action="store_true", help="say where each issue's path went wrong (its timeline, comments and git)")
    p.add_argument("--fix", action="store_true", help="set the labels and the status of each issue right, and comment what was changed and "
                                                      "how to undo it (never reopens, closes or moves a milestone)")
    p.add_argument("--dry-run", action="store_true", help="with --fix: print the commands and the comment, write nothing")
    p.set_defaults(run=cmd_doctor)
