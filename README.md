# <img src="saani/favicon.svg" alt="" width="32" height="32"> Saani

**Hand Claude Code your GitHub backlog, go to bed, and find one green pull request and a report in the morning.**

*Saani* (from Arabic ṣāniʿ, صانع: the maker, the craftsman) is an Agentic Software Factory: a command-line tool and a Claude Code
plugin that takes your GitHub issues from idea to production, several at a time, while you do something else.

![The Saani map (synthetic sample data): a desert seen from above, with a settlement for each step of an issue's life along a road from start to end; each issue is a small vehicle parked at its step, the release pull request a harvester in the middle, each running subagent a figure on its issue, and in the corners the Status panel (agents working, the release pull request's CI) and the zoom controls with the "?" that opens the signs](docs/images/map.png)

<p align="center">
  <b>~30 h</b> of work a week without you &nbsp;·&nbsp;
  <b>25 min</b> from started to landed &nbsp;·&nbsp;
  <b>0</b> merge conflicts in 200 landings &nbsp;·&nbsp;
  <b>43%</b> lower cost per issue
</p>

## Without Saani vs with Saani
One Claude Code session is fast. Several at once, or one left alone for hours, run into the same problems:

| Without Saani | With Saani |
|---|---|
| 🪑 You stay at the keyboard, or start each unattended session yourself | 🌙 `/saani:auto away` asks its questions, then works through the open issues in the background: about 30 hours of work a week without you, and an issue goes from started to landed in 25 minutes (median), several at a time |
| 💸 Claude Code does everything itself, usually on Opus, the priciest model | 🧑‍🔧 Coder and reviewer subagents do the work on the model that fits it: **43% lower cost per issue** |
| 💥 Two sessions edit the same checkout and overwrite each other | 🌳 `saani start 42` gives each issue its own worktree and branch: no merge conflict in 200 landings |
| 🚧 Agents merge into `dev` at the same time and break it | 🔒 `saani land` takes a lock, merges, runs the landing tests, pushes, then lets the next one in: stopped landings fell from 23% to 13% |
| 🔁 Work comes back days later to be fixed | 🔍 A reviewer subagent reads every diff before it lands: issues reworked after two days or more fell from 14% to 8% |
| 🐌 Parallel test runs slow each other down and time out | 🚦 `saani test` puts every run in one queue, and each job gets the whole machine |
| 🤐 A question waits in a chat you closed, or the run skips the issue silently | 🙋 The run asks on the issue and labels it; its report lists what waits for you, and why |
| ❓ You can't tell why a commit was made or how to undo it | 📝 Every commit carries `Why:` and `Undo:` trailers, checked by a hook |
| ⏳ GitHub Actions minutes run out mid-month | ☁️ `saani ci` runs on GitHub while the free minutes last, and on your PC after that |
| 🌫️ You don't know where things stand | 🗺️ `saani ui` shows every issue, worktree, test job and agent on a local map |

<sub>Measured on the author's two projects in November 2026 (the week with Saani against the weeks before, with the same machinery at
earlier stages), from `saani kpis`, the run reports and Claude Code's transcripts; the cost figure is from the author's own tracking,
against Claude Code doing everything on Opus.</sub>

## How it works
You talk to one Claude Code session. Saani gives it the commands, the subagents and a guard, so it can work alone safely.

1. **You start a run**: `/saani:auto away`. Claude asks its questions first, then works in a background session.
2. **Each issue gets its own worktree**, a coder subagent writes the change, a reviewer subagent reads the diff.
3. **`saani land` puts it on `dev`**, one at a time: lock, merge, tests, push. The next issue starts at once.
4. **A guard keeps the run in its lane**: no push outside `saani land`, no merge, no secrets, nothing outside its worktrees.
5. **You get one pull request and a report**: what landed, what waits for you and why, what it cost. One command merges, releases and deploys.

```mermaid
flowchart LR
    you(["You"]) <--> arch["Claude Code<br/>(the main session)"]
    arch --> w1["coder · worktree #12"] & w2["coder · worktree #15"]
    w1 & w2 -->|saani test| q[["test queue<br/>one job at a time"]]
    arch -->|saani land| lock{{"landing lock"}}
    lock -->|fast-forward| dev[("dev")]
    dev -->|one pull request, then /saani:merge| main[("main")]
```

![The map after an auto run (Saani's own board): the release pull request #155 in the middle with its tooltip "CI passed, 9 issues on board", and the Status panel reading "#155, green". One command is left for you: /saani:merge 155 --deploy](docs/images/release-pr.jpg)

## Get started
You need Python 3.11+, git, the GitHub CLI `gh` (logged in) and Claude Code.

```bash
git clone https://github.com/lordlothar99/saani.git      # 1. get Saani
claude plugin marketplace add lordlothar99/saani          # 2. add the Claude Code plugin
claude plugin install saani@saani
```
3. Copy [examples/saani.toml](examples/saani.toml) to your project's root, set your repo, branches and test commands, and commit it.
4. Open Claude Code in your project and type `/saani:auto away`.

The full setup (commit trailers, fewer approvals, every requirement): [docs/INSTALL.md](docs/INSTALL.md).

## Learn more
| | |
|---|---|
| [Using Saani](docs/USAGE.md) | the auto run step by step, the map, every command at the keyboard |
| [Configuration](docs/CONFIG.md) | every setting of `saani.toml` |
| [The plugin](docs/PLUGIN.md) | the slash commands, the worker subagents and their models, the guard hook |
| [The design](docs/SAANI.md) | principles, landing rules, test tiers, CI placement, the guard, KPIs |

## Status
On `dev` after v1.10.0 (`saani --version` prints the release). Saani is developed with itself: this repo has its own [saani.toml](saani.toml), every
change goes through `saani start` and `saani land`, and its releases are made by `saani merge`. The roadmap is in the issues.
Developed and used on Windows; macOS and Linux are not tested yet.

## Contributing
Issues and pull requests are welcome. Run the tests with `python -m pytest -q`. Standard library only. Commits carry `refs #n`, `Why:` and
`Undo:`. Saani is generic, so code, docs and samples never name a real project (samples use the invented `acme/webshop`).

## License
Copyright (C) 2026 lordlothar99. Saani is open source under the [GNU Affero General Public License v3.0 only](LICENSE) (AGPL-3.0-only).

- You can use Saani for any purpose, at work included, and study, change and share it.
- If you distribute Saani or a modified version, **or run a modified version as a network service**, you must offer its complete source
  code under the same license.
- The license covers the code, not the name: don't call a fork or a product "Saani" or present it as the official one.
- To use Saani under other terms (for example in a closed-source product), contact the author through GitHub.
