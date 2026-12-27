from __future__ import annotations

from typing import assert_type

from swiftpy import Str, Stringable
from swiftpy.console.stubs import get_project_stub, get_stub


def _verify_v054_unslug_static_types() -> None:
    """Static type-checker contract for v0.5.4 Str.unslug, Stringable.unslug, and stub loaders."""
    assert_type(Str.unslug("the-art-of-war"), str)
    assert_type(Str.unslug("the_art_of_war", "_"), str)
    assert_type(Str.unslug("the-art-of-war", style="apa"), str)

    chained = assert_type(Str.of("the-art-of-war").unslug(), Stringable)
    assert_type(chained.unslug("_", style="apa"), Stringable)
    assert_type(chained.value(), str)

    assert_type(get_stub("model"), str)
    assert_type(get_project_stub("AGENTS.md"), str)


def test_v054_unslug_typing_runtime_smoke() -> None:
    assert Str.unslug("the-art-of-war", style="apa") == "The Art of War"
    assert Str.of("Hello World").slug().unslug().value() == "Hello World"
    assert len(get_project_stub("AGENTS.md").strip()) > 0
