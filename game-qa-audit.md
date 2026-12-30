# Game technical and integration audit

## 1. Executive summary

**Release assessment: gameplay orchestration is incomplete.** The individual components can operate with supplied inputs, but the checkpointed runtime deliberately blocks writes, parameterized commands and game actions. The documented lifecycle is therefore not available end to end through the runtime. The JavaScript frontend is a separate Markdown editor.

The isolated component simulation completed 1,000 iterations with deterministic fake AI responses. This is not 1,000 playable turns through the controller. No live provider calls were made. Production files were not modified.

## 2. Architecture and dependencies

- CLI: controller.py classifies requests and calls AIClient for command selection. runtime.py plans and checkpoints subprocess stages.
- Evidence: index_markdown_headers.py → markdown_headers.json → evidence_bundle.py → evidence_bundles.json → specialists.py.
- Resolution: specialists results → lead_resolver.py + dice.py → lead_resolution.json → narrator.py → narration.json and history.json → recorder.py → TEMP_MEMORY.md.
- Backend: progression.py owns counters and hidden actions; data_editor.py edits backend records; state_memory.py captures and restores a fixed list of campaign files.
- Administration: admin_agent.py creates pending proposals → admin_editor.py stages edits, checks hashes, appends Markdown and writes receipts.
- Web: frontend/app.js → HTTP endpoints in frontend_server.py → Markdown validation, backup and save. It does not call runtime.run_operation. app.py is a separate Streamlit entrypoint that does call it.
- Dependencies include Python 3.12, openai, python-dotenv and streamlit for app.py. The JavaScript editor needs no Node build.

## 3. End-to-end results

The direct component path worked with one selected specialist, canned model outputs, a fixed d20 and an in-memory counter. Evidence indexing ran once without AI, producing 623 headings across 10 files. The bundle builder produced 24 bundles. Each iteration ran specialists, resolver, narrator, recorder and counter advancement. The counter reached 1010 from 10. The simulation bypassed controller routing, coverage, approval and automatic phase scheduling. It overwrote scratch outputs in the sandbox and appended scratch history and memory.

The checkpoint runtime succeeded on a read-only report, blocked a game write plan and blocked parameterized work. A two-stage read-only test saved the first success, failed the second and retried only the failed stage. Recovery selected safe_pause for the invalid argument error, although manual resume still retried it.

The admin proposal and a single-unit staged approval worked with mocked AI/stage generation. A multi-unit failure after the first write left the session stale and prevented reapproval.

## 4. Test matrix

| Area | Result | Evidence |
|---|---|---|
| Python compilation/import | PASS | All 22 files compiled and imported in isolated subprocesses with project paths configured. |
| JSON parsing | PASS | All copied JSON files parsed. |
| Registry paths | PASS | controller.load_commands accepted all 32 entries. |
| Registry arguments | PARTIAL | Literal options were inspected against CLI definitions. Full placeholder binding and optional/repeated arguments are not supported by runtime. Initial help probes using dummy values produced argparse errors and do not prove invalid flags. |
| Progression unit tests | PASS | Four unittest cases passed. |
| Foreground direct components | PARTIAL | 1,000 mocked iterations passed. Real router, live AI, coverage and automatic orchestration unverified. |
| OOC administration | PARTIAL | Mock proposal and single-unit approval passed. Provider failure between units breaks retry. |
| New game | NOT IMPLEMENTED | No executable setup state machine found in the inspected Python runtime. Reset and classification exist. |
| Pause/resume/end-day/clarification | PARTIAL | Mode classification exists. No persisted play gate or complete lifecycle handling found. /retry is classified as a generic instruction. |
| Runtime failure/retry | PARTIAL | Checkpointed read-only sequence tested; writes, parameterized stages and approval execution blocked by design. |
| AI logs | PARTIAL | Existing log extraction passed; replay tested with a fake client only. Live replay intentionally not called. |
| Observations and editor | PASS | Captured 12 → 3 → 20, added growth record and edited 10 → 5 with sandbox backups. |
| JavaScript frontend | PARTIAL | HTTP home, JS, files and templates returned 200. Security failures below. No runtime endpoint found. |
| Hidden-state isolation | PARTIAL | Narrator receives resolved text and character reference; there is no deterministic visibility filter on resolved text. |
| File ownership | PARTIAL | Recorder and admin have distinct code paths, but web creation and direct editing bypass admin workflow for unprotected files. |
| Obsolete references | PARTIAL | Template README and terms refer to old world-frame filename; Streamlit app remains an alternate frontend. |

## 5. Broken handoffs and failure reproduction

Run write tests only on a disposable copy. Commands below use the repository root of that copy. Python commands use -B to suppress bytecode writes.

1. **Gameplay blocked.** In runtime.py, _plan_operation marks writes needs_approval or missing needs blocked. run_operation returns before execution. In _execute_stage no write adapter exists. Reproduce with a routed game_action selecting narration.generate and run_operation(..., run=True). The sandbox test returned blocked. An actual AI route may choose a different plan.
2. **Admin stage recovery.** In out-game/admin_editor.py, stage_approve writes the target and audit before generating the next unit and saving session state. In a sandbox start a multi-unit status_sheet session, make _generate_stage raise RuntimeError('simulated provider failure') on the next call, and approve. The next approval raised ValueError('status sheet.md changed since this staged unit was shown').
3. **Frontend file traversal.** frontend_server.py Handler.do_GET joins an unchecked static path to FRONTEND_DIR. Start python -B frontend_server.py in the copy and request GET /../data/game_state.json with a client preserving the path. The local HTTP test returned 200 and 326058 bytes. Use curl.exe --path-as-is http://127.0.0.1:8000/../data/game_state.json. Never expose the server to an untrusted network before fixing this.
4. **Template traversal.** POST /api/files/create with JSON {"kind":"record","filename":"qa.md","template":"../../data/game_state.json"} in the copy. It returned 201 and created a draft. create_file and skeleton_from_template accept paths outside the template directory.
5. **Approval type coercion.** PUT /api/files/status%20sheet.md with JSON {"content":"test","approved":"false"} in the copy. It returned 200. Handler.do_PUT uses bool(payload.get('approved')), so nonempty strings authorize writes. The test also showed content validation accepted the arbitrary text.
6. **No setup/lifecycle executor.** Search the Python files for /new-game, /end-day and pause. controller.request_mode recognizes labels, but there is no setup gate implementation in runtime.py. Run python -B back-end/state_memory.py reset without approval to observe 'Error: Resetting the campaign requires --approve'. Reset with approval is a snapshot restore, not character creation.
7. **Replay log path mismatch.** ai_client.py defaults to logs/ai_calls.json under the project, whereas runtime.py defaults to data/logs/ai_calls.json. Set AI_LOG_FILE or pass --ai-log explicitly. Extraction with a missing log returned 'Runtime error: AI call log does not exist: missing.json'.
8. **Stale defaults.** lead_resolver.py and recorder.py default to logs/specialist_test_results.json while specialists.py writes its own default results location. Pass --results to the resolver or results_path/results_path equivalent to the relevant function. Verify default paths in the copied tree before chaining commands.

## 6. Rules versus implementation

- game rules.md requires separately approved starting choices, time phases and visible calculation presentation. Setup choice orchestration and structured turn presentation were not found in runtime.
- TERMS_AND_NOMENCLATURE.md describes a Turn Router, exact leaf activation, coverage check, clarification/dice continuation and checkpoint. Controller uses model-selected commands; evidence_bundle builds for all models by default, including non-leaf models. No dedicated coverage gate was found.
- Pause and resume labels do not persist the documented open/paused/new_game_pending/new_day_pending gates. /end-day has no complete review/approval/world-event flow.
- CORE WORLD FRAME establishes dynamic world development and hidden developments. progression supports counters and hidden timed actions, but this does not implement the full world-event or autonomous simulation rules.
- The lead computes stat + modifier + skill + d20 − task in code, but values are model estimates and output does not independently enforce the full rules. Narrator records an over-limit flag without rejecting excessive length.

## 7. Data ownership and persistence

- TEMP_MEMORY.md is Recorder-owned, including current session position. History stores player prompt and narration. narration.json and lead_resolution.json are latest-result files. Admin proposals, staged sessions and audit receipts have separate JSON stores.
- State reset uses a fixed STATE_FILES list. New frontend-created Markdown files and frontend_file_registry.json are outside the snapshot list and can survive reset. Audit and operation checkpoints also need explicit retention policies.
- stage_approve is not transactional across Markdown, audit and session files. Atomic replacement of individual files cannot guarantee multi-file consistency.
- AI logs contain full prompts and responses. The thread lock in ai_client.py protects only one process; concurrent subprocesses can lose updates. Logs may contain hidden state and sensitive prompts.

## 8. Security and privacy

Static path traversal exposes files beyond the frontend directory. Restrict static serving to an explicit asset allowlist and resolve all paths within their allowed roots. Validate template names against a catalog. Require literal JSON true for approval, a current hash and a validated content schema. Add origin/CSRF protection and authentication if exposing the server beyond a trusted local process.

Controller.current_state_summary includes hidden backend samples and sends them to the configured AI provider. Narrator accepts the lead's final_result and open_questions without a visibility check. This is a potential disclosure path, not proof of a live leak. Introduce a player-visible projection and test with sentinel private facts. Treat logged prompts as private data.

## 9. Priority-ranked fixes

### Critical
- Close frontend static and template traversal before sharing the server.
- Enforce real approval types and authorization at every write boundary.

### High
- Implement a persisted turn and lifecycle orchestrator with explicit approval, clarification and dice gates.
- Make staged edits recoverable across provider or disk failure using durable transaction state and idempotent receipts.
- Restrict narration to approved visible facts and test hidden-state leakage.

### Medium
- Bind and validate registry arguments centrally; separate writes from approval policy.
- Unify result/log paths, operation IDs and per-turn provenance. Lock shared logs across processes.
- Extend reset ownership to dynamically created records and define retention for audit files.
- Add integration tests for setup, day-end, retry, frontend/CLI consistency and failure recovery.

### Low
- Update stale filenames and template documentation.
- Mark app.py as legacy if retained, and improve CLI validation messages.

## 10. Reproduction and limits

Use a copy without .env and disable live AI calls. The audit used the original files as read-only input and created temporary copies. The component simulation used deterministic fake AI and did not test model quality, live API reliability, browser interaction or all game mechanics. Existing test_create_specialist.py and test_specialists.py are executable integration scripts that can call AI and write files, so they were imported but not run against live services.

Basic checks from the copy

~~~powershell
python -B -m unittest discover -s test -p test_progression.py -v
python -B back-end/data_editor.py list
python -B back-end/progression.py report
python -B back-end/state_memory.py show
python -B in-game/runtime.py --extract-ai-call missing --ai-log missing.json
python -B in-game/dice.py --count 0
~~~

The final two commands intentionally fail. Dice raises ValueError('count must be an integer from 1 to 100'). No live API credentials were copied.

## 11. Recommended implementation order

1. Fix frontend path containment and approval validation, then add regression tests.
2. Make staged writes recoverable and isolate player-visible data.
3. Define runtime state gates and typed command adapters.
4. Connect foreground routing, evidence, resolution, narration, recording and time processing.
5. Implement new-game and day-end approval flows.
6. Run deterministic end-to-end tests, then a separately authorized small live-AI smoke test before a longer run.
