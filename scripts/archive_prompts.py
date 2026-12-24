#!/usr/bin/env python3
"""Snapshot production prompts into ``legacy/<YYYYMMDD>/`` before editing them."""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path
import shutil
import sys

_PROMPTS_DIR = Path(__file__).resolve().parents[1] / "src" / "agents" / "prompts"
_PRODUCTION_PROMPTS = (
    "critic.md",
    "gatekeeper.md",
    "librarian.md",
    "miner.md",
    "orchestrator.md",
    "orchestrator_screening-only.md",
)


def production_prompt_paths(prompts_dir: Path = _PROMPTS_DIR) -> list[Path]:
    """Return the production prompt files that must be archived together."""
    paths = [prompts_dir / name for name in _PRODUCTION_PROMPTS]
    missing = [path.name for path in paths if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"missing production prompts: {missing}")
    return paths


def archive_dir(stamp: str, prompts_dir: Path = _PROMPTS_DIR) -> Path:
    """Return the legacy directory for one archive stamp."""
    if len(stamp) != 8 or not stamp.isdigit():
        raise ValueError(f"archive stamp must be YYYYMMDD, got {stamp!r}")
    return prompts_dir / "legacy" / stamp


def _same_snapshot(source_paths: list[Path], destination: Path) -> bool:
    for source in source_paths:
        archived = destination / source.name
        if not archived.is_file() or archived.read_bytes() != source.read_bytes():
            return False
    return True


def archive_prompts(
    *,
    reason: str,
    stamp: str | None = None,
    prompts_dir: Path = _PROMPTS_DIR,
    force: bool = False,
) -> Path:
    """Copy the current production prompts into a dated legacy folder."""
    reason = reason.strip()
    if not reason:
        raise ValueError("archive reason must be non-blank")

    stamp = stamp or date.today().strftime("%Y%m%d")
    source_paths = production_prompt_paths(prompts_dir)
    destination = archive_dir(stamp, prompts_dir)

    if destination.exists():
        if _same_snapshot(source_paths, destination) and not force:
            return destination
        if not force:
            raise FileExistsError(
                f"archive already exists and differs from current prompts: {destination}"
            )
        shutil.rmtree(destination)

    destination.mkdir(parents=True)
    for source in source_paths:
        shutil.copy2(source, destination / source.name)

    readme = destination / "README.md"
    pretty = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:]}"
    readme.write_text(
        (
            f"# Prompt archive — {pretty}\n\n"
            "Snapshot of production `*.md` prompts immediately before the next "
            "prompt update.\n\n"
            f"{reason}\n"
        ),
        encoding="utf-8",
    )
    return destination


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reason",
        required=True,
        help="Why the current prompts are being archived.",
    )
    parser.add_argument(
        "--date",
        dest="stamp",
        help="Archive stamp YYYYMMDD (default: today).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing archive for the same stamp.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    options = build_parser().parse_args(argv)
    try:
        destination = archive_prompts(
            reason=options.reason,
            stamp=options.stamp,
            force=options.force,
        )
    except (FileExistsError, FileNotFoundError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print(destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
