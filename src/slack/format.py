"""Turn stored Markdown into Slack mrkdwn and split long replies.

Slack mrkdwn is not GitHub Markdown: no pipe tables, no HTML, bold is *one*
asterisk. This module rewrites assistant Markdown so thread replies stay readable.
"""

from __future__ import annotations

import html
import re

# Slack message text limit is 40_000; keep room under blocks + notifications.
SLACK_TEXT_MAX = 3500
SECTION_TEXT_MAX = 2900

_BOLD = re.compile(r"\*\*(.+?)\*\*")
_BOLD_UNDER = re.compile(r"__(.+?)__")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_HEADING = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)
_CODE_FENCE = re.compile(r"```[\s\S]*?```")
_HTML_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)
_HTML_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_TABLE_SEP = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")
_LIST_MARK = re.compile(r"^(\s*)([-*+]|\d+\.)\s+")


def to_mrkdwn(text: str) -> str:
    body = (text or "").strip()
    if not body:
        return ""

    fences: list[str] = []

    def _stash(match: re.Match[str]) -> str:
        fences.append(match.group(0))
        return f"\x00FENCE{len(fences) - 1}\x00"

    body = _CODE_FENCE.sub(_stash, body)
    # Tables must be rewritten before <br> becomes real newlines (cells stay one line).
    body = _convert_tables(body)
    body = _HTML_BR.sub("\n", body)
    body = _HTML_TAG.sub("", body)
    body = html.unescape(body)
    body = _HEADING.sub(lambda m: f"*{m.group(2).strip()}*", body)
    body = _LINK.sub(r"<\2|\1>", body)
    body = _BOLD.sub(r"*\1*", body)
    body = _BOLD_UNDER.sub(r"*\1*", body)
    body = _LIST_MARK.sub(r"\1• ", body)
    body = _fix_unclosed_bold_lines(body)
    body = _collapse_blank_lines(body)
    for index, fence in enumerate(fences):
        body = body.replace(f"\x00FENCE{index}\x00", fence)
    return body.strip()


def _convert_tables(text: str) -> str:
    """Turn Markdown pipe tables into bold titles + body lines Slack can show."""
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        if not _looks_like_table_start(lines, i):
            out.append(lines[i])
            i += 1
            continue
        table_lines: list[str] = []
        while i < len(lines) and lines[i].strip().startswith("|"):
            table_lines.append(lines[i])
            i += 1
        out.extend(_table_to_cards(table_lines))
        if i < len(lines) and lines[i].strip():
            out.append("")
    return "\n".join(out)


def _looks_like_table_start(lines: list[str], index: int) -> bool:
    if index + 1 >= len(lines):
        return False
    header = lines[index].strip()
    sep = lines[index + 1].strip()
    return header.startswith("|") and ("|" in header[1:]) and bool(_TABLE_SEP.match(sep))


def _split_row(line: str) -> list[str]:
    raw = line.strip()
    if raw.startswith("|"):
        raw = raw[1:]
    if raw.endswith("|"):
        raw = raw[:-1]
    return [cell.strip() for cell in raw.split("|")]


def _table_to_cards(table_lines: list[str]) -> list[str]:
    if len(table_lines) < 2:
        return table_lines
    headers = _split_row(table_lines[0])
    rows = [_split_row(line) for line in table_lines[2:] if line.strip()]
    cards: list[str] = []
    for row in rows:
        # Pad short rows so zip stays aligned.
        cells = list(row) + [""] * max(0, len(headers) - len(row))
        pairs = [(headers[j], cells[j]) for j in range(len(headers)) if cells[j].strip()]
        if not pairs:
            continue
        # Common study table: first column is the title (may include subtitle lines).
        title_raw = pairs[0][1].strip()
        rest = pairs[1:]
        title_lines = [line.strip() for line in _inline_md(title_raw).split("\n") if line.strip()]
        if not title_lines:
            continue
        heading = title_lines[0]
        if not (heading.startswith("*") and heading.endswith("*")):
            heading = f"*{heading}*"
        block = [heading, *title_lines[1:]]
        for header, value in rest:
            label = header.strip() or "Detail"
            cleaned = _inline_md(value).strip()
            if not cleaned:
                continue
            if "\n" in cleaned or cleaned.startswith("•"):
                if label.lower() not in {"details", "detail"}:
                    block.append(f"_{label}_")
                block.append(cleaned)
            else:
                block.append(f"• *{label}:* {cleaned}")
        cards.append("\n".join(block))
    return ("\n\n".join(cards)).split("\n") if cards else []


def _inline_md(text: str) -> str:
    body = _HTML_BR.sub("\n", text)
    body = _HTML_TAG.sub("", body)
    body = html.unescape(body)
    body = _BOLD.sub(r"*\1*", body)
    body = _BOLD_UNDER.sub(r"*\1*", body)
    body = _LINK.sub(r"<\2|\1>", body)
    # Keep bullet characters; normalize markdown list markers inside cells.
    body = re.sub(r"(?m)^(\s*)[-*+]\s+", r"\1• ", body)
    return body.strip()


def _fix_unclosed_bold_lines(text: str) -> str:
    """Close a lone leading *Title line the model sometimes emits."""
    lines = text.split("\n")
    fixed: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("*") and stripped.count("*") == 1 and len(stripped) > 1:
            fixed.append(f"*{stripped[1:].strip()}*")
        else:
            fixed.append(line)
    return "\n".join(fixed)


def _collapse_blank_lines(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", text)


def split_text(text: str, *, limit: int = SLACK_TEXT_MAX) -> list[str]:
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    if len(cleaned) <= limit:
        return [cleaned]
    parts: list[str] = []
    remaining = cleaned
    while remaining:
        if len(remaining) <= limit:
            parts.append(remaining)
            break
        cut = remaining.rfind("\n\n", 0, limit)
        if cut < limit // 3:
            cut = remaining.rfind("\n", 0, limit)
        if cut < limit // 3:
            cut = limit
        parts.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    return parts


def clip_section(text: str, *, limit: int = SECTION_TEXT_MAX) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"
