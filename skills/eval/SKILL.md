---
name: eval
description: Replay landed issues of the Saani project with a candidate coder model and compare hidden tests, acceptance criteria, cost and time with the original landing (pick a set, run it within a budget, report, clean). Use when the owner types /saani:eval.
argument-hint: "pick --count N [--since DATE] | run --set FILE --coder-model M [--effort E] --budget USD | report --id ID | clean [--id ID]"
disable-model-invocation: true
---

# /saani:eval: replay landed issues with a candidate model

**Arguments:** `$ARGUMENTS`.

1. `pick`: run `saani eval pick $ARGUMENTS` and show the set it wrote (the issues, their original cost and review rounds, where each
   brief comes from) and the file's path.
2. `run` spends tokens (a coder and a reviewer per issue, within `--budget`): run it only when the owner typed it with a budget, never on
   your own. Run `saani eval run $ARGUMENTS` in the background (it takes hours), then show the report: per issue and in total, hidden
   tests, criteria, cost, time and lines beside the original's, and where the run stopped.
3. `report`: run `saani eval report $ARGUMENTS` and show it.
4. `clean`: run `saani eval clean --dry-run` with the same `--id`, show what would go, ask the owner, then run `saani eval clean $ARGUMENTS`.

An eval never pushes, lands, comments or labels. An auto run is refused it (the guard does not know the command).

## Running saani
Run `saani` with the Bash tool: the plugin's `bin/` puts it on that shell's PATH. If it is not found, run
`python -I "${CLAUDE_PLUGIN_ROOT}/saani.py"` instead. Run it from the project's folder (where saani.toml is). A command that fails: show its
message as it is, say what it means, never work around it.
