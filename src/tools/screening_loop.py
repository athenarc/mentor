"""
Screening batch helpers for the Orchestrator.

``get_screening_batches`` plans resume-aware batches (payloads for the managed
Gatekeeper). ``append_screening_batch`` persists each batch;
``validate_screening_artifacts`` checks full coverage afterward;
``get_screening_response_json`` reloads decisions. The Orchestrator calls
Gatekeeper once per batch.

When ``create_orchestrator_agent`` builds the toolset it **binds** ``output_dir``
to the real run directory so the LLM cannot mistype the path (e.g. writing
``evidence.json`` under a typo sibling folder).
"""

from __future__ import annotations

import json
import logging
from typing import Any

from smolagents import Tool, tool

from mentor.tools.search.search_tools import (
    _candidate_studies_batch_payload,
    _resolve_studies,
)
from mentor.tools.screening_persistence import (
    _decision_counts,
    append_batch_decisions,
    batch_indices,
    decisions_to_screening_response,
    normalize_screening_decision,
    read_existing_decisions,
)

logger = logging.getLogger("mentor.screening_loop")


def _parse_expected_indices(expected_indices_json: str) -> list[int]:
    try:
        raw_indices = json.loads(expected_indices_json)
    except json.JSONDecodeError as exc:
        raise ValueError("expected_indices_json must be a JSON array of integers.") from exc
    if not isinstance(raw_indices, list) or not raw_indices:
        raise ValueError("expected_indices_json must be a non-empty JSON array.")
    indices: list[int] = []
    for raw in raw_indices:
        try:
            indices.append(int(raw))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid study index in expected_indices_json: {raw!r}") from exc
    return indices


def _plan_batches(output_dir: str, *, batch_size: int | None) -> str:
    studies = _resolve_studies()
    if not studies:
        raise ValueError(
            "No candidate studies available. Load review data or run the "
            "librarian before calling get_screening_batches."
        )
    expected_n = len(studies)
    existing = read_existing_decisions(output_dir)
    completed = {
        int(d.get("study_index", 0))
        for d in existing
        if str(d.get("study_index", "")).isdigit() and int(d.get("study_index", 0)) >= 1
    }
    missing = [i for i in range(1, expected_n + 1) if i not in completed]
    batches = batch_indices(missing, batch_size=batch_size)

    if not batches:
        logger.info(
            "get_screening_batches: all %s studies already decided",
            expected_n,
        )
        return "[]"

    logger.info(
        "get_screening_batches: %s studies remaining in %s batch(es) (batch_size=%s) output_dir=%s",
        len(missing),
        len(batches),
        batch_size,
        output_dir,
    )

    items: list[dict[str, Any]] = []
    for batch in batches:
        payload_json = _candidate_studies_batch_payload(json.dumps(batch))
        items.append(
            {
                "indices": list(batch),
                "payload": json.loads(payload_json),
            }
        )
    return json.dumps(items, ensure_ascii=False)


def _append_batch(
    screening_response: str,
    output_dir: str,
    expected_indices_json: str,
) -> str:
    indices = _parse_expected_indices(expected_indices_json)
    append_batch_decisions(screening_response, output_dir, indices)
    return f"Saved {len(indices)} decision(s) to {output_dir}."


def _validate_artifacts(output_dir: str) -> str:
    from mentor.tools.validation import validate_screening_artifacts_consistent

    studies = _resolve_studies()
    if not studies:
        raise ValueError(
            "No candidate studies available. Load review data or run the "
            "librarian before calling validate_screening_artifacts."
        )
    expected_n = len(studies)
    validate_screening_artifacts_consistent(
        output_dir,
        expected_n_studies=expected_n,
    )
    return (
        f"Validated evidence.json: {expected_n}/{expected_n} studies in {output_dir}."
    )


def _get_response_json(output_dir: str) -> str:
    decisions = read_existing_decisions(output_dir)
    if not decisions:
        raise ValueError(f"No screening decisions found in {output_dir}")
    return decisions_to_screening_response(decisions)


def _format_progress_summary(review_title: str, output_dir: str) -> str:
    decisions = [
        normalize_screening_decision(item)
        for item in read_existing_decisions(output_dir)
        if isinstance(item, dict)
    ]
    counts = _decision_counts(decisions)
    return (
        f"# Screening Summary\n\n"
        f"- **Review:** {review_title}\n"
        f"- **Total decisions saved:** {counts['n_total']}\n"
        f"- **Included:** {counts['n_included']}\n"
        f"- **Excluded:** {counts['n_excluded']}\n"
        f"- **Unclear:** {counts['n_unclear']}\n"
    )


_BATCHES_DESCRIPTION = (
    "Return a JSON array of remaining screening batches. Each item has "
    "'indices' (study indices for that batch) and 'payload' (the object "
    "to pass as additional_args['screening_payload'] to gatekeeper). "
    "Skips studies already saved in evidence.json. "
    "Batch size is fixed when the tool is created (None = one batch)."
)


class GetScreeningBatchesTool(Tool):
    """Plan remaining screening batches; caller passes ``output_dir``."""

    name = "get_screening_batches"
    description = _BATCHES_DESCRIPTION + " Call with output_dir."
    inputs = {
        "output_dir": {
            "type": "string",
            "description": (
                "Run output directory containing evidence.json (for resume)."
            ),
        },
    }
    output_type = "string"

    def __init__(self, *, batch_size: int | None = None) -> None:
        super().__init__()
        if batch_size is not None and batch_size < 1:
            raise ValueError("batch_size must be at least 1 when provided")
        self.batch_size = batch_size

    def forward(self, output_dir: str) -> str:
        return _plan_batches(output_dir, batch_size=self.batch_size)


class BoundGetScreeningBatchesTool(Tool):
    """Plan remaining screening batches with ``output_dir`` fixed at construction."""

    name = "get_screening_batches"
    description = _BATCHES_DESCRIPTION + " Call with no arguments (output_dir is bound)."
    inputs = {}
    output_type = "string"

    def __init__(self, *, batch_size: int | None = None, output_dir: str) -> None:
        if batch_size is not None and batch_size < 1:
            raise ValueError("batch_size must be at least 1 when provided")
        self.batch_size = batch_size
        self._fixed_output_dir = output_dir
        super().__init__()

    def forward(self) -> str:
        return _plan_batches(self._fixed_output_dir, batch_size=self.batch_size)


class AppendScreeningBatchTool(Tool):
    name = "append_screening_batch"
    description = (
        "Validate a Gatekeeper batch response and append decisions to "
        "evidence.json. Call immediately after each gatekeeper(...) call. "
        "Do not accumulate batch responses. output_dir is fixed for this run."
    )
    inputs = {
        "screening_response": {
            "type": "string",
            "description": "Raw Gatekeeper response string for this batch.",
        },
        "expected_indices_json": {
            "type": "string",
            "description": "JSON array of study indices for this batch.",
        },
    }
    output_type = "string"

    def __init__(self, *, output_dir: str) -> None:
        self._fixed_output_dir = output_dir
        super().__init__()

    def forward(self, screening_response: str, expected_indices_json: str) -> str:
        return _append_batch(
            screening_response,
            self._fixed_output_dir,
            expected_indices_json,
        )


class ValidateScreeningArtifactsTool(Tool):
    name = "validate_screening_artifacts"
    description = (
        "Fail closed if evidence.json is incomplete or inconsistent for all "
        "candidates. Call once after the screening loop. output_dir is fixed "
        "for this run; call with no arguments."
    )
    inputs = {}
    output_type = "string"

    def __init__(self, *, output_dir: str) -> None:
        self._fixed_output_dir = output_dir
        super().__init__()

    def forward(self) -> str:
        return _validate_artifacts(self._fixed_output_dir)


class GetScreeningResponseJsonTool(Tool):
    name = "get_screening_response_json"
    description = (
        "Load saved screening decisions and return a Gatekeeper-shaped JSON "
        "string. output_dir is fixed for this run; call with no arguments."
    )
    inputs = {}
    output_type = "string"

    def __init__(self, *, output_dir: str) -> None:
        self._fixed_output_dir = output_dir
        super().__init__()

    def forward(self) -> str:
        return _get_response_json(self._fixed_output_dir)


class FormatScreeningProgressSummaryTool(Tool):
    name = "format_screening_progress_summary"
    description = (
        "Build a short Markdown summary from the saved screening evidence file. "
        "output_dir is fixed for this run; pass only review_title."
    )
    inputs = {
        "review_title": {
            "type": "string",
            "description": "Review title used in the summary heading.",
        },
    }
    output_type = "string"

    def __init__(self, *, output_dir: str) -> None:
        self._fixed_output_dir = output_dir
        super().__init__()

    def forward(self, review_title: str) -> str:
        return _format_progress_summary(review_title, self._fixed_output_dir)


def make_get_screening_batches_tool(
    *,
    batch_size: int | None = None,
    output_dir: str | None = None,
) -> Tool:
    """Build ``get_screening_batches`` with fixed ``batch_size`` and optional bound ``output_dir``."""
    if output_dir is None:
        return GetScreeningBatchesTool(batch_size=batch_size)
    return BoundGetScreeningBatchesTool(batch_size=batch_size, output_dir=output_dir)


def make_screening_tools(
    *,
    output_dir: str,
    batch_size: int | None = None,
) -> list[Tool]:
    """Screening tools with ``output_dir`` bound to the real run directory."""
    return [
        make_get_screening_batches_tool(batch_size=batch_size, output_dir=output_dir),
        AppendScreeningBatchTool(output_dir=output_dir),
        ValidateScreeningArtifactsTool(output_dir=output_dir),
        GetScreeningResponseJsonTool(output_dir=output_dir),
        FormatScreeningProgressSummaryTool(output_dir=output_dir),
    ]


# Unbound @tool exports for unit tests / ad-hoc callers that pass output_dir.
@tool
def append_screening_batch(
    screening_response: str,
    output_dir: str,
    expected_indices_json: str,
) -> str:
    """
    Validate a Gatekeeper batch response and append decisions to evidence.json.

    Prefer the bound tool from ``make_screening_tools`` in live runs.

    Args:
        screening_response: Raw Gatekeeper response string for this batch.
        output_dir: Run output directory containing evidence.json.
        expected_indices_json: JSON array of study indices for this batch.
    """
    return _append_batch(screening_response, output_dir, expected_indices_json)


@tool
def validate_screening_artifacts(output_dir: str) -> str:
    """
    Fail closed if evidence.json is incomplete. Prefer the bound tool in live runs.

    Args:
        output_dir: Run output directory containing evidence.json.
    """
    return _validate_artifacts(output_dir)


@tool
def get_screening_response_json(output_dir: str) -> str:
    """
    Load saved screening decisions. Prefer the bound tool in live runs.

    Args:
        output_dir: Run output directory containing evidence.json.
    """
    return _get_response_json(output_dir)
