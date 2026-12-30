"""Integration test for the create specialist -> registry workflow.

The test asks the registered ``create`` specialist for a JSON definition, sends
that definition through create_specialist.py, verifies it was persisted, and
restores the registry afterward unless --keep is supplied.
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
from pathlib import Path
from typing import Any

from ai_client import AIClient
from create_specialist import create_specialist


PROJECT_ROOT = _GAME_ROOT
DEFAULT_REGISTRY = PROJECT_ROOT / "data" / "models.json"

TEST_PROMPT = """A recurring uncovered domain has appeared in the campaign: relay protocol security.
Characters repeatedly use unstable relays to contact archives and linked minds, but
no existing specialist explicitly analyzes authentication, permissions, interception,
connection integrity, relay failure modes, or safe handshakes. Propose one new BRANCH
specialist for this domain.

Return ONLY valid JSON with exactly these fields:
{
  "name": "relay_protocol_security_test",
  "use": "A concise description of what it handles.",
  "system_prompt": "A complete system prompt for the specialist.",
  "specialist_type": "branch"
}
Do not wrap the JSON in Markdown fences. Do not add extra fields."""


def _extract_json(response: str) -> dict[str, Any]:
    """Extract the first JSON object, tolerating accidental Markdown fences."""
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
    raise ValueError("The create specialist did not return a JSON object")


def run_test(registry_path: Path, *, keep: bool = False) -> dict[str, Any]:
    original_bytes = registry_path.read_bytes()
    try:
        registry = json.loads(original_bytes.decode("utf-8"))
        create_model = next(
            item for item in registry["models"] if item.get("name") == "create"
        )

        response = AIClient().call(create_model["system_prompt"], TEST_PROMPT)
        proposal = _extract_json(response)

        record = create_specialist(
            name=proposal["name"],
            use=proposal["use"],
            system_prompt=proposal["system_prompt"],
            specialist_type=proposal.get("specialist_type", "branch"),
            character=proposal.get("character"),
            registry_path=registry_path,
        )

        stored_registry = json.loads(registry_path.read_text(encoding="utf-8"))
        stored = next(
            item
            for item in stored_registry["models"]
            if item.get("name") == record["name"]
            and item.get("scope") == record["scope"]
        )
        if stored != record:
            raise AssertionError("Stored specialist does not match the created record")

        return {
            "status": "success",
            "proposal": proposal,
            "stored_record": stored,
            "registry": str(registry_path),
            "restored": not keep,
        }
    finally:
        if not keep:
            registry_path.write_bytes(original_bytes)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Test create specialist output and registry persistence"
    )
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    parser.add_argument(
        "--keep",
        action="store_true",
        help="Keep the generated specialist in the registry after testing",
    )
    args = parser.parse_args()

    result = run_test(Path(args.registry), keep=args.keep)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
