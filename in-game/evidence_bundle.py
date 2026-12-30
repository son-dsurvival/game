"""Build specialist-specific evidence bundles from Markdown section summaries."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_GAME_ROOT = _Path(__file__).resolve().parents[1]
for _folder in (_GAME_ROOT, _GAME_ROOT / "in-game"):
    if str(_folder) not in _sys.path:
        _sys.path.insert(0, str(_folder))

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_ROOT = _GAME_ROOT
DEFAULT_SOURCE = PROJECT_ROOT / "data" / "markdown_files"
DEFAULT_INDEX = PROJECT_ROOT / "data" / "markdown_headers.json"
DEFAULT_REGISTRY = PROJECT_ROOT / "data" / "models.json"
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "evidence_bundles.json"
INDEX_SCRIPT = PROJECT_ROOT / "in-game" / "index_markdown_headers.py"
TOKEN_RE = re.compile(r"[a-z][a-z0-9_]+")

STOPWORDS = {
    "about", "after", "also", "an", "and", "any", "are", "as", "at", "be",
    "before", "but", "by", "can", "do", "does", "each", "established", "for",
    "from", "has", "have", "identify", "in", "include", "into", "is", "it",
    "its", "only", "or", "should", "that", "the", "their", "them", "these",
    "this", "through", "to", "under", "use", "using", "what", "when", "where",
    "which", "with", "without", "you", "your", "not", "must", "specialist",
    "analysis", "analyze", "analyzes", "handles", "handle", "responsibility",
}


def _tokenize(text: str) -> set[str]:
    terms: set[str] = set()
    for raw in TOKEN_RE.findall(text.lower().replace("-", "_")):
        term = raw.strip("_")
        if len(term) < 3 or term in STOPWORDS:
            continue
        if term.endswith("ies") and len(term) > 4:
            term = term[:-3] + "y"
        elif term.endswith("s") and not term.endswith("ss") and len(term) > 4:
            term = term[:-1]
        terms.add(term)
    return terms


def refresh_index(
    *,
    source: Path = DEFAULT_SOURCE,
    index_path: Path = DEFAULT_INDEX,
    use_ai: bool = True,
) -> None:
    """Run index_markdown_headers.py before retrieving evidence."""
    command = [
        sys.executable,
        str(INDEX_SCRIPT),
        "--source",
        str(source),
        "--output",
        str(index_path),
    ]
    if not use_ai:
        command.append("--no-ai")
    subprocess.run(command, cwd=PROJECT_ROOT, check=True)


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read JSON file: {path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return data


def _score_section(specialist_terms: set[str], section: dict[str, Any]) -> tuple[float, list[str]]:
    title_terms = _tokenize(section.get("title", ""))
    summary_terms = _tokenize(section.get("summary", ""))
    path_terms = _tokenize(section.get("path", ""))

    title_matches = specialist_terms & title_terms
    summary_matches = specialist_terms & summary_terms
    path_matches = specialist_terms & path_terms
    matched = sorted(title_matches | summary_matches | path_matches)
    score = (len(title_matches) * 4.0) + (len(summary_matches) * 1.5) + len(path_matches)
    return score, matched


def _specialist_evidence(
    specialist: dict[str, Any],
    sections: list[dict[str, Any]],
    *,
    limit: int,
) -> dict[str, Any]:
    source_text = " ".join(
        [
            str(specialist.get("name", "")),
            str(specialist.get("use", "")),
            str(specialist.get("system_prompt", "")),
        ]
    )
    terms = _tokenize(source_text)
    ranked: list[dict[str, Any]] = []
    for section in sections:
        score, matched = _score_section(terms, section)
        if score < 1.5 or not matched:
            continue
        ranked.append(
            {
                "score": round(score, 2),
                "matched_terms": matched,
                "path": section["path"],
                "line": section["line"],
                "level": section["level"],
                "heading": section["title"],
                "summary": section["summary"],
            }
        )

    ranked.sort(key=lambda item: (-item["score"], item["path"], item["line"]))
    return {
        "name": specialist["name"],
        "scope": specialist.get("scope"),
        "character": specialist.get("character"),
        "use": specialist.get("use"),
        "requirements": {
            "retrieval_terms": sorted(terms),
            "selection": "Matched specialist name, use, and system prompt against indexed heading summaries.",
        },
        "evidence": ranked[:limit],
    }


def build_evidence_bundle(
    *,
    source: Path = DEFAULT_SOURCE,
    index_path: Path = DEFAULT_INDEX,
    registry_path: Path = DEFAULT_REGISTRY,
    output_path: Path = DEFAULT_OUTPUT,
    refresh: bool = True,
    index_ai: bool = True,
    limit: int = 12,
    only: set[str] | None = None,
) -> dict[str, Any]:
    if refresh:
        refresh_index(source=source, index_path=index_path, use_ai=index_ai)

    index = _load_json(index_path)
    registry = _load_json(registry_path)
    indexed_sections = [
        {
            **section,
            "path": file_entry["path"],
        }
        for file_entry in index.get("files", [])
        for section in file_entry.get("headers", [])
        if section.get("summary")
    ]
    specialists = [
        item
        for item in registry.get("models", [])
        if isinstance(item, dict) and item.get("name") and item.get("system_prompt")
    ]
    if only:
        specialists = [item for item in specialists if item["name"] in only]

    bundles = [
        _specialist_evidence(specialist, indexed_sections, limit=limit)
        for specialist in specialists
    ]
    result = {
        "version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_directory": str(source),
        "index": str(index_path),
        "registry": str(registry_path),
        "indexed_section_count": len(indexed_sections),
        "specialist_count": len(bundles),
        "retrieval": "keyword-ranked retrieval over heading titles and summaries",
        "specialists": bundles,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Refresh Markdown headers and build specialist evidence bundles"
    )
    parser.add_argument("--source", default=str(DEFAULT_SOURCE))
    parser.add_argument("--index", dest="index_path", default=str(DEFAULT_INDEX))
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--limit", type=int, default=12)
    parser.add_argument("--only", nargs="+")
    parser.add_argument(
        "--no-refresh",
        action="store_true",
        help="Use the existing header index without running index_markdown_headers.py",
    )
    parser.add_argument(
        "--no-ai-index",
        action="store_true",
        help="Refresh the index without AI summaries",
    )
    args = parser.parse_args()
    result = build_evidence_bundle(
        source=Path(args.source),
        index_path=Path(args.index_path),
        registry_path=Path(args.registry),
        output_path=Path(args.output),
        refresh=not args.no_refresh,
        index_ai=not args.no_ai_index,
        limit=max(1, args.limit),
        only=set(args.only) if args.only else None,
    )
    print(
        f"Built {result['specialist_count']} specialist bundles from "
        f"{result['indexed_section_count']} indexed sections -> {args.output}"
    )


if __name__ == "__main__":
    main()
