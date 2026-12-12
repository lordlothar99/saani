"""The runner: how Saani starts a headless agent session. One function builds the command line of each runner; today there is one,
Claude Code's `claude -p` (`claude_argv`). An away run (saani/auto.py, `away_command`) and an eval (saani/eval.py) both start their
session through it, so another runner (another model endpoint, another agent) is one more function here and nothing else changes.

`run` starts such a command in a folder with a brief on its standard input, its output in a file, and stops its process tree at a time
limit. Standard library only.
"""
import subprocess

PERMISSIONS = ["--permission-mode", "auto", "--permission-prompts", "none"]   # every prompt is a refusal the session reads; the classifier decides


def claude_argv(prompt, claude="claude", model="", effort="", autocompact="", extra=()):
    """The argv of a headless Claude Code session: `claude -p <prompt>`, then `--model`, `--effort` and `--autocompact` when given, then
    `extra` (an eval's isolation options; an away run passes none), then the permission options. An empty value is no option at all
    (the machine's default)."""
    return ([claude, "-p", prompt] + (["--model", model] if model else []) + (["--effort", effort] if effort else [])
            + (["--autocompact", autocompact] if autocompact else []) + list(extra) + PERMISSIONS)


def run(argv, cwd, env, brief, out_path, timeout_seconds, popen=subprocess.Popen):
    """Runs `argv` in `cwd` with `env`, `brief` (text) on its standard input, its output (stdout and stderr) written to `out_path`.
    Returns (exit code, timed out). Past `timeout_seconds` its process tree is stopped (saani/auto.py `kill_tree`) and the code is
    whatever the stop left (None when it could not be read)."""
    from . import auto                     # the process-tree stop lives there (away's `off` uses it too)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as out:
        proc = popen(argv, cwd=str(cwd), env=env, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT)
        try:
            proc.communicate(input=(brief or "").encode("utf-8"), timeout=timeout_seconds)
            return proc.returncode, False
        except subprocess.TimeoutExpired:
            below = auto.descendants(proc.pid)
            auto.kill_tree(proc.pid, force=True, below=below)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
            return proc.returncode, True
