"""Progression: daily world-pool counters and hidden off-screen actions in one file.

Daily register (once per completed game day):
    python back-end/progression.py advance DAY     Apply one day to the counters.
    python back-end/progression.py report          Show the counters.

Hidden off-screen actions (phase based):
    python back-end/progression.py init --day 0 --phase "Early Morning"   Set the position (Recorder).
    python back-end/progression.py add --actor NAME --action TEXT --phases N   Add an action from lead numbers.
    python back-end/progression.py pass --steps N                        Pass N phases; update actions and position.
    python back-end/progression.py actions                               List actions.
    python back-end/progression.py interrupt ACT-0001 --reason TEXT      Stop an active action.

Dynamic progression observations:
    python back-end/progression.py capture --id METRIC --scope SCOPE --unit UNIT --value VALUE --day DAY --source SOURCE

Progression observations are recorded without assuming linear growth. A later
capture may replace the current value and records the change in history.
Hidden state is stored in back-end/progression.json and is never shown to the player.
The visible Current Session Position is owned by the Recorder (TEMP_MEMORY.md).
"""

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
from datetime import datetime, timezone
from pathlib import Path

from recorder import PHASES, read_session_position, update_session_position


REGISTER = Path(__file__).resolve().parent / "data" / "progression.json"
DEFAULT_LEAD = _GAME_ROOT / "data" / "lead_resolution.json"
DEFAULT_MEMORY = _GAME_ROOT / "data" / "markdown_files" / "TEMP_MEMORY.md"
MAX_PHASES = 27  # three full days
TRACKING_MODES = {"counter", "observation"}


# ---------- dynamic progression observations ----------

def parse_capture_value(raw: str):
    """Parse JSON values while retaining ordinary text as a string."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _load_register(path: Path) -> dict:
    try:
        register = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read progression register: {path}") from exc
    if not isinstance(register, dict):
        raise ValueError("progression register must contain a JSON object")
    if not isinstance(register.get("entries", []), list):
        raise ValueError("progression register entries must be an array")
    register.setdefault("history", [])
    return register


def capture_metric(
    metric_id: str,
    value,
    *,
    scope: str,
    unit: str,
    day: int,
    source: str,
    phase: str | None = None,
    reason: str | None = None,
    change_model: str = "event_driven",
    register_path: Path = REGISTER,
) -> dict:
    """Capture an observed progression value without applying a guessed rate."""
    if not metric_id.strip() or any(char.isspace() for char in metric_id):
        raise ValueError("metric id must be non-empty and contain no spaces")
    if not scope.strip() or not unit.strip() or not source.strip():
        raise ValueError("scope, unit and source must be non-empty")
    if type(day) is not int or day < 0:
        raise ValueError("day must be a non-negative integer")
    if phase is not None and phase not in PHASES:
        raise ValueError(f"phase must be one of {PHASES}")

    register = _load_register(register_path)
    entries = register["entries"]
    entry = next((item for item in entries if item.get("id") == metric_id), None)
    if entry is None:
        entry = {
            "id": metric_id,
            "metric": metric_id,
            "scope": scope.strip(),
            "unit": unit.strip(),
            "status": "paused",
            "tracking_mode": "observation",
            "change_model": change_model.strip() or "event_driven",
            "value": value,
            "baseline": value,
            "last_observed": {"day": day, "phase": phase},
            "source": source.strip(),
            "observations": [],
        }
        entries.append(entry)
    else:
        if entry.get("tracking_mode", "counter") not in TRACKING_MODES:
            raise ValueError(f"{metric_id} has an invalid tracking_mode")
        entry.update({
            "scope": scope.strip(),
            "unit": unit.strip(),
            "value": value,
            "last_observed": {"day": day, "phase": phase},
            "source": source.strip(),
            "change_model": change_model.strip() or entry.get("change_model", "event_driven"),
        })

    observation = {
        "id": f"CAP-{len(register['history']) + 1:04d}",
        "metric_id": metric_id,
        "value": value,
        "day": day,
        "phase": phase,
        "source": source.strip(),
        "reason": reason.strip() if isinstance(reason, str) and reason.strip() else None,
        "change_model": change_model.strip() or "event_driven",
        "recorded_at": _now(),
    }
    entry.setdefault("observations", []).append(observation)
    register["history"].append({"type": "capture", **observation})
    save(register_path, register)
    return {"entry": entry, "observation": observation}


# ---------- daily register ----------

def advance(register, day):
    """Apply a single day in memory. Returns False for a repeat of the last day."""
    last = register['last_processed_day']
    if type(day) is not int or day < 0:
        raise ValueError('Day must be a nonnegative integer.')
    if last == day:
        return False
    if last is not None and day != last + 1:
        raise ValueError(f'Expected day {last + 1}, got {day}. Process days in order.')

    ids = set()
    changes = []
    for entry in register['entries']:
        key = entry['id']
        if key in ids:
            raise ValueError(f'Duplicate entry: {key}')
        ids.add(key)
        if entry.get('status') == 'paused':
            continue
        if entry.get('status') != 'active':
            raise ValueError(f'{key}: status must be active or paused.')
        if entry.get('tracking_mode', 'counter') == 'observation':
            continue
        for field in ('days_per_cycle', 'days_remaining', 'current', 'increment'):
            if type(entry[field]) is not int:
                raise ValueError(f'{key}: {field} must be an integer before activation.')
        if not 1 <= entry['days_remaining'] <= entry['days_per_cycle'] or entry['current'] < 0:
            raise ValueError(f'{key}: invalid countdown or negative baseline.')
        remaining = entry['days_remaining'] - 1
        if remaining:
            changes.append((entry, {'days_remaining': remaining}, None))
            continue

        before = entry['current']
        bonus = entry.get('bonus')
        applied = bonus if type(bonus) is int else 0
        after = max(0, before + entry['increment'] + applied)
        record = {'day': day, 'id': key, 'before': before, 'increment': entry['increment'],
                  'bonus': applied, 'after': after}
        changes.append((entry, {'days_remaining': entry['days_per_cycle'], 'current': after,
                                'bonus': 0}, record))

    for entry, updates, record in changes:
        entry.update(updates)
        if record is not None:
            register['history'].append(record)
    register['last_processed_day'] = day
    return True


# ---------- hidden off-screen actions (phase based) ----------

def _now():
    return datetime.now(timezone.utc).isoformat()


def _actions(register):
    return register.setdefault('actions', [])


def _require_position(memory_path):
    position = read_session_position(memory_path)
    if position is None:
        raise ValueError('The session position is not set. Run: init --day 0 --phase "Early Morning"')
    return position


def _next_position(position):
    index = PHASES.index(position['phase'])
    if index == len(PHASES) - 1:
        return {'day': position['day'] + 1, 'phase': PHASES[0]}
    return {'day': position['day'], 'phase': PHASES[index + 1]}


def init_position(day, phase, memory_path=DEFAULT_MEMORY):
    return update_session_position(memory_path, day, phase)


def add_action(register, actor, action, total_phases, lead_path=DEFAULT_LEAD, memory_path=DEFAULT_MEMORY):
    if not actor.strip() or not action.strip():
        raise ValueError('actor and action must be non-empty')
    if type(total_phases) is not int or not 1 <= total_phases <= MAX_PHASES:
        raise ValueError(f'phases must be an integer from 1 to {MAX_PHASES}')

    position = _require_position(memory_path)
    lead = json.loads(Path(lead_path).read_text(encoding='utf-8'))
    numbers = lead.get('resolution', {}).get('numbers')
    if not isinstance(numbers, dict) or 'result' not in numbers:
        raise ValueError('The lead resolution has no numeric values; run lead_resolver.py first')

    actions = _actions(register)
    entry = {
        'id': f'ACT-{len(actions) + 1:04d}',
        'actor': actor.strip(),
        'action': action.strip(),
        'visibility': 'hidden',
        'started': position,
        'total_phases': total_phases,
        'phases_remaining': total_phases,
        'status': 'active',
        'outcome': None,
        'numbers': numbers,
        'log': [{'at': position, 'event': 'started', 'time': _now()}],
    }
    actions.append(entry)
    return entry


def pass_phases(register, steps=1, memory_path=DEFAULT_MEMORY):
    if type(steps) is not int or not 1 <= steps <= MAX_PHASES:
        raise ValueError(f'steps must be an integer from 1 to {MAX_PHASES}')

    position = _require_position(memory_path)
    completed = []
    for _ in range(steps):
        position = _next_position(position)
        for action in _actions(register):
            if action['status'] != 'active':
                continue
            action['phases_remaining'] -= 1
            action['log'].append({'at': position, 'event': 'phase_passed', 'time': _now()})
            if action['phases_remaining'] == 0:
                action['status'] = 'completed'
                action['outcome'] = 'success' if action['numbers']['result'] >= 0 else 'failure'
                action['log'].append({'at': position, 'event': f"completed:{action['outcome']}", 'time': _now()})
                completed.append({'id': action['id'], 'actor': action['actor'], 'outcome': action['outcome'], 'at': position})

    # The Recorder owns the visible position; write it once after all steps.
    update_session_position(memory_path, position['day'], position['phase'])
    return {
        'position': position,
        'completed': completed,
        'active': [a['id'] for a in _actions(register) if a['status'] == 'active'],
    }


def interrupt_action(register, action_id, reason, memory_path=DEFAULT_MEMORY):
    if not reason.strip():
        raise ValueError('reason must be non-empty')
    position = _require_position(memory_path)
    action = next((a for a in _actions(register) if a['id'] == action_id), None)
    if action is None:
        raise ValueError(f'No action with id {action_id}')
    if action['status'] != 'active':
        raise ValueError(f"{action_id} is not active (status: {action['status']})")
    action['status'] = 'interrupted'
    action['outcome'] = None
    action['log'].append({'at': position, 'event': f'interrupted:{reason.strip()}', 'time': _now()})
    return action


# ---------- storage ----------

def save(path, register):
    # Commit counters, history, actions and the day marker together, never as separate writes.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = tmp.name
    try:
        Path(name).write_text(json.dumps(register, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _print_report(register):
    for entry in register['entries']:
        value = entry.get('value', entry.get('current'))
        value = value if value is not None else 'unknown'
        if entry.get('tracking_mode', 'counter') == 'observation':
            print(f"{entry['id']} [{entry.get('status', 'paused')}]: {value} {entry.get('unit', '')}; "
                  f"last observed {entry.get('last_observed', 'unknown')}; "
                  f"model {entry.get('change_model', 'event_driven')}")
            continue
        print(f"{entry['id']} [{entry['status']}]: {value} {entry['unit']}; "
              f"days remaining: {entry['days_remaining']}/{entry['days_per_cycle']}; "
              f"increment {entry['increment']}, bonus {entry.get('bonus', 0)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--file', type=Path, default=REGISTER)
    parser.add_argument('--memory', type=Path, default=DEFAULT_MEMORY)
    parser.add_argument('--lead', type=Path, default=DEFAULT_LEAD)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('advance').add_argument('day', type=int)
    commands.add_parser('report')
    capture_cmd = commands.add_parser('capture')
    capture_cmd.add_argument('--id', dest='metric_id', required=True)
    capture_cmd.add_argument('--scope', required=True)
    capture_cmd.add_argument('--unit', required=True)
    capture_cmd.add_argument('--value', required=True, help='JSON value or plain text')
    capture_cmd.add_argument('--day', type=int, required=True)
    capture_cmd.add_argument('--phase', choices=PHASES)
    capture_cmd.add_argument('--source', required=True)
    capture_cmd.add_argument('--reason')
    capture_cmd.add_argument('--change-model', default='event_driven')
    init_cmd = commands.add_parser('init')
    init_cmd.add_argument('--day', type=int, required=True)
    init_cmd.add_argument('--phase', choices=PHASES, required=True)
    add_cmd = commands.add_parser('add')
    add_cmd.add_argument('--actor', required=True)
    add_cmd.add_argument('--action', required=True)
    add_cmd.add_argument('--phases', type=int, required=True)
    pass_cmd = commands.add_parser('pass')
    pass_cmd.add_argument('--steps', type=int, default=1)
    commands.add_parser('actions')
    intr = commands.add_parser('interrupt')
    intr.add_argument('action_id')
    intr.add_argument('--reason', required=True)
    args = parser.parse_args()

    try:
        if args.command == 'init':
            print(json.dumps(init_position(args.day, args.phase, args.memory), indent=2))
            return
        if args.command == 'capture':
            result = capture_metric(
                args.metric_id,
                parse_capture_value(args.value),
                scope=args.scope,
                unit=args.unit,
                day=args.day,
                phase=args.phase,
                source=args.source,
                reason=args.reason,
                change_model=args.change_model,
                register_path=args.file,
            )
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return

        register = json.loads(args.file.read_text(encoding='utf-8'))
        register.setdefault('actions', [])

        if args.command == 'advance':
            if not advance(register, args.day):
                print(f'Day {args.day} already processed.')
                return
            save(args.file, register)
            print(f'Processed day {args.day}.')
        elif args.command == 'report':
            _print_report(register)
        elif args.command == 'add':
            entry = add_action(register, args.actor, args.action, args.phases, args.lead, args.memory)
            save(args.file, register)
            print(json.dumps({'id': entry['id'], 'status': entry['status'], 'phases': entry['total_phases']}, indent=2))
        elif args.command == 'pass':
            result = pass_phases(register, args.steps, args.memory)
            save(args.file, register)
            print(json.dumps(result, indent=2, ensure_ascii=True))
        elif args.command == 'interrupt':
            action = interrupt_action(register, args.action_id, args.reason, args.memory)
            save(args.file, register)
            print(json.dumps({'id': action['id'], 'status': action['status']}, indent=2))
        elif args.command == 'actions':
            print(json.dumps([
                {k: a[k] for k in ('id', 'actor', 'action', 'status', 'outcome', 'phases_remaining', 'started')}
                for a in register['actions']
            ], indent=2, ensure_ascii=True))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'Progression error: {exc}\n')


if __name__ == '__main__':
    main()
