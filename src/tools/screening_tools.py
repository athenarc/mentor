"""
Prompt formatting and decision helpers for Gatekeeper screening.

The gatekeeper wrapper uses ``format_screening_tasks`` to format the
payload. ``get_final_decision`` is the Gatekeeper agent tool. These
helpers do not call an LLM; they format the payload and apply
deterministic final-decision rules from per-criterion labels.
"""

from __future__ import annotations

import ast
import json
from typing import Any, Literal

from smolagents import tool

from mentor.selection_criteria import SelectionCriteria, parse_selection_criteria

_CORE_STUDY_FIELDS = ("study_index", "title", "abstract")

FinalDecision = Literal["INCLUDE", "EXCLUDE", "UNCLEAR"]

_INCLUSION_LABELS = frozenset({"MET", "NOT_MET", "UNCLEAR"})
_EXCLUSION_LABELS = frozenset({"TRIGGERED", "NOT_TRIGGERED", "UNCLEAR"})


def _format_metadata_value(value: Any) -> str:
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _criterion_kind(assessment: dict[str, Any]) -> Literal["inclusion", "exclusion"]:
    raw_type = assessment.get("type", assessment.get("kind"))
    if isinstance(raw_type, str):
        normalized = raw_type.strip().lower()
        if normalized in {"inclusion", "include", "ic"}:
            return "inclusion"
        if normalized in {"exclusion", "exclude", "ec"}:
            return "exclusion"

    criterion_id = str(assessment.get("id", "")).strip().upper()
    if criterion_id.startswith("IC"):
        return "inclusion"
    if criterion_id.startswith("EC"):
        return "exclusion"
    raise ValueError(
        "Each criterion assessment needs a kind (inclusion/exclusion) or an "
        f"id starting with IC/EC; got id={assessment.get('id')!r}, "
        f"type={assessment.get('type')!r}."
    )


def compute_final_decision(criteria: list[dict[str, Any]]) -> FinalDecision:
    """
    Assign INCLUDE | EXCLUDE | UNCLEAR from per-criterion labels.

    Rules, in order:
    1. EXCLUDE if any inclusion criterion is NOT_MET or any exclusion
       criterion is TRIGGERED.
    2. INCLUDE if all inclusion criteria are MET and all exclusion criteria
       are NOT_TRIGGERED.
    3. UNCLEAR otherwise.
    """
    if not isinstance(criteria, list) or not criteria:
        raise ValueError("criteria must be a non-empty list of assessments.")

    inclusion_labels: list[str] = []
    exclusion_labels: list[str] = []

    for position, raw in enumerate(criteria, start=1):
        if not isinstance(raw, dict):
            raise ValueError(
                f"Criterion assessment at position {position} must be an object."
            )
        label = str(raw.get("label", "")).strip().upper()
        kind = _criterion_kind(raw)
        if kind == "inclusion":
            if label not in _INCLUSION_LABELS:
                raise ValueError(
                    f"Invalid inclusion label {label!r} for criterion "
                    f"{raw.get('id')!r}; expected MET, NOT_MET, or UNCLEAR."
                )
            inclusion_labels.append(label)
        else:
            if label not in _EXCLUSION_LABELS:
                raise ValueError(
                    f"Invalid exclusion label {label!r} for criterion "
                    f"{raw.get('id')!r}; expected TRIGGERED, NOT_TRIGGERED, "
                    "or UNCLEAR."
                )
            exclusion_labels.append(label)

    if any(label == "NOT_MET" for label in inclusion_labels) or any(
        label == "TRIGGERED" for label in exclusion_labels
    ):
        return "EXCLUDE"

    if all(label == "MET" for label in inclusion_labels) and all(
        label == "NOT_TRIGGERED" for label in exclusion_labels
    ):
        return "INCLUDE"

    return "UNCLEAR"


def _format_criteria_checklist(criteria: SelectionCriteria) -> list[str]:
    lines = [
        "SELECTION CRITERIA (assess every id below for each study):",
    ]
    if criteria.inclusion:
        lines.extend(
            [
                "",
                "Inclusion criteria — label each as MET | NOT_MET | UNCLEAR:",
            ]
        )
        for item in criteria.inclusion:
            lines.append(f"- {item.id}: {item.text}")
    if criteria.exclusion:
        lines.extend(
            [
                "",
                "Exclusion criteria — label each as "
                "TRIGGERED | NOT_TRIGGERED | UNCLEAR:",
            ]
        )
        for item in criteria.exclusion:
            lines.append(f"- {item.id}: {item.text}")
    return lines


def _parse_screening_payload(candidates_json: Any) -> dict[str, Any]:
    """Accept a screening payload as a JSON string or already-parsed object."""
    if isinstance(candidates_json, dict):
        return candidates_json
    if isinstance(candidates_json, str):
        try:
            parsed = json.loads(candidates_json)
        except json.JSONDecodeError as exc:
            raise ValueError(
                "format_screening_tasks candidates_json must be valid JSON."
            ) from exc
        if not isinstance(parsed, dict):
            raise ValueError(
                "format_screening_tasks candidates_json JSON root must be an object."
            )
        return parsed
    raise TypeError(
        "format_screening_tasks candidates_json must be a JSON object string "
        f"or dict; got {type(candidates_json).__name__}."
    )


def format_screening_tasks(candidates_json: Any) -> str:
    """
    Format the screening payload for Gatekeeper criterion assessment.

    Returns a formatted list of studies with a per-criterion IC/EC checklist.
    The gatekeeper wrapper calls this once per batch and puts the formatted
    payload in the agent task. Pass a single study in ``studies`` for one-at-a-time
    screening. Any extra study fields beyond title/abstract (e.g. journal,
    year) are included when present.

    Args:
        candidates_json: Screening payload as a JSON string or dict. Must
            contain keys 'studies' (list), 'title', and structured
            'selection_criteria' (inclusion/exclusion lists). Passing the
            orchestrator ``screening_payload`` dict directly is OK.

    Returns:
        A formatted string with all studies and criteria, requesting
        a structured screening decision for each.
    """
    review = _parse_screening_payload(candidates_json)
    criteria = parse_selection_criteria(review.get("selection_criteria"))
    studies = review.get("studies", [])
    required_ids = ", ".join(criteria.criterion_ids())

    lines = [
        "=== SCREENING TASK ===",
        f"Review: {review.get('title', 'N/A')}",
        f"Total studies to screen: {len(studies)}",
        "",
        *_format_criteria_checklist(criteria),
        "",
        "INSTRUCTIONS: For each study below, assess every criterion id listed "
        f"above ({required_ids}), then call get_final_decision for that study.",
        "Return exactly one decision object per study; do not omit studies.",
        "Do not invent criterion ids that are not listed.",
        "",
    ]

    for i, study in enumerate(studies):
        if not isinstance(study, dict):
            study = {}
        study_index = study.get("study_index", i + 1)
        title = study.get("title", "No title")
        abstract = study.get("abstract", "No abstract")
        lines.append(f"--- Study {study_index} ---")
        lines.append(f"Title: {title}")
        lines.append(f"Abstract: {abstract}")
        for key, value in study.items():
            if key in _CORE_STUDY_FIELDS:
                continue
            if value is None or value == "":
                continue
            lines.append(f"{key}: {_format_metadata_value(value)}")
        lines.append("")

    return "\n".join(lines)


def _parse_criteria_payload(criteria_json: Any) -> Any:
    """Parse criterion assessments from JSON, a native object, or a Python literal."""
    if isinstance(criteria_json, (list, dict)):
        return criteria_json
    if not isinstance(criteria_json, str):
        raise ValueError(
            "criteria_json must be a JSON string, list, or dict; "
            f"got {type(criteria_json).__name__}."
        )

    try:
        return json.loads(criteria_json)
    except json.JSONDecodeError as json_exc:
        try:
            parsed = ast.literal_eval(criteria_json)
        except (ValueError, SyntaxError):
            raise ValueError("criteria_json must be valid JSON.") from json_exc
        if not isinstance(parsed, (list, dict)):
            raise ValueError("criteria_json must be valid JSON.") from json_exc
        return parsed


@tool
def get_final_decision(criteria_json: str) -> str:
    """
    Return a deterministic INCLUDE | EXCLUDE | UNCLEAR from criterion labels.

    Call once per study after every inclusion and exclusion criterion has a
    label. Do not invent or override this tool's result.

    Args:
        criteria_json: JSON array of criterion assessments (preferred:
            ``json.dumps(...)``). A native list/dict or a Python ``str(list)``
            literal is also accepted. Each object must include ``id``
            (e.g. IC1, EC1) and ``label``. Inclusion labels: MET, NOT_MET,
            UNCLEAR. Exclusion labels: TRIGGERED, NOT_TRIGGERED, UNCLEAR.
            Optional ``type``/``kind`` may be ``inclusion`` or ``exclusion``;
            otherwise IC*/EC* ids are used.

    Returns:
        Exactly one of: INCLUDE, EXCLUDE, UNCLEAR.
    """
    criteria = _parse_criteria_payload(criteria_json)
    if isinstance(criteria, dict) and "criteria" in criteria:
        criteria = criteria["criteria"]
    return compute_final_decision(criteria)
