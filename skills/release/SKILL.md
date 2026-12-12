---
name: release
description: Write the release notes from the GitHub issues of a milestone or a pull request (by issue Type, with each issue's Result line and the commits that landed it), open or update the release pull request (dev to main, with Closes and refs lines), or create a GitHub release by hand. Use when the owner types /saani:release notes <milestone>, /saani:release notes --pr <N>, /saani:release pr or /saani:release create <version>.
disable-model-invocation: true
argument-hint: "notes <milestone> | notes --pr <N> [--short] [--post] | pr [--dry-run] | create <version> [--target sha] [--from-pr N | --milestone title | --notes-file file]"
---

# /saani:release: the release notes and the GitHub releases

**Arguments:** `$ARGUMENTS`.

1. Run `saani release $ARGUMENTS`. `notes` writes nothing to GitHub unless `--post` is in the arguments; `create` creates the GitHub
   release `v<version>` (or edits the notes of one that exists: a tag is never moved). Add `--post` only when the owner asked for it.
   `saani merge` already creates the release when a merge changes the version (`[release] version_file`).
   `pr` opens or updates the one integration -> production pull request (`--dry-run` writes nothing) and refuses, with the next step,
   unless the version in `[release] version_file` is higher than production's. Its lines: `Closes #n` when nothing is left for the
   owner (At a glance Auto yes, or Auto no with Needs the owner No), `refs #n` when Auto is partly, Needs the owner is an answer or an
   action, the issue has an open sub-issue, or it has no At a glance.
   **Milestones (with `[release] version_file`; without it nothing of this runs, and the output says so):** `pr` creates the milestone
   `v<version>` when it is missing, sets it on the pull request and moves into it each issue the pull request closes (`Closes #n`); a
   `refs #n` issue keeps its milestone. `create` moves the closed issues of its notes into `v<version>` and closes it. Both refuse while an
   open milestone carries the name of a release that exists: show the refusal and its fix (rename it to the next version, or move its
   issues and close it); never rename or move it yourself unless the owner asks.
   **Release check (`pr` without `--dry-run`, after the pull request is opened or updated):** start the `saani:reviewer` subagent in
   its release mode (model opus) with the pull request's number. It checks each issue listed with `Closes #n` against its acceptance
   criteria on the PR's head. Post its summary (the issues checked, met or not, each with its link) on the PR with `gh pr comment <n>
   --body-file <file>`. For each unmet criterion run `saani comment <issue> question --field Criterion="<the criterion>" --text
   "<what dev has, and the recommendation: finish it, or refs instead of Closes>"`. When every criterion is met, ask the owner nothing.
   With `--dry-run` there is no pull request and no review. Never change the pull request's lines.
2. Show the output as it is. For notes, say which issues have no `## Result` (their line is the title alone). For `create`, say what it
   did: created, or only edited the notes, and the milestone's moves and close. For `pr`, say which issues moved into the milestone.

## Running saani
Run `saani` with the Bash tool: the plugin's `bin/` puts it on that shell's PATH. If it is not found, run
`python -I "${CLAUDE_PLUGIN_ROOT}/saani.py"` instead. Run it from the project's folder (where saani.toml is). A command that fails: show its
message as it is, say what it means, never work around it.
