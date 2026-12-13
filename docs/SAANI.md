# Saani

Saani is how an AI workshop builds a GitHub project. The owner talks to one contact, **Claude Code** (the main session), which
plans the work, hands parts of it to **workers** (Claude Code subagents, each with a model that fits its job), checks what they bring back
and reports. Saani is the set of commands, rules and pages that keeps that workshop safe and fast: one worktree per task, landings one at a
time, one test queue for the whole PC, CI within GitHub's free minutes, long unattended runs, and a map that shows every issue on its way.
The main way to use it is the auto run ("An auto run", below): Claude Code takes the open issues by itself, under the guard, and ends with
one pull request and a report; the owner's `saani merge` merges it and creates the release. Each step is also a command for the owner at
the keyboard ("Commands").

The status of each feature lives in its GitHub issue (epic: Saani v1), never in this page. The settings of a project live in its
`saani.toml` ([CONFIG.md](CONFIG.md)).

## Principles
- **One contact.** The owner speaks with Claude Code. Claude Code delegates, follows up, decides what comes back to the owner, and asks
  one question at a time, with a recommendation.
- **The right model for each job, from any provider.** A worker is defined by its role and its contract (a task in; a result and its cost
  out), never by a vendor. Each role gets the cheapest model that meets its quality bar, measured. No model at all where a script does the
  job.
- **GitHub CI within the free minutes, the PC for the rest.** `[ci] where` chooses: `cloud` is GitHub Actions as much as the free plan
  allows (2,000 minutes a month for private repositories, one pool for the whole account; a public repository has no budget), the PC for
  the rest, decided job by job (`saani ci`); `local` is always the PC. A pull request does not start
  CI by itself: Saani starts it.
- **One worktree per task.** Each task gets its own folder, `<wt>/<issue>-<slug>`, on a branch `<type>/<issue>-<slug>` made from the
  integration branch. Two workers never share a folder. The type comes from the issue's GitHub Type (`[issues] types`); an issue without a
  Type is refused, and a branch's prefix is never renamed if the Type changes later.
- **Landing one at a time.** A finished task takes the landing lock, merges the integration branch, rebuilds the generated files, runs
  the landing tests again and pushes; a conflict goes back to its coder. Then the next one. Claude Code runs `saani land`, never a worker.
- **One test queue.** The tests are the only heavy load on the PC (the models run remotely). One runner takes test jobs in order and gives
  each the whole machine: landings first, then the landing tests, then full runs.
- **The record of a change is its commit message**: `refs #n`, the trailers `Why:` and `Undo:`, then a comment on the issue. A commit on a
  worker's branch or on the integration branch without them is refused (the commit-msg hook, and `land` checks every commit).
- **Narrow keys.** No worker holds a key that can do more than its one job (Deployer: a deploy-only key behind the owner's tap, see
  "Deploy"; Sentinel: a key restricted on the server to named read-only diagnostics, see "Sentinel" and the owner's setup guide and security checklist, docs/SENTINEL.md). A passphrase is never pasted into
  a chat. `saani/redact.py` is the step `saani sentinel` puts between what a server prints and a model: secrets always redacted, the project's own
  patterns, then emails, IP addresses, paths, host names, phone numbers and random-looking strings, each with a switch in the module;
  through `[sentinel]` only emails and IP addresses can be switched off (`redact_emails`, `redact_ips`), the rest is always on. On input
  it cannot read it gives no output.

## At a glance
```mermaid
flowchart TB
    owner(["The owner"])
    architect["Claude Code<br/>plans, delegates, reviews, reports"]
    owner <-->|one contact| architect
    subgraph workers["Workers · Claude Code subagents, a coder per worktree"]
        coder["Coder"]
        tester["Tester"]
        reviewer["Reviewer"]
        planner["Planner"]
        designer["Designer"]
        researcher["Researcher"]
        deployer["Deployer"]
    end
    architect --> coder & tester & reviewer & planner & designer & researcher & deployer
    subgraph pc["The owner's PC"]
        queue[["Test queue<br/>one job at a time"]]
        lock{{"Landing lock<br/>one landing at a time"}}
        placer{"CI placement<br/>job cost vs free minutes left"}
        localci["CI on the PC"]
    end
    coder & tester -->|saani test| queue
    architect -->|saani land| lock
    subgraph github["GitHub"]
        integ[("integration branch")]
        prod[("production branch")]
        actions["GitHub Actions"]
    end
    lock -->|fast-forward| integ
    integ --> placer
    placer -->|minutes left| actions
    placer -->|quota low or refused| localci
    actions -->|green: saani merge| prod
    localci -->|green: saani merge| prod
```

## Commands
`python -I saani.py <command>`, from inside the project's checkout ([INSTALL.md](INSTALL.md) for a shorter `saani`).

| Command | What it does |
|---|---|
| `saani start <n>` | Reads issue `n`'s Type (refused without one), makes `<wt>/<n>-<slug>` on `<type>/<n>-<slug>` from `origin/<integration>` (or reuses the issue's existing local branch), **claims the issue by pushing that branch to origin** (#100: a second `saani start <n>`, here or in another clone, finds the branch on origin and refuses, naming the branch and the worktree if it is local; a push that fails, offline or refused, stops the start with the reason and leaves no worktree; `saani land` deletes the remote branch as it does the local one), makes `build/` and copies in the newest timing report, switches on the commit-msg hook for that worktree when the project has `.githooks/`, assigns the issue to the owner. `--slug` names it, `--no-assign` skips the assignment, `--no-comment` skips the `Started` comment (branch, worktree folder name). Warns when the issue has no milestone. |
| `saani start <n> --hotfix` | An urgent fix for production: `<type>/<n>-hotfix-<slug>` from the prod tag (what is live), any Type (none: `[issues] hotfix_default_type`); it lists the production commits that are not live, as a warning. `land` on such a branch never touches the integration branch: the landing tests against production, the branch pushed, the pull request into production opened. |
| `saani land` | From inside the worktree: the checks, the lock, the merge, the generated files rebuilt, the landing tests, `git push origin HEAD:<integration>` (never forced), the lock released, the landing recorded, the landing journaled, commented on the issue (the `On dev` kind) and the issue labelled `in-dev` (`--no-comment` only prints that step; when `gh` refuses it prints it too), then the worktree and its local branch removed (all of it runs before the removal, which deletes the worktree's own files; a step that fails prints a `next:` line and the others still run). When `git worktree remove` fails, the message says what is left: still registered (the worktree and branch stay), or unregistered with a folder left behind (the local branch is deleted and Saani deletes the folder itself, read-only files included, retrying for a few seconds; only a folder that stays locked is named for you to remove). `--keep` leaves them, `--dry-run` only checks, `--worktree <path>` lands that worktree from any folder (an auto run cannot change folder). Last (#138), the main checkout is fast-forwarded to the landed commit (`git merge --ff-only --no-overwrite-ignore`, never a reset, a rebase, a merge commit or a force), so the code run from it (Saani's own, when Saani lands on itself: the next `saani auto pick`, the guard, the skill) is the landed code; only when it is on the integration branch, `git status` reads it and finds no change (staged or not), no untracked or ignored file or folder sits on a path the landed commits add (a renamed-to path included, and a file where they add a folder), and it has no commit of its own. Otherwise it is left as it is, with one line naming the reason (another branch, `git status` failed, local changes, a file in the way, a commit of its own, git refused the merge) and the command to run by hand; a main checkout that already holds the landed commit is left quietly; the owner's worktrees are never touched. |
| `saani comment <n> <kind> [--text T \| --body-file PATH] [--field K=V ...] [--dry-run]` | Posts a status comment on issue `n` and applies the kind's label change (Status comments, below). `review` also records the reviewed commit and the diff hash (`--worktree PATH`; Review cache, below). |
| `saani review diff <n> [--worktree PATH]` | Prints the diff a review of issue `n` must read: the commits after its last recorded review, or the whole diff (Review cache, below). |
| `saani status sync [--apply]` | Gives each open issue the GitHub status its state implies (Issue statuses, below): a worktree -> In progress, `in_dev` / `in_main` -> In review, a milestone and no status -> Todo, no status -> Backlog; only forward, and a status you set on an issue nobody works on is left. Without `--apply` it prints what would move. Nothing to do on a repo without statuses. |
| `saani status list [step] [--json]` | The open issues in a step's status (default `backlog`), ordered by milestone (by version, none last) then number: number, milestone, Type, title; `--json` for the skill. Says so on a repo without statuses. |
| `saani status set <n> <step> [--dry-run]` | The owner's own move of one open issue to the status of a step (`backlog`, `todo`, `started`, `review`, `done`: the names in `[status] names`, then by category), in any direction, which Saani's own steps never do. Refuses a closed issue (closing and reopening are the owner's) and an unknown step; on a repo without statuses it says so and does nothing. `--dry-run` prints the status it would set. The `/saani:auto` Backlog review uses it to move an issue to Todo. |
| `saani status [--stats]` | What runs, what is blocked, what waits in Saani's machinery: one line per activity (the auto run; a landing holding the lock, or `held (unreadable lock)`; a test run in the queue; a job waiting for the runner: blocked, on what, since when), or one line saying there is no machinery activity; then the open worktrees with no landing or tests in them. Roles (Architect, coder, tester, reviewer) are not visible to Saani, and neither is what a Claude session is thinking or editing, so the lines name what Saani can see (the issue of the worktree, the kind of test run) and not a role. A runner whose process is gone is not reported as running. A test run started outside the queue is looked for in the process list (PowerShell on Windows, `ps` elsewhere, about 4 s at most, best effort) and shown as `tests outside the queue` with its pid, since when, and only the executable's file name and the word that matched, never the command line. Detected: `pytest` or `py.test` as the executable; `python` or `py` with `pytest`, `py.test` or `unittest` among its first three arguments (`python -m pytest`); a `[tests]` `landing` or `full` command of any executable, when the process's words start or end with the command's words. Not detected: a test run by other means (a script of another name, a test run in an editor); those show as idle. When the list cannot be read, the output says `queue idle, but tests may run outside it`. `--stats` prints instead (no process list read): the landing counts, the merged branches and finished auto runs waiting for `prune`, and the test queue's median waits and runs. First, a warning when the worktrees folder is outside every working directory of a Claude Code session of the project (not inside the main checkout, and under no `permissions.additionalDirectories` entry of `.claude/settings.json`, `.claude/settings.local.json` or the user's `settings.json`, in `CLAUDE_CONFIG_DIR` when set), with the line to add: without it every `cd` into a worktree, the agents' included, asks the owner. It only reads those files; a relative entry is taken from the main checkout (Claude Code does not document its base, so the warning gives an absolute path). |
| `saani auto pick [--json] [--limit N] [--only N ...] [--wait MINUTES]` | The issues an auto run may take now, in the run's order (milestone: versions ascending, then other named milestones alphabetically, then none; then the Type whose `[issues] types` prefix is `bug`; then the number; up to 500 open issues are read; `--only` takes just those numbers, before the overlap check), read from one `gh issue list` and each issue's At a glance table: `Auto` yes or partly (no table: eligible, flagged), not blocked, no needs-the-owner row, none of the `answer`, `act`, `idea`, `in_dev` or `in_main` labels, not already in a worktree ("already in a worktree") or on a worker branch ("has a worker branch"), and a Type from `[issues] types`; when the repo has GitHub issue statuses, every ready issue except those in Backlog or with no status (an issue nobody triaged), the ones named with `--only` too (Issue statuses, below; Todo and the other statuses are eligible; else `in Backlog` or `no status (Backlog)`; a failure to read the statuses stops the pick). The others are listed with their reason (`no Type`, `blocked by #n` (the still-open blockers; a blocker already on dev or main counts as done), `overlaps #m (path)`...). A `gh` failure stops it with gh's message, never an empty list; options `--json`, `--limit` and `--only` need `pick`, `--id` does not go with it. It also says the free slots (`[auto] parallel` less the issues this run started; the owner's own worktrees take no slot). `--json`: `{slots, parallel, running (this run's issues), owner_running, eligible, skipped, note, warning}`, `note` when there is nothing to start, `warning` when `[auto] parallel` is above 5 (the text output prints it too, and so do `saani auto on` and `saani auto away` at the start of a run), and when the main checkout is on the integration branch and behind `origin/<integration>` (#138: its HEAD a strict ancestor of it, so the code run from it is not the landed code; ahead or diverged is no warning; one `git rev-parse`, then one `git merge-base --is-ancestor` only when they differ, no fetch of its own; journaled as a `stale` line when a run is on, once per change); two warnings are joined with `; `. `--wait MINUTES` (#70, Keep-on mode below; the minutes to wait for an issue, not the run's mode): blocks, checking every 3 minutes, until an issue is eligible, the minutes are up (empty `eligible`) or a stop rule of the run is reached (`stop`); prints that JSON plus `waited_minutes` and `keep_on_quiet_minutes`. A script, no model; inside a run it journals why it gave nothing (`pick` and `stop` lines), nothing else. |
| `saani auto [--id ID]` | A throwaway worktree for an auto run: folder `auto-<YYYY-MM-DD_HHMM>` beside the workers' worktrees, branch `auto/<same id>` from the integration branch (never landed; `saani prune` removes it once the run is off, it started more than 2 hours ago and the branch has no commit beyond the integration branch, `saani ci merged` once it is merged; a run that is on, or a branch with commits of its own, is kept and `saani prune` names the reason; below). |
| `saani auto on [--id ID] [--folder PATH] [--deploy] [--here]` | Starts the run's record (`--here`: the interactive sub-mode, the record with `"mode": "here"` and the line `saani auto: here <id> folder=<path>`, which is not the guard's marker, so the session stays in present mode): validates the id and the folder (an existing worktree of this project inside the workers' worktrees folder, not that folder itself, whose main checkout has `saani.toml`; default the current one; the id is `--id`'s, else the folder's name without `auto-`), writes `saani-auto-run.json` in the repository's shared git folder (id, start in UTC, folder, deploy flag, the stop limits) and prints, on success only and as the last line of its output, exactly one line `saani auto: on <id> folder=<absolute run folder>` (nothing like it on failure). The guard registers the Claude Code session after the command exited 0, cued by that line (the process has not the hook's session id), so it must be the whole Bash command. A run that is already on (and not older than the guard's 12 hours) is refused. Inside an auto run the guard refuses `on`, `off` and plain `saani auto` (the worktree maker): make the run's worktree first, in present mode. |
| `saani auto away [--id ID] [--folder PATH] [--only N ...] [--deploy] [--keep-on] [--model MODEL] [--effort LEVEL] [--autocompact WINDOW]` | The away sub-mode's start, from the owner's session: validates the folder as `on` does, then starts a watcher (`saani auto watch`, below) detached, from the main checkout, its output appended to `build/saani-auto-<id>.log`. The watcher runs `claude -p "/saani:auto run <id> --folder <path> [--deploy] [--keep-on] [N ...]" [--model MODEL] [--effort LEVEL] [--autocompact WINDOW] --permission-mode auto --permission-prompts none` with `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0` so it waits for its background coders, records the session's process id in `build/saani-auto-<id>.pid`, waits for it, and then switches the run off by itself (`saani auto off --run <id>`, in-process; the log gets a line). `--keep-on` only adds the keep-on mode to the session's prompt (below, Keep-on mode). `--model` (an alias `sonnet`, `opus`, `haiku`, or a full id `claude-...`; anything else is refused with those forms) sets the model of the run's main session and overrides `[auto] model` of `saani.toml`; with neither, no `--model` is passed and the session runs on the machine's default. The watcher gets the resolved model as its own `--model` argument and the same `claude` argv (built by the runner function, `saani/runner.py`, which an eval's sessions use too, with flags of their own added) is used by `away`, `watch` and the command printed for a start by hand (which carries the variable `SAANI_AUTO_MODEL` too, so the record says the model); the run's record `saani-auto-run.json` holds it as `model` (null when none), and `saani auto status`, `saani auto report` and the lines `away` prints say `model: <model>` or `the machine's default`. `--effort` (`low`, `medium`, `high`, `xhigh`, `max`) and `--autocompact` (`auto`, or 100000 tokens or more) work the same way over `[auto] effort` and `[auto] autocompact` (variables `SAANI_AUTO_EFFORT` and `SAANI_AUTO_AUTOCOMPACT`, record keys `effort` and `autocompact`), and the watcher gets each as its own argument. Prints the id, the log, how to follow and how the run ends. A warning (not a refusal) when Claude Code does not trust the main folder yet. Exit 2, with the command to start by hand (which has no watcher: end the run with `/saani:auto off`), when `claude` is not on the PATH or the watcher cannot start. The guard refuses it inside a run (below, An auto run). |
| `saani auto watch --id ID --folder PATH [--only N ...] [--deploy] [--keep-on] [--model MODEL] [--effort LEVEL] [--autocompact WINDOW]` | What `saani auto away` starts (with the model, effort and auto-compact window `away` resolved); never typed by the owner or a run (the guard's allowlist does not know it, so a run is refused it). It runs the session as above and then ends the run if the record is that of `ID` (a failing session, or one that could not start, ends it too); it always exits 0 and logs `session ended with code N; run switched off` or `session could not start (...)`. |
| `saani auto status [--check]` | The run's id, start, elapsed time, folder, deploy flag, the refusals so far from the guard's log (in all and by reason) and each stop rule with how close it is; for an away run, a warning when its process is gone while the run is still on. `--check` exits 3 when a rule is reached, saying which, else 0 (no run: 0); with a run on, it also prints (and journals) `pick`'s warning when the main checkout is behind the landed code (#138), without changing the exit code. |
| `saani auto end [--json]` | What the End does about the release pull request: the commits the integration branch is ahead of production, the open pull request, `open`, `update` or `none`, and the no-bump note. Changes nothing. |
| `saani auto report [--pr N] [--post] [--reason TEXT]` | The run's report (below), printed and written to `build/saani-auto-<id>.md` in the main checkout. `--post` comments it on pull request `--pr N` (`gh pr comment --body-file`). |
| `saani auto off [--run ID]` | The owner's end of the run (`/saani:auto off` in the owner's session runs it): the guard refuses it inside the run, so a run never switches itself off. Prints the run's summary, removes the guard's registry entries of the run (every session that registered it: `guard.turn_off_run`) and the record. `--run ID` ends that run even when this repository holds no record of it; it removes only the entries made for this repository's main checkout, never another project's run of the same id. The journal and the report stay in `build/`. An unended run is over after 12 hours anyway. |
| `saani prune [--dry-run] [--local-only]` | Deletes the merged branches: local ones inside production or the integration branch, on GitHub the ones inside production; never those two or a branch checked out in a worktree. A worker branch on GitHub whose tip commit does not name its own issue (`#<n>`) is a claim made by `saani start` (#100) that has no commit yet, even if it already sits inside production (started right after a release): prune keeps it. An `auto/*` branch (or an old `longrun/*` one) goes with its folder once the run is finished: merged into production or the integration branch, nothing uncommitted in the folder, and started more than 12 hours ago (the run's own limit is 10); a run's folder holds no commits, so its age is what tells it from one still working. A run that finished with nothing landed (no pull request, so never merged) goes too, at once: the run is off (no run record, or the record is for another id) and the branch has no commit beyond the integration branch, with nothing uncommitted in the folder. A run that is on (its record names its id or its folder; a record that cannot be read keeps every run), one that started less than 2 hours ago (between `saani auto` and `saani auto on`), an `auto/*` branch with commits not on the integration branch (or one that cannot be compared with it), or a folder that is dirty or missing is left alone and named with the reason (`kept the auto run <branch>: ...`). **Leftover worktree folders:** after a landing git sometimes cannot delete a worktree's folder (a process has it as its current folder on Windows), so it stays, unregistered. A leftover is a folder in the worktrees folder, named as Saani names its worktrees (`<n>-<slug>` or `auto-<id>`; any other folder is never touched), that git no longer knows as a worktree and that holds only git-ignored generated files (`build/`, `__pycache__`, `.pytest_cache`...), or nothing (an empty one only when a minute old, so a `saani start` that is still making its worktree is safe); nothing is touched when the worktrees folder is or holds the main checkout; `saani prune` removes them (`--dry-run` lists them), and `saani start`, `land` and `status` do it by themselves, so nobody types it (an auto run cannot run `prune`). Done in Python (`shutil`), never a shell command. Never a registered worktree, never the folder the command runs in or the auto run's own folder, never a link, never a folder with a file git does not ignore (a tracked or new file): that one is listed and left alone, with the file named. A folder still in use is not an error: it is tried again at the next call (`saani land` says so). GitHub's own "Automatically delete head branches" stays off (it would delete `dev` after every `dev` into `main` pull request); the workflow `.github/workflows/delete-merged-branch.yml` deletes the head branch of a merged pull request into production instead, except `main`, `master` and `dev`. |
| `saani merge [PR] [--deploy [--skip-ci WHY]] [--dry-run]` | The owner's one word at the end of an auto run. Finds the open integration -> production pull request (the number given, else the only one; none or several are refused) and refuses unless it is open, between those two branches, mergeable, and its CI is green on the exact head: the `[ci] status_context` status is `success` and no check run failed or is still running (each refusal says the next step, e.g. `saani ci pr`). Merges with a merge commit (`gh pr merge --merge`: never squash or rebase, the trailers stay; never `--delete-branch`, the head is the integration branch), then does what `saani ci merged` does, then, when `[release] version_file` is set and the pull request changed the version in it, creates the GitHub release and closes its milestone `v<version>` with the issues the merge closed in it (below, Releases); with `version_file`, an open milestone named after a release that exists refuses the merge. `--deploy` then runs `saani deploy` (below), with `--skip-ci` if given (it never skips the pull request's own CI). `--dry-run` checks and prints, merges nothing. |
| `saani deploy [--dry-run] [--skip-ci WHY]` | The deployer (below): CI green on the production head (a commit with the tree of a green parent counts), the project's own CI deploy on that commit waited for, no issue in production since the prod tag whose Deploy row says not to deploy ("⛔", "Do not deploy"), the `[deploy]` checks and dry run, the deploy with a timeout, its log, the prod tag moved, `✔ Deployed` and the close on each `in-main` issue of the range. `--dry-run` stops after the dry run and prints the command (the key as `<key>`). `--skip-ci` (the owner's) skips only the CI gate (below). |
| `saani sentinel <name> \| --list \| <name> --dry-run` | One named diagnostic from `[sentinel] scripts` on the project's server, through its restricted key; prints the output redacted, exit code 0 to 5 (below, Sentinel). `--list`: the names; `--dry-run`: the ssh command with `<key>`. |
| `saani test [--kind landing\|full] [--worktree PATH] [--fresh] -- <cmd>` | Runs a test command through the test queue: `landing` (the default) or `full`; the old `tier1` still runs, as `landing`. A clean checkout whose tree and command already passed reuses that result (see The test queue); `--fresh` runs anyway. `--worktree` runs it in that worktree of the project instead of the current folder's checkout, so an agent never needs a `cd` (a subagent's `cd` does not last, and Claude Code asks before `cd <folder> && <command>`). |
| `saani check-msg <file>` | The commit-msg hook. |
| `saani guard` | The plugin's Claude Code hook before every tool call and after every Bash call (below, The guard): JSON on stdin, a decision on stdout during an auto run, nothing otherwise. |
| `saani ci status\|sync\|pr\|merged\|place` | Hybrid CI (below). `ci pr` also posts `In PR` on the issues the pull request names, `ci merged` posts `On main` on those it relabels. |
| `saani kpis [--since D] [--until D] [--baseline] [--json]` | The numbers over a window (below). |
| `saani eval pick --count N [--since DATE]` | The set of an eval (below, Eval): the most recently landed issues that are closed, have a `## Result`, acceptance criteria, `refs #n` commits on `origin/<integration>` and test files among them; written to `build/saani-eval-set-<stamp>.json`, reusable. |
| `saani eval run --set FILE --coder-model M [--effort E] --budget USD [--id ID] [--max-rounds N] [--minutes M] [--json]` | Replays the set with a candidate coder and the fixed reviewer, within the budget; the report in `build/saani-eval-<id>.md` and `.json` (below, Eval). Spends tokens: the owner's, never an auto run's. |
| `saani eval retest --id ID [--json]` | The hidden tests of an eval scored again against a control (below, Eval): no model session, no spending. |
| `saani eval report --id ID [--json]` / `saani eval clean [--id ID] [--dry-run]` | An eval's report again; the eval's run folders and their repositories removed, nothing else (the reports and briefs in `build/` stay). |
| `saani doctor [--json] [--why] [--fix] [--fix-milestones] [--dry-run] [N ...]` | The issues whose profile is incorrect (below, Issues with an incorrect profile); the list writes nothing, only `--fix` (labels, status, comments) and `--fix-milestones` (milestones) do. Exit code 1 when one is found, 0 when every profile is clean. `saani status --doctor` also says how many there are. With issue numbers or `--why`: where each path went wrong; with `--fix`: the fix, `--dry-run` writes nothing (below, Where an issue's path went wrong). The text output ends with the drift between the releases and the milestones (below, Releases), a warning; only the owner's `--fix-milestones` (no issue numbers, never allowed in an auto run) makes its safe moves. |
| `saani release pr [--dry-run]` | The one integration -> production pull request, opened or updated: the notes of its issues, `Closes #n` (nothing left for the owner: Auto yes, or Auto no and Needs the owner No) or `refs #n` lines, the milestone `v<version>` (made when missing; each issue it closes moved into it; without `version_file`, the shared milestone, removed when they do not share one); refused unless `[release] version_file` is higher than production's, and while an open milestone carries the name of a release that exists (below, Releases). |
| `saani release create <version> [--target SHA] [--from-pr N \| --milestone TITLE \| --notes-file FILE]` | The GitHub release `v<version>` by hand (also for past versions; exactly one source of notes). Created on `--target` (default: the head of the production branch, resolved to its SHA and printed) with the notes of the pull request's or milestone's issues, or the file (an empty `--notes-file` or `--milestone` is refused). A release that already exists only has its notes edited. A tag that exists without a release is never moved: the release is made on the tag's commit (an annotated tag is peeled), and a `--target` at another commit is refused. A release is "latest" only when it is on the production head (else `--latest=false`). Then, with `[release] version_file`, the closed issues of its notes go into the milestone `v<version>`, which is closed. Prints what it did (below, Releases). |
| `saani release notes <milestone> \| --pr N [--short] [--post]` | The release notes, written from the GitHub issues (the CHANGELOG is frozen). Under each issue's line, the subject of each non-merge commit that references it (`refs #n` or a closing keyword, `Closes #n`, `Fixes #n`, `Resolves #n`, as `saani kpis` reads them), oldest first, never a merge commit, trailers never shown, repeats and the subject that repeats the title left out. The range: with `--pr`, the pull request's commits; with a milestone, `git log --no-merges` over `origin/<production>` and `origin/<integration>` (fetch first). Only when git finds nothing (a squash-merged repository), the commits named by the issue's `On dev` comments, merges left out. `--short`: the issue lines only. The milestone's issues that are closed or labelled `[labels] in_main`, or with `--pr N` the issues the pull request names with `refs #n` or a closing keyword in its body and commits; as Markdown grouped by the issue Type (REST `type.name`, in the order of `[issues] types`, untyped ones under "Other"), one line each: `#n Title: first sentence under the issue's ## Result` (the issue templates' heading; also `## Results` or `## Result:`, any case; the title alone when there is no Result, or it starts with a table or a code fence; a subheading under it is passed over; `e.g.`, `i.e.`, `etc.` and `vs.` do not end the sentence). With `--pr`, a `refs #n` that is a pull request or cannot be read is skipped with a warning. A `gh` failure stops with gh's message, never an empty list. Nothing is written without `--post`: with `--pr`, the pull request body's `## Release notes` section is set (replaced or appended, `gh pr edit`); with a milestone, the notes of the GitHub release tagged with the milestone's title are replaced (`gh release edit`); no such release is refused (creating one would tag a commit). |
| `saani ui [--open] [--json]` | The local map and kanban page (below): one map for every project in the list below, the one it starts in included. A second `saani ui` finds the running one and opens it. `saani map` and `saani board` are aliases. |
| `saani projects [list\|add [FOLDER]\|remove OWNER/NAME]` | The projects the map's selector offers, in `~/.saani/projects.toml`. |
| `saani progress run\|show\|watch` | A progress bar with the remaining time for a test run in the background. |

## Landing, in detail
- **Before the lock**, `land` refuses: a branch that is not a worker's, uncommitted changes, a commit without the trailers (merges
  excepted, and so is every commit already on `origin/<production>`: history there is never rewritten, so a change made on production
  can come back to the integration branch; the worker's own commits still need them), and a change to a frozen file (`[land] frozen`) once its mark is on the integration branch.
- **The lock** is a file in the repository's shared git folder (`.git/saani-landing.lock`), made atomically, so every worktree sees it. A
  second landing waits (`--wait`, 60 minutes by default); a lock whose process is gone (no such pid, or a pid reused by a program that started later) is taken over at once, and `saani status` marks it dead; a lock older than `lock_stale_hours` is taken over too (a holder that hangs).
- **Conflicts.** A conflict only in a generated file is solved by the landing (the integration copy, rebuilt next). Any other conflict stops
  the landing and releases the lock: the worker resolves it, commits, and lands again.
- **Generated files** (`[land] generated`, rebuilt by `[land] rebuild`) are rebuilt at landing and committed there, so workers never commit
  them.
- **Landing tests red** (after the one rerun below): the landing stops, the lock is released and nothing reaches the integration branch.
- **A push refused** (the integration branch moved): the landing merges again and retries, the landing tests again only when the new
  commits touch the branch's files, at most `push_attempts` times; then it stops and nothing reaches the integration branch.
- **Flaky tests: one rerun.** A red landing run whose failed tests can be read is rerun ONCE, on those tests alone, inside the queue
  (the ids are appended to the landing command: `<landing command> <test id>...`, so a landing command that already names a path
  reruns that path too, not the failed tests alone); if they pass the landing goes on and each one is recorded as flaky, if they fail
  again it stops with both runs' errors. The ids come from the output lines `FAILED <test id> - <first error line>` (pytest's short
  summary; any runner can print them). A red run is rerun only when every failure was read: exit code 1, every `FAILED` line parsed,
  and the summary's `N failed` equal to the ids read. Not rerun, the landing stops as before, with the reason in the landing row's
  `why`: another exit code (interrupted, crashed, timed out), an `ERROR ...` line (a collection or setup error), a run stopped early
  (`stopping after N failures`, `Interrupted`, `KeyboardInterrupt`, a fatal crash line), a count that does not match, no failed id,
  or more than 5 failed tests (something real broke). The rerun assumes the landing command is ONE pytest-like run: a command that
  chains stages with their own failure wording is not detected, so such a project has its runner print `saani-reran:`-style outcomes
  for every stage, or stays without the rerun (a runner that prints no `FAILED <id>` line is never rerun; there is no setting).
  A `saani-reran:` line counts only at column 0, after the last `FAILED` and summary line, for a test among the `FAILED` ids. A project whose runner already reruns a failed test
  alone prints `saani-reran: passed <test id>` or `saani-reran: failed <test id>`; Saani reads that outcome instead of rerunning twice
  (`passed`: recorded as flaky; `failed`: a real failure, no rerun). The record (test id, stage, first error line) is in the landing's
  row of `build/saani-landings.jsonl`, in the landing comment, and `saani kpis` counts it over the window.
- **Tests outside the queue.** Before the landing tests, `saani land` looks for a test run started outside the queue (the ones
  `saani status` lists): it warns, waits up to 10 minutes for it to end, then goes on (best effort: when the process list cannot be read
  it goes on at once).
- **Landing while a pull request is open**: a finished task lands at once. Each landing makes that pull request's CI stale; the CI runs once
  more right before the merge, and that run is the one that counts.
- **The measure**: each landing appends a line to `build/saani-landings.jsonl` of the main checkout; `saani status --stats` sums it, `saani kpis`
  splits it by file and by window.

## The test queue
Two test runs at once slow each other down and break browser tests with timeouts, so every test job waits for its turn and then has the
whole PC.
- **No daemon.** Each call writes a job file in the shared git folder (`.git/saani-tests/`), waits until it is the first waiting job, takes
  the runner lock (a file made atomically), runs, and releases it.
- **Priority:** kind `land` first (the run inside `saani land`, which holds the landing lock), then `landing` (the landing tests run
  ahead of a landing), then `full`; same priority by arrival. `land` is queued by `saani land` only: `saani test` offers `landing` and
  `full`.
- **Dead jobs** (the process is gone) and a runner lock whose holder is gone are dropped by the next caller.
- **Shared landing tests:** a second `landing` job of the same worktree, commit and command, queued while the first runs, takes the first
  one's result.
- **Reused green results:** a finished job that passed is kept (`.git/saani-tests/result-*.json`) under the git tree id of the tested
  checkout, the expanded command and the kind. A later job of a **clean** checkout (no uncommitted change, no untracked file that is not
  ignored) with the same tree, command and kind does not run: it prints `reused: green on <tree> at <time> (job <id>)` and the log line says
  `reused`. `saani land` reuses when its merged tree equals a tested one; a `full` run (the end of an auto run) also takes a green `landing`
  result of the same tree and command. Never reused: a dirty checkout, a red result (a red run also deletes the green one it contradicts),
  another command or tree, and `saani ci pr` (it always runs). `saani test --fresh` forces a run. The tree is read again when the job gets
  its turn and after the run: a result is stored only when the checkout was the same and clean before and after the run. The key is the
  tracked tree, the command and the kind only: anything outside the tracked tree is not in it (ignored files such as `build/`, git refs such
  as a `--base` branch, commit messages, environment variables, the interpreter and its packages), so use `--fresh` when a run depends on
  those. A result expires after 7 days and the store keeps at most the 100 newest (by finishing time, to the microsecond).
- **The measure:** one line per job in `build/saani-tests.jsonl` of the main checkout (`reused: true` for a reuse).

## Test tiers
| Tier | When | What runs | Setting |
|---|---|---|---|
| fast | while coding an issue | the quick checks and the tests of that issue | the coder's choice (no setting) |
| landing | before each landing | the tests a change can affect | `[tests] landing` |
| full | before a release, and the PC's CI | everything | `[tests] full` (after `[tests] check`) |

A project that cannot tell which tests a change affects sets `landing` to its whole suite; a faster one is the project's own script. The
old key `[tests] tier1` is still read as `landing`, with a message to rename it. Saani's own `landing` and `full` are both `python -m pytest -q`
(no paths), so a test file added or moved under `tests/` is in both tiers.

### Where Saani's own tests go
- One file per module or feature: `tests/test_<module>.py` for `saani/<module>.py` (`test_core.py`, `test_queue.py`, `test_status.py`...).
  A module with many tests is split by area, `tests/test_<module>_<area>.py`: the guard's are `test_guard.py` (Bash commands),
  `test_guard_sensitive.py` (secret files), `test_guard_paths.py`, `test_guard_deadline.py`, `test_guard_registry.py`, `test_guard_plugin.py`.
- Test names say the behaviour (`test_a_<thing>_is_<what>`). Cases that differ only by data are one `@pytest.mark.parametrize` test.
- Shared setup is a fixture in `tests/conftest.py` (`cfg`, `home`, `ctx`, and the git ones: `git`, `repo_copy`, `origin_clone`); helpers that
  are not fixtures go in a `tests/<area>_helpers.py` (`guard_helpers.py`). A helper two files need is moved there, not copied.
- A test never touches the machine's real home, queue, clock or network: use the `home` fixture, `tmp_path`, injected clocks and fakes. Git
  repositories are copied from the fixtures, not built command by command; a subprocess only where the test is about the command itself.

## CI within the free minutes
`saani ci`. `[ci] where` says where the CI runs: `cloud` (the default) or `local`; any other value is refused with the allowed ones named.
- `local`: the CI always runs on the PC; `saani ci sync` switches the small automatic workflows off; no billing API call is made.
- `cloud`: the CI runs on GitHub and falls back to the PC when GitHub cannot run it (quota out, billing refuses the job, workflow file not
  on the default branch yet). A **public** repository (read with a read-only `gh api repos/<repo>`; a failure to read it counts as private)
  skips the budget rules below and always goes to GitHub; a **private** one keeps them. A refused job falls back to the PC in both.

The budget rules, for a private repository in `cloud`: the minutes used this month come from GitHub's billing API (every repository of the
account: the free minutes are one pool).
- A **heavy** job (`[ci] jobs`, `heavy = true`: the pull request CI) runs on GitHub only if `reserve_minutes` stay after it and the month is
  not spending faster than it passes (`pace_slack`); otherwise on the PC.
- A **small** job runs on GitHub while any minute is left; `saani ci sync` switches the small automatic workflows (those with a `workflow`)
  on or off.
- A job GitHub **refuses** (no step ran: quota out or billing) falls back to the PC by itself.
- A project whose `[ci] workflow` file is not on GitHub's default branch yet has nothing to run there: `saani ci pr` runs the CI on the PC
  and says so in the status. `saani ci pr --pc` forces the PC whatever the budget says.
- On the PC, `saani ci pr` tests the pull request's head in a temporary worktree (`[tests] check`, then `[tests] full` through the test
  queue), removed after. Either way the result is the commit status `[ci] status_context` on the pull request's head.
- On GitHub, `saani ci pr` waits for the run it started (about as long as the run), so the session or the Bash call that ran it can end
  first. Right after the dispatch, it starts `saani ci finish` through a launcher that exits at once, so a kill of `ci pr`'s process tree
  does not reach it. It runs with no window, out of the session's process group and, when Windows allows it, out of its job; its output
  goes to build/saani-ci-finish.log. The finisher waits for the same run and, 90 seconds after the run ends, posts the result if the
  status is still `pending` from that run. A run GitHub refused becomes a `failure` that says to run `saani ci pr` again.
- A result is posted only for a run GitHub says is completed: a `gh run watch` that stops early, or a failed read, is asked again; a run
  still going after 6 hours, or 10 failed reads in a row (a deleted run, a lost login), leave the status `pending`, logged, and `ci pr`
  stops with gh's error. Runs that cannot be listed after the dispatch are not a refusal: `ci pr` stops instead of moving to the PC. A run
  cancelled or timed out while watched becomes a `failure` that says so and asks for `saani ci pr` again.
- A head left `pending` by a GitHub run gets that run's result from the next `saani ci pr`, or that run is watched (with a finisher) if it
  is still going: a commit's run is not run twice. A run that was cancelled or ended any other way than success or failure gets a new run.
- `saani ci pr` stops before any run when GitHub refuses the `pending` status (a run whose result cannot be posted is spent for nothing).
  A final status GitHub refuses is logged in build/saani-ci.json, printed, and stops `saani ci pr` with the next step; the finisher logs
  what it gives up on there too: never silent.
- After a merge into production, `saani ci merged <PR>` checks that the relabel workflow ran; if not, it runs `[ci] relabel` here, or, with
  no such command, swaps `in-dev` for `in-main` itself with `gh` on the issues the pull request names (the `#n` after `refs`, `Closes`, `Fixes` or `Resolves` in its title, body and commits, as in `refs #12, #13`; a `#n` in free text, such as the release notes, names nothing; a commit headline GitHub cut with `…` is read joined back to its rest, so a number split by the cut is read whole;
  a pull request that is not merged is refused). The issues the pull request lists with `Closes #n` (what `saani release pr` writes for an
  issue whose Auto row is yes) were closed by GitHub at the merge: Saani closes none by hand, and prints which closed and which (`refs`)
  stay open for the owner. A closed issue gets `in-main` only when the project has a `[deploy] command` (it waits for the deploy as To
  deploy); without a deploy the merge's close is the end and only `in-dev` is removed (when the relabel ran on GitHub or as `[ci] relabel`,
  Saani takes `in-main` off the closed issues after it). `Closes` is read from the pull request's description and from its commits'
  messages, never its title: GitHub closes an issue a commit names with a keyword once the commit reaches the default branch, even with the
  keyword and the number on two lines, and does not link a keyword in the title. An issue closed only by a commit message is printed on its
  own line with the commit (`saani merge`, `--dry-run` included), so a keyword quoted as an example is caught before the merge. It then removes the auto runs that began before the
  merge and are finished, so nothing is left for the owner.
- Every decision goes to `build/saani-ci.json`.

## Where an issue is: the profile of each place
Each place of the map that holds issues expects a value of each signal Saani reads: its profile (The Archive holds none: it is the release
record, see below). One table, in `saani/profile.py`,
printed by `saani ui --profile` (`--profile json`: the words the map shows, with the project's own label and branch names); "any" where
a signal does not matter, and a conditional cell gives both cases:

| Place | Issue | Worktree and branch | Live checks | Waits for you | GitHub status | Git | Labels | Release pull request | Milestone | Saani's log |
|---|---|---|---|---|---|---|---|---|---|---|
| Wayfarers' Tents (Backlog) | open | none | not the live checks of a released milestone | neither `help wanted` nor `owner-action` | no status, Backlog, Done or Not planned or Duplicate | no commit `refs #n` on the integration branch or production | neither `in-dev` nor `in-main` | any | any (a repo without statuses: no milestone) | any |
| The Granary (Todo) | open | none | not the live checks of a released milestone | neither `help wanted` nor `owner-action` | Todo, In progress or In review | no commit `refs #n` on the integration branch or production | neither `in-dev` nor `in-main` | any | any (a repo without statuses: a milestone) | any |
| Council Rock (Waiting for you) | open | none, a Claude session on it (no worktree) or an empty worktree (just started) | not the live checks of a released milestone | `help wanted` (your answer) or `owner-action` (your action) | any | no commit `refs #n` on the integration branch or production | neither `in-dev` nor `in-main` | any | any | any |
| The Workshops (In progress) | open | a worktree with commits not landed or edits not committed, an empty worktree (just started) or a Claude session on it (no worktree) | any | any | In progress, In review or no status | any | neither `in-dev` nor `in-main` | any | any | any |
| Proving Ground (Testing) | any | tests running in its worktree (`saani test`), or the final check of `saani land` | any | any | any | any | any | any | any | any |
| The Loading Yard (Ready to land) | any | a clean worktree whose landing tests are green for this very commit | any | any | any | any | any | any | any | any |
| Caravan Depot (Integrated) | open | none, a Claude session on it (no worktree) or an empty worktree (just started) | not the live checks of a released milestone | any | In progress, In review or no status | commits `refs #n` on the integration branch, not yet on production | `in-dev` | not carried by an open release pull request | any | any |
| The Refinery (Release PR) | open | none, a Claude session on it (no worktree) or an empty worktree (just started) | not the live checks of a released milestone | any | In progress, In review or no status | commits `refs #n` on the integration branch, not yet on production | `in-dev` | carried by the open release pull request (`refs #n` or `Closes #n`) | any | any |
| Launch Pad (To deploy) | open (with a `[deploy] command`: open or closed as completed) | none, a Claude session on it (no worktree) or an empty worktree (just started) | not the live checks of a released milestone | any | In progress, In review, no status or Done | its commits are on production | `in-main` | any | any | any |
| The Far Outpost (Live checks) | open | none, a Claude session on it (no worktree) or an empty worktree (just started) | an open issue titled "Live checks ..." whose milestone's release is merged: every other issue of the milestone is closed or labelled `in-main`, and, with a `[deploy] command`, none is still To deploy | any | any | any | any | any | any | any |
| The Citadel (Done) | closed as completed or closed as not planned or as a duplicate | none, a Claude session on it (no worktree) or an empty worktree (just started) | any | any | any | any | neither `in-dev` nor `in-main` | any | any | any |

Where each signal is read from: the issue's state and close reason; the worktrees, worker branches, test queue and Claude Code sessions
of this PC; the issue's title and milestone (and the other issues of that milestone, for the live checks); the labels; GitHub's issue
status and its category (not read on a repo without statuses, or with `[status] enabled = "off"`); git: where the commits `refs #n` (or
`Closes #n`) of each issue are: "integration" when a commit waits on the integration branch (the `git log` production..integration, the
same as `saani doctor`), else "production" when the production branch's whole history names it, else "none" (a quiet `git fetch` of both
branches comes with the strips, at most every 2 minutes, so a merge done elsewhere is seen; offline, the local refs are read). Both `git
log` are cached by the two branch heads: while neither moves, the board runs none again, only one `git rev-parse`. The signal is never
"none" on a guess: when `git rev-parse` cannot name both branches, or a `git log` times out, the git signal is not read (an empty range
is not a failure: the branches may be level). An issue labelled `in-main` that no commit names is not read either, not "none": a
release merged by hand with a squash commit would not name its issues (`saani merge` makes a merge commit, which keeps them)); the open integration -> production pull request; `[deploy] command`;
the milestone. Saani's log is not read yet: it comes with the structured log (#128).

**The Archive (Released) is the release record** (#147), not a place of the resolver: it lists the project's GitHub releases, newest first
(the last 20 published, drafts left out), each with its version, date and the issues of its milestone (the milestone titled as the tag, with or
without the leading `v`) closed as completed, grouped by Type (Feature, Bug, Task, then the others, then no Type), each a link; under their
own headings, the issues of that milestone closed as not planned or as a duplicate, and those still open (partly done). Its count on the
map is the number of releases. "To close" is gone: since the release pull request's merge closes the issues it names (`Closes #n`, #106),
an issue on production is at The Citadel once closed, and at Launch Pad while open; one still open with nothing to deploy (none of its
commits changes a file under `[deploy] paths`) is flagged by the hygiene strip ("On main, still open": close it, or say what is left).

**One resolver** (`profile.resolve`) gives an issue's place, a confidence (`sure` when every signal read agrees with the place's profile,
`probable` otherwise) and the signals that agree and the ones that contradict. Every reader goes through it: the board's columns
(`column_for`), the queue of a Ready card (`queue_for`), the kanban's places (`kanban_place`: the place on the card), the map
(`normalize()` draws the place the server gives each card, and keeps no rule of its own), `saani auto pick` (an issue whose place, or a
signal that contradicts it, says it is on dev or main is left as `already on dev` / `already on main`; an issue in the Wayfarers' Tents
by its Backlog, Done, Not planned or Duplicate status, or by having no status in a repo with statuses, is left), and the labels `land`, `merge` and
`ci merged` set (the arrival at Caravan Depot, Launch Pad or, for an issue the merge closed in a project without a deploy, The Citadel).
How it decides:
1. an `idea` with no worktree is off the map;
2. the facts narrow the places, in this order: the worktree and branch, the live checks of a released milestone, the issue's state, the
   labels that wait for the owner;
3. then the signals in the **order of trust**, then the release pull request and (without statuses) the milestone. Each keeps
   the places that accept its value; a signal that none of the places left accepts is set aside: it contradicts the place found;
4. of the places left, the first of: Proving Ground, The Loading Yard, The Far Outpost, The Citadel, Launch Pad, The
   Refinery, Caravan Depot, Council Rock, The Workshops, The Granary, Wayfarers' Tents.

**The order of trust** is the owner's choice (`[pipeline]` in saani.toml, docs/CONFIG.md): the default, decided by the owner on
2026-11-28, is the GitHub status, then git, then the labels (the owner's latest manual change will come first once Saani logs its own
stage changes, #128). So a status that lags behind a label wins: an open issue labelled `in-dev` whose status is Todo waits in The
Granary, probable, its label contradicting it (and `saani auto pick` still leaves it: `already on dev`). A project that wants the labels
to decide, as before, puts `trust = ["labels"]`. An order can also be set for one place (`[pipeline.place]`): each place is tried with
its own order, and of the places that win under their own order, the first in the list above is the issue's place. An unknown signal or
place is refused, naming the allowed ones.

### Issues with an incorrect profile
`saani doctor` (read-only unless `--fix`, below; `--json` for scripts) lists every issue whose profile is incorrect: the issue, its probable place (the
resolver's) and each contradiction in plain words. It reads the issues once, like the board (`gh`; a refused call stops it, it never
says "all clean" because it could not look). Exit code 0 when every profile is clean, 1 when one is not. Each contradiction is one of:
- closed, yet labelled `in-dev` (or `in-main`, when nothing is left to deploy: no `[deploy] command`, or closed as not planned);
- `in-dev` and `in-main` together;
- a Done or Not planned or Duplicate status on an open issue (not on one at Launch Pad, where Done is expected);
- an In progress or In review status with no worktree, no branch and no commit (nobody on it, no label, not waiting for you); it looks at this PC only, so work going on in another machine's worktree shows up here;
- commits `refs #n` on the integration branch and no `in-dev` label;
- an `idea` that carries `in-dev` or `in-main` (listed with no place: it is off the map);
- any other signal the issue's place does not accept (the resolver's contradiction, said as the signal and what the place expects).

Beside the list, `saani doctor` prints a **warning** (text output only; the `--json` list is unchanged) for each open issue an auto run could
take (`auto.choose`) whose At a glance table has no row Saani reads, has no Auto row, or has an Auto value it cannot read (The issue
contract, below; an Auto value that names several of ✅ / 🟡 / ⛔, the template's text left as it is, is no fit either; only marks listed as alternatives after a slash count, so "⛔ No: waits for a ✅ from legal" reads as no). Those are, in a repo with
statuses, the issues in Todo that carry a status; in a repo without statuses (`choose` applies no status or milestone filter), the issues in
Todo and in Backlog, with no status. Whether the repo has statuses rests on `status.available` and its per-process cache, which the pick
reads too (one call per run of the command, not one per issue), so a repo with statuses where no issue has one yet gets no warning on its
Backlog (the pick leaves them: "no status (Backlog)"). If the statuses cannot be read, the command still prints the profile list and says
"At a glance: not checked" with the reason. An issue carrying the `idea`, answer (`help wanted`) or act (`owner-action`) label (the project's own names count) is never warned about (a run leaves it). The warning says what the
run does: unless something else holds it back (no Type, a blocker, the owner), it takes the issue, flagged "no At a glance", and the release pull request gives it `refs`, not `Closes`; it adds "no Size
row: the default models" only when there is no Size row, and "no Blocked by row: only GitHub's own blockers are read" only when there is no such row. A second
warning names an open issue whose Parent or Blocked by row contradicts GitHub's own parent or open blockers (the Parent row names another
issue; the Blocked by row names open issues that are not GitHub's blockers); a row or a native link alone is no disagreement. Last, the
**releases and milestones** (below, Releases): the drift between them, or "in line". A warning is never a refusal and never changes the
exit code, which is the profile's.

The map and the kanban draw each such issue at its probable place with a warning badge (a triangle on the map's block, an
"incorrect profile" badge on the kanban's card); the map's popup and the kanban's card list the contradictions. The map's strip names the
issues and `saani doctor`; it replaces the hygiene strip's `closed_labelled` and `landed_unlabelled` (the strip keeps `no_milestone`, and
has `open_on_main` since #147: open, `in-main`, nothing to deploy).
`saani status --doctor` ends with "N issues have an incorrect profile: saani doctor" (or says all is clean, or that GitHub could not be
read); plain `saani status` reads no GitHub, as before. The state's `problems[]` and each card's `problems` are in docs/map-data-contract.md.

### Where an issue's path went wrong, and the fix
`saani doctor N ...` (or `--why` for all of them) reads the history of each issue with an incorrect profile in time order, from three
places (saani/history.py): GitHub's timeline (labels, close and reopen, milestone, the commits that reference it), its comments (the
machine lines of "Issue statuses"; for an older issue with none, the comment's heading), and git (the commits `refs #n` on the
integration and production branches, the release pull requests that listed it). Each change is attributed:
- **Saani**: a label event that a machine line (or an older comment's heading: On dev, On main, Question) names within two minutes;
- **the owner** (or another tool): a label, close or reopen with no such line; and a status that differs from the last status Saani logged
  (GitHub records no status change). An issue closed by a commit is closed by the release merge.

It then says, in plain words, where the path went wrong: "`in-dev` set by `saani land` on 2026-11-27; closed by the owner by hand on
2026-11-28; where it went wrong: `in-dev` never removed." The cases it names: a clean path; closed by hand with `in-dev`; a status moved by
hand; a label removed by hand; a command run outside Saani (commits with no `saani land` / `ci merged` line); an older issue (headings only).

`saani doctor --fix [N ...] [--dry-run]` sets the profile right. The owner's decision of 2026-11-28: the owner's latest manual change wins,
the other signals are aligned with it, and what is left follows the place's order of trust (status, then git, then labels by default; `[pipeline]`
in saani.toml). It sets labels and the status only: it never reopens a closed issue, never closes an open one, never changes a milestone,
never adds `in-main` or an `in-dev` that git does not back. It then writes one `Fix` comment with the diagnosis, what was changed, why, how to
undo it, and the machine line (`by=saani cmd=fix`). `--dry-run` prints the commands and the comment and writes nothing. A fix `gh` refuses is a
warning, never a half-written state (the labels are put back when the status is refused). What the order cannot settle is left as it is and
commented once as a `Question` (it carries `Profile question (saani doctor)`): both readings, the owner's latest change and the order of
trust alone, and a recommendation; so are two manual changes in an unknown order (a status moved by hand has no time) and an issue the plan
would leave wrong. An `idea` is left alone. Exit code 1 when an issue still has an incorrect profile after the command; a `--dry-run` fixes nothing, so it exits 1 while a profile is incorrect. The question never adds the `answer` label (asking must not change the profile). A `fix` journal line is written only from the run's own folder, like `started`: the owner's attended `saani doctor --fix` does not enter the run's journal.
Without issue numbers, `--fix` then prints the drift between the releases and the milestones (below, Releases), read-only.
`saani doctor --fix-milestones [--dry-run]` (the owner's command, no issue numbers; it goes with `--fix` or alone) is the only one that
changes milestones: it makes the safe moves of the releases' milestones (below, Releases) and lists the rest. Neither changes the exit code.

**An auto run fixes at its start**, once, before the first pick (`saani doctor --fix`, skills/auto/SKILL.md): no step for the owner; each fix is
journaled (kind `fix`, for any issue, not only those the run started) and the run's report lists them under "Profiles fixed or asked at the
start", and the milestone drift the command prints, which the run reports and never moves. The guard allows `saani doctor` with `--fix`,
`--dry-run`, `--json` and `--why` and no issue numbers (The guard, below), never `--fix-milestones`; the label, status and comment writes are
done by `saani` itself, so nothing else needs the guard.

## The map and the kanban page
`saani ui` (aliases `saani map`, `saani board`) serves `http://127.0.0.1:<port>/` on this PC only (any other Host is refused), refreshed
every 5 s, read-only.
- **`/kanban`, the kanban page:** one card per issue, each with what it needs and a "Copy prompt" to paste to Claude Code. The columns are
  the places of the map, in its flow order and with its names, each with its stage under the name: **Wayfarers' Tents** (Backlog: status
  Backlog or none), **The Granary** (Todo), **Council Rock** (Waiting for you: `help wanted` or `owner-action`), **The Workshops** (In
  progress: a worktree, or a session works on it), **Proving Ground** (Testing), **The Loading Yard** (Ready to land), **Caravan Depot**
  (Integrated: on dev), **The Refinery** (Release PR: the open pull request keeps its card with the CI in three colours, and the issues it
  carries), **Launch Pad** (To deploy: `in-main`), **The Far Outpost** (Live checks: see below) and **The Citadel** (Done: closed in
  the last 7 days, folded by default; Not planned and Duplicate in a closed section of it, and a **Released** section: the release record,
  each release by version with its issues by Type, as The Archive on the map). The Hollow (camp) and The Archive (the release record)
  hold no issues, so they have no column. An open issue is in The Far Outpost when its title starts with "Live checks" (any case) and it has a
  milestone, and that milestone's release is merged: every other issue of the milestone is closed or carries `in-main`, and, when the
  project has a `[deploy] command`, none of them is still To deploy (a closed issue labelled `in-main`). The board's column for it is
  `checks`. It stays there until you close it, then it goes to The Citadel; before the release it stays in its normal place; an `idea`
  stays off the map, yet an open `idea` issue of the milestone holds the release back like any open issue. Its labels (`help wanted`,
  `owner-action`) do not matter. The milestone's issues closed more than 7 days ago still count: for each milestone with an open "Live
  checks" issue the board makes one more `gh issue list` call (its closed issues, at most 100). A milestone with only its Live checks
  issue is never released. A card is in the column of its place on the map: the place the one resolver gives it (see "Where an issue is"
  above; the "?" tooltips and the Places and their rules popup of the map say what puts an issue in each place), and the Citadel leaves out
  the done issues of closed milestones, as on the map. An issue the merge closed (`Closes #n`) that still carries `in-main` is not deployed yet:
  it sits on the Launch Pad until `saani deploy` removes the label, then in the Citadel, however long ago it was closed. This needs a `[deploy] command`: a project without one never runs a deploy, so a closed issue is never To deploy there, whatever its labels (it is in the Citadel, and `saani doctor` flags its `in-main`), and the closed `in-main` issues are not even fetched. One closed as not
  planned or as a duplicate stays under Not planned and duplicates, and `saani doctor` flags its `in-main`. **Waiting for you** is also a
  row pinned above the columns: every open issue with `help wanted` or `owner-action`, wherever it is; it also stays in its own column.
  Testing, ready to land and landing are badges on the card, with an agent working; a Backlog or Todo card shows why `saani auto pick` would
  not take it (Auto no or partly, blocked by #n, needs the owner, no Type). Ideas stay off the page, as on the map. The columns do not depend
  on GitHub statuses: without them (or with `[status] enabled = "off"`) a milestone puts a Ready card in The Granary, none in the Wayfarers'
  Tents. `/api/state` carries both: `board` (the board's columns, unchanged) and `kanban` (`columns`, each with `stage`, `sections`, `prompt`
  and, for The Refinery, `pr`; `pinned`); `releases` (the release record: `gh release list`, and the issues of each release's milestone,
  every page of one REST listing per release, cached with the release list for an hour at most, a failed read never cached; `[]` when there is none or GitHub cannot be read); `closed_milestones` (the titles of the project's closed milestones, from the same fetch as the
  milestone strip: the Citadel, on both pages, leaves out their done issues; `[]` when there are none or GitHub cannot be read); the open pull
  request with its CI in three colours; the Claude Code sessions of the project and what each works on (folder, branch, issue numbers only,
  never message text); the subagents (defined, planned, built in);
  the PC's load.
- **`/`, the map (the default page; `/map` and the old `/board` open it too):** the same issues as a desert war-game board seen from above.
  Each lifecycle step is a zone along a road from START (bottom left) to END (top right), with the branch to deploy and the ways
  back (tests failed, CI red, needs you, hotfix, not planned). The first two zones follow GitHub's issue statuses: **Wayfarers' Tents**,
  stage Backlog (filed, not released: status Backlog or none, and Done, Not planned or Duplicate on an open issue: `saani auto pick` takes
  none of them), and **The Granary**, stage Todo (released: status Todo, or In progress / In review with nobody on it; an auto run takes
  it when it is ready). A repo without statuses (or `[status] enabled = "off"`) has the same two zones, filled as `saani status sync`
  would set them: a milestone is Todo, none is Backlog. The server decides it per card (`place`, from the one resolver; `queue` on a Ready card).
  "A repo with statuses" is the pick's own answer (`status.available`, see "Issue statuses"), not whether a listed issue carries one: with
  statuses on and none set yet, every issue with no status is in the Tents and The Granary is empty. `statuses` in `/api/state` says it.
  Between the **Proving Ground** (tests running now) and the **Caravan Depot** (on the integration branch), **The Loading Yard**, stage
  Ready to land, holds the work that only waits for `saani land`: a clean worktree, ahead of the integration branch, whose current tree has
  a green landing-tests result in the test queue (the one `saani land` reuses). A new commit changes the tree and sends it back to the
  Workshops; without `[tests] landing` nothing is known, so it stays in the Workshops.
  **The Archive**, stage Released, is the release record: its count is the number of releases, its popup lists them newest first, each
  with its date, a link to the release and the issues of its milestone by Type (then not planned and duplicates, and those still open).
  Each issue is a block parked at its zone (its colour is its Type, the same
  everywhere; a ring when it needs the owner; a pennant for whether an auto run can take it), the blocks of one milestone side by side, the
  milestone written in the sand in front of them; a search box and the milestone and auto-fit filters narrow what is shown. Each worker is a
  figure: one per running subagent (two coders at once are two figures, each on its own issue; an idle role is one figure in the camp, and a
  worker's panel lists all the runs of its role). The release pull request is the harvester: hover for its CI, click to open its link, the
  issues it carries and a prompt for the whole PR. Hover for a summary, click for the full panel (context, acceptance criteria, history,
  auto fit, the issue's GitHub status, the prompt and the folder to paste it in). Pan and zoom with mouse, keyboard and touch; the signs (what each shape and colour
  means) open from the "?" button in the zoom panel, which also has a **Places and their rules** button: a help popup listing every place with what
  puts an issue in it (#116). Each place's popup has its own "?" next to the title, a tooltip in plain words: the issue's state, GitHub status, labels, worktree
  and branch, tests and pull request that must all be true, its order of trust, and what moves it on. Both are the profile table the
  resolver places the issues with (`profile` in `/api/state` and in the sample, from saani/profile.py): the map keeps no wording of its
  own (tests/test_map_places.py fails when a place has no profile or the sample's differs). A Status panel shows how many agents are working and the release pull request's CI
  light (green passed, yellow running, red failed; click it for the PR panel).
- While Saani does not answer, the map keeps the last data on screen, shows "Stale" (since when) and asks less often (every 10, 20, 40,
  then 60 s, back to 5 s once it answers). A hidden browser tab stops asking and pauses the animations. Switching project crosses a
  sandstorm while the other project loads; the refresh button blows a gust of sand over the board.
- Both pages have a top bar with the page switch (Map · Kanban), the project selector (a dot and a count when something waits for the owner
  in that project; the choice is in the address, `#acme-webshop`, so a bookmark opens it) and a refresh, and read the same `/api/state`.
- The map is one HTML file (`saani/map.html`) that also works as a published artifact: it reads `/api/state`, and falls back to
  `mock-state.json` beside it. Its data: [map-data-contract.md](map-data-contract.md).

## Two modes
| | Present | Away (auto run) |
|---|---|---|
| The owner | at the keyboard | asleep or out |
| Questions | allowed, one at a time, with a recommendation | none: a refused call is skipped and noted for the report |
| Tests | fast and landing; full before the pull request | landing per landing, full at the end |
| Deploy | the owner runs it (the Deployer prepares, the owner approves and taps) | never: the owner's "merge and deploy" does |
| Permissions | Claude Code's own: it asks the owner | the guard (below): allow or refuse at once, never ask |

The auto checklist is the plugin's skill (`skills/auto/SKILL.md`). An auto run ends with one green integration -> production pull request
and a report, whenever the integration branch is ahead of production, even if the run landed nothing (issues landed by hand the same day
wait there too): `saani auto end [--json]` decides (ahead: open the pull request, or update the open one; not ahead: none, and the report
says so) and changes nothing itself (it fetches origin first, so the count is current). When the pull request does not change the version in `[release] version_file` (or none is set), its
description and the report say "no version bump: merging creates no release; bump it or merge as is": the run never bumps the version,
the owner decides at merge time whether it is a release. This holds after a stop rule too; the owner then says **merge** or **merge and deploy** (`/saani:merge`, `/saani:merge --deploy`), the only way that pull
request is merged by Saani: the run itself never merges.

## The guard
A Claude Code hook shipped by the plugin (`hooks/hooks.json` runs `saani guard` through `bin/saani` before every tool call, PreToolUse,
and after every Bash call, PostToolUse, each with a 15 s timeout; `saani/guard.py`). A guardrail for unattended runs, not a sandbox:
- the tests an auto run may start run the worktree's own code (a `conftest.py`, a `package.json` script), as every test run does; test
  path arguments must be inside the run's places, so no code from elsewhere is loaded that way;
- an issue, a page or a file can carry instructions. The guard keeps secrets unread and pushes, merges and protected files out of reach,
  but a run may still read non-secret files and send text out through WebFetch, WebSearch or a public comment: a prompt injected into an
  issue could leak what the run can read that way. Keep secrets out of the repository and out of non-secret file names.

**Two modes, by Claude Code session.** The hook's `session_id` is the only key (a subagent's calls carry its parent's `session_id`, so
the workers are covered too); nothing the model can write or the folder it is in turns auto mode on.
- **Present** (no entry for the session in `~/.saani/auto/`): the guard prints nothing, so Claude Code's normal permissions apply, to
  `saani auto on` too: the owner is asked unless their own rules allow it. A present session never switches itself into auto mode. With no
  auto run registered at all, `bin/saani` returns before starting Python, when each home Python could use (`HOME`; on Windows
  `USERPROFILE` too) lists files but no `.saani`, `~/.saani` lists files but no `auto`, or `~/.saani/auto` lists files but no entry
  (`*.json`), no over mark (`*.over`) and no `*.pending` mark (names in any case). It judges by what a folder lists (bash builtins), never
  by a lookup that fails: an empty or unreadable folder, a folder that lists but cannot be searched, or no home (unset or empty), starts Python, which decides (and fails closed). The launcher unsets `GLOBIGNORE`, which would hide entries from its globs. Before it returns it
  reads the event to its end, silently, so Claude Code's write never meets a closed pipe: with bash 5.1 or newer by `read -N`, which reads
  a pipe in blocks (no cost measured over bash's own start on Git Bash 5.2); with an older bash (macOS's 3.2 has no `-N`) by `cat`, one
  more process (about 50 ms on Windows). `saani auto on` leaves `<id>.pending` unless `--here` (and the refusal log, so a registry is never
  empty) before its run record and its marker line, so the PostToolUse hook of that call starts Python and registers the session; the
  mark turns nothing on, and `saani auto off` removes it once it is older than 10 minutes (a younger one may be another project's run with the same id, a minute stamp, whose hook has not run yet). A mark left with no run (a `saani auto on` that could not write its record) is
  removed by a plain `saani auto off` with no record: it removes every `.pending` mark older than 10 minutes of a run the guard holds no
  entry of, and says how many younger ones it left (one may be another project's `saani auto on` waiting for its hook: without the mark
  that session would not be registered, and an away session would run with no guard). Started without an entry, Python returns before
  loading anything.
- **Auto** (`~/.saani/auto/<session_id>.json`): every call is allowed or refused, never "ask", because nobody is there to answer. The rules
  below are an allowlist: what is not on it, or what the guard cannot read for sure, is refused, with the reason and how to go on.
- **The switch on: after the command ran.** The PostToolUse hook registers the session when all of these hold: the Bash call's whole
  command is the plugin's `saani auto on [--id ID] [--folder PATH] [--deploy]` (or `python -I <plugin>/saani.py auto on ...`); it ended
  normally (not interrupted, no non-zero exit code if the response reports one); its output holds exactly one marker line
  `saani auto: on <id> folder=<path>`, which the `saani auto on` process prints last, on success only; the marker's id and folder agree
  with `--id` and `--folder` when given; the folder exists inside the worktrees folder of a Saani project. The entry holds the run id, the
  main checkout, the worktrees folder and the settings from the main checkout's `saani.toml` (copied in, so nothing the run edits changes
  the rules; the reference clones, the names of `[sentinel] scripts` and `[auto] not_secret` among them), the run's folder, `deploy`, the start time. A session already on is never re-armed.
- **The switch off: the owner's.** Inside an auto run `saani auto on` and `saani auto off` are refused: a run never re-arms, resets or
  ends itself. What ends it is outside the run: the watcher of an away run once its session is gone, the skill after the report of a `here`
  run (that session is not guarded), the owner's `/saani:auto off` or `saani auto off --run <id>` from a terminal, and always when the run
  was started by hand (`turn_off_run` removes the run's entries). An entry older than 12 hours is over: renamed
  `<session>.over`, and every call of that session is refused (`run over`), never back to present mode, until `saani auto off --run <id>`
  removes the mark too. A mark that cannot be read (no run id to match it by) keeps its session refused; `saani auto off` removes such
  marks too and names them. `turn_on`, `turn_off`, `turn_off_run`, `state` and `refusals` in `saani/guard.py` are the same switch for
  code.
- **Fail closed.** An entry that cannot be read, a registry that cannot be listed, or hook input that cannot be read while an entry
  exists: refused (`guard error: <what>`). An internal error is a refusal, never a crash. If the hook cannot run at all (timeout, no
  Python), Claude Code's normal permissions apply: it asks.

Each refusal adds a line to `~/.saani/auto/refusals.jsonl`: time, run id, tool, short reason, and the refused command's first word only
(never the command's text, never a file's contents), and the project (the run's main checkout, normalized), so two projects' runs
never mix. `refusals(run, project)` counts them, in total and by reason, for the run's stop rules. The short reason names what the
message to the session names, so `saani auto status` and the report's refusals by reason say what was refused: among others `glob` (an
unquoted `*`, `?` or `[`), `redirect` (a redirection but `2>&1` and `>/dev/null`, `|&`, `&>`, process substitution, a here-document
with an unquoted delimiter `<<EOF` and a here-string `<<<`), `here-document` (a quoted `<<'EOF'` one where it is not allowed),
`environment assignment`, `revision` (off the allowlist), `every ref` (`--all`, `-g`, `--reflog`, `--branches`..., a `:/` search),
`git stash` (the owner's stash), `pathspec` (a folder or a pattern in `add`, `restore`, `checkout`), `network path`, `posix path`,
`drive-relative path`, `secret`, `cd outside the worktrees`, `git in a reference clone`, `sentinel` (a form of `saani sentinel` off
the list), `not on the list`; `unsure` only for what the guard cannot read (`$`,
backticks, subshells, an unclosed quote, a control character). When several rules apply, the first that refuses gives both the message
and the logged reason (`git -C <main checkout> log --all` is `cd outside the worktrees`). The stop rule "the same refusal reason in a
row" (below) reads these codes: a run of one precise reason reaches it; a mix of them does not, and still counts toward the total.

"The run's places" are the worktrees folder (`[worktrees] folder`), the run's folder and the system temp folder. **Reference clones**
(`[auto] reference_clones`, docs/CONFIG.md) are read only: an upstream project's local clone, beside the project, whose code a run reads
at a tag (`git -C <clone> show <tag>:<path>`, `diff <tag> <tag>`) after fetching its tags, never by a checkout (the owner uses that
clone by hand too). The guard learns them when the run starts, from the main checkout's `saani.toml`, like the worktrees folder; a
clone that is, holds or sits in one of the run's places, the main checkout, temp, `~/.saani` or that holds the home folder is
dropped (then it is outside, as any folder). A path is in a clone after `..`, `/` and `\`, Git Bash's `/c/...` and links or junctions
are resolved: a link out of the clone is judged where it leads. What git itself runs in a clone (its hooks, an fsmonitor, diff or
textconv drivers) comes from the owner's own configuration of that clone, never from the run: the run cannot write there, and `-c`
and the options that run a program are refused. A clone missing on this machine, or one git cannot read here, is not an error:
`saani auto on` warns with the reason and the run goes without it. **Protected**, never
written in an auto run, wherever they are: any path through `.git`, `.githooks` or `.claude`, `.mcp.json`, `CLAUDE.md`,
`CLAUDE.local.md`, `.github/workflows/`, `.github/actions/`, `CODEOWNERS`, `.github/dependabot.yml`, `.gitignore`, `~/.saani/`,
`saani/guard.py`, `saani.toml`, `hooks/hooks.json` and a checkout's top `hooks/` folder (trailing dots and spaces of a name, and a
Windows `:stream` suffix, ignored).

| Tool | Allowed | Refused |
|---|---|---|
| Read, Glob, LS | anywhere | secrets |
| Grep | inside the worktrees folder, the run's folder or a reference clone; a `glob` of plain names (`*.py`) narrows what is looked at (a glob with spaces or commas is several patterns, as Grep reads it: each is judged, and a file any of them matches is looked at); a glob starting with `!` and a `type` (a plain name) only take files out, so the search is judged without them (#141) | elsewhere (home, the main checkout, temp); a path that is a `.git` or inside one (a folder or a worktree's `.git` file); a tree holding a `.git` folder that the search could read, whatever ripgrep would skip (no glob, or a glob matching a name in it: `config`, `HEAD`, `*`; the guard walks it like any folder); a file judged a secret by its path below the root or its full path; a `type` that is not a plain name; a folder tree in which the search could read a secret file, judged by each file's path below the root (`.docker/config.json`, `.kube/config`, `.ssh/...`), or a tree too big to look through (past 20000 entries) |
| Edit, Write, MultiEdit, NotebookEdit | inside the run's places | the main checkout, a reference clone, home, anywhere else; secrets; protected files |
| Agent, Task, TodoWrite, ToolSearch, Skill, SendMessage, WebSearch, WebFetch, BashOutput, KillShell, KillBash, TaskOutput, TaskStop, SubagentHandback (a subagent hands its report back) | always | |
| AskUserQuestion | | always: nobody answers; the question goes in the report |
| An MCP tool the project lists (below) | always | |
| Any other tool (an MCP tool not listed...) | | always; the refusal names the rule to add |
| Bash | when every part of the command is allowed (below) | the rest |

**An MCP tool in an auto run** is refused unless the project allows it: the owner adds the exact rule `mcp__<server>__<tool>`
(`mcp__posthog__exec`) to `permissions.allow` of the main checkout's `.claude/settings.json` (or `settings.local.json`), in a session with
the owner present (`.claude` is protected: a run cannot edit the rule it depends on). The guard reads those two files at every call; a file
that is missing, unreadable or not valid JSON allows nothing. Only a whole tool counts: no wildcard (`mcp__x__*`), no server rule
(`mcp__x`), no argument pattern, and not the user's own settings. A rule never widens Bash, file or secret rules. **The risk is the
tool's**: an allowed tool that can write (PostHog's `exec` can change feature flags, dashboards and project settings through its `command`)
can write in an auto run too, so allow a tool only when the project trusts the run's brief with all of it (#183).

**Bash, a strict grammar.** Commands are split on `&&`, `||`, `;`, `|`, `&` and newlines, quotes read as bash reads them. A `cd` moves the
folder the next parts are checked from only across `&&`, into a folder that exists, with nothing but `&&` before it; any other `cd` is
allowed only as the last part. Refused before any rule: `$` outside single quotes (variables, `$(...)`, `$'...'`, `$"..."`,
`$[...]`, `${...}`), backticks, control characters (`\r` included), subshells and braces, `A=b` before a command, `|&`, and every
redirection but `2>&1`, `>/dev/null` and `2>/dev/null` (so no process substitution and no writing through the shell). The only
here-documents: `git commit -F - <<'EOF' ... EOF`, and `"$(cat <<'EOF' ... EOF\n)"` as the exact value of `git commit -m`, or of
`--body`/`--title` of `gh issue comment`, `gh pr create` and `gh pr comment`; the delimiter is quoted, so the body is plain text.
**Every unquoted glob (`*`, `?`, `[`) is refused**, in any word of any command, whatever it would match: bash would expand it after the
guard looked, into words the guard never saw. List files with the Glob tool, read them with Read or Grep, and quote a git pathspec
after `--` (`git diff -- 'src/*.py'`); a quoted glob is plain text.

| Command | Allowed | Refused |
|---|---|---|
| `saani` | the plugin's own (`saani` on the PATH, the plugin's `bin/saani`, `python -I <plugin>/saani.py`), each with its own options only (no abbreviations): `start <n>` (`--slug`, `--no-assign`, `--no-comment`), `land` (`--keep`, `--wait`, `--dry-run`, `--worktree` into a worktree, `--no-comment`), `status` (`--stats`), `comment <n> <kind>` (`--text`, `--body-file` (its path is checked for secret files), `--field`, `--dry-run`, `--worktree` into a worktree or the run's folder), `review diff <n>` (`--worktree`, the same), `doctor` (`--fix`, `--dry-run`, `--json`, `--why`; no issue numbers: a run fixes every profile at its start), `kpis` (`--since`, `--until`, `--baseline`, `--ref`, `--json`), `ui` (`--port`, `--open`, `--json`), `progress show <file>`, `progress watch <file>` (`--every`), `auto pick` (`--json`, `--limit`, `--only`, `--wait`), `auto status` (`--check`), `auto report` (`--pr N`, `--post`, `--reason`), `ci status`, `ci pr` (`--dry-run`, `--pc`); `sentinel <name>`, `sentinel <name> --dry-run` (either order) and `sentinel --list`, the name one of `[sentinel] scripts` of the main checkout's `saani.toml` as the run started, the command alone (not in a pipe, not in the background by `&` or the Bash tool's `run_in_background`); `test` (`--kind landing`, `full` or the old `tier1`; `--worktree` into a worktree or the run's folder, as for `git -C`, the test paths then checked from there) only with the project's test commands | another `saani.py`; `auto on`, `auto off`, `auto away`, `auto` itself; `sentinel` with any other word (`sentinel`): no name, two names, a name not in `[sentinel] scripts` or not plain (a path, a space), `--list` with anything else, any other option or an abbreviation, a pipe or `&` around it, `run_in_background`; a name with "secret", "token" or "credential" in it, or a path to a secret (`secret`); `start --hotfix`, `progress run` (it runs any command and writes where `--out` says), `merge`, `prune`, `deploy`, `release`, `projects`, `eval` (it starts sessions that spend tokens; Eval, below), the other `ci` commands and `review diff --base` (the owner's), `check-msg`, `guard` |
| tests | the project's `[tests] landing`, `full`, `check`, `{python}` being a real Python (`python`, `python3`, `py` from the PATH, or the interpreter running saani), plus `-q`, `-v`, `-x`, `-s`, `--lf`, `--ff`, `-k`, `-m`, `--tb`, `--maxfail`, `--durations`, `-p no:cacheprovider` (it turns pytest's cache off and loads nothing) and test paths inside the run's places | any other option, a test path elsewhere (its `conftest.py` would run) (`--basetemp`, any other `-p`, `--rootdir`, `-c`, `-o`...), `@file` arguments, any other `python` or a path to one |
| `cd` | into a worktree or the run's folder | the worktrees folder itself, a reference clone, anywhere else, `cd -`, options; a `cd` that is not the last part unless `&&` follows it (above) |
| read-only | `ls`, `cat`, `head`, `tail`, `grep` (`-n -i -l -c -E -F -w -v -q -H -h -o`, `--color=never`, `-e PATTERN`, `-A/-B/-C N`), `wc`, `sort`, `find`, `echo`, `test`, `pwd`, `diff` of two files (`-u -q --brief`) | `[` (an unquoted glob: use `test`), `find -delete/-exec/...`, `sort` options off its list (`-o`, `-T`, `--compress-program`...), any other `grep` or `diff` option, recursion in any spelling (`-r`, `-R`, `-d`, `--rec...`; use the Grep tool) |
| `git` | anywhere, reading: `status`, `diff` (paths inside the run's places), `log`, `show` (no `<rev>:<path>` of a secret or outside the repository), `rev-parse`, `ls-files`, `branch` listing, `fetch origin`, alone or with the integration branch, the production branch or worker branches by name (no `pull/`, `refs/`, `FETCH_HEAD`, `:` or `+` refspec: a stranger's pull request is never fetched), `worktree list`. Writing, only in a worktree or the run's folder (the folder it runs in, or `-C` into one; a relative `-C` is read from the `-C` before it, as git reads it), never the main checkout: `add` of named files (`-q`, `-v`); `commit` of what was staged (`-m`, `-F <file>`, `--amend` too); `restore` (`--source`, `--staged`, `--worktree`) and `checkout [<ref>] -- <file>` of named files, the source or ref only `HEAD` (`HEAD~n`, `HEAD^`) or `origin/<integration>`; `switch`/`checkout` of a worker branch (`<type>/<n>-<words>`), a start point only with `-b`/`-c`, and only `origin/<integration>` or `HEAD`; `merge origin/<integration>` (and `--no-edit`, `--abort`, `--continue`); `rebase origin/<integration>` (and `--continue/--abort/--skip`); `stash list` | `push` (only `saani land` pushes, as its own process the hook never sees), `reset --hard`, `clean`, `branch -D`, `worktree remove` (`saani prune` does it), force flags, `--no-verify`/`-n`, `-c`, options that run a program, write a file or move the repository (`--output`, `--upload-pack`, `--exec`, `--git-dir`... and their abbreviations), `diff --no-index`; `commit -a/--all`, `-i/--include`, `-o/--only`, `--pathspec-from-file` and any path argument (it would commit files `add` refuses); in `add`, `restore` and `checkout`: `-A`, `-u`, `.`, `..`, folders, paths ending in `/`, pathspec patterns (`*`, `?`, `[`, `:magic`), protected or secret files; every other `stash` (`refs/stash` is shared by every worktree: `pop`, `apply` and `drop` would take the owner's stash, and a `stash` or `stash push` lands on top of it); the owner's stash read in any command: a stash revision (`stash`, `refs/stash`, `stash@{n}`, `stash^3`, in a range, any case), a `:/<text>` search over every ref, and in `log`, `show`, `rev-parse` and `diff` the options that walk every ref or the reflogs (`--all`, `-g`, `--walk-reflogs`, `--reflog`, `--glob`, `--stdin`, `--branches`, `--remotes`, `--tags` (with or without a pattern: they walk the owner's unpushed branches)... and their abbreviations); any other merge, anything else |
| `git` in a reference clone | only by `git -C <clone>` (relative, absolute, `/` or `\`, `/c/...`; a relative `-C` read from the one before it), reading: `fetch --tags origin` (and `-q`: refs only), `log`, `show` (`<tag>:<path>` too), `diff`, `status`, `rev-parse`, `tag` listing (`-l`/`--list [<pattern>]`, `--sort=`, `--format=`, `-n`), `ls-tree` (`-r -t -d -l -z --long --name-only --name-status --object-only --full-name --full-tree --abbrev`, a tree `<tag>` or `<tag>:<path>`); the same shared rules as elsewhere (options that run a program or write a file, force flags, the owner's stash, every ref, `:/` searches, `diff --no-index`, secrets, `<rev>:<path>` outside the repository); revisions: tags, commit ids, branch names, `HEAD`, `~n`/`^n` and ranges of these; a path word (after `--`, or an existing path) inside the clone | every other git command there (`git in a reference clone`): `checkout`, `switch`, `restore`, `add`, `commit`, `push`, `pull`, `reset`, `clean`, `merge`, `rebase`, `stash` (even `list`), `branch` (even a listing), `worktree`, `config`, `remote`, `tag` that creates or deletes, `ls-files`...; `fetch` of another remote, without `--tags`, with a refspec or a branch, `--prune`, `--prune-tags`, `--all`, `--depth`, a force flag; a reflog `@{n}`; a path outside the clone; `cd` into it; any write tool, `rm` or test path there |
| `gh` | `issue view/list`, `pr view/list/checks/diff`, `run view/list/watch`, `release list` and `release view [tag]` (read-only options only, `--web` refused; on any repository by `--repo OWNER/REPO`, the one place a run may read another project), `api <endpoint>` (GET: no method, field, input or header option at all); `issue comment`, `issue create`, `issue edit` with labels only, `pr comment`, `pr edit`, `pr create` only with `--base <production> --head <integration>` | `pr merge`, every `release` subcommand but `list` and `view` (reason "gh release"), `repo`, `secret`, `auth`; options off the list of that command (read the way gh reads them: `-Bdev`, `-B=dev`, clusters like `-iXDELETE`); `-R`/`--base`/`--head` twice; another repository (except `release list` and `release view`), by `-R` or by a URL or `owner/repo#n` argument (only `https://github.com/<repo>/...` of the project); an endpoint naming a secret |
| `curl`, `wget` | | always: WebFetch reads the web, and a run needs no local server |
| git revisions | (in a reference clone, its own: above) one allowlist, for every allowed git command that takes a revision as a word or as an option's value (`diff`, `log`, `show`, `rev-parse`, `branch --merged/--contains/--points-at`, `commit -C/-c/--fixup/--squash`, `--ancestry-path=`): `HEAD` (`HEAD~`, `HEAD~n`, `HEAD^n`), `origin/<integration>`, `origin/<production>` (reading only), the worker branches and `origin/<worker branch>`, ranges (`a..b`, `a...b`) of those, and `<allowed>:<path>` for `show`; a word of `diff` or `log` that is none of these must be an existing path, and only when the command has no `--` (with one, `diff` and `log` read every word before the first `--` as a revision); `rev-parse` reads its words in order (`-n`, `--default` and `--prefix` take a following `--` as their value), so every word of it, before or after a `--`, and the values of `--default` and `--prefix` must be allowed revisions | any other revision: a commit id, a tag, `FETCH_HEAD`, `ORIG_HEAD`, `@{n}`, another branch; a `:/<text>` search in any word of any git command; `ls-files --with-tree`; `rev-parse --disambiguate` |
| `ssh`, `scp`, `sftp` | | always (`not on the list`), as every other way to reach a host: an auto run reaches the server only through `saani sentinel <name>`, which owns every ssh detail |
| `rm` | named paths inside the worktrees folder or temp | elsewhere, a worktree itself or the worktrees folder, protected files or a folder whose tree holds one (or too big to look through) |
| anything else | | `sudo`, every other command |

**Secrets**, refused to every tool and inside commands: `.env`, `.env.*`, `.envrc`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.ppk`, `*.jks`,
`*.keystore`, `*.kdbx`, `id_rsa*`, `id_ed25519*` (and the other ssh key names), anything with "credentials" in its name (any case),
`.netrc*` and `_netrc`, `.npmrc*` and `npmrc`, `.pypirc`, `.pgpass`, `.git-credentials`, any `hosts.yml`, `.docker/config.json`,
`.git/refs/stash`, `.git/logs/refs/stash` and `.git/packed-refs` (the owner's stash, by its id), `.git/saani-auto-run.json` (the run's
record, which holds the watcher's token), `.git/config` (and any `config` or `config.worktree` deeper in a `.git` folder: a
submodule's `.git/modules/<name>/config`), `.gitconfig` and
`.config/git/config` (tokens in remote URLs and `insteadOf`; git itself still reads them), `.m2/settings.xml`, `.yarnrc.yml`, `pip.ini`,
`pip.conf`, `.bash_history`, `.python_history`, `~/.claude.json*` and `~/.claude/` (but its `projects/*/memory/` and the session's own saved
tool outputs `projects/*/<session>/tool-results/`, never another session's, judged after `..` and links are resolved, so neither is a way to
the rest of `~/.claude/`), PowerShell's history (`PSReadLine/`, `ConsoleHost_history.txt`), anything under `.ssh/`, `.gnupg/`, `.kube/` or
`/proc/`, and a file with "secret" or "token" in its name (in a shell command, a word with "token" that is not a file, like a branch name,
is not one). That last rule, and no other, skips the files the owner lists in `[auto] not_secret` (docs/CONFIG.md): a file of a worktree,
the run's folder or a reference clone whose path in that checkout, after links are resolved, matches a pattern there, for Read, Grep and
the edit tools, and in a shell command for a word that names such an existing file (so a run can stage, commit and test the
file it edited; `<rev>:<path>`, like `git show HEAD:<file>`, and a pytest node id `<file>::<test>` still judge the name alone: Read the
file, and run the whole file or `-k`). The list is copied into the run's record when it starts, like the other
settings. A Grep refused for a secret file in its folder tree names that file, so the search can leave it out. Paths are compared after `..` is resolved, with `/` and `\`, case-insensitively on Windows.

**Paths, one allowlist (Windows).** Every path, in a tool or a command, is first read the way Git Bash reads it: `\` is `/`, `C:/` is `/c/`,
`..` is folded from the current folder (or `~`) without looking anything up, and it may climb above a drive's root (`/c/..` is `/`). Then
only three absolute forms are read: `/<drive>/...` (that drive, `C:/...`), `/tmp/...` (the temp folder) and exactly `/dev/null`. Everything
else is a place Git Bash maps outside the drives and is refused before any filesystem call: `/`, `/proc`, `/dev/...`, `/etc`, `/usr`,
`/bin`, `/cygdrive`, `/mnt`, `/home`... (`posix path`). A path on a mapped network drive is refused too (Windows tells it from the local
mapping), and so is a drive-relative path (`C:x`, or `C:` alone: that drive's current folder). The other rules then judge the mapped path.

**Network paths** (`\\host\share`, `//host/share`, `\\?\UNC\...`, `\\.\...`) are refused to every tool and in every command before the guard
looks them up: looking one up would connect to that host (and on Windows send the owner's credentials). The `//host/...` of a URL
(`https://...`) is only read as text. **Devices**, `/dev/...` but `/dev/null` (Git Bash's `/dev/clipboard` reads the clipboard), are refused
by the path allowlist above (and elsewhere than Windows by their own rule), and as a redirection (only `>/dev/null`). **The guard's own work
is bounded**: a folder walk (Grep, `rm`) past 20000 entries is refused, and one deadline of 7 seconds covers the whole decision, every walk
of the command together (`too big`; the hook has 15 seconds). The decision also runs under a hard stop: if it has not answered after 9
seconds (a lookup blocked on a slow or disconnected drive), the hook answers deny (`too slow`) and ends at once, so Claude Code's own
permissions never take over by timeout. A tool call whose command or paths are over 32 KB is refused before any work (`too big`; a file's
new content, an edit's text and an agent's prompt are not counted: the guard does not judge them).

Issues and comments have one shape. A new issue starts from the template of its Type (`.github/ISSUE_TEMPLATE/`): an **At a glance** table
(Auto, Deploy, Needs the owner, Blocked by, Parent, Size), then Context, Result, Acceptance criteria, Scope (a Feature), Way (the approach, the
steps), Decisions for the owner (a Feature) and Links. The reviewer checks the acceptance criteria, not the Result above them, so the
criteria carry every rule the Result states: a set (which issues, files, states) or values (allowed, refused) are repeated exactly, one
criterion per rule, each with the test that proves it (the planner and the templates say so). A
comment starts with one of the kinds in `.github/COMMENT_KINDS.md` (`▶ Started`, `🔎 In review`, `⚙ Progress`, `❓ Question`, `⛔ Blocked`, `✅
On dev`, `📦 In PR`, `🚀 On main`, `✔ Deployed`, `🔗 Linked`). `saani/glance.py` reads the At a glance table (the auto fit, what is deployed,
what the owner is asked, what blocks the issue, the size); the map and the auto run read it through that one parser.

**The issue contract.** Saani reads these facts from an issue, and no other part of its shape; a project writes its issues in its
own templates (`.github/ISSUE_TEMPLATE/`; Saani's are a start to copy, docs/INSTALL.md) as long as these facts are there. Where each is
read, and what a missing one does (never a refusal: the feature is lost, quietly, and `saani doctor` warns for the Auto row):

| Fact | Where it is written | Read by | When it is missing |
|---|---|---|---|
| Fit for an auto run | At a glance, row **Auto** (✅ Yes, 🟡 Partly, ⛔ No) | `saani/glance.py`, `saani/auto.py` `choose`; `saani/notes.py` `closes` | No table, no row or an unreadable value: the issue stays eligible (the owner's move to Todo is the gate) and is flagged "no At a glance"; the release pull request says `refs`, not `Closes` |
| Blocked by | GitHub's own **blocked by** links (issue dependencies), and the row **Blocked by** (`#n`, a date) | `saani/native.py` reads GitHub's, `glance.merge` joins them with the row in one place; `glance.is_blocked` in `choose`; the map (`board_server`: the card says what blocks it) | Both count: an issue is blocked while any issue GitHub lists as its open blocker, or the row names, is open (a blocker already on dev or main counts as done); a date in the row holds it until then. An open blocker in another repository always holds it (Saani cannot see whether it is on that repo's dev): the pick says `blocked by owner/name#n`, the map card is blocked (`blocked_other`). If GitHub's blockers cannot be read (a failed call, an answer of another shape) the issue is held, not free: the pick says `blockers unreadable`, the card is blocked (`blocked_unreadable`). Neither: no blocker holds the issue back. `saani doctor` warns when the row names open issues and GitHub's open blockers are other ones |
| Needs the owner | row **Needs the owner** (No, Answer, Act) | `choose`; `notes.closes`; the kanban (`board_server.kanban_why`: the badge on a Backlog or Todo card) | The issue is not held for the owner; `refs` instead of `Closes` when Auto is not Yes |
| Size | row **Size** (S, M, L) | `glance.size_of`, `saani auto pick` | No size: the run's default models (coder sonnet, reviewer opus) |
| Deploy | row **Deploy** (None, what to deploy, `⛔ Do not deploy: why`) | `glance.deploy_blocked`, `saani/deploy.py`; the deployer agent | A row that does not start with "⛔", "Do not deploy" or "Don't deploy" never blocks; "⛔ Do not deploy" refuses the deploy of the issue. No row: nothing blocks |
| Parent | GitHub's own sub-issue parent, else the row **Parent** (`#n`) | `saani/native.py`, `glance.merge` (GitHub's parent wins, the row is the fallback); nothing acts on the parent yet (the map does not show it) | Nothing changes. The native sub-issue link is also what counts, for `Closes` against `refs` (`notes.closes`, from GitHub's `sub_issues_summary`). `saani doctor` warns when the row names another issue than GitHub's parent |
| The files it touches | paths between backticks anywhere in the body (`saani/core.py`; a folder such as `docs/` does not count) | `auto.issue_paths`, the overlap check of `choose` | An issue that names no path never waits on overlap |
| The result | section `## Result`, one sentence | `saani/notes.py` (the release notes) | The release notes use the issue's title alone |
| The acceptance criteria | section `## Acceptance criteria`, a checklist | the reviewer (agents/reviewer.md); the verdicts are read by the owner and the auto skill (nothing in `saani land` reads them yet): the per-issue review checks each criterion (met, not met, uncertain) and records the verdicts in the review comment's `Criteria` field; release mode checks them again on the release pull request | An issue with none: the review says so (`Criteria=none`) and goes on; nothing is checked against it |

The rows are found by their name, in the first table under a heading "At a glance". `saani doctor` warns about an open issue an auto run
could take (with statuses: Todo with a status; without: Todo and Backlog) whose table has no row Saani reads, no Auto row, or an unreadable Auto value,
and says what the run does without it; it also warns when a Parent or Blocked by row contradicts GitHub's own link (a different parent; open
blockers in the row and on GitHub that are not the same issues). GitHub's links are read from the REST listing the pick and the map already
make (`parent_issue_url`, `issue_dependencies_summary`), so a pick makes no more GitHub calls than before, except one per issue that has a
native blocker (`dependencies/blocked_by`; only its open blockers count); no gh version is needed. The planner (agents/planner.md) reads the project's own templates, writes the issue in that shape with these facts always
present, and puts the plan's steps in the section the template gives them (Saani's templates call it Way). Mapping a project's own row and
section names in `saani.toml` is not done: it waits for a project that needs it.

The **Size** row says how big the issue is, and an auto run picks the models of the coder and the reviewer from it (skills/auto/SKILL.md; the
planner sets it, the owner may change it, a run never writes it). **S**: one file or two, a clear change, no guard, landing, CI or deploy
code. **M**: one area, several files. **L**: several modules, or guard, landing, CI, deploy or security code, or the label `hard`. A change of
a few lines stays "Alone" (the main session does it, no coder). A missing or unknown value is no size: the run keeps its default (coder
sonnet, reviewer opus). `saani auto pick --json` gives each eligible issue its `size` (S, M, L or null).

### An auto run
An auto run (`/saani:auto`) keeps up to `[auto] parallel` issues in flight (`0`, the default: sized from the cores and the free RAM, at most 2;
`n` from 1 to 10: fixed, per project, another project's run has its own; more than 10 is refused when saani.toml is read). Above 5 the run
warns, in `saani auto pick` and at its start: each slot is a coder, a reviewer and a test run side by side (tokens, memory, landing conflicts). Each issue goes through the pipeline of docs/PLUGIN.md in its own worktree: `saani start`,
the coder (in the background, so several issues progress at once), the reviewer, fixes, `saani land --worktree`. Landings stay one at a
time (the lock). Claude Code asks `saani auto pick --json` whenever a slot is free and takes the first eligible issue, so an issue that
lands is replaced at once and the list is never a stale one. **The landed code runs next** (#138): `saani land` fast-forwards the main
checkout when it is clean on the integration branch, so when Saani runs on itself the next pick, the guard and the skill are the landed
ones; when it cannot (the owner's work is there), `pick` and `auto status --check` warn while the main checkout is behind the landed code. Two issues whose likely files overlap (the paths the issue body names between
backticks, against the files the running worktrees changed and the other picked issues) are not run side by side: the later one waits, and
`pick` says "overlaps #m (path)". The check is best effort and narrow: only paths named between backticks count (a folder such as `docs/`
does not; a bare `saani.toml` is the root file only), and there is no fallback on title words, so an issue that names no paths never waits
on overlap. The slots are sized from the machine, not from the memory the running issues already use; a conflict at landing goes back to
the coder of that issue. **Whose issues count as running** (#56): only the issues this run started (`saani start` inside a run writes a
`started` line in the run's journal, and only when it is run from the run's folder). Only the run's own commands write in its journal
(#139): a `started` line only from the run's folder, any other line of an issue only when this run started that issue (from any folder:
the run's session works from the main checkout and names the worktree). The owner's `saani start`, `saani comment` or `saani land` on their
own issue during a run leave the journal and its timeline as they were. The owner's own worktrees, made in their own session, take no slot: the run's slots are `[auto]
parallel` less the run's own running issues. The sizing reads the machine's free memory, which already shows the owner's work, so the
machine is not overloaded. `pick` still lists the owner's worktrees (`owner_running`, "the owner's worktrees #12, #15 are in flight"),
keeps their changed files out of other issues, and says "no slot: ..." or "nothing eligible" (`note`, also journaled as a `pick` line when
a run is on, once per change; the line also names each skipped issue in Todo with its reason, `#150 overlaps #129 (saani/auto.py)`, the first 20
and then "+n more", and a pick that finds issues is journaled too, naming them). A run picks once more, after `saani auto status --check`, right before it
ends, and after parking an issue. **A parked issue takes no slot** (#110): an issue the run blocked (its latest `started`, `blocked` or
`landed` journal line is `blocked`, written by `saani comment <n> blocked`) keeps its worktree but is not counted against the slots, and
is listed in `pick`'s `parked` (and by `saani status`, "parked: blocked, takes no slot"). Only the `blocked` kind parks an issue; a
`question` comment does not. The run never re-picks a parked issue by itself, and `--only <n>` on it is skipped too: only `saani start
<n>` (a new `started` line) or its landing re-admits it. Its changed files still keep overlapping issues waiting. The skill tells the
owner about their worktrees before the run starts. Outside a run (no record) every
worktree is the owner's. The record and the journal are per repository, but an owner's own `saani start` from the main checkout while a
run is on is not written in it: that issue is the owner's and takes no slot. `saani kpis` gives the cost per issue, role and model.

**Two sub-modes: interactive and away** (#50). `/saani:auto here` runs in the owner's session: the questions any time, `saani auto on
--here` writes the run's record (stop rules, journal, report) without the guard's switch, so the session stays in present mode and the owner
answers the prompts. `/saani:auto away` asks the questions first, then `saani auto away --id <id> --folder <run folder> [--only N ...]
[--deploy] [--keep-on] [--model MODEL] [--effort LEVEL] [--autocompact WINDOW]` starts a headless session itself, detached from the owner's (a minimized console window on Windows, a new session elsewhere), in
the project's main folder so its committed settings apply: `claude -p "/saani:auto run <id> --folder <path>" --permission-mode auto
--permission-prompts none`, its output in `build/saani-auto-<id>.log`. That session runs `saani auto on`, so the guard registers it and
never the owner's. Without `claude` on the PATH, or when the session cannot start, `saani auto away` exits 2 and prints the command to start
by hand. The session is started with `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0` (the hand command carries it:
`$env:CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS='0'; claude -p ...` in PowerShell). The session's model, effort and auto-compact window are
`--model`, `--effort` (`low`, `medium`, `high`, `xhigh`, `max`) and `--autocompact` (`auto`, or a whole number of tokens, 100000 or more)
of `saani auto away`, else `[auto] model`, `[auto] effort` and `[auto] autocompact`, else none: the flag is not passed and the machine's
default runs. A bad value is refused with the option or the key named. The watcher carries them, the run's record keeps them, and
`saani auto status` and `saani auto report` show them. The wait variable is there because `claude -p` otherwise stops its background coders 10
minutes after its last turn and exits (#52). Before it starts, `saani auto away` warns (it does not refuse) when Claude Code's config
(`$CLAUDE_CONFIG_DIR/.claude.json` if set, else `~/.claude.json`) does not show the main folder, or a parent, as trusted
(`hasTrustDialogAccepted`; it reads that flag only, never writes the file): open Claude Code in the folder once and accept the trust dialog.
The session is run by a small detached watcher (`saani auto watch`, #67): it records the session's process id in `build/saani-auto-<id>.pid`,
and `saani auto status` says when that process is gone while the run is still on (then read the log and `saani auto off --run <id>`). When
the session ends, whatever the exit code, the watcher switches the run off by itself, so a finished run does not stay on and refuse the
owner's next commands. `saani auto off --run <id>` typed earlier by the owner stops that session first (#164): it reads the process id from
the pid file, and only when the process is alive and started when the pid file was written (its start time against the file's time: an id
reused later by another program started after it, and a start time that cannot be read means nothing is stopped, unless the watcher is alive: it
deletes the pid file when the session ends, so file and watcher together prove the id; the pid may be `claude` or the `claude.cmd` wrapper, the
check does not look at the name) it stops it and its process tree (Windows: `taskkill /T /F`; elsewhere: SIGTERM to the descendants listed
beforehand and the session, the whole tree has 15 seconds, then SIGKILL, up to 5 seconds more; the watcher is not in that tree), and only then removes the guard's entries and the record, so the session is never alive without its guard. A
session that will not stop is reported with how to stop it by hand, and the entries are removed anyway. The watcher (its process id in
`build/saani-auto-<id>.watcher`; it deletes the pid file when the session ends) wakes when the session dies and does its end: the report if
missing, the cut-off issues commented as blocked, its own `off`. `off` waits up to 120 seconds for a live watcher, and does that end itself when the record
is still there afterwards (the watcher is gone, or still not finished; the comments are once per run and issue, but a watcher that is slower than
that could still comment an issue a second time, a rare duplicate), also when the session had already ended or would not stop. A record already removed by the watcher is not an error. Worktrees and their uncommitted work, the journal and the report stay. With no pid file (a `here` run, or one started by hand) nothing is stopped and `off` says so. A `here` run is ended by the skill itself after the report. A run started by hand has no watcher: the owner ends it with `/saani:auto off`. `saani auto away` refuses while a run
is on (younger than 12 hours). The watcher gives its session a random token in the environment (`SAANI_AUTO_WATCH`); the session's
`saani auto on` copies it into the run's record, and the watcher ends only a record of its run id that carries its own token. So two starts
that overlap before either `on` never end each other's run: the refused one finds a record with the other's token and leaves it on. The
token is written by `saani auto on` only (refused inside a run once it is on), is in the run's record in the git folder, which the guard
protects from reading and from writing (`.git/saani-auto-run.json` is one of its secrets), and is never printed or logged (the log says
"token matched" or "not this session's record"). A record left by a session that never ran `on`, or by another start, stays for the
owner's `/saani:auto off` (the safe direction). With no sub-mode, `/saani:auto` asks "here or away?". Why headless: the guard decides
every call of a run that is on, but an interactive session can still stop on a prompt the guard never sees (Claude Code falls back to
asking after repeated blocks by its auto mode classifier; a background subagent's prompt waits for an answer). With
`--permission-prompts none` every such prompt is a refusal Claude reads and moves past, as the skill does with the guard's;
`--permission-mode auto` lets Claude Code's classifier decide the calls the guard cannot (a hook that timed out). Neither can be set by the project: `defaultMode: "auto"` in a
project's `.claude/settings.json` is ignored by Claude Code, and a plugin's agents cannot set a permission mode.

**Waiting for a coder, and the cut-off fallback** (#111). `claude -p` exits when a turn ends without a tool call, even with the ceiling
set to 0, which stops the coders and the run. While an issue is in flight and there is nothing else to do, the session therefore calls
`saani auto wait [--minutes N]` (default 8, a finite number above 0 and at most 9.5, because a Bash call lasts 10 minutes at most), alone. It blocks in the
standard library, with no model: every 15 seconds it reads the local branches of the issues this run started (the journal's `started`
lines) that still have a worker worktree, and returns when one has a new commit (its coder handed back) or its worktree is gone, when a
stop rule of the run is reached (`stop`, as in `pick --wait`), at its time limit, or at once when nothing of the run is in flight. It
prints JSON: `reason` (`none in flight`, `handed back`, `stop`, `time limit`), `finished`, `in_flight`, `waited_minutes`. It reads no
GitHub and starts no loop in the session, which is why the guard allows it (`("auto", "wait")` with `--minutes`). The skill says never to end
a turn with a text-only message while an issue is in flight. If the session ends anyway, the watcher's fallback report says which issues
were cut off, with their worktree paths ("cut off while in flight"), and the watcher comments each as blocked with the worktree folder's name
where its work stands (uncommitted changes included; never the owner's full path; the local report keeps the full paths). An issue the session
parked itself (a `blocked` or `question` journal line after its `started` line) gets no second comment, and a repeat never double-posts. The
issue's label and milestone are not touched. A coder that hands back without a commit is seen only at the time limit.

**Keep-on mode** (#70). `/saani:auto here|away --keep-on` (`saani auto away --keep-on`; `--wait` on `away` is refused) makes the run stay on
and keep taking newly eligible issues (filed, relabelled or answered while it runs) instead of ending when its list is empty, until
`[auto] keep_on_quiet_minutes` without work or a stop rule. In v1.1.0, `--keep-on` meant something else: the watcher did not switch the run
off when the session ended (and the skill did not end a `here` run), so the run's record stayed on until the owner ended it or it lapsed.
That meaning is gone since #70 (the run now ends the normal way after the quiet time; the watcher always switches it off when the session
ends), so the name does not carry two meanings. The skill's loop calls `saani auto pick --wait <minutes>` only when nothing is running and nothing is eligible. That command
blocks, in the standard library and with no model (so no tokens are spent while it waits): it runs the same pick as `pick --json` every 3
minutes, returns as soon as an issue is eligible and a slot is free (eligible issues with no free slot are not news), or after the minutes
with an empty `eligible` (it starts no pick that could end past the minutes), or at once when a stop rule of the run is reached
(`saani auto status --check`'s rules, the missing run record included; the JSON then has `stop`, and a reached limit is journalled as a
`stop` line as `status --check` does; a missing record has no journal to write to). `--wait` must be a finite number above 0. It prints `pick --json` plus `waited_minutes` and
`keep_on_quiet_minutes` (`[auto] keep_on_quiet_minutes`, default 60). The guard allows `--wait` on `saani auto pick` (a refused call would count as a refusal, and the skill treats it as a failed wait: two in a row end the run). A Bash call runs at most 10 minutes, so
the skill waits in calls of 8 minutes and adds the empty ones up (a call that fails or times out counts as an empty wait, followed by
`saani auto status --check`; two failures in a row end the run the normal way): when the quiet time (nothing running, nothing eligible) reaches
`keep_on_quiet_minutes`, or a stop rule is reached, the run ends the normal way (the full run, the one pull request, `saani ci pr` rounds, the
report). Each wait is a Bash call that returns, so the headless session's turn stays open and `claude -p` does not exit (#52). The
watcher is unchanged: it still switches the run off when the session ends. There is one pull request per run; an issue that lands after
it is opened joins it (it runs from the integration branch), and the report says so.

**The run's record and its stop rules.** `saani auto on` is the last step before the work (after the owner's questions); `saani auto off
--run <id>` the end: by itself when an away session ends (the watcher) or after a `here` report, else the owner's, from a terminal. The
stop rules live in one place, `LIMITS` in `saani/auto.py`, and are copied into the run's record at `on`:

| Rule | Limit | Measured by |
|---|---|---|
| refusals in total | 40 | the guard's counter (`guard.refusals(run id)`) |
| the same refusal reason in a row | 10 | the longest run of one reason in the guard's log for this run (3 is too tight with the strict grammar); the reason is the precise short code (`glob`, `redirect`, `here-document`...), so a session alternating between them never reaches this rule: those refusals still count toward the 40 in total |
| hours | 10 | now less the record's start |

The skill runs `saani auto status --check` before each pick and whenever a slot frees (so after each landing); exit 3 (also written to the
journal as a `stop` line) means start no new issue, finish or park the running ones, do the end of the run (full run, the pull request if
the integration branch is ahead of production, `saani ci pr` rounds), write the report, and stop (the watcher ends an away run, the skill a `here` run). Exit 3 also when the record is missing while the guard still holds a run for this repository
("the run record is missing"). Refusals are counted for this repository only: a refusal line that names its project counts for that
project, and a run id the registry holds only for other projects counts nothing here. The guard's own entry also lapses after 12 hours,
so a run that never stops is never in auto mode for ever.

**The journal.** While a run is on, every status comment (`saani comment`, and those `start`, `ci pr` and `ci merged` post) and every
landing of an issue this run started adds one JSON line `{time, issue, kind}` to `build/saani-auto-<id>.jsonl` (a `started` line only
when `saani start` runs from the run's folder; an issue the run did not start, the owner's, adds none, #139); lines with no issue
(`stop`, `pick`, `stale`) are written whoever runs the command. It never fails the command it notes.

**The report.** `saani auto report` builds the Markdown from the record, git, gh, the guard's log and the journal: start, end, duration, the model of the main session (or "the machine's default"), why
the run stopped ("Stopped by": the limit reached, or for a run that started nothing the last pick's reason, "no slot: ..." or "nothing
eligible ...", else "finished the list"; a run whose last pick found issues it did not start says "ended with issues still eligible: ...";
`--reason TEXT` adds one), id and the folder's name only (a report posted on a pull request
holds no path of the owner's machine; the watcher of an away run writes the report itself, from git and the journal, when the session ended without one, and prints its path in the log); the issues landed (the `refs #n` of the integration commits since the start, with their titles); the
issues left with a question or blocked (open issues whose latest status comment, written since the start, is the question or blocked kind,
or whose latest journal line is; an issue that landed is never left); a "Release pull request" section (why there is one, "the integration branch was ahead: N commits" when the run landed nothing, or that the branch was not ahead; the no-bump note; the watcher's fallback report has it too; when it cannot be read, the section says so and why); a section "Eligible or in Todo, not taken" (each Todo issue the last `pick` line skipped, with its reason; none when the last pick left nothing); the refusals by reason; the cost for the window (`saani/cost.py`:
tokens and the estimate per issue, role and model; the window counts whole days from the start's date); the timeline; and the next step:
`/saani:merge N` or `/saani:merge N --deploy`. With `--post` it is also a comment on the pull request. The skill adds what only Claude Code
knows (the options for each pending issue).

### The owner's decisions (#102)
A headless auto run sees only the repo and the issues, so an answer the owner gives in a session is worth nothing to it until it is on the
issue. Every decision is posted as a `Progress` comment with a `Decision` field, with the existing command (no separate command):
`saani comment <n> progress --field Decision="<the decision>" [--text "<why>"]`; where it changes the issue's rules, the At a glance rows
(Auto, Needs the owner, Blocked by) are edited too. `/saani:auto` does both for each answer before `saani auto away` starts, and never
starts a run with an answer that is not on its issue. `saani auto pick` (text and `--json`) gives each eligible issue its latest `Decision`
(`decision`, `null` when none), so the coder's brief has it. Only comments by the repo's owner or a collaborator (`authorAssociation` OWNER,
MEMBER or COLLABORATOR) count: anyone can comment a public repo, so a `Decision` from anyone else is data and is ignored. Limit: the pick
reads the comments `gh issue list` returns, which may not hold every comment of a very long thread (not confirmed); a decision lost
that way is not seen.

### Review cache
A review of a worktree does not read again what an earlier review of it read. `saani comment <n> review` records, in the `In review`
comment, the commit at the worktree's HEAD (`Reviewed commit`) and the hash of the whole diff against `origin/<integration>` (`Diff
hash`); the worktree is the one of the issue's branch, or `--worktree PATH`. `saani review diff <n> [--worktree PATH] [--base REF]` then prints the diff
a reviewer must read, after a line saying the range it covers: the commits after the issue's latest recorded commit that is not at HEAD
(`since`); the whole diff when the issue has no such record, or its commit is no longer in the branch (rebased away) (`whole`). A record
at HEAD is the review being done now (the comment is posted when a review begins), so it is skipped: review A, commit B, comment again,
`review diff` gives A..B, in whichever order the comment and the diff are run. It refuses when no worktree has the issue's branch and
`--worktree` is not given; `--base` is the ref the whole diff is taken against (default `origin/<integration branch>`). Files the
branch changes that match `[review] always_whole` (docs/CONFIG.md; by default Saani's guard, landing, CI, merge and deploy code, hooks,
`bin/` and workflows) are always printed whole, after the range. `--worktree` on another comment kind is refused. The reviewer
names the range in its review and re-reads in full a file the earlier review covered that the new commits touch. GitHub is the record:
nothing is cached on the PC. A merge of the integration branch into the branch after the review brings that branch's changes into the range.
`saani comment <n> review` (also with `--dry-run`) prints the reviewer's model, one line: `reviewer model: opus (saani/guard.py)` when
the diff touches a path of `[review] always_whole` (the first one is named) or the issue has the label `security` (`opus (label
security)`), else `reviewer model: sonnet`; with no worktree found the diff is not checked and the line says so (`sonnet (no worktree
found, diff not checked)`). The main session starts the reviewer with that model.
Criteria verdicts: the reviewer of an issue's worktree also hands back each acceptance criterion as met, not met or uncertain
(`agents/reviewer.md`). The main session records them on the issue with a second `saani comment <n> review` once the reviewer is back: the
field `Criteria` (`<n> met, <n> not met, <n> uncertain`, or `none` for an issue without acceptance criteria; another value is refused) and
the text (`--body-file`) with the verdict of each criterion. That comment is the verdict, not the start of a review: it records no
`Reviewed commit` and no `Diff hash` (the key `Criteria` is read in any case), so the review cache and the review rounds counted per
issue (`saani kpis`) see one record per review. It prints no `reviewer model:` line and makes no `issue_state` read of its own (the status reads of `post`, the machine line and the status advance, are as for every comment). A second `Criteria`
key (in any case) is refused: the comment records exactly the reviewer's one line. Who reads the verdicts today: the owner, and the auto
skill, which sends an unmet criterion back to the coder before landing; `saani land` does not read them. `saani/review.py` `criteria_of`
(the verdict of the latest review only: None when a review started after the last verdict) is there for a later check, wired into nothing.
The boxes in the issue body stay as they are: the comment is the record.

### Status comments
`saani comment <n> <kind>` writes a comment in the shape of `.github/COMMENT_KINDS.md` (heading, `--field KEY=VALUE` as a one-row table,
`--text` as the body, or `--body-file PATH`: the body read from a UTF-8 file, a BOM stripped; both is a usage error, an unreadable file posts nothing), posts it with `gh issue comment`, then applies the kind's label change with `gh issue edit` (labels from `[issues]
labels`). Kinds: `started`, `review`, `blocked`, `question` (adds the `answer` label, `help wanted` by default), `progress`, `on-dev` (adds
`in_dev`, `in-dev`), `in-pr`, `on-main` (adds `in_main`, `in-main`, and removes `in_dev`), `deployed`, `linked`. The commands post theirs
themselves: `start` (`Started`, unless `--no-comment`), `land` (`On dev`, unless `--no-comment`), `ci pr` (`In PR`, after the CI status is
set, on the named issues that carry `in_dev`) and `ci merged` (`On main`, on the named issues that carry `in_main` or `in_dev`, whoever did
the relabel), the last two once per pull request and issue. A comment that gh refuses is a warning, never an undone step.

### Issue statuses
GitHub gives every issue a status (public preview since 2026-11-23; no GitHub Project and no extra token scope): Backlog, Todo, In
progress, In review, Done, Not planned, Duplicate. Each has a category (`backlog`, `planned`, `started`, `completed`, `not_planned`,
`duplicate`) that decides whether the issue is open or closed, and a repository board (a saved issue view as a board) lets you drag cards
between them. Saani moves an issue's status forward at its steps, next to the labels, which still say where finished work waits
(`saani/status.py`; the decision is in issue #72 of Saani's own repo):

| Step | Status | Labels |
|---|---|---|
| filed | Backlog (GitHub's default) or no status; an issue in Backlog or with no status is not taken by `auto`, so move it out when it may be (`saani status sync --apply` gives the ones with no status theirs) | |
| `saani start` (the `Started` comment; `--no-comment` sets it anyway) | In progress | |
| the review starts (`saani comment <n> review`), through the fixes | In review | |
| `saani land` (`On dev`; `--no-comment` sets it anyway) | In review | `in-dev` |
| `saani ci merged` / `saani merge` (`On main`), an issue that stays open (`refs`) | In review | `in-main` |
| the merge of the release pull request, an issue it lists with `Closes #n` | Done (GitHub closes it and sets the status) | `in-main` if the project has a `[deploy] command` (To deploy until then; without one a closed issue is never To deploy), else `in-dev` removed |
| `saani deploy` (`Deployed`; closes nothing, records a GitHub Deployment) | unchanged | `in-main` / `in-dev` removed |
| you close it as not planned or duplicate | Not planned / Duplicate | |
| it needs you | unchanged | `help wanted` / `owner-action` (there is no Blocked status) |

Saani's steps never move the status back (the owner can: `saani status set <n> <step>` sets it in any direction, an open issue only; before
an auto run `/saani:auto` reviews the Backlog, listed by `saani status list backlog`, issue by issue with the owner, moving each they accept to
Todo): an issue In review stays there through the landing, the release pull request and main, until the merge
closes it (`Closes #n`) or the owner does (`refs`); a closed issue is never reopened by Saani. `saani auto pick` takes every ready issue except those in Backlog or with no status (an issue nobody triaged), so Backlog is the
place for what may not be taken yet (an issue in Todo or In progress is taken when it is ready; an open issue still marked Done, Not planned or Duplicate is not). Statuses are matched by the names in `[status] names`, then by category (a renamed status still works). On a repo without
statuses (`planningStatuses` is null), or with `[status] enabled = "off"`, no status is set: each step prints a one-line `status of #n unchanged (...)` instead, and Saani works from its labels alone.
`gh` has no status flag yet: Saani reads and sets statuses with `gh api` (GraphQL `setIssueStatus`, the REST `status` field).
Whether "the repo has statuses" is one answer everywhere (`status.has_statuses`, resting on `status.available` and its per-process cache: one call, never one per issue): the pick, `saani doctor`'s profiles and its warning, the map and the kanban. A repo with statuses turned on where no issue carries one yet has them: an issue with no status is in Backlog on the map and the kanban, whatever its milestone, as `saani auto pick` sees it ("no status (Backlog)"); The Granary stays empty until an issue is moved to Todo. If the statuses cannot be read, the map still serves: it falls back to whether a listed issue carries a status, and `/api/state` says so in `statuses.error`, and both pages show it (the map as a warning strip, the kanban page in the header line). `saani ui` keeps the answer for 5 minutes (turning statuses on shows within that, or at once with the Refresh button), and a failed read for 1 minute (so the 5 s refresh does not ask GitHub every time; the Refresh button clears it). The commands keep it for the one run of the command.

The `--dry-run` of `saani land`, `saani merge` and `saani deploy` (and of `saani comment` and `saani ci merged`) prints the status each
issue would get (`dry-run: #12 status -> In review`) and sets nothing; the dry run of `merge` also prints which issues GitHub closes at the
merge and which stay open (`refs`) and each label change, and that of `deploy` the comments, the label removals and the GitHub Deployment. A step
that leaves the status alone says why in one line (`status of #12 unchanged (review): already In review`, or: statuses are off in
saani.toml, the repo has none, they could not be read, the issue was not found) and never fails the command.

#### What is logged, and why
GitHub's timeline records labels, close and reopen with an actor, but the actor is always the owner (Saani uses the owner's `gh` login, so
it cannot tell Saani's change from the owner's), and it records no status change at all. So each comment Saani posts that changes a stage
ends with one hidden machine line (`saani/stagelog.py`, written by `stagelog.line()`, read back in order and with its time by
`stagelog.read()`):

`<!-- saani:stage v=1 from=todo to=works status=In progress by=saani cmd=start run=2026-11-27_2036 -->`

`from` and `to` are places (the ids of the profile table, "Where an issue is"; `from=?` when the step does not know it), `labels` what was
added (+) or removed (-), `status` the status the step really sets, `by` who, `cmd` the command, `run` the auto run's id when one is on. `v` is
the format's version (only `v=1` is read). It is the last line of the comment. A step writes it when it changes a label, a status or the
place, and only then: `start`, `comment review` and the other kinds that set a label or a status, `land`, `ci pr`, `ci merged`, `merge`,
`deploy`. A step run with `--no-comment`, or whose comment gh refuses, writes no line. A status change alone (`status sync --apply`) has a
short comment of its own, `### ↪ Stage` (from, to, why), with the line. The dry runs print the line they would write. The `status` field is
read from the issue just before the comment: it is left out when nothing will move (the issue is already at or past the step, statuses are
off or unreadable). Only the comments of the owner, a member or a collaborator are read back, and only a line that ends the comment (an
example in a code block is not one). A comment the owner edited so that its line no longer parses is ignored, with a warning; comments from
before this change have no line. Known limit: the `run` field is the auto run recorded for the repository, so an attended command run in
the same repository while a run is on carries that run's id. Reading the log to find an issue's stage is not done here.

## Deploy
`saani deploy` (`saani merge --deploy` runs it after the merge; the `saani:deployer` agent runs only its `--dry-run`, reads the logs and
explains a failure: the main session, which sees the owner, runs the real deploy). Settings: `[deploy]` in saani.toml (docs/CONFIG.md).
Each step is printed, the first failure stops with what to do next:
1. CI: the production head (after `git fetch`) has the `[ci] status_context` status `success` and no failed or pending check run. A red
   status or a failed check run on the head always refuses. A head that is not green on itself yet (no status of its own, which is what
   `saani merge` leaves, or a status or check run still pending, e.g. the project's own workflow on the push to production) counts when its
   tree equals a parent's tree and that parent is green (status `success`, no failed or pending check run): the tested content is what goes
   live, so the gate passes at once and the runs still going on the head (they re-check identical files) are not waited for (only a deploy
   job of them is, in step 4). Otherwise the gate refuses and its message says why in one line: whether the head's tree equals a parent's (none: production had moved, a hotfix or a direct
   commit) and which, why that parent is not green, the runs it waits for and the usual length of their workflow (the median of its last
   successful runs). A head with nothing running and nothing proven: open a new integration -> production pull request and merge it.
   A check run GitHub never started counts as not run, neither passed nor failed: a completed run with GitHub's billing or spending-limit
   annotation ("The job was not started because ..."), or an Actions run that ended `startup_failure` or `cancelled` without a single
   step. It is named and left out, so a merge commit whose only check runs were never started falls back to the parent rule above.
   `saani merge` reads check runs the same way. Any other failure, or a run whose annotations cannot be read, still refuses.
2. The issues: every `refs #n` (also `refs #1, #2 and #3`) in `git log <prod tag>..origin/<production>`, open or closed, is read. One whose
   At a glance Deploy row starts with "⛔", "Do not deploy" or "Don't deploy" (any case) refuses the deploy and is listed. "None", "No" and
   "—" mean there is nothing to deploy and never block (the issue templates offer `None / <what to deploy> / ⛔ Do not deploy: <why>`).
   No prod tag yet: a first deploy, so the issues labelled `in-main`, open or closed (the merge closed most of them), are read for the
   marker, and step 5 comments them and takes the label off like the issues of a range.
3. The `[deploy] checks` (each exits 0, e.g. disk space), then the `dry_run` command (empty: skipped). `{sha}` in these commands is the
   commit checked.
4. No two deploys at once: while the project's own CI deploys the commit or is about to, the deploy waits for it, up to `timeout_minutes`
   (a failed deploy job of it, or the timeout, stops the deploy; `--skip-ci` never skips this wait). A deploy job is a job whose name
   matches `[deploy] ci_deploy_jobs` (default `deploy`): one of the commit's check runs not finished, a job of an unfinished Actions run on
   the commit, or an unfinished run of a workflow whose last push run on production had one (its deploy job may not be created yet, when
   it `needs` other jobs). A commit made less than 10 minutes ago is given 90 seconds for the push run of such a workflow to appear (right
   after `saani merge`, GitHub may not have started it). What it waits for is printed with the workflow's usual length; a dry run only
   says it. Seen from the commit's check runs and Actions runs: a deploy started some other way is not.
   Production is fetched again and must still be that commit (else nothing is deployed). Then the deploy, with `timeout_minutes`: its output
   is shown as it comes (an SSH agent's request to confirm presence reaches the owner) and written to
   `build/saani-deploy-<UTC>.log` of the main checkout. A success is exit 0 and, when `log_ok` is set, a match of that regex in the output
   (an invalid regex is refused before anything runs). A timeout or a failure moves nothing. Use `{sha}` in `command` so the server
   deploys exactly the commit that was checked, not whatever it fetches.
5. After a success: the prod tag moved to the deployed commit and pushed (`git push origin refs/tags/<prod_tag> --force`: the only force
   push Saani does, for the moving tag and nothing else), then `### ✔ Deployed` (commit, log file name; once per commit) on each issue of
   the range, open or closed, with `in-main` / `in-dev` removed from it, then a GitHub Deployment on the deployed commit (REST
   `deployments` plus a `success` status; environment `[deploy] environment`, default `production`). `saani deploy` closes no issue: the
   merge of the release pull request did (`Closes #n`, Close at release). A Deployment GitHub refuses is reported and does not undo the
   deploy.

An auto run never deploys: the owner's "merge and deploy" (or "deploy") does.

**When GitHub will not run the CI** (no paid minutes, a spending limit): `--skip-ci "<why>"` (the owner's, typed by hand; refused in an auto run and without a reason) skips step 1 only, for when GitHub will not run the CI: it prints what the gate said and the reason, writes both at the top of the deploy log, and the other steps all run. `saani merge --deploy --skip-ci "<why>"` does the same after the merge. The guard denies `saani deploy` and `saani merge` in an auto run, and `--skip-ci` is also refused when the headless run's variable `SAANI_AUTO_WATCH` is set. Use it when the content is known to be tested (e.g. the pull request's head was green); it is not a way around a red CI.

**The key** (`saani/keyload.py`, `[deploy] key_prompt`): when a `[deploy]` check, the dry run or the deploy uses `{key}`, step 3 first asks
the SSH agent (`ssh-add -l`, compared with the key's fingerprint) whether it holds the key; if it does, nothing is shown. If not, the owner
loads it without leaving the session, on a ladder, each step used only when the one before is unavailable or fails:
1. a dialog through `SSH_ASKPASS` (`SSH_ASKPASS_REQUIRE=force`), drawn by the platform's own tool: a PowerShell (WinForms) box on Windows,
   `osascript` on macOS, on Linux the system's askpass (`ssh-askpass`, `ksshaskpass`), else `zenity`, else `kdialog`;
2. a new terminal window that runs `ssh-add` (a new console on Windows, Terminal.app on macOS, the first of `x-terminal-emulator`,
   `gnome-terminal`, `konsole`, `xterm` on Linux), while Saani polls the agent;
3. no desktop (a remote shell, a container): Saani prints the one `ssh-add` command and polls the agent for up to 180 seconds, then stops
   with a message.
The passphrase goes from the dialog or the terminal to `ssh-add` and nowhere else: not Saani, not this session, not a log, not the journal. The
key is loaded with `ssh-add -t <seconds>` (the run only: the commands' timeouts and a margin) and, when Saani loaded it, removed at the end
(`ssh-add -d`), also after a failure. On Windows the key is loaded without `-t`: the Windows OpenSSH agent refuses a key lifetime (`agent refused operation`), so its lifetime is the run, ended by Saani's `ssh-add -d`. A refusal by the agent is not a cancelled dialog: it stops the ladder at once with the agent's message, and no second prompt opens. A key that was in the agent already stays. On Windows `ssh-add` and `ssh-keygen` are the Windows OpenSSH client's (`System32\OpenSSH`, else the first absolute PATH folder with `ssh-add.exe`, never Git's `usr/bin`: Git's copy cannot reach the Windows agent, so a Git Bash session would see "no agent"); a missing client stops with how to install it. No agent reachable stops with how to start it. A run that
must not prompt (the headless auto run's variable `SAANI_AUTO_WATCH`) fails at once when the key is not loaded; the guard also refuses
`saani deploy`, `ssh-add` and every dialog tool in an auto run. Saani stores no passphrase and no copy of the key. Not handled here: a deploy
the project's own script made outside Saani.

**The owner's approval** is that word plus the tap of the SSH agent that holds the deploy key: no phone notification. The key's path is
`[deploy] key`; Saani passes it through (`{key}` in the commands, shown as `<key>` when printed) and never reads its content. Each command
that uses `{key}` may ask for its own tap.

**The owner's side, once** (a sketch, to verify for your setup; Saani does none of it):
- **Never use a bare forced command** (`command="deploy-prod"` and nothing else) with these settings: a forced command ignores what the
  client asked, so every check and the dry run would run the real deploy. Force a gate script instead, which allows only the exact values of
  `$SSH_ORIGINAL_COMMAND` and refuses the rest. In `authorized_keys`:
  `command="/usr/local/bin/saani-gate",no-pty,no-port-forwarding,no-agent-forwarding,no-X11-forwarding ssh-ed25519 AAAA...`
  and the gate:
  ```sh
  #!/bin/sh
  # /usr/local/bin/saani-gate: the only things this key may ask for
  set -fu
  set -- $SSH_ORIGINAL_COMMAND          # split on purpose: every word is checked below
  is_sha() { printf '%s' "$1" | grep -Eq '^[0-9a-f]{40}$'; }
  case "$*" in
    "check-disk") exec /opt/webshop/bin/check-disk ;;
    "deploy-prod --dry-run "*) [ $# -eq 3 ] && is_sha "$3" && exec /opt/webshop/bin/deploy-prod --dry-run "$3" ;;
    "deploy-prod "*)           [ $# -eq 2 ] && is_sha "$2" && exec /opt/webshop/bin/deploy-prod "$2" ;;
  esac
  echo "refused" >&2
  exit 1
  ```
- Better, two keys: the deploy key allows only `deploy-prod <sha>`; a second key, for the checks and the dry run (`checks` and `dry_run`
  name its path directly, not `{key}`), allows only `check-disk` and `deploy-prod --dry-run <sha>`. A mistake in a check then cannot deploy.
- The deploy key held by an agent that asks at each use (for example a hardware key that needs a touch, or an agent with confirm-on-use):
  check that your agent really asks every time, and whether the tap can come from the phone or only from the PC.
- A passphrase is never pasted into a chat.

## Sentinel
`saani sentinel <name>` (the `/saani:sentinel` skill; settings `[sentinel]`, docs/CONFIG.md) runs one named, read-only diagnostic on the
project's server through a key the server restricts to its dispatcher, which reads the name as `SSH_ORIGINAL_COMMAND` and accepts only the
known names (one key per project; the owner's setup guide and security checklist: docs/SENTINEL.md). The command owns every ssh detail, so an agent never builds an ssh command line: only a name from
`[sentinel] scripts` runs, exactly one, plain, nothing after it, checked before ssh starts. The key's path comes from saani.toml, absolute
or `~/...` and outside every repo; before connecting the command checks that the file exists and that its own process (the one that
starts ssh, a headless run's too) can open it, and refuses naming the setting otherwise; it never reads the key. `known_hosts`, when
set, follows the same rules. The ssh that runs is the first `ssh` in an absolute folder of the PATH, started by its absolute path (never
one in the current folder, nor in a folder inside the main checkout, the worktrees folder or a worktree, such as an activated virtual
environment; on Windows only `ssh.exe`, never a `.cmd` or `.bat`, which would run through cmd.exe; that is Git's ssh when Git's
`usr/bin` comes before `System32\OpenSSH`). The ssh command is a list
(no shell) with no ssh config file read (`-F none`), the key alone (`IdentitiesOnly`, no agent), `BatchMode`
(never a passphrase or password prompt), no terminal, no agent, X11 or port forwarding, a strict host key check (`known_hosts` when set)
that never writes a key (`UpdateHostKeys=no`), a 10 s connect timeout. The script is stopped after `timeout_seconds`; each output stream
is capped at `max_output_kb`, and a stream cut by the cap or by the stop loses its unfinished last line (a value cut in two would no
longer look like one to the redaction); stdout and
stderr both go through `saani/redact.py` (the project's switches and `redact_extra`) before anything is printed, and the raw output is
kept nowhere. Exit codes: 0 the script exited 0, 1 it exited non-zero (its redacted output printed), 2 refused before ssh, 3 could not
connect, authenticate or verify the host (ssh's 255, so a script that exits 255 reads as 3), 4 timeout, 5 the redaction refused (nothing
printed). `--list` prints the names, `--dry-run` the ssh command with `<key>`; neither starts ssh or touches the key. Away runs may use it
(the owner's answer of 2026-11-29): an auto run's guard allows exactly `saani sentinel <name>`, `<name> --dry-run` and `--list`, the name
one of `[sentinel] scripts` as the run started, and still refuses `ssh`, `scp` and `sftp` themselves (The guard, above). Every `[sentinel]`
setting (host, user, port, key, known_hosts, timeout, output cap, scripts, redaction) is read from the main checkout's `saani.toml`,
whichever checkout the command runs in, so an older worktree's copy never counts; and a run cannot change that file (it is protected).

## Releases
`saani release pr [--dry-run]` makes the one integration -> production pull request, so every merge into production is a release: it
opens it (title `Release v<version>`) or, when one is open, updates its title and body; never two. The issues are those that `refs #n` in
`git log <production>..<integration>` names and that are open. The body is their release notes (as `release notes --pr`), then one line
per issue: `Closes #n` when nothing is left for the owner (GitHub closes it at the merge): its At a glance Auto row is yes, or it is no and
Needs the owner is No (made in an attended session, done when it lands); `refs #n` when Auto is partly, Needs the owner is an answer or an
action, the issue has an open sub-issue (a parent, read once per release pull request), or it has no table (its owner part stays open: the
owner closes it). With `[release] version_file`, the pull request gets the milestone `v<version>` (Release milestones, below); without
it, the milestone of its issues when they all share one, and the output says there is no milestone step. It refuses,
with the next step, unless `[release] version_file` holds a higher version on the integration branch than on production (compared by its
numbers); a project without `version_file` has no such check, and the output says so. `--dry-run` prints the title, the body and the issues
and writes nothing. It is the owner's command: the guard does not allow it in an auto run, which ends with its report as before.
`saani ci pr` and `saani merge` work on that pull request as before.

Release check: after `/saani:release pr` opens or updates the pull request (not with `--dry-run`), the reviewer runs in release mode
(Opus): for each issue listed with `Closes #n` it checks the acceptance criteria against dev as it is, since a later landing can undo
part of an issue that was reviewed on its own branch, and a merge would close it as done. The pull request gets one comment (the issues
checked, met or not, each with its link); an issue with an unmet criterion gets a `Question` comment (`saani comment <n> question --field
Criterion=...`) with what dev has and a recommendation (finish it, or `refs` instead of `Closes`). Nothing is asked of the owner when every
criterion is met. The pull request's lines stay the owner's to change.

The release notes live in the GitHub issues, not in a file: each issue's `## Result`, its Type and the commits that landed it (`saani
release notes`). `CHANGELOG.md` is frozen. `saani merge` turns them into a GitHub release by itself when it should: after the merge, with
`[release] version_file` set (docs/CONFIG.md), it reads the version in that file on the merge commit and on its first parent (from GitHub,
no checkout needed). A pull request that does not change it creates nothing, and says so. When it does, `v<version>` is created on the merge
commit (`gh release create v<version> --target <merge sha> --title v<version> --notes-file ...`) with the notes of the pull request's issues
(`refs #n`, as `release notes --pr`). When the version it changes to already has a release (a revert, say), the merge does not touch that
release: it prints "no release: v<x> already exists". With `[release] close_on_release = true` and no `[deploy] command` (the release is the
deploy), a release the merge just made also closes the issues it carries: the open ones the pull request names with `refs #n` and the open ones
labelled `in-main` (left by an earlier merge), each as completed, without `in-dev` and `in-main`, with a comment naming the version. A `refs`
issue with work left (the rule of `Closes` / `refs` in the release pull request: Auto Partly, an owner part, an open sub-issue, no At a
glance) is left open: no close, no milestone, `in-dev` removed and `in-main` kept (it stays at the Launch Pad; a later release checks it again and
closes it once its work is done); the merge prints a line for it, and posts no stage change. The merge (and `--dry-run`)
prints one line for the refs issues the release closes (only when it will make a release: `version_file` set and its version changed) and
one for those that stay open; a number gh cannot find is skipped with a warning, an issue it cannot read stays open (warned), and neither
stops the other closes or the later steps. The `in-main` issues get the same check. The doctor does not expect an open issue, nor one the
release did not close, in the release's milestone. `saani ci merged` run by hand after the release exists prints the unchanged summary (no
release is due any more). No release, no close. A tag is never moved or deleted. If the release step fails for any reason, the merge
stays done: `saani merge` prints a `next:` line with the `saani release create <version> --target <sha> --from-pr <N>` to run by hand, and
exits 1; with `--deploy` the deploy still runs and the `next:` line is printed again as the last line. The version is read from the first
line that starts with `version` or `__version__` (the key quoted or not, then `=` or `:` and a quoted value: `__version__ = "1.2.0"`,
`"version": "1.2.0"`), so `python_version`, `target-version` and comments do not count. `saani release create` is that same step by hand,
for a past version too (`--target` a commit, `--milestone` or `--notes-file` for its notes).

### Release milestones
The git history and the milestones match: each release `vX.Y.Z` has a **closed milestone of the same name holding exactly the issues it
closed**, and no open milestone carries the name of a release that exists. The release's version comes from `[release] version_file`, so
the milestone is named from it, never planned by hand; nothing of this runs in a project without `version_file` (there is no version, so no
milestone to name), and each command says so. The milestones are read and written through the REST API (`gh api`), so a closed milestone
can receive an issue (saani/milestones.py).
- **`saani release pr`** creates the milestone `v<version>` when it is missing (open; a closed one with no release yet is reopened; when
  the release `v<version>` already exists it refuses: bump the version), sets it on the pull request, and moves into it every issue the
  pull request closes (a closing keyword in its body or a commit's message, as the merge reads them); an issue listed with `refs #n` (not
  finished) keeps its milestone. `--dry-run` prints those moves and writes nothing.
- **`saani merge`**, after it creates the release `v<version>`: every issue the merge closed (`Closes #n`, and with `close_on_release` the
  issues the release closed) is in the milestone `v<version>`, moved when it is not (one added to the pull request after `release pr`, say;
  the milestone is made when missing), then the milestone is closed. An open issue still in it is named in a warning (move it to the next
  milestone); an open "Live checks ..." issue is not, it stays there by design (The Far Outpost), here and in the doctor. An issue number
  that does not exist for gh (a typo, a deleted or transferred issue) is skipped with a warning, here and in `release create`; any other
  failure to read it (an outage) fails the step, so a milestone is never closed with issues left out. A failure there never
  undoes the merge or the release: it prints a `next:` line (`saani release create v<version> --target <merge sha> --from-pr <N>`: on an
  existing release it only edits the notes, then does this step again) and exits 1, like the release step. Without `version_file`,
  `saani merge` (and its `--dry-run`) says there is no milestone step.
- **`saani release create`** does the same for the closed issues of its notes: with `--from-pr`, those the pull request closes or names in
  its description; with `--milestone` or `--notes-file`, the `- #n` lines of the notes.
- **The clash**: an open milestone whose title is the tag of a checked release that exists (from `[release] milestones_from`, the doctor's
  scope; an older release's open milestone blocks nothing) is never reused: `release pr` and `merge` (before the merge; a read that fails,
  whatever the error, only warns) refuse with the fix: rename it to the next, unreleased version, or move its issues to another
  milestone and close it.
- **`saani doctor`** ends its text output with the drift between the releases and the milestones, a warning (never a refusal; `--json` and
  the exit code are unchanged): a release with no milestone of its name; a closed issue the release X closed whose milestone is not X; a
  release's milestone still open; an open milestone named after an existing release that holds open issues; a release's closed milestone
  holding open issues. What X closed is read from git: the commits between its tag and the final release before it (by version, the tags
  fetched first), a closing keyword in their messages, and the description of each pull request into production that the range's
  first-parent merge commits name ("Merge pull request #N", so a pull request merged into the integration branch is never read), one REST
  call per pull request: its `Closes #n`, and with `close_on_release` and no `[deploy] command` also the `refs #n` issues that release
  really closed (`saani merge` leaves the comment "Released in v<version> ..." on each; a refs issue it left open with work left, and
  the owner closed by hand later, is not credited to the release and never moved into its milestone; read only for the closed refs candidates). A pull request that cannot be read is skipped and named. Only final releases (a pre-release such as
  `v1.3.0-rc.1` needs no milestone) from `[release] milestones_from` (a tag like `v1.2.3`, compared by version; empty: every release) are
  checked, so a project with older history starts the rule at one release. `saani doctor --fix` only reports this (an auto run reports it
  and never moves a milestone); the owner's **`saani doctor --fix-milestones`** (no issue numbers; `--dry-run` prints the moves and writes
  nothing) makes the safe moves: the missing milestone renamed from the one open milestone titled like a version (`v1.2.3`; never Later,
  Next or a sprint name) that holds only issues closed in that release, else created; the issues moved; each release's milestone that
  holds no open issue closed. The rest (open issues in a release's milestone) is listed for the owner.

## KPIs
`saani kpis` counts what the repository and the logs know: issues landed per day (from the `refs #n` of the integration branch's commits),
landings and conflicts by file, the flaky tests (failed, then passed alone at landing: the count and per test; JSON keys `flaky` and
`flaky_tests` under `landings`), test jobs per kind (median wait and run, failures). The owner's waiting time and interventions have no
machine record: it says "not measured". It also reads Claude Code's session transcripts (`~/.claude/projects/<folder>/`, or under
`CLAUDE_CONFIG_DIR`; the folder of the main checkout and those of the worktrees, subagents included, never a sibling project's) and shows
"Tokens and cost (estimate)": input, output, cache read and cache write tokens and an estimated cost per issue (top 10 by cost), per role
(`architect`: Claude Code's main session, or the subagent's type: coder, reviewer...) and per model, also in `--json` under `tokens`. Each
role's cost is also split into input, output, cache read and cache write, in dollars (`cost_split` in `--json`), to see which part a
setting such as the effort or the auto-compact window moves. A
breakdown by issue size x role x model (`by_size` under `tokens`) takes each issue's size from its At a glance Size row (`?` when it has none
or `gh` cannot be read) and shows the cost per issue and the review rounds per issue of the size (the reviews recorded in its `In review`
comments), so a cheaper model that causes more rework shows. Only
ids, models, usage numbers, folders, branches, times and subagent descriptions are kept, never a message's text (the lines are parsed whole,
only those fields are retained); a message id counts once. A message belongs to the issue named by its worker branch (the project's own
branch pattern), else by its worktree folder, else by `#n` in its subagent's description, else to "unattributed" (the main session's
overhead). The prices are one table in `saani/cost.py` (USD per million tokens, by model id or family; a cache write costs 1.25x the input
price for 5 minutes, 2x for 1 hour): estimates, to check against the provider's price page; a model without a price shows its tokens and a
cost of "?". `--baseline` adds the window of the same length just before (git history only).

## Models and cost
1. **No model where a script will do.** Running tests, landing, relabelling and the gate are scripts. A model only reads a failure and says
   what it means.
2. **Judgement stays on the strongest model.** Claude Code's main session and the Reviewer keep a top model; a weak review lets bugs
   through.
3. **Routine roles go to the cheapest model that passes.** The Researcher's first pass, the Tester's summary and simple coding
   tasks are candidates for cheaper models, from any provider. Chosen by a trial, never by a price list alone. The trial now running: the
   Coder of an `S` issue runs on haiku (effort low). It is judged after 10 `S` issues by the review rounds per `S` issue, against the
   baseline commented on the issue that started it (#190); more rounds, and the `S` coder goes back to sonnet.
4. **Through a harness that keeps the rules.** Whatever the tool, a worker gets the same limits: its own worktree, no push except through
   the landing, no keys. A tool that cannot enforce that runs read-only.
5. **Data.** The code and the prompts go to the provider of each model; a provider that trains on inputs is not used.
6. **Measured.** Each run logs its model and cost; a role moves to a cheaper model only after a trial on real issues shows the same quality.
   `saani eval` is that trial on the project's own landed issues (Eval, below).

## Eval
`saani eval` replays issues the project already landed, with a candidate model for the coder, and scores each against its original
landing: the trial rule 6 asks for, run on the project's own issues through Saani's own harness, without waiting for new issues to land
and without putting real work at risk. It never pushes, lands, comments or labels: nothing reaches GitHub (it reads the issues and
fetches the integration branch).

- **What it replays.** `saani eval pick --count N [--since DATE]` takes, from git (the `refs #n` commits of `origin/<integration>`, no
  merges, the generated-files commits left out) and `gh` (closed issues), the most recently landed issues that have a `## Result`,
  acceptance criteria (checkbox lines under `## Acceptance criteria`) and test files among their commits (a path under `tests/`, `test/`,
  `__tests__/`, `spec/`, `specs/`, or named `test_*`, `*_test.*`, `*.test.*`, `*.spec.*`). For each it records the base (the parent of its
  first commit), the landed commit (its last), its test files (each as the landing left it, or deleted), the lines its commits changed, the
  original's cost (the transcripts, `saani/cost.py`; none when Claude Code no longer keeps them) and review rounds (its `In review`
  comments), and the body as it was at landing: the version of GitHub's edit history (`userContentEdits`) current when the last commit
  was made; the current body when it was never edited or not since, or when the history cannot be read. The set file says which
  (`body_source`). The file is `build/saani-eval-set-<stamp>.json` and can be run again with another candidate.
- **Which commits are an issue's own.** A release's version bump names every issue of the release, so it is no issue's commit: one whose
  subject is `Release <version>: version bump` (`saani release`'s), or one that touches `[release] version_file` and changes at most the
  version line of each file it touches (two lines a file, no test file), is left out, like the generated-files commits. An issue's
  landed commit and its landing time are its last own commit's; each test file is taken at the last of its own commits that touched it.
- **How it replays.** `saani eval run --set FILE --coder-model M [--effort E] --budget USD`, per issue, in the set's order: a repository
  of its own, `<name>-eval/<id>/<n>` beside the main checkout: `git init`, then only the base commit fetched from the main checkout
  (`git fetch --depth 1 --upload-pack "git -c uploadpack.allowAnySHA1InWant=true upload-pack" <main checkout> <base>`: the main
  checkout's side gives a commit that is no branch tip, under any protocol version, and no config file is changed), checked out on the
  branch `replay` (`[worktrees] setup` runs in it). It is no worktree of the project: it has no remote, shares no ref, branch or stash
  with the project's repository and holds none of the original change's objects. It has no tags and no history either: a project whose
  tests or setup read them (`git describe`, setuptools-scm and the like) fails its hidden tests or its setup for every candidate, so
  an eval does not suit it. A headless coder runs in it, `claude -p` through the
  runner function (`saani/runner.py`, the argv an away run uses, with the eval's own flags added: below), on the candidate model and
  effort, briefed (on its standard input) with `agents/coder.md` and the issue as it was at landing; then the reviewer, always on
  **opus at effort high** (the fixed judge: every candidate is reviewed by the same model at the same effort, passed explicitly), with
  `agents/reviewer.md`, the issue and the diff from the base. While the reviewer finds an unmet criterion, its report goes back to a new
  coder session, at most `--max-rounds` reviews (default 3). A session is stopped past `--minutes` (default 60). The briefs, the
  sessions' output and the tests' output are kept in `build/saani-eval-<id>/`. The coder's own `saani test` runs in the eval
  repository's own test queue, with the base commit's `saani.toml`.
- **Hidden tests.** After the candidate's change, the original landing's test files are written over it from the main checkout (`git
  show <commit>:<path>`, each at the last of the issue's own commits that touched it; one that commit deleted is removed), and the
  landing tests (`[tests] landing`) run in the eval repository through the project's test queue, as `saani test --kind landing --fresh`
  runs them, with the sessions' environment (below: this is code the candidate wrote). Pass or fail is recorded per issue. A test file
  can hold another issue's change and fail for that reason alone: one merged into the landing's branch, or one that landed between the
  issue's own commits (the issue changed a test file, another issue changed it, then a follow-up commit of the issue changed it again:
  the follow-up's version carries the other's change). Read a failure before judging the model.
- **What it scores.** Per issue and in total (`build/saani-eval-<id>.md`, and `.json`; `--json` prints the JSON; `saani eval report --id
  ID` again): hidden tests pass or fail, the criteria met / not met / uncertain (the reviewer's `Criteria:` line), the review rounds, the
  cost (estimate, `saani/cost.py`, from the sessions' own transcripts: coder and reviewer), the wall time, the lines changed, and beside
  them the original's cost (every session attributed to the issue, all roles) and review rounds and lines. The report names the judge:
  its model and effort, and the model ids its sessions' transcripts show.
- **Retest, and the control.** The hidden tests run in the sessions' environment without origin's push URL (that rewrite would reach
  every repository the tests make themselves and fail their start and land tests, whatever the candidate wrote); the rewrite of the
  GitHub URLs stays. `saani eval retest --id ID` scores an eval's hidden tests again, with no model session and no spending, for each
  issue whose repository still exists (`saani eval clean` removes them): the landing's tests are also run on the original landed commit
  (the control, once per commit), and the verdict is `pass` when the candidate fails nothing the control does not fail, `fail (n new)`
  otherwise, and `inconclusive` when what it adds is only an ImportError, ModuleNotFoundError or AttributeError (a name the issue does
  not specify, which the landing's tests use). The first verdict is kept as `hidden_tests_first`; the report adds the new failures and
  the control's failures per issue.
- **Its cost, and the budget.** Each issue costs a coder and a reviewer session per round. Before each session (coder and reviewer, every
  round) the run adds up what it spent, this issue's sessions included; once that reaches `--budget`, it stops there and the report says
  where (`#<n>, before its reviewer session of round 1: ...`). The issue keeps what it has: with no review done its hidden tests are not
  run. It stops too when a cost cannot be read (no transcript found, or a model without a price): the budget could not be kept. Each
  session also gets the budget left as Claude Code's own cap (`--max-budget-usd`), so one session cannot run far past it. A candidate
  model without a price in `saani/cost.py` is refused.
- **Kept apart from the auto machinery.** The eval folder is outside the workers' worktrees folder, it holds no worktree of the project
  and no branch of the project's is made, so `saani auto pick` (its started issues and its overlap check), `saani status`, the map's
  worktrees, `saani prune`'s leftover folders and the doctor never see it; its transcript folders are neither the main checkout's nor the
  worktrees folder's, so `saani kpis` does not count their cost. The map's list of live sessions may show an eval's session (its folder
  name holds the project's), with no issue. A `[worktrees] folder` that holds the eval folder (or the reverse) is refused.
- **Guardrails, not a sandbox.** Saani's guard does not apply to an eval's sessions: no auto run is registered for them. What applies is:
  - deny rules (`--settings`, a file per issue and role in the run's `settings/` folder): the web (`WebFetch`, `WebSearch`, `curl`,
    `curl.exe`, `wget`, `Invoke-WebRequest`, `Invoke-RestMethod`), the GitHub MCP server under its usual names, `gh`, `git push`, `git
    remote`, `git fetch`, `git pull`, `git clone`, `git ls-remote`, `ssh`, `scp`, and the commands of Saani that land, merge, deploy,
    release, comment or start a run; each command in both shells (`Bash(...)` and `PowerShell(...)`, from one list). The reviewer is
    also denied the editing tools (Edit, Write, NotebookEdit) and `git commit`, `git reset` and `git checkout` in both shells. A deny
    wins over any allow, the user's own included;
  - deny rules for the folders that hold the original change: the main checkout (its history and `build/`), the workers' worktrees
    folder, Claude Code's transcripts and file history (`<config>/projects`, `<config>/file-history`), the other eval runs' folders and
    the other issues' repositories of the same run (a later issue's base can hold an earlier one's change): `Read` (which Grep and Glob
    apply too) and `Edit` (which covers Write) under each, in Claude Code's path syntax (`//` and the path with forward slashes, a
    Windows drive as `/c`: `Read(//c/w/webshop/**)`), and `git -C <folder>` and `cd <folder>` in both shells, spelled `C:/...`,
    `c:/...` and `/c/...`, quoted or not, followed by a space, a slash or a closing quote (never a bare prefix: that would fence off the
    eval repositories beside it too);
  - no MCP server (`--strict-mcp-config` with no `--mcp-config`), so no GitHub tool;
  - the user's settings only (`--setting-sources user`): the project's allow list (`.claude/settings.json` of the base commit) does not
    load;
  - gh signed out (an empty `GH_CONFIG_DIR`; `GH_TOKEN`, `GITHUB_TOKEN`, `GH_ENTERPRISE_TOKEN`, `GITHUB_ENTERPRISE_TOKEN` and
    `GITHUB_PERSONAL_ACCESS_TOKEN` taken out of the environment);
  - git unable to push: no remote, no credential helper and no password prompt, and every push URL under `https://github.com/`,
    `git@github.com:` or `ssh://` rewritten to a folder that does not exist (`GIT_CONFIG_COUNT`, `pushInsteadOf`);
  - a history that holds only the base commit, so the original change cannot be read from it;
  - the briefs: never push, land or comment, never read GitHub or the web, never look outside the eval repository.

  These are guardrails, not a sandbox: a session that sets out to get past them can. What remains open: a tool that is not denied
  can still reach the network or the disk, so a public repository can still be fetched (by `python`, `node` or any program that speaks
  HTTP), and the main checkout can still be read by a script, by `git --git-dir=...`, by a relative path (`git -C ../webshop`) or a
  backslash spelling of it. The score of a session that did so is void; the transcripts in `<config>/projects` show what each session
  ran. The guard's allowlist does not know `saani eval`, so an auto run is refused all of it.
- **Clean.** `saani eval clean [--id ID] [--dry-run]` removes the eval's run folders (each holds the `.saani-eval` mark `saani eval run`
  wrote) and their repositories, nothing else: no branch, no worktree and no other folder. The reports and briefs in `build/` stay.

## Choices, and why
- **Claude Code subagents.** A coding tool with editing, git, tests, review, hooks and permissions per worker.
- **No cockpit app.** Multi-agent cockpits show many agents to a human who dispatches them; here Claude Code dispatches and the owner keeps
  one conversation. The map is enough for a glance.
- **Agent teams later.** Claude Code's agent teams are experimental and document no worktree per teammate; they are to be tried on research
  and review only.

Sources: [Claude Code subagents](https://code.claude.com/docs/en/sub-agents), [Claude Code agent
teams](https://code.claude.com/docs/en/agent-teams).
