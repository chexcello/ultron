"""Helpers for research report titles."""

import re

MAX_REPORT_TITLE_LENGTH = 120
_LEADING_H1 = re.compile(r"\A\s*#[ \t]+(?P<title>[^\n]+?)[ \t#]*(?:\n|\Z)")


def split_report_title(content):
    """Return (title, body) when a report opens with a level-1 Markdown heading.

    The heading becomes the report's title and is removed from the body so the
    page shows it once. Returns (None, content) when there is no leading H1.
    """
    text = content or ""
    match = _LEADING_H1.match(text)
    if not match:
        return None, text
    title = re.sub(r"[*_`]+", "", match.group("title")).strip()
    title = " ".join(title.split())
    if not title:
        return None, text
    if len(title) > MAX_REPORT_TITLE_LENGTH:
        title = title[: MAX_REPORT_TITLE_LENGTH - 1].rstrip() + "…"
    return title, text[match.end():].lstrip("\n")
