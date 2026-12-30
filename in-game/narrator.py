"""Narrator: turn an approved lead resolution into player-facing scene prose.

Narration follows game rules VII (Narration System): camera-like and player-centered,
emotion shown through behavior, short purposeful dialogue. The narrator sees only the
lead resolution and character reference excerpts. It does not write to campaign files.

Pipeline position:
lead_resolver.py -> narrator.py -> player-facing narration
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
DEFAULT_LEAD = PROJECT_ROOT / "data" / "lead_resolution.json"
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "narration.json"
DEFAULT_HISTORY = PROJECT_ROOT / "data" / "history.json"
MARKDOWN_DIR = PROJECT_ROOT / "data" / "markdown_files"
COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
MAX_WORDS = 170

# (file, heading title, max characters) for voice and temperament references.
CHARACTER_REFERENCES: list[tuple[str, str, int]] = [
    ("character relationship.md", "Player", 1400),
    ("character relationship.md", "Party Character Relationships", 2000),
]


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read JSON file: {path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return data


def _load_narrator_model(registry_path: Path) -> dict[str, Any]:
    for model in _load_json(registry_path).get("models", []):
        if isinstance(model, dict) and model.get("name") == "narrator":
            if not model.get("system_prompt"):
                raise ValueError("The narrator model has no system_prompt")
            return model
    raise ValueError("data/models.json does not contain the 'narrator' model")


def _extract_section(text: str, title: str, max_chars: int) -> str:
    """Return a Markdown section's body, up to the next heading of the same or higher level."""
    lines = text.splitlines()
    for start, line in enumerate(lines):
        match = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if not match or match.group(2).strip() != title:
            continue
        level = len(match.group(1))
        body: list[str] = []
        for following in lines[start + 1 :]:
            heading = re.match(r"^(#{1,6})\s", following)
            if heading and len(heading.group(1)) <= level:
                break
            cleaned = COMMENT_RE.sub("", following).strip()
            if cleaned:
                body.append(cleaned)
        return " ".join(body)[:max_chars]
    return ""


def load_character_reference() -> str:
    parts: list[str] = []
    for file_name, title, limit in CHARACTER_REFERENCES:
        path = MARKDOWN_DIR / file_name
        if not path.exists():
            continue
        excerpt = _extract_section(path.read_text(encoding="utf-8"), title, limit)
        if excerpt:
            parts.append(f"[{title}] {excerpt}")
    return "\n".join(parts)


def _outcome_from_lead(lead: dict[str, Any]) -> dict[str, Any]:
    resolution = lead.get("resolution")
    if not isinstance(resolution, dict) or not resolution.get("final_result"):
        raise ValueError("The lead resolution has no final_result to narrate")
    return {
        "final_result": resolution["final_result"],
        "decision": resolution.get("decision"),
        "open_questions": resolution.get("open_questions", []),
        "user_request": lead.get("user_request", ""),
    }


def append_history(history_path: Path, player_prompt: str, narration: str) -> str:
    """Append a player prompt and its narration to history.json. Returns the new entry id."""
    history: dict[str, Any] = {"version": 2, "entries": []}
    if history_path.exists():
        history = _load_json(history_path)
        if not isinstance(history.get("entries"), list):
            raise ValueError(f"history.json must contain an 'entries' array: {history_path}")
    entry_id = f"H-{len(history['entries']) + 1:04d}"
    history["entries"].append({"id": entry_id, "player_prompt": player_prompt, "narration": narration})

    history_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=history_path.parent, delete=False) as temporary:
        temporary.write(json.dumps(history, indent=2, ensure_ascii=False) + "\n")
        temp_path = Path(temporary.name)
    try:
        os.replace(temp_path, history_path)
    finally:
        if temp_path.exists():
            temp_path.unlink()
    return entry_id


def narrate(
    *,
    registry_path: Path = DEFAULT_REGISTRY,
    lead_path: Path = DEFAULT_LEAD,
    output_path: Path = DEFAULT_OUTPUT,
    history_path: Path = DEFAULT_HISTORY,
) -> dict[str, Any]:
    narrator = _load_narrator_model(registry_path)
    outcome = _outcome_from_lead(_load_json(lead_path))
    reference = load_character_reference()

    prompt = (
        "Player character (point of view): the current player character.\n\n"
        f"Player request:\n{outcome['user_request']}\n\n"
        f"Resolved outcome (the only facts you may narrate):\n{outcome['final_result']}\n"
        f"Decision: {outcome['decision']}\n"
        f"Open questions the player faces: {json.dumps(outcome['open_questions'], ensure_ascii=False)}\n\n"
        f"Character voice reference:\n{reference or 'none supplied'}\n\n"
        "Write the narration now."
    )
    text = AIClient().call(narrator["system_prompt"], prompt).strip()
    text = re.sub(r"^```(?:text|markdown)?\s*|\s*```$", "", text).strip()
    if not text:
        raise ValueError("The narrator returned empty narration")

    word_count = len(text.split())
    result = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "decision": outcome["decision"],
        "word_count": word_count,
        "within_limit": word_count <= MAX_WORDS,
        "narration": text,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    append_history(history_path, outcome["user_request"], text)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Turn a lead resolution into scene narration")
    parser.add_argument("--lead", default=str(DEFAULT_LEAD))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--history", default=str(DEFAULT_HISTORY))
    args = parser.parse_args()
    result = narrate(lead_path=Path(args.lead), output_path=Path(args.output), history_path=Path(args.history))
    # ASCII-safe console output; the saved JSON keeps Unicode.
    print(result["narration"].encode("ascii", "backslashreplace").decode("ascii"))
    print(f"\n[{result['word_count']} words]")


if __name__ == "__main__":
    main()
