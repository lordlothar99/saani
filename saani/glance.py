"""The "At a glance" table of an issue (the issue templates in .github/ISSUE_TEMPLATE, docs/SAANI.md): one pure parser, shared by the map
and the auto run. No network, no settings: it reads the Markdown of an issue body and says what the table says, or nothing."""
import re

ROWS = {"auto": "auto", "long run": "auto",       # "Long run" is the old name of the row: issues written before the rename still read
        "deploy": "deploy", "needs the owner": "needs_owner", "blocked by": "blocked_by", "parent": "parent",
        "size": "size"}
SIZE = re.compile(r"^([SML])\b(?!.*/\s*[SML]\b)", re.I)       # a value that names another size after a slash is the template left as it is
TEMPLATE_FIT = re.compile(r"/\s*[✅🟡⛔]")                       # "✅ Yes / 🟡 Partly: ... / ⛔ No: ...": the marks are alternatives
FITS = (("✅", "yes"), ("🟡", "partly"), ("⛔", "no"))
NONE = {"", "-", "—", "–", "none", "no", "n/a"}


def table(body):
    """{field name lower-cased: value text} of the first "At a glance" table of `body`; empty when the issue has none."""
    rows, inside = {}, False
    for line in (body or "").splitlines():
        s = line.strip()
        if re.match(r"^#{1,6}\s*at a glance\s*$", s, re.I):
            inside = True
        elif inside and s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) >= 2 and cells[0].lower() not in ("field", "") and not set(cells[0]) <= set("-: "):
                rows.setdefault(cells[0].lower(), cells[1])
        elif inside and s.startswith("#"):
            break
    return rows


DO_NOT_DEPLOY = re.compile(r"^(⛔|do not deploy|don[’']t deploy)", re.I)


def deploy_blocked(body):
    """The text of the At a glance Deploy row when it says not to deploy (it starts with "⛔", "Do not deploy" or "Don't deploy", any case),
    else None. "None", "No" and "—" mean there is nothing to deploy: they never block."""
    text = table(body).get("deploy")
    return text if text and DO_NOT_DEPLOY.match(text.strip()) else None


def issue_numbers(text):
    return [int(n) for n in re.findall(r"#(\d+)", text or "")]


def parse(body):
    """What the table of an issue body says. Keys that are not in the table are absent:
    auto {fit: yes|partly|no (None when the value is unreadable, or lists the marks as alternatives after a slash: the template's text), why}, deploy (text or None), needs_owner {kind: answer|act|none, what}, blocked_by {issues, date, text},
    parent (issue number or None), size (S, M, L or None)."""
    rows = {ROWS[k]: v for k, v in table(body).items() if k in ROWS}
    out = {}
    if "auto" in rows:
        v = rows["auto"]
        marks = sorted((v.index(mark), name) for mark, name in FITS if mark in v)
        if TEMPLATE_FIT.search(v):                     # marks as alternatives after a slash: the template left as it is, no fit (like SIZE)
            fit = None
        elif marks:
            fit = marks[0][1]                          # the leading mark; a mark in the free text after it is only text
        else:
            fit = next((name for word, name in (("yes", "yes"), ("partly", "partly"), ("no", "no")) if v.lower().startswith(word)), None)
        out["auto"] = {"fit": fit, "why": v.split(":", 1)[1].strip() if ":" in v else re.sub(r"^[✅🟡⛔]\s*(yes|partly|no)?\s*", "", v, flags=re.I).strip(" ():")}
    if "deploy" in rows:
        out["deploy"] = None if rows["deploy"].lower().startswith("none") or rows["deploy"].lower() in NONE else rows["deploy"]
    if "needs_owner" in rows:
        v = rows["needs_owner"]
        kind = "answer" if v.lower().startswith("answer") else "act" if v.lower().startswith("act") else "none"
        out["needs_owner"] = {"kind": kind, "what": v.split(":", 1)[1].strip() if kind != "none" and ":" in v else ""}
    if "blocked_by" in rows:
        v = rows["blocked_by"]
        date = re.search(r"\d{4}-\d{2}-\d{2}", v)
        out["blocked_by"] = {"issues": issue_numbers(v), "date": date.group(0) if date else None,
                             "text": "" if v.lower() in NONE else v}
    if "parent" in rows:
        nums = issue_numbers(rows["parent"])
        out["parent"] = nums[0] if nums else None
    if "size" in rows:
        m = SIZE.match(rows["size"].strip())
        out["size"] = m.group(1).upper() if m else None
    return out


def merge(parsed, native):
    """`parsed` (what `parse` says: the rows) with GitHub's own links (`native`: {blocked_by: [open blocker numbers], other: ["owner/name#n"]
    open blockers in another repository, unreadable: bool, parent: number or None}, saani/native.py, #188) laid over it, in this one place.
    Blockers: the union of the native open blockers and the Blocked by row's issues (the row's date and text stay); `other` and
    `unreadable` are copied into `blocked_by` and hold the issue (`is_blocked`). Parent: the native parent, else the Parent row. Without `native` the rows alone, as `parse` gave them."""
    out = dict(parsed or {})
    native = native or {}
    if native.get("blocked_by") or native.get("other") or native.get("unreadable"):
        row = dict(out.get("blocked_by") or {"date": None, "text": ""})
        row["issues"] = sorted(set(row.get("issues", [])) | set(native.get("blocked_by") or []))
        if native.get("other"):
            row["other"] = list(native["other"])            # open blockers in another repository: they always hold the issue
        if native.get("unreadable"):
            row["unreadable"] = True                        # GitHub's blockers could not be read: the issue is held, not free
        out["blocked_by"] = row
    if native.get("parent"):
        out["parent"] = native["parent"]
    return out


def conflicts(parsed, native, open_numbers):
    """What a native link and a row of the same issue contradict, as sentences (`saani doctor` warns, nothing is refused): the Parent row
    names another issue than GitHub's parent (GitHub's wins); the Blocked by row names open issues (`open_numbers`) and GitHub has open
    blockers, and the two sets differ (both count: the union). A row that is empty, or only a native link, is no conflict: one source
    alone is the fallback, not a disagreement."""
    parsed, native, out = parsed or {}, native or {}, []
    row_parent, parent = parsed.get("parent"), native.get("parent")
    if row_parent and parent and row_parent != parent:
        out.append(f"the Parent row names #{row_parent} but GitHub's parent is #{parent} (GitHub's is used)")
    row = {n for n in (parsed.get("blocked_by") or {}).get("issues", []) if n in open_numbers}
    theirs = set(native.get("blocked_by") or [])
    if row and theirs and row != theirs:
        out.append("the Blocked by row names " + ", ".join(f"#{n}" for n in sorted(row)) + " but GitHub's blockers are "
                   + ", ".join(f"#{n}" for n in sorted(theirs)) + " (both hold the issue back)")
    return out


def size_of(body):
    """The Size row of an issue body: "S", "M" or "L" (any case, a note after it is allowed), else None (no row, an empty or unknown value,
    the template's own "S / M / L")."""
    return parse(body).get("size")


def is_blocked(parsed, open_issues, today=None):
    """True while an issue the table names is still open, or its date has not come (`today` as YYYY-MM-DD), or GitHub names an open blocker
    in another repository, or GitHub's blockers could not be read (`merge`: never read as no blockers)."""
    b = (parsed or {}).get("blocked_by") or {}
    if b.get("other") or b.get("unreadable"):
        return True
    if any(n in open_issues for n in b.get("issues", [])):
        return True
    return bool(b.get("date") and today and b["date"] > today)
