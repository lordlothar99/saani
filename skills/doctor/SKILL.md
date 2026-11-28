---
name: doctor
description: List the issues whose profile is incorrect - a label, a status, a worktree or a commit that contradicts the issue's place on the map - each with its probable place and the contradictions in words. Read-only. Use when the owner types /saani:doctor, or asks which issues are mislabelled or in the wrong place.
argument-hint: "[--json]"
---

# /saani:doctor: the issues with an incorrect profile

**Arguments:** `$ARGUMENTS`.

1. Run `saani doctor $ARGUMENTS`. It changes nothing on GitHub; its exit code is 1 when an issue's profile is incorrect, 0 when every
   one is clean.
2. Show the list, then say for each issue what the owner would change (the label to remove, the status to set) to make its profile correct.
   Fix nothing yourself unless the owner asks.

## Running saani
Run `saani` with the Bash tool: the plugin's `bin/` puts it on that shell's PATH. If it is not found, run
`python -I "${CLAUDE_PLUGIN_ROOT}/saani.py"` instead. Run it from the project's folder (where saani.toml is). A command that fails: show its
message as it is, say what it means, never work around it.
