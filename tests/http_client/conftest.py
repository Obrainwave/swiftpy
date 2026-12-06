from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from swiftpy import Http, HttpClientManager, HttpFake, Sleep


@pytest.fixture(autouse=True)
async def _cleanup_http_client_state() -> AsyncIterator[None]:
    """Ensure every HTTP client test starts and finishes with clean manager, fake, and sleep state."""
    try:
        Http.reset_globals()
    finally:
        try:
            HttpFake.clear()
        finally:
            Sleep.restore()
    try:
        yield
    finally:
        try:
            Http.reset_globals()
        finally:
            try:
                await Http.aclose()
            finally:
                try:
                    HttpClientManager.set_instance(None)
                finally:
                    try:
                        HttpFake.clear()
                    finally:
                        Sleep.restore()
