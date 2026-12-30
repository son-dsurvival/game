# JavaScript Campaign Frontend

The browser frontend edits campaign Markdown records while Python remains the authority for file access, template validation, backups, protected-file rules, and approval checks.

## Start it

From the project root:

```bash
python frontend_server.py
```

Open <http://127.0.0.1:8000>.

Optional environment variables:

```text
FRONTEND_HOST=127.0.0.1
FRONTEND_PORT=8000
```

## Behavior

- Lists every Markdown file under `data/markdown_files/`.
- Shows the assigned template and its guidance contract.
- Validates content before saving.
- Requires explicit approval before a campaign file is written.
- Creates a timestamped backup for every approved save.
- Detects outside edits through a file hash.
- Keeps `TEMP_MEMORY.md` Recorder-owned.
- Adds ordinary records from a selected template as drafts.
- Adds Branch records under `data/markdown_files/branches/` using `branch_entry.md`.
- Shows a clear `File added: ...` draft message after creation.

The frontend is intentionally dependency-free JavaScript. No Node build step is required.
