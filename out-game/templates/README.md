# Administrative document templates

Templates define readable Markdown structure. They do not contain campaign facts.

Known targets:

- `status sheet.md` → `character_status.md`
- `character relationship.md` → `character_relationship.md`
- `Ledger Resources.md` → `ledger_resources.md`
- `Experimentation Register.md` → `experimentation_register.md`
- `🌍 CORE WORLD FRAME (REFINED).md` → `core_world_frame.md`
- `Branch Registry.md` → `branch_registry.md`
- `class registry.md` → `class_registry.md`
- `business.md` → `branch_entry.md` (a character-owned Branch record; not a generic business registry)

Entry templates for approved Admin Editor updates:

- `core_world_event.md` → one event entry under `## Event log`
- `core_world_game_log.md` → one player-facing turn under `## Game log`
- `experiment_entry.md` → experiment entries under `Experimentation Register.md`
- `TEMP_MEMORY.md` → `temp_memory.md` (Recorder-owned; not edited directly by the Admin Editor)

Repeatable block templates are used for stat modifiers, class modifiers, effect modifiers, active skills, equipment, class assignments, class XP progression, class definitions, modifier groups (group → character → multiple modifiers), party relationships, non-party relationships, resources, facilities, experiments, background directives, world-log entries, temporary-memory records, and branch entries. Modifier-group entries include scenario use, activation conditions, limitations, stacking, evidence, and Admin Agent defense. Relationship scores, relationship dynamics, and character behavior are nested blocks. Class definitions use `class_entry.md`; class XP and tier rules use `class_xp_progression.md`; current character assignments use `class_assignment.md`.

The editor fills labels and repeatable blocks from an approved proposal. It must preserve formulas, headings, and existing facts. It must not write JSON blobs into campaign Markdown. A new branch template is created only after the branch proposal is approved.

`data/template_references.json` maps each allowed template to a format-only example in `examples/`. These references provide structure and detail level only; their names, facts, numbers, events, abilities, relationships, locations, and outcomes must never be copied into campaign records.

`data/editor_sequences.json` defines staged workflows. The staged Admin Editor shows one smallest logical unit, waits for player approval, writes only that unit, and then prepares the next unit. A targeted unit such as one stat-modifier group can be run without showing unrelated sections.
