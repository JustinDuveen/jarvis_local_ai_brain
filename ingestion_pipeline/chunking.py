from __future__ import annotations

import json
import re
from typing import Any, NamedTuple


SCRIPT_STYLE_RE = re.compile(r"(?is)<(script|style)\b.*?>.*?</\1>")
TAG_RE = re.compile(r"(?s)<[^>]+>")
SPACE_RE = re.compile(r"\s+")
MARKDOWN_HEADING_RE = re.compile(r"(?m)^#{1,6}\s+.+$")


class SectionChunk(NamedTuple):
    section_path: str
    text: str


def clean_source_text(content: str, source_type: str) -> str:
    if source_type == "json":
        try:
            parsed = json.loads(content)
            return flatten_json(parsed)
        except json.JSONDecodeError:
            return normalize_text(content)
    if source_type == "markdown":
        return normalize_structured_text(content)
    if source_type in {"html", "web_page"}:
        content = SCRIPT_STYLE_RE.sub(" ", content)
        content = TAG_RE.sub(" ", content)
    return normalize_text(content)


def flatten_json(value: Any) -> str:
    parts: list[str] = []

    def walk(node: Any, path: list[str]) -> None:
        if node is None:
            return
        if isinstance(node, dict):
            for key, child in node.items():
                walk(child, path + [str(key)])
            return
        if isinstance(node, list):
            for child in node:
                walk(child, path)
            return
        label = ".".join(path)
        parts.append(f"{label}: {node}" if label else str(node))

    walk(value, [])
    return normalize_text(" ".join(parts))


def normalize_text(text: str) -> str:
    return SPACE_RE.sub(" ", text).strip()


def normalize_structured_text(text: str) -> str:
    lines = [normalize_text(line) for line in str(text or "").splitlines()]
    normalized_lines: list[str] = []
    previous_blank = False
    for line in lines:
        if not line:
            if not previous_blank:
                normalized_lines.append("")
            previous_blank = True
            continue
        normalized_lines.append(line)
        previous_blank = False
    return "\n".join(normalized_lines).strip()


def estimate_tokens(text: str) -> int:
    return max(1, len(re.findall(r"\S+", text)))


def split_chunks(text: str, max_chars: int = 1800, overlap_chars: int = 150) -> list[str]:
    return [chunk.text for chunk in split_chunk_sections(text, max_chars, overlap_chars)]


def split_chunk_sections(text: str, max_chars: int = 1800, overlap_chars: int = 150) -> list[SectionChunk]:
    normalized = normalize_text(text)
    if not normalized:
        return []

    sections = _semantic_sections(text)
    chunks: list[SectionChunk] = []
    current: list[str] = []
    current_len = 0
    current_section = ""

    for section_path, unit in sections:
        if current and section_path != current_section:
            chunks.append(SectionChunk(current_section or "Root", normalize_text(" ".join(current))))
            current = []
            current_len = 0

        if len(unit) > max_chars:
            if current:
                chunks.append(SectionChunk(current_section or "Root", normalize_text(" ".join(current))))
                current = []
                current_len = 0
            chunks.extend(
                SectionChunk(section_path, normalize_text(part))
                for part in _split_oversized_unit(unit, max_chars)
                if normalize_text(part)
            )
            current_section = section_path
            continue

        extra_len = len(unit) + (1 if current else 0)
        if current and current_len + extra_len > max_chars:
            chunks.append(SectionChunk(current_section or "Root", normalize_text(" ".join(current))))
            current = _overlap_seed(chunks[-1].text, overlap_chars)
            current_len = len(" ".join(current))
            extra_len = len(unit) + (1 if current else 0)
        current.append(unit)
        current_len += extra_len
        current_section = section_path

    if current:
        chunks.append(SectionChunk(current_section or "Root", normalize_text(" ".join(current))))
    return [chunk for chunk in chunks if normalize_text(chunk.text)]


def _semantic_sections(text: str) -> list[SectionChunk]:
    raw = text.strip()
    if not raw:
        return []

    sections = _markdown_sections(raw)
    if sections:
        units: list[SectionChunk] = []
        for section_path, section_text in sections:
            for unit in _section_units(section_text):
                units.append(SectionChunk(section_path, unit))
        return units

    return [SectionChunk("Root", unit) for unit in _section_units(raw)]


def _section_units(text: str) -> list[str]:
    paragraphs = [
        normalize_text(part)
        for part in re.split(r"\n\s*\n+", text)
        if normalize_text(part)
    ]
    if len(paragraphs) > 1:
        return paragraphs

    return [
        normalize_text(part)
        for part in re.split(r"(?<=[.!?])\s+", normalize_text(text))
        if normalize_text(part)
    ]


def _markdown_sections(text: str) -> list[SectionChunk]:
    matches = list(MARKDOWN_HEADING_RE.finditer(text))
    if not matches:
        return []

    prefix = text[: matches[0].start()].strip()
    sections: list[SectionChunk] = [SectionChunk("Root", prefix)] if prefix else []
    heading_stack: list[str] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        heading = match.group(0).strip()
        level = len(heading) - len(heading.lstrip("#"))
        title = heading.lstrip("#").strip()
        heading_stack = heading_stack[: level - 1]
        heading_stack.append(title)
        body = text[match.end() : end].strip()
        if body:
            sections.append(SectionChunk(" > ".join(heading_stack), body))
    return sections


def _split_oversized_unit(unit: str, max_chars: int) -> list[str]:
    sentences = [
        normalize_text(part)
        for part in re.split(r"(?<=[.!?])\s+", unit)
        if normalize_text(part)
    ]
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for sentence in sentences:
        if len(sentence) > max_chars:
            if current:
                chunks.append(" ".join(current))
                current = []
                current_len = 0
            chunks.extend(sentence[i : i + max_chars] for i in range(0, len(sentence), max_chars))
            continue
        extra_len = len(sentence) + (1 if current else 0)
        if current and current_len + extra_len > max_chars:
            chunks.append(" ".join(current))
            current = []
            current_len = 0
        current.append(sentence)
        current_len += extra_len

    if current:
        chunks.append(" ".join(current))
    return chunks


def _overlap_seed(previous_chunk: str, overlap_chars: int) -> list[str]:
    if overlap_chars <= 0 or len(previous_chunk) <= overlap_chars:
        return []
    tail = previous_chunk[-overlap_chars:]
    boundary = tail.find(" ")
    if boundary > 0:
        tail = tail[boundary + 1 :]
    tail = normalize_text(tail)
    return [tail] if tail else []
