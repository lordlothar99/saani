"""The milestone of each release (docs/SAANI.md, "Releases"): every release `v<version>` Saani makes leaves a closed milestone of the same
name holding exactly the issues it closed, and no open milestone carries the name of a release that exists.

  - `saani release pr`: the clash check (`clashes`, a refusal), then the milestone `v<version>` created when missing (open), set on the pull
    request, and each issue the pull request closes moved into it (`for_pull_request`); an issue listed with `refs #n` keeps its milestone.
  - `saani merge` (the clash check before the merge; after the release `after_release`) and `saani release create` (`after_release`): the
    issues the release closed moved into the milestone, then the milestone closed. An open issue left in it is named in a warning.
  - `saani doctor`: the drift between the releases and the milestones (`drift`, pure), and with `--fix` the safe moves (`apply`).
Nothing of it runs without `[release] version_file`; only the releases from `[release] milestones_from` are checked by the doctor.

`io` is an object with `read(*cmd)` (stdout; a failure raises SystemExit), `json(*cmd)` and `write(*cmd)`, each command starting with "gh"
(ci.Run, comments.Direct, notes.GhIo). Milestones are read and written through the REST API (`gh api`), since `gh issue edit --milestone`
finds only open milestones. A dry run never calls `write`: it prints what it would do. Standard library only; tests/test_milestones.py.
"""
import json
import re

from . import config

NO_VERSION = "no milestone step: [release] version_file is not set (no version, no milestone to name)"


def cfg():
    return config.current()


def tag_of(version):
    return version if version.startswith("v") else f"v{version}"


def version_key(tag):
    from . import notes                                          # notes imports this module
    return notes.version_key(tag)


def lines(out):
    """The JSON objects of a `gh api --paginate --jq` output, one per line."""
    return [json.loads(x) for x in (out or "").splitlines() if x.strip()]


# ---------------------------------------------------------------- reading and writing GitHub

def read_milestones(io):
    """[{number, title, state}] of every milestone, open and closed."""
    return lines(io.read("gh", "api", "--paginate", f"repos/{cfg().repo}/milestones?state=all&per_page=100", "--jq",
                         ".[] | {number, title, state}"))


def read_releases(io):
    """The tags of the published releases (drafts left out)."""
    out = io.read("gh", "api", "--paginate", f"repos/{cfg().repo}/releases?per_page=100", "--jq", ".[] | select(.draft | not) | .tag_name")
    return [t.strip() for t in (out or "").splitlines() if t.strip()]


def is_live_checks(title):
    """An issue titled "Live checks ..." stays open in its release's milestone by design (The Far Outpost, saani/board_server.py)."""
    return (title or "").lower().startswith("live checks")


def open_issues(io, number):
    """The open issues (never a pull request, never the "Live checks" issue) of the milestone with this number."""
    out = io.read("gh", "api", "--paginate", f"repos/{cfg().repo}/issues?milestone={number}&state=open&per_page=100", "--jq",
                  ".[] | select(.pull_request | not) | {number, title}")
    return sorted(i["number"] for i in lines(out) if not is_live_checks(i.get("title")))


def create(io, title):
    """Creates the open milestone `title`; its number."""
    out = str(io.write("gh", "api", f"repos/{cfg().repo}/milestones", "-f", f"title={title}", "--jq", ".number") or "").strip()
    if out.isdigit():
        return int(out)
    made = find(read_milestones(io), title)
    if made is None:
        raise SystemExit(f"the milestone {title} is not there after its creation")
    return made["number"]


def set_state(io, number, state):
    io.write("gh", "api", "-X", "PATCH", f"repos/{cfg().repo}/milestones/{number}", "-f", f"state={state}", "--silent")


def rename(io, number, title):
    io.write("gh", "api", "-X", "PATCH", f"repos/{cfg().repo}/milestones/{number}", "-f", f"title={title}", "--silent")


def put(io, issue, number):
    """Issue (or pull request) `issue` into the milestone with this number: REST, so a closed milestone works too."""
    io.write("gh", "api", "-X", "PATCH", f"repos/{cfg().repo}/issues/{issue}", "-F", f"milestone={number}", "--silent")


# ---------------------------------------------------------------- pure functions (tested)

def find(milestones, title):
    return next((m for m in milestones or [] if m.get("title") == title), None)


def clashes(milestones, tags):
    """The open milestones whose title is the tag of a release that exists: never reused."""
    tags = set(tags)
    return [m for m in milestones or [] if m.get("state") == "open" and m.get("title") in tags]


def clash_text(found, tag=None):
    """The refusal of `release pr` and `merge` for the open milestones named after a release, with the fix."""
    names = ", ".join(m["title"] for m in found)
    one = len(found) == 1
    to = "an unreleased version (the next one" + (f"; this release is {tag})" if tag else ")")
    return (f"the open milestone{'' if one else 's'} {names} {'carries' if one else 'carry'} the name of a release that exists, and a "
            f"milestone is never reused. next: rename {'it' if one else 'each'} to {to}, or move {'its' if one else 'their'} issues to "
            f"another milestone and close {'it' if one else 'them'}; then run this again")


def checked_tags(tags, since=""):
    """The release tags the doctor checks, in version order: all, or those from `since` on ([release] milestones_from)."""
    order = sorted(set(tags), key=version_key)
    if not since:
        return order
    low = version_key(since)
    return [t for t in order if version_key(t) and version_key(t) >= low]


MERGED_PR = re.compile(r"^Merge pull request #(\d+)\b")


def merged_prs(subjects):
    """The pull requests the merge commits of a release name ("Merge pull request #N from ..."), sorted."""
    return sorted({int(m.group(1)) for s in subjects for m in [MERGED_PR.match(s or "")] if m})


def release_issues(messages, bodies, production):
    """The issues a release closed: a closing keyword (`Closes #n`, ci.CLOSING_KEYWORD) in one of its commits' messages (GitHub closes those
    when the commit reaches the default branch), or in the description of a pull request into `production` that its merge commits name.
    `bodies`: {N: {body, base}}; a pull request into another branch closes nothing at its merge."""
    from . import ci
    found = {int(n) for text in messages for n in ci.CLOSING_KEYWORD.findall(text or "")}
    for n, pr in bodies.items():
        if (pr or {}).get("base") == production:
            found |= {int(x) for x in ci.CLOSING_KEYWORD.findall(pr.get("body") or "")}
    return found - set(bodies)


def landings(found):
    """{issue: tag}: the release each issue closed. `found`: [(tag, {issues it closed})] in version order; an issue closed in several
    releases (reopened, closed again) counts the last."""
    out = {}
    for tag, issues in found:
        for n in issues:
            out[n] = tag
    return out


def drift(tags, milestones, issues, landed, since=""):
    """The drift between the releases and the milestones, as findings [{text, fix}] (`fix` None: listed, for the owner):
      - a release with no milestone of its name: fix ("rename", number, old, tag) when exactly one open milestone, not named after a release,
        holds only issues closed in that release; else ("create", tag); then it is closed;
      - a closed issue whose `Closes` landed in release X (`landed`) whose milestone is not X: ("move", n, X);
      - a release's milestone still open: ("close", tag) when it holds no open issue; else listed (an open milestone named after a release that
        exists, holding unreleased work: rename it or move them);
      - a release's closed milestone holding open issues: listed.
    An open "Live checks ..." issue stays in its release's milestone by design: it is no open issue here. `tags`: every release tag; `issues`:
    {n: {state ("open"/"closed"), milestone (title or None), title}}. Only the releases from `since` count."""
    checked = checked_tags(tags, since)
    every = set(tags)
    out, renamed = [], {}
    for tag in checked:
        if find(milestones, tag):
            continue
        fits = []
        for m in milestones or []:
            members = [n for n, i in issues.items() if i.get("milestone") == m.get("title")]
            if (m.get("state") == "open" and m.get("title") not in every and members
                    and all(issues[n].get("state") == "closed" and landed.get(n) == tag for n in members)):
                fits.append(m)
        if len(fits) == 1 and fits[0]["title"] not in renamed:
            renamed[fits[0]["title"]] = tag
            out.append({"text": f"the release {tag} has no milestone {tag}; the open milestone {fits[0]['title']} holds only issues closed in "
                                f"it: renamed {tag}", "fix": ("rename", fits[0]["number"], fits[0]["title"], tag)})
        else:
            out.append({"text": f"the release {tag} has no milestone {tag}", "fix": ("create", tag)})
    for n in sorted(landed):
        tag, issue = landed[n], issues.get(n) or {}
        now = issue.get("milestone")
        if tag in checked and issue.get("state") == "closed" and renamed.get(now, now) != tag:
            out.append({"text": f"#{n} was closed in {tag} (its `Closes` landed there), yet its milestone is {now or 'none'}", "fix": ("move", n, tag)})
    for tag in checked:
        m = find(milestones, tag)
        if not m:
            continue
        still = [n for n, i in sorted(issues.items()) if i.get("milestone") == tag and i.get("state") == "open" and not is_live_checks(i.get("title"))]
        named = ", ".join(f"#{n}" for n in still)
        if m.get("state") == "open" and not still:
            out.append({"text": f"the milestone {tag} is still open, yet its release exists", "fix": ("close", tag)})
        elif m.get("state") == "open":
            out.append({"text": f"the open milestone {tag} is named after the release {tag} and holds open issues ({named}): rename it to an "
                                f"unreleased version, or move them to another milestone and close it", "fix": None})
        elif still:
            out.append({"text": f"the closed milestone {tag} holds open issues ({named}), not finished in that release: move them to the next "
                                f"milestone", "fix": None})
    return out


def render(findings, since="", unread=()):
    """The doctor's section (text only)."""
    where = f" (the releases from {since})" if since else ""
    head = f"releases and milestones{where}: "
    extra = [f"  - git could not read the release{'s' if len(unread) > 1 else ''} {', '.join(unread)}: the issues closed in "
             f"{'them' if len(unread) > 1 else 'it'} are not checked (git fetch --tags)"] if unread else []
    if not findings:
        return head + "in line" + ("\n" + "\n".join(extra) if extra else "")
    out = [head + f"{len(findings)} warning{'s' if len(findings) != 1 else ''} (not a profile problem; `saani doctor --fix` makes the safe moves):"]
    out += [f"  - {f['text']}" for f in findings] + extra
    return "\n".join(out)


ORDER = {"rename": 0, "create": 0, "move": 1, "close": 2}


def apply(io, findings, milestones, dry=False):
    """The safe moves of the findings (`drift`): the missing milestones made (renamed or created), the issues moved, then each milestone of a
    release that holds no open issue closed. A dry run prints them and writes nothing. Returns (done, left): the lines of what was (or would
    be) done, and the findings left for the owner (listed, or a move gh refused)."""
    by_title = {m["title"]: dict(m) for m in milestones or []}
    done, left, closing = [], [f for f in findings if not f["fix"]], []
    verb = (lambda d, w: w) if dry else (lambda d, w: d)
    for f in sorted([f for f in findings if f["fix"]], key=lambda f: ORDER[f["fix"][0]]):
        kind = f["fix"][0]
        try:
            if kind == "rename":
                _, number, old, tag = f["fix"]
                if not dry:
                    rename(io, number, tag)
                by_title[tag] = {**by_title.pop(old, {"number": number}), "title": tag}
                closing.append(tag)
                done.append(f"{verb('renamed', 'would rename')} the milestone {old} to {tag}")
            elif kind == "create":
                tag = f["fix"][1]
                by_title[tag] = {"number": None if dry else create(io, tag), "title": tag, "state": "open"}
                closing.append(tag)
                done.append(f"{verb('created', 'would create')} the milestone {tag}")
            elif kind == "move":
                _, n, tag = f["fix"]
                if not dry:
                    put(io, n, by_title[tag]["number"])
                done.append(f"{verb('moved', 'would move')} #{n} into the milestone {tag}")
            else:
                closing.append(f["fix"][1])
        except (SystemExit, KeyError) as e:
            left.append({**f, "text": f"{f['text']} (not fixed: {e})"})
    for tag in dict.fromkeys(closing):
        m = by_title.get(tag)
        if not m or m.get("state") == "closed":
            continue
        try:
            if not dry:
                set_state(io, m["number"], "closed")
            done.append(f"{verb('closed', 'would close')} the milestone {tag}")
        except SystemExit as e:
            left.append({"text": f"the milestone {tag} is still open (not closed: {e})", "fix": None})
    return done, left


# ---------------------------------------------------------------- the steps

def check(io, tag=None):
    """The milestones as they are; a SystemExit with the fix when an open one is named after a release that exists (`clash_text`)."""
    known = read_milestones(io)
    found = clashes(known, read_releases(io))
    if found:
        raise SystemExit(clash_text(found, tag))
    return known


def moves(rows, closing, tag):
    """[(n, its milestone now)] for the issues of `rows` the pull request closes (`closing`) that are not in `tag` yet; a `refs #n` issue
    keeps its milestone."""
    return [(r["number"], (r.get("milestone") or {}).get("title")) for r in sorted(rows, key=lambda r: r["number"])
            if r["number"] in closing and (r.get("milestone") or {}).get("title") != tag]


def for_pull_request(io, known, tag, planned, dry=False):
    """`saani release pr`: the milestone `tag` made ready (created when missing, reopened when closed: no release has it yet), then the issues
    of `planned` (`moves`) moved into it. Prints each step; a dry run writes nothing. A gh failure raises SystemExit."""
    m = find(known, tag)
    if m is None:
        number = None if dry else create(io, tag)
        print(f"{'would create' if dry else 'created'} the milestone {tag} (open)")
    else:
        number = m["number"]
        if m.get("state") == "closed":
            if not dry:
                set_state(io, number, "open")
            print(f"{'would reopen' if dry else 'reopened'} the milestone {tag}: its version is not released yet")
    for n, now in planned:
        if not dry:
            put(io, n, number)
        print(f"{'would move' if dry else 'moved'} #{n} into the milestone {tag} (from {now or 'no milestone'})")


def after_release(io, tag, numbers, only_closed=False, dry=False):
    """After the release `tag` (`saani merge`, `saani release create`): each issue of `numbers` in the milestone `tag` (created when missing;
    a pull request is passed over; with `only_closed`, an open issue too), then the milestone closed. Prints what it does; a gh failure
    raises SystemExit (the caller says what is done and what is left). Returns the open issues left in the milestone, named in a warning."""
    c = cfg()
    m = find(read_milestones(io), tag)
    if m is None:
        m = {"number": None if dry else create(io, tag), "title": tag, "state": "open"}
        print(f"{'would create' if dry else 'created'} the milestone {tag}")
    numbers = sorted(set(numbers))
    for n in numbers:
        info = io.json("gh", "issue", "view", str(n), "--repo", c.repo, "--json", "state,milestone,url") or {}
        now = (info.get("milestone") or {}).get("title")
        if "/pull/" in (info.get("url") or "") or (only_closed and info.get("state") != "CLOSED") or now == tag:
            continue
        if not dry:
            put(io, n, m["number"])
        print(f"{'would move' if dry else 'moved'} #{n} into the milestone {tag} (from {now or 'no milestone'})")
    closing = set() if only_closed else set(numbers)                    # GitHub may not have closed them yet, a second after the merge
    left = [n for n in open_issues(io, m["number"]) if n not in closing] if m["number"] is not None else []
    if m.get("state") != "closed":
        if not dry:
            set_state(io, m["number"], "closed")
        print(f"{'would close' if dry else 'closed'} the milestone {tag}")
    if left:
        print(f"warning: the milestone {tag} holds open issues ({', '.join(f'#{n}' for n in left)}), not finished in this release: "
              f"move them to the next milestone")
    return left


def read_pr(io, number):
    """{body, base} of pull request `number`: one REST call (never GraphQL's `commits`, which a big repository cannot afford)."""
    return json.loads(io.read("gh", "api", f"repos/{cfg().repo}/pulls/{number}", "--jq", "{body, base: .base.ref}") or "{}")


def release_contents(io, tags, since, git):
    """([(tag, {issues it closed})] for the checked releases in version order; [the tags git could not read]). What git already knows: the
    commits between each release's tag and the tag before it (by version), their messages, and the pull requests their merge commits name,
    whose descriptions only are read from GitHub (`read_pr`). `git(*args)` gives the output or None; the tags are fetched first. A
    pull request that cannot be read stops the check (SystemExit)."""
    c = cfg()
    order = sorted(set(tags), key=version_key)
    checked = set(checked_tags(tags, since))
    git("fetch", "--quiet", "--tags", "origin")
    found, unread = [], []
    for i, tag in enumerate(order):
        if tag not in checked:
            continue
        out = git("log", "--format=%s%x1f%B%x1e", f"refs/tags/{tag}", *([f"^refs/tags/{order[i - 1]}"] if i else []))
        if out is None:
            unread.append(tag)
            continue
        commits = [r.strip("\n").split("\x1f", 1) for r in out.split("\x1e") if r.strip()]
        bodies = {n: read_pr(io, n) for n in merged_prs(s for s, *_ in commits)}
        found.append((tag, release_issues([m[-1] for m in commits], bodies, c.production)))
    return found, unread


def read_drift(io, git=None):
    """(findings, milestones, unread) as GitHub and git give them now: the releases, the milestones, every issue's state and milestone (one
    paginated REST listing), and what each checked release closed (`release_contents`)."""
    from . import notes
    c = cfg()
    tags = read_releases(io)
    known = read_milestones(io)
    raw = io.read("gh", "api", "--paginate", f"repos/{c.repo}/issues?state=all&per_page=100", "--jq",
                  ".[] | select(.pull_request | not) | {number, state, title, milestone: .milestone.title}")
    issues = {i["number"]: {"state": i.get("state"), "milestone": i.get("milestone"), "title": i.get("title")} for i in lines(raw)}
    found, unread = release_contents(io, tags, c.milestones_from, git or notes.git)
    return drift(tags, known, issues, landings(found), c.milestones_from), known, unread


def doctor(fix=False, dry=False, io=None, git=None):
    """`saani doctor`'s section on the releases and the milestones (a warning: it never changes the doctor's list or exit code); with `fix`
    the safe moves (`apply`), a dry run printing them. A read that fails says so and checks nothing."""
    c = cfg()
    if not c.version_file:
        print(f"\nreleases and milestones: not checked, {NO_VERSION.split(': ', 1)[1]}")
        return
    from . import comments
    io = io or comments.Direct(dry)
    try:
        findings, known, unread = read_drift(io, git)
    except (SystemExit, OSError, ValueError) as e:
        print(f"\nreleases and milestones: not checked, GitHub or git could not be read: {e}")
        return
    print("\n" + render(findings, c.milestones_from, unread))
    if not fix or not findings:
        return
    done, left = apply(io, findings, known, dry)
    for line in done:
        print(f"  {line}")
    for f in left:
        print(f"  left for you: {f['text']}")
