"""
Zero-dependency linear-time GitHub-Flavored Markdown renderer and HTML tag stripper.
"""

from __future__ import annotations

import bisect
import html
import re
from collections.abc import Mapping, Sequence
from html.parser import HTMLParser
from typing import Any, Final, Literal

HtmlInputMode = Literal["strip", "escape", "allow"]

_MAX_MARKDOWN_BYTES: Final[int] = 1024 * 1024
_MAX_NESTING_DEPTH: Final[int] = 16
_MAX_HTML_TAG_LEN: Final[int] = 4_096
_MAX_LINK_DEST_LEN: Final[int] = 8_192
_MAX_LINK_PAREN_DEPTH: Final[int] = 32
_VALID_HTML_INPUT: Final[frozenset[str]] = frozenset({"strip", "escape", "allow"})
_SAFE_LINK_SCHEMES: Final[frozenset[str]] = frozenset(
    {"http", "https", "mailto", "tel"}
)
_LANG_SANITIZE_RE: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9_+-]")
_HEADING_RE: Final[re.Pattern[str]] = re.compile(r"^(#{1,6})(?:[ \t]+(.*?)|[ \t]*)$")
_HR_RE: Final[re.Pattern[str]] = re.compile(
    r"^[ ]{0,3}(?:(\*[ \t]*){3,}|(-[ \t]*){3,}|(_[ \t]*){3,})$"
)
_FENCE_OPEN_RE: Final[re.Pattern[str]] = re.compile(
    r"^[ ]{0,3}(`{3,}|~{3,})[ \t]*(.*)$"
)
_FENCE_CLOSE_RE: Final[re.Pattern[str]] = re.compile(
    r"^[ ]{0,3}(`{3,}|~{3,})[ \t]*$"
)
_UL_ITEM_RE: Final[re.Pattern[str]] = re.compile(r"^([ ]{0,3})([-*+])[ \t]+(.*)$")
_OL_ITEM_RE: Final[re.Pattern[str]] = re.compile(
    r"^([ ]{0,3})(\d{1,9})([.)])[ \t]+(.*)$"
)
_TABLE_SEP_CELL_RE: Final[re.Pattern[str]] = re.compile(r"^:?-{1,}:?$")
_TAG_NAME_EXTRACT_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z][A-Za-z0-9:-]*")
_CONTROL_AND_SPACE_RE: Final[re.Pattern[str]] = re.compile(r"[\x00-\x20\x7f]+")


class _TagStripParser(HTMLParser):
    """Linear-time ``HTMLParser`` preserving only explicitly allowlisted tag names."""

    def __init__(self, allowed_tags: frozenset[str]) -> None:
        super().__init__(convert_charrefs=False)
        self._allowed = allowed_tags
        self._parts: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag.lower() in self._allowed:
            raw = self.get_starttag_text()
            self._parts.append(raw if raw is not None else f"<{tag}>")

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag.lower() in self._allowed:
            raw = self.get_starttag_text()
            self._parts.append(raw if raw is not None else f"<{tag} />")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in self._allowed:
            self._parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self._parts.append(data)

    def handle_entityref(self, name: str) -> None:
        self._parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._parts.append(f"&#{name};")

    def get_output(self) -> str:
        return "".join(self._parts)


def _normalize_allowed_tags(
    allowed_tags: str | Sequence[str] | None,
) -> frozenset[str]:
    if allowed_tags is None:
        return frozenset()
    if isinstance(allowed_tags, str):
        return frozenset(m.lower() for m in _TAG_NAME_EXTRACT_RE.findall(allowed_tags))
    if isinstance(allowed_tags, Sequence) and not isinstance(
        allowed_tags, (bytes, bytearray, memoryview)
    ):
        tags: set[str] = set()
        for item in allowed_tags:
            if not isinstance(item, str):
                raise TypeError(
                    f"strip_tags() allowed_tags items must be str, got {type(item).__name__}."
                )
            for match in _TAG_NAME_EXTRACT_RE.findall(item):
                tags.add(match.lower())
        return frozenset(tags)
    raise TypeError(
        f"strip_tags() allowed_tags must be str, Sequence[str], or None, got {type(allowed_tags).__name__}."
    )


def strip_html_tags(
    text: str,
    allowed_tags: str | Sequence[str] | None = None,
) -> str:
    """Remove HTML tags from ``text``, optionally retaining ``allowed_tags``."""
    if not isinstance(text, str):
        raise TypeError(f"strip_tags() expects a str, got {type(text).__name__}.")
    if not text:
        return text
    allowed = _normalize_allowed_tags(allowed_tags)
    parser = _TagStripParser(allowed)
    parser.feed(text)
    parser.close()
    return parser.get_output()


def _resolve_markdown_options(
    options: Mapping[str, Any] | None,
    *,
    html_input: HtmlInputMode | None,
    allow_unsafe_links: bool | None,
) -> tuple[HtmlInputMode, bool]:
    mode_raw: object = "strip"
    unsafe_raw: object = False

    if options is not None:
        if not isinstance(options, Mapping):
            raise TypeError(
                f"Markdown options must be a Mapping or None, got {type(options).__name__}."
            )
        if "html_input" in options:
            mode_raw = options["html_input"]
        if "allow_unsafe_links" in options:
            unsafe_raw = options["allow_unsafe_links"]

    if html_input is not None:
        mode_raw = html_input
    if allow_unsafe_links is not None:
        unsafe_raw = allow_unsafe_links

    if not isinstance(mode_raw, str) or mode_raw not in _VALID_HTML_INPUT:
        raise ValueError(
            f"Invalid markdown html_input {mode_raw!r}; expected 'strip', 'escape', or 'allow'."
        )
    if not isinstance(unsafe_raw, bool):
        raise TypeError(
            f"Markdown allow_unsafe_links must be a bool, got {type(unsafe_raw).__name__}."
        )
    mode: HtmlInputMode = (
        "strip"
        if mode_raw == "strip"
        else ("escape" if mode_raw == "escape" else "allow")
    )
    return mode, unsafe_raw


def _is_safe_url(raw_url: str, *, allow_unsafe_links: bool) -> bool:
    if allow_unsafe_links:
        return True
    cleaned = _CONTROL_AND_SPACE_RE.sub("", html.unescape(raw_url)).lower()
    if not cleaned:
        return True
    # Relative paths and fragment identifiers are safe
    if cleaned.startswith(("/", "./", "../", "#")):
        return True
    colon_idx = cleaned.find(":")
    if colon_idx == -1:
        return True
    slash_idx = cleaned.find("/")
    query_idx = cleaned.find("?")
    hash_idx = cleaned.find("#")
    delimiters = [idx for idx in (slash_idx, query_idx, hash_idx) if idx != -1]
    if delimiters and colon_idx > min(delimiters):
        return True
    scheme = cleaned[:colon_idx]
    return scheme in _SAFE_LINK_SCHEMES


def _scan_html_tag(
    text: str,
    pos: int,
    *,
    last_comment_end: int,
) -> int | None:
    n = len(text)
    if pos + 2 >= n or text[pos] != "<":
        return None

    if text.startswith("<!--", pos):
        if pos + 4 > last_comment_end:
            return None
        end = text.find("-->", pos + 4)
        return end + 3 if end != -1 else None

    limit = min(n, pos + _MAX_HTML_TAG_LEN)
    second = text[pos + 1]
    if second in ("?", "!"):
        end = text.find(">", pos + 2, limit)
        return end + 1 if end != -1 else None

    idx = pos + 1
    if second == "/":
        idx += 1
    if idx >= limit or not (text[idx].isascii() and text[idx].isalpha()):
        return None

    while idx < limit and (
        text[idx].isascii() and (text[idx].isalnum() or text[idx] in ("-", ":"))
    ):
        idx += 1

    if second == "/":
        while idx < limit and text[idx] in " \t":
            idx += 1
        return idx + 1 if idx < limit and text[idx] == ">" else None

    quote: str | None = None
    while idx < limit:
        ch = text[idx]
        if quote is not None:
            if ch == quote:
                quote = None
        else:
            if ch in ('"', "'"):
                quote = ch
            elif ch == ">":
                return idx + 1
            elif ch == "<":
                return None
        idx += 1
    return None


def _parse_autolink(text: str, pos: int) -> tuple[str, str, int] | None:
    n = len(text)
    if text[pos] != "<":
        return None
    limit = min(n, pos + _MAX_HTML_TAG_LEN)
    idx = pos + 1
    while idx < limit:
        ch = text[idx]
        if ch == ">":
            break
        if ch.isspace() or ord(ch) < 32 or ch == "<":
            return None
        idx += 1
    else:
        return None

    inner = text[pos + 1 : idx]
    if not inner:
        return None
    if "://" in inner:
        scheme = inner.split("://", 1)[0]
        if (
            len(scheme) >= 2
            and scheme[0].isascii()
            and scheme[0].isalpha()
            and all(c.isascii() and (c.isalnum() or c in "+.-") for c in scheme)
        ):
            return inner, inner, idx + 1
    lower_inner = inner.lower()
    if lower_inner.startswith(("mailto:", "tel:")) and len(inner) > inner.find(":") + 1:
        return inner, inner, idx + 1
    if "@" in inner and ":" not in inner and not inner.startswith("@") and not inner.endswith("@"):
        local, _, domain = inner.partition("@")
        if local and "." in domain:
            return f"mailto:{inner}", inner, idx + 1
    return None


def _parse_link_or_image(
    text: str,
    pos: int,
    *,
    close_bracket: int,
    is_image: bool,
) -> tuple[str, str, str | None, int] | None:
    n = len(text)
    bracket_start = pos + (2 if is_image else 1)
    if close_bracket + 1 >= n or text[close_bracket + 1] != "(":
        return None

    label = text[bracket_start:close_bracket]
    dest_start = close_bracket + 2
    dest_limit = min(n, dest_start + _MAX_LINK_DEST_LEN)
    p = dest_start
    while p < dest_limit and text[p] in " \t":
        p += 1

    url_chars: list[str] = []
    if p < dest_limit and text[p] == "<":
        p += 1
        while p < dest_limit and text[p] != ">":
            if text[p] in ("\n", "\r"):
                return None
            url_chars.append(text[p])
            p += 1
        if p >= dest_limit or text[p] != ">":
            return None
        p += 1
    else:
        paren_depth = 0
        while p < dest_limit:
            ch = text[p]
            if ch == "\\" and p + 1 < dest_limit:
                url_chars.append(text[p + 1])
                p += 2
                continue
            if ch == "(":
                paren_depth += 1
                if paren_depth > _MAX_LINK_PAREN_DEPTH:
                    return None
                url_chars.append(ch)
            elif ch == ")":
                if paren_depth == 0:
                    break
                paren_depth -= 1
                url_chars.append(ch)
            elif ch in (" ", "\t", "\n", "\r"):
                break
            else:
                url_chars.append(ch)
            p += 1

    while p < dest_limit and text[p] in " \t":
        p += 1

    title: str | None = None
    if p < dest_limit and text[p] in ('"', "'"):
        quote_char = text[p]
        p += 1
        t_chars: list[str] = []
        while p < dest_limit and text[p] != quote_char:
            if text[p] == "\\" and p + 1 < dest_limit:
                t_chars.append(text[p + 1])
                p += 2
                continue
            t_chars.append(text[p])
            p += 1
        if p >= dest_limit:
            return None
        title = "".join(t_chars)
        p += 1
        while p < dest_limit and text[p] in " \t":
            p += 1

    if p >= dest_limit or text[p] != ")":
        return None

    return label, "".join(url_chars), title, p + 1


def _find_matching_tick_run(
    tick_positions: dict[int, list[int]],
    pos: int,
    run_len: int,
) -> int:
    positions = tick_positions.get(run_len)
    if not positions:
        return -1
    bi = bisect.bisect_right(positions, pos)
    return positions[bi] if bi < len(positions) else -1


def _find_closing_delimiter(
    text: str,
    start: int,
    delim: str,
    *,
    require_boundary: bool,
    tick_positions: dict[int, list[int]],
) -> tuple[int | None, bool]:
    n = len(text)
    dlen = len(delim)
    idx = start
    while idx <= n - dlen:
        ch = text[idx]
        if ch == "\\" and idx + 1 < n:
            idx += 2
            continue
        if ch == "`":
            run = 1
            while idx + run < n and text[idx + run] == "`":
                run += 1
            close = _find_matching_tick_run(tick_positions, idx, run)
            if close != -1:
                idx = close + run
                continue
            idx += run
            continue
        if text.startswith(delim, idx):
            if idx == start:
                return None, False
            prev_ch = text[idx - 1]
            if prev_ch.isspace():
                idx += 1
                continue
            if require_boundary and idx + dlen < n:
                next_ch = text[idx + dlen]
                if next_ch.isalnum():
                    idx += 1
                    continue
            return idx, False
        idx += 1
    return None, True


def _index_inline_tokens(
    text: str,
) -> tuple[dict[int, list[int]], dict[int, int]]:
    n = len(text)
    tick_positions: dict[int, list[int]] = {}
    if "`" in text:
        ti = 0
        while ti < n:
            if text[ti] == "`":
                t_start = ti
                while ti < n and text[ti] == "`":
                    ti += 1
                tick_positions.setdefault(ti - t_start, []).append(t_start)
            else:
                ti += 1

    bracket_pairs: dict[int, int] = {}
    if "](" in text:
        open_stack: list[int] = []
        scan_i = 0
        while scan_i < n:
            sc = text[scan_i]
            if sc == "\\" and scan_i + 1 < n:
                scan_i += 2
                continue
            if sc == "`":
                run = 1
                while scan_i + run < n and text[scan_i + run] == "`":
                    run += 1
                close = _find_matching_tick_run(tick_positions, scan_i, run)
                if close != -1:
                    scan_i = close + run
                    continue
                scan_i += run
                continue
            if sc == "[":
                open_stack.append(scan_i)
            elif sc == "]" and open_stack:
                opener = open_stack.pop()
                if scan_i + 1 < n and text[scan_i + 1] == "(":
                    bracket_pairs[opener] = scan_i
            scan_i += 1
    return tick_positions, bracket_pairs


def _render_inline(
    text: str,
    *,
    html_input: HtmlInputMode,
    allow_unsafe_links: bool,
    depth: int = 0,
) -> str:
    if not text:
        return ""
    if depth > _MAX_NESTING_DEPTH:
        return html.escape(text, quote=True)

    out: list[str] = []
    n = len(text)
    tick_positions, bracket_pairs = _index_inline_tokens(text)
    last_gt = text.rfind(">")
    last_comment_end = text.rfind("-->")
    last_close_paren = text.rfind(")")
    dead_delims: set[tuple[str, bool]] = set()
    idx = 0
    while idx < n:
        ch = text[idx]

        # 1. Backslash escape for ASCII punctuation
        if ch == "\\" and idx + 1 < n:
            nxt = text[idx + 1]
            if nxt == "\n":
                out.append("<br />\n")
                idx += 2
                continue
            if not nxt.isalnum() and not nxt.isspace():
                out.append(html.escape(nxt, quote=True))
                idx += 2
                continue

        # 2. Line break (two trailing spaces + \n)
        if ch == " " and text.startswith("  \n", idx):
            out.append("<br />\n")
            idx += 3
            continue

        # 3. Code span (O(log N) via pre-indexed maximal backtick runs)
        if ch == "`":
            tick_len = 1
            while idx + tick_len < n and text[idx + tick_len] == "`":
                tick_len += 1
            close = _find_matching_tick_run(tick_positions, idx, tick_len)
            if close != -1:
                inner_code = text[idx + tick_len : close]
                if (
                    len(inner_code) >= 2
                    and inner_code.startswith(" ")
                    and inner_code.endswith(" ")
                    and inner_code.strip(" ") != ""
                ):
                    inner_code = inner_code[1:-1]
                out.append(f"<code>{html.escape(inner_code, quote=True)}</code>")
                idx = close + tick_len
                continue
            out.append("`" * tick_len)
            idx += tick_len
            continue

        # 4. Autolinks or raw inline HTML tags
        if ch == "<" and idx < last_gt:
            autolink = _parse_autolink(text, idx)
            if autolink is not None:
                href, label_text, end_pos = autolink
                if _is_safe_url(href, allow_unsafe_links=allow_unsafe_links):
                    out.append(
                        f'<a href="{html.escape(href, quote=True)}">'
                        f"{html.escape(label_text, quote=True)}</a>"
                    )
                else:
                    out.append(f"<a>{html.escape(label_text, quote=True)}</a>")
                idx = end_pos
                continue

            tag_end = _scan_html_tag(text, idx, last_comment_end=last_comment_end)
            if tag_end is not None:
                raw_tag = text[idx:tag_end]
                if html_input == "allow":
                    out.append(raw_tag)
                elif html_input == "escape":
                    out.append(html.escape(raw_tag, quote=True))
                idx = tag_end
                continue

        # 5. Images ![alt](src)
        if ch == "!" and idx + 1 < n and text[idx + 1] == "[":
            close_br = bracket_pairs.get(idx + 1)
            if close_br is not None and close_br + 1 < last_close_paren:
                parsed_img = _parse_link_or_image(
                    text, idx, close_bracket=close_br, is_image=True
                )
                if parsed_img is not None:
                    alt, src, title, end_pos = parsed_img
                    if _is_safe_url(src, allow_unsafe_links=allow_unsafe_links):
                        title_attr = (
                            f' title="{html.escape(title, quote=True)}"'
                            if title is not None
                            else ""
                        )
                        out.append(
                            f'<img src="{html.escape(src, quote=True)}" '
                            f'alt="{html.escape(alt, quote=True)}"{title_attr} />'
                        )
                    else:
                        out.append(html.escape(alt, quote=True))
                    idx = end_pos
                    continue

        # 6. Links [label](href)
        if ch == "[":
            close_br = bracket_pairs.get(idx)
            if close_br is not None and close_br + 1 < last_close_paren:
                parsed_link = _parse_link_or_image(
                    text, idx, close_bracket=close_br, is_image=False
                )
                if parsed_link is not None:
                    label, href, title, end_pos = parsed_link
                    rendered_label = _render_inline(
                        label,
                        html_input=html_input,
                        allow_unsafe_links=allow_unsafe_links,
                        depth=depth + 1,
                    )
                    if _is_safe_url(href, allow_unsafe_links=allow_unsafe_links):
                        title_attr = (
                            f' title="{html.escape(title, quote=True)}"'
                            if title is not None
                            else ""
                        )
                        out.append(
                            f'<a href="{html.escape(href, quote=True)}"{title_attr}>'
                            f"{rendered_label}</a>"
                        )
                    else:
                        out.append(f"<a>{rendered_label}</a>")
                    idx = end_pos
                    continue

        # 7. Strikethrough ~~text~~
        if text.startswith("~~", idx) and ("~~", False) not in dead_delims:
            close_strike, hit_eof = _find_closing_delimiter(
                text,
                idx + 2,
                "~~",
                require_boundary=False,
                tick_positions=tick_positions,
            )
            if close_strike is not None:
                inner_del = _render_inline(
                    text[idx + 2 : close_strike],
                    html_input=html_input,
                    allow_unsafe_links=allow_unsafe_links,
                    depth=depth + 1,
                )
                out.append(f"<del>{inner_del}</del>")
                idx = close_strike + 2
                continue
            if hit_eof:
                dead_delims.add(("~~", False))

        # 8. Bold + Italic (*** / ___), Bold (** / __), Italic (* / _)
        if ch in ("*", "_"):
            require_boundary = ch == "_"
            can_open = True
            if require_boundary and idx > 0 and text[idx - 1].isalnum():
                can_open = False
            if can_open and idx + 1 < n and not text[idx + 1].isspace():
                matched_emph = False
                for delim, open_tag, close_tag in (
                    (ch * 3, "<em><strong>", "</strong></em>"),
                    (ch * 2, "<strong>", "</strong>"),
                    (ch, "<em>", "</em>"),
                ):
                    if text.startswith(delim, idx) and (delim, require_boundary) not in dead_delims:
                        close_emph, hit_eof = _find_closing_delimiter(
                            text,
                            idx + len(delim),
                            delim,
                            require_boundary=require_boundary,
                            tick_positions=tick_positions,
                        )
                        if close_emph is not None:
                            inner_em = _render_inline(
                                text[idx + len(delim) : close_emph],
                                html_input=html_input,
                                allow_unsafe_links=allow_unsafe_links,
                                depth=depth + 1,
                            )
                            out.append(f"{open_tag}{inner_em}{close_tag}")
                            idx = close_emph + len(delim)
                            matched_emph = True
                            break
                        if hit_eof:
                            dead_delims.add((delim, require_boundary))
                if matched_emph:
                    continue

        out.append(html.escape(ch, quote=True))
        idx += 1

    return "".join(out)


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip().removeprefix("|")
    if stripped.endswith("|") and not stripped.endswith("\\|"):
        stripped = stripped[:-1]
    cells: list[str] = []
    cur: list[str] = []
    i = 0
    n = len(stripped)
    while i < n:
        if stripped[i] == "\\" and i + 1 < n and stripped[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if stripped[i] == "|":
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(stripped[i])
        i += 1
    cells.append("".join(cur).strip())
    return cells


def _parse_table_alignments(line: str, expected_cols: int) -> list[str | None] | None:
    if "|" not in line:
        return None
    cells = _split_table_row(line)
    if len(cells) != expected_cols or expected_cols == 0:
        return None
    aligns: list[str | None] = []
    for cell in cells:
        if not _TABLE_SEP_CELL_RE.fullmatch(cell):
            return None
        left = cell.startswith(":")
        right = cell.endswith(":")
        if left and right:
            aligns.append("center")
        elif right:
            aligns.append("right")
        elif left:
            aligns.append("left")
        else:
            aligns.append(None)
    return aligns


def _match_fence_open(line: str) -> re.Match[str] | None:
    match = _FENCE_OPEN_RE.match(line)
    if match is None:
        return None
    if match.group(1)[0] == "`" and "`" in match.group(2):
        return None
    return match


def _is_block_boundary(lines: list[str], idx: int) -> bool:
    line = lines[idx]
    if not line.strip():
        return True
    if _match_fence_open(line) or _HEADING_RE.match(line) or _HR_RE.match(line):
        return True
    return bool(
        line.lstrip().startswith(">") or _UL_ITEM_RE.match(line) or _OL_ITEM_RE.match(line)
    )


def _render_blocks(
    lines: list[str],
    *,
    html_input: HtmlInputMode,
    allow_unsafe_links: bool,
    depth: int = 0,
) -> list[str]:
    if depth > _MAX_NESTING_DEPTH:
        text = "\n".join(lines).strip()
        if not text:
            return []
        return [f"<p>{html.escape(text, quote=True)}</p>"]

    blocks: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue

        # 1. Fenced code block
        fence_match = _match_fence_open(line)
        if fence_match is not None:
            fence = fence_match.group(1)
            fence_char = fence[0]
            fence_len = len(fence)
            info = fence_match.group(2).strip().split(" ", 1)[0]
            clean_lang = _LANG_SANITIZE_RE.sub("", info)
            i += 1
            code_lines: list[str] = []
            while i < n:
                close_m = _FENCE_CLOSE_RE.match(lines[i])
                if (
                    close_m is not None
                    and close_m.group(1)[0] == fence_char
                    and len(close_m.group(1)) >= fence_len
                ):
                    i += 1
                    break
                code_lines.append(lines[i])
                i += 1
            body = html.escape("\n".join(code_lines), quote=True)
            if body:
                body = f"{body}\n"
            lang_attr = f' class="language-{clean_lang}"' if clean_lang else ""
            blocks.append(f"<pre><code{lang_attr}>{body}</code></pre>")
            continue

        # 2. ATX heading
        heading_match = _HEADING_RE.match(line)
        if heading_match is not None:
            level = len(heading_match.group(1))
            raw_heading = (heading_match.group(2) or "").strip()
            # Strip optional trailing closing hashes preceded by whitespace
            raw_heading = re.sub(r"[ \t]+#+$", "", raw_heading).strip()
            rendered_h = _render_inline(
                raw_heading,
                html_input=html_input,
                allow_unsafe_links=allow_unsafe_links,
            )
            blocks.append(f"<h{level}>{rendered_h}</h{level}>")
            i += 1
            continue

        # 3. Horizontal rule
        if _HR_RE.match(line):
            blocks.append("<hr />")
            i += 1
            continue

        # 4. Blockquote
        if line.lstrip().startswith(">"):
            quote_lines: list[str] = []
            while i < n and lines[i].lstrip().startswith(">"):
                stripped = lines[i].lstrip()[1:].removeprefix(" ")
                quote_lines.append(stripped)
                i += 1
            inner_blocks = _render_blocks(
                quote_lines,
                html_input=html_input,
                allow_unsafe_links=allow_unsafe_links,
                depth=depth + 1,
            )
            joined = "\n".join(inner_blocks)
            blocks.append(f"<blockquote>\n{joined}\n</blockquote>" if joined else "<blockquote></blockquote>")
            continue

        # 5. Unordered or Ordered list
        ul_match = _UL_ITEM_RE.match(line)
        ol_match = _OL_ITEM_RE.match(line) if ul_match is None else None
        if ul_match is not None or ol_match is not None:
            is_ordered = ol_match is not None
            tag = "ol" if is_ordered else "ul"
            start_attr = ""
            if ol_match is not None and ol_match.group(2) != "1":
                start_num = int(ol_match.group(2))
                start_attr = f' start="{start_num}"'

            items_html: list[str] = []
            while i < n:
                cur_line = lines[i]
                cur_ul = _UL_ITEM_RE.match(cur_line) if not is_ordered else None
                cur_ol = _OL_ITEM_RE.match(cur_line) if is_ordered else None
                item_match = cur_ol if is_ordered else cur_ul
                if item_match is None:
                    break

                item_lines: list[str] = [
                    item_match.group(4 if is_ordered else 3)
                ]
                i += 1
                while i < n:
                    nxt = lines[i]
                    if not nxt.strip():
                        break
                    if _UL_ITEM_RE.match(nxt) or _OL_ITEM_RE.match(nxt) or _match_fence_open(nxt) or _HEADING_RE.match(nxt) or _HR_RE.match(nxt) or nxt.lstrip().startswith(">"):
                        break
                    item_lines.append(nxt.lstrip())
                    i += 1
                rendered_item = _render_inline(
                    "\n".join(item_lines).strip(),
                    html_input=html_input,
                    allow_unsafe_links=allow_unsafe_links,
                )
                items_html.append(f"<li>{rendered_item}</li>")
                if i < n and not lines[i].strip():
                    # Consume a single blank line if another list item follows
                    if i + 1 < n and (
                        (_OL_ITEM_RE.match(lines[i + 1]) if is_ordered else _UL_ITEM_RE.match(lines[i + 1]))
                        is not None
                    ):
                        i += 1
                    else:
                        break
            blocks.append(f"<{tag}{start_attr}>\n" + "\n".join(items_html) + f"\n</{tag}>")
            continue

        # 6. GFM Pipe Table
        if "|" in line and i + 1 < n:
            headers = _split_table_row(line)
            aligns = _parse_table_alignments(lines[i + 1], len(headers))
            if aligns is not None:
                th_cells = []
                for h_text, align in zip(headers, aligns, strict=True):
                    rendered_cell = _render_inline(
                        h_text,
                        html_input=html_input,
                        allow_unsafe_links=allow_unsafe_links,
                    )
                    align_attr = f' style="text-align: {align}"' if align else ""
                    th_cells.append(f"<th{align_attr}>{rendered_cell}</th>")
                thead = "<thead>\n<tr>" + "".join(th_cells) + "</tr>\n</thead>"
                i += 2
                body_rows: list[str] = []
                while i < n and lines[i].strip() and "|" in lines[i] and not _is_block_boundary(lines, i):
                    row_cells = _split_table_row(lines[i])
                    td_cells: list[str] = []
                    for col_idx, align in enumerate(aligns):
                        cell_raw = row_cells[col_idx] if col_idx < len(row_cells) else ""
                        rendered_td = _render_inline(
                            cell_raw,
                            html_input=html_input,
                            allow_unsafe_links=allow_unsafe_links,
                        )
                        align_attr = f' style="text-align: {align}"' if align else ""
                        td_cells.append(f"<td{align_attr}>{rendered_td}</td>")
                    body_rows.append("<tr>" + "".join(td_cells) + "</tr>")
                    i += 1
                tbody = (
                    "\n<tbody>\n" + "\n".join(body_rows) + "\n</tbody>"
                    if body_rows
                    else ""
                )
                blocks.append(f"<table>\n{thead}{tbody}\n</table>")
                continue

        # 7. Paragraph
        para_lines: list[str] = [line]
        i += 1
        while i < n and not _is_block_boundary(lines, i):
            para_lines.append(lines[i])
            i += 1
        rendered_para = _render_inline(
            "\n".join(para_lines),
            html_input=html_input,
            allow_unsafe_links=allow_unsafe_links,
        )
        if rendered_para or html_input != "strip":
            blocks.append(f"<p>{rendered_para}</p>")

    return blocks


def render_inline_markdown(
    string: str,
    options: Mapping[str, Any] | None = None,
    *,
    html_input: HtmlInputMode | None = None,
    allow_unsafe_links: bool | None = None,
) -> str:
    """Convert GitHub-Flavored Markdown ``string`` into inline HTML without a block wrapper."""
    if not isinstance(string, str):
        raise TypeError(
            f"inline_markdown() expects a str, got {type(string).__name__}."
        )
    if len(string) > _MAX_MARKDOWN_BYTES:
        raise ValueError(
            f"Markdown input exceeds maximum length of {_MAX_MARKDOWN_BYTES} characters."
        )
    mode, allow_unsafe = _resolve_markdown_options(
        options,
        html_input=html_input,
        allow_unsafe_links=allow_unsafe_links,
    )
    if not string:
        return ""
    normalized = string.replace("\r\n", "\n").replace("\r", "\n")
    return _render_inline(
        normalized,
        html_input=mode,
        allow_unsafe_links=allow_unsafe,
    )


def render_markdown(
    string: str,
    options: Mapping[str, Any] | None = None,
    *,
    html_input: HtmlInputMode | None = None,
    allow_unsafe_links: bool | None = None,
) -> str:
    """Convert GitHub-Flavored Markdown ``string`` into HTML blocks."""
    if not isinstance(string, str):
        raise TypeError(f"markdown() expects a str, got {type(string).__name__}.")
    if len(string) > _MAX_MARKDOWN_BYTES:
        raise ValueError(
            f"Markdown input exceeds maximum length of {_MAX_MARKDOWN_BYTES} characters."
        )
    mode, allow_unsafe = _resolve_markdown_options(
        options,
        html_input=html_input,
        allow_unsafe_links=allow_unsafe_links,
    )
    if not string:
        return ""
    normalized = string.replace("\r\n", "\n").replace("\r", "\n")
    blocks = _render_blocks(
        normalized.split("\n"),
        html_input=mode,
        allow_unsafe_links=allow_unsafe,
    )
    return "\n".join(blocks)


__all__ = [
    "HtmlInputMode",
    "render_inline_markdown",
    "render_markdown",
    "strip_html_tags",
]
