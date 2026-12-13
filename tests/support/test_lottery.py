from __future__ import annotations

import asyncio
from typing import Any

import pytest

from swiftpy import Lottery, LotteryFake


def test_lottery_odds_and_properties() -> None:
    fractional = Lottery(0.25)
    assert fractional.chances == 0.25
    assert fractional.out_of is None
    assert repr(fractional) == "Lottery(chances=0.25)"

    ratio = Lottery.odds(1, 10)
    assert ratio.chances == 1
    assert ratio.out_of == 10
    assert repr(ratio) == "Lottery(chances=1, out_of=10)"

    float_ratio = Lottery.odds(0.5, 2)
    assert float_ratio.chances == 0.5
    assert float_ratio.out_of == 2


def test_lottery_validation_errors() -> None:
    bad_float: Any = "nope"
    bad_seq: Any = "true"
    bad_chances: Any = True

    with pytest.raises(TypeError, match="int or float"):
        Lottery(bad_chances)

    with pytest.raises(ValueError, match="finite"):
        Lottery(float("nan"))

    with pytest.raises(ValueError, match="non-negative"):
        Lottery(-0.1)

    with pytest.raises(ValueError, match="between 0.0 and 1.0"):
        Lottery(1.5)

    with pytest.raises(TypeError, match="int or None"):
        Lottery.odds(1, True)

    with pytest.raises(ValueError, match=">= 1"):
        Lottery.odds(1, 0)

    with pytest.raises(TypeError, match="winner"):
        Lottery.odds(1, 2).winner(bad_float)

    with pytest.raises(TypeError, match="loser"):
        Lottery.odds(1, 2).loser(bad_float)

    with pytest.raises(TypeError, match="times"):
        Lottery.odds(1, 2).choose(True)

    with pytest.raises(ValueError, match=">= 0"):
        Lottery.odds(1, 2).choose(-1)

    with pytest.raises(TypeError, match="callable"):
        Lottery.force_result_with(bad_float)

    with pytest.raises(TypeError, match="Sequence"):
        Lottery.fix(bad_seq)

    with pytest.raises(TypeError, match="when_missing"):
        Lottery.fix([True], when_missing=bad_float)


def test_lottery_deterministic_endpoints_and_callbacks() -> None:
    win_lottery = Lottery(1.0).winner(lambda: "won").loser(lambda: "lost")
    lose_lottery = Lottery(0.0).winner(lambda: "won").loser(lambda: "lost")

    assert win_lottery.choose() == "won"
    assert win_lottery() == "won"
    assert lose_lottery.choose() == "lost"
    assert lose_lottery() == "lost"

    assert Lottery.odds(10, 10).choose(3) == [True, True, True]
    assert Lottery.odds(15, 10).choose() is True
    assert Lottery.odds(0, 10).choose(3) == [False, False, False]
    assert Lottery.odds(1, 2).choose(0) == []


def test_lottery_choose_multi_draw_shape_and_types() -> None:
    draws = Lottery.odds(1, 2)(10)
    assert isinstance(draws, list)
    assert len(draws) == 10
    assert all(isinstance(item, bool) for item in draws)


def test_lottery_test_controls_nesting_and_sequence() -> None:
    lottery = Lottery.odds(1, 100).winner(lambda: "W").loser(lambda: "L")

    with Lottery.always_win() as win_fake:
        assert isinstance(win_fake, LotteryFake)
        assert lottery.choose() == "W"
        with Lottery.always_lose():
            assert lottery.choose() == "L"
        assert lottery.choose() == "W"

    with Lottery.fix([True, False], when_missing=lambda _c, _o: True):
        assert lottery.choose(4) == ["W", "L", "W", "W"]

    with Lottery.force_result_with(lambda chances, out_of: chances == 1 and out_of == 100):
        assert lottery.choose() == "W"
        assert Lottery.odds(1, 50).choose() is False

    fake = Lottery.always_win()
    assert lottery.choose() == "W"
    Lottery.determine_results_normally()
    fake.restore()


async def test_lottery_fake_context_isolation_across_concurrent_tasks() -> None:
    async def run_winner() -> list[bool]:
        with Lottery.always_win():
            await asyncio.sleep(0)
            return Lottery.odds(1, 1000).choose(10)

    async def run_loser() -> list[bool]:
        with Lottery.always_lose():
            await asyncio.sleep(0)
            return Lottery.odds(999, 1000).choose(10)

    winners, losers = await asyncio.gather(run_winner(), run_loser())
    assert winners == [True] * 10
    assert losers == [False] * 10


def test_lottery_odds_boundary_and_validation_edge_cases() -> None:
    assert Lottery.odds(0, 1).choose() is False
    assert Lottery.odds(1, 1).choose() is True
    assert Lottery.odds(5, 2).choose() is True

    bad_chances_types: list[Any] = [False, None, "1"]
    for bad in bad_chances_types:
        with pytest.raises(TypeError, match="int or float"):
            Lottery.odds(bad, 10)

    for bad_num in (float("-inf"), float("inf"), float("nan")):
        with pytest.raises(ValueError):
            Lottery.odds(bad_num, 10)

    bad_out_of_types: list[Any] = [False, 2.5, "10"]
    for bad in bad_out_of_types:
        with pytest.raises(TypeError, match="int or None"):
            Lottery.odds(1, bad)

    with pytest.raises(ValueError, match=">= 1"):
        Lottery.odds(1, -3)


def test_lottery_choose_counts_large_and_invalid() -> None:
    scalar = Lottery.odds(1, 1).choose()
    single_list = Lottery.odds(1, 1).choose(1)
    assert scalar is True
    assert single_list == [True]
    assert not isinstance(scalar, list)
    assert isinstance(single_list, list)

    large_draws = Lottery.odds(1, 1).choose(5000)
    assert len(large_draws) == 5000
    assert all(x is True for x in large_draws)

    invalid_counts: list[Any] = [False, 1.5, "3"]
    for bad in invalid_counts:
        with pytest.raises(TypeError, match="times"):
            Lottery.odds(1, 1).choose(bad)

    with pytest.raises(ValueError, match=">= 0"):
        Lottery.odds(1, 1).choose(-2)


def test_lottery_fix_empty_and_exhausted_sequences() -> None:
    with Lottery.fix([]):
        assert Lottery(1.0).choose() is True
        assert Lottery(0.0).choose() is False

    with Lottery.fix([], when_missing=lambda _c, _o: False):
        assert Lottery(1.0).choose(2) == [False, False]

    with Lottery.fix([False]):
        assert Lottery(1.0).choose(3) == [False, True, True]

    with Lottery.fix([True], when_missing=lambda _c, _o: False):
        assert Lottery(1.0).choose(3) == [True, False, False]


def test_lottery_fake_restores_on_exception_and_deep_nesting() -> None:
    with pytest.raises(RuntimeError, match="boom"), Lottery.always_win():
        assert Lottery(0.0).choose() is True
        raise RuntimeError("boom")
    assert Lottery(0.0).choose() is False

    with Lottery.always_lose():
        assert Lottery(1.0).choose() is False
        with (
            pytest.raises(ValueError, match="inner"),
            Lottery.always_win(),
            Lottery.force_result_with(lambda _c, out_of: out_of == 5),
        ):
            assert Lottery.odds(1, 5).choose() is True
            assert Lottery.odds(1, 10).choose() is False
            raise ValueError("inner")
        assert Lottery(1.0).choose() is False
    assert Lottery(1.0).choose() is True


def test_lottery_callback_exceptions_propagate() -> None:
    def broken_winner() -> str:
        raise RuntimeError("winner failed")

    def broken_loser() -> str:
        raise ValueError("loser failed")

    def broken_factory(_c: float, _o: int | None) -> bool:
        raise KeyError("factory failed")

    with pytest.raises(RuntimeError, match="winner failed"):
        Lottery(1.0).winner(broken_winner).choose()

    with pytest.raises(ValueError, match="loser failed"):
        Lottery(0.0).loser(broken_loser).choose()

    with (
        pytest.raises(KeyError, match="factory failed"),
        Lottery.force_result_with(broken_factory),
    ):
        Lottery(0.5).choose()


def test_lottery_odds_preserves_subclass_type() -> None:
    class _CustomLottery(Lottery):
        pass

    sub = _CustomLottery.odds(1, 2)
    assert isinstance(sub, _CustomLottery)
    assert sub.chances == 1
    assert sub.out_of == 2
