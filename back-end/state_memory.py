"""Reset campaign records to the saved blank new-game state.

The saved baseline is data/game_state.json. It is captured once for the new
level and is not overwritten by reset. This script does not save secrets or
engine configuration.

Usage:
    python back-end/state_memory.py reset --approve
    python back-end/state_memory.py show
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = PROJECT_ROOT / "data" / "game_state.json"

# Deliberately exclude .env, model settings, tools, templates, and source code.
STATE_FILES = (
    "data/markdown_files/status sheet.md",
    "data/markdown_files/character relationship.md",
    "data/markdown_files/Ledger Resources.md",
    "data/markdown_files/Experimentation Register.md",
    "data/markdown_files/TEMP_MEMORY.md",
    "data/markdown_files/class registry.md",
    "data/markdown_files/business.md",
    "data/markdown_headers.json",
    "data/admin_proposals.json",
    "data/admin_specialist_results.json",
    "data/admin_edit_sessions.json",
    "data/evidence_bundles.json",
    "data/history.json",
    "data/lead_resolution.json",
    "data/narration.json",
    "data/provisional_records.json",
    "data/tool_requests.json",
    "back-end/data/progression.json",
    "back-end/data/outside_actions.json",
    "back-end/data/growth_tracker.json",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_snapshot() -> dict[str, Any]:
    try:
        data = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read {SNAPSHOT}") from exc
    if data.get("version") != 1 or not isinstance(data.get("files"), dict):
        raise ValueError("game_state.json is not a valid state snapshot")
    return data


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        tmp.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        temporary = Path(tmp.name)
    try:
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _backup_current_state() -> Path:
    backup = PROJECT_ROOT.parent / (
        f"{PROJECT_ROOT.name}-before-state-restore-"
        f"{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
    )
    with zipfile.ZipFile(backup, "w", zipfile.ZIP_DEFLATED) as archive:
        for relative in STATE_FILES:
            path = PROJECT_ROOT / relative
            if path.exists():
                archive.write(path, relative)
    return backup


def capture() -> dict[str, Any]:
    files: dict[str, str] = {}
    for relative in STATE_FILES:
        path = PROJECT_ROOT / relative
        if not path.exists():
            raise ValueError(f"State file is missing: {relative}")
        files[relative] = path.read_text(encoding="utf-8")

    snapshot = {
        "version": 1,
        "captured_at": _now(),
        "description": "Campaign record state only; secrets and engine configuration are excluded.",
        "files": files,
    }
    _write_json(SNAPSHOT, snapshot)
    return {"snapshot": str(SNAPSHOT), "captured_at": snapshot["captured_at"], "file_count": len(files)}


def show() -> dict[str, Any]:
    snapshot = _read_snapshot()
    return {
        "snapshot": str(SNAPSHOT),
        "captured_at": snapshot.get("captured_at"),
        "file_count": len(snapshot["files"]),
        "files": list(snapshot["files"]),
    }


def reset(approved: bool) -> dict[str, Any]:
    if not approved:
        raise ValueError("Resetting the campaign requires --approve")
    snapshot = _read_snapshot()
    unexpected = set(snapshot["files"]) - set(STATE_FILES)
    if unexpected:
        raise ValueError(f"Snapshot contains files outside the allowed state list: {sorted(unexpected)}")

    backup = _backup_current_state()
    for relative, content in snapshot["files"].items():
        path = PROJECT_ROOT / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
            tmp.write(content)
            temporary = Path(tmp.name)
        try:
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()
    return {"restored": str(SNAPSHOT), "file_count": len(snapshot["files"]), "backup": str(backup)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Remember or restore campaign record state")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("capture", help="Create or replace the saved baseline")
    sub.add_parser("show", help="Show the saved new-game baseline")
    reset_parser = sub.add_parser("reset", help="Reset records to the saved new-game baseline")
    reset_parser.add_argument("--approve", action="store_true", help="Confirm replacing current records")
    args = parser.parse_args()

    try:
        if args.command == "capture":
            result = capture()
        elif args.command == "show":
            result = show()
        else:
            result = reset(args.approve)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Error: {exc}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
