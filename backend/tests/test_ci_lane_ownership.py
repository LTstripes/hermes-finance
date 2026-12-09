"""Fail-closed checks for exclusive backend CI lane ownership."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from _pytest.mark.expression import Expression
from _test_taxonomy import (
    CI_CORE_SHARD_MARKERS,
    CI_INTEGRATIONS_SHARD_MARKERS,
    CI_LANE_MARKERS,
    CI_PERSISTENCE_SHARD_MARKERS,
    TESTS_ROOT,
    ci_core_shard_for_test_node,
    ci_integrations_shard_for_test_node,
    ci_lane_for_test_path,
    ci_persistence_shard_for_test_path,
    iter_backend_test_files,
    semantic_markers_for,
)

BACKEND_ROOT = TESTS_ROOT.parent
WORKFLOW_PATH = BACKEND_ROOT.parent / ".github" / "workflows" / "ci.yml"
_MATRIX_ENTRY = re.compile(
    r"- lane: (?P<lane>[A-Za-z0-9-]+)\n"
    r"\s+marker: (?P<marker>\"[^\"]+\"|[A-Za-z0-9_]+)\n"
    r"\s+timeout_minutes: (?P<timeout>\d+)\n"
)
_COLLECTOR = """
import os
import sys

import pytest


class Collector:
    def pytest_collection_finish(self, session):
        rows = []
        for item in session.items:
            names = ",".join(sorted({mark.name for mark in item.iter_markers()}))
            rows.append(f"{item.nodeid}\\t{names}")
        with open(os.environ["HERMES_COLLECT_OUT"], "w", encoding="utf-8") as handle:
            handle.write("\\n".join(rows))
            if rows:
                handle.write("\\n")


if __name__ == "__main__":
    raise SystemExit(pytest.main(sys.argv[1:], plugins=[Collector()]))
"""


def test_every_backend_test_file_has_one_ci_lane() -> None:
    unclassified = []
    invalid = []
    for test_path in iter_backend_test_files():
        lane = ci_lane_for_test_path(test_path)
        if lane is None:
            unclassified.append(test_path.relative_to(test_path.parents[1]).as_posix())
        elif lane not in CI_LANE_MARKERS:
            invalid.append(f"{test_path.name}: {lane}")

    assert not unclassified, "Unclassified backend test files: " + ", ".join(unclassified)
    assert not invalid, "Invalid backend CI lane markers: " + ", ".join(invalid)


def test_benchmark_files_are_isolated_from_normal_ci_lanes() -> None:
    benchmark_files = (
        test_path
        for test_path in iter_backend_test_files()
        if "benchmark" in semantic_markers_for(test_path)
    )

    assert all(ci_lane_for_test_path(test_path) == "ci_benchmark" for test_path in benchmark_files)


def test_core_sharding_keeps_parameterized_variants_together() -> None:
    path = TESTS_ROOT / "test_accounts.py"
    base_node = "tests/test_accounts.py::test_example"
    shard = ci_core_shard_for_test_node(path, base_node)
    assert shard in CI_CORE_SHARD_MARKERS
    assert ci_core_shard_for_test_node(path, f"{base_node}[first]") == shard
    assert ci_core_shard_for_test_node(path, f"{base_node}[second]") == shard
    assert ci_core_shard_for_test_node(path, "") is None
    assert ci_core_shard_for_test_node(TESTS_ROOT / "test_migrations.py", "tests/x") is None


def test_persistence_shards_isolate_migrations() -> None:
    persistence_files = [
        test_path
        for test_path in iter_backend_test_files()
        if ci_lane_for_test_path(test_path) == "ci_persistence"
    ]
    shards = {ci_persistence_shard_for_test_path(test_path) for test_path in persistence_files}
    assert shards == set(CI_PERSISTENCE_SHARD_MARKERS)
    assert ci_persistence_shard_for_test_path(TESTS_ROOT / "test_migrations.py") == (
        "ci_persistence_1"
    )
    for test_path in iter_backend_test_files():
        if ci_lane_for_test_path(test_path) != "ci_persistence":
            assert ci_persistence_shard_for_test_path(test_path) is None


def test_integrations_sharding_keeps_parameterized_variants_together() -> None:
    path = TESTS_ROOT / "test_statement_import_mybroker_endpoints.py"
    base_node = "tests/test_statement_import_mybroker_endpoints.py::test_example"
    shard = ci_integrations_shard_for_test_node(path, base_node)
    assert shard in CI_INTEGRATIONS_SHARD_MARKERS
    assert ci_integrations_shard_for_test_node(path, f"{base_node}[first]") == shard
    assert ci_integrations_shard_for_test_node(path, f"{base_node}[second]") == shard
    assert ci_integrations_shard_for_test_node(path, "") is None
    assert ci_integrations_shard_for_test_node(TESTS_ROOT / "test_accounts.py", "tests/x") is None


def test_shard_markers_are_not_parent_lanes() -> None:
    assert set(CI_CORE_SHARD_MARKERS).isdisjoint(CI_LANE_MARKERS)
    assert set(CI_PERSISTENCE_SHARD_MARKERS).isdisjoint(CI_LANE_MARKERS)
    assert set(CI_INTEGRATIONS_SHARD_MARKERS).isdisjoint(CI_LANE_MARKERS)


def _workflow_entries() -> list[tuple[str, str, int]]:
    workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
    return [
        (match.group("lane"), match.group("marker").strip('"'), int(match.group("timeout")))
        for match in _MATRIX_ENTRY.finditer(workflow)
    ]


def test_backend_matrix_keeps_simplified_11_shards() -> None:
    workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
    entries = dict((lane, (marker, timeout)) for lane, marker, timeout in _workflow_entries())

    assert list(entries) == [
        "core-1",
        "core-2",
        "core-3",
        "persistence-1",
        "persistence-2",
        "integrations-1",
        "integrations-2",
        "integrations-3",
        "integrations-4",
        "runtime-release",
        "benchmark",
    ]
    assert len(entries) == len(_workflow_entries())
    for index, shard in enumerate(CI_CORE_SHARD_MARKERS, start=1):
        assert entries[f"core-{index}"] == (f"ci_core and {shard}", 20)
    for index, shard in enumerate(CI_PERSISTENCE_SHARD_MARKERS, start=1):
        assert entries[f"persistence-{index}"] == (f"ci_persistence and {shard}", 15)
    for index, shard in enumerate(CI_INTEGRATIONS_SHARD_MARKERS, start=1):
        assert entries[f"integrations-{index}"] == (f"ci_integrations and {shard}", 20)
    assert entries["runtime-release"] == ("ci_runtime_release", 15)
    assert entries["benchmark"] == ("ci_benchmark", 10)
    assert "timeout-minutes: ${{ matrix.timeout_minutes }}" in workflow
    assert (
        'uv run --locked python -I -m pytest -q --durations=40 -m "${{ matrix.marker }}"'
        in workflow
    )
    assert "needs: docs-only-classify" in workflow
    assert "docs-only-classify.outputs.mode != 'docs-only'" in workflow


def test_pr_safety_job_ownership_and_docs_full_override() -> None:
    # Link lane ownership to behavioral checks of the actual workflow gates.
    # A scripts/PowerShell change must reach release safety without an opt-in label.
    completed = subprocess.run(
        [
            sys.executable,
            "-B",
            str(BACKEND_ROOT.parent / "scripts/tests/test-ci-paths.py"),
            "WorkflowTests.test_safety_paths_reach_windows_jobs_without_labels",
            "WorkflowTests.test_windows_jobs_follow_classifier_outputs_and_fail_closed",
            "WorkflowTests.test_full_label_bypasses_docs_area_and_visual_filters",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _matches(expression: str, names: frozenset[str]) -> bool:
    return Expression.compile(expression).evaluate(lambda name, **_kwargs: name in names)


def _collected_nodes() -> list[tuple[str, frozenset[str]]]:
    with tempfile.TemporaryDirectory() as directory:
        script = Path(directory) / "collect_markers.py"
        output = Path(directory) / "nodes.txt"
        script.write_text(_COLLECTOR, encoding="utf-8")
        completed = subprocess.run(
            [
                sys.executable,
                "-I",
                str(script),
                "--collect-only",
                "-p",
                "no:cacheprovider",
                "--override-ini",
                "addopts=",
                "-q",
            ],
            cwd=BACKEND_ROOT,
            env={**os.environ, "HERMES_COLLECT_OUT": str(output)},
            check=False,
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, completed.stderr + completed.stdout
        rows = []
        for line in output.read_text(encoding="utf-8").splitlines():
            nodeid, names = line.split("\t")
            rows.append((nodeid, frozenset(filter(None, names.split(",")))))
        return rows


def test_collected_nodes_run_in_exactly_one_workflow_shard() -> None:
    rows = _collected_nodes()
    entries = dict((lane, marker) for lane, marker, _timeout in _workflow_entries())

    counts: Counter[str] = Counter()
    for lane, expression in entries.items():
        matched = [nodeid for nodeid, names in rows if _matches(expression, names)]
        assert matched, f"Workflow lane {lane} collected zero tests"
        counts[lane] = len(matched)
    print(f"Collected shard node counts: {dict(counts)}")

    for nodeid, names in rows:
        matched_lanes = [lane for lane, expr in entries.items() if _matches(expr, names)]
        assert len(matched_lanes) == 1, f"{nodeid} matched {matched_lanes}"
        lanes = names.intersection(CI_LANE_MARKERS)
        assert len(lanes) == 1, nodeid
        if "benchmark" in names or "ci_benchmark" in names:
            assert lanes == {"ci_benchmark"}
            assert names.isdisjoint(CI_INTEGRATIONS_SHARD_MARKERS)
            assert names.isdisjoint(CI_CORE_SHARD_MARKERS)
            assert names.isdisjoint(CI_PERSISTENCE_SHARD_MARKERS)
        if lanes == {"ci_core"}:
            assert len(names.intersection(CI_CORE_SHARD_MARKERS)) == 1
        else:
            assert names.isdisjoint(CI_CORE_SHARD_MARKERS)
        if lanes == {"ci_persistence"}:
            assert len(names.intersection(CI_PERSISTENCE_SHARD_MARKERS)) == 1
        else:
            assert names.isdisjoint(CI_PERSISTENCE_SHARD_MARKERS)
        if lanes == {"ci_integrations"}:
            assert len(names.intersection(CI_INTEGRATIONS_SHARD_MARKERS)) == 1
        else:
            assert names.isdisjoint(CI_INTEGRATIONS_SHARD_MARKERS)
