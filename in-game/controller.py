"""Head Game Controller for the campaign.

The Head Game Controller is the central coordinator. It:
- distinguishes out-of-world instructions from in-game actions;
- reads the current campaign records before making a decision;
- interprets the request mode from the command conventions and rules;
- selects one or more registered scripts dynamically;
- runs only read-only scripts automatically with --run;
- never writes campaign state directly; registered writing scripts require approval;
- gives the user a simple explanation of what happened or what is needed.

Usage:
    python in-game/controller.py "{show the current records}" --run
    python in-game/controller.py "the player checks the nearby room"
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
DATA = PROJECT_ROOT / "data"
REGISTRY = DATA / "tool_registry.json"
MODELS = DATA / "models.json"
REQUESTS = DATA / "tool_requests.json"
MARKDOWN_DIR = DATA / "markdown_files"
OUTPUT_LIMIT = 1500
STATE_LIMIT = 7000


# Current-state files only. game_state.json is a reset baseline, not live state.
STATE_JSON_FILES = (
    DATA / "history.json",
    DATA / "lead_resolution.json",
    DATA / "narration.json",
    DATA / "provisional_records.json",
    DATA / "admin_proposals.json",
    PROJECT_ROOT / "back-end" / "data" / "progression.json",
    PROJECT_ROOT / "back-end" / "data" / "outside_actions.json",
    PROJECT_ROOT / "back-end" / "data" / "growth_tracker.json",
)


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read {path.name}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return data


def _controller_prompt() -> str:
    for model in _load_json(MODELS).get("models", []):
        if model.get("name") == "controller":
            return model["system_prompt"]
    raise ValueError("data/models.json does not contain the 'controller' model")


def load_commands() -> dict[str, dict[str, Any]]:
    commands = _load_json(REGISTRY).get("commands")
    if not isinstance(commands, dict):
        raise ValueError("data/tool_registry.json must contain a 'commands' object")

    for key, command in commands.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Every registered command must have a non-empty string key")
        if not isinstance(command, dict):
            raise ValueError(f"Command {key!r} must be an object")
        script = command.get("script")
        if not isinstance(script, str) or not script.strip():
            raise ValueError(f"Command {key!r} must declare a script")
        script_path = (PROJECT_ROOT / script).resolve()
        try:
            script_path.relative_to(PROJECT_ROOT.resolve())
        except ValueError as exc:
            raise ValueError(f"Command {key!r} points outside the project: {script}") from exc
        if not script_path.is_file() or script_path.suffix != ".py":
            raise ValueError(f"Command {key!r} points to a missing Python script: {script}")
        if not isinstance(command.get("args"), list) or not all(
            isinstance(arg, str) for arg in command["args"]
        ):
            raise ValueError(f"Command {key!r} args must be a string array")
        if not isinstance(command.get("writes"), bool):
            raise ValueError(f"Command {key!r} writes must be boolean")
        if command.get("kind", "instruction") not in {"instruction", "game_action"}:
            raise ValueError(f"Command {key!r} has an invalid kind")
        if not isinstance(command.get("needs", []), list) or not all(
            isinstance(need, str) for need in command.get("needs", [])
        ):
            raise ValueError(f"Command {key!r} needs must be a string array")
    return commands


RECOVERY_ACTIONS = (
    "retry",
    "ask_player",
    "recheck_evidence",
    "use_assumption_wizard",
    "run_new_specialist",
    "replan",
    "safe_pause",
)


def choose_recovery(
    error_code: str,
    message: str = "",
    *,
    missing_inputs: list[str] | None = None,
    assumption_authorized: bool = False,
) -> str:
    """Choose the next action for the controller after a failed stage."""
    if missing_inputs:
        return "ask_player"
    if assumption_authorized and error_code in {"missing_information", "evidence_insufficient"}:
        return "use_assumption_wizard"

    text = message.casefold()
    specialist_gap = (
        error_code in {"specialist_required", "specialist_unavailable"}
        or any(term in text for term in (
            "unknown specialist", "missing specialist", "specialist required",
            "specialist unavailable", "coverage gap",
        ))
    )
    if specialist_gap:
        return "run_new_specialist"
    if error_code in {"evidence_insufficient", "stale_evidence"} or any(
        term in text for term in ("evidence", "markdown", "index")
    ):
        return "recheck_evidence"
    if error_code in {"process_start_failed", "timeout", "temporary_failure"}:
        return "retry"
    if error_code in {"invalid_plan", "unsupported_operation", "parameterized_command_not_supported"}:
        return "replan"
    return "safe_pause"


def determine_recovery(
    error: dict[str, Any],
    *,
    missing_inputs: list[str] | None = None,
    assumption_authorized: bool = False,
) -> dict[str, Any]:
    """Return the structured recovery decision sent back to the runtime."""
    action = choose_recovery(
        str(error.get("code", "script_failed")),
        str(error.get("message", "")),
        missing_inputs=missing_inputs,
        assumption_authorized=assumption_authorized,
    )
    return {
        "decided_by": "in-game/controller.py",
        "decision_required": True,
        "action": action,
        "available_actions": list(RECOVERY_ACTIONS),
        "error": error,
    }


SETUP_COMMANDS = {
    "/new-game",
    "/new-character",
    "/new-party-member",
    "/add",
    "/main",
    "/review",
    "/approve-reset",
    "/cancel-setup",
}
CLARIFICATION_TERMS = ("clarify", "clarification", "missing information", "open question")
DICE_TERMS = ("roll", "dice", "d20", "d100")
BACKEND_TERMS = ("off-screen", "off screen", "backend", "back-end", "autonomous action")


def classify_request(request: str) -> dict[str, str]:
    """Classify commands and ordinary in-world actions without a static pipeline."""
    text = request.strip()
    if len(text) >= 2 and text.startswith("{") and text.endswith("}"):
        return {"request_type": "instruction", "time_effect": "none", "text": text[1:-1].strip()}
    if text.startswith("/"):
        return {"request_type": "instruction", "time_effect": "none", "text": text}
    return {"request_type": "game_action", "time_effect": "may_advance", "text": text}


def request_mode(request: str) -> str:
    """Provide lightweight context while leaving tool selection to the controller."""
    request_info = classify_request(request)
    text = request_info["text"].strip().casefold()
    if text == "pause" and request.strip().startswith("{"):
        return "pause"
    if text == "resume" and request.strip().startswith("{"):
        return "resume"
    if text.startswith("/new-game") or any(text.startswith(command) for command in SETUP_COMMANDS):
        return "new_game_setup"
    if text.startswith("/end-day"):
        return "day_end"
    if request_info["request_type"] == "instruction":
        return "out_of_game_command"
    if any(term in text for term in CLARIFICATION_TERMS):
        return "clarification"
    if any(term in text for term in DICE_TERMS):
        return "dice"
    if any(term in text for term in BACKEND_TERMS):
        return "private_backend"
    return "foreground_action"


def _display_path(path: Path) -> str:
    try:
        return path.relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(path)


def current_state_summary() -> str:
    """Build a bounded, factual view of live state for the Head Controller."""
    parts: list[str] = ["Current live campaign state:"]

    for path in sorted(MARKDOWN_DIR.glob("*.md"), key=lambda item: item.name.casefold()):
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        excerpt = text[:650].replace("\x00", " ")
        if len(text) > 650:
            excerpt += "..."
        parts.append(f"\n[{_display_path(path)}]\n{excerpt or '(empty)'}")

    for path in STATE_JSON_FILES:
        if not path.exists():
            parts.append(f"\n[{_display_path(path)}]\n(missing)")
            continue
        try:
            data = _load_json(path)
        except ValueError as exc:
            parts.append(f"\n[{_display_path(path)}]\n(unreadable: {exc})")
            continue
        compact: dict[str, Any] = {}
        for key, value in data.items():
            if isinstance(value, list):
                compact[key] = {"count": len(value), "sample": value[:2]}
            elif key in {"resolution", "decision", "user_request", "timestamp", "last_processed_day"}:
                compact[key] = value
        parts.append(f"\n[{_display_path(path)}]\n{json.dumps(compact, ensure_ascii=False, indent=1)}")

    summary = "\n".join(parts)
    return summary[:STATE_LIMIT] + ("\n(state summary shortened)" if len(summary) > STATE_LIMIT else "")


def _command_line(command: dict[str, Any]) -> str:
    return " ".join(["python", command["script"], *command["args"]])


def _parse(response: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    for index, character in enumerate(response):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(response[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "understood" in value:
            return value
    raise ValueError("The Head Controller did not return a JSON result")


def route(request: str, commands: dict[str, dict[str, Any]]) -> dict[str, Any]:
    request_info = classify_request(request)
    mode = request_mode(request)
    available = {
        key: info for key, info in commands.items()
        if info.get("kind", "instruction") == request_info["request_type"]
    }
    menu = "\n".join(
        f"- {key}: {info['description']}"
        + (" (changes records; needs approval)" if info["writes"] else " (read only)")
        + (f" Needs: {', '.join(info['needs'])}." if info["needs"] else "")
        for key, info in available.items()
    ) or "(No script is available for this kind of request.)"
    prompt = (
        f"Request type: {request_info['request_type']}\n"
        f"Request mode: {mode}\n"
        f"Game-time effect: {request_info['time_effect']}\n"
        f"User request: {request_info['text']}\n\n"
        f"{current_state_summary()}\n\n"
        f"Available scripts for this request type:\n{menu}\n\n"
        "You are the Head Game Controller. Inspect the live state before deciding. "
        "Plan the smallest ordered list of exact script keys needed for this request. "
        "Use only scripts in the available list. Do not invent facts, tools or state changes. "
        "For an ordinary in-game action, never use an instruction-only script. "
        "For a command or outside-game request, use the registered instruction scripts when appropriate. "
        "Return only the JSON object described in your instructions."
    )
    parsed = _parse(AIClient().call(_controller_prompt(), prompt))

    raw_commands = parsed.get("commands")
    if not isinstance(raw_commands, list):
        raw_commands = [parsed.get("command")] if parsed.get("command") else []
    selected = [item for item in raw_commands if isinstance(item, str) and item in available]
    answer = parsed.get("answer")
    if not selected and parsed.get("intent") == "question" and not (isinstance(answer, str) and answer.strip()):
        raise ValueError("The Head Controller gave no answer to the question")
    missing = parsed.get("missing_inputs") or []
    if not isinstance(missing, list) or not all(isinstance(item, str) for item in missing):
        missing = []

    return {
        "request_mode": mode,
        "request_type": request_info["request_type"],
        "time_effect": request_info["time_effect"],
        "request_text": request_info["text"],
        "understood": str(parsed.get("understood", "")).strip(),
        "intent": parsed.get("intent"),
        "answer": answer.strip() if isinstance(answer, str) and answer.strip() else None,
        "commands": selected,
        "command": selected[0] if selected else None,
        "missing_inputs": [item.strip() for item in missing if item.strip()],
        "state_checked": True,
    }


def log_unrouted(request: str, understood: str, *, request_type: str, time_effect: str) -> str:
    store = _load_json(REQUESTS) if REQUESTS.exists() else {"version": 1, "requests": []}
    entry_id = f"REQ-{len(store['requests']) + 1:04d}"
    store["requests"].append({
        "id": entry_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "request": request.strip(),
        "request_type": request_type,
        "time_effect": time_effect,
        "understood": understood,
        "status": "open",
    })
    REQUESTS.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=REQUESTS.parent, delete=False) as tmp:
        tmp.write(json.dumps(store, indent=2, ensure_ascii=False) + "\n")
        temp_path = Path(tmp.name)
    os.replace(temp_path, REQUESTS)
    return entry_id


def run_read_only(command: dict[str, Any]) -> str:
    argv = [sys.executable, str(PROJECT_ROOT / command["script"]), *command["args"]]
    try:
        completed = subprocess.run(
            argv,
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        error = {
            "code": "process_start_failed",
            "message": str(exc),
            "script": command["script"],
            "argv": argv,
        }
        return json.dumps({"error": error, "recovery": determine_recovery(error)}, ensure_ascii=False)

    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    if completed.returncode != 0:
        error = {
            "code": "script_failed",
            "message": (stderr or stdout)[-OUTPUT_LIMIT:],
            "script": command["script"],
            "exit_code": completed.returncode,
            "stdout": stdout[-OUTPUT_LIMIT:],
            "stderr": stderr[-OUTPUT_LIMIT:],
        }
        return json.dumps({"error": error, "recovery": determine_recovery(error)}, ensure_ascii=False)

    output = stdout or stderr
    if output in ("[]", "{}", ""):
        return "Nothing has been recorded yet."
    return output[:OUTPUT_LIMIT] + ("\n(output shortened)" if len(output) > OUTPUT_LIMIT else "")


def handle(request: str, *, run: bool = False) -> dict[str, Any]:
    if not request.strip():
        raise ValueError("Please type a request.")
    commands = load_commands()
    routed = route(request, commands)
    selected = [commands[key] for key in routed["commands"]]
    missing = routed["missing_inputs"] or [need for command in selected for need in command.get("needs", [])]
    has_writes = any(command["writes"] for command in selected)
    can_run_all = bool(selected) and not has_writes and not missing

    result: dict[str, Any] = {
        **routed,
        "request": request.strip(),
        "command_line": _command_line(selected[0]) if len(selected) == 1 and not selected[0]["needs"] else None,
        "command_lines": [_command_line(command) for command in selected if not command["needs"]],
        "needs_approval": has_writes,
        "needs_details": missing,
        "ran": False,
        "output": [],
        "logged_as": None,
    }

    if not selected and (routed["intent"] == "task" or routed["request_type"] == "game_action"):
        result["logged_as"] = log_unrouted(
            request,
            routed["understood"],
            request_type=routed["request_type"],
            time_effect=routed["time_effect"],
        )
    elif run and can_run_all:
        result["output"] = [run_read_only(command) for command in selected]
        result["ran"] = True
    return result


def format_for_user(result: dict[str, Any]) -> str:
    lines: list[str] = []
    type_name = "Instruction" if result["request_type"] == "instruction" else "In-game action"
    time_name = "No game time passes" if result["time_effect"] == "none" else "Game time may pass"
    lines += ["Request type", f"  {type_name}", f"  {time_name}", ""]
    if result.get("state_checked"):
        lines += ["State check", "  I checked the current campaign records before deciding.", ""]
    if result.get("request_mode"):
        lines += ["Controller mode", f"  {result['request_mode']}", ""]
    if result["understood"]:
        lines += ["What you asked", f"  {result['understood']}", ""]
    if result["answer"]:
        lines += ["Answer", f"  {result['answer']}", ""]

    if result["logged_as"]:
        lines += [
            "What I can do",
            "  I do not have the right script for this yet, so nothing was changed.",
            f"  I saved it as {result['logged_as']} so the right script can be designed later.",
            "",
        ]
    elif result["commands"]:
        lines.append("Head Controller plan")
        for key in result["commands"]:
            lines.append(f"  - {key}")
        if result["ran"]:
            lines.append("\n  I ran the read-only checks. Here is what they found:")
            for output in result["output"]:
                lines.extend(f"  {line}" for line in output.splitlines())
        elif result["needs_approval"]:
            lines.append("\n  This plan would change campaign records, so I have not run it.")
            for command_line in result["command_lines"]:
                lines.append(f"  If approved: {command_line}")
        else:
            lines.append("\n  The plan is ready, but it was not run automatically.")
        lines.append("")

    lines.append("Approval needed")
    lines.append("  Yes" if result["needs_approval"] else "  No")
    if result["needs_details"]:
        lines += ["", "Still needed from you", *[f"  - {item}" for item in result["needs_details"]]]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Head Game Controller")
    parser.add_argument("request", help="What you want to do or know")
    parser.add_argument("--run", action="store_true", help="Run read-only scripts automatically")
    args = parser.parse_args()
    try:
        print(format_for_user(handle(args.request, run=args.run)))
    except ValueError as exc:
        print(f"I could not handle that: {exc}")


if __name__ == "__main__":
    main()
