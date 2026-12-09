"""
HTML-safe string wrapper and escaping utilities for SwiftPY.
"""

from __future__ import annotations

import html
import re
from typing import Final

_UNESCAPED_AMP_RE: Final[re.Pattern[str]] = re.compile(
    r"&(?!([A-Za-z][A-Za-z0-9]{1,31}|#[0-9]{1,7}|#[xX][0-9A-Fa-f]{1,6});)"
)


class HtmlString:
    """
    Immutable wrapper marking trusted HTML content so templates and ``e()`` emit it unescaped.

    Implements ``__html__()`` for native compatibility with Jinja2 / MarkupSafe autoescaping as
    well as SwiftPY's built-in fallback view and mail renderers.
    """

    __slots__ = ("_html",)

    def __init__(self, html_content: str = "") -> None:
        if not isinstance(html_content, str):
            raise TypeError(
                f"HtmlString expects a str, got {type(html_content).__name__}."
            )
        self._html: str = html_content

    def to_html(self) -> str:
        """Return the underlying raw HTML string."""
        return self._html

    def __html__(self) -> str:
        """Return raw HTML for template engines supporting the ``__html__`` protocol."""
        return self._html

    def is_empty(self) -> bool:
        """Return ``True`` when the underlying HTML string is empty."""
        return self._html == ""

    def is_not_empty(self) -> bool:
        """Return ``True`` when the underlying HTML string is non-empty."""
        return self._html != ""

    def __str__(self) -> str:
        return self._html

    def __repr__(self) -> str:
        return f"HtmlString({self._html!r})"

    def __len__(self) -> int:
        return len(self._html)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, HtmlString):
            return NotImplemented
        return self._html == other._html

    def __hash__(self) -> int:
        return hash((type(self), self._html))


def e(value: object, *, double_encode: bool = True) -> str:
    """
    HTML-escape ``value`` (including single and double quotes) for safe HTML output.

    Values implementing ``__html__()`` (such as ``HtmlString``) are returned unescaped.
    When ``double_encode=False``, existing valid HTML entities (such as ``&amp;`` or
    ``&#x27;``) are preserved rather than double-encoded.
    """
    if not isinstance(double_encode, bool):
        raise TypeError(
            f"e() double_encode must be a bool, got {type(double_encode).__name__}."
        )
    if value is None:
        return ""

    html_hook = getattr(value, "__html__", None)
    if callable(html_hook):
        rendered = html_hook()
        if not isinstance(rendered, str):
            raise TypeError(
                f"__html__() must return str, got {type(rendered).__name__}."
            )
        return rendered

    text = str(value)
    if double_encode:
        return html.escape(text, quote=True)

    escaped = _UNESCAPED_AMP_RE.sub("&amp;", text)
    return (
        escaped.replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#x27;")
    )


__all__ = [
    "HtmlString",
    "e",
]
