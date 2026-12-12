# Comment kinds

Every comment Claude Code (or a worker) writes on an issue starts with one of these headings, so the owner and the map can scan the
history. Tables and checkboxes over prose. `Started` moves the issue's GitHub status to In progress; `In review`, `On dev` and `On main`
to In review (only forward; docs/SAANI.md, Issue statuses).

| Heading | When | Content |
|---|---|---|
| `### ▶ Started` | `saani start` posts it | branch, worktree folder (`--no-comment` skips it) |
| `### 🔎 In review` | a review begins | who reviews, what is checked; `Reviewed commit` and `Diff hash` (`saani comment <n> review` adds them from the issue's worktree: the next review reads only the commits after that commit, `saani review diff <n>`); after the reviewer hands back, a `Criteria` field (`<n> met, <n> not met, <n> uncertain`, or `none` for an issue without acceptance criteria; anything else is refused) and, as the text, the verdict of each acceptance criterion with where it is met or what is missing (`--field Criteria="2 met, 1 not met, 0 uncertain" --body-file PATH`); that verdict comment records no `Reviewed commit` and no `Diff hash` |
| `### ⚙ Progress` | a commit or a round | commit, what is done, what is left (checkboxes) |
| `### ❓ Question` | `help wanted` added (`saani comment <n> question` adds it) | context, then a grid: options, pros and cons, recommendation |
| `### ⛔ Blocked` | blocked | by what, what was done meanwhile |
| `### ✅ On dev` | `saani land` posts it | commit, tests run (tier, result), `in-dev` |
| `### 📦 In PR` | `saani ci pr` posts it, once per pull request | pull request, URL |
| `### 🚀 On main` | `saani ci merged` posts it, once per pull request | pull request, merge commit, `in-main` |
| `### ✔ Deployed` | `saani deploy` posts it on each issue of the deployed range, open or closed, once per commit (it closes nothing: the merge of the release pull request closed the `Closes #n` issues) and removes `in-main` / `in-dev` | commit, deploy log; live checks done, follow-up issues |
| `### 🔗 Linked` | a related issue appears | a table: issue, relation |
| `### ↪ Stage` | `saani status sync --apply` posts it when only the GitHub status of an issue moves (no other comment would say so) | from, to, why (the statuses), and the machine line |
| `### 🛠 Fix` | `saani doctor --fix` posts it when it sets an issue's labels and status right | labels and status changed, the diagnosis (where the path went wrong), why, how to undo it, and the machine line (`cmd=fix`). An issue it cannot settle gets a `Question` instead |

`saani comment <n> <kind> [--text ... | --body-file PATH] [--field KEY=VALUE ...]` posts any of them (kinds: started, review, blocked, question, progress,
on-dev, in-pr, on-main, deployed, linked), as a one-row table of the fields, a blank line, then the text, and sets the matching label.

**The machine line.** A comment that changes a stage (started, review, question, on-dev, in-pr, on-main, deployed, stage, fix) ends with one
hidden line, written by `saani/stagelog.py`: `<!-- saani:stage v=1 from=yard to=depot labels=+in-dev status=In review by=saani cmd=land -->`
(`from`, `to`: places of the profile table; `labels`: added `+` and removed `-`; `status`: the status the step really sets, left out when none
moves; `cmd`; `run`: the auto run's id). It is the last line of the comment, there because GitHub does not record status changes and its actor
for a label is always the owner. Do not edit it: a line that no longer parses is ignored. A comment skipped (`--no-comment`) or refused by
gh has none. Progress, Blocked and Linked change no stage and have none.

**A decision of the owner** (#102) is a `Progress` comment with a `Decision` column: `saani comment <n> progress --field Decision="<what the owner decided>" [--text "<why, context>"]`. It is the one shape `saani auto pick` reads: the latest `Decision` of an issue is in the coder's brief.

## Examples
```markdown
### ⚙ Progress
| Decision |
|---|
| Keep the cache per worktree, not global |

The owner's answer to the question of the auto run of 2026-11-25.
```

```markdown
### ✅ On dev
| Commit | Tests | Next |
|---|---|---|
| abc1234 | landing tests: 312 passed (3 min) | goes to main with the next pull request |

- [x] criterion 1
- [ ] criterion 2 → follow-up #n
```

```markdown
### ↪ Stage
| From | To | Why |
|---|---|---|
| no status | In progress | a worktree |

<!-- saani:stage v=1 from=backlog to=works status=In progress by=saani cmd=status sync -->
```

```markdown
### ❓ Question
Context: the release gate reads checks only; a gate comment also counts as green.
| Option | For | Against |
|---|---|---|
| Read the gate comment | one source of truth with the release | one more API call |
| Ignore it | simpler | the map shows a green PR as pending |

**Recommendation:** read the gate comment.
```
