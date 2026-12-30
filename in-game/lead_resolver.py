"""Lead Resolver: reconcile specialist findings into one short result with numeric values.

Pipeline position:
evidence_bundle.py -> test_specialists.py (specialists) -> lead_resolver.py

The d20 is rolled by in-game/dice.py. The model estimates stat, modifier, skill, and
task values from the findings and character sheets. The code computes:
    action_value = stat_value + modifier_total + skill_value + d20
    result       = action_value - task_value

Output: data/lead_resolution.json (also printed, concise).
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
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ai_client import AIClient
from dice import roll_d20


PROJECT_ROOT = _GAME_ROOT
DEFAULT_REGISTRY = PROJECT_ROOT / "data" / "models.json"
DEFAULT_RESULTS = PROJECT_ROOT / "logs" / "specialist_test_results.json"
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "lead_resolution.json"
MARKDOWN_DIR = PROJECT_ROOT / "data" / "markdown_files"
STATUS_SHEET = MARKDOWN_DIR / "status sheet.md"
MAX_OPEN_QUESTIONS = 2
DECISIONS = {"resolved", "unresolved", "needs_player_input"}
NUMBER_RANGES = {
    "stat_value": (0, 30),
    "modifier_total": (-10, 10),
    "skill_value": (0, 20),
    "task_value": (0, 60),
}
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read JSON file: {path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return data


def _load_lead_model(registry_path: Path) -> dict[str, Any]:
    for model in _load_json(registry_path).get("models", []):
        if isinstance(model, dict) and model.get("name") == "lead_resolver":
            if not model.get("system_prompt"):
                raise ValueError("The lead_resolver model has no system_prompt")
            return model
    raise ValueError("data/models.json does not contain the 'lead_resolver' model")


def _subsection(text: str, parent: str, child: str, max_chars: int) -> str:
    """Body of `child` heading that sits under the `parent` heading."""
    lines = text.splitlines()
    parent_level = None
    for index, line in enumerate(lines):
        match = HEADING_RE.match(line)
        if not match:
            continue
        level, title = len(match.group(1)), match.group(2).strip()
        if parent_level is None:
            if title == parent:
                parent_level = level
            continue
        if level <= parent_level:
            break
        if title == child:
            body = []
            for following in lines[index + 1:]:
                heading = HEADING_RE.match(following)
                if heading and len(heading.group(1)) <= level:
                    break
                cleaned = COMMENT_RE.sub("", following).strip()
                if cleaned:
                    body.append(cleaned)
            return " ".join(body)[:max_chars]
    return ""


def character_numbers_reference() -> str:
    """Stats and modifiers for any characters currently in the status sheet."""
    if not STATUS_SHEET.exists():
        return "none supplied"
    text = STATUS_SHEET.read_text(encoding="utf-8")
    character_titles = [
        match.group(2).strip()
        for match in HEADING_RE.finditer(text)
        if len(match.group(1)) == 1 and match.group(2).strip() != "Character Status"
    ]
    parts = []
    for character in character_titles:
        for child in ("Stats", "Stat Modifiers", "Effect Modifiers"):
            body = _subsection(text, character, child, 700)
            if body:
                parts.append(f"[{character} / {child}] {body}")
    return "\n".join(parts) or "none supplied"


def _specialist_findings(results_path: Path) -> tuple[str, list[dict[str, Any]]]:
    data = _load_json(results_path)
    findings = []
    for item in data.get("results", []):
        response = item.get("response")
        if item.get("status") == "success" and isinstance(response, dict):
            findings.append(
                {
                    "specialist": response.get("specialist", item.get("name")),
                    "finding": response.get("finding"),
                    "recommendation": response.get("recommendation"),
                }
            )
    return str(data.get("user_prompt", "")), findings


def _parse_resolution(response: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    for index, character in enumerate(response):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(response[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "final_result" in value:
            return value
    raise ValueError("The lead resolver did not return a JSON result")


def _validate_text(value: dict[str, Any]) -> tuple[str, str, list[str]]:
    final_result = value.get("final_result")
    if not isinstance(final_result, str) or not final_result.strip():
        raise ValueError("final_result must be a non-empty string")
    decision = value.get("decision")
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {sorted(DECISIONS)}")
    questions = value.get("open_questions") or []
    if not isinstance(questions, list) or not all(isinstance(q, str) for q in questions):
        raise ValueError("open_questions must be a string array")
    return final_result.strip(), decision, [q.strip() for q in questions if q.strip()][:MAX_OPEN_QUESTIONS]


def _validate_numbers(value: dict[str, Any]) -> dict[str, int | str]:
    numbers = value.get("numbers")
    if not isinstance(numbers, dict):
        raise ValueError("numbers must be an object")
    checked: dict[str, int | str] = {}
    for name, (low, high) in NUMBER_RANGES.items():
        raw = numbers.get(name)
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise ValueError(f"{name} must be an integer")
        if not low <= raw <= high:
            raise ValueError(f"{name} is outside the allowed range {low}..{high}")
        checked[name] = raw
    basis = numbers.get("basis")
    if not isinstance(basis, str) or not basis.strip():
        raise ValueError("numbers.basis must be a non-empty string")
    checked["basis"] = basis.strip()
    return checked


def compute_numbers(estimates: dict[str, int | str], d20: int) -> dict[str, int | str]:
    """Code, not the model, does the arithmetic."""
    action_value = estimates["stat_value"] + estimates["modifier_total"] + estimates["skill_value"] + d20
    result = action_value - estimates["task_value"]
    return {
        "d20": d20,
        "stat_value": estimates["stat_value"],
        "modifier_total": estimates["modifier_total"],
        "skill_value": estimates["skill_value"],
        "action_value": action_value,
        "task_value": estimates["task_value"],
        "result": result,
        "basis": estimates["basis"],
    }


def resolve(
    *,
    registry_path: Path = DEFAULT_REGISTRY,
    results_path: Path = DEFAULT_RESULTS,
    output_path: Path = DEFAULT_OUTPUT,
    roll: int | None = None,
) -> dict[str, Any]:
    lead = _load_lead_model(registry_path)
    user_prompt, findings = _specialist_findings(results_path)
    if not findings:
        raise ValueError("The results file has no successful specialist findings")

    d20 = roll if roll is not None else roll_d20()
    if not 1 <= d20 <= 20:
        raise ValueError("d20 must be between 1 and 20")

    prompt = (
        f"User request:\n{user_prompt}\n\n"
        "Specialist findings:\n"
        + json.dumps(findings, ensure_ascii=False, indent=1)
        + "\n\nCharacter sheets:\n"
        + character_numbers_reference()
        + f"\n\nThe d20 has already been rolled: {d20}. Do not change it.\n"
        "Estimate stat_value (the acting character's relevant stat), modifier_total (sum of "
        "relevant stat and effect modifiers), skill_value (0 if no skill applies), and task_value "
        "(the difficulty or opponent Reaction Total). Use only the sheets and findings. "
        "Return only the JSON object described in your instructions."
    )
    parsed = _parse_resolution(AIClient().call(lead["system_prompt"], prompt))
    final_result, decision, questions = _validate_text(parsed)
    numbers = compute_numbers(_validate_numbers(parsed), d20)

    result = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "user_request": user_prompt,
        "specialists_used": [finding["specialist"] for finding in findings],
        "resolution": {
            "final_result": final_result,
            "decision": decision,
            "open_questions": questions,
            "numbers": numbers,
        },
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Reconcile specialist findings with numeric values")
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    parser.add_argument("--results", default=str(DEFAULT_RESULTS))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args()
    result = resolve(
        registry_path=Path(args.registry),
        results_path=Path(args.results),
        output_path=Path(args.output),
    )
    print(json.dumps(result["resolution"], indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
