# Rules-versus-code and repository hygiene audit

**Task:** `audit_rules_staleness`  
**Scope:** canonical rules, nomenclature, world-frame documents versus source, tests, registries, templates, and stored records.  
**Production changes:** none. This report is a new audit artifact only.

## Canonical documents read in full

- `data/markdown_files/game rules.md` — 6,174 lines
- `data/markdown_files/TERMS_AND_NOMENCLATURE.md` — 285 lines
- `data/markdown_files/CORE WORLD FRAME .md` — 1,605 lines

## Safe checks run

- `PYTHONPATH=back-end python -B -m unittest discover -s test -p 'test_progression.py' -v` — **PASS**, 4 tests.
- `python -B -m py_compile ai_client.py app.py assumption_wizard.py back-end/*.py in-game/*.py out-game/*.py frontend_server.py` — **PASS**.
- Read-only `python -B back-end/progression.py report` — **PASS**, empty register.
- Read-only heading validation via `in-game/index_markdown_headers.py::index_file` — all 10 Markdown files parse; 623 headings.
- Existing `data/markdown_headers.json` compared against freshly parsed headings and content hashes — **MATCH** for all 10 files.
- JSON parse audit over repository JSON — **PASS**, 20 files.
- Pure-function probes of `controller.classify_request/request_mode`, `lead_resolver.compute_numbers`, and temporary-memory progression — completed; no production state written.

## Findings

### F-01 — Gameplay runtime is intentionally unable to execute the documented foreground pipeline

**Classification:** `BLOCKER / rules-versus-code / undocumented operational gap`

**Canonical requirement:** `TERMS_AND_NOMENCLATURE.md:114-132` requires a normal turn pipeline: router → scoped evidence → selected leaf specialists → coverage check → Lead Resolver → dice/clarification continuation → Narrator → Recorder → background phase processing → checkpoint. `TERMS_AND_NOMENCLATURE.md:49-87` requires persisted state gates.

**Implementation evidence:**

- `data/tool_registry.json:5-89` defines six `game_action` commands; all have unresolved needs, and five write records.
- `in-game/runtime.py:221-254` marks operations with missing inputs as `blocked`, writes as `needs_approval`, and placeholder arguments as `unsupported`.
- `in-game/runtime.py:339-361` refuses every write, needs-bearing, or parameterized stage even when `--run` is supplied.
- `data/tool_registry.json` contains no `/new-game`, `/end-day`, pause/resume, status, retry, setup, world-event, rest, combat, or resource commands.

**Confirmed behavior:** `controller.request_mode('{pause}')`, `request_mode('{resume}')`, `request_mode('/end-day')`, and `request_mode('/new-game')` only return labels; they do not persist a gate or dispatch a lifecycle operation.

**Impact:** The documented game loop cannot run end to end. The registry advertises pipeline stages that the safe runtime rejects.

---

### F-02 — Runtime state gates are classified but not implemented

**Classification:** `HIGH / stale-documentation-to-code conflict`

**Canonical requirement:** `TERMS_AND_NOMENCLATURE.md:31-90` defines `setup_required`, `setup_draft`, `setup_review`, `awaiting_clarification`, `awaiting_dice`, `day_end_review`, `world_event_pending`, `new_game_pending`, `new_day_pending`, `paused`, `open`, and `retry`. Pause/resume and day-end flows are specified at `:165-177` and `:199-215`.

**Implementation evidence:**

- `in-game/controller.py:182-227` has only string classification for setup, pause, resume, and day-end.
- `in-game/runtime.py:206-254` persists operation status (`planned`, `blocked`, `needs_approval`, `unsupported`) but not the canonical play gates.
- No production Python source contains `new_game_pending`, `new_day_pending`, `world_event_pending`, `day_end_review`, or `awaiting_dice` as state values.

**Impact:** `/end-day` and `{pause}/{resume}` can be recognized but cannot enforce the required outside-game boundary, approval, event-roll stage, or restart semantics.

---

### F-03 — Rules require a dynamic 1–100 world-event pool; no implementation exists

**Classification:** `BLOCKER / missing feature`

**Canonical requirement:** `game rules.md:331-615` requires explicit trigger-owned numbers 1–100, exact transfer accounting, one d100 roll, tier restriction, Nothing semantics, and transparent records. `TERMS_AND_NOMENCLATURE.md:199-212` requires day-end world-pool review and a saved d100 event.

**Implementation evidence:**

- `data/models.json:90-94` contains only a prompt for the `world` specialist.
- `in-game/controller.py:193` recognizes the word `d100`, but has no pool or event resolver.
- `grep` over production Python for `event pool`, `number pool`, `world_event`, `Resting Rules`, `Resource Usage`, and `Combat State Result` found no implementation symbols.
- No world-pool JSON/state file exists under `data/` or `back-end/data/`.

**Impact:** A specialist prompt is not an event engine; there is no source of truth that can prove unique ownership of 1–100, transfers, event tier, or no-reroll behavior.

---

### F-04 — Rest, resource-ledger, combat, and structured turn-result requirements are not enforced

**Classification:** `BLOCKER / missing feature / undocumented behavior`

**Canonical requirements:**

- `game rules.md:620-737` requires rest recovery percentages, passive recovery, daily minimum rest, stacking, and explicit rest tracking.
- `game rules.md:785-1160` requires combat types, action-vs-reaction exchanges, initiative, modifier sweep, validity, resource tracking, and encounter timing.
- `game rules.md:3860-4079` requires explicit resource logs and central-ledger consistency.
- `game rules.md:4200+` requires exact noncombat/combat presentation sections and result tables.

**Implementation evidence:**

- `in-game/lead_resolver.py:43-48,181-194` computes only `stat + modifier + skill + d20 - task`.
- `in-game/narrator.py:40,145-170` asks for free-form prose, records only word count, and appends prompt/narration to `data/history.json`; it does not require Day/Phase, calculations, result state, resource tables, XP tables, status, position, or relationship tables.
- `in-game/recorder.py:203-233` records selected temporary facts, not HP/MP/SP/material/currency usage logs.
- `back-end/progression.py:252-277` advances phases and completes an off-screen action but never applies rest, passive consumption, resource changes, XP, world events, or NPC autonomy rules.

**Safe probe:** `compute_numbers({'stat_value':30,'modifier_total':10,'skill_value':20,'task_value':0,...}, d20=20)` returns `action_value=80,result=80`; there is no noncombat `Outcome` cap or result-band enforcement in this code path. `pass_phases` with result `0` returns `success`, while the canonical noncombat bands define 0–3 as Partial Success.

---

### F-05 — Lead Resolver is a generic approximation, not the canonical resolution assembly protocol

**Classification:** `HIGH / rules-versus-code conflict`

**Canonical requirement:** `game rules.md:1660-1744` requires domain/method definition, relevant-stat selection, modifier sweep with included/excluded reasons, world-reality task construction, real-world scaling, validity, and `Outcome = Action Value − Task Value`. Combat has a separate action/reaction process at `:785-1160`.

**Implementation evidence:** `in-game/lead_resolver.py:213-227` asks a model to estimate four bounded integers, then performs one generic arithmetic formula. `NUMBER_RANGES` at `:43-48` caps stat/modifier/skill/task values at 30/10/20/60, despite canonical tier bands reaching 500+ and task values 2000+ for Tier 6. No code validates action validity, domain method, excluded modifiers, combat initiative, reactions, approach, facility, lineage, cognitive-assistance percentages, or ECS boundaries.

**Impact:** The specialist prompt may mention the rules, but the executable arithmetic and validation silently discard most canonical mechanics.

---

### F-06 — Canonical documents conflict on starting modifier choice counts

**Classification:** `CANONICAL CONFLICT / implementation gap`

**Conflict:**

- `game rules.md:28-42,63-75` requires three Stat Modifier choices per slot, five combined Skill/Spell options with one selected, and ten Effect Modifier options with three selected.
- `TERMS_AND_NOMENCLATURE.md:112` and `:220-230` says Create Stat Modifier and Create Effect Modifier each produce exactly five choices.

**Implementation evidence:** `data/models.json:60-69` has generic design prompts but no enforceable count; no setup state machine exists to reconcile or validate either version.

**Impact:** A setup implementation would not know whether Effect Modifier creation is 5 choices or the new-game batch is 10 choices/3 selected. This must be resolved as canon before code can safely implement setup.

---

### F-07 — Canonical filename references are stale; Admin Editor cannot target the live world frame

**Classification:** `HIGH / stale reference / dead target`

**Canonical/reference evidence:**

- `TERMS_AND_NOMENCLATURE.md:263-273` references `Branch Registry.md`, `game rules (1).md`, and `🌍 CORE WORLD FRAME (REFINED).md`.
- `out-game/templates/README.md:7-14` repeats the old world-frame and Branch Registry names.
- `data/markdown_files/CORE WORLD FRAME .md:19` correctly references `game rules.md`, but later old-name references remain at `:125,157,259,1042,1193`.

**Repository evidence:** Actual files are `data/markdown_files/game rules.md` and `data/markdown_files/CORE WORLD FRAME .md`; `data/markdown_files/Branch Registry.md`, `data/markdown_files/game rules (1).md`, and `data/markdown_files/🌍 CORE WORLD FRAME (REFINED).md` are missing.

**Implementation evidence:** `out-game/admin_editor.py:49-57` allowlists only `🌍 CORE WORLD FRAME (REFINED).md`. Read-only `_target_summary(data/markdown_files)` returned six targets and omitted the world frame. `frontend_server.py:39-48` aliases both frame names, masking the mismatch rather than fixing the Admin Editor target.

**Impact:** Approved lore edits cannot be planned for the actual live world-frame file; Branch Registry routing has a documented target but no live registry file.

---

### F-08 — Branch Registry is referenced and templated but absent; branch creation is not connected to branch routing

**Classification:** `HIGH / orphaned template / missing state`

**Evidence:**

- `TERMS_AND_NOMENCLATURE.md:215,265` requires candidate/unlocked branch state in `Branch Registry.md`.
- `out-game/templates/branch_registry.md` exists, and `frontend_server.py:214-223` creates draft files under `data/markdown_files/branches/`.
- No `data/markdown_files/Branch Registry.md` exists.
- No production code reads a Branch Registry, checks `status: unlocked`, or routes specialists from branch tags. `in-game/specialists.py` loads all registry models from `data/models.json`; it does not consult branch records.

**Impact:** The documented branch state machine is not represented in live data. Frontend-created branch drafts are not integrated with specialist routing or unlock approval.

---

### F-09 — Specialist runner and result paths are duplicated and inconsistent

**Classification:** `MEDIUM / duplicate implementation / dead defaults`

**Evidence:**

- `in-game/specialists.py` and `test/test_specialists.py` both define `NON_SPECIALIST_MODELS`, `SPECIALIST_OUTPUT_CHARTER`, JSON extraction, scoped evidence loading, and result writing.
- `in-game/specialists.py:40` defaults to `logs/specialist_results.json`.
- `in-game/lead_resolver.py:37` and `in-game/recorder.py:40` default to `logs/specialist_test_results.json`.
- The repository has no root `logs/` directory, so all three defaults are currently absent.
- `data/tool_registry.json:15-38` passes a placeholder result path to `in-game/specialists.py`, while `lead.resolve` has no results-path argument and therefore falls back to its incompatible default.

**Impact:** Direct chaining by defaults is broken; the test runner remains a second implementation with a misleading production-like name.

---

### F-10 — Two incompatible off-screen-action stores exist

**Classification:** `MEDIUM / duplicate registry / orphaned data model`

**Evidence:**

- `back-end/progression.py:200-249,252-277` stores phase actions in `back-end/data/progression.json` with `ACT-####` IDs and resolves them itself.
- `back-end/data_editor.py:43-58` separately exposes `back-end/data/outside_actions.json` with `OUT-####` IDs and a similar `actions` collection.
- `back-end/data/outside_actions.json` is included in controller summaries and reset snapshots, but `progression.py` never reads it; the `outside` alias is only a generic editor path.
- `back-end/data/growth_tracker.json` is likewise a schema/reset/editor record with no progression-engine consumer.

**Impact:** It is unclear which store is authoritative for the canonical off-screen action register. Edits through `records.add/edit outside` do not affect phase processing.

---

### F-11 — Persistent Markdown storage boundary is bypassed by alternate frontends

**Classification:** `HIGH / rules-versus-code conflict / undocumented behavior`

**Canonical requirement:** `TERMS_AND_NOMENCLATURE.md:275-285` requires persistent Markdown to pass through the outside-game Admin Agent and approved Admin Editor, with only TEMP_MEMORY and the stated setup exception outside that path.

**Implementation evidence:**

- `frontend_server.py:176-202,325-334` directly saves arbitrary Markdown after `bool(payload.get('approved'))`; it does not call Admin Agent/Admin Editor. A non-empty string such as `"false"` is truthy.
- `app.py:50-65` also directly writes Markdown documents and only creates a backup.
- `frontend_server.py:211-237` directly creates branch/record files outside Admin Editor.

**Impact:** The UI can create or replace persistent canon without the canonical proposal, approval, hash-bound append-only edit flow. This is an undocumented competing write path.

---

### F-12 — Hidden/private state is sent to the controller model without a visibility projection

**Classification:** `HIGH / privacy boundary violation / undocumented behavior`

**Canonical requirement:** `TERMS_AND_NOMENCLATURE.md:132,256-258,285` says specialists receive scoped evidence and private runtime state is not player-facing canon; `game rules.md:321` keeps unrevealed off-screen changes private until learnable.

**Implementation evidence:** `in-game/controller.py:237-269` puts every Markdown excerpt plus `history`, `lead_resolution`, `progression`, `outside_actions`, and `growth_tracker` samples into `current_state_summary`; `route` injects that summary into the controller model prompt at `:303-317`.

**Impact:** The implementation has no deterministic player-known/private-state filter before an AI provider call. This is a confirmed data-boundary mismatch, although it is not by itself proof that a player-facing leak occurred.

---

### F-13 — Canonical heading/evidence metadata is malformed in `game rules.md`

**Classification:** `MEDIUM / repository hygiene / evidence-index defect`

**Evidence:** `data/markdown_files/game rules.md:620` contains `...Core Principle...**## Resting Rules` on one physical line. Consequently `Resting Rules` is not a Markdown heading to the indexer; its child headings at `:622+` are indexed under the Dynamic World Event Engine evidence path, e.g. `:623` uses `game_rules_1.game_rules.dynamic_world_event_engine.1_rest_recovery_by_duration`.

**Safe check:** `index_file` validates the current index exactly, but it also confirms the malformed structure is consistently indexed; it does not repair it.

**Impact:** Specialist retrieval and heading-targeted Admin Editor operations can scope rest rules under the wrong parent, and the evidence IDs do not describe the actual intended section hierarchy.

---

### F-14 — Template catalog contains redundant and orphan-candidate files

**Classification:** `LOW/MEDIUM / repository hygiene`

**Evidence:**

- `out-game/templates/active_skill.md`, `effect_modifier.md`, and `equipment.md` are byte-identical (`#### {name}` plus the same three labels).
- `out-game/admin_editor.py:58-71` allowlists only 12 templates, while the directory contains 55 Markdown templates; many are not reachable from Admin Editor's allowed-template path.
- Read-only filename search found no production consumer for candidates such as `active_skill.md`, `effect_modifier.md`, `equipment.md`, `facility.md`, `generated_event.md`, `pool_adjustment.md`, `resource_consequence.md`, `session_modifier.md`, `state_change.md`, and `world_state_change.md` beyond the template directory or generic UI listing.
- `frontend_server.py:275` lists all templates, creating a second catalog with broader reach than Admin Editor.

**Impact:** Template ownership and authority are ambiguous; identical templates can drift independently, and unused templates make it hard to know which output contract is live.

## Confirmed healthy areas

- All canonical Markdown files are readable and the existing heading index matches current source headings and content hashes.
- `test/test_progression.py` covers countdowns, idempotent repeated days, paused entries, negative increments, non-integer bonuses, and independent averages; all four tests passed.
- Python compilation and JSON parsing passed.
- `back-end/progression.py` correctly enforces the nine phase names through `in-game/recorder.py::PHASES` and advances a temporary position across phase boundaries.

## Priority order

1. Implement one persisted lifecycle/foreground dispatcher or explicitly mark the current runtime as non-playable.
2. Resolve canonical filename and starting-choice conflicts; add the live Branch Registry or remove its references.
3. Implement authoritative world-event, rest, resource, combat, and result-state records before expanding specialist prompts.
4. Replace generic Lead Resolver bounds/arithmetic with domain-aware validated resolution and separate combat/noncombat paths.
5. Choose one specialist runner and one off-screen action store; remove or quarantine duplicate defaults and test code.
6. Route every persistent Markdown write through one approval-bound editor and add a private-state visibility projection.
7. Repair the malformed `Resting Rules` heading/evidence metadata and prune or explicitly register template files.
