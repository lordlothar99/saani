# The map: data contract

The map (`saani/map.html`) reads one JSON object. Served by `saani ui` at `/map`, it reads `/api/state` every 5 s. Published as an
artifact, `/api/state` does not answer and it reads `mock-state.json` beside it (`saani/samples/map-sample.json`, a synthetic sample of an
invented project, also served locally at `/mock-state.json`).

## Two shapes, one page
| Shape | Who gives it | How the page reads it |
|---|---|---|
| `board` (columns) | today's `/api/state` | `normalize()` gives each card the step of the `place` the server's resolver gave it (saani/profile.py, #123), with no rule of its own: `backlog`, `todo`, `you`, `works` -> `building` (in the board's `building` column) or `started` (a session on it, no worktree yet), `proving` -> `testing`, `yard` -> `tested`, `depot` -> `dev`, `tower` -> `pr`, `pad` -> `deploy`, `outpost` -> `checks`, `citadel` -> `done` |
| `cards` (flat, with `step`) | the sample; `/api/state` once the lifecycle data model lands | read as is |

**Renamed (#83):** the steps `inbox` and `backlog` are now `backlog` (the Wayfarers' Tents) and `todo` (the Granary), after GitHub's statuses. A sample or a Design `mock-state.json` written before must rename them: the old `backlog` to `todo` first, then the old `inbox` to `backlog`.

## `project`
| Field | Meaning |
|---|---|
| `name`, `repo` | the repository's name and `owner/name` (issue links) |
| `integration`, `production` | the branch names the prompts use |
| `folders` | `work`, `deploy`, `auto`: the folder each prompt says to paste it in |
| `labels` | the label names (`answer`, `act`, `in_dev`, `in_main`, `idea`) |

## `saani`

`{label, kind}`: which Saani serves the map, shown on the last line of the signs. `kind` is `tag` (its code sits on a release tag,
`label` = the tag), `commit` (between releases, `label` = the short commit) or `version` (an installed copy that is not a git checkout,
`label` = `v` + the package version). Absent in the sample: the page says so.

## `cards[]`
| Field | Type | Meaning |
|---|---|---|
| `number`, `title`, `state`, `labels`, `milestone` | as GitHub | the issue |
| `status` | `{name, category}` or `null` | the issue's GitHub status (`In review`, `started`...), read from the REST API with the Type; `null`: none, or the repo has no statuses |
| `type` | `Bug`, `Task`, `Feature`... or `null` | the issue Type GitHub holds (read from the REST API: `gh issue list --json` has none); `null`: none set, the page falls back on the branch prefix and the labels |
| `step` | string | `backlog` (the Wayfarers' Tents: status Backlog or none), `todo` (the Granary: status Todo), `you`, `started`, `building`, `testing`, `landing`, `tested` (the Loading Yard: committed, landing tests green, not landed), `dev`, `pr`, `deploy` (a closed issue still labelled in-main sits here only when the project has a `[deploy] command`; without one it is `done`), `checks` (the Far Outpost: an open issue titled "Live checks ..." with a milestone whose release is merged, that is every other issue of the milestone closed or labelled in-main and, with a `[deploy] command`, none still To deploy; the board's column `checks`), `done` |
| `place`, `confidence`, `agree`, `contradict` | place id, `sure` \| `probable`, signal ids | `/api/state` only: the issue's place from the one resolver (`backlog`, `todo`, `you`, `works`, `proving`, `yard`, `depot`, `tower`, `pad`, `outpost`, `citadel`; never `archive`, the release record, #147), `sure` when every signal read agrees with the place's profile, and the signals (`state`, `worktree`, `checks`, `need`, `status`, `git`, `labels`, `pr`, `milestone`) that agree and that contradict |
| `queue` | `backlog` \| `todo` or absent | `/api/state` only, on a Ready card: where it waits, decided by the server from the GitHub status (`todo` for Todo, In progress and In review; `backlog` for Backlog, none, Done, Not planned, Duplicate), and without statuses from the milestone (a milestone is `todo`); absent (the sample, an older server): `todo` |
| `need` | `answer` \| `act` \| null | waits for the owner: the glowing ring |
| `auto` | `{fit, why, source}` or absent | `fit` is `yes`, `partly` or `no`, `source` is `table`: read from the issue's At a glance table (`saani/glance.py`); absent: the page estimates it from the labels and says so |
| `worktree`, `agents`, `runs`, `prompt` | as `/api/state` | the panel's "Now" grid and the default prompt |
| `detail` | `{summary, criteria[{done, text}], history[{when, kind, text}], url}` or absent | the panel's Context, Acceptance criteria and History: not in `/api/state`, served on demand at `/api/issue?n=<number>` when a panel opens |
| `blocked`, `blocked_by` | bool, issue numbers | GitHub's own blockers (issue dependencies) or the Blocked by row of the At a glance table name an open issue that is not on dev yet, or the row's date has not come; also blocked when GitHub names an open blocker in another repository (`blocked_other`: `owner/name#n` list) or its blockers could not be read (`blocked_unreadable`: true); both keys only when set |
| `anchor` | bool | a tracking issue (an `(epic)`, the live checks): drawn as a tall pillar |
| `staged` | bool | sample only: moved by hand to show a zone |

## The rest
| Field | Meaning |
|---|---|
| `profile` | the profile table (saani/profile.py `describe()`), the words of the "?" tooltips and of the "Places and their rules" popup: `places[]` (`id`, `name`, `stage`, `rows` [signal title, what the place expects], `note`, `next`, `trust` [signal titles, most trusted first]; The Archive, the release record, has `record: true`, no `rows`, no `trust`), `signals[]` (`id`, `title`, `from`), `statuses` (the repo has GitHub statuses: else no status row), `wins[]` (how the place is found, in plain words). In the sample: the invented project's defaults. Absent (an older server): each place says its rules come from Saani |
| `statuses` | `/api/state` only: `{on, error}`. `on`: the repo has GitHub statuses and Saani uses them, the pick's own answer (`status.available`), not whether a listed issue carries one: with `on` true, an issue with no status is in Backlog, whatever its milestone; false: the milestone decides. `error`: null, or why the statuses could not be read (then `on` falls back to whether a listed issue carries a status, and the map still serves). The server keeps the answer 5 minutes and a failure 1 minute (the Refresh button clears both). The map shows a "Statuses not read" strip (the same strips as the profile and hygiene ones) when `error` is set, the kanban page a note in its header line. Absent (the sample, an older server): nothing shown |
| `pr` | the open integration -> production pull request: `number`, `url`, `ci.state` (`green`, `red`, `running`, `stale`, `none`: the Watchtower's beacon), `inside` (issue numbers) |
| `roster[]` | every subagent kind: `name`, `kind` (`defined`, `planned`, `built-in`), `model`, `what`, `file`, `runs`, `running[{description, issue?}]` (a plugin's agent, `saani:coder`, is the row of its role, `coder`: its runs count there; the page draws every worker with the look of its role) |
| `milestones[]` | the milestone strip: `title`, `open`, `closed`, `checks` (the number of its open "Live checks ..." issue, or null), `ready` (everything closed, something done) |
| `hygiene[]` | the tidy-up strip, only the kinds that are not empty: `{kind, issues[]}`; `kind` is `no_milestone` (open, not an idea) or `open_on_main` (open, `in-main`, nothing of it to deploy: the release did not close it, #147). The profile's contradictions are `problems[]` now |
| `releases[]` | The Archive, the release record (#147): the project's GitHub releases, newest first (the last 20, no drafts): `tag`, `name`, `date` (`YYYY-MM-DD`), `url` (the release's page), `milestone` (the title of its milestone, or null: then no issues), `types[]` (`{type, issues[]}`: the issues of the milestone closed as completed, by Type: Feature, Bug, Task, then the others, then `No type`), `not_planned[]` (closed as not planned or as a duplicate), `open[]` (still open: partly done); each issue `{number, title, url}`. The map's Archive count is its length and its popup lists them; `[]`: none, or GitHub could not be read. The kanban's Done column carries it as the `released` section (`kanban.columns[].sections[].releases`) |
| `problems[]` | `/api/state` only: the issues whose profile is incorrect, as `saani doctor --json` lists them, by number: `{number, title, state, place, name, stage, confidence, problems[]}`; `place` is null (`name` "off the map") for an `idea` that carries a stage label. The map's strip names them |
| `signals` (a card's) | the value of each signal the resolver read for the card (`{state, worktree, checks, need, status, git, labels, pr, deploy, milestone, idea}`); `saani doctor --fix` settles from it. The map and the kanban do not draw it |
| `problems` (a card's) | `/api/state` only: the contradictions of the card's profile in plain words (`["closed, yet labelled in-dev"]`), `[]` when the profile is correct. The map draws a warning triangle on the block and lists them in the popup; the kanban's card lists them under an "incorrect profile" badge |
| `crew[]` | the Claude Code sessions: `session`, `name` (folder name only), `branch`, `model`, `state`, `age_min`, `issue` |
| `sample` | sample only: `taken`, `note`, `staged` |
