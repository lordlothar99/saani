"""saani/kpis.py: issues landed per day from `refs #n`, the landings and their conflicts by file, the test queue's waits and runs,
and a baseline window."""
import datetime
import pathlib

import pytest

from saani import kpis as fk



D = datetime.date
SINCE, UNTIL = D(2026, 11, 21), D(2026, 11, 22)


def test_a_commit_names_its_issues_with_refs_in_any_list_form():
    assert fk.issues_in("Test queue: one job at a time (refs #18, #15)") == [18, 15]
    assert fk.issues_in("Docs review (refs #530, #538 and #471)") == [530, 538, 471]
    assert fk.issues_in("Fix\n\nrefs #12\nWhy: x\nUndo: y") == [12]
    assert fk.issues_in("Mentions #99 without refs") == []


def test_issues_in_reads_the_closing_keywords_as_well_as_refs():
    """A commit that only says `Closes #n` names its issue: release pr, the KPIs and the deploy read it (#182)."""
    assert fk.issues_in("Docs\n\nCloses #15") == [15]
    assert fk.issues_in("Fixes: #3, #4 and #5") == [3, 4, 5]
    assert fk.issues_in("resolved #7; closed #8; fixed #9; refs #10") == [7, 8, 9, 10]
    assert fk.issues_in("closes the door on #99, a fix for #98") == []


def test_issues_landed_per_day_counts_each_issue_once_a_day_and_skips_generated_commits():
    commits = [{"date": "2026-11-21", "subject": "A (refs #1)", "body": ""},
               {"date": "2026-11-21", "subject": "B (refs #1, #2)", "body": ""},
               {"date": "2026-11-22", "subject": "C (refs #1)", "body": ""},
               {"date": "2026-11-22", "subject": "Generated files rebuilt at landing (refs #3)", "body": ""},
               {"date": "2026-11-20", "subject": "Before (refs #4)", "body": ""}]
    k = fk.commit_kpis(commits, SINCE, UNTIL)
    assert k["commits"] == 3 and k["issues"] == 2 and k["days"] == 2
    assert k["per_day"] == {"2026-11-21": 2, "2026-11-22": 1}
    assert k["issues_per_day"] == 1.5


def test_a_window_still_running_counts_only_the_days_elapsed():
    commits = [{"date": "2026-11-21", "subject": "A (refs #1, #2)", "body": ""}]
    k = fk.commit_kpis(commits, SINCE, D(2026, 12, 4), today=D(2026, 11, 22))
    assert k["days"] == 2 and k["issues_per_day"] == 1.0
    assert fk.commit_kpis(commits, SINCE, UNTIL, today=D(2026, 12, 31))["days"] == 2      # a past window keeps its length


def test_landings_give_conflicts_per_landing_and_by_file_inside_the_window_only():
    rows = [{"time": "2026-11-21T10:00:00", "result": "landed", "conflicts": ["docs/RUNBOOK.md"], "seconds": 300},
            {"time": "2026-11-21T12:00:00", "result": "landed", "conflicts": [], "auto_resolved": ["docs/SPEC.md"], "seconds": 500},
            {"time": "2026-11-22T09:00:00", "result": "landed", "conflicts": ["docs/RUNBOOK.md", "ui/app/index.html"], "seconds": 400},
            {"time": "2026-11-22T09:30:00", "result": "stopped", "conflicts": ["docs/SAANI.md"]},
            {"time": "2026-11-23T09:00:00", "result": "landed", "conflicts": ["x"], "seconds": 1}]
    k = fk.landing_kpis(rows, SINCE, UNTIL)
    assert (k["landed"], k["stopped"], k["with_conflicts"]) == (3, 1, 2)
    assert k["conflicts_per_landing"] == 1.0
    assert k["by_file"] == {"docs/RUNBOOK.md": 2, "ui/app/index.html": 1}     # a stopped landing's conflicts are not counted
    assert k["auto_resolved"] == 1 and k["median_seconds"] == 400


def test_no_landing_and_no_test_job_give_zeros_not_an_error():
    assert fk.landing_kpis([], SINCE, UNTIL) == {"landed": 0, "stopped": 0, "flaky": 0, "flaky_tests": {}, "with_conflicts": 0,
                                                 "conflicts_per_landing": 0.0, "by_file": {}, "auto_resolved": 0, "median_seconds": None}
    assert fk.test_kpis([], SINCE, UNTIL) == {}


def test_flaky_tests_of_the_landings_in_the_window_are_counted_and_shown():
    flaky = {"test": "tests/test_cart.py::test_total", "stage": "landing tests", "error": "AssertionError: timeout"}
    rows = [{"time": "2026-11-21T10:00:00", "result": "landed", "seconds": 300, "flaky": [flaky]},
            {"time": "2026-11-22T10:00:00", "result": "landed", "seconds": 300, "flaky": [flaky, {**flaky, "test": "tests/test_b.py::test_b"}]},
            {"time": "2026-11-22T11:00:00", "result": "landed", "seconds": 300},
            {"time": "2026-11-23T10:00:00", "result": "landed", "seconds": 300, "flaky": [flaky]}]      # outside the window
    k = fk.landing_kpis(rows, SINCE, UNTIL)
    assert k["flaky"] == 3 and k["flaky_tests"] == {"tests/test_cart.py::test_total": 2, "tests/test_b.py::test_b": 1}
    shown = fk.text(fk.report([], rows, [], SINCE, UNTIL))
    assert "flaky tests (failed, then passed alone at landing): 3 (tests/test_cart.py::test_total 2, tests/test_b.py::test_b 1)" in shown
    assert "flaky tests (failed, then passed alone at landing): 0" in fk.text(fk.report([], [], [], SINCE, UNTIL))


def test_test_jobs_give_per_kind_medians_and_failures():
    """An old log row of kind tier1 counts as landing (#48)."""
    rows = [{"time": "2026-11-21T10:00:00", "kind": "tier1", "wait": 0, "run": 240, "code": 0},
            {"time": "2026-11-21T11:00:00", "kind": "landing", "wait": 60, "run": 300, "code": 1},
            {"time": "2026-11-22T11:00:00", "kind": "tier1", "wait": 30, "run": 200, "code": 0},
            {"time": "2026-11-22T12:00:00", "kind": "full", "wait": 10, "run": 900, "code": 0},
            {"time": "bad", "kind": "full", "wait": 0, "run": 0, "code": 0}]
    k = fk.test_kpis(rows, SINCE, UNTIL)
    assert "tier1" not in k and k["landing"] == {"jobs": 3, "failed": 1, "median_wait": 30, "median_run": 240}
    assert k["full"] == {"jobs": 1, "failed": 0, "median_wait": 10, "median_run": 900}


def test_the_baseline_is_the_window_of_the_same_length_just_before():
    assert fk.baseline_window(D(2026, 11, 21), D(2026, 12, 4)) == (D(2026, 11, 7), D(2026, 11, 20))
    assert fk.baseline_window(SINCE, SINCE) == (D(2026, 11, 20), D(2026, 11, 20))


def test_the_report_says_what_it_cannot_measure_and_adds_a_git_baseline():
    r = fk.report([], [], [], SINCE, UNTIL, baseline=True)
    assert set(r["not_measured"]) == {"owner_waiting_time", "owner_interventions"}
    assert r["baseline"]["window"] == {"since": "2026-11-19", "until": "2026-11-20"} and "git" in r["baseline"]
