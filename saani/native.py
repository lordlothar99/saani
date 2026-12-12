"""GitHub's own links between issues (#188): the parent (sub-issues) and the blockers (issue dependencies), read from the REST API the pick and
the map already call. The listing of the open issues gives, per issue, `parent_issue_url` and `issue_dependencies_summary.blocked_by` (a
count); the numbers of the blockers come from one more call per issue whose count is above 0. `gh issue list --json parent,blockedBy` needs
gh 2.94, so it is not used: no gh version floor. The merge with the At a glance rows is `glance.merge` (pure)."""
import re

# One line per open issue: number, Type, status name, status category, parent URL, count of open blockers (GitHub's own count).
LISTING_JQ = (r'.[] | select(.pull_request | not) | "\(.number)\t\(.type.name // "")\t\(.status.name // "")\t\(.status.category // "")'
              r'\t\(.parent_issue_url // "")\t\(.issue_dependencies_summary.blocked_by // 0)"')


def parent_number(url, repo):
    """The issue number at the end of a parent URL of this repo; None for no parent or a parent in another repository."""
    m = re.search(r"/repos/([^/]+/[^/]+)/issues/(\d+)$", url or "")
    return int(m.group(2)) if m and m.group(1).lower() == (repo or "").lower() else None


def parse_listing(out, repo):
    """({number: Type}, {number: {name, category}}, {number: {parent, blocked}}) from the lines of `LISTING_JQ`. `links` holds only the issues
    that have a native parent or a blocker count above 0."""
    types, statuses, links = {}, {}, {}
    for line in (out or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        n = int(parts[0])
        if parts[1]:
            types[n] = parts[1]
        if len(parts) > 3 and parts[2]:
            statuses[n] = {"name": parts[2], "category": parts[3] or None}
        parent = parent_number(parts[4], repo) if len(parts) > 4 else None
        blocked = int(parts[5]) if len(parts) > 5 and parts[5].isdigit() else 0
        if parent or blocked:
            links[n] = {"parent": parent, "blocked": blocked}
    return types, statuses, links


def open_blockers(out, repo):
    """(numbers of the open blockers in `repo`, ["owner/name#n"] of the open blockers in another repository) from the answer of
    `dependencies/blocked_by` read with `BLOCKERS_JQ`; a closed one is left out. A line of another shape (an answer that was not a list:
    the jq says `!`), a state that is not open or closed, a missing repository URL, or no line at all (the caller only asks when GitHub's
    count says there are blockers; a reader that turns a gh error into "" must not make that "no blockers") raises ValueError: the
    blockers are unreadable."""
    found, other, lines = [], [], 0
    for line in (out or "").splitlines():
        if not line.strip():
            continue
        lines += 1
        number, state, url = (line.split("\t") + ["", ""])[:3]
        state = state.strip().lower()
        m = re.search(r"/repos/([^/]+/[^/]+)$", url.strip())
        if not number.isdigit() or state not in ("open", "closed") or not m:
            raise ValueError(f"unexpected blocker line {line!r}")
        if state == "closed":
            continue
        if m.group(1).lower() == (repo or "").lower():
            found.append(int(number))
        else:
            other.append(f"{m.group(1)}#{number}")
    if not lines:
        raise ValueError("no blocker line although GitHub counts blockers")
    return found, other


BLOCKERS_JQ = r'if type == "array" then .[] | "\(.number)\t\(.state)\t\(.repository_url // "")" else "!" end'


def read_native(links, repo, read):
    """{number: {"blocked_by": [open blocker numbers], "other": ["owner/name#n" open blockers in another repository], "unreadable": bool,
    "parent": number or None}} for the issues of `links` (`parse_listing`). `read(*gh args)` returns gh's output. One call per issue whose
    blocker count is above 0, none for the others. A call that fails or an answer of an unexpected shape marks that issue `unreadable`
    (never "no blockers"); the others are read on."""
    out = {}
    for n, link in links.items():
        blockers, other, bad = [], [], False
        if link["blocked"] > 0:
            try:
                blockers, other = open_blockers(
                    read("api", "--paginate", f"repos/{repo}/issues/{n}/dependencies/blocked_by?per_page=100", "--jq", BLOCKERS_JQ), repo)
            except (Exception, SystemExit):
                bad = True
        out[n] = {"blocked_by": sorted(blockers), "other": other, "unreadable": bad, "parent": link["parent"]}
    return out
