"""Run a selected set of specialists against specialist-specific evidence.

The runner accepts a user prompt and an assignment object with this shape:

{
  "specialist": ["rules", "perception"],
  "evidence": {
    "rules": [{"source": "game rules.md:10", "summary": "..."}],
    "perception": [{"source": "status sheet.md:20", "summary": "..."}]
  }
}

Evidence is frozen before this script starts. This script does not refresh the
Markdown index or build evidence; it only runs the requested specialists.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys as _sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_GAME_ROOT = Path(__file__).resolve().parents[1]
for _folder in (_GAME_ROOT, _GAME_ROOT / "in-game"):
    if str(_folder) not in _sys.path:
        _sys.path.insert(0, str(_folder))

from ai_client import AIClient


PROJECT_ROOT = _GAME_ROOT
DEFAULT_REGISTRY = PROJECT_ROOT / "data" / "models.json"
DEFAULT_EVIDENCE = PROJECT_ROOT / "data" / "evidence_bundles.json"
DEFAULT_RESULTS = PROJECT_ROOT / "logs" / "specialist_results.json"
OUTPUT_FORMAT_VERSION = 3
NON_SPECIALIST_MODELS = {
    "create",
    "lead_resolver",
    "assumption_wizard",
    "recorder",
    "narrator",
    "admin_agent",
    "admin_editor",
    "controller",
}
MAX_EVIDENCE_ITEMS = 8
EVIDENCE_SUMMARY_CHARS = 300

SPECIALIST_OUTPUT_CHARTER = """
Output only one compact JSON object with exactly these fields:
{
  "specialist": "specialist name",
  "finding": "one concise sentence stating the main result",
  "evidence": ["up to 3 short evidence items"],
  "risks": ["up to 3 short risk items"],
  "missing": ["up to 3 missing-information items"],
  "recommendation": "one concise next step, or null"
}
Rules: maximum 120 words; no preamble; no Markdown; use only the supplied
prompt and evidence; do not invent facts; do not change game state. Use [] or
null when a field is not applicable.
"""


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read JSON file: {path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return data


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
        temporary.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        temporary_path = Path(temporary.name)
    try:
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def load_specialists(path: Path) -> dict[str, dict[str, Any]]:
    models = _load_json(path).get("models")
    if not isinstance(models, list):
        raise ValueError("Specialist registry must contain a 'models' array")

    result: dict[str, dict[str, Any]] = {}
    for model in models:
        if not isinstance(model, dict):
            continue
        name = model.get("name")
        if name in NON_SPECIALIST_MODELS:
            continue
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Every specialist needs a non-empty name")
        if not isinstance(model.get("system_prompt"), str) or not model["system_prompt"].strip():
            raise ValueError(f"Specialist {name!r} needs a non-empty system_prompt")
        if name in result:
            raise ValueError(f"Duplicate specialist name: {name}")
        result[name] = model
    return result


def _source_and_summary(item: Any) -> dict[str, str]:
    if isinstance(item, str):
        return {"source": "unspecified", "summary": item[:EVIDENCE_SUMMARY_CHARS]}
    if not isinstance(item, dict):
        raise ValueError("Each evidence item must be an object or string")

    source = item.get("source")
    if not source:
        path = item.get("path", "unknown")
        line = item.get("line", "?")
        heading = item.get("heading", item.get("title", ""))
        source = f"{path}:{line} {heading}".strip()
    summary = item.get("summary", item.get("content", ""))
    return {"source": str(source), "summary": str(summary)[:EVIDENCE_SUMMARY_CHARS]}


def _normalise_evidence(raw: Any, names: list[str]) -> dict[str, list[dict[str, str]]]:
    if raw is None:
        raw = {}

    if isinstance(raw, dict):
        evidence: dict[str, list[dict[str, str]]] = {}
        for name in names:
            values = raw.get(name, [])
            if not isinstance(values, list):
                raise ValueError(f"Evidence for specialist {name!r} must be a list")
            evidence[name] = [_source_and_summary(item) for item in values[:MAX_EVIDENCE_ITEMS]]
        unknown = set(raw) - set(names)
        if unknown:
            raise ValueError(f"Evidence was supplied for unselected specialists: {sorted(unknown)}")
        return evidence

    if isinstance(raw, list):
        # Accept either one evidence list per selected specialist, or bundle objects
        # containing a specialist/name field.
        if len(raw) == len(names) and all(isinstance(item, list) for item in raw):
            return {
                name: [_source_and_summary(item) for item in values[:MAX_EVIDENCE_ITEMS]]
                for name, values in zip(names, raw)
            }
        evidence = {name: [] for name in names}
        for bundle in raw:
            if not isinstance(bundle, dict):
                raise ValueError("Evidence bundles must be objects")
            name = bundle.get("specialist", bundle.get("name"))
            if name not in evidence:
                raise ValueError(f"Evidence bundle is for an unselected specialist: {name!r}")
            values = bundle.get("evidence", [])
            if not isinstance(values, list):
                raise ValueError(f"Evidence bundle for {name!r} must contain an evidence list")
            evidence[name] = [_source_and_summary(item) for item in values[:MAX_EVIDENCE_ITEMS]]
        return evidence

    raise ValueError("'evidence' must be an object or list")


def load_assignment(path: Path) -> dict[str, Any]:
    assignment = _load_json(path)
    names = assignment.get("specialist")
    if not isinstance(names, list) or not names or not all(isinstance(name, str) and name.strip() for name in names):
        raise ValueError("assignment.specialist must be a non-empty string array")
    if len(set(names)) != len(names):
        raise ValueError("assignment.specialist must not contain duplicates")
    return {"specialist": [name.strip() for name in names], "evidence": assignment.get("evidence", {})}


def _assignment_from_evidence(path: Path, only: list[str] | None) -> dict[str, Any]:
    data = _load_json(path)
    bundles = data.get("specialists", [])
    if not isinstance(bundles, list):
        raise ValueError("Evidence file must contain a 'specialists' array")
    selected = only or [item.get("name") for item in bundles if isinstance(item, dict) and item.get("name")]
    evidence = {
        item.get("name"): item.get("evidence", [])
        for item in bundles
        if isinstance(item, dict) and item.get("name") in selected
    }
    return {"specialist": selected, "evidence": evidence}


def _extract_json(response: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    for index, character in enumerate(response):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(response[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("Specialist did not return a JSON object")


def _as_short_list(value: Any, field_name: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{field_name} must be a string array")
    return [item.strip() for item in value if item.strip()][:3]


def _compact_response(response: str, specialist_name: str) -> dict[str, Any]:
    payload = _extract_json(response)
    finding = payload.get("finding")
    if not isinstance(finding, str) or not finding.strip():
        raise ValueError("Specialist response requires a non-empty finding")
    recommendation = payload.get("recommendation")
    if recommendation is not None and not isinstance(recommendation, str):
        raise ValueError("recommendation must be a string or null")
    return {
        "specialist": specialist_name,
        "finding": finding.strip(),
        "evidence": _as_short_list(payload.get("evidence"), "evidence"),
        "risks": _as_short_list(payload.get("risks"), "risks"),
        "missing": _as_short_list(payload.get("missing"), "missing"),
        "recommendation": recommendation.strip() if recommendation else None,
    }


def _fingerprint(user_prompt: str, assignment: dict[str, Any], registry_path: Path) -> str:
    payload = {
        "prompt": user_prompt,
        "assignment": assignment,
        "registry": str(registry_path.resolve()),
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _write_results(
    results_path: Path,
    *,
    registry_path: Path,
    evidence_path: Path | None,
    user_prompt: str,
    assignment: dict[str, Any],
    results: list[dict[str, Any]],
    operation_id: str | None,
    turn_id: str | None,
    fingerprint: str,
) -> None:
    _atomic_write(
        results_path,
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "operation_id": operation_id,
            "turn_id": turn_id,
            "registry": str(registry_path),
            "evidence": str(evidence_path) if evidence_path else None,
            "assignment": assignment,
            "user_prompt": user_prompt,
            "output_format_version": OUTPUT_FORMAT_VERSION,
            "request_fingerprint": fingerprint,
            "results": results,
        },
    )


def run_specialists(
    user_prompt: str,
    assignment: dict[str, Any],
    *,
    registry_path: Path = DEFAULT_REGISTRY,
    evidence_path: Path | None = None,
    results_path: Path = DEFAULT_RESULTS,
    operation_id: str | None = None,
    turn_id: str | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    if not isinstance(user_prompt, str) or not user_prompt.strip():
        raise ValueError("user_prompt must be a non-empty string")
    if not isinstance(assignment, dict):
        raise ValueError("assignment must be an object")

    names = assignment.get("specialist")
    if not isinstance(names, list) or not names or not all(isinstance(name, str) for name in names):
        raise ValueError("assignment.specialist must be a non-empty string array")
    if len(set(names)) != len(names):
        raise ValueError("assignment.specialist must not contain duplicates")

    available = load_specialists(registry_path)
    unknown = sorted(set(names) - set(available))
    if unknown:
        raise ValueError(f"Unknown or non-specialist names requested: {unknown}")

    evidence = _normalise_evidence(assignment.get("evidence", {}), names)
    normalized_assignment = {"specialist": names, "evidence": evidence}
    fingerprint = _fingerprint(user_prompt, normalized_assignment, registry_path)

    results: list[dict[str, Any]] = []
    completed: dict[str, dict[str, Any]] = {}
    if resume and results_path.exists():
        previous = _load_json(results_path)
        if previous.get("request_fingerprint") != fingerprint:
            raise ValueError("Cannot resume: the prompt, specialists or evidence changed")
        for item in previous.get("results", []):
            if item.get("status") == "success" and item.get("name") in names:
                completed[item["name"]] = item
        results = [completed[name] for name in names if name in completed]

    client = AIClient()
    for name in names:
        if name in completed:
            continue

        specialist = available[name]
        excerpts = evidence[name]
        result: dict[str, Any] = {
            "name": name,
            "scope": specialist.get("scope"),
            "character": specialist.get("character"),
            "status": "success",
            "evidence_sources": [item["source"] for item in excerpts],
            "evidence_count": len(excerpts),
            "response": None,
            "error": None,
        }
        try:
            lines = [
                f"Specialist: {name}",
                f"Scope: {specialist.get('scope', 'unspecified')}",
                f"Use: {specialist.get('use', 'unspecified')}",
                build_user_message(user_prompt, excerpts),
            ]
            response_text = client.call(
                specialist["system_prompt"] + "\n" + SPECIALIST_OUTPUT_CHARTER,
                "\n\n".join(lines),
            )
            result["response"] = _compact_response(response_text, name)
        except Exception as exc:
            result["status"] = "error"
            result["error"] = {"type": type(exc).__name__, "message": str(exc)}

        results.append(result)
        _write_results(
            results_path,
            registry_path=registry_path,
            evidence_path=evidence_path,
            user_prompt=user_prompt,
            assignment=normalized_assignment,
            results=results,
            operation_id=operation_id,
            turn_id=turn_id,
            fingerprint=fingerprint,
        )

    return _load_json(results_path)


def build_user_message(user_prompt: str, excerpts: list[dict[str, str]]) -> str:
    if not excerpts:
        return f"User request:\n{user_prompt}\n\nScoped evidence: none supplied."
    lines = [f"{number}. [{item['source']}] {item['summary']}" for number, item in enumerate(excerpts, 1)]
    return f"User request:\n{user_prompt}\n\nScoped evidence:\n" + "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run selected specialists with specialist-specific evidence")
    parser.add_argument("--prompt", required=True, help="User request to analyze")
    parser.add_argument("--assignment", help="JSON file containing specialist and evidence fields")
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    parser.add_argument("--evidence", default=str(DEFAULT_EVIDENCE), help="Legacy evidence bundle file")
    parser.add_argument("--results", default=str(DEFAULT_RESULTS))
    parser.add_argument("--only", nargs="+", help="Legacy specialist-name selection")
    parser.add_argument("--operation-id")
    parser.add_argument("--turn-id")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    registry_path = Path(args.registry)
    evidence_path = Path(args.evidence) if args.evidence else None
    if args.assignment:
        assignment = load_assignment(Path(args.assignment))
    else:
        if not evidence_path:
            raise SystemExit("Either --assignment or --evidence is required")
        assignment = _assignment_from_evidence(evidence_path, args.only)

    output = run_specialists(
        args.prompt,
        assignment,
        registry_path=registry_path,
        evidence_path=evidence_path,
        results_path=Path(args.results),
        operation_id=args.operation_id,
        turn_id=args.turn_id,
        resume=args.resume,
    )
    successes = sum(item.get("status") == "success" for item in output.get("results", []))
    print(json.dumps({"specialists": len(output.get("results", [])), "successes": successes, "results": args.results}, indent=2))


if __name__ == "__main__":
    main()
