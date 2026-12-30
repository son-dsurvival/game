"""Run every specialist on a user request, each with its own evidence bundle.

Pipeline position:
1. evidence_bundle.py refreshes the Markdown index and builds per-specialist evidence.
2. Each specialist receives the user request plus only its scoped evidence.
3. Compact specialist outputs are saved for lead_resolver.py.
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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ai_client import AIClient
from evidence_bundle import build_evidence_bundle


PROJECT_ROOT = _GAME_ROOT
DEFAULT_REGISTRY = PROJECT_ROOT / "data" / "models.json"
DEFAULT_EVIDENCE = PROJECT_ROOT / "data" / "evidence_bundles.json"
DEFAULT_RESULTS = PROJECT_ROOT / "logs" / "specialist_test_results.json"
OUTPUT_FORMAT_VERSION = 2
NON_SPECIALIST_MODELS = {"lead_resolver", "assumption_wizard", "recorder", "narrator", "admin_agent", "admin_editor"}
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
evidence; do not invent facts; do not change game state. Use [] or null when a
field is not applicable.
"""


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read JSON file: {path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return data


def load_specialists(path: Path) -> list[dict[str, Any]]:
    models = _load_json(path).get("models")
    if not isinstance(models, list):
        raise ValueError("Specialist registry must contain a 'models' array")

    valid: list[dict[str, Any]] = []
    for model in models:
        if not isinstance(model, dict):
            continue
        if model.get("name") in NON_SPECIALIST_MODELS:
            continue
        if not model.get("name") or not model.get("system_prompt"):
            raise ValueError("Every specialist needs a name and system_prompt")
        valid.append(model)
    return valid


def load_scoped_evidence(path: Path) -> dict[str, list[dict[str, str]]]:
    """Return each specialist's evidence excerpts, keyed by specialist name."""
    scoped: dict[str, list[dict[str, str]]] = {}
    for bundle in _load_json(path).get("specialists", []):
        excerpts = []
        for item in bundle.get("evidence", [])[:MAX_EVIDENCE_ITEMS]:
            excerpts.append(
                {
                    "source": f"{item.get('path')}:{item.get('line')} {item.get('heading')}",
                    "summary": str(item.get("summary", ""))[:EVIDENCE_SUMMARY_CHARS],
                }
            )
        scoped[bundle["name"]] = excerpts
    return scoped


def build_user_message(user_prompt: str, excerpts: list[dict[str, str]]) -> str:
    if not excerpts:
        return f"User request:\n{user_prompt}\n\nScoped evidence: none found."
    lines = [f"{number}. [{item['source']}] {item['summary']}" for number, item in enumerate(excerpts, 1)]
    return f"User request:\n{user_prompt}\n\nScoped evidence:\n" + "\n".join(lines)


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


def run_tests(
    user_prompt: str,
    *,
    registry_path: Path = DEFAULT_REGISTRY,
    evidence_path: Path = DEFAULT_EVIDENCE,
    results_path: Path = DEFAULT_RESULTS,
    only: set[str] | None = None,
    resume: bool = False,
    refresh_evidence: bool = True,
    index_ai: bool = True,
) -> list[dict[str, Any]]:
    if not user_prompt.strip():
        raise ValueError("user_prompt must not be empty")

    if refresh_evidence:
        build_evidence_bundle(
            registry_path=registry_path,
            output_path=evidence_path,
            refresh=True,
            index_ai=index_ai,
        )
    scoped_evidence = load_scoped_evidence(evidence_path)

    specialists = load_specialists(registry_path)
    if only:
        specialists = [item for item in specialists if item["name"] in only]

    results: list[dict[str, Any]] = []
    completed_names: set[str] = set()
    if resume and results_path.exists():
        try:
            previous = _load_json(results_path)
            if (
                previous.get("user_prompt") == user_prompt
                and previous.get("output_format_version") == OUTPUT_FORMAT_VERSION
            ):
                results = [item for item in previous.get("results", []) if item.get("status") == "success"]
                completed_names = {item["name"] for item in results}
        except ValueError:
            pass

    client = AIClient()
    for specialist in specialists:
        name = specialist["name"]
        if name in completed_names:
            print(f"Skipping {name}; already succeeded.", flush=True)
            continue

        excerpts = scoped_evidence.get(name, [])
        print(f"Testing {name} with {len(excerpts)} evidence items...", flush=True)
        result: dict[str, Any] = {
            "name": name,
            "scope": specialist.get("scope"),
            "character": specialist.get("character"),
            "status": "success",
            "evidence_sources": [item["source"] for item in excerpts],
            "response": None,
            "error": None,
        }
        try:
            response_text = client.call(
                specialist["system_prompt"] + "\n" + SPECIALIST_OUTPUT_CHARTER,
                build_user_message(user_prompt, excerpts),
            )
            result["response"] = _compact_response(response_text, name)
            print(f"  {name}: success", flush=True)
        except Exception as exc:
            result["status"] = "error"
            result["error"] = {"type": type(exc).__name__, "message": str(exc)}
            print(f"  {name}: {type(exc).__name__}: {exc}", flush=True)
        results.append(result)
        _write_results(results_path, registry_path, evidence_path, user_prompt, results)

    return results


def _write_results(
    results_path: Path,
    registry_path: Path,
    evidence_path: Path,
    user_prompt: str,
    results: list[dict[str, Any]],
) -> None:
    results_path.parent.mkdir(parents=True, exist_ok=True)
    output = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "registry": str(registry_path),
        "evidence": str(evidence_path),
        "user_prompt": user_prompt,
        "output_format_version": OUTPUT_FORMAT_VERSION,
        "results": results,
    }
    results_path.write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run specialists on a request using their evidence bundles"
    )
    parser.add_argument("--prompt", required=True, help="User request to analyze")
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    parser.add_argument("--evidence", default=str(DEFAULT_EVIDENCE))
    parser.add_argument("--results", default=str(DEFAULT_RESULTS))
    parser.add_argument("--only", nargs="+", help="Optional specialist names")
    parser.add_argument("--resume", action="store_true", help="Skip specialists that already succeeded")
    parser.add_argument("--no-refresh", action="store_true", help="Reuse existing evidence bundles")
    parser.add_argument("--no-ai-index", action="store_true", help="Refresh evidence without AI summaries")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    results = run_tests(
        args.prompt,
        registry_path=Path(args.registry),
        evidence_path=Path(args.evidence),
        results_path=Path(args.results),
        only=set(args.only) if args.only else None,
        resume=args.resume,
        refresh_evidence=not args.no_refresh,
        index_ai=not args.no_ai_index,
    )
    successes = sum(item["status"] == "success" for item in results)
    print(f"Completed {successes}/{len(results)} specialist tests.")


if __name__ == "__main__":
    main()
