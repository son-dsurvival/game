"""Admin Agent: answer OOC questions, find problems, and propose rules from specialist findings.

Analysis only. This script never edits campaign Markdown, models.json, or any other
campaign file. Every proposal is saved with status "pending_approval" for the
Admin Editor (a separate, player-approved step).

Pipeline:
1. Run the specialists on the question (in-game/specialists.py), or reuse a results file.
2. Send the compact specialist findings and the question to the admin_agent model.
3. Validate the reply and append it to data/admin_proposals.json.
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
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ai_client import AIClient


PROJECT_ROOT = _GAME_ROOT
DEFAULT_REGISTRY = PROJECT_ROOT / "data" / "models.json"
DEFAULT_RESULTS = PROJECT_ROOT / "data" / "admin_specialist_results.json"
DEFAULT_PROPOSALS = PROJECT_ROOT / "data" / "admin_proposals.json"
SPECIALIST_RUNNER = PROJECT_ROOT / "in-game" / "specialists.py"
MAX_PROBLEMS = 5
MAX_RULES = 3


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read JSON file: {path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return data


def _load_admin_model(registry_path: Path) -> dict[str, Any]:
    for model in _load_json(registry_path).get("models", []):
        if isinstance(model, dict) and model.get("name") == "admin_agent":
            if not model.get("system_prompt"):
                raise ValueError("The admin_agent model has no system_prompt")
            return model
    raise ValueError("data/models.json does not contain the 'admin_agent' model")


def run_specialists(question: str, results_path: Path, only: list[str] | None) -> None:
    """Run the specialists on the question by calling the existing test runner."""
    command = [
        sys.executable,
        str(SPECIALIST_RUNNER),
        "--prompt",
        question,
        "--results",
        str(results_path),
    ]
    if only:
        command += ["--only", *only]
    subprocess.run(command, cwd=PROJECT_ROOT, check=True)


def _findings(results_path: Path) -> tuple[str, list[dict[str, Any]]]:
    data = _load_json(results_path)
    findings = [
        item["response"]
        for item in data.get("results", [])
        if item.get("status") == "success" and isinstance(item.get("response"), dict)
    ]
    if not findings:
        raise ValueError("The specialist results contain no successful findings")
    return str(data.get("user_prompt", "")), findings


def _string_list(value: Any, field: str, limit: int) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{field} must be a string array")
    return [item.strip() for item in value if item.strip()][:limit]


def _validate(payload: dict[str, Any]) -> dict[str, Any]:
    answer = payload.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("answer must be a non-empty string")

    problems_raw = payload.get("problems") or []
    if not isinstance(problems_raw, list):
        raise ValueError("problems must be an array")
    problems = []
    for item in problems_raw[:MAX_PROBLEMS]:
        if not isinstance(item, dict):
            raise ValueError("Each problem must be an object")
        problems.append(
            {
                "issue": str(item.get("issue", "")).strip(),
                "evidence": str(item.get("evidence", "")).strip(),
                "proposed_fix": str(item.get("proposed_fix", "")).strip(),
            }
        )

    rules_raw = payload.get("proposed_rules") or []
    if not isinstance(rules_raw, list):
        raise ValueError("proposed_rules must be an array")
    rules = []
    for item in rules_raw[:MAX_RULES]:
        if not isinstance(item, dict):
            raise ValueError("Each proposed rule must be an object")
        rules.append(
            {
                "rule": str(item.get("rule", "")).strip(),
                "scope": str(item.get("scope", "")).strip(),
                "basis": str(item.get("basis", "")).strip(),
            }
        )

    return {
        "answer": answer.strip(),
        "problems": problems,
        "proposed_rules": rules,
        "missing": _string_list(payload.get("missing"), "missing", 5),
    }


def _parse(response: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    for index, character in enumerate(response):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(response[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "answer" in value:
            return _validate(value)
    raise ValueError("The admin agent did not return a JSON answer")


def _append_proposal(path: Path, entry: dict[str, Any]) -> str:
    store: dict[str, Any] = {"version": 1, "proposals": []}
    if path.exists():
        store = _load_json(path)
        if not isinstance(store.get("proposals"), list):
            raise ValueError(f"admin_proposals.json must contain a 'proposals' array: {path}")
    proposal_id = f"AP-{len(store['proposals']) + 1:04d}"
    store["proposals"].append({"id": proposal_id, **entry})

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
        temporary.write(json.dumps(store, indent=2, ensure_ascii=False) + "\n")
        temp_path = Path(temporary.name)
    try:
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()
    return proposal_id


def ask_admin(
    question: str,
    *,
    registry_path: Path = DEFAULT_REGISTRY,
    results_path: Path = DEFAULT_RESULTS,
    proposals_path: Path = DEFAULT_PROPOSALS,
    reuse_results: bool = False,
    only: list[str] | None = None,
) -> dict[str, Any]:
    if not question.strip():
        raise ValueError("question must not be empty")

    admin = _load_admin_model(registry_path)
    if not reuse_results:
        run_specialists(question, results_path, only)
    _, findings = _findings(results_path)

    prompt = (
        f"Player question:\n{question.strip()}\n\n"
        "Specialist findings:\n"
        + json.dumps(findings, ensure_ascii=False, indent=1)
        + "\n\nReturn only the JSON object described in your instructions."
    )
    parsed = _parse(AIClient().call(admin["system_prompt"], prompt))

    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "question": question.strip(),
        "specialists_used": [item.get("specialist") for item in findings],
        "status": "pending_approval",
        "approval_required": True,
        **parsed,
    }
    entry["id"] = _append_proposal(proposals_path, entry)
    return entry


def main() -> None:
    parser = argparse.ArgumentParser(description="Ask the Admin Agent an OOC question")
    parser.add_argument("--question", required=True)
    parser.add_argument("--only", nargs="+", help="Run only these specialists")
    parser.add_argument("--reuse-results", action="store_true", help="Use the existing specialist results file")
    args = parser.parse_args()

    entry = ask_admin(args.question, reuse_results=args.reuse_results, only=args.only)
    print(json.dumps({
        "id": entry["id"],
        "answer": entry["answer"],
        "problems": len(entry["problems"]),
        "proposed_rules": len(entry["proposed_rules"]),
        "status": entry["status"],
    }, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
