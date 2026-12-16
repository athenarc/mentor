"""Tests for screening batch helpers and persistence."""

from __future__ import annotations

import json
import tempfile
import unittest

from mentor.tools.screening_loop import (
    append_screening_batch,
    get_screening_response_json,
    make_get_screening_batches_tool,
    make_screening_tools,
    validate_screening_artifacts,
)
from mentor.tools.screening_persistence import (
    append_batch_decisions,
    batch_indices,
    read_existing_decisions,
)
from mentor.tools.search.search_tools import load_review_data


def _load_three_studies() -> None:
    load_review_data(
        json.dumps(
            {
                "title": "Demo review",
                "objective": "O",
                "background": "B",
                "selection_criteria": {
                    "inclusion": [{"id": "IC1", "text": "Include RCTs"}],
                    "exclusion": [{"id": "EC1", "text": "Exclude reviews"}],
                },
                "studies": [
                    {"study_index": 1, "title": "s1", "abstract": "a1"},
                    {"study_index": 2, "title": "s2", "abstract": "a2"},
                    {"study_index": 3, "title": "s3", "abstract": "a3"},
                ],
            }
        )
    )


def _criteria_for(decision: str) -> list[dict]:
    if decision == "INCLUDE":
        return [
            {"id": "IC1", "label": "MET", "rationale": "ok"},
            {"id": "EC1", "label": "NOT_TRIGGERED", "rationale": "ok"},
        ]
    if decision == "EXCLUDE":
        return [
            {"id": "IC1", "label": "NOT_MET", "rationale": "ok"},
            {"id": "EC1", "label": "NOT_TRIGGERED", "rationale": "ok"},
        ]
    return [
        {"id": "IC1", "label": "UNCLEAR", "rationale": "ok"},
        {"id": "EC1", "label": "NOT_TRIGGERED", "rationale": "ok"},
    ]


def _decision_payload(indices: list[int], decision: str = "INCLUDE") -> str:
    counts = {"INCLUDE": 0, "EXCLUDE": 0, "UNCLEAR": 0}
    counts[decision] = len(indices)
    return json.dumps(
        {
            "n_total": len(indices),
            "n_included": counts["INCLUDE"],
            "n_excluded": counts["EXCLUDE"],
            "n_unclear": counts["UNCLEAR"],
            "study_decisions": [
                {
                    "study_index": index,
                    "criteria": _criteria_for(decision),
                    "decision": decision,
                }
                for index in indices
            ],
        }
    )


class BatchIndicesTests(unittest.TestCase):
    def test_none_returns_one_batch(self):
        self.assertEqual(batch_indices([1, 2, 3], batch_size=None), [[1, 2, 3]])

    def test_size_one(self):
        self.assertEqual(batch_indices([1, 2, 3], batch_size=1), [[1], [2], [3]])

    def test_size_two(self):
        self.assertEqual(batch_indices([1, 2, 3], batch_size=2), [[1, 2], [3]])


class AppendBatchTests(unittest.TestCase):
    def test_append_batch_updates_evidence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            append_batch_decisions(
                _decision_payload([1, 2]),
                tmpdir,
                [1, 2],
            )
            decisions = read_existing_decisions(tmpdir)
            self.assertEqual([d["study_index"] for d in decisions], [1, 2])

            with self.assertRaises(ValueError):
                append_batch_decisions(
                    _decision_payload([1]),
                    tmpdir,
                    [1],
                )

    def test_append_rejects_wrong_indices(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(ValueError):
                append_batch_decisions(
                    _decision_payload([2]),
                    tmpdir,
                    [1],
                )

    def test_append_screening_batch_tool(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            msg = append_screening_batch(
                _decision_payload([1]),
                tmpdir,
                json.dumps([1]),
            )
            self.assertIn("Saved 1 decision(s)", msg)
            self.assertNotIn("/", msg.split("to")[0])
            self.assertEqual(len(read_existing_decisions(tmpdir)), 1)


class ValidateScreeningArtifactsTests(unittest.TestCase):
    def test_validate_passes_when_complete(self):
        _load_three_studies()
        with tempfile.TemporaryDirectory() as tmpdir:
            append_batch_decisions(
                _decision_payload([1, 2, 3]),
                tmpdir,
                [1, 2, 3],
            )
            msg = validate_screening_artifacts(tmpdir)
            self.assertIn("3/3", msg)

    def test_validate_fails_when_incomplete(self):
        _load_three_studies()
        with tempfile.TemporaryDirectory() as tmpdir:
            append_batch_decisions(
                _decision_payload([1]),
                tmpdir,
                [1],
            )
            with self.assertRaises(ValueError) as ctx:
                validate_screening_artifacts(tmpdir)
            self.assertIn("missing", str(ctx.exception))


class GetScreeningBatchesToolTests(unittest.TestCase):
    def test_batch_size_none_one_batch(self):
        _load_three_studies()
        with tempfile.TemporaryDirectory() as tmpdir:
            tool = make_get_screening_batches_tool(batch_size=None)
            batches = json.loads(tool.forward(tmpdir))
            self.assertEqual(len(batches), 1)
            self.assertEqual(batches[0]["indices"], [1, 2, 3])
            self.assertEqual(
                [s["study_index"] for s in batches[0]["payload"]["studies"]],
                [1, 2, 3],
            )
            self.assertEqual(batches[0]["payload"]["n_total"], 3)

    def test_batch_size_one(self):
        _load_three_studies()
        with tempfile.TemporaryDirectory() as tmpdir:
            tool = make_get_screening_batches_tool(batch_size=1)
            batches = json.loads(tool.forward(tmpdir))
            self.assertEqual(len(batches), 3)
            self.assertEqual([b["indices"] for b in batches], [[1], [2], [3]])

    def test_batch_size_two(self):
        _load_three_studies()
        with tempfile.TemporaryDirectory() as tmpdir:
            tool = make_get_screening_batches_tool(batch_size=2)
            batches = json.loads(tool.forward(tmpdir))
            self.assertEqual(len(batches), 2)
            self.assertEqual(batches[0]["indices"], [1, 2])
            self.assertEqual(batches[1]["indices"], [3])

    def test_resume_skips_saved_decisions(self):
        _load_three_studies()
        with tempfile.TemporaryDirectory() as tmpdir:
            append_batch_decisions(
                _decision_payload([1]),
                tmpdir,
                [1],
            )
            tool = make_get_screening_batches_tool(batch_size=None)
            batches = json.loads(tool.forward(tmpdir))
            self.assertEqual(len(batches), 1)
            self.assertEqual(batches[0]["indices"], [2, 3])
            self.assertEqual(
                [s["study_index"] for s in batches[0]["payload"]["studies"]],
                [2, 3],
            )

    def test_all_done_returns_empty(self):
        _load_three_studies()
        with tempfile.TemporaryDirectory() as tmpdir:
            append_batch_decisions(
                _decision_payload([1, 2, 3]),
                tmpdir,
                [1, 2, 3],
            )
            tool = make_get_screening_batches_tool(batch_size=None)
            self.assertEqual(tool.forward(tmpdir), "[]")

    def test_get_screening_response_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            append_batch_decisions(
                _decision_payload([1, 2]),
                tmpdir,
                [1, 2],
            )
            payload = json.loads(get_screening_response_json(tmpdir))
            self.assertEqual(payload["n_total"], 2)
            self.assertEqual(payload["n_included"], 2)


class BoundScreeningToolsTests(unittest.TestCase):
    def test_bound_tools_ignore_caller_path_and_write_to_fixed_dir(self):
        _load_three_studies()
        with tempfile.TemporaryDirectory() as tmpdir:
            tools = {t.name: t for t in make_screening_tools(output_dir=tmpdir, batch_size=None)}
            batches = json.loads(tools["get_screening_batches"].forward())
            self.assertEqual(batches[0]["indices"], [1, 2, 3])
            msg = tools["append_screening_batch"].forward(
                _decision_payload([1, 2, 3]),
                json.dumps([1, 2, 3]),
            )
            self.assertIn(tmpdir, msg)
            self.assertIn("3/3", tools["validate_screening_artifacts"].forward())
            payload = json.loads(tools["get_screening_response_json"].forward())
            self.assertEqual(payload["n_total"], 3)
            summary = tools["format_screening_progress_summary"].forward("Demo")
            self.assertIn("Demo", summary)
            self.assertEqual(len(read_existing_decisions(tmpdir)), 3)

    def test_bound_get_batches_has_no_output_dir_input(self):
        tool = make_get_screening_batches_tool(batch_size=1, output_dir="/tmp/fixed")
        self.assertEqual(tool.inputs, {})


if __name__ == "__main__":
    unittest.main()
