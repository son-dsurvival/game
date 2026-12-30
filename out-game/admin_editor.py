"""Admin Editor: turn an approved admin proposal into stored Markdown entries.

Two explicit steps. Nothing is written until the player approves:

  plan   AP-0001              Ask the admin_editor model for exact, append-only edits.
                              Saves an edit plan (EP-xxxx). Writes no campaign files.
  apply  EP-0001 --approve    Re-check that files are unchanged since the plan, insert the
                              entries under their sections, write atomically, and save an
                              audit receipt (AR-xxxx).

Safety rules:
- Append-only: existing lines are never deleted or changed.
- Only the listed campaign files, existing unique headings, and allowed templates.
- Never writes into TEMP_MEMORY.md (Recorder-owned) or the Branch Registry.
- Entries must not contain JSON or braces.
- The file hash recorded at plan time must still match at apply time (version binding).
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_GAME_ROOT = _Path(__file__).resolve().parents[1]
for _folder in (_GAME_ROOT, _GAME_ROOT / "in-game"):
    if str(_folder) not in _sys.path:
        _sys.path.insert(0, str(_folder))

import argparse
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ai_client import AIClient


PROJECT_ROOT = _GAME_ROOT
DEFAULT_DATA = PROJECT_ROOT / "data"
DEFAULT_MARKDOWN = DEFAULT_DATA / "markdown_files"
TEMPLATES = PROJECT_ROOT / "out-game" / "templates"
TEMPLATE_REFERENCES = DEFAULT_DATA / "template_references.json"
REFERENCE_MAX_CHARS = 12000

ALLOWED_FILES = [
    "status sheet.md",
    "character relationship.md",
    "Ledger Resources.md",
    "Experimentation Register.md",
    "class registry.md",
    "business.md",
    "🌍 CORE WORLD FRAME (REFINED).md",
]
ALLOWED_TEMPLATES = [
    "durable_fact.md",
    "expiring_fact.md",
    "unresolved_question.md",
    "pending_commitment.md",
    "resource_change.md",
    "experiment_entry.md",
    "class_entry.md",
    "class_xp_progression.md",
    "class_assignment.md",
    "class_modifier.md",
    "branch_entry.md",
    "status_stage.md",
]
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
MAX_OPERATIONS = 5
MAX_CONTENT_CHARS = 6000
SEQUENCES_PATH = DEFAULT_DATA / "editor_sequences.json"
STAGED_SESSIONS_PATH = DEFAULT_DATA / "admin_edit_sessions.json"
GUIDANCE_RE = re.compile(r"<!--\s*guidance\s*(\{.*?\})\s*-->", re.DOTALL)
WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’-]*")


# ---------- shared helpers ----------

def _load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        if default is not None:
            return default
        raise ValueError(f"Missing file: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read JSON file: {path}") from exc


def _atomic_write_json(path: Path, data: Any) -> None:
    _atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False, newline="\n") as tmp:
        tmp.write(text)
        temp_path = Path(tmp.name)
    try:
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _load_editor_model(registry_path: Path) -> dict[str, Any]:
    for model in _load_json(registry_path).get("models", []):
        if isinstance(model, dict) and model.get("name") == "admin_editor":
            if not model.get("system_prompt"):
                raise ValueError("The admin_editor model has no system_prompt")
            return model
    raise ValueError("data/models.json does not contain the 'admin_editor' model")


def _unique_headings(lines: list[str]) -> list[dict[str, Any]]:
    """Return headings whose title appears exactly once in the file."""
    found = []
    for index, line in enumerate(lines):
        match = HEADING_RE.match(line)
        if match:
            found.append({"level": len(match.group(1)), "title": match.group(2).strip(), "index": index})
    counts: dict[str, int] = {}
    for item in found:
        counts[item["title"]] = counts.get(item["title"], 0) + 1
    return [item for item in found if counts[item["title"]] == 1]


def _section_bounds(lines: list[str], title: str) -> tuple[int, int] | None:
    """Return (heading index, end index) for a unique section; end is exclusive."""
    headings = _unique_headings(lines)
    for position, heading in enumerate(headings):
        if heading["title"] != title:
            continue
        end = len(lines)
        for following in headings[position + 1:]:
            if following["level"] <= heading["level"]:
                end = following["index"]
                break
        return heading["index"], end
    return None


# ---------- staged editor workflow ----------

def _load_sequences() -> dict[str, Any]:
    data = _load_json(SEQUENCES_PATH, default={"sequences": {}})
    sequences = data.get("sequences")
    if not isinstance(sequences, dict):
        raise ValueError("editor_sequences.json sequences must be an object")
    return sequences


def _load_sessions() -> dict[str, Any]:
    return _load_json(STAGED_SESSIONS_PATH, default={"version": 1, "sessions": []})


def _save_sessions(data: dict[str, Any]) -> None:
    _atomic_write_json(STAGED_SESSIONS_PATH, data)


def _find_session(session_id: str, sessions: dict[str, Any]) -> dict[str, Any]:
    for session in sessions.get("sessions", []):
        if session.get("id") == session_id:
            return session
    raise ValueError(f"No staged edit session with id {session_id}")


def _stage_reference(sequence: dict[str, Any]) -> str:
    relative = sequence.get("reference")
    if not isinstance(relative, str):
        return "(no format reference supplied)"
    path = PROJECT_ROOT / relative
    if not path.exists():
        return f"(missing format reference: {relative})"
    text = path.read_text(encoding="utf-8")
    if len(text) > REFERENCE_MAX_CHARS:
        text = text[:REFERENCE_MAX_CHARS] + "\\n[reference shortened]"
    return f"Reference file: {relative}\\n{text}"


def _generate_stage(
    *,
    editor: dict[str, Any],
    proposal: dict[str, Any],
    sequence: dict[str, Any],
    unit: dict[str, Any],
    markdown_dir: Path,
    focus: str | None = None,
    feedback: str | None = None,
) -> dict[str, Any]:
    headings, hashes = _target_summary(markdown_dir)
    target_file = sequence["target_file"]
    if target_file not in headings:
        raise ValueError(f"Sequence target is not an allowed current file: {target_file}")
    templates = _template_texts()
    guidance = {name: _template_guidance(name, text) for name, text in templates.items()}
    template_name = "status_stage.md"
    proposal_view = {
        "answer": proposal.get("answer"),
        "problems": proposal.get("problems", []),
        "proposed_rules": proposal.get("proposed_rules", []),
    }
    prompt = (
        "Create exactly one staged Admin Editor operation. Do not create later sections.\\n"
        "This is a preview for player approval; it must not be treated as approved until the player confirms it.\\n"
        f"Sequence: {sequence.get('description', '')}\\n"
        f"Current unit: {unit['id']} — {unit['label']}\\n"
        f"Unit instruction: {unit['instruction']}\\n"
        f"Focused modifier or detail, if any: {focus or 'none'}\\n"
        f"Revision feedback, if any: {feedback or 'none'}\\n\\n"
        "Approved proposal:\\n" + json.dumps(proposal_view, ensure_ascii=False, indent=1)
        + "\\n\\nCurrent unique headings:\\n" + json.dumps(headings, ensure_ascii=False, indent=1)
        + "\\n\\nTemplate:\\n[status_stage.md]\\n" + templates[template_name]
        + "\\n\\nTemplate guidance:\\n" + json.dumps(guidance[template_name], ensure_ascii=False, indent=1)
        + "\\n\\nFormat reference only; copy structure and detail level, never its facts:\\n"
        + _stage_reference(sequence)
        + "\\n\\nReturn exactly one JSON object with this shape: "
        '{"operations":[{"file":"...","section":"...","template":"status_stage.md","content":"..."}],"skipped":[]}. '
        "The content must contain only this unit, must not contain braces or code fences, and must not invent facts."
    )
    parsed = _parse_plan_response(AIClient().call(editor["system_prompt"], prompt))
    operations = _validate_operations(parsed.get("operations"), headings, templates, guidance)
    if len(operations) != 1:
        raise ValueError("A staged editor step must contain exactly one operation")
    operation = operations[0]
    if operation["file"] != target_file or operation["section"] != unit["section"]:
        raise ValueError("The staged operation targeted the wrong file or section")
    return {"operation": operation, "target_hash": hashes[target_file]}


def stage_start(
    proposal_id: str,
    *,
    sequence_id: str,
    approved: bool,
    unit_id: str | None = None,
    focus: str | None = None,
    registry_path: Path = DEFAULT_DATA / "models.json",
    proposals_path: Path = DEFAULT_DATA / "admin_proposals.json",
    markdown_dir: Path = DEFAULT_MARKDOWN,
) -> dict[str, Any]:
    if not approved:
        raise PermissionError("Starting staged edits requires the player's approval (--approve)")
    sequences = _load_sequences()
    sequence = sequences.get(sequence_id)
    if not isinstance(sequence, dict):
        raise ValueError(f"No editor sequence with id {sequence_id}")
    proposal = _proposal(proposals_path, proposal_id)
    if proposal.get("status") != "pending_approval":
        raise ValueError(f"{proposal_id} is not pending approval (status: {proposal.get('status')})")
    units = sequence.get("units", [])
    if unit_id:
        units = [unit for unit in units if unit.get("id") == unit_id]
        if not units:
            raise ValueError(f"No unit {unit_id!r} in sequence {sequence_id}")
    if not units:
        raise ValueError(f"Sequence {sequence_id} has no units")

    editor = _load_editor_model(registry_path)
    sessions = _load_sessions()
    session_id = f"ES-{len(sessions['sessions']) + 1:04d}"
    session = {
        "id": session_id,
        "proposal_id": proposal_id,
        "sequence": sequence_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "active",
        "focus": focus,
        "units": units,
        "index": 0,
        "history": [],
        "current": None,
    }
    stage = _generate_stage(
        editor=editor, proposal=proposal, sequence=sequence, unit=units[0],
        markdown_dir=markdown_dir, focus=focus,
    )
    session["current"] = {"unit": units[0], **stage}
    sessions["sessions"].append(session)
    _save_sessions(sessions)
    return session


def stage_show(session_id: str) -> dict[str, Any]:
    session = _find_session(session_id, _load_sessions())
    return {
        "id": session["id"],
        "status": session["status"],
        "proposal_id": session["proposal_id"],
        "sequence": session["sequence"],
        "step": session["index"] + 1,
        "total_steps": len(session["units"]),
        "current": session.get("current"),
        "history": session.get("history", []),
    }


def stage_reject(
    session_id: str,
    feedback: str,
    *,
    registry_path: Path = DEFAULT_DATA / "models.json",
    proposals_path: Path = DEFAULT_DATA / "admin_proposals.json",
    markdown_dir: Path = DEFAULT_MARKDOWN,
) -> dict[str, Any]:
    if not feedback.strip():
        raise ValueError("Revision feedback cannot be empty")
    sessions = _load_sessions()
    session = _find_session(session_id, sessions)
    if session.get("status") != "active" or not session.get("current"):
        raise ValueError(f"{session_id} has no active staged unit")
    sequences = _load_sequences()
    sequence = sequences[session["sequence"]]
    proposal = _proposal(proposals_path, session["proposal_id"])
    editor = _load_editor_model(registry_path)
    current_unit = session["current"]["unit"]
    stage = _generate_stage(
        editor=editor, proposal=proposal, sequence=sequence, unit=current_unit,
        markdown_dir=markdown_dir, focus=session.get("focus"), feedback=feedback,
    )
    session.setdefault("history", []).append({
        "unit": current_unit["id"], "status": "rejected", "feedback": feedback.strip(),
        "at": datetime.now(timezone.utc).isoformat(),
    })
    session["current"] = {"unit": current_unit, **stage}
    _save_sessions(sessions)
    return session


def stage_approve(
    session_id: str,
    *,
    approved: bool,
    audit_path: Path = DEFAULT_DATA / "admin_audit.json",
    proposals_path: Path = DEFAULT_DATA / "admin_proposals.json",
    markdown_dir: Path = DEFAULT_MARKDOWN,
    registry_path: Path = DEFAULT_DATA / "models.json",
) -> dict[str, Any]:
    if not approved:
        raise PermissionError("Approving a staged unit requires --approve")
    sessions = _load_sessions()
    session = _find_session(session_id, sessions)
    if session.get("status") != "active" or not session.get("current"):
        raise ValueError(f"{session_id} has no active staged unit")
    operation = session["current"]["operation"]
    path = markdown_dir / operation["file"]
    text = path.read_text(encoding="utf-8")
    if _sha256(text) != session["current"]["target_hash"]:
        raise ValueError(f"{operation['file']} changed since this staged unit was shown")
    original_lines = text.splitlines()
    updated_lines = _insert_entry(original_lines, operation["section"], operation["content"])
    if not _original_preserved(original_lines, updated_lines):
        raise ValueError(f"Safety check failed for {operation['file']}; nothing was written")
    new_text = "\n".join(updated_lines) + ("\n" if text.endswith("\n") else "")
    _atomic_write_text(path, new_text)

    audit = _load_json(audit_path, default={"version": 1, "receipts": []})
    receipt = {
        "id": f"AR-{len(audit['receipts']) + 1:04d}",
        "staged_session": session_id,
        "proposal_id": session["proposal_id"],
        "unit": session["current"]["unit"]["id"],
        "file": operation["file"],
        "section": operation["section"],
        "before_sha256": _sha256(text),
        "after_sha256": _sha256(new_text),
        "applied_at": datetime.now(timezone.utc).isoformat(),
    }
    audit["receipts"].append(receipt)
    _atomic_write_json(audit_path, audit)
    session.setdefault("history", []).append({"unit": session["current"]["unit"]["id"], "status": "approved", "receipt": receipt["id"], "at": receipt["applied_at"]})

    session["index"] += 1
    if session["index"] >= len(session["units"]):
        session["status"] = "completed"
        session["current"] = None
    else:
        sequence = _load_sequences()[session["sequence"]]
        proposal = _proposal(proposals_path, session["proposal_id"])
        editor = _load_editor_model(registry_path)
        next_unit = session["units"][session["index"]]
        stage = _generate_stage(
            editor=editor, proposal=proposal, sequence=sequence, unit=next_unit,
            markdown_dir=markdown_dir, focus=session.get("focus"),
        )
        session["current"] = {"unit": next_unit, **stage}
    _save_sessions(sessions)
    return {"session": session, "receipt": receipt}


# ---------- plan ----------

def _proposal(store_path: Path, proposal_id: str) -> dict[str, Any]:
    for item in _load_json(store_path, default={"proposals": []}).get("proposals", []):
        if item.get("id") == proposal_id:
            return item
    raise ValueError(f"No admin proposal with id {proposal_id}")


def _target_summary(markdown_dir: Path) -> tuple[dict[str, list[str]], dict[str, str]]:
    headings: dict[str, list[str]] = {}
    hashes: dict[str, str] = {}
    for name in ALLOWED_FILES:
        path = markdown_dir / name
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        hashes[name] = _sha256(text)
        headings[name] = [h["title"] for h in _unique_headings(text.splitlines())]
    return headings, hashes


def _template_texts() -> dict[str, str]:
    texts = {}
    for name in ALLOWED_TEMPLATES:
        path = TEMPLATES / name
        if path.exists():
            texts[name] = path.read_text(encoding="utf-8").strip()
    return texts


def _template_references() -> dict[str, list[dict[str, str]]]:
    if not TEMPLATE_REFERENCES.exists():
        return {}
    raw = _load_json(TEMPLATE_REFERENCES, default={})
    mapping = raw.get("references", {})
    if not isinstance(mapping, dict):
        raise ValueError("template_references.json references must be an object")

    result: dict[str, list[dict[str, str]]] = {}
    for template_name, paths in mapping.items():
        if not isinstance(paths, list):
            raise ValueError(f"References for {template_name!r} must be an array")
        result[template_name] = []
        for relative in paths:
            if not isinstance(relative, str):
                raise ValueError(f"Reference path for {template_name!r} must be text")
            path = PROJECT_ROOT / relative
            try:
                path.relative_to(PROJECT_ROOT)
            except ValueError as exc:
                raise ValueError(f"Reference path escapes the project: {relative}") from exc
            if not path.exists():
                raise ValueError(f"Missing format reference: {relative}")
            text = path.read_text(encoding="utf-8")
            if len(text) > REFERENCE_MAX_CHARS:
                text = text[:REFERENCE_MAX_CHARS] + "\n[reference shortened]"
            result[template_name].append({"path": relative, "text": text})
    return result


def _template_guidance(template_name: str, template_text: str) -> dict[str, Any]:
    match = GUIDANCE_RE.search(template_text)
    if not match:
        raise ValueError(f"Template {template_name!r} has no embedded guidance contract")
    try:
        guidance = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Template {template_name!r} has invalid guidance JSON") from exc
    if not isinstance(guidance, dict):
        raise ValueError(f"Template {template_name!r} guidance must be an object")
    minimum_words = guidance.get("minimum_words", 0)
    if type(minimum_words) is not int or minimum_words < 0:
        raise ValueError(f"Template {template_name!r} has an invalid minimum_words value")
    return guidance


def _nonempty_label(content: str, label: str) -> bool:
    escaped = re.escape(label.rstrip())
    match = re.search(rf"(?m)^\s*{escaped}\s*(.*)$", content)
    if not match:
        return False
    value = match.group(1).strip()
    return bool(value) and value not in {"{value}", "{restriction}", "{class_xp_progression}"}


def _validate_template_content(template_name: str, content: str, guidance: dict[str, Any]) -> None:
    words = WORD_RE.findall(content)
    minimum_words = guidance.get("minimum_words", 0)
    if len(words) < minimum_words:
        raise ValueError(
            f"{template_name} requires at least {minimum_words} meaningful words; got {len(words)}"
        )

    missing_labels = [
        label for label in guidance.get("required_labels", [])
        if not _nonempty_label(content, str(label))
    ]
    if missing_labels:
        raise ValueError(f"{template_name} is missing required details: {', '.join(missing_labels[:6])}")

    missing_headings = [
        heading for heading in guidance.get("required_headings", [])
        if not re.search(rf"(?m)^{re.escape(str(heading))}\s*$", content)
    ]
    if missing_headings:
        raise ValueError(f"{template_name} is missing required sections: {', '.join(missing_headings)}")

    if "TODO" in content.upper() or "TBD" in content.upper():
        raise ValueError(f"{template_name} contains TODO/TBD instead of a completed detail")


def _validate_operations(
    raw: Any,
    headings: dict[str, list[str]],
    templates: dict[str, str],
    guidance: dict[str, dict[str, Any]],
) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        raise ValueError("operations must be an array")
    operations = []
    for item in raw[:MAX_OPERATIONS]:
        if not isinstance(item, dict):
            raise ValueError("Each operation must be an object")
        file_name = str(item.get("file", "")).strip()
        section = str(item.get("section", "")).strip()
        template = str(item.get("template", "")).strip()
        content = str(item.get("content", "")).strip()

        if file_name not in headings:
            raise ValueError(f"File is not an allowed target: {file_name!r}")
        if section not in headings[file_name]:
            raise ValueError(f"Section {section!r} is not a unique heading in {file_name!r}")
        if template not in templates:
            raise ValueError(f"Template is not allowed: {template!r}")
        if template not in guidance:
            raise ValueError(f"Template has no usable guidance contract: {template!r}")
        if not content or len(content) > MAX_CONTENT_CHARS:
            raise ValueError("content must be non-empty and within the length limit")
        if any(char in content for char in "{}`") or content.lstrip().startswith("["):
            raise ValueError("content must not contain JSON, braces, or code fences")
        _validate_template_content(template, content, guidance[template])
        operations.append({"file": file_name, "section": section, "template": template, "content": content})
    return operations


def _parse_plan_response(response: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    for index, character in enumerate(response):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(response[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "operations" in value:
            return value
    raise ValueError("The admin editor did not return a JSON plan")


def plan_edits(
    proposal_id: str,
    *,
    approved: bool,
    registry_path: Path = DEFAULT_DATA / "models.json",
    proposals_path: Path = DEFAULT_DATA / "admin_proposals.json",
    plans_path: Path = DEFAULT_DATA / "admin_edit_plans.json",
    markdown_dir: Path = DEFAULT_MARKDOWN,
) -> dict[str, Any]:
    if not approved:
        raise PermissionError("Planning edits requires the player's approval of the proposal (--approve)")
    editor = _load_editor_model(registry_path)
    proposal = _proposal(proposals_path, proposal_id)
    if proposal.get("status") != "pending_approval":
        raise ValueError(f"{proposal_id} is not pending approval (status: {proposal.get('status')})")

    headings, hashes = _target_summary(markdown_dir)
    templates = _template_texts()
    guidance = {name: _template_guidance(name, text) for name, text in templates.items()}
    references = _template_references()
    if not headings:
        raise ValueError(f"No allowed campaign files found in {markdown_dir}")

    proposal_view = {
        "answer": proposal.get("answer"),
        "problems": proposal.get("problems", []),
        "proposed_rules": proposal.get("proposed_rules", []),
    }
    prompt = (
        "Approved admin proposal:\n"
        + json.dumps(proposal_view, ensure_ascii=False, indent=1)
        + "\n\nAllowed files and their unique section headings:\n"
        + json.dumps(headings, ensure_ascii=False, indent=1)
        + "\n\nAllowed templates and their writing contracts:\n"
        + "\n\n".join(
            f"[{name}]\n{text}\n\nGuidance contract:\n{json.dumps(guidance[name], ensure_ascii=False, indent=1)}"
            for name, text in templates.items()
        )
        + "\n\nFormat references (style only; never campaign canon):\n"
        + "\n\n".join(
            f"[{name}]\n"
            + "\n\n".join(
                f"Reference file: {reference['path']}\n{reference['text']}"
                for reference in references.get(name, [])
            )
            for name in templates
            if references.get(name)
        )
        + "\n\nEvery operation must satisfy its template guidance contract. Do not pad text with repetition. "
        "Use 'not established' when the approved proposal does not establish a detail. "
        "Format references are examples only: never copy their names, facts, numbers, events, abilities, "
        "relationships, locations, or outcomes.\n\n"
        "Return only the JSON object described in your instructions."
    )
    parsed = _parse_plan_response(AIClient().call(editor["system_prompt"], prompt))
    operations = _validate_operations(parsed.get("operations"), headings, templates, guidance)
    if not operations:
        reasons = [str(item.get("reason", "")) for item in parsed.get("skipped", []) if isinstance(item, dict)]
        raise ValueError("No valid edits could be planned. " + " | ".join(reasons[:3]))

    plans = _load_json(plans_path, default={"version": 1, "plans": []})
    plan_id = f"EP-{len(plans['plans']) + 1:04d}"
    plan = {
        "id": plan_id,
        "proposal_id": proposal_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "planned",
        "operations": operations,
        "skipped": parsed.get("skipped", []) if isinstance(parsed.get("skipped"), list) else [],
        "target_hashes": {op["file"]: hashes[op["file"]] for op in operations},
    }
    plans["plans"].append(plan)
    _atomic_write_json(plans_path, plans)

    proposals = _load_json(proposals_path, default={"proposals": []})
    for item in proposals.get("proposals", []):
        if item.get("id") == proposal_id:
            item["status"] = "approved"
            item["approved_for_plan"] = plan_id
    _atomic_write_json(proposals_path, proposals)
    return plan


# ---------- apply ----------

def _insert_entry(lines: list[str], title: str, content: str) -> list[str]:
    bounds = _section_bounds(lines, title)
    if bounds is None:
        raise ValueError(f"Section {title!r} disappeared before applying")
    _, end = bounds
    insert_at = end
    while insert_at > 0 and lines[insert_at - 1].strip() == "":
        insert_at -= 1
    block = [""] + content.splitlines()
    return lines[:insert_at] + block + lines[insert_at:]


def _original_preserved(original: list[str], updated: list[str]) -> bool:
    """Every original line must still appear, in order (nothing deleted or changed)."""
    position = 0
    for line in updated:
        if position < len(original) and line == original[position]:
            position += 1
    return position == len(original)


def apply_plan(
    plan_id: str,
    *,
    approved: bool,
    plans_path: Path = DEFAULT_DATA / "admin_edit_plans.json",
    proposals_path: Path = DEFAULT_DATA / "admin_proposals.json",
    audit_path: Path = DEFAULT_DATA / "admin_audit.json",
    markdown_dir: Path = DEFAULT_MARKDOWN,
) -> list[dict[str, Any]]:
    if not approved:
        raise PermissionError("Applying an edit plan requires the player's approval (--approve)")

    plans = _load_json(plans_path, default={"plans": []})
    plan = next((p for p in plans.get("plans", []) if p.get("id") == plan_id), None)
    if plan is None:
        raise ValueError(f"No edit plan with id {plan_id}")
    if plan.get("status") != "planned":
        raise ValueError(f"{plan_id} is not in 'planned' state (status: {plan.get('status')})")
    if not plan.get("operations"):
        raise ValueError(f"{plan_id} contains no operations; nothing to apply")

    # Version binding: every target file must be unchanged since the plan was made.
    texts: dict[str, str] = {}
    for file_name, expected in plan["target_hashes"].items():
        path = markdown_dir / file_name
        text = path.read_text(encoding="utf-8")
        if _sha256(text) != expected:
            raise ValueError(f"{file_name} changed since {plan_id} was planned; create a new plan")
        texts[file_name] = text

    receipts = []
    for file_name in plan["target_hashes"]:
        original_lines = texts[file_name].splitlines()
        lines = list(original_lines)
        for operation in [op for op in plan["operations"] if op["file"] == file_name]:
            lines = _insert_entry(lines, operation["section"], operation["content"])
        if not _original_preserved(original_lines, lines):
            raise ValueError(f"Safety check failed for {file_name}; nothing was written")

        new_text = "\n".join(lines) + ("\n" if texts[file_name].endswith("\n") else "")
        _atomic_write_text(markdown_dir / file_name, new_text)
        receipts.append({
            "id": "",
            "plan_id": plan_id,
            "proposal_id": plan["proposal_id"],
            "file": file_name,
            "sections": [op["section"] for op in plan["operations"] if op["file"] == file_name],
            "before_sha256": _sha256(texts[file_name]),
            "after_sha256": _sha256(new_text),
            "applied_at": datetime.now(timezone.utc).isoformat(),
        })

    audit = _load_json(audit_path, default={"version": 1, "receipts": []})
    for receipt in receipts:
        receipt["id"] = f"AR-{len(audit['receipts']) + 1:04d}"
        audit["receipts"].append(receipt)
    _atomic_write_json(audit_path, audit)

    plan["status"] = "applied"
    plan["applied_at"] = datetime.now(timezone.utc).isoformat()
    _atomic_write_json(plans_path, plans)

    proposals = _load_json(proposals_path, default={"proposals": []})
    for item in proposals.get("proposals", []):
        if item.get("id") == plan["proposal_id"]:
            item["status"] = "applied"
            item["applied_by_plan"] = plan_id
    _atomic_write_json(proposals_path, proposals)
    return receipts


# ---------- CLI ----------

def main() -> None:
    parser = argparse.ArgumentParser(description="Plan and apply admin edits to campaign Markdown")
    sub = parser.add_subparsers(dest="command", required=True)

    plan_cmd = sub.add_parser("plan", help="Create an edit plan from an approved admin proposal")
    plan_cmd.add_argument("proposal_id", help="Admin proposal id, e.g. AP-0001")
    plan_cmd.add_argument("--approve", action="store_true", help="Player approves this proposal for editing")

    apply_cmd = sub.add_parser("apply", help="Apply an edit plan after player approval")
    apply_cmd.add_argument("plan_id", help="Edit plan id, e.g. EP-0001")
    apply_cmd.add_argument("--approve", action="store_true", help="Player approves this plan")

    stage_start_cmd = sub.add_parser("stage-start", help="Start a staged, one-unit-at-a-time edit workflow")
    stage_start_cmd.add_argument("proposal_id")
    stage_start_cmd.add_argument("--sequence", required=True, help="Sequence id, e.g. status_sheet")
    stage_start_cmd.add_argument("--unit", help="Optional single unit id, e.g. stat_modifiers_STR")
    stage_start_cmd.add_argument("--focus", help="Optional single modifier or detail to show")
    stage_start_cmd.add_argument("--approve", action="store_true", help="Approve starting this staged workflow")

    stage_show_cmd = sub.add_parser("stage-show", help="Show only the current staged unit")
    stage_show_cmd.add_argument("session_id")

    stage_approve_cmd = sub.add_parser("stage-approve", help="Approve and write the current staged unit")
    stage_approve_cmd.add_argument("session_id")
    stage_approve_cmd.add_argument("--approve", action="store_true", help="Approve writing this unit")

    stage_reject_cmd = sub.add_parser("stage-reject", help="Reject and revise the current staged unit")
    stage_reject_cmd.add_argument("session_id")
    stage_reject_cmd.add_argument("--feedback", required=True)

    args = parser.parse_args()
    if args.command == "plan":
        plan = plan_edits(args.proposal_id, approved=args.approve)
        print(json.dumps({
            "plan": plan["id"],
            "status": plan["status"],
            "operations": plan["operations"],
            "skipped": plan["skipped"],
        }, indent=2, ensure_ascii=True))
    elif args.command == "apply":
        receipts = apply_plan(args.plan_id, approved=args.approve)
        print(json.dumps({"applied": [r["id"] for r in receipts], "files": [r["file"] for r in receipts]},
                         indent=2, ensure_ascii=True))
    elif args.command == "stage-start":
        session = stage_start(
            args.proposal_id,
            sequence_id=args.sequence,
            unit_id=args.unit,
            focus=args.focus,
            approved=args.approve,
        )
        print(json.dumps(stage_show(session["id"]), indent=2, ensure_ascii=False))
    elif args.command == "stage-show":
        print(json.dumps(stage_show(args.session_id), indent=2, ensure_ascii=False))
    elif args.command == "stage-approve":
        result = stage_approve(args.session_id, approved=args.approve)
        print(json.dumps({"receipt": result["receipt"], "session": stage_show(args.session_id)}, indent=2, ensure_ascii=False))
    else:
        session = stage_reject(args.session_id, args.feedback)
        print(json.dumps(stage_show(session["id"]), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
