---
name: doctor
description: List the issues whose profile is incorrect - a label, a status, a worktree or a commit that contradicts the issue's place on the map - each with its probable place and the contradictions in words; say where an issue's path went wrong from its history (--why); with --fix, set its labels and status right. Use when the owner types /saani:doctor, or asks which issues are mislabelled or in the wrong place.
argument-hint: "[--json] [--why] [--fix] [--fix-milestones] [--dry-run] [issue numbers]"
---

# /saani:doctor: the issues with an incorrect profile

**Arguments:** `$ARGUMENTS`.

1. Run `saani doctor $ARGUMENTS`. Without `--fix` it changes nothing on GitHub; its exit code is 1 when an issue's profile is incorrect, 0
   when every one is clean. With issue numbers or `--why` it says, for each issue, where its path went wrong (its timeline, comments and
   git, each change attributed to Saani or to the owner).
2. Show the list, then say for each issue what the owner would change (the label to remove, the status to set) to make its profile correct.
   Run `saani doctor --fix --dry-run [numbers]` to show what Saani would write; run `--fix` itself only when the owner asks. It sets labels
   and status only (never reopens or closes an issue, never changes a milestone) and comments the diagnosis, the change and how to undo
   it; an issue the order of trust cannot settle is left, with a question on it.
3. After the list the text output prints warnings (they never change the exit code): an issue an auto run could take (in a repo with
   statuses: in Todo and carrying a status; without statuses: in Todo or Backlog) whose At a glance table Saani cannot read (no table, no Auto row, an unreadable Auto value; the run takes it unless something
   else holds it back, flagged "no At a glance", and the release pull request gives `refs`), and an At a glance Parent or Blocked by row that
   contradicts GitHub's own links. Show them with the list.
4. The text output ends with the releases and milestones (with `[release] version_file`; from `[release] milestones_from`): each release
   should have a closed milestone of its name holding exactly the issues it closed. Show those warnings; they never change the exit code,
   and `--fix` only reports them. `--fix-milestones` (the owner's, no issue numbers) is the only flag that changes milestones: the safe
   moves (the missing milestone made, or renamed from an open milestone titled like a version, the issues moved, the milestone closed),
   the rest listed for the owner (open issues in a release's milestone). Show `saani doctor --fix-milestones --dry-run` first; run it only
   when the owner asks.

## Running saani
Run `saani` with the Bash tool: the plugin's `bin/` puts it on that shell's PATH. If it is not found, run
`python -I "${CLAUDE_PLUGIN_ROOT}/saani.py"` instead. Run it from the project's folder (where saani.toml is). A command that fails: show its
message as it is, say what it means, never work around it.
