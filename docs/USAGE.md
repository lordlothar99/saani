# Using Saani

## The auto run
You talk to one **Claude Code** session. In an auto run it works through the open issues by itself, hands each one to worker subagents
and lands it, while Saani's commands and its guard keep the work safe.

1. **Start it.** In Claude Code, `/saani:auto away` (or `/saani:auto away 12 15` for chosen issues). Claude asks its questions first,
   one at a time, while you are still there. Then it starts the run in a headless Claude Code session in the background, so nothing waits
   for an approval while you are gone. `/saani:auto here` runs the same in your own session and asks you whenever it needs to; plain
   `/saani:auto` asks which.
2. **The run.** By default up to 2 issues in flight per project, sized from the machine (`[auto] parallel` sets up to 10; a warning above 5). For each: its own worktree (`saani start`), a coder subagent, a reviewer
   subagent on the diff (a change of a few lines Claude makes itself), then `saani land`: a lock, a merge, the landing tests, a push
   to `dev`. As soon as one issue lands, the next eligible one starts. Stop rules end it early (40 refusals, 10 of the same reason in
   a row, 10 hours).
3. **The guard.** A plugin hook that decides every tool call of the run at once, never asking: it allows the run's work and refuses
   what a run must never do (push outside `saani land`, merge, read secrets, edit outside its worktrees, run anything off its list).
4. **The end.** One `dev` -> `main` pull request, its CI run (`saani ci`), and a report on it: what landed, what waits for you and
   why, the refusals, the cost. `saani auto status` shows a running run. The run is switched off when it is done: by a small watcher
   when an away session ends, by the skill after the report of a `here` run (`/saani:auto off` in your own session ends it any time).
   Add `--keep-on`, as in `/saani:auto away --keep-on`, and the run stays on and keeps taking issues that become eligible while it works
   (nothing is spent while it waits) until a stop rule or an hour without work ends it the normal way. (In v1.1.0, `--keep-on` only meant that
   the watcher did not switch the run off when the session ended; since #70 it is this.)
5. **Your word.** `/saani:merge` merges the pull request once its CI is green, relabels the issues, removes the run's folder and,
   when the merge changes the version, creates the GitHub release `v<version>` with notes written from the issues.
   `/saani:merge --deploy` (or `/saani:deploy` later) then deploys, if the project deploys.

## The map
`saani ui` (or `/saani:ui`) opens the map: one settlement for each step of an issue's life, each issue a vehicle parked at its step.
Every place has a "?" next to its name in its popup: the tooltip says exactly what puts an issue there (its label, branch, worktree, session
and GitHub status). The "?" menu in the bottom right has a **Places and their rules** button that lists them all, in the order the map
decides when an issue fits several:

![The "Places and their rules" help popup (synthetic sample data): the ten rules that decide which place an issue sits in, then each place with the conditions that must all be true for an issue to be there](images/places.png)

## At the keyboard
Every step of the auto run is also a command of its own. In a **terminal**, run `saani <command>` from your project's folder; in
**Claude Code**, type the slash command or ask in your own words, and Claude also reads the output and explains it.
```bash
saani start 42        # worktree ../webshop-wt/42-<slug> on feat/42-<slug>, from origin/dev
# ... Claude (or you) codes and commits, with "refs #42", Why: and Undo:
saani land --worktree ../webshop-wt/42-<slug>   # lock → merge dev → rebuild → landing tests → push → clean up
```

| Terminal | Claude Code | What it does |
|---|---|---|
| `saani auto ...` | `/saani:auto [here\|away] [--keep-on] [N ...]` | the auto run above (`auto pick`: the issues it may take now; `auto status`, `auto report`, `auto off --run ID`) |
| `saani ui [--open]` | `/saani:ui` | the map at `http://127.0.0.1:8771` (this machine only, read-only; the kanban page at `/kanban`): issues, worktrees, test jobs, one figure per running subagent, the release pull request, a Status panel (agents working, the release PR's CI light), the signs behind a "?" button (with a Places and their rules help, and a "?" tooltip in each place's popup that gives its criteria; ending with the Saani release or commit that serves the map); "Stale" when Saani does not answer |
| `saani projects [list\|add [FOLDER]\|remove OWNER/NAME]` | `/saani:projects` | the projects the map's selector offers: one map shows them all |
| `saani status` | `/saani:status` | what runs, what is blocked or waits in Saani's machinery (or: no activity); `--stats`: landings, test queue medians |
| `saani start <n> [--hotfix]` | `/saani:start 42` | a worktree and branch for issue `n` from the integration branch (a hotfix starts from the prod tag) |
| `saani land [--dry-run] [--worktree P]` | `/saani:land` | land a worktree: lock, merge, rebuild, landing tests, push, clean up |
| `saani test [--kind landing\|full] [--fresh] -- <cmd>` | `/saani:test`, `/saani:test full` | a test command through the machine-wide queue (a green result for the same tree and command is reused; `--fresh` runs anyway) |
| `saani comment <n> <kind>` | `/saani:comment 42 blocked` | a status comment on an issue and its label (`start`, `land` and `ci` post theirs by themselves) |
| `saani review diff <n>` | `/saani:review diff 42` | the diff a review must read: the commits after the issue's last recorded review, or all of it |
| `saani merge [PR] [--deploy [--skip-ci WHY]] [--dry-run]` | `/saani:merge` | merge the green `dev` -> `main` pull request, relabel, clean up, create the release when the version changed |
| `saani deploy [--dry-run] [--skip-ci WHY]` | `/saani:deploy` | CI green, no issue says "⛔ Do not deploy", checks, dry run, deploy, log, prod tag, issues commented, GitHub Deployment recorded; `--skip-ci` (the owner's) skips only the CI gate, the reason goes into the log |
| `saani sentinel <name> \| --list` | `/saani:sentinel [name]` | one named, read-only diagnostic on the project's server through its restricted key (`[sentinel]`), its output redacted before Claude reads it |
| `saani release notes <milestone> \| --pr N` | `/saani:release notes v1.0.0` | the release notes from the issues: by Type, each with its Result line and its commits |
| `saani release pr [--dry-run]` | `/saani:release pr` | opens or updates the one dev -> main release pull request: the notes, `Closes #n` / `refs #n` lines, the milestone `v<version>` with the issues it closes; refuses unless the version is bumped |
| `saani release create <version>` | `/saani:release create 1.2.0` | the GitHub release by hand (`saani merge` makes it by itself) |
| `saani prune [--dry-run]` | `/saani:prune` | delete merged branches and finished auto runs (Claude shows the list and asks first) |
| `saani ci status\|sync\|pr\|merged\|place` | `/saani:ci pr` | CI where `[ci] where` says: GitHub Actions (a private repo within its free minutes, a public one without a budget) with the PC as fallback, or always the PC (`local`) |
| `saani kpis [--baseline]` | `/saani:kpis` | issues landed per day, conflicts by file, flaky tests (JSON: `flaky`, `flaky_tests`), test waits, tokens and estimated cost |
| `saani eval pick\|run\|report\|clean` | `/saani:eval pick --count 30` | replay landed issues with a candidate coder model (`run --set FILE --coder-model M --budget USD`, spends tokens), the reviewer fixed on Opus: hidden tests, criteria, cost and time beside the original landing; never reaches GitHub ([SAANI.md, Eval](SAANI.md#eval)) |
| `saani doctor [--json]` | `/saani:doctor` | the issues whose profile is incorrect (a label, status, worktree or commit that contradicts their place), each with its probable place and the contradictions in words; read-only, exit code 1 when one is found. After the list it prints warnings (text output; they never change the exit code): an issue an auto run could take whose At a glance table Saani cannot read, an At a glance Parent or Blocked by row that contradicts GitHub's own links, and the drift between the releases and the milestones |
| `saani progress run\|show\|watch` | `/saani:progress` | progress bar and time left for a background test run |

`saani check-msg` (the commit-msg hook) and `saani guard` (the plugin's hook) are run by git and Claude Code, not by you. Claude never
runs `/saani:start`, `/saani:land`, `/saani:merge`, `/saani:deploy`, `/saani:prune`, `/saani:release` or `/saani:eval` on its own: you type them, or
ask for them. In an auto run Claude starts and lands each issue itself, because you started the run for that; it never merges or
deploys. Every option: [SAANI.md](SAANI.md#commands).

## The plugin
A slash command for every `saani` command, the auto skill, the worker subagents `saani:coder`, `saani:reviewer`, `saani:tester`,
`saani:planner`, `saani:designer`, `saani:researcher` and `saani:deployer` (each on a model that fits the job), and the guard hook. Details:
[PLUGIN.md](PLUGIN.md).
