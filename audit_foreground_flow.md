# Foreground Flow Specialist Audit

**Task:** `audit_foreground_flow`  
**Scope:** player input → Controller → evidence bundle → selected specialists → Lead Resolver → Narrator → Recorder → progression/day processing.

## Safety and source/rules read

The audit read the participating sources before execution: `in-game/controller.py`, `in-game/runtime.py`, `in-game/evidence_bundle.py`, `in-game/index_markdown_headers.py`, `in-game/specialists.py`, `in-game/lead_resolver.py`, `in-game/dice.py`, `in-game/narrator.py`, `in-game/recorder.py`, `back-end/progression.py`, `back-end/data_editor.py`, `back-end/state_memory.py`, `ai_client.py`, `data/tool_registry.json`, `data/models.json`, `frontend_server.py`, `frontend/app.js`, and the Streamlit entrypoint `app.py`.

Rules/reference read: `data/markdown_files/game rules.md` (time, noncombat resolution, progression, turn presentation, narration/result-state requirements), `TERMS_AND_NOMENCLATURE.md` (normal-turn process, state gates, ownership), and `CORE WORLD FRAME .md` (Day Zero, progression/world-event boundaries).

All subprocess tests ran in an isolated temporary copy (`/tmp/tmp.6lRtwqtQqt`) with a deterministic fake OpenAI-compatible client injected through `PYTHONPATH`. No production campaign file was used for writes. The repository campaign files were not modified.

## Exact entry commands

Controller and runtime smoke tests:

```text
python -B in-game/controller.py "the player examines the nearby room" --run
python -B in-game/controller.py "the player needs clarification about the target" --run
python -B in-game/runtime.py "the player examines the nearby room" --run
python -B in-game/runtime.py "the player needs clarification about the target" --run
```

Direct safe component chain in the sandbox:

```text
python -B in-game/evidence_bundle.py --no-ai-index --only current_state situation difficulty --output data/evidence_bundles.json
python -B in-game/specialists.py --prompt "the player examines the nearby room" --assignment assignment.json --registry data/models.json --results logs/specialist_test_results.json --operation-id OP-AUDIT-0001 --turn-id turn-audit-0001
python -B in-game/lead_resolver.py --registry data/models.json --results logs/specialist_test_results.json --output data/lead_resolution.json
python -B in-game/narrator.py --lead data/lead_resolution.json --output data/narration.json --history data/history.json
python -B in-game/recorder.py --turn-id turn-audit-0001 --memory data/markdown_files/TEMP_MEMORY.md
python -B back-end/progression.py init --day 0 --phase "Early Morning"
python -B back-end/progression.py add --actor player --action "inspect nearby room" --phases 1
python -B back-end/progression.py pass --steps 8
python -B back-end/progression.py advance 0
python -B back-end/progression.py report
```

Failure tests:

```text
FAKE_MODE=bad_specialist python -B in-game/specialists.py ... --results logs/failure_results.json
FAKE_MODE=bad_specialist python -B in-game/lead_resolver.py --results logs/failure_results.json ...
python -B back-end/progression.py pass --steps 0
python -B in-game/narrator.py --lead data/clarification_lead.json --output data/clarification_narration.json --history data/clarification_history.json
```

## Observed normal path

| Stage | File/function | Observed output/handoff | Result |
|---|---|---|---|
| Input/classification | `controller.py`: `classify_request`, `request_mode`, `handle` | Ordinary text became `request_type=game_action`, `time_effect=may_advance`, `request_mode=foreground_action`. | PASS |
| Controller | `controller.py`: `route` | Selected `evidence.build`, `specialists.run`, `lead.resolve`, `narration.generate`, `memory.record`; state was checked. | Selection shape PASS; execution unavailable |
| Runtime checkpoint | `runtime.py`: `_plan_operation`, `run_operation` | Wrote `OP-0002.json`, status `blocked`, `needs_approval=true`, all five stages pending. It accumulated every registry `needs` item, including operation-scoped paths/IDs and successful prior-stage outputs. | BLOCKED before first stage |
| Evidence | `evidence_bundle.py`: `build_evidence_bundle` | `version=1`, `indexed_section_count=623`, `specialist_count=3`, retrieval method keyword-ranked, three named bundles. | PASS when invoked directly |
| Specialist selection | `specialists.py`: `load_assignment`, `_normalise_evidence`, `run_specialists` | Explicit assignment contained `current_state`, `situation`, `difficulty`; each received only its frozen evidence. Result had `operation_id`, `turn_id`, assignment, fingerprint, and per-specialist status/response. | PASS when manually supplied |
| Lead | `lead_resolver.py`: `resolve`, `_validate_text`, `_validate_numbers`, `compute_numbers` | `decision=resolved`; `specialists_used` had the three selected names; d20 was 17; code computed `action_value=27`, `result=19`. | PASS when manually invoked |
| Narrator | `narrator.py`: `narrate`, `append_history` | Wrote `data/narration.json` and appended `H-0001` to `data/history.json`; 38 words, `within_limit=true`. | PASS; no player-visible projection gate |
| Recorder | `recorder.py`: `record_turn`, `gather_material`, `write_records` | Wrote one pending Durable Fact block to `TEMP_MEMORY.md` under `## Session Records`, tagged `recorder:turn-audit-0001`. | PASS; ownership respected |
| Phase processing | `progression.py`: `init_position`, `add_action`, `pass_phases` | Position initialized at Day 0/Early Morning. One hidden action completed successfully at Day 0/Morning. Eight passes ended at Day 0/Midnight. | PASS when manually invoked |
| Day processing | `progression.py`: `advance` | `advance 0` returned `Processed day 0.` and set `last_processed_day=0`. | Local counter operation PASS; not connected to foreground/day-end gate |

## Handoff shape and ownership findings

- Controller output is a plan of registry keys, not a typed assignment/evidence object. It does not produce the `assignment.json` required by `specialists.py`.
- `evidence.build` is registered as a write and requires “player action and relevant specialist scope”, but has no registry arguments. There is no adapter that binds those values or returns the selected specialist set to the next stage.
- `specialists.run` is registered with unresolved placeholders (`{player_action}`, `{specialist_assignment_path}`, `{specialist_results_path}`, `{operation_id}`, `{turn_id}`). `runtime.py` deliberately rejects parameterized stages and writes.
- `evidence_bundle.py` can build bundles for all registry models by default; its direct `--only` selection works, but the Controller has no coverage/leaf-selection implementation.
- `lead_resolver.py` expects successful specialist findings from `logs/specialist_test_results.json`; the current `specialists.py` default matches this, but the registry command does not supply a results path that runtime can bind.
- `narrator.py` CLI does not accept `--registry`, although the registry entry conceptually supplies a completed lead only. The attempted command with `--registry data/models.json` failed with `unrecognized arguments`; removing that option allowed the default registry path to work.
- Narration writes the latest narration and history. Recorder writes only `TEMP_MEMORY.md`, as required. `progression.py` also writes the Recorder-owned visible session position through `update_session_position`; this is consistent with its documented ownership but is not orchestrated after narration/recording.
- Progression stores hidden action results and numeric lead values in `back-end/data/progression.json`; this remained private in the direct test.

## Clarification and failure paths

### Clarification

Command:

```text
python -B in-game/controller.py "the player needs clarification about the target" --run
```

Observed Controller result: `request_mode=clarification`, `commands=[]`, `missing_inputs=["specific target"]`. Because it classified the request as a game task with no command, `handle` called `log_unrouted` and created `REQ-0001` in `data/tool_requests.json`.

Runtime created `OP-0003.json` with `status=blocked`, `recovery.action=clarification`, and the same missing input. This is a useful checkpoint shape, but there is no persisted `awaiting_clarification` gate or continuation that accepts the answer and resumes the original pipeline.

### Specialist failure

With malformed specialist AI output, `specialists.py` returned exit code 0 and wrote three result objects with `status=error`, `error.type=ValueError`, and no successful findings. The following Lead command exited 1 with:

```text
ValueError: The results file has no successful specialist findings
```

The failure is visible in the result file, but there is no Controller/runtime recovery handoff because direct component execution bypassed runtime. A successful-looking specialist subprocess exit code can therefore conceal a fully unusable handoff.

### Invalid progression input

```text
python -B back-end/progression.py pass --steps 0
```

Exited 1 with `Progression error: steps must be an integer from 1 to 27` and made no write.

### `needs_player_input` narration

A lead fixture with `decision=needs_player_input` and an open question was accepted by `narrator.py`, which wrote `decision=needs_player_input` and ordinary narration. The code does not validate that the prose ends by presenting the required choice, nor does it create an `awaiting_clarification`/continuation checkpoint.

## Rule divergence

1. **The documented normal turn is not executable end to end.** `TERMS_AND_NOMENCLATURE.md` requires Turn Router → exact leaf-specialist activation → scoped evidence → Coverage Check → Lead Resolver → dice/clarification continuation → Narrator → Recorder → background phase processing → saved checkpoint. The Controller only model-selects registry keys; no Turn Router, Coverage Check, typed binding adapter, or complete orchestrator exists.
2. **Runtime intentionally stops the foreground flow.** `runtime.py` blocks any write, any unresolved placeholder, and any command with `needs`. Every meaningful foreground stage is registered as a write or parameterized stage, so the normal action cannot execute through `runtime.run_operation`.
3. **Specialist scope is not enforced by Controller routing.** Direct evidence construction can be limited with `--only`, but the Controller does not calculate the exact relevant leaf set required by the rules and registry.
4. **Dice gate is absent.** `lead_resolver.py` rolls its own d20 unless called as a Python function with a fixed value; there is no saved `awaiting_dice` gate or provenance link to `dice.roll`.
5. **Narration visibility and presentation rules are not enforced.** Narrator receives the lead final result/open questions without a visibility projection. It writes short prose, but does not produce the mandatory structured noncombat sections (Day/Time, Action Narration, Calculation, Result Narration, Result State/tables) required by `game rules.md`.
6. **Clarification/retry gates are incomplete.** Mode classification and checkpoint fields exist, but the documented persisted state gates (`awaiting_clarification`, `awaiting_dice`, `retry`, `day_end_review`, `world_event_pending`, `new_day_pending`) are not implemented as a continuing foreground state machine.
7. **Day-end processing is disconnected.** `progression.advance` updates the private counter register, but `/end-day` is not an executable chain for completed-day records, branch/modifier/world-pool review, approval, evidence refresh, d100 event, and `new_day_pending`.
8. **No source pipeline module exists.** `in-game/__pycache__/pipelines.cpython-312.pyc` exists, but `in-game/pipelines.py` is absent. This is stale compiled residue, not an inspectable or runnable source pipeline.
9. **Frontend paths are separate.** `frontend/app.js`/`frontend_server.py` edit Markdown and do not call `runtime.run_operation`; the Streamlit `app.py` Head Controller tab does call `run_operation`. Thus browser and Streamlit foreground behavior are not equivalent.

## Overall verdict

The individual handoffs are mostly well-shaped when manually staged in a sandbox, and Recorder/hidden progression ownership is clear. The complete foreground flow is **NOT operational through the advertised Controller/runtime entrypoint**: the normal plan is checkpointed as blocked before evidence construction, while clarification is logged/blocked without continuation. Safe direct subprocess execution demonstrated that evidence → selected specialists → lead → narration → recorder → phase/day functions can interoperate with explicit paths and inputs, but this is a manual test harness, not the implemented game loop.
