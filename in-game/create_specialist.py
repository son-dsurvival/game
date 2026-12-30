"""Create and store branch or character specialists in models.json.

The module supports two paths:
- direct creation from already-prepared fields;
- the full pipeline, where the registered ``create`` model analyzes user
  information and its proposal is then validated and stored here.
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
import tempfile
from pathlib import Path
from typing import Any, Literal

from ai_client import AIClient


PROJECT_ROOT = _GAME_ROOT
DEFAULT_REGISTRY = PROJECT_ROOT / "data" / "models.json"
SpecialistType = Literal["branch", "character"]


class SpecialistRegistryError(ValueError):
    """Raised when a specialist cannot be added to the registry."""


def create_specialist(
    *,
    name: str,
    use: str,
    system_prompt: str,
    specialist_type: SpecialistType,
    character: str | None = None,
    registry_path: str | Path = DEFAULT_REGISTRY,
    replace: bool = False,
) -> dict[str, Any]:
    """Validate and add a specialist to the registry.

    Branch specialists are shared across the campaign. Character specialists
    are stored separately for each character and require ``character``.

    Returns the record that was added.
    """
    name = _required_text(name, "name")
    use = _required_text(use, "use")
    system_prompt = _required_text(system_prompt, "system_prompt")

    if specialist_type not in ("branch", "character"):
        raise SpecialistRegistryError("specialist_type must be 'branch' or 'character'")

    character_name: str | None = None
    if specialist_type == "character":
        character_name = _required_text(character, "character")
    elif character is not None and character.strip():
        raise SpecialistRegistryError(
            "character must only be supplied for a character specialist"
        )

    path = Path(registry_path)
    registry = _read_registry(path)
    models = registry["models"]

    duplicate_index = _find_duplicate(
        models,
        name=name,
        specialist_type=specialist_type,
        character=character_name,
    )
    if duplicate_index is not None and not replace:
        owner = character_name or "the branch registry"
        raise SpecialistRegistryError(
            f"A specialist named '{name}' already exists for {owner}. "
            "Use replace=True to update it."
        )

    record: dict[str, Any] = {
        "name": name,
        "scope": specialist_type,
        "specialist_type": specialist_type,
        "use": use,
        "system_prompt": system_prompt,
    }
    if character_name is not None:
        record["character"] = character_name

    if duplicate_index is None:
        models.append(record)
    else:
        models[duplicate_index] = record

    _write_registry(path, registry)
    return record


_OUTPUT_CONTRACT = """
Return ONLY one valid JSON object and no Markdown fences. Use exactly these fields:
{
  "name": "snake_case specialist name",
  "use": "what the specialist handles",
  "system_prompt": "complete system prompt for the specialist",
  "specialist_type": "branch or character",
  "character": "character name, required only when specialist_type is character"
}
A branch specialist must use specialist_type=branch and omit character.
A character specialist must use specialist_type=character and include character.
Do not create canon facts. Propose a specialist only when the supplied information
shows a recurring uncovered domain.
"""


def create_specialist_from_prompt(
    user_prompt: str,
    *,
    registry_path: str | Path = DEFAULT_REGISTRY,
    replace: bool = False,
) -> dict[str, Any]:
    """Load the ``create`` model, analyze input, and store its proposal."""
    if not isinstance(user_prompt, str) or not user_prompt.strip():
        raise SpecialistRegistryError("user_prompt must be a non-empty string")

    path = Path(registry_path)
    registry = _read_registry(path)
    try:
        create_model = next(
            item for item in registry["models"]
            if isinstance(item, dict) and item.get("name") == "create"
        )
    except StopIteration as exc:
        raise SpecialistRegistryError(
            "The registry does not contain the 'create' specialist"
        ) from exc

    if create_model.get("scope") != "global":
        raise SpecialistRegistryError("The 'create' specialist must have scope='global'")
    create_system_prompt = _required_text(
        create_model.get("system_prompt"), "create.system_prompt"
    )
    formatted_prompt = (
        f"Information to analyze:\n\n{user_prompt.strip()}\n\n{_OUTPUT_CONTRACT}"
    )
    response = AIClient().call(create_system_prompt, formatted_prompt)
    proposal = _extract_json(response)

    specialist_type = proposal.get("specialist_type") or proposal.get("scope")
    if specialist_type == "global":
        specialist_type = "branch"
    if specialist_type not in ("branch", "character"):
        raise SpecialistRegistryError(
            "The proposal must specify specialist_type as branch or character"
        )

    stored_record = create_specialist(
        name=proposal.get("name"),
        use=proposal.get("use"),
        system_prompt=proposal.get("system_prompt"),
        specialist_type=specialist_type,
        character=proposal.get("character"),
        registry_path=path,
        replace=replace,
    )
    return {
        "proposal": proposal,
        "stored_record": stored_record,
        "registry": str(path),
    }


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
    raise SpecialistRegistryError(
        "The create specialist did not return a JSON object"
    )


def _required_text(value: str | None, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SpecialistRegistryError(f"{field_name} must be a non-empty string")
    return value.strip()


def _read_registry(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise SpecialistRegistryError(f"Specialist registry does not exist: {path}")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SpecialistRegistryError(f"Cannot read specialist registry: {path}") from exc

    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise SpecialistRegistryError(
            "The registry must be an object containing a 'models' array"
        )
    return data


def _find_duplicate(
    models: list[Any],
    *,
    name: str,
    specialist_type: SpecialistType,
    character: str | None,
) -> int | None:
    for index, model in enumerate(models):
        if not isinstance(model, dict) or model.get("name") != name:
            continue

        if specialist_type == "character":
            if (
                model.get("scope") == "character"
                and model.get("character", "").casefold() == character.casefold()
            ):
                return index
        else:
            # Existing global specialists occupy the same shared namespace as
            # newly-created branch specialists.
            if model.get("scope") in ("global", "branch"):
                return index
    return None


def _write_registry(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as temporary:
        temporary.write(serialized)
        temporary_path = Path(temporary.name)

    try:
        os.replace(temporary_path, path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Add a branch or character specialist to models.json"
    )
    parser.add_argument(
        "--prompt",
        help="User information for the registered create model to analyze",
    )
    parser.add_argument(
        "--type",
        dest="specialist_type",
        choices=("branch", "character"),
        help="Whether a direct specialist is shared by a branch or scoped to a character",
    )
    parser.add_argument("--name", help="Unique specialist name for direct creation")
    parser.add_argument("--use", help="What the specialist is used for")
    parser.add_argument(
        "--system-prompt", help="System prompt for direct specialist creation"
    )
    parser.add_argument(
        "--character",
        default=None,
        help="Character name; required when --type character",
    )
    parser.add_argument(
        "--registry",
        default=str(DEFAULT_REGISTRY),
        help="Path to the specialist registry JSON file",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Replace an existing specialist with the same identity",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    if args.prompt:
        result = create_specialist_from_prompt(
            args.prompt,
            registry_path=args.registry,
            replace=args.replace,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    required_direct = {
        "--type": args.specialist_type,
        "--name": args.name,
        "--use": args.use,
        "--system-prompt": args.system_prompt,
    }
    missing = [flag for flag, value in required_direct.items() if not value]
    if missing:
        raise SystemExit(
            "Direct creation requires: " + ", ".join(missing) +
            ". Alternatively, provide --prompt."
        )

    try:
        record = create_specialist(
            name=args.name,
            use=args.use,
            system_prompt=args.system_prompt,
            specialist_type=args.specialist_type,
            character=args.character,
            registry_path=args.registry,
            replace=args.replace,
        )
    except SpecialistRegistryError as exc:
        raise SystemExit(f"Error: {exc}")
    print(json.dumps(record, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
