"""Safe runtime for controller-generated, registry-backed operations.

This first runtime slice executes only registered, read-only commands with no
unresolved placeholders. It deliberately blocks writes, parameterized commands,
and ordinary game actions until their adapters and approval/checkpoint policies
exist.

Examples:
    python in-game/runtime.py "{show the current progression report}" --run
    python in-game/runtime.py --resume OP-0001 --run
    python in-game/runtime.py --extract-ai-call CALL_UUID
    python in-game/runtime.py --rerun-ai-call CALL_UUID
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from controller import PROJECT_ROOT, determine_recovery, route, load_commands
from ai_client import AIClient


OPERATIONS = PROJECT_ROOT / "data" / "runtime_operations"
DEFAULT_AI_LOG = PROJECT_ROOT / "data" / "logs" / "ai_calls.json"
OUTPUT_LIMIT = 5000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as temporary:
        temporary.write(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
        temporary_path = Path(temporary.name)
    try:
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _operation_path(operation_id: str) -> Path:
    if not operation_id.startswith("OP-") or not operation_id[3:].isdigit():
        raise ValueError(f"Invalid operation id: {operation_id}")
    return OPERATIONS / f"{operation_id}.json"


def _next_operation_id() -> str:
    highest = 0
    if OPERATIONS.exists():
        for path in OPERATIONS.glob("OP-*.json"):
            suffix = path.stem[3:]
            if suffix.isdigit():
                highest = max(highest, int(suffix))
    return f"OP-{highest + 1:04d}"


def _load_operation(operation_id: str) -> dict[str, Any]:
    path = _operation_path(operation_id)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read operation checkpoint {operation_id}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"Operation checkpoint {operation_id} must be an object")
    return value


def _bounded(value: str | None) -> str:
    text = (value or "").strip()
    return text[:OUTPUT_LIMIT] + ("\n(output shortened)" if len(text) > OUTPUT_LIMIT else "")


def _load_ai_log(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise ValueError(f"AI call log does not exist: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read AI call log: {path}") from exc
    if not isinstance(data, list):
        raise ValueError(f"AI call log must contain a JSON array: {path}")
    return [item for item in data if isinstance(item, dict)]


def extract_ai_call(call_id: str, *, log_path: Path = DEFAULT_AI_LOG) -> dict[str, Any]:
    """Return one complete logged AI call, including its input and output/error."""
    if not isinstance(call_id, str) or not call_id.strip():
        raise ValueError("AI call id must be a non-empty string")
    for record in _load_ai_log(log_path):
        if record.get("id") == call_id.strip():
            return record
    raise ValueError(f"No AI call with id {call_id!r} was found in {log_path}")


def rerun_ai_call(call_id: str, *, log_path: Path = DEFAULT_AI_LOG) -> dict[str, Any]:
    """Replay a logged prompt using the recorded model and current credentials.

    The replay creates a new AI-log entry. The original call is never modified.
    The recorded provider and base URL are reused when present, but credentials
    are taken from the current environment rather than from the log.
    """
    original = extract_ai_call(call_id, log_path=log_path)
    request = original.get("input")
    if not isinstance(request, dict):
        raise ValueError(f"AI call {call_id!r} has no valid input object")

    user_prompt = request.get("user_prompt")
    if not isinstance(user_prompt, str) or not user_prompt.strip():
        raise ValueError(f"AI call {call_id!r} has no usable user prompt")
    instruction_prompt = request.get("instruction_prompt")
    if instruction_prompt is not None and not isinstance(instruction_prompt, str):
        raise ValueError(f"AI call {call_id!r} has an invalid instruction prompt")

    replay_env = dict(os.environ)
    provider = original.get("provider")
    base_url = original.get("base_url")
    if isinstance(provider, str) and provider.strip():
        replay_env["AI_PROVIDER"] = provider.strip()
    if isinstance(base_url, str) and base_url.strip():
        replay_env["AI_BASE_URL"] = base_url.strip()
    replay_env["AI_LOG_FILE"] = str(log_path)

    client = AIClient(env=replay_env)
    model = original.get("model")
    kwargs: dict[str, Any] = {}
    if isinstance(model, str) and model.strip():
        kwargs["model"] = model.strip()
    response = client.call(instruction_prompt, user_prompt, **kwargs)
    return {
        "original_call_id": call_id,
        "rerun_call_id": client.last_call_id,
        "provider": provider,
        "base_url": base_url,
        "model": model,
        "response": response,
        "log_file": str(log_path),
    }


def _placeholder_args(command: dict[str, Any]) -> bool:
    return any("{" in arg or "}" in arg for arg in command.get("args", []))


def _stage_template(key: str, command: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": key,
        "script": command["script"],
        "argv": None,
        "status": "pending",
        "exit_code": None,
        "stdout": "",
        "stderr": "",
        "started_at": None,
        "finished_at": None,
    }


def _send_error_to_controller(
    operation: dict[str, Any],
    stage: dict[str, Any],
    error: dict[str, Any],
) -> None:
    """Return a structured script failure to the controller for recovery selection."""
    decision = determine_recovery(error)
    action = decision["action"]
    operation["recovery"] = {
        **decision,
        "next_stage": stage["id"],
        "resumable": action in {"retry", "recheck_evidence"},
    }
    _save(operation)


def _save(operation: dict[str, Any]) -> None:
    _atomic_write(_operation_path(operation["operation_id"]), operation)


def _plan_operation(request: str, *, commands: dict[str, dict[str, Any]]) -> dict[str, Any]:
    routed = route(request, commands)
    selected_keys = routed["commands"]
    selected = [commands[key] for key in selected_keys]

    missing: list[str] = []
    for item in routed.get("missing_inputs", []):
        if item not in missing:
            missing.append(item)
    for command in selected:
        for item in command.get("needs", []):
            if item not in missing:
                missing.append(item)

    operation_id = _next_operation_id()
    stages = [_stage_template(key, commands[key]) for key in selected_keys]
    operation: dict[str, Any] = {
        "version": 1,
        "operation_id": operation_id,
        "request": request.strip(),
        "request_type": routed["request_type"],
        "understood": routed.get("understood", ""),
        "status": "planned",
        "commands": selected_keys,
        "needs_approval": any(command.get("writes") for command in selected),
        "missing_inputs": missing,
        "stages": stages,
        "error": None,
        "recovery": {"resumable": False, "next_stage": None, "action": None},
    }

    if missing:
        operation["status"] = "blocked"
        operation["recovery"] = {
            "resumable": False,
            "next_stage": None,
            "action": "clarification",
        }
    elif operation["needs_approval"]:
        operation["status"] = "needs_approval"
        operation["recovery"] = {
            "resumable": False,
            "next_stage": None,
            "action": "approval",
        }
    elif not selected_keys:
        operation["status"] = (
            "unsupported" if routed["request_type"] == "game_action" else "succeeded"
        )
        operation["recovery"] = {
            "resumable": False,
            "next_stage": None,
            "action": "safe_pause" if operation["status"] == "unsupported" else "finish",
        }
    elif any(_placeholder_args(command) for command in selected):
        operation["status"] = "unsupported"
        operation["error"] = {
            "code": "parameterized_command_not_supported",
            "message": "This runtime slice does not resolve command placeholders yet.",
        }
        operation["recovery"] = {
            "resumable": False,
            "next_stage": None,
            "action": "replan",
        }
    return operation


def _execute_stage(operation: dict[str, Any], stage: dict[str, Any], command: dict[str, Any]) -> bool:
    script_path = (PROJECT_ROOT / command["script"]).resolve()
    argv = [sys.executable, str(script_path), *command["args"]]
    stage.update({
        "argv": argv,
        "status": "running",
        "started_at": _now(),
    })
    operation["status"] = "running"
    operation["current_stage"] = stage["id"]
    _save(operation)

    try:
        completed = subprocess.run(
            argv,
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )
    except OSError as exc:
        stage.update({
            "status": "failed",
            "stderr": str(exc),
            "finished_at": _now(),
        })
        operation["status"] = "failed"
        operation["error"] = {
            "code": "process_start_failed",
            "message": str(exc),
            "stage": stage["id"],
            "script": command["script"],
            "argv": argv,
        }
        _send_error_to_controller(operation, stage, operation["error"])
        return False

    stage.update({
        "status": "succeeded" if completed.returncode == 0 else "failed",
        "exit_code": completed.returncode,
        "stdout": _bounded(completed.stdout),
        "stderr": _bounded(completed.stderr),
        "finished_at": _now(),
    })
    if completed.returncode != 0:
        operation["status"] = "failed"
        operation["error"] = {
            "code": "script_failed",
            "message": _bounded(completed.stderr or completed.stdout),
            "stage": stage["id"],
            "script": command["script"],
            "exit_code": completed.returncode,
            "stdout": stage["stdout"],
            "stderr": stage["stderr"],
        }
        _send_error_to_controller(operation, stage, operation["error"])
        return False

    _save(operation)
    return True


def run_operation(
    request: str | None = None,
    *,
    run: bool = False,
    resume_id: str | None = None,
) -> dict[str, Any]:
    commands = load_commands()
    if resume_id:
        operation = _load_operation(resume_id)
        if operation.get("status") not in {"failed", "running", "planned"}:
            return operation
    else:
        if not request or not request.strip():
            raise ValueError("A request is required unless --resume is used")
        operation = _plan_operation(request, commands=commands)
        _save(operation)

    if not run or operation["status"] in {
        "blocked", "needs_approval", "unsupported", "succeeded"
    }:
        return operation

    command_map = {key: commands[key] for key in operation["commands"]}
    for stage in operation["stages"]:
        if stage["status"] == "succeeded":
            continue
        command = command_map[stage["id"]]
        if command.get("writes") or command.get("needs") or _placeholder_args(command):
            operation["status"] = "unsupported"
            operation["error"] = {
                "code": "unsafe_or_parameterized_stage",
                "message": f"Stage {stage['id']} is not supported by the safe runtime slice.",
            }
            operation["recovery"] = {
                "resumable": False,
                "next_stage": stage["id"],
                "action": "replan",
            }
            _save(operation)
            return operation
        if not _execute_stage(operation, stage, command):
            return operation

    operation["status"] = "succeeded"
    operation["current_stage"] = None
    operation["recovery"] = {"resumable": False, "next_stage": None, "action": "finish"}
    _save(operation)
    return operation


def format_operation_for_user(operation: dict[str, Any]) -> str:
    lines = [
        "Operation",
        f"  {operation.get('operation_id', '(unknown)')}",
        "Status",
        f"  {operation.get('status', 'unknown')}",
    ]
    if operation.get("understood"):
        lines += ["", "What the controller understood", f"  {operation['understood']}"]
    if operation.get("commands"):
        lines += ["", "Planned stages", *[f"  - {key}" for key in operation["commands"]]]
    if operation.get("missing_inputs"):
        lines += ["", "Missing inputs", *[f"  - {item}" for item in operation["missing_inputs"]]]
    if operation.get("needs_approval"):
        lines += ["", "Approval needed", "  Yes"]
    for stage in operation.get("stages", []):
        if stage.get("status") == "succeeded" and stage.get("stdout"):
            lines += ["", f"Output from {stage['id']}", *[f"  {line}" for line in stage["stdout"].splitlines()]]
    error = operation.get("error")
    if error:
        lines += ["", "Error", f"  {error.get('code', 'unknown')}: {error.get('message', '')}"]
    recovery = operation.get("recovery") or {}
    if recovery.get("action"):
        lines += ["", "Next action", f"  {recovery['action']}"]
    return "\\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run validated operations or replay logged AI calls")
    parser.add_argument("request", nargs="?", help="Instruction or game request")
    parser.add_argument("--run", action="store_true", help="Execute supported read-only stages")
    parser.add_argument("--resume", dest="resume_id", help="Resume an operation checkpoint")
    ai_group = parser.add_mutually_exclusive_group()
    ai_group.add_argument(
        "--extract-ai-call",
        dest="extract_call_id",
        help="Extract one complete AI call record by UUID",
    )
    ai_group.add_argument(
        "--rerun-ai-call",
        dest="rerun_call_id",
        help="Rerun one logged AI call by UUID and create a new log entry",
    )
    parser.add_argument(
        "--ai-log",
        default=str(DEFAULT_AI_LOG),
        help="Path to the AI call log (default: data/logs/ai_calls.json)",
    )
    args = parser.parse_args()
    try:
        if args.extract_call_id or args.rerun_call_id:
            if args.request or args.resume_id or args.run:
                parser.error("AI call extraction/replay cannot be combined with an operation request, --resume or --run")
            if args.extract_call_id:
                result = extract_ai_call(args.extract_call_id, log_path=Path(args.ai_log))
            else:
                result = rerun_ai_call(args.rerun_call_id, log_path=Path(args.ai_log))
        else:
            result = run_operation(args.request, run=args.run, resume_id=args.resume_id)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Runtime error: {exc}\n")
    print(json.dumps(result, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
