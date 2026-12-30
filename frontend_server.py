"""Local JavaScript frontend server for campaign Markdown records.

Run:
    python frontend_server.py
Then open http://127.0.0.1:8000.

The browser is only a client. File validation, backups, protected-file rules,
and approval checks are enforced here on the Python side.
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

PROJECT_ROOT = Path(__file__).resolve().parent
MARKDOWN_DIR = PROJECT_ROOT / "data" / "markdown_files"
TEMPLATES_DIR = PROJECT_ROOT / "out-game" / "templates"
BACKUP_DIR = PROJECT_ROOT.parent / f"{PROJECT_ROOT.name}-markdown-backups"
FRONTEND_DIR = PROJECT_ROOT / "frontend"
AUDIT_PATH = PROJECT_ROOT / "data" / "frontend_audit.json"

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(PROJECT_ROOT / "out-game") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "out-game"))

import admin_editor  # noqa: E402

FILE_TEMPLATES = {
    "status sheet.md": "character_status.md",
    "character relationship.md": "character_relationship.md",
    "Ledger Resources.md": "ledger_resources.md",
    "Experimentation Register.md": "experimentation_register.md",
    "class registry.md": "class_registry.md",
    "business.md": "branch_entry.md",
    "CORE WORLD FRAME .md": "core_world_frame.md",
    "🌍 CORE WORLD FRAME (REFINED).md": "core_world_frame.md",
    "TERMS_AND_NOMENCLATURE.md": "terms_nomenclature.md",
}
PROTECTED_FILES = {
    "TEMP_MEMORY.md": "Recorder-owned; edit it through the Recorder pipeline.",
}
BRANCH_TEMPLATE = "branch_entry.md"
SLUG_RE = re.compile(r"[^a-z0-9]+", re.IGNORECASE)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def safe_relative(value: str) -> str:
    value = unquote(value).replace("\\", "/").strip("/")
    path = Path(value)
    if not value or path.is_absolute() or ".." in path.parts or path.suffix.lower() != ".md":
        raise ValueError("File path must be a relative Markdown path")
    resolved = (MARKDOWN_DIR / path).resolve()
    if MARKDOWN_DIR.resolve() not in resolved.parents and resolved != MARKDOWN_DIR.resolve():
        raise ValueError("File path escapes data/markdown_files")
    return path.as_posix()


def file_path(name: str) -> Path:
    relative = safe_relative(name)
    return MARKDOWN_DIR / Path(relative)


def template_for(name: str, kind: str | None = None) -> str | None:
    if kind == "branch" or "/branches/" in f"/{name}/":
        return BRANCH_TEMPLATE
    basename = Path(name).name
    return FILE_TEMPLATES.get(name) or FILE_TEMPLATES.get(basename)


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def template_info(template_name: str | None) -> dict:
    if not template_name:
        return {"name": None, "guidance": {}, "text": "", "manual_review": True}
    path = TEMPLATES_DIR / template_name
    if not path.exists():
        raise ValueError(f"Template does not exist: {template_name}")
    text = read_text(path)
    try:
        guidance = admin_editor._template_guidance(template_name, text)
    except ValueError:
        guidance = {}
    return {"name": template_name, "guidance": guidance, "text": text, "manual_review": not bool(guidance)}


def validate_content(name: str, content: str, kind: str | None = None) -> dict:
    template_name = template_for(name, kind)
    errors: list[str] = []
    warnings: list[str] = []
    if not content.strip():
        errors.append("Content cannot be empty.")
    if "```" in content:
        errors.append("Code fences are not allowed in campaign Markdown records.")
    if "{" in content or "}" in content:
        errors.append("Replace all template placeholders before saving.")
    if "TODO" in content or "TBD" in content:
        errors.append("TODO and TBD markers must be resolved before saving.")

    info = template_info(template_name)
    guidance = info["guidance"]
    if guidance:
        try:
            admin_editor._validate_template_content(template_name, content, guidance)
        except ValueError as exc:
            errors.append(str(exc))
    else:
        warnings.append("This file has no machine-readable guidance contract; manual review is required.")

    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "file": name,
        "template": template_name,
        "guidance": guidance,
    }


def list_files() -> list[dict]:
    MARKDOWN_DIR.mkdir(parents=True, exist_ok=True)
    result = []
    for path in sorted(MARKDOWN_DIR.rglob("*.md"), key=lambda p: p.relative_to(MARKDOWN_DIR).as_posix().casefold()):
        name = path.relative_to(MARKDOWN_DIR).as_posix()
        content = read_text(path)
        result.append({
            "name": name,
            "template": template_for(name),
            "protected": name in PROTECTED_FILES or Path(name).name in PROTECTED_FILES,
            "protected_reason": PROTECTED_FILES.get(name) or PROTECTED_FILES.get(Path(name).name),
            "size": len(content),
            "modified": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(),
            "hash": sha256(content),
        })
    return result


def skeleton_from_template(template_name: str, *, branch_name: str = "not established", branch_id: str = "not established") -> str:
    path = TEMPLATES_DIR / template_name
    if not path.exists():
        raise ValueError(f"Template does not exist: {template_name}")
    text = read_text(path)
    text = re.sub(r"<!--\s*guidance\s*\{.*?\}\s*-->\s*", "", text, flags=re.DOTALL)
    text = text.replace("{branch_name}", branch_name).replace("{branch_id}", branch_id)
    text = re.sub(r"\{[^{}]+\}", "not established", text)
    return text.strip() + "\n"


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False, newline="\n") as tmp:
        tmp.write(content)
        temporary = Path(tmp.name)
    try:
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def save_file(name: str, content: str, base_hash: str | None, approved: bool) -> dict:
    path = file_path(name)
    if name in PROTECTED_FILES or Path(name).name in PROTECTED_FILES:
        raise PermissionError(PROTECTED_FILES.get(name) or PROTECTED_FILES[Path(name).name])
    if not approved:
        raise PermissionError("Player approval is required before writing a campaign file.")
    result = validate_content(name, content)
    if not result["valid"]:
        raise ValueError(json.dumps(result, ensure_ascii=False))
    if not path.exists():
        raise FileNotFoundError(name)
    old = read_text(path)
    if base_hash and sha256(old) != base_hash:
        raise RuntimeError("The file changed outside the editor. Reload it before saving.")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = BACKUP_DIR / f"{stamp}-{name.replace('/', '__')}"
    shutil.copy2(path, backup)
    atomic_write(path, content)
    audit = load_json(AUDIT_PATH, {"version": 1, "events": []})
    audit["events"].append({
        "event": "approved_file_save", "file": name, "backup": backup.name,
        "before": sha256(old), "after": sha256(content),
        "at": datetime.now(timezone.utc).isoformat(),
    })
    atomic_write(AUDIT_PATH, json.dumps(audit, indent=2, ensure_ascii=False) + "\n")
    return {"file": name, "backup": backup.name, "hash": sha256(content), "saved": True}


def load_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def create_file(payload: dict) -> dict:
    kind = str(payload.get("kind", "record")).strip().lower()
    requested = str(payload.get("filename", "")).strip()
    if kind == "branch":
        owner = str(payload.get("owner", "")).strip()
        branch = str(payload.get("branch", "")).strip()
        if not owner or not branch:
            raise ValueError("A Branch file requires both owner and Branch name.")
        slug = SLUG_RE.sub("-", f"{owner}-{branch}").strip("-").lower() or "branch"
        requested = f"branches/{slug}.md"
        template_name = BRANCH_TEMPLATE
        content = skeleton_from_template(template_name, branch_name=branch, branch_id=slug)
        content = f"<!-- frontend-status: draft; branch-unlock-required -->\n\n{content}"
    else:
        template_name = str(payload.get("template", "")).strip()
        if not template_name or not (TEMPLATES_DIR / template_name).exists():
            raise ValueError("Choose a valid template for the new file.")
        requested = safe_relative(requested)
        content = skeleton_from_template(template_name)
        if not requested.startswith("branches/") and template_name == BRANCH_TEMPLATE:
            raise ValueError("Branch files must be created through the Branch file flow.")
    requested = safe_relative(requested)
    path = MARKDOWN_DIR / requested
    if path.exists():
        raise FileExistsError(requested)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, content)
    registry_path = PROJECT_ROOT / "data" / "frontend_file_registry.json"
    registry = load_json(registry_path, {"version": 1, "files": []})
    registry["files"].append({
        "file": requested, "template": template_name, "kind": kind, "status": "draft",
        "added_at": datetime.now(timezone.utc).isoformat(),
    })
    atomic_write(registry_path, json.dumps(registry, indent=2, ensure_ascii=False) + "\n")
    return {"file": requested, "template": template_name, "status": "draft", "message": f"File added: {requested}"}


class Handler(BaseHTTPRequestHandler):
    server_version = "CampaignFrontend/1.0"

    def log_message(self, fmt, *args):
        print(f"[{self.log_date_time_string()}] {fmt % args}")

    def send_json(self, status: int, payload: dict | list):
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/api/files":
                self.send_json(200, {"files": list_files()})
                return
            if parsed.path == "/api/templates":
                templates = []
                for path in sorted(TEMPLATES_DIR.glob("*.md")):
                    info = template_info(path.name)
                    templates.append({"name": path.name, "guidance": info["guidance"], "source": info["text"]})
                self.send_json(200, {"templates": templates})
                return
            if parsed.path.startswith("/api/files/"):
                name = unquote(parsed.path[len("/api/files/"):])
                path = file_path(name)
                if not path.exists():
                    self.send_json(404, {"error": "File not found"})
                    return
                content = read_text(path)
                self.send_json(200, {"file": {"name": name, "content": content, "hash": sha256(content), "template": template_for(name), "protected": name in PROTECTED_FILES or Path(name).name in PROTECTED_FILES}})
                return
            if parsed.path == "/" or parsed.path == "/index.html":
                path = FRONTEND_DIR / "index.html"
            else:
                path = FRONTEND_DIR / parsed.path.lstrip("/")
            if not path.exists() or not path.is_file():
                self.send_error(404)
                return
            content = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(str(path))[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        except Exception as exc:
            self.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            payload = self.read_body()
            if parsed.path == "/api/files/validate":
                self.send_json(200, validate_content(str(payload.get("file", "")), str(payload.get("content", "")), payload.get("kind")))
                return
            if parsed.path == "/api/files/create":
                self.send_json(201, create_file(payload))
                return
            self.send_json(404, {"error": "Endpoint not found"})
        except PermissionError as exc:
            self.send_json(403, {"error": str(exc)})
        except FileExistsError as exc:
            self.send_json(409, {"error": f"File already exists: {exc}"})
        except ValueError as exc:
            self.send_json(400, {"error": str(exc)})
        except Exception as exc:
            self.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_PUT(self):
        parsed = urlparse(self.path)
        try:
            if not parsed.path.startswith("/api/files/"):
                self.send_json(404, {"error": "Endpoint not found"})
                return
            name = unquote(parsed.path[len("/api/files/"):])
            payload = self.read_body()
            result = save_file(name, str(payload.get("content", "")), payload.get("base_hash"), bool(payload.get("approved")))
            self.send_json(200, result)
        except PermissionError as exc:
            self.send_json(403, {"error": str(exc)})
        except FileNotFoundError as exc:
            self.send_json(404, {"error": f"File not found: {exc}"})
        except RuntimeError as exc:
            self.send_json(409, {"error": str(exc)})
        except ValueError as exc:
            try:
                self.send_json(422, json.loads(str(exc)))
            except json.JSONDecodeError:
                self.send_json(400, {"error": str(exc)})
        except Exception as exc:
            self.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})


def main() -> None:
    host = os.getenv("FRONTEND_HOST", "127.0.0.1")
    port = int(os.getenv("FRONTEND_PORT", "8000"))
    MARKDOWN_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Campaign frontend: http://{host}:{port}")
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
