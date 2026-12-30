# `data/tool_registry.json` replacement checklist

This is the implementation contract for the next registry. It is deliberately **not** a list of scripts that may be blindly executed: pipeline stages, setup operations, and writes require an adapter/approval boundary.

## 1. Registry migration requirements

- [ ] Replace the version-1 `commands`-only file with the v2 manifest shape:
  - `schema_version: 2`
  - `project_root: "."`
  - `controller.entrypoint: "in-game/controller.py"`
  - `controller.runtime: "in-game/runtime.py"`
  - `scripts`, `pipelines`, and `exclusions` objects.
- [ ] Update `in-game/controller.py::load_commands`, routing, and `in-game/runtime.py` to read v2 command records. Until that migration is complete, do **not** install the v2 file: the current loader requires a top-level `commands` object and only accepts `instruction`/`game_action` kinds.
- [ ] Preserve the following command-record fields for every routable command: `id`, `script`/`argv`, `kind`, `writes`, `needs`, `description`, `approval`, `safe_auto_run`, and `status`.
- [ ] Add validation for `source_class` (`production|test|ui|library`), `access` (`direct|pipeline|internal|excluded`), `status` (`active|blocked|deprecated|migration_required`), `approval` (`none|explicit_player|authorized_delegation|two_phase_player`), and `kind` (`instruction|game_action|pipeline_stage|support`). Reject `test`, `ui`, and `library` entries unless `access: excluded`.
- [ ] Add placeholder resolution and repeatable/optional argument handling before enabling any parameterized command. A literal `{placeholder}` must never reach a subprocess.
- [ ] Separate `writes` (filesystem effect) from `approval` (player authorization). `admin.question` writes proposal/result files but does not require player approval to create its pending proposal; its catalog record must say `approval: none` and `safe_auto_run: false` unless an OOC adapter imposes a separate policy.

## 2. Exact command catalog

For each row, register the exact `script` and `args` template shown. `writes` lists persistent outputs. `needs` lists values the controller must collect before dispatch. Descriptions are the text exposed to the controller.

### Runtime and controller boundary

| Key | Script | Args / placeholders | Writes | Kind | Needs | Description |
|---|---|---|---|---|---|---|
| `controller.route` | `in-game/controller.py` | `[{request}]` (optional `--run`) | `data/tool_requests.json` only when unrouted; AI call log | `support` | `request` | Classify a request, inspect live state, and select registered commands; it does not mutate campaign state directly. |
| `runtime.operation.plan` | `in-game/runtime.py` | `[{request}]` | `data/runtime_operations/OP-####.json` | `support` | `request` | Plan a registry-backed operation and persist its checkpoint without executing it. |
| `runtime.operation.run` | `in-game/runtime.py` | `[{request}] --run` | `data/runtime_operations/OP-####.json`; child-command outputs | `support` | `request` | Execute an approved/resolved operation through the checkpointed runtime. |
| `runtime.operation.resume` | `in-game/runtime.py` | `--resume {operation_id} --run` | `data/runtime_operations/{operation_id}.json`; child-command outputs | `support` | `operation_id` | Resume a failed or pending operation from its checkpoint. |

`controller.route` and the runtime commands are infrastructure entries, not ordinary game tools. They must not be offered as selectable child commands to the controller itself.

### Foreground pipeline stages

| Key | Script | Args / placeholders | Writes | Kind | Needs | Description |
|---|---|---|---|---|---|---|
| `foreground.evidence.build` | `in-game/evidence_bundle.py` | `--source {source}` `--index {index}` `--registry {registry}` `--output {output}` `--limit {limit}`; optional `--only {specialist...}`, `--no-refresh`, `--no-ai-index` | `data/evidence_bundles.json`; normally `data/markdown_headers.json`; AI log when indexing | `pipeline_stage` | specialist registry; source/index/output paths when non-default | Build specialist-specific evidence from Markdown headings. |
| `foreground.specialists.run` | `test/test_specialists.py` | **Do not register as executable.** | test result files | `pipeline_stage` | player request | Blocked: the current specialist runner is test code. Replace it with a production runner before activating the foreground pipeline. |
| `foreground.lead.resolve` | `in-game/lead_resolver.py` | `--registry {registry}` `--results {results}` `--output {output}` | `data/lead_resolution.json`; AI call log | `pipeline_stage` | successful specialist results | Reconcile specialist findings and character references into one validated numeric resolution. |
| `foreground.dice.roll` | `in-game/dice.py` | `--sides {2..1000}` `--count {1..100}` | none | `support` | sides, count; operation/roll id from adapter | Generate random dice values. Internal only: standalone output is not persisted or linked to an operation. |
| `foreground.narrator.write` | `in-game/narrator.py` | `--lead {lead}` `--output {output}` `--history {history}` | `data/narration.json`, appends `data/history.json`; AI call log | `pipeline_stage` | completed lead resolution | Turn an approved lead resolution into player-facing narration and history. |
| `foreground.recorder.record` | `in-game/recorder.py` | `--turn-id {turn_id}`; optional `--note {note}`, `--memory {memory}` | `data/markdown_files/TEMP_MEMORY.md`; AI call log | `pipeline_stage` | completed turn id; lead/results/provisional material | Record important temporary facts for a completed turn; rerunning the same turn id is idempotent. |

### Backend progression and records

| Key | Script | Args / placeholders | Writes | Kind | Needs | Description |
|---|---|---|---|---|---|---|
| `progression.report` | `back-end/progression.py` | `report` | none | `instruction` | none | Show daily progression counters. |
| `off_screen.actions` | `back-end/progression.py` | `actions` | none | `instruction` | none | List hidden off-screen actions and their statuses. |
| `progression.advance` | `back-end/progression.py` | `advance {day}` | `back-end/data/progression.json` | `pipeline_stage` | day number | Apply one unprocessed day to progression counters. |
| `position.set` | `back-end/progression.py` | `init --day {day} --phase {phase}`; phase must be one of `Early Morning`, `Morning`, `Late Morning`, `Midday`, `Mid Afternoon`, `Late Afternoon`, `Evening`, `Night`, `Midnight` | `data/markdown_files/TEMP_MEMORY.md` | `pipeline_stage` | day number, phase name | Initialize or overwrite the visible session position. This is not one-time guarded by the script. |
| `off_screen.add` | `back-end/progression.py` | `add --actor {actor} --action {action} --phases {1..27}` | `back-end/data/progression.json` | `pipeline_stage` | actor, action, phase count; initialized position and lead resolution | Start a hidden off-screen action using the latest lead numbers. |
| `off_screen.pass` | `back-end/progression.py` | `pass --steps {1..27}`; `--steps` is optional in the CLI and defaults to `1` | `back-end/data/progression.json`, `data/markdown_files/TEMP_MEMORY.md` | `pipeline_stage` | optional step count (default `1`); initialized position | Advance phases, update hidden actions, and update the visible session position. It has a time effect and must not be treated as a no-time instruction. |
| `off_screen.interrupt` | `back-end/progression.py` | `interrupt {action_id} --reason {reason}` | `back-end/data/progression.json` | `pipeline_stage` | action id, reason | Interrupt an active hidden action and record why. |
| `records.list` | `back-end/data_editor.py` | `list` | none | `instruction` | none | List backend record files and their record counts. |
| `records.show` | `back-end/data_editor.py` | `show {file} {collection}`; optional record form: `show {file} {collection} {record_id}` | none | `instruction` | file (`progression|outside|growth`), collection, optional record id | Show a backend collection or one record. Implement the collection and record forms as separate adapter variants or resolve the optional argument before execution. |
| `records.add` | `back-end/data_editor.py` | `add {file} {collection}`; optional `--id {record_id}`; repeat `--set {field=value}`; optional `--allow-new-fields` | selected backend JSON (`progression.json`, `outside_actions.json`, or `growth_tracker.json`) and `back-end/data/backups/*` | `instruction` | file, collection, one or more field/value pairs; optional id and allow-new-fields flag | Add a backend record with validation and a backup. Requires explicit player approval before mutation. |
| `records.edit` | `back-end/data_editor.py` | `edit {file} {collection} {record_id}`; repeat `--set {field=value}`; optional `--allow-new-fields` | selected backend JSON and `back-end/data/backups/*` | `instruction` | file, collection, record id, one or more field/value pairs; optional allow-new-fields flag | Edit an existing backend record with type/protection checks and a backup. Requires explicit player approval before mutation. |

### Saved state and setup

| Key | Script | Args / placeholders | Writes | Kind | Needs | Description |
|---|---|---|---|---|---|---|
| `state.show` | `back-end/state_memory.py` | `show` | none | `instruction` | none | Show the saved blank-game baseline metadata and included files. |
| `state.capture` | `back-end/state_memory.py` | `capture` | `data/game_state.json` | `instruction` | explicit setup context | Capture/replace the saved campaign-state baseline. This is maintenance-only and must never be automatic. |
| `state.reset` | `back-end/state_memory.py` | `reset --approve` | all files listed by `STATE_FILES`; external `*-before-state-restore-YYYYMMDD-HHMMSS.zip` backup | `instruction` | explicit player approval | Restore the saved blank-game state after an explicit approval. Keep `--approve` mandatory; do not represent this as a no-input safe command. |
| `setup.specialist.create` | `in-game/create_specialist.py` | direct: `--type {branch|character} --name {name} --use {use} --system-prompt {system_prompt}`; optional `--character {character}`, `--registry {registry}`, `--replace`; AI path: `--prompt {prompt}` with optional `--registry {registry}`/`--replace` | `data/models.json`; AI call log for prompt path | `instruction` | complete direct fields or prompt; explicit setup approval | Create or replace a branch/character specialist. Setup/admin operation, not an ordinary game action. |
| `setup.assumption.fill` | `assumption_wizard.py` | `--gap {gap}`; optional `--character {character}`; required authorization flag `--authorize` | `data/provisional_records.json`; AI call log | `instruction` | gap; optional character; player-authorized delegation | Fill a bounded provisional gap only after the player authorizes delegation. It never writes canon. |

`setup.state.capture`, `setup.state.show`, and `setup.state.reset` may be aliases for `state.capture`, `state.show`, and `state.reset`; do not create duplicate executable implementations.

### OOC administration

| Key | Script | Args / placeholders | Writes | Kind | Needs | Description |
|---|---|---|---|---|---|---|
| `admin.question` | `out-game/admin_agent.py` | `--question {question}`; optional `--only {specialist...}`, `--reuse-results` | `data/admin_proposals.json`, `data/admin_specialist_results.json`; currently invokes test runner; AI log | `instruction` | OOC question; optional specialist filter/reuse flag | Analyze an out-of-character question and save a pending proposal; it does not edit campaign Markdown. **Blocked until the specialist-runner adapter is replaced.** |
| `admin.editor.plan` | `out-game/admin_editor.py` | `plan {proposal_id} --approve` | `data/admin_edit_plans.json`, proposal status in `data/admin_proposals.json` | `instruction` | approved proposal id (for example `AP-0001`) | Convert an approved proposal into exact append-only campaign-file edits; writes no campaign Markdown. |
| `admin.editor.apply` | `out-game/admin_editor.py` | `apply {plan_id} --approve` | allowed campaign Markdown, `data/admin_audit.json`, plan/proposal statuses | `instruction` | approved plan id (for example `EP-0001`) and second approval | Apply a previously approved, hash-bound edit plan and write an audit receipt. |
| `support.markdown_index.build` | `in-game/index_markdown_headers.py` | `--source {source}` `--output {output}`; optional `--no-ai` | `data/markdown_headers.json`; AI log unless `--no-ai` | `support` | source/output when non-default | Rebuild the Markdown heading index after an approved Markdown change. Internal maintenance only. |

## 3. Required pipelines

- [ ] `foreground.player_turn`: `controller.route` -> `foreground.evidence.build` -> **production specialist runner adapter** -> `foreground.lead.resolve` -> `foreground.narrator.write` -> `foreground.recorder.record`.
- [ ] `ooc.admin`: `controller.route` -> `admin.question` -> player review -> `admin.editor.plan` -> second player approval -> `admin.editor.apply` -> `support.markdown_index.build`.
- [ ] `new_game_setup`: `state.show` -> explicit player approval -> `state.reset` (only when requested) -> `setup.specialist.create` -> `position.set`.
- [ ] `runtime.operation`: `controller.route` -> `runtime.operation.plan/run/resume`.
- [ ] Do not expose pipeline definitions as commands. The controller plans dynamically from the tool registry and request rules.

## 4. Mandatory adapter/blocker list

- [ ] **Production specialist runner:** `test/test_specialists.py` is `source_class: test`, `access: excluded`, `status: migration_required`; never register it as a normal tool. Implement a production runner with an explicit output path and register that replacement as `foreground.specialists.run`.
- [ ] **Admin-agent adapter:** `out-game/admin_agent.py` directly launches the excluded test runner. Replace that dependency or wrap it behind the same production runner before marking `admin.question` active.
- [ ] **Parameterized command adapter:** resolve placeholders, optional args, repeatable `--set`, list-valued `--only`, and safe shell-free argv construction for records/admin/setup commands.
- [ ] **Dice persistence adapter:** standalone rolls need an operation/roll id and persisted result before they can be safely retried or exposed. Until then, keep `foreground.dice.roll` internal.
- [ ] **Foreground dispatcher:** no current script executes the complete player-turn pipeline. Do not claim the pipeline is active merely because its stage commands are cataloged.
- [ ] **Approval/checkpoint adapter:** write commands currently have no shared transaction or approval token. Enforce approval in the dispatcher, not only in registry metadata; do not route `off_screen.*`, `records.*`, `position.set`, or `state.capture` as automatic commands.
- [ ] **Clarification/resume adapter:** no current handler stores missing inputs and resumes a partially completed pipeline. Keep unresolved parameterized stages blocked until this exists.

## 5. Explicit exclusions

Register these only under `exclusions` (or omit them), never as normal controller tools:

- `test/test_specialists.py` — test-only specialist runner; migration required.
- `test/test_create_specialist.py` and `test/test_progression.py` — tests.
- `app.py` — Streamlit frontend; no controller command.
- `ai_client.py` — low-level service library; no controller command.
- Dynamic pipeline definitions — not a separate CLI or executable tool; the controller plans directly from the registry.
- `out-game/templates/*` — templates/resources, not commands.
- `__pycache__/*` — generated artifacts.

## 6. Acceptance checks before replacing the live file

- [ ] Every active `script` exists, is a `.py` file, and resolves under the project root.
- [ ] Every `args` template matches the target `argparse` contract exactly.
- [ ] No active command has unresolved placeholders at execution time.
- [ ] No `test`, `ui`, or `library` source is routable.
- [ ] Only `progression.report`, `off_screen.actions`, `records.list`, `records.show`, and `state.show` are eligible for automatic execution, and only when all required inputs are resolved.
- [ ] `state.reset`, admin edit operations, backend writes, position initialization, and setup changes remain approval-gated.
- [ ] A registry validation test rejects the old `state.reset` no-input approval mistake, missing optional record arguments, unsupported repeatable placeholders, and `off_screen.pass`'s incorrect no-time classification.
