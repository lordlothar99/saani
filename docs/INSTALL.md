# Installing Saani

## Requirements
- Python 3.11+ (standard library only: nothing to `pip install`)
- git, and the GitHub CLI [`gh`](https://cli.github.com/), logged in
- [Claude Code](https://code.claude.com/), for the plugin and the auto runs
- A GitHub repo with an integration branch (e.g. `dev`) and a production branch (e.g. `main`), and issues that have a
  [Type](https://docs.github.com/en/issues/tracking-your-work-with-issues/configuring-issues/managing-issue-types-in-an-organization)
  (Task, Feature, Bug), or labels mapped to branch prefixes
- Optional: GitHub's issue statuses. Saani moves them (In progress, In review; GitHub sets Done when the merge of the release pull request closes the issue) and
  `auto` takes every ready issue except those in Backlog: Backlog is your "not now", drag a card out of it to let a run take it. Without them, Saani works from its labels

Developed and used on Windows (PowerShell 5.1). The code has guards for macOS and Linux, but they are not tested there yet.

## Install
**1. Get Saani** (in a terminal)
```bash
git clone https://github.com/lordlothar99/saani.git
python -I saani/saani.py --version
```
A short alias for your terminal (Claude Code does not need it: the plugin brings its own `saani`, step 4):
```bash
alias saani='python -I ~/saani/saani.py'                                 # bash / zsh
```
```powershell
function saani { python -I "$HOME\saani\saani.py" @args }               # PowerShell: add to $PROFILE
```

**2. Configure your project.** Copy [examples/saani.toml](../examples/saani.toml) to your project's root, set `repo`, the branches and the
test commands (and `[release] version_file` for releases at merge), and commit it. [CONFIG.md](CONFIG.md) documents every
setting. Unknown keys are refused, so a typo is never silently ignored.

**3. Optional: enforce commit trailers.** Copy [.githooks/commit-msg](../.githooks/commit-msg) into your project's `.githooks/` and set the
environment variable `SAANI_HOME` to your clone's folder (git runs the hook outside Claude Code). `saani start` turns the hook on in each
worktree.

**4. Install the Claude Code plugin** (in a terminal; or inside Claude Code, the same lines with `/plugin` instead of `claude plugin`)
```bash
claude plugin marketplace add lordlothar99/saani
claude plugin install saani@saani
```
Restart Claude Code, then type `/saani:` at its prompt: the slash commands are listed. The plugin is the whole Saani repo, and its
`bin/saani` is on the PATH of Claude's shell, so Claude runs the same version of `saani` as the skills it reads. To update it later:
`claude plugin marketplace update saani`, then `claude plugin update saani@saani` (and `/reload-plugins` in an open session).

**5. Fewer approvals.** In your project's committed `.claude/settings.json`, allow the `saani` command and put the worktrees folder in
the session's working directories (a relative path is read from the project's folder, so the same line works on every machine):
```json
{"permissions": {"allow": ["Bash(saani *)", "Bash(git -C *)"],
                 "ask": ["Bash(git -C * push*)", "Bash(git -C * reset*)", "Bash(git -C * clean*)"],
                 "additionalDirectories": ["../webshop-wt"]}}
```
`Bash(git -C *)` lets the agents commit in a worktree without asking; it would also let `git -C . push --force` through, so keep the
three `ask` rules beside it. Open Claude Code in the project's main folder (never inside a worktree) and accept its trust dialog once:
the committed settings apply only then, and an away run's headless session needs them too (`saani auto away` warns when the folder is
not trusted yet). `saani status` warns, with the exact line, when the worktrees folder is not covered. Saani's agents never `cd`: they
name the worktree (`git -C`, `saani test --worktree`, `saani land --worktree`).

**6. Your issues.** Saani reads a small contract from an issue (docs/SAANI.md, "The issue contract": fit for an auto run, blocked by,
needs the owner, size, parent, deploy, the paths named between backticks, the result, the acceptance criteria), and a project writes its issues in its own templates
(`.github/ISSUE_TEMPLATE/`). Copy Saani's [feature](../.github/ISSUE_TEMPLATE/feature.md), [task](../.github/ISSUE_TEMPLATE/task.md) and
[bug](../.github/ISSUE_TEMPLATE/bug.md) templates as a start, or keep your own and give them the contract's facts. What is missing
only costs a feature (no Size: the run's default models; no Blocked by row: only GitHub's own blockers are read), never a refusal; `saani doctor` warns about an issue in Todo (and in
Backlog when the repo has no statuses) whose Auto row is missing or cannot be read.

Next: [USAGE.md](USAGE.md), the auto run and the commands.
