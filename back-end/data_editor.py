"""Add records and edit fields in the back-end JSON files.

Files (aliases):
  progression  -> progression.json        collections: entries, actions
  outside      -> outside_actions.json    collection:  actions
  growth       -> growth_tracker.json     collection:  values

Rules:
- Edits can only change existing fields unless --allow-new-fields is given.
- Protected fields (id, log, numbers, started) can never be edited.
- A new value must keep the field's type; status fields must use allowed values.
- Values are JSON when they parse (5, true, null, [1], {"a": 1}); otherwise plain text.
  Quote text that looks like a number or JSON: --set name='"5"'
- A backup of the file is written before every change.

Examples:
  python back-end/data_editor.py list
  python back-end/data_editor.py show growth values
  python back-end/data_editor.py show growth values GRW-0001
  python back-end/data_editor.py add growth values --set owner=player_character --set name=STAMINA --set unit=points --set current=10 --set max=10
  python back-end/data_editor.py edit growth values GRW-0001 --set current=18
  python back-end/data_editor.py edit outside actions OUT-0001 --set status=blocked
  python back-end/data_editor.py add progression entries --id tier_1_beings --set scope="Tier 1 beings nearby" ...
  python back-end/data_editor.py capture monster_density_nearby --scope "nearby area" --unit creatures --value 12 --day 0 --source turn-000
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from progression import PHASES, capture_metric, parse_capture_value


DATA_DIR = Path(__file__).resolve().parent / "data"

FILES: dict[str, dict[str, Any]] = {
    "progression": {
        "file": "progression.json",
        "collections": {
            "entries": {"prefix": None, "protected": {"id"},
                        "status": {"active", "paused"}},
            "actions": {"prefix": "ACT", "protected": {"id", "log", "numbers", "started"},
                        "status": {"active", "completed", "interrupted", "blocked"}},
        },
    },
    "outside": {
        "file": "outside_actions.json",
        "collections": {
            "actions": {"prefix": "OUT", "protected": {"id", "log", "started"},
                        "status": {"active", "completed", "interrupted", "blocked"}},
        },
    },
    "growth": {
        "file": "growth_tracker.json",
        "collections": {
            "values": {"prefix": "GRW", "protected": {"id"}, "status": None},
        },
    },
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _config(alias: str, collection: str) -> tuple[dict[str, Any], dict[str, Any]]:
    if alias not in FILES:
        raise ValueError(f"Unknown file alias {alias!r}. Use one of: {', '.join(FILES)}")
    file_cfg = FILES[alias]
    if collection not in file_cfg["collections"]:
        raise ValueError(f"{alias} has no collection {collection!r}. "
                         f"Use one of: {', '.join(file_cfg['collections'])}")
    return file_cfg, file_cfg["collections"][collection]


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read {path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return data


def _backup_and_save(path: Path, data: dict[str, Any], data_dir: Path) -> Path:
    backups = data_dir / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = backups / f"{path.stem}.{stamp}.json"
    shutil.copy2(path, backup)

    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        tmp.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        temp_path = Path(tmp.name)
    try:
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()
    return backup


def parse_sets(pairs: list[str]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for pair in pairs:
        if "=" not in pair:
            raise ValueError(f"--set needs field=value, got {pair!r}")
        field, raw = pair.split("=", 1)
        field = field.strip()
        if not field:
            raise ValueError("Field name cannot be empty")
        try:
            values[field] = json.loads(raw)
        except json.JSONDecodeError:
            values[field] = raw
    return values


def _type_ok(old: Any, new: Any) -> bool:
    if new is None or old is None:
        return True
    if isinstance(old, bool) or isinstance(new, bool):
        return isinstance(old, bool) and isinstance(new, bool)
    if isinstance(old, int):
        return isinstance(new, int)
    if isinstance(old, float):
        return isinstance(new, (int, float))
    return type(old) is type(new)


def _check_status(cfg: dict[str, Any], field: str, value: Any) -> None:
    if field == "status" and cfg["status"] is not None and value not in cfg["status"]:
        raise ValueError(f"status must be one of {sorted(cfg['status'])}, got {value!r}")


def _next_id(prefix: str | None, records: list[dict[str, Any]]) -> str:
    if not prefix:
        raise ValueError("This collection has no id prefix; pass --id explicitly")
    highest = 0
    for record in records:
        rid = str(record.get("id", ""))
        if rid.startswith(prefix + "-") and rid[len(prefix) + 1:].isdigit():
            highest = max(highest, int(rid[len(prefix) + 1:]))
    return f"{prefix}-{highest + 1:04d}"


def add_record(alias: str, collection: str, values: dict[str, Any], *, record_id: str | None = None,
               allow_new_fields: bool = False, data_dir: Path = DATA_DIR) -> dict[str, Any]:
    file_cfg, cfg = _config(alias, collection)
    path = data_dir / file_cfg["file"]
    data = _load(path)
    records = data.get(collection)
    if not isinstance(records, list):
        raise ValueError(f"{path.name} has no '{collection}' list")

    template = records[0] if records else None
    if template and not allow_new_fields:
        unknown = sorted(set(values) - set(template) - {"id"})
        if unknown:
            raise ValueError(f"Unknown fields for {collection}: {unknown}. Use --allow-new-fields to add them.")
    for field in values:
        if field in cfg["protected"] and field != "id":
            raise ValueError(f"'{field}' is protected and cannot be set on a new record")
        _check_status(cfg, field, values[field])

    new_id = record_id or values.get("id") or _next_id(cfg["prefix"], records)
    if any(str(r.get("id")) == str(new_id) for r in records):
        raise ValueError(f"A record with id {new_id!r} already exists")

    record = {"id": new_id, **{k: v for k, v in values.items() if k != "id"}}
    records.append(record)
    backup = _backup_and_save(path, data, data_dir)
    missing = sorted(set(template or {}) - set(record)) if template else []
    return {"record": record, "missing_fields": missing, "backup": str(backup)}


def edit_record(alias: str, collection: str, record_id: str, values: dict[str, Any], *,
                allow_new_fields: bool = False, data_dir: Path = DATA_DIR) -> dict[str, Any]:
    if not values:
        raise ValueError("Nothing to edit: pass at least one --set field=value")
    file_cfg, cfg = _config(alias, collection)
    path = data_dir / file_cfg["file"]
    data = _load(path)
    records = data.get(collection)
    if not isinstance(records, list):
        raise ValueError(f"{path.name} has no '{collection}' list")

    record = next((r for r in records if str(r.get("id")) == record_id), None)
    if record is None:
        raise ValueError(f"No record {record_id!r} in {collection}")

    changes = {}
    for field, new in values.items():
        if field in cfg["protected"]:
            raise ValueError(f"'{field}' is protected and cannot be edited")
        if field not in record and not allow_new_fields:
            raise ValueError(f"'{field}' is not an existing field of {record_id}. Use --allow-new-fields to add it.")
        if field in record and not _type_ok(record[field], new):
            raise ValueError(f"'{field}' must keep its type ({type(record[field]).__name__}); got {new!r}")
        _check_status(cfg, field, new)
        changes[field] = {"old": record.get(field), "new": new}

    for field, change in changes.items():
        record[field] = change["new"]
    backup = _backup_and_save(path, data, data_dir)
    return {"record": record, "changes": changes, "backup": str(backup)}


def show(alias: str, collection: str | None = None, record_id: str | None = None,
         data_dir: Path = DATA_DIR) -> Any:
    file_cfg = FILES[alias]
    data = _load(data_dir / file_cfg["file"])
    if collection is None:
        return {name: len(data[name]) if isinstance(data.get(name), list) else "(object)" for name in data}
    _config(alias, collection)
    records = data.get(collection, [])
    if record_id is None:
        return records
    return next((r for r in records if str(r.get("id")) == record_id), None)


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=True))


def main() -> None:
    parser = argparse.ArgumentParser(description="Add records and edit fields in the back-end JSON files",
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="Show files and record counts")

    show_cmd = sub.add_parser("show", help="Show a collection or one record")
    show_cmd.add_argument("file", choices=list(FILES))
    show_cmd.add_argument("collection", nargs="?")
    show_cmd.add_argument("record_id", nargs="?")

    capture_cmd = sub.add_parser("capture", help="Capture a non-linear progression observation")
    capture_cmd.add_argument("metric_id")
    capture_cmd.add_argument("--scope", required=True)
    capture_cmd.add_argument("--unit", required=True)
    capture_cmd.add_argument("--value", required=True, metavar="VALUE")
    capture_cmd.add_argument("--day", type=int, required=True)
    capture_cmd.add_argument("--phase", choices=PHASES)
    capture_cmd.add_argument("--source", required=True)
    capture_cmd.add_argument("--reason")
    capture_cmd.add_argument("--change-model", default="event_driven")

    add_cmd = sub.add_parser("add", help="Add a new record")
    add_cmd.add_argument("file", choices=list(FILES))
    add_cmd.add_argument("collection")
    add_cmd.add_argument("--id", dest="record_id")
    add_cmd.add_argument("--set", dest="sets", action="append", default=[], metavar="FIELD=VALUE")
    add_cmd.add_argument("--allow-new-fields", action="store_true")

    edit_cmd = sub.add_parser("edit", help="Edit fields of an existing record")
    edit_cmd.add_argument("file", choices=list(FILES))
    edit_cmd.add_argument("collection")
    edit_cmd.add_argument("record_id")
    edit_cmd.add_argument("--set", dest="sets", action="append", default=[], metavar="FIELD=VALUE")
    edit_cmd.add_argument("--allow-new-fields", action="store_true")

    args = parser.parse_args()
    try:
        if args.command == "list":
            _print({alias: show(alias) for alias in FILES})
        elif args.command == "show":
            _print(show(args.file, args.collection, args.record_id))
        elif args.command == "capture":
            _print(capture_metric(
                args.metric_id,
                parse_capture_value(args.value),
                scope=args.scope,
                unit=args.unit,
                day=args.day,
                phase=args.phase,
                source=args.source,
                reason=args.reason,
                change_model=args.change_model,
                register_path=DATA_DIR / "progression.json",
            ))
        elif args.command == "add":
            _print(add_record(args.file, args.collection, parse_sets(args.sets),
                              record_id=args.record_id, allow_new_fields=args.allow_new_fields))
        elif args.command == "edit":
            _print(edit_record(args.file, args.collection, args.record_id, parse_sets(args.sets),
                               allow_new_fields=args.allow_new_fields))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Error: {exc}\n")


if __name__ == "__main__":
    main()
