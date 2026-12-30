# Progression persistence audit

**Scope:** progression observations, `back-end/data_editor.py` writes, non-linear updates, ownership, exposure, validation, and failure/retry behavior.

**Safety:** No production campaign data was modified. All write tests used temporary directories under `C:\Users\OLUFEM~1\AppData\Local\Temp\audit_*`. The audit report is the only repository file added.

## Sources and ownership

- `data/markdown_files/game rules.md:308-329` requires baseline + day/phase, meaningful changes, `Before -> After`, cause/source turn, consequence, private unrevealed state, and ordered daily processing.
- `back-end/progression.py:71-139` owns observations; `:144-190` owns daily counters; `:252-305` owns hidden actions and progression-file persistence.
- `in-game/recorder.py:243-275` owns the visible position in `data/markdown_files/TEMP_MEMORY.md`.
- `back-end/data_editor.py:43-65,155-230` writes three backend files: progression, outside actions, and growth tracker.
- `in-game/narrator.py` writes `data/narration.json` and appends `data/history.json`; `out-game/admin_editor.py` writes approved Markdown plus `data/admin_audit.json`; neither was found writing progression files.
- `back-end/state_memory.py:29-50` snapshots/restores TEMP_MEMORY, history, narration, proposals, and the three backend files together as campaign state. This is a reset boundary, not per-file ownership enforcement.

## Commands run

```text
python -m unittest discover -s test -v
python /tmp/audit_progression_sandbox.py
python /tmp/audit_atomic_failure.py
python /tmp/audit_retry.py
```

The existing suite passed: **4 tests, 0 failures**. It only covers `advance()` counters; there are no tests for `capture_metric`, `data_editor`, cross-file persistence, exposure, or retry behavior.

## Test evidence

### 1. Non-linear observations

Sandbox command: `python /tmp/audit_progression_sandbox.py`.

Initial sandbox `progression.json`:

```json
{"last_processed_day": null, "entries": [], "history": []}
```

Captures, in this exact order:

```text
metric=density value=100 scope=zone-A unit=creatures day=5 source=survey-5 reason=baseline
metric=density value=80  scope=zone-A unit=creatures day=2 source=survey-2 reason=revision/backdated
metric=density value=120 scope=zone-A unit=creatures day=8 phase=Night source=survey-8 reason=new survey
```

Afterward, the entry was:

```json
{
  "value": 120,
  "baseline": 100,
  "last_observed": {"day": 8, "phase": "Night"},
  "observations": [
    {"id":"CAP-0001","value":100,"day":5,"reason":"baseline"},
    {"id":"CAP-0002","value":80,"day":2,"reason":"revision/backdated"},
    {"id":"CAP-0003","value":120,"day":8,"phase":"Night","reason":"new survey"}
  ]
}
```

Observed discrepancy: out-of-order observations are accepted; `last_observed` is overwritten by the latest write rather than the latest chronology; observations contain no `before`, `after`, or consequence. The first value remains the baseline even when a later write is explicitly backdated. This does preserve all raw observations, but it does not directly implement the documented progression-entry shape.

### 2. Counter/observation ID reuse

Before capture, sandbox entry:

```json
{
  "id":"population", "tracking_mode":"counter", "status":"active",
  "current":10, "days_per_cycle":1, "days_remaining":1, "increment":1, "bonus":0
}
```

Command/function call: `capture_metric("population", 99, scope="zone-A", unit="people", day=9, source="survey-9")`.

After capture:

```json
{
  "id":"population", "tracking_mode":"counter", "current":10,
  "value":99, "last_observed":{"day":9,"phase":null},
  "observations":[{"id":"CAP-0004","value":99,"day":9,"source":"survey-9"}]
}
```

`advance(register, 9)` returned `True` and changed `current` from 10 to 11. `report` would prefer `value` (99), while daily advancement uses `current` (11). Thus one ID has two conflicting current values and two semantics. `capture_metric()` validates the existing tracking mode but never switches or rejects a counter entry (`back-end/progression.py:113-123`). This is the clearest incorrect file/record reuse defect.

### 3. `data_editor.py` validation and write behavior

In a separate editor sandbox, `add_record("progression", "entries", {"scope":"x", "unit":"points", "status":"active"}, record_id="bad-entry")` succeeded. Before:

```json
{"last_processed_day":null,"entries":[],"history":[]}
```

After:

```json
{"last_processed_day":null,"entries":[{"id":"bad-entry","scope":"x","unit":"points","status":"active"}],"history":[]}
```

Calling `advance()` on that record failed with:

```text
KeyError: 'days_per_cycle'
```

This is allowed because an empty collection has no template and `add_record()` has no required-field/domain validation. A record can therefore be committed in a state the progression processor cannot consume.

Validation failures were safe in the sandbox:

```text
edit status=not-a-status -> ValueError: status must be one of ['active', 'paused']; file bytes unchanged
edit new_field=1       -> ValueError: 'new_field' is not an existing field ...
edit scope=1           -> ValueError: 'scope' must keep its type (str); got 1
```

A valid edit creates a timestamped backup under `<sandbox>/backups/` and atomically replaces the target. However, direct `edit progression entries ... --set current=99` changed `current` from 10 to 99 while `history` remained `[]`; no before/after progression event, source, cause, or audit receipt was added. `data_editor.py` protects only selected fields and type/status shape, not progression invariants.

`parse_sets()` behavior was verified: `5 -> int`, `"5" -> str`, `true -> bool`, and `null -> None`.

### 4. Cross-file failure and retry

`python /tmp/audit_atomic_failure.py` initialized position `Day 0 / Early Morning`, then `pass_phases()` completed one action and wrote `TEMP_MEMORY.md` as `Day 0 / Morning`. A simulated progression-save failure then occurred:

```text
OSError: simulated progression persistence failure
```

After the failure:

- TEMP_MEMORY: `day: 0`, `phase: Morning`
- progression file: action still `status: active`, `phases_remaining: 2`, started at Early Morning
- in-memory register: action completed and `phases_remaining: 1`/`0` depending on the test action

The comment at `progression.py:298` says counters, history, actions, and day marker commit together, but `pass_phases()` writes Recorder memory at line 272 and the CLI calls `save()` afterward. These are not one transaction.

`python /tmp/audit_retry.py` reproduced retry drift for a two-phase action:

```text
after first failed-to-save equivalent: memory={'day':0,'phase':'Morning'} disk_remaining=2
retry output: position={'day':0,'phase':'Late Morning'}, completed=[], active=['ACT-1']
after retry: memory=Late Morning, disk phases_remaining=1
```

A retry therefore advances the visible position twice while the durable action advances once. There is no operation ID/idempotency key or checkpoint tying the two files together.

## Exposure and boundary findings

1. The design says progression/off-screen state is private (`progression.py:18-20`, rules `game rules.md:321`), but `data/tool_registry.json` registers read-only `off_screen.actions`, `progression.report`, `records.list`, and `records.show`. `records.show` directly serializes backend records, including hidden actions and growth values. These are instruction tools and can expose private state through the CLI/controller path. `controller.py:50-60` also deliberately loads the three hidden backend files into the Head Controller state summary.
2. `TEMP_MEMORY.md` is Recorder-owned by documentation, but progression directly calls `update_session_position()` and exposes `position.set`/`off_screen.pass` as separate write commands. There is no monotonic-position or approval check inside `update_session_position()`; direct script use can overwrite the visible position.
3. `data_editor.py` is a second writer for `progression.json`, in addition to `progression.py`, but does not share progression validation/history rules. It can create incomplete entries and edit active counters without recording causal progression history. This is a distinct ownership boundary failure, even though the backup mechanism itself works.
4. Narration/history, admin proposals/audit, and Markdown editor paths were not reused by progression writes. They are separate at code level. `state_memory.py` intentionally restores them in one broad campaign reset, so reset ownership is collective rather than per-file.

## Rule discrepancies / priority

- **High:** Reject or explicitly migrate counter IDs when `capture_metric()` targets an existing counter. Do not leave `value` and `current` as competing truths.
- **High:** Make phase pass durable as one operation across progression and TEMP_MEMORY, or write a checkpoint/journal and recover deterministically. Current retry can drift time versus action progress.
- **High:** Add schema/domain validation to `data_editor.add_record/edit_record`; at minimum require all active counter fields, validate tracking modes/countdowns, and route counter edits through an auditable progression operation.
- **Medium:** Store explicit observation `before`/`after` (or a baseline marker), source/cause, and consequence; define whether backdated observations are allowed and how chronology is ordered.
- **Medium:** Restrict private backend read commands from player-facing/controller-executable paths, or label them explicitly as GM-only and redact hidden fields.
- **Low:** Validate `history` is an array in `_load_register()` and add tests for malformed registers, capture, editor writes, and failure/retry semantics.

Production file hashes were checked before and after the audit; campaign data remained unchanged.
