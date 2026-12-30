"""Recorder: store important temporary session facts in TEMP_MEMORY.md.

The Recorder owns markdown_files/TEMP_MEMORY.md (the only Markdown file it
writes). Everything it records is pending and unpromoted; it does not create canon.

Workflow:
1. Gather turn material: lead resolution, specialist findings, unpromoted
   provisional assumptions, and an optional note.
2. Ask the recorder model to select the important temporary facts.
3. Validate the selection and append one block per turn under "## Session Records".
   A turn id that was already recorded is skipped, so reruns are safe.
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_GAME_ROOT = _Path(__file__).resolve().parents[1]
for _folder in (_GAME_ROOT, _GAME_ROOT / "in-game"):
    if str(_folder) not in _sys.path:
        _sys.path.insert(0, str(_folder))

import argparse
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ai_client import AIClient


PROJECT_ROOT = _GAME_ROOT
DEFAULT_REGISTRY = PROJECT_ROOT / "data" / "models.json"
DEFAULT_MEMORY = PROJECT_ROOT / "data" / "markdown_files" / "TEMP_MEMORY.md"
DEFAULT_LEAD = PROJECT_ROOT / "data" / "lead_resolution.json"
DEFAULT_RESULTS = PROJECT_ROOT / "logs" / "specialist_test_results.json"
DEFAULT_PROVISIONAL = PROJECT_ROOT / "data" / "provisional_records.json"

SECTION_HEADING = "## Session Records"
PLACEHOLDER = "No temporary campaign records exist for this new game yet."
MAX_RECORDS = 6
CATEGORY_HEADINGS = {
    "durable_fact": "Durable Facts",
    "active_thread": "Active Threads",
    "pending_commitment": "Pending Commitments",
    "unresolved_question": "Unresolved Questions",
    "expiring_fact": "Expiring Facts",
    "provisional_assumption": "Provisional Assumptions",
}


def _load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        if default is not None:
            return default
        raise ValueError(f"Missing file: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read JSON file: {path}") from exc


def _load_recorder_model(registry_path: Path) -> dict[str, Any]:
    for model in _load_json(registry_path).get("models", []):
        if isinstance(model, dict) and model.get("name") == "recorder":
            if not model.get("system_prompt"):
                raise ValueError("The recorder model has no system_prompt")
            return model
    raise ValueError("data/models.json does not contain the 'recorder' model")


def gather_material(
    *,
    lead_path: Path,
    results_path: Path,
    provisional_path: Path,
    note: str | None,
) -> str:
    """Collect the turn material the recorder selects from."""
    parts: list[str] = []

    if lead_path.exists():
        lead = _load_json(lead_path)
        parts.append("Lead resolution:\n" + json.dumps(lead.get("resolution", {}), ensure_ascii=False, indent=1))

    if results_path.exists():
        results = _load_json(results_path)
        findings = [
            item["response"]
            for item in results.get("results", [])
            if item.get("status") == "success" and isinstance(item.get("response"), dict)
        ]
        if findings:
            parts.append("Specialist findings:\n" + json.dumps(findings, ensure_ascii=False, indent=1))

    if provisional_path.exists():
        provisional = [
            {"id": r["id"], "assumption": r.get("assumption"), "confidence": r.get("confidence"), "scope": r.get("scope")}
            for r in _load_json(provisional_path).get("records", [])
            if r.get("promotion_status") == "not_promoted" and r.get("status") == "provisional"
        ]
        if provisional:
            parts.append("Provisional assumptions:\n" + json.dumps(provisional, ensure_ascii=False, indent=1))

    if note and note.strip():
        parts.append("Player or GM note:\n" + note.strip())

    return "\n\n".join(parts)


def _parse_records(response: str) -> list[dict[str, str]]:
    decoder = json.JSONDecoder()
    payload: dict[str, Any] | None = None
    for index, character in enumerate(response):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(response[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "records" in value:
            payload = value
            break
    if payload is None:
        raise ValueError("The recorder did not return a JSON object with records")

    records = payload["records"]
    if not isinstance(records, list):
        raise ValueError("records must be an array")

    validated: list[dict[str, str]] = []
    for item in records[:MAX_RECORDS]:
        if not isinstance(item, dict):
            raise ValueError("Each record must be an object")
        category = item.get("category")
        if category not in CATEGORY_HEADINGS:
            raise ValueError(f"category must be one of {sorted(CATEGORY_HEADINGS)}")
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Each record needs non-empty text")
        source = item.get("source") or "unspecified"
        validated.append({"category": category, "text": " ".join(text.split()), "source": str(source).strip()})
    return validated


def _render_block(turn_id: str, records: list[dict[str, str]]) -> str:
    recorded_at = datetime.now(timezone.utc).isoformat()
    lines = [
        f"<!-- recorder:{turn_id} -->",
        f"### Recorded Turn — {turn_id}",
        f"- recorded_at: {recorded_at}",
        "- promotion_status: pending",
    ]
    for category, heading in CATEGORY_HEADINGS.items():
        items = [r for r in records if r["category"] == category]
        if not items:
            continue
        lines.append("")
        lines.append(f"#### {heading}")
        for item in items:
            lines.append(f"- {item['text']} _(source: {item['source']})_")
    lines.append(f"<!-- /recorder:{turn_id} -->")
    return "\n".join(lines) + "\n"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
        temporary.write(text)
        temp_path = Path(temporary.name)
    try:
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def write_records(memory_path: Path, turn_id: str, records: list[dict[str, str]]) -> bool:
    """Append a turn block. Returns False if the turn was already recorded."""
    text = memory_path.read_text(encoding="utf-8") if memory_path.exists() else "# Temporary Campaign Memory\n\n"
    if f"<!-- recorder:{turn_id} -->" in text:
        return False

    text = text.replace(PLACEHOLDER, "").rstrip() + "\n"
    if SECTION_HEADING not in text:
        text += f"\n{SECTION_HEADING}\n"
    text += "\n" + _render_block(turn_id, records)
    _atomic_write(memory_path, text)
    return True


def record_turn(
    turn_id: str,
    *,
    note: str | None = None,
    registry_path: Path = DEFAULT_REGISTRY,
    memory_path: Path = DEFAULT_MEMORY,
    lead_path: Path = DEFAULT_LEAD,
    results_path: Path = DEFAULT_RESULTS,
    provisional_path: Path = DEFAULT_PROVISIONAL,
) -> dict[str, Any]:
    if not turn_id.strip() or any(c.isspace() for c in turn_id):
        raise ValueError("turn_id must be a non-empty string without spaces")

    if memory_path.exists() and f"<!-- recorder:{turn_id} -->" in memory_path.read_text(encoding="utf-8"):
        return {"turn_id": turn_id, "status": "skipped_already_recorded", "records": []}

    recorder = _load_recorder_model(registry_path)
    material = gather_material(
        lead_path=lead_path,
        results_path=results_path,
        provisional_path=provisional_path,
        note=note,
    )
    if not material.strip():
        raise ValueError("No turn material found to record")

    response = AIClient().call(
        recorder["system_prompt"],
        f"Turn id: {turn_id}\n\n{material}\n\nReturn only the JSON object described in your instructions.",
    )
    records = _parse_records(response)

    if records:
        written = write_records(memory_path, turn_id, records)
        status = "recorded" if written else "skipped_already_recorded"
    else:
        status = "nothing_important"
    return {"turn_id": turn_id, "status": status, "records": records}


POSITION_HEADING = "## Current Session Position"
PHASES = [
    "Early Morning", "Morning", "Late Morning", "Midday", "Mid Afternoon",
    "Late Afternoon", "Evening", "Night", "Midnight",
]


def read_session_position(memory_path: Path) -> dict[str, Any] | None:
    """Return {"day": int, "phase": str} from TEMP_MEMORY.md, or None if not initialized."""
    if not memory_path.exists():
        return None
    text = memory_path.read_text(encoding="utf-8")
    if POSITION_HEADING not in text:
        return None
    body = text.split(POSITION_HEADING, 1)[1].split("\n## ", 1)[0]
    day_match = re.search(r"^day:\s*(\d+)\s*$", body, re.MULTILINE)
    phase_match = re.search(r"^phase:\s*(.+?)\s*$", body, re.MULTILINE)
    if not day_match or not phase_match or phase_match.group(1) not in PHASES:
        return None
    return {"day": int(day_match.group(1)), "phase": phase_match.group(1)}


def update_session_position(memory_path: Path, day: int, phase: str) -> dict[str, Any]:
    """Recorder-owned update of the Current Session Position. Adds the section if missing."""
    if not isinstance(day, int) or day < 0:
        raise ValueError("day must be a non-negative integer")
    if phase not in PHASES:
        raise ValueError(f"phase must be one of {PHASES}")

    text = memory_path.read_text(encoding="utf-8") if memory_path.exists() else "# Temporary Campaign Memory\n\n"
    block = f"{POSITION_HEADING}\n\nday: {day}\nphase: {phase}\n"
    if POSITION_HEADING in text:
        head, rest = text.split(POSITION_HEADING, 1)
        following = re.search(r"\n## ", rest)
        tail = rest[following.start():] if following else ""
        text = head + block + tail
    else:
        text = text.replace(PLACEHOLDER, "").rstrip() + "\n\n" + block
    _atomic_write(memory_path, text if text.endswith("\n") else text + "\n")
    return {"day": day, "phase": phase}


def main() -> None:
    parser = argparse.ArgumentParser(description="Record important temporary session facts")
    parser.add_argument("--turn-id", required=True, help="Unique id for this turn, e.g. turn-004")
    parser.add_argument("--note", default=None, help="Optional extra note to consider")
    parser.add_argument("--memory", default=str(DEFAULT_MEMORY))
    args = parser.parse_args()

    result = record_turn(args.turn_id, note=args.note, memory_path=Path(args.memory))
    print(json.dumps({"turn_id": result["turn_id"], "status": result["status"], "count": len(result["records"])}, indent=2))


if __name__ == "__main__":
    main()
