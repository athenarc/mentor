"""Checks for the production-prompt archive helper."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "archive_prompts.py"
_SPEC = importlib.util.spec_from_file_location("archive_prompts", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
archive_prompts = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(archive_prompts)


def _write_prompts(directory: Path, text: str = "PROMPT\n") -> None:
    directory.mkdir(parents=True)
    for name in archive_prompts._PRODUCTION_PROMPTS:
        (directory / name).write_text(text, encoding="utf-8")


def test_archive_prompts_copies_production_files(tmp_path: Path) -> None:
    prompts = tmp_path / "prompts"
    _write_prompts(prompts)

    destination = archive_prompts.archive_prompts(
        reason="Before missing-abstract wording.",
        stamp="20261224",
        prompts_dir=prompts,
    )

    assert destination == prompts / "legacy" / "20261224"
    for name in archive_prompts._PRODUCTION_PROMPTS:
        assert (destination / name).read_text(encoding="utf-8") == "PROMPT\n"
    readme = (destination / "README.md").read_text(encoding="utf-8")
    assert "2026-12-24" in readme
    assert "Before missing-abstract wording." in readme


def test_archive_prompts_is_idempotent_when_snapshot_matches(tmp_path: Path) -> None:
    prompts = tmp_path / "prompts"
    _write_prompts(prompts)
    first = archive_prompts.archive_prompts(
        reason="First snapshot.",
        stamp="20261224",
        prompts_dir=prompts,
    )
    second = archive_prompts.archive_prompts(
        reason="Second snapshot.",
        stamp="20261224",
        prompts_dir=prompts,
    )
    assert first == second
    assert "First snapshot." in (first / "README.md").read_text(encoding="utf-8")


def test_archive_prompts_refuses_divergent_existing_stamp(tmp_path: Path) -> None:
    prompts = tmp_path / "prompts"
    _write_prompts(prompts, "OLD\n")
    archive_prompts.archive_prompts(
        reason="Old snapshot.",
        stamp="20261224",
        prompts_dir=prompts,
    )
    (prompts / "gatekeeper.md").write_text("NEW\n", encoding="utf-8")

    with pytest.raises(FileExistsError, match="already exists"):
        archive_prompts.archive_prompts(
            reason="Should fail.",
            stamp="20261224",
            prompts_dir=prompts,
        )
