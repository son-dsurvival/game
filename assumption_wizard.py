"""Assumption and Initialization Wizard.

Fills a gap (a missing mechanism or starting value) with a bounded, believable
PROVISIONAL assumption. It never writes to campaign Markdown or to the
specialist registry, and a provisional record is never permanent canon.

Workflow:
1. Refuse unless the player authorized delegation (--authorize, i.e. "you decide").
2. Retrieve evidence for the gap from data/markdown_headers.json.
3. Ask the assumption_wizard model for a bounded assumption.
4. Store the result in data/provisional_records.json with status and review data.
5. Flag gaps that recur so Create and the Admin Agent can audit them.
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_IN_GAME = _Path(__file__).resolve().parent / "in-game"
if str(_IN_GAME) not in _sys.path:
    _sys.path.insert(0, str(_IN_GAME))

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ai_client import AIClient
from evidence_bundle import _specialist_evidence

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_REGISTRY = PROJECT_ROOT / "data" / "models.json"
DEFAULT_INDEX = PROJECT_ROOT / "data" / "markdown_headers.json"
DEFAULT_RECORDS = PROJECT_ROOT / "data" / "provisional_records.json"
REPEAT_AUDIT_THRESHOLD = 3
STATUSES = {"provisional", "existing_rule_applies", "insufficient_basis"}
CONFIDENCE = {"low", "medium", "high"}


def _load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        if default is not None:
            return default
        raise ValueError(f"Missing file: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read JSON file: {path}") from exc


def _load_wizard_model(registry_path: Path) -> dict[str, Any]:
    for model in _load_json(registry_path).get("models", []):
        if isinstance(model, dict) and model.get("name") == "assumption_wizard":
            if not model.get("system_prompt"):
                raise ValueError("The assumption_wizard model has no system_prompt")
            return model
    raise ValueError("data/models.json does not contain the 'assumption_wizard' model")


def retrieve_gap_evidence(gap: str, index_path: Path, limit: int = 8) -> list[dict[str, Any]]:
    """Reuse the evidence bundle matcher to find sections relevant to the gap."""
    index = _load_json(index_path)
    sections = [
        {**section, "path": file_entry["path"]}
        for file_entry in index.get("files", [])
        for section in file_entry.get("headers", [])
        if section.get("summary")
    ]
    bundle = _specialist_evidence(
        {"name": "assumption_gap", "use": gap, "system_prompt": ""},
        sections,
        limit=limit,
    )
    return bundle["evidence"]


def _parse_assumption(response: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    for index, character in enumerate(response):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(response[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "status" in value:
            return _validate(value)
    raise ValueError("The wizard did not return a JSON assumption")


def _validate(value: dict[str, Any]) -> dict[str, Any]:
    status = value.get("status")
    if status not in STATUSES:
        raise ValueError(f"status must be one of {sorted(STATUSES)}")
    confidence = value.get("confidence")
    if confidence not in CONFIDENCE:
        raise ValueError(f"confidence must be one of {sorted(CONFIDENCE)}")
    if status == "provisional":
        for field in ("assumption", "scope", "review_trigger"):
            if not isinstance(value.get(field), str) or not value[field].strip():
                raise ValueError(f"A provisional assumption requires {field}")
    for field in ("basis", "limitations"):
        items = value.get(field) or []
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            raise ValueError(f"{field} must be a string array")
    return {
        "status": status,
        "assumption": (value.get("assumption") or None),
        "basis": [item.strip() for item in value.get("basis") or []][:3],
        "limitations": [item.strip() for item in value.get("limitations") or []][:2],
        "confidence": confidence,
        "scope": (value.get("scope") or None),
        "review_trigger": (value.get("review_trigger") or None),
        "existing_rule": (value.get("existing_rule") or None),
    }


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _record_gap(records: dict[str, Any], gap: str) -> int:
    """Count how many times this gap has been filled; return the new use count."""
    key = _normalize(gap)
    for record in records["records"]:
        if record["gap_key"] == key:
            record["uses"] += 1
            return record["uses"]
    return 1


def fill_gap(
    gap: str,
    *,
    authorized: bool,
    character: str | None = None,
    registry_path: Path = DEFAULT_REGISTRY,
    index_path: Path = DEFAULT_INDEX,
    records_path: Path = DEFAULT_RECORDS,
) -> dict[str, Any]:
    if not authorized:
        raise PermissionError("The wizard runs only after the player authorizes delegation")
    if not gap.strip():
        raise ValueError("gap must describe the missing mechanism or starting value")

    lead_model = _load_wizard_model(registry_path)
    evidence = retrieve_gap_evidence(gap, index_path)
    evidence_text = "\n".join(
        f"- [{item['path']}:{item['line']} {item['heading']}] {item['summary'][:300]}"
        for item in evidence
    ) or "- none found"
    prompt = (
        f"Gap: {gap}\n"
        f"Character: {character or 'not specified'}\n\n"
        f"Evidence:\n{evidence_text}\n\n"
        "Return only the JSON object described in your instructions."
    )
    assumption = _parse_assumption(AIClient().call(lead_model["system_prompt"], prompt))

    records = _load_json(records_path, default={"version": 1, "records": []})
    uses = _record_gap(records, gap)
    record = {
        "id": f"PA-{len(records['records']) + 1:04d}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "gap": gap.strip(),
        "gap_key": _normalize(gap),
        "character": character,
        "promotion_status": "not_promoted",
        "approved_by_player": False,
        "uses": uses,
        "audit_required": uses >= REPEAT_AUDIT_THRESHOLD,
        "evidence_sources": [f"{item['path']}:{item['line']} {item['heading']}" for item in evidence],
        **assumption,
    }
    records["records"].append(record)
    records_path.parent.mkdir(parents=True, exist_ok=True)
    records_path.write_text(json.dumps(records, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description="Fill a gap with a provisional assumption")
    parser.add_argument("--gap", required=True, help="The missing mechanism or starting value")
    parser.add_argument("--character", default=None)
    parser.add_argument(
        "--authorize",
        action="store_true",
        help="Player has authorized delegation (e.g. 'you decide')",
    )
    args = parser.parse_args()
    record = fill_gap(args.gap, authorized=args.authorize, character=args.character)
    # ASCII-safe console output; the JSON file itself keeps Unicode.
    print(json.dumps(record, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
