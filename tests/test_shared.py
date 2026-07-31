#
# SPDX-FileCopyrightText: Copyright (c) 2026 Krystian Marek. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
"""Tests for the shared deterministic-filter primitives.

The suite that gates other people's suites has to gate its own. Every test
here asserts a behaviour a skill depends on; none of them assert that a
function merely runs.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "skills" / "_shared"))

from _falsify import engines, probe, rerun, verdict  # noqa: E402
from _falsify.errors import FalsifyError  # noqa: E402

PY = sys.executable


class TestEngineParsers(unittest.TestCase):
    def test_mutmut_sections(self) -> None:
        text = "killed:\n- pkg.mod.x\nsurvived:\n- pkg.mod.y\nno tests:\n- pkg.mod.z\n"
        self.assertEqual(
            engines.parse("mutmut", text),
            {"pkg.mod.x": "killed", "pkg.mod.y": "survived", "pkg.mod.z": "no_tests"},
        )

    def test_stryker_no_coverage_is_not_survived(self) -> None:
        payload = {
            "files": {
                "a.ts": {
                    "mutants": [
                        {"id": "1", "status": "Killed"},
                        {"id": "2", "status": "NoCoverage"},
                        {"id": "3", "status": "Survived"},
                    ]
                }
            }
        }
        statuses = engines.parse("stryker", json.dumps(payload))
        self.assertEqual(statuses["2"], engines.NO_TESTS)
        self.assertNotEqual(statuses["2"], engines.SURVIVED)

    def test_cargo_mutants_success_means_missed(self) -> None:
        payload = {
            "outcomes": [
                {"scenario": {"Mutant": {"file": "a.rs", "line": 4, "replacement": "()"}},
                 "summary": "CaughtMutant"},
                {"scenario": {"Mutant": {"file": "a.rs", "line": 9, "replacement": "true"}},
                 "summary": "MissedMutant"},
            ]
        }
        statuses = engines.parse("cargo-mutants", json.dumps(payload))
        self.assertEqual(sorted(statuses.values()), ["killed", "survived"])

    def test_pit_no_coverage_and_timeout(self) -> None:
        xml = (
            "<mutations>"
            '<mutation detected="true" status="KILLED">'
            "<mutatedClass>A</mutatedClass><lineNumber>1</lineNumber><mutator>M</mutator></mutation>"
            '<mutation detected="false" status="NO_COVERAGE">'
            "<mutatedClass>A</mutatedClass><lineNumber>2</lineNumber><mutator>M</mutator></mutation>"
            '<mutation detected="false" status="TIMED_OUT">'
            "<mutatedClass>A</mutatedClass><lineNumber>3</lineNumber><mutator>M</mutator></mutation>"
            "</mutations>"
        )
        statuses = engines.parse("pit", xml)
        self.assertEqual(
            sorted(statuses.values()), [engines.KILLED, engines.NO_TESTS, engines.TIMEOUT]
        )

    def test_unsupported_engine_raises(self) -> None:
        with self.assertRaises(FalsifyError):
            engines.parse("nope", "{}")

    def test_score_excludes_non_evaluable(self) -> None:
        summary = engines.summarise({"a": "killed", "b": "survived", "c": "skipped"})
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["score"], 50.0)

    def test_empty_scores_zero_not_hundred(self) -> None:
        # A scoped run producing no mutants must never look like a perfect score.
        self.assertEqual(engines.summarise({})["score"], 0.0)


class TestProbe(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile

        self.tmp = Path(tempfile.mkdtemp(prefix="falsify-probe-"))
        self.src = self.tmp / "m.py"
        self.src.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def _artifact(self, body: str) -> str:
        test = self.tmp / "t.py"
        test.write_text(body, encoding="utf-8")
        return f"{PY} {test}"

    def test_discriminating_artifact_accepted(self) -> None:
        cmd = self._artifact(
            f"import sys; sys.path.insert(0, {str(self.tmp)!r})\n"
            "from m import add\nassert add(2, 3) == 5\n"
        )
        result = probe.probe_patch(
            target_file=self.src, find="a + b", replace="a - b", artifact_cmd=cmd
        )
        self.assertTrue(result.ok)
        self.assertNotEqual(result.artifact_exit, 0)

    def test_vacuous_artifact_rejected(self) -> None:
        cmd = self._artifact(
            f"import sys; sys.path.insert(0, {str(self.tmp)!r})\nfrom m import add\nadd(2, 3)\n"
        )
        result = probe.probe_patch(
            target_file=self.src, find="a + b", replace="a - b", artifact_cmd=cmd
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.artifact_exit, 0)

    def test_file_restored_after_probe(self) -> None:
        before = self.src.read_bytes()
        probe.probe_patch(
            target_file=self.src, find="a + b", replace="a - b", artifact_cmd=f"{PY} -c pass"
        )
        self.assertEqual(self.src.read_bytes(), before)

    def test_file_restored_when_artifact_crashes(self) -> None:
        before = self.src.read_bytes()
        probe.probe_patch(
            target_file=self.src,
            find="a + b",
            replace="a - b",
            artifact_cmd=f"{PY} -c 'import sys; sys.exit(3)'",
            use_shell=True,
        )
        self.assertEqual(self.src.read_bytes(), before)

    def test_missing_pattern_raises(self) -> None:
        with self.assertRaises(FalsifyError):
            probe.probe_patch(
                target_file=self.src, find="not present", replace="x", artifact_cmd=f"{PY} -c pass"
            )

    def test_noop_injection_raises(self) -> None:
        with self.assertRaises(FalsifyError):
            probe.probe_patch(
                target_file=self.src, find="a + b", replace="a + b", artifact_cmd=f"{PY} -c pass"
            )

    def test_empty_mutant_set_raises_rather_than_passing(self) -> None:
        # The defect this whole suite exists to prevent: a check that passes
        # because it had nothing to check.
        with self.assertRaises(FalsifyError):
            probe.probe_many(target_file=self.src, mutants=[], artifact_cmd=f"{PY} -c pass")

    def test_probe_many_reports_every_blind_spot(self) -> None:
        cmd = self._artifact(
            f"import sys; sys.path.insert(0, {str(self.tmp)!r})\n"
            "from m import add\nassert add(2, 3) == 5\n"
        )
        report = probe.probe_many(
            target_file=self.src,
            mutants=[("a + b", "a - b"), ("a + b", "b + a")],
            artifact_cmd=cmd,
        )
        # Commutativity is invisible to this assertion; subtraction is not.
        self.assertFalse(report.ok)
        self.assertEqual(len(report.blind_spots), 1)
        self.assertIn("b + a", report.blind_spots[0])

    def test_probe_cmd_always_reverts(self) -> None:
        marker = self.tmp / "injected"
        result = probe.probe_cmd(
            inject_cmd=f"{PY} -c \"open({str(marker)!r}, 'w').close()\"",
            revert_cmd=f"{PY} -c \"import os, contextlib; contextlib.suppress(OSError).__enter__() or os.remove({str(marker)!r})\"",
            artifact_cmd=f"{PY} -c 'raise SystemExit(1)'",
        )
        self.assertTrue(result.ok)
        self.assertFalse(marker.exists())


class TestRerun(unittest.TestCase):
    def test_all_pass(self) -> None:
        result = rerun.rerun(f"{PY} -c pass", repeats=3)
        self.assertTrue(result.ok)
        self.assertEqual(result.runs, 3)

    def test_one_failure_fails_the_check(self) -> None:
        result = rerun.rerun(f"{PY} -c 'raise SystemExit(1)'", repeats=2, use_shell=True)
        self.assertFalse(result.ok)

    def test_reseed_run_is_counted(self) -> None:
        result = rerun.rerun(f"{PY} -c pass", repeats=2, reseed_arg="")
        self.assertEqual(result.runs, 3)

    def test_expect_fail_inverts(self) -> None:
        result = rerun.rerun(f"{PY} -c 'raise SystemExit(1)'", repeats=2, expect="fail", use_shell=True)
        self.assertTrue(result.ok)

    def test_any_records_distribution_without_judging(self) -> None:
        result = rerun.rerun(f"{PY} -c pass", repeats=2, expect="any")
        self.assertTrue(result.ok)
        self.assertEqual(result.passes, 2)
        self.assertEqual(result.fails, 0)


class TestVerdict(unittest.TestCase):
    def test_all_ok_accepts(self) -> None:
        payload: dict = {}
        code = verdict.emit(payload, [verdict.check("a", True, "-"), verdict.check("b", True, "-")])
        self.assertEqual(code, 0)
        self.assertTrue(payload["accepted"])

    def test_one_failure_rejects_and_names_it(self) -> None:
        payload: dict = {}
        code = verdict.emit(payload, [verdict.check("a", True, "-"), verdict.check("b", False, "-")])
        self.assertEqual(code, 1)
        self.assertFalse(payload["accepted"])
        self.assertEqual(payload["rejected_checks"], ["b"])

    def test_no_checks_is_not_acceptance(self) -> None:
        payload: dict = {}
        self.assertEqual(verdict.emit(payload, []), 1)
        self.assertFalse(payload["accepted"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
