"""Convert a Markdown postmortem draft to Confluence / Notion targets.

Deterministic, stdlib-only, no network. The converter handles the Markdown
subset postmortem-copilot itself generates (headings, paragraphs, bullet and
numbered lists, tables, bold/italic/inline code, links, blockquotes, fenced
code, horizontal rules). Anything unrecognised is passed through as plain
text rather than dropped, so a conversion never silently loses content.
"""

from __future__ import annotations

import re

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_NUMBERED = re.compile(r"^(\s*)\d+[.)]\s+(.*)$")
_TABLE_SEP = re.compile(r"^\|?[\s:|-]+\|?$")
_HR = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_BOLD = re.compile(r"\*\*([^*]+)\*\*|__([^_]+)__")
_ITALIC = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)|(?<!_)_([^_\n]+)_(?!_)")
_CODE = re.compile(r"`([^`]+)`")


def _inline_confluence(text: str) -> str:
    """Markdown inline markup -> Confluence wiki markup."""
    # Protect inline code first so its contents are not re-interpreted.
    codes: list[str] = []

    def stash(m: re.Match) -> str:
        codes.append(m.group(1))
        return f"\x00{len(codes) - 1}\x00"

    text = _CODE.sub(stash, text)
    text = _LINK.sub(r"[\1|\2]", text)
    # Stash bold too: Confluence bold is *text*, which the italic pass would
    # otherwise re-match and turn into _text_.
    bolds: list[str] = []

    def stash_bold(m: re.Match) -> str:
        bolds.append(m.group(1) or m.group(2))
        return f"\x01{len(bolds) - 1}\x01"

    text = _BOLD.sub(stash_bold, text)
    text = _ITALIC.sub(lambda m: f"_{m.group(1) or m.group(2)}_", text)
    for i, bold in enumerate(bolds):
        text = text.replace(f"\x01{i}\x01", f"*{bold}*")
    for i, code in enumerate(codes):
        text = text.replace(f"\x00{i}\x00", "{{" + code + "}}")
    return text


def _split_table_row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def markdown_to_confluence(markdown: str) -> str:
    """Convert Markdown to Confluence wiki markup (paste into the editor's
    'Insert > Markup' / wiki-markup mode)."""
    out: list[str] = []
    lines = markdown.splitlines()
    i = 0
    in_fence = False
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            out.append("{code}" if not in_fence else "{code}")
            in_fence = not in_fence
            i += 1
            continue
        if in_fence:
            out.append(line)
            i += 1
            continue
        m = _HEADING.match(line)
        if m:
            out.append(f"h{len(m.group(1))}. {_inline_confluence(m.group(2).strip())}")
            i += 1
            continue
        if _HR.match(line):
            out.append("----")
            i += 1
            continue
        # Table: header row followed by a --- separator row.
        if (
            line.strip().startswith("|")
            and i + 1 < len(lines)
            and _TABLE_SEP.match(lines[i + 1].strip())
            and "-" in lines[i + 1]
        ):
            header = _split_table_row(line)
            out.append("||" + "||".join(_inline_confluence(c) for c in header) + "||")
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = _split_table_row(lines[i])
                out.append("|" + "|".join(_inline_confluence(c) for c in cells) + "|")
                i += 1
            continue
        m = _BULLET.match(line)
        if m:
            depth = len(m.group(1)) // 2 + 1
            out.append("*" * depth + " " + _inline_confluence(m.group(2)))
            i += 1
            continue
        m = _NUMBERED.match(line)
        if m:
            depth = len(m.group(1)) // 2 + 1
            out.append("#" * depth + " " + _inline_confluence(m.group(2)))
            i += 1
            continue
        if line.lstrip().startswith("> "):
            out.append("{quote}" + _inline_confluence(line.lstrip()[2:]) + "{quote}")
            i += 1
            continue
        out.append(_inline_confluence(line) if line.strip() else "")
        i += 1
    if in_fence:  # unterminated fence: close it rather than emit broken markup
        out.append("{code}")
    return "\n".join(out).rstrip() + "\n"


def markdown_to_notion(markdown: str) -> str:
    """Normalise Markdown for Notion import / paste.

    Notion imports Markdown natively; the failure modes are HTML comments and
    very deep headings (Notion has three heading levels). Strip HTML comments
    and clamp h4-h6 to h3, leaving everything else byte-identical.
    """
    text = re.sub(r"<!--.*?-->", "", markdown, flags=re.DOTALL)
    out = []
    for line in text.splitlines():
        m = _HEADING.match(line)
        if m and len(m.group(1)) > 3:
            out.append("### " + m.group(2))
        else:
            out.append(line)
    return "\n".join(out).strip() + "\n"


def convert(markdown: str, fmt: str) -> str:
    if fmt == "confluence":
        return markdown_to_confluence(markdown)
    if fmt == "notion":
        return markdown_to_notion(markdown)
    if fmt == "markdown":
        return markdown
    raise ValueError(f"unknown format: {fmt}")
