"""
CSPRNG-backed probabilistic ``Lottery`` utility with ``ContextVar``-isolated test controls.
"""

from __future__ import annotations

import math
import secrets
from collections.abc import Callable, Sequence
from contextvars import ContextVar, Token
from types import TracebackType
from typing import Any, Self, overload

type LotteryResultFactory = Callable[[float, int | None], bool]

_result_factory_var: ContextVar[LotteryResultFactory | None] = ContextVar(
    "swiftpy_lottery_result_factory",
    default=None,
)


def _validate_odds(
    chances: float,
    out_of: int | None,
) -> tuple[int | float, int | None]:
    if isinstance(chances, bool) or not isinstance(chances, (int, float)):
        raise TypeError(
            f"Lottery chances must be an int or float, got {type(chances).__name__}."
        )
    if isinstance(chances, float) and not math.isfinite(chances):
        raise ValueError(f"Lottery chances must be finite, got {chances!r}.")
    if chances < 0:
        raise ValueError(f"Lottery chances must be non-negative, got {chances!r}.")

    if out_of is None:
        if float(chances) > 1.0:
            raise ValueError(
                f"Lottery probability must be between 0.0 and 1.0 when out_of is omitted, got {chances!r}."
            )
        return float(chances), None

    if isinstance(out_of, bool) or not isinstance(out_of, int):
        raise TypeError(
            f"Lottery out_of must be an int or None, got {type(out_of).__name__}."
        )
    if out_of < 1:
        raise ValueError(f"Lottery out_of must be >= 1, got {out_of}.")
    return chances, out_of


def _draw_random(chances: float, out_of: int | None) -> bool:
    if out_of is None:
        prob = float(chances)
        if prob <= 0.0:
            return False
        if prob >= 1.0:
            return True
        return (secrets.randbits(53) / (1 << 53)) < prob

    if chances <= 0:
        return False
    if chances >= out_of:
        return True
    if isinstance(chances, int):
        return secrets.randbelow(out_of) < chances
    return ((secrets.randbits(53) / (1 << 53)) * out_of) < float(chances)


class LotteryFake:
    """
    Context-isolated handle for deterministic ``Lottery`` outcomes in tests.

    Activates immediately upon creation and restores the previous result factory
    when exited via ``with`` or when ``restore()`` is called.
    """

    __slots__ = ("_restored", "_token")

    def __init__(self, factory: LotteryResultFactory) -> None:
        self._token: Token[LotteryResultFactory | None] = _result_factory_var.set(
            factory
        )
        self._restored: bool = False

    def restore(self) -> None:
        """Restore the previous ``Lottery`` result factory in the current context."""
        if self._restored:
            return
        self._restored = True
        try:
            _result_factory_var.reset(self._token)
        except ValueError:
            _result_factory_var.set(None)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.restore()


class Lottery:
    """
    Probabilistic sampling helper using Python's CSPRNG (``secrets``).

    Supports fractional odds (``Lottery.odds(1, 1000)``), float probabilities
    (``Lottery.odds(0.25)``), winner/loser callbacks, repeated draws, and
    ``ContextVar``-isolated deterministic testing controls.
    """

    __slots__ = ("_chances", "_loser", "_out_of", "_winner")

    def __init__(
        self,
        chances: float,
        out_of: int | None = None,
        *,
        winner: Callable[[], Any] | None = None,
        loser: Callable[[], Any] | None = None,
    ) -> None:
        valid_chances, valid_out_of = _validate_odds(chances, out_of)
        if winner is not None and not callable(winner):
            raise TypeError(
                f"Lottery winner callback must be callable, got {type(winner).__name__}."
            )
        if loser is not None and not callable(loser):
            raise TypeError(
                f"Lottery loser callback must be callable, got {type(loser).__name__}."
            )
        self._chances: int | float = valid_chances
        self._out_of: int | None = valid_out_of
        self._winner: Callable[[], Any] | None = winner
        self._loser: Callable[[], Any] | None = loser

    @classmethod
    def odds(cls, chances: float, out_of: int | None = None) -> Self:
        """Create a ``Lottery`` with the specified ``chances`` (out of ``out_of`` or probability in ``[0, 1]``)."""
        return cls(chances, out_of)

    @property
    def chances(self) -> int | float:
        """Configured numerator or probability value."""
        return self._chances

    @property
    def out_of(self) -> int | None:
        """Configured denominator, or ``None`` for direct probabilities."""
        return self._out_of

    def winner(self, callback: Callable[[], Any]) -> Self:
        """Register the callback invoked when the lottery wins."""
        if not callable(callback):
            raise TypeError(
                f"Lottery winner callback must be callable, got {type(callback).__name__}."
            )
        self._winner = callback
        return self

    def loser(self, callback: Callable[[], Any]) -> Self:
        """Register the callback invoked when the lottery loses."""
        if not callable(callback):
            raise TypeError(
                f"Lottery loser callback must be callable, got {type(callback).__name__}."
            )
        self._loser = callback
        return self

    def _wins(self) -> bool:
        factory = _result_factory_var.get()
        if factory is not None:
            return factory(self._chances, self._out_of)
        return _draw_random(self._chances, self._out_of)

    def _run_once(self) -> Any:
        if self._wins():
            return self._winner() if self._winner is not None else True
        return self._loser() if self._loser is not None else False

    @overload
    def choose(self, times: None = None) -> Any: ...

    @overload
    def choose(self, times: int) -> list[Any]: ...

    def choose(self, times: int | None = None) -> Any:
        """Run the lottery once (or ``times`` times, returning a list of results)."""
        if times is None:
            return self._run_once()
        if isinstance(times, bool) or not isinstance(times, int):
            raise TypeError(
                f"Lottery choose() times must be an int or None, got {type(times).__name__}."
            )
        if times < 0:
            raise ValueError(f"Lottery choose() times must be >= 0, got {times}.")
        return [self._run_once() for _ in range(times)]

    @overload
    def __call__(self, times: None = None) -> Any: ...

    @overload
    def __call__(self, times: int) -> list[Any]: ...

    def __call__(self, times: int | None = None) -> Any:
        """Invoke ``choose(times)`` directly."""
        return self.choose(times)

    @classmethod
    def force_result_with(cls, factory: LotteryResultFactory) -> LotteryFake:
        """Override lottery outcomes in the current task context using ``factory(chances, out_of) -> bool``."""
        if not callable(factory):
            raise TypeError(
                f"Lottery force_result_with() factory must be callable, got {type(factory).__name__}."
            )
        return LotteryFake(factory)

    @classmethod
    def always_win(cls) -> LotteryFake:
        """Force all ``Lottery`` draws in the current context to win."""
        return cls.force_result_with(lambda _chances, _out_of: True)

    @classmethod
    def always_lose(cls) -> LotteryFake:
        """Force all ``Lottery`` draws in the current context to lose."""
        return cls.force_result_with(lambda _chances, _out_of: False)

    @classmethod
    def fix(
        cls,
        sequence: Sequence[bool],
        *,
        when_missing: LotteryResultFactory | None = None,
    ) -> LotteryFake:
        """Force a deterministic sequence of boolean outcomes in the current context."""
        if isinstance(sequence, (str, bytes, bytearray)) or not isinstance(
            sequence, Sequence
        ):
            raise TypeError(
                f"Lottery fix() sequence must be a Sequence of bools, got {type(sequence).__name__}."
            )
        if when_missing is not None and not callable(when_missing):
            raise TypeError(
                f"Lottery fix() when_missing must be callable or None, got {type(when_missing).__name__}."
            )
        remaining = iter(list(sequence))
        fallback = when_missing if when_missing is not None else _draw_random

        def _next_result(chances: float, out_of: int | None) -> bool:
            nxt = next(remaining, None)
            if nxt is not None:
                return nxt
            return fallback(chances, out_of)

        return cls.force_result_with(_next_result)

    @classmethod
    def determine_results_normally(cls) -> None:
        """Clear any active ``Lottery`` test override in the current context."""
        _result_factory_var.set(None)

    def __repr__(self) -> str:
        if self._out_of is None:
            return f"Lottery(chances={self._chances!r})"
        return f"Lottery(chances={self._chances!r}, out_of={self._out_of!r})"


__all__ = [
    "Lottery",
    "LotteryFake",
    "LotteryResultFactory",
]
