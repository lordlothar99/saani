# saani.toml: the settings of a project

One file at the project's root, committed (a worktree reads its own copy). `examples/saani.toml` is a full, commented example. An unknown
setting is refused, so a typo is never silent. Commands are lists; `"{python}"` is replaced by the Python that runs Saani.

| Table | Key | Default | Meaning |
|---|---|---|---|
| `[project]` | `repo` | (required) | GitHub `owner/name` |
| | `owner` | `""` | GitHub login assigned when work on an issue starts (the "in progress" sign); empty: never assign |
| `[branches]` | `integration` | `dev` | where work lands, one landing at a time |
| | `production` | `main` | what is released; the release pull request goes integration -> production |
| | `prod_tag` | `prod` | the tag that marks what is live; a hotfix starts there |
| `[worktrees]` | `folder` | `../<repo name>-wt` | where the workers' worktrees go (relative to the main checkout, or absolute). Outside the main checkout, it must be in Claude Code's `permissions.additionalDirectories`, best in the project's committed `.claude/settings.json` as a relative path (`"../webshop-wt"`, read from the project's folder, so one line covers every developer), or a command that writes there asks the owner: `saani status` warns with the line to add |
| | `setup` | `[]` | commands run in order inside a new worktree, each a list like `[tests]` (`{python}` expanded): `saani start` runs them right after it makes the worktree, the PC's CI before `check` in its temporary worktree. For installs a fresh checkout lacks: `[["npm", "ci"]]`, `[["{python}", "-m", "pip", "install", "-e", "."]]`. Commands start without a shell: on Windows, `npm` (a .cmd file) goes through `node` or `cmd /c`. A failing command stops the rest; `saani start` still stands (the claim and the worktree stay, it prints `SETUP FAILED` and exits 0), the PC's CI counts as failed |
| `[issues]` | `types` | `{Task = "task", Feature = "feat", Bug = "bug"}` | GitHub issue Type -> branch prefix; an issue with another Type, or none, is refused |
| | `hotfix_default_type` | `bug` | the prefix of a hotfix whose issue has no Type |
| | `labels` | see below | the labels Saani reads and writes |
| `[status]` | `enabled` | `auto` | GitHub's issue statuses (docs/SAANI.md, Issue statuses): `auto` = used when the repo has them, `off` = labels only |
| | `names` | `{backlog = "Backlog", todo = "Todo", started = "In progress", review = "In review", done = "Done"}` | the status of each step, by name; a step whose name is not found takes the status of its category (review: the last `started` one). Other keys are refused |
| `[pipeline]` | `trust` | `["status", "git", "labels"]` | the order of trust: when an issue's signals disagree on its place, the first of these wins (docs/SAANI.md, "Where an issue is"). A list may name only some (`["labels"]`: the labels first, as before, then status, then git); each signal once; any other name is refused with the allowed ones |
| | `place` | `{}` | an order of trust for one place, e.g. `depot = ["labels", "git", "status"]` (under `[pipeline.place]`); the places: `backlog`, `todo`, `you`, `works`, `proving`, `yard`, `depot`, `tower`, `pad`, `outpost`, `citadel` (an unknown one is refused with the list); the others keep `trust` |
| `[commits]` | `trailers` | `["Why", "Undo"]` | the lines each commit on a worker's branch or the integration branch must carry |
| `[tests]` | `landing` | `[]` | before every landing: the tests a change can affect (empty: no tests at landing). The old name `tier1` is still read, with a message to rename it; both at once are refused |
| | `full` | `[]` | everything: before a release, and the PC's CI |
| | `check` | `[]` | quick checks before the full run on the PC |
| | `timing_reports` | `[]` | files copied into a new worktree (the first is the newest timing report among worktrees) |
| `[review]` | `always_whole` | Saani's own guard, landing, CI, merge and deploy code, its hooks, `bin/` and workflows | path globs (forward slashes, `*` also crosses folders): files a re-review (`saani review diff`) reads whole when the branch changes them, however little changed since the last review. A list replaces the default |
| `[land]` | `generated` | `[]` | files rebuilt at landing, never by hand; a conflict there takes the integration copy |
| | `rebuild` | `[]` | commands that rebuild them, in order (a list of command lists) |
| | `frozen` | `{}` | `path = "mark"`: once the mark is in the first 2,000 characters of that file on the integration branch, no branch may change it |
| | `lock_stale_hours` | `2` | a landing lock older than this is taken over (a lock whose process is gone is taken over at once) |
| | `push_attempts` | `3` | how many times a landing merges again when the integration branch moved under it |
| `[deploy]` | `command` | `[]` | the deploy, a command list, e.g. `["ssh", "-i", "{key}", "deploy@host", "deploy-prod", "{sha}"]`; `{key}`, `{sha}` (the commit checked, so the server deploys exactly it), `{python}`, `{root}` (the main checkout) and `{deploy_dir}` (the deploy checkout, see `folder`) are expanded. Empty: `saani deploy` refuses |
| | `dry_run` | `[]` | the same with a dry-run flag (`{sha}` and `{python}` work, `{key}` too); empty: skipped. Use a gate on the server (docs/SAANI.md, "Deploy"), never a bare forced `command=` |
| | `checks` | `[]` | command lists run before the deploy (e.g. disk space); each must exit 0 (`{sha}`, `{python}` and `{key}` work) |
| | `log_ok` | `""` | a regex the deploy's output must match to count as a success (with exit 0) |
| | `key` | `""` | the path of the deploy key, never its content: only passed through as `{key}` (printed as `<key>`) |
| | `key_prompt` | `"auto"` | how `saani deploy` gets the key into the SSH agent when a command uses `{key}` and the agent does not hold it: `auto` (a dialog, else a terminal window, else the one command for you to run), `gui` (the dialog only), `terminal` (the window only), `agent` (print the command and wait). A key already in the agent is never asked for. On Windows the key is loaded without a lifetime (the Windows agent refuses `ssh-add -t`) and removed at the end of the run (docs/SAANI.md, "The key") |
| | `folder` | `""` | the deploy checkout (the folder on production), `{deploy_dir}` in commands and hints. Absolute, `~/...` or relative to the folder holding the `saani.toml` read; empty: `[board] folders.deploy`, else the main checkout |
| | `timeout_minutes` | `30` | the deploy is stopped after this long |
| | `paths` | `[]` | path prefixes a served project deploys; an issue on production whose commits touch none of them, still open, is flagged by the map's hygiene strip ("On main, still open"; empty: nothing is flagged) |
| | `environment` | `"production"` | the environment of the GitHub Deployment `saani deploy` records (a `success` status on the deployed commit) |
| | `ci_deploy_jobs` | `"deploy"` | a regex (case ignored): the jobs of the project's own CI that deploy (check run and Actions job names). Before deploying, `saani deploy` waits while such a job runs or is about to run on the commit, so two deploys never run at once (docs/SAANI.md, Deploy, step 4); the project's other runs are not waited for when the commit's tree was proven green. Empty: every job counts as a deploy job |
| `[sentinel]` | `host` | `""` | the server `saani sentinel <name>` runs a named diagnostic on (docs/SAANI.md, "Sentinel"), e.g. `shop.example.com`; one word: no space, no leading `-`. Empty: the command refuses |
| | `user` | `""` | the ssh user, one word like `host`. Empty: the command refuses |
| | `port` | `22` | the ssh port, 1 to 65535 |
| | `key` | `""` | the PATH of the Sentinel's key, never its content: absolute or `~/...`, with no `%` or `$` (ssh would expand them), and outside the main checkout, the worktrees folder and every worktree (refused otherwise: a key never lives in a repo). No default: empty makes the command refuse with what to set. Before connecting, `saani sentinel` checks that the file exists and that the process that runs ssh (a headless run's too) can open it for reading, else it refuses naming this setting; it opens and closes it, never reads it. One key per project: the server's dispatcher accepts only the known names |
| | `known_hosts` | `""` | optional: a file holding the server's host key (`-o UserKnownHostsFile=`); treated like `key`: absolute or `~/...`, no space, quote, `%` or `$`, and refused inside the main checkout, the worktrees folder or any worktree (a change in a repo could swap the host Saani trusts). Empty: ssh's own known_hosts. Either way an unknown host is refused (`StrictHostKeyChecking=yes`), never accepted, and ssh never writes a server's keys into it (`UpdateHostKeys=no`) |
| | `timeout_seconds` | `60` | the script is stopped after this long (more than 0, at most 300) |
| | `max_output_kb` | `256` | each of stdout and stderr is kept up to this size (1 to 10240); the rest is dropped, with the unfinished last line (a value cut in two would escape the redaction), and the output says so |
| | `scripts` | `{}` | the only names that run: name -> a one-line description, e.g. `{ disk = "disk space and inventory", app-errors = "the last application errors" }`. A name matches `[a-z0-9][a-z0-9_-]{0,39}` and holds none of `secret`, `token`, `credential`, nor is any other name the auto run's guard reads as a secret file (`id_rsa...`, `id_ed25519...`, `npmrc`); otherwise refused. Every `[sentinel]` setting is read from the main checkout's saani.toml, whichever checkout the command runs in |
| | `redact_emails` | `true` | redact email addresses in the output (saani/redact.py) |
| | `redact_ips` | `true` | redact IP addresses in the output |
| | `redact_extra` | `[]` | the project's own regular expressions (customer and order ids, personal names...), checked when `saani.toml` is read (a pattern that does not compile or may backtrack without end is refused). Secrets, paths, host names, phone numbers and random-looking strings are always redacted |
| `[board]` | `folders` | `{}` | `work`, `deploy`, `auto`: the folders the map's prompts name; each is absolute, `~/...` or relative to the folder holding the `saani.toml` read (read by `saani ui`; the section keeps its old name, `board`). Only these three keys: any other is refused, and the old `longrun` is refused with its new name, `auto` |
| | `session_match` | the repo name | Claude Code sessions whose project folder name contains this are listed |
| | `port` | `8771` | the local port of `saani ui` |
| `[release]` | `version_file` | `""` | the file whose version a merged integration -> production pull request may change (a line like `__version__ = "1.2.0"`, `version = "1.2.0"` or `"version": "1.2.0"`). When the pull request changes it, `saani merge` creates the GitHub release `v<version>` on the merge commit, then closes its milestone `v<version>` holding the issues it closed (docs/SAANI.md, Releases). Empty: no release, and no milestone step (`release pr`, `merge`, `release create` and `doctor` say so) |
| | `close_on_release` | `false` | for a project with no `[deploy] command`, where the release is the deploy: when `saani merge` creates a release, it closes the open issues the release carries (named by the pull request with `refs`, or labelled `in-main`) as completed, removes `in-dev` and `in-main`, and comments the version (docs/SAANI.md, Releases). A `refs` issue with work left (Auto Partly, Needs the owner yes, an open sub-issue: what `Closes` / `refs` in the release pull request already tells apart) stays open: no close, no milestone, `in-dev` removed, `in-main` kept (a later release checks it again). Nothing is closed when no release is made, or when `[deploy] command` is set |
| | `milestones_from` | `""` | the release tag (e.g. `"v1.4.4"`) from which `saani doctor` checks that each release has a closed milestone of its name holding exactly the issues it closed: the releases older than it (by version) are left as they are, so a project with older history can start the rule at one release; the open milestone of an older release blocks neither `release pr` nor `merge`. A pre-release (`v1.3.0-rc.1`) needs no milestone and is never checked. Empty: every release. Anything but a tag like `v1.2.3` (or `1.2.3`) is refused |
| `[auto]` | `parallel` | `0` | issues an auto run keeps in flight: `0` = sized from the machine, min(2, cores // 4), at least 1, and 1 when free RAM cannot hold one issue (4 GB; macOS: cores only); `n` from 1 to 10 = fixed, per project (another project's run has its own); more than 10 is refused; above 5 a warning (each slot is a coder, a reviewer and a test run side by side) where the slots are shown |
| | `ci_attempts` | `3` | an auto run: the most `saani ci pr` rounds (read why it is red, fix, land, run it again) before the pull request is left open |
| | `keep_on_quiet_minutes` | `60` | an auto run started with `--keep-on`: the quiet time (nothing running, nothing eligible) after which it ends the normal way (needs the owner's guard rule for `saani auto pick --wait`) |
| | `model` | `""` | the model of an away run's main session: `sonnet`, `opus`, `haiku` or a full id starting `claude-`; `saani auto away --model` overrides it; anything else is refused when `saani.toml` is read; empty or missing: no `--model`, the machine's default (the run's record, `saani auto status` and the report say which) |
| | `effort` | `""` | the effort of an away run's main session: `low`, `medium`, `high`, `xhigh` or `max` (what `claude --effort` takes); `saani auto away --effort` overrides it; anything else is refused when `saani.toml` is read, naming the key; empty or missing: no `--effort`, the machine's default. The watcher carries it; the run's record, `saani auto status` and the report show it |
| | `autocompact` | `""` | the auto-compact window of an away run's main session, as text: `"auto"` or a whole number of tokens, `"100000"` or more (`"400000"`; a bare number is read too); `saani auto away --autocompact` overrides it; anything else is refused when `saani.toml` is read, naming the key; empty or missing: no `--autocompact`, the machine's default. Carried and shown like `effort` |
| | `reference_clones` | `[]` | read-only reference clones, like `["../upstream-lib"]`: an upstream project's local clone whose code an auto run reads at a tag (`git -C <clone> fetch --tags origin`, `log`, `show <tag>:<path>`, `diff <tag> <tag>`, `ls-tree`, Read, Grep, Glob), never a checkout or any change to its files (docs/SAANI.md, The guard). Each is relative to the project's main checkout, and checked when `saani.toml` is read: outside the project and its worktrees folder (neither holds the other); when the folder is there, a git clone (a `.git`) of another repository than the project's own (a worktree of the project is refused), with a `remote.origin.url` (read with `git config --get`), so `fetch --tags origin` never reaches a local folder named `origin`. A clone that has no origin is refused. A folder missing on this machine, or one git cannot read here (a "dubious ownership", no answer within 5 seconds), is no error: `saani auto on` prints a warning with the reason (git's own words) and the run goes without it. The guard also drops one inside the temp folder (the run writes there) |
| | `not_secret` | `[]` | files an auto run's guard must not take for secrets because "secret" or "token" is in their name, like `["tests/**/test_*token*.py"]`: a source or test file named after a token is code. Each is a path pattern inside a checkout (a worktree, the run's folder, a reference clone): `/` between parts, `*` and `?` inside one part, `**` as a whole part for any folders; an absolute path, `..`, `.`, an empty part, a `**` inside a part, `:`, brackets or braces, or a last part made only of `*` and `?` is refused when `saani.toml` is read. A broad pattern (`**/*token*`) switches the rule off for every matching file of a checkout: name files, not kinds. Only that one name rule yields: `.env` and `.env.*`, keys, "credentials" and the other secrets stay refused whatever the list says. The run takes the list as it starts (docs/SAANI.md, The guard) |
| `[ci]` | `where` | `cloud` | where the CI runs: `cloud` (GitHub, the PC as fallback; a public repository skips the minutes budget, a private one keeps it) or `local` (always the PC, the small workflows switched off by `saani ci sync`, no billing call); another value is refused |
| | `workflow` | `ci.yml` | the GitHub Actions workflow `saani ci pr` starts (it must accept `workflow_dispatch`) |
| | `free_minutes` | `2000` | free Actions minutes a month for the whole account |
| | `reserve_minutes` | `50` | kept for the end of the month |
| | `pace_slack` | `0.15` | a heavy job goes to the PC when the share of minutes used is ahead of the share of the month passed by more than this |
| | `status_context` | `saani/ci` | the commit status set on the pull request's head |
| | `jobs` | `{pr-ci = {minutes = 20, heavy = true}}` | each job's measured cost (`minutes`); `heavy`; `what`, a note for the reader; `workflow` for a small automatic workflow `ci sync` switches on and off. A job named `relabel` with a `workflow` is the relabel workflow `saani ci merged` checks for |
| | `relabel` | `[]` | a command that swaps `in_dev` for `in_main` on the issues a merged pull request carries, given its number; empty: `saani ci merged` does the swap itself with `gh` |
| `[hints]` | `hotfix_after_merge` | a generic sentence | the text of a hotfix pull request's "after the merge" step (`[hints]` takes free texts: any other key is accepted and not read; `{root}` and `{deploy_dir}` are expanded in `hotfix_after_merge`) |

## Sentinel, an example
The invented project acme/webshop, its server `shop.example.com`:
```toml
[sentinel]
host = "shop.example.com"
user = "webshop-sentinel"                   # the dedicated user, not the app's account
key = "~/.ssh/webshop-sentinel"            # outside every repo; the setup on the server is the project owner's
known_hosts = "~/.ssh/webshop_known_hosts"
scripts = { disk = "disk space and inventory", app-errors = "the last application errors" }
redact_extra = ["ORD-[0-9]{6}"]           # webshop's order ids
```
`saani sentinel --list` prints the two names; `saani sentinel disk` runs `disk` on the server and prints its output, redacted. The key, the
server's user, the dispatcher and the checklist to tick first: docs/SENTINEL.md.

## Labels
| Key | Default | Meaning |
|---|---|---|
| `in_dev` | `in-dev` | the issue's work is on the integration branch |
| `in_main` | `in-main` | merged into production, not yet deployed and verified |
| `answer` | `help wanted` | waits for the owner's answer |
| `act` | `owner-action` | waits for the owner to do something themselves |
| `idea` | `idea` | a raw idea: off the map, no milestone needed |

On a repo with GitHub issue statuses (`[status]`), the labels stay: `in_dev` and `in_main` say where the work is (the integration branch,
production) next to the status (In review), and the others still mark what the owner must do; docs/SAANI.md, Issue statuses.

## Logs (in `build/` of the main checkout, never committed)
| File | Written by |
|---|---|
| `saani-landings.jsonl` | `saani land` |
| `saani-tests.jsonl` | the test queue |
| `saani-ci.json` | `saani ci` |
| `saani-auto-<id>.jsonl` | an auto run's journal (status comments and landings while the run is on) |
| `saani-auto-<id>.md` | `saani auto report` |
| `saani-auto-<id>.log`, `saani-auto-<id>.pid`, `saani-auto-<id>.watcher` | `saani auto away`: the headless session's output, its process id (while it runs) and the watcher's process id (while it runs) |
| `saani-deploy-<UTC>.log` | `saani deploy` |

The guard's own files (an auto run's registry entries, its `<id>.pending` mark and `refusals.jsonl`) are in `~/.saani/auto/`; the map's project list is
`~/.saani/projects.toml`.

## Allowing an MCP tool in an auto run

Not in `saani.toml`: Claude Code's own `permissions.allow` in the main checkout's `.claude/settings.json` (committed, reviewed) or
`settings.local.json`. One exact rule per tool, added in a session with the owner present:

```json
{"permissions": {"allow": ["mcp__posthog__exec"]}}
```

The guard allows that tool and no other MCP tool; wildcards, server rules and argument patterns are not read. An allowed tool is allowed
whole: see docs/SAANI.md, The guard.
