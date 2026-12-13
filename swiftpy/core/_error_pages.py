"""
Internal HTML error-page resolution and safe fallback rendering for ``ExceptionHandler``.
"""

from __future__ import annotations

import asyncio
import html
import logging
import traceback
from http import HTTPStatus
from pathlib import Path
from typing import Final

from swiftpy.core.config import Config
from swiftpy.core.container import Container
from swiftpy.http.exceptions import HttpException
from swiftpy.http.response import Response, ResponseHeaders
from swiftpy.views.engine import ViewEngine, ViewError, ViewNotFoundError

logger = logging.getLogger("swiftpy.core.exceptions")

DEDICATED_ERROR_STATUSES: Final[frozenset[int]] = frozenset(
    {401, 402, 403, 404, 419, 429, 500, 503}
)

BUILTIN_ERRORS_DIR: Final[Path] = (
    Path(__file__).resolve().parent.parent / "views" / "templates" / "errors"
)


class CustomErrorEngineCache:
    """Per-``ExceptionHandler`` cache for resolved custom HTML error view engines."""

    __slots__ = ("_cache_key", "_engines")

    def __init__(self) -> None:
        self._cache_key: tuple[int, tuple[Path, ...]] | None = None
        self._engines: tuple[ViewEngine, ...] = ()

    def get(self, key: tuple[int, tuple[Path, ...]]) -> tuple[ViewEngine, ...] | None:
        if self._cache_key == key:
            return self._engines
        return None

    def set(
        self,
        key: tuple[int, tuple[Path, ...]],
        engines: tuple[ViewEngine, ...],
    ) -> None:
        self._cache_key = key
        self._engines = engines


def create_builtin_error_engine() -> ViewEngine:
    """Create a read-only ``ViewEngine`` pointing at built-in HTML error templates."""
    return ViewEngine(paths=[BUILTIN_ERRORS_DIR], auto_reload=False)


def _reason_phrase(status_code: int) -> str:
    if status_code == 419:
        return "Page Expired"
    try:
        return HTTPStatus(status_code).phrase
    except ValueError:
        return "Error"


def _build_custom_engines_sync(
    primary: ViewEngine | None,
    cfg: Config | None,
) -> tuple[ViewEngine, ...]:
    engines: list[ViewEngine] = []
    if primary is not None:
        resolved_primary = primary
        project_root = primary._anchor
    else:
        project_root = Path.cwd()
        resolved_primary = ViewEngine(config=cfg, base_path=project_root)
    engines.append(resolved_primary)

    resources_views = (project_root / "resources" / "views").resolve()
    primary_resolved = {p.resolve() for p in resolved_primary.paths}
    if resources_views not in primary_resolved:
        engines.append(
            ViewEngine(
                paths=[resources_views],
                config=cfg,
                base_path=project_root,
                auto_reload=resolved_primary._auto_reload,
            )
        )
    return tuple(engines)


async def _resolve_custom_engines_async(
    container: Container | None,
    cache: CustomErrorEngineCache | None = None,
) -> tuple[ViewEngine, ...]:
    primary: ViewEngine | None = None
    cfg: Config | None = None

    if container is not None:
        if container.has(ViewEngine):
            resolved = container.resolve(ViewEngine)
            if isinstance(resolved, ViewEngine):
                primary = resolved
        if container.has(Config):
            resolved_cfg = container.resolve(Config)
            if isinstance(resolved_cfg, Config):
                cfg = resolved_cfg

    cache_key: tuple[int, tuple[Path, ...]] = (
        id(primary) if primary is not None else 0,
        tuple(primary.paths) if primary is not None else (),
    )
    if cache is not None:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

    engines = await asyncio.to_thread(_build_custom_engines_sync, primary, cfg)
    if cache is not None:
        cache.set(cache_key, engines)
    return engines


def _render_debug_html_page(
    exc: Exception,
    status_code: int,
    title: str,
) -> str:
    exc_name = html.escape(type(exc).__name__, quote=True)
    exc_msg = html.escape(str(exc), quote=True)
    escaped_title = html.escape(title, quote=True)
    tb_text = html.escape(
        "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
        quote=True,
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '    <meta charset="utf-8">\n'
        '    <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"    <title>{status_code} {escaped_title}</title>\n"
        "    <style>\n"
        "        body { margin: 0; padding: 2rem; font-family: ui-sans-serif, system-ui, -apple-system, sans-serif; background: #111827; color: #f3f4f6; }\n"
        "        .card { max-width: 64rem; margin: 0 auto; background: #1f2937; border: 1px solid #374151; border-radius: 0.5rem; padding: 1.5rem; }\n"
        "        .badge { display: inline-block; padding: 0.25rem 0.6rem; font-size: 0.85rem; font-weight: 600; background: #991b1b; color: #fee2e2; border-radius: 0.25rem; }\n"
        "        h1 { margin: 0.75rem 0 0.5rem; font-size: 1.35rem; color: #f9fafb; }\n"
        "        p { margin: 0 0 1rem; color: #d1d5db; line-height: 1.5; }\n"
        "        pre { overflow-x: auto; padding: 1rem; background: #030712; color: #e5e7eb; border-radius: 0.375rem; font-size: 0.85rem; line-height: 1.45; }\n"
        "    </style>\n"
        "</head>\n"
        "<body>\n"
        '    <main class="card">\n'
        f'        <span class="badge">HTTP {status_code} &middot; {exc_name}</span>\n'
        f"        <h1>{escaped_title}</h1>\n"
        f"        <p>{exc_msg}</p>\n"
        f"        <pre>{tb_text}</pre>\n"
        "    </main>\n"
        "</body>\n"
        "</html>\n"
    )


def _render_minimal_html_fallback(
    status_code: int,
    title: str,
    message: str,
) -> str:
    esc_title = html.escape(title, quote=True)
    esc_msg = html.escape(message, quote=True)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '    <meta charset="utf-8">\n'
        '    <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"    <title>{esc_title}</title>\n"
        "</head>\n"
        "<body>\n"
        f"    <h1>{status_code} | {esc_title}</h1>\n"
        f"    <p>{esc_msg}</p>\n"
        "</body>\n"
        "</html>\n"
    )


def _build_html_response(
    content: str,
    *,
    status_code: int,
    headers: dict[str, str] | None = None,
) -> Response:
    resp_headers = ResponseHeaders()
    if headers:
        resp_headers.update(headers)
    resp_headers["content-type"] = "text/html; charset=utf-8"
    return Response(content=content, status_code=status_code, headers=resp_headers)


async def _try_render_template(
    engine: ViewEngine,
    template_name: str,
    context: dict[str, object],
) -> str | None:
    try:
        return await engine.render(template_name, context)
    except ViewNotFoundError:
        return None
    except ViewError:
        logger.exception("Failed rendering error template '%s'", template_name)
        return None
    except Exception:
        logger.exception("Unexpected error rendering template '%s'", template_name)
        return None


async def render_html_error_response(
    exc: Exception,
    *,
    status_code: int,
    message: str,
    headers: dict[str, str] | None = None,
    debug: bool = False,
    container: Container | None = None,
    builtin_engine: ViewEngine | None = None,
    custom_engine_cache: CustomErrorEngineCache | None = None,
) -> Response:
    """
    Render an HTML error page following debug (5xx), custom exact, custom series
    (``4xx`` / ``5xx``), built-in dedicated, built-in series, and minimal inline
    fallback precedence without blocking the event loop.
    """
    safe_message = (
        "Internal Server Error"
        if (not debug and status_code >= 500)
        else message
    )
    title = _reason_phrase(status_code)

    if debug and status_code >= 500:
        return _build_html_response(
            _render_debug_html_page(exc, status_code, title),
            status_code=status_code,
            headers=headers,
        )

    safe_http_exc = (
        exc
        if (isinstance(exc, HttpException) and (debug or status_code < 500))
        else HttpException(message=safe_message, status_code=status_code, headers=headers)
    )
    template_context: dict[str, object] = {
        "exception": safe_http_exc,
        "status_code": status_code,
        "title": title,
        "message": safe_message,
        "debug": debug,
    }

    custom_engines = await _resolve_custom_engines_async(
        container, cache=custom_engine_cache
    )
    exact_template = f"errors.{status_code}"

    for engine in custom_engines:
        rendered = await _try_render_template(engine, exact_template, template_context)
        if rendered is not None:
            return _build_html_response(
                rendered, status_code=status_code, headers=headers
            )

    series_key: str | None = None
    if 400 <= status_code < 500:
        series_key = "4xx"
    elif 500 <= status_code < 600:
        series_key = "5xx"

    if series_key is not None:
        series_template = f"errors.{series_key}"
        for engine in custom_engines:
            rendered = await _try_render_template(
                engine, series_template, template_context
            )
            if rendered is not None:
                return _build_html_response(
                    rendered, status_code=status_code, headers=headers
                )

    resolved_builtin_engine = (
        builtin_engine
        if builtin_engine is not None
        else create_builtin_error_engine()
    )
    if status_code in DEDICATED_ERROR_STATUSES:
        rendered = await _try_render_template(
            resolved_builtin_engine, str(status_code), template_context
        )
        if rendered is not None:
            return _build_html_response(
                rendered, status_code=status_code, headers=headers
            )

    if series_key is not None:
        rendered = await _try_render_template(
            resolved_builtin_engine, series_key, template_context
        )
        if rendered is not None:
            return _build_html_response(
                rendered, status_code=status_code, headers=headers
            )

    return _build_html_response(
        _render_minimal_html_fallback(status_code, title, safe_message),
        status_code=status_code,
        headers=headers,
    )


__all__ = [
    "BUILTIN_ERRORS_DIR",
    "DEDICATED_ERROR_STATUSES",
    "CustomErrorEngineCache",
    "create_builtin_error_engine",
    "render_html_error_response",
]
