"""Build a verified JSON index of Markdown headings and section summaries."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_GAME_ROOT = _Path(__file__).resolve().parents[1]
for _folder in (_GAME_ROOT, _GAME_ROOT / "in-game"):
    if str(_folder) not in _sys.path:
        _sys.path.insert(0, str(_folder))

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from ai_client import AIClient


PROJECT_ROOT = _GAME_ROOT
DEFAULT_SOURCE = PROJECT_ROOT / "data" / "markdown_files"
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "markdown_headers.json"
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
AI_SUMMARY_MAX_CHARS = 160
AI_SUMMARY_SYSTEM_PROMPT = (
    "You summarize Markdown sections for a searchable document index. "
    "Return exactly one concise factual sentence, no more than 160 characters. "
    "Return only the sentence: no label, bullet, quotes, Markdown, explanation, "
    "or preamble. Do not invent information. If detail is missing, say so briefly."
)


def _clean_line(line: str) -> str:
    line = COMMENT_RE.sub("", line).strip()
    line = re.sub(r"^[-*+]\s+", "", line)
    line = re.sub(r"^\d+[.)]\s+", "", line)
    line = re.sub(r"\s+", " ", line)
    return line.strip()


def _summary(lines: list[str], start: int, end: int) -> str | None:
    """Extract a summary from direct section text, if descriptive text exists."""
    meaningful: list[str] = []
    in_code_block = False
    for raw_line in lines[start:end]:
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_code_block = not in_code_block
            continue
        if in_code_block or not stripped:
            continue
        cleaned = _clean_line(raw_line)
        if not cleaned or cleaned.startswith("<!--"):
            continue
        if cleaned.startswith("|") and not meaningful:
            continue
        meaningful.append(cleaned)
        if len(" ".join(meaningful)) >= 420:
            break

    if not meaningful:
        return None
    text = " ".join(meaningful)
    return text[:500].rstrip() + ("…" if len(text) > 500 else "")


def _display_path(path: Path) -> str:
    try:
        return path.relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _validate_headings(path: Path, lines: list[str], headings: list[dict[str, Any]]) -> None:
    """Verify every indexed line, level, and title against the source text."""
    for heading in headings:
        line_number = heading["line"]
        if line_number < 1 or line_number > len(lines):
            raise ValueError(f"Invalid heading line {line_number} in {path}")
        match = HEADING_RE.match(lines[line_number - 1])
        if not match:
            raise ValueError(f"Indexed line {line_number} is not a heading in {path}")
        if len(match.group(1)) != heading["level"]:
            raise ValueError(f"Incorrect heading level at {path}:{line_number}")
        if match.group(2).strip() != heading["title"]:
            raise ValueError(f"Incorrect heading title at {path}:{line_number}")


def index_file(path: Path, display_path: str) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    headings: list[dict[str, Any]] = []

    for number, line in enumerate(lines, start=1):
        match = HEADING_RE.match(line)
        if match:
            headings.append(
                {
                    "level": len(match.group(1)),
                    "title": match.group(2).strip(),
                    "line": number,
                }
            )

    _validate_headings(path, lines, headings)

    for index, heading in enumerate(headings):
        body_start = heading["line"]
        section_end = len(lines)
        for following in headings[index + 1 :]:
            if following["level"] <= heading["level"]:
                section_end = following["line"] - 1
                break

        # Direct text ends at the first nested heading. Nested content is not
        # incorrectly attributed to the parent heading's summary.
        direct_end = section_end
        first_child: dict[str, Any] | None = None
        for following in headings[index + 1 :]:
            if following["line"] - 1 >= section_end:
                break
            direct_end = following["line"] - 1
            first_child = following
            break

        child_titles = [
            following["title"]
            for following in headings[index + 1 :]
            if following["level"] == heading["level"] + 1
            and following["line"] <= section_end
        ]
        heading["summary"] = _summary(lines, body_start, direct_end)
        heading["summary_source"] = "extracted" if heading["summary"] else None
        full_direct_text = " ".join(
            _clean_line(line)
            for line in lines[body_start:direct_end]
            if _clean_line(line)
        )
        heading["content_hash"] = hashlib.sha256(
            full_direct_text.encode("utf-8")
        ).hexdigest()
        heading["_ai_context"] = {
            "child_titles": child_titles,
            "direct_text": full_direct_text[:3000],
        }

    return {
        "path": display_path,
        "title": headings[0]["title"] if headings else path.stem,
        "header_count": len(headings),
        "headers": headings,
    }


def _compact_summary(text: str) -> str:
    text = re.sub(r"^\s*[-*•]\s*", "", text.strip())
    text = re.sub(r"^(summary|answer|output)\s*:\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" `\"'")
    if len(text) <= AI_SUMMARY_MAX_CHARS:
        return text
    shortened = text[: AI_SUMMARY_MAX_CHARS - 1].rsplit(" ", 1)[0].rstrip(" ,;:")
    return shortened + "…"


def _ai_summary(client: AIClient, file_path: str, heading: dict[str, Any]) -> str:
    context = heading["_ai_context"]
    child_text = ", ".join(context["child_titles"]) or "none"
    direct_text = context["direct_text"] or "none"
    prompt = (
        f"File: {file_path}\n"
        f"Heading level: {heading['level']}\n"
        f"Heading title: {heading['title']}\n"
        f"Direct section text: {direct_text}\n"
        f"Child headings: {child_text}\n\n"
        "Write one concise summary for this heading."
    )
    response = client.call(AI_SUMMARY_SYSTEM_PROMPT, prompt)
    response = re.sub(r"^```(?:text|markdown)?\s*|\s*```$", "", response).strip()
    response = _compact_summary(response)
    if not response:
        raise ValueError("AI returned an empty heading summary")
    return response


def _cache_key(file_path: str, heading: dict[str, Any]) -> tuple[str, int, str, str | None]:
    return (file_path, heading["level"], heading["title"], heading.get("content_hash"))


def _load_ai_cache(output: Path) -> dict[tuple[str, int, str, str | None], str]:
    """Reuse AI summaries whose section text has not changed since the last run."""
    if not output.exists():
        return {}
    try:
        previous = json.loads(output.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    cache: dict[tuple[str, int, str, str | None], str] = {}
    for file_entry in previous.get("files", []):
        for heading in file_entry.get("headers", []):
            if heading.get("summary_source") in ("ai", "ai_cached") and heading.get("summary"):
                cache[_cache_key(file_entry["path"], heading)] = heading["summary"]
    return cache


def build_index(source: Path, output: Path, *, use_ai: bool = True) -> dict[str, Any]:
    files = []
    for path in sorted(source.glob("*.md"), key=lambda item: item.name.casefold()):
        files.append(index_file(path, _display_path(path)))

    missing = [
        (file_entry, heading)
        for file_entry in files
        for heading in file_entry["headers"]
        if heading["summary"] is None
    ]
    ai_summary_count = 0
    cached_summary_count = 0
    fallback_summary_count = 0
    client: AIClient | None = None
    cache = _load_ai_cache(output)

    for file_entry, heading in missing:
        cached = cache.get(_cache_key(file_entry["path"], heading))
        if cached:
            heading["summary"] = cached
            heading["summary_source"] = "ai_cached"
            cached_summary_count += 1
            continue
        if use_ai:
            try:
                if client is None:
                    client = AIClient()
                heading["summary"] = _ai_summary(client, file_entry["path"], heading)
                heading["summary_source"] = "ai"
                ai_summary_count += 1
            except Exception as exc:
                heading["summary"] = (
                    f"Section '{heading['title']}' has no descriptive body text."
                )
                heading["summary_source"] = "fallback"
                heading["summary_error"] = f"{type(exc).__name__}: {exc}"
                fallback_summary_count += 1
        else:
            heading["summary"] = (
                f"Section '{heading['title']}' has no descriptive body text."
            )
            heading["summary_source"] = "fallback"
            fallback_summary_count += 1

    for file_entry in files:
        for heading in file_entry["headers"]:
            heading.pop("_ai_context", None)

    result = {
        "version": 2,
        "description": "Verified index of headings and section summaries for campaign Markdown files.",
        "source_directory": _display_path(source),
        "file_count": len(files),
        "header_count": sum(item["header_count"] for item in files),
        "ai_summary_count": ai_summary_count,
        "ai_cached_summary_count": cached_summary_count,
        "fallback_summary_count": fallback_summary_count,
        "files": files,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Index Markdown headers into JSON")
    parser.add_argument("--source", default=str(DEFAULT_SOURCE))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument(
        "--no-ai",
        action="store_true",
        help="Do not call AI for sections without extracted summaries",
    )
    args = parser.parse_args()
    result = build_index(
        Path(args.source),
        Path(args.output),
        use_ai=not args.no_ai,
    )
    print(
        f"Indexed {result['header_count']} headers in "
        f"{result['file_count']} Markdown files; "
        f"AI summaries: {result['ai_summary_count']}; "
        f"fallbacks: {result['fallback_summary_count']} -> {args.output}"
    )


if __name__ == "__main__":
    main()
