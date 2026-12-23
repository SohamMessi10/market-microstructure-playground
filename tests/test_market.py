"""Market orders: engine, script parsing, replay output and the viewer."""

import json

import pytest

from microstructure import MatchingEngine, OrderError, OrderState, Side, Status
from microstructure.cli import EXIT_OK, main
from microstructure.replay import (
    MarketEvent, ScriptError, format_json, format_text, parse_line, parse_script, replay,
)
from microstructure.view import build_view


def book():
    engine = MatchingEngine()
    engine.submit(Side.SELL, 101, 5, "a")   # 1
    engine.submit(Side.SELL, 101, 5, "b")   # 2
    engine.submit(Side.SELL, 102, 5)        # 3
    engine.submit(Side.BUY, 99, 4)          # 4
    return engine


def test_market_buy_takes_best_price_oldest_first_at_resting_prices():
    engine = book()
    result = engine.submit_market(Side.BUY, 12)
    assert result.order_id == 5
    assert result.status is Status.FILLED and result.filled == 12 and result.resting == 0
    assert [(t.price, t.quantity, t.sell_order_id) for t in result.trades] == [(101, 5, 1), (101, 5, 2), (102, 2, 3)]
    assert all(t.aggressor is Side.BUY and t.buy_order_id == 5 for t in result.trades)
    record = engine.order(5)
    assert record.price is None and record.filled == 12 and record.cancelled == 0
    engine.check()


def test_market_sell_partially_filled_then_cancelled():
    engine = book()
    result = engine.submit_market(Side.SELL, 10, "x")
    assert result.status is Status.PARTIALLY_FILLED_CANCELLED
    assert (result.filled, result.resting) == (4, 0)
    record = engine.order(result.order_id)
    assert (record.price, record.filled, record.cancelled, record.resting) == (None, 4, 6, 0)
    assert record.trader == "x" and record.state is OrderState.CANCELLED
    assert engine.book.best_bid() is None  # never rests
    engine.check()


def test_market_order_on_empty_side_is_unfilled_not_an_error():
    engine = MatchingEngine()
    result = engine.submit_market(Side.BUY, 7)
    assert result.status is Status.UNFILLED and result.trades == () and result.filled == 0
    assert engine.order(1).cancelled == 7
    assert len(engine.book) == 0
    engine.check()


def test_market_order_shares_the_id_counter_and_cannot_be_cancelled():
    engine = MatchingEngine()
    assert engine.submit(Side.BUY, 100, 1).order_id == 1
    unfilled = engine.submit_market(Side.BUY, 1)
    assert engine.submit(Side.BUY, 100, 1).order_id == 3
    assert not engine.cancel(unfilled.order_id).ok
    filled = engine.submit_market(Side.SELL, 1)
    assert filled.status is Status.FILLED
    assert "already traded in full" in engine.cancel(filled.order_id).reason


@pytest.mark.parametrize("args", [
    ("buy", 1), (Side.BUY, 0), (Side.BUY, True), (Side.BUY, 1.5), (Side.BUY, 10**10), (Side.BUY, 1, 5),
    (Side.BUY, 1, "x" * 51),
])
def test_market_validates_like_submit(args):
    engine = MatchingEngine()
    with pytest.raises(OrderError):
        engine.submit_market(*args)
    assert engine.submit(Side.BUY, 100, 1).order_id == 1  # nothing was consumed


def line(**fields):
    return json.dumps({"type": "market", **fields})


def test_parse_market_event():
    assert parse_line(line(side="buy", quantity=10), 4) == MarketEvent(4, Side.BUY, 10)
    assert parse_line(line(side="sell", quantity=2, trader="ana", note="hi"), 1) == \
        MarketEvent(1, Side.SELL, 2, "ana", "hi")


@pytest.mark.parametrize("text,message", [
    (line(side="buy", quantity=1, price=100), "unknown field price"),
    (line(side="buy", quantity=1, qty=1), "unknown field qty"),
    (line(side="buy"), "missing quantity"),
    (line(quantity=1), "missing side"),
    (line(side="hold", quantity=1), "side must be"),
    (line(side="buy", quantity=1.5), "quantity must be a whole number"),
    (line(side="buy", quantity=0), "quantity must be between"),
])
def test_bad_market_lines_name_their_line(text, message):
    with pytest.raises(ScriptError) as error:
        parse_script(["", text])
    assert error.value.problems[0].startswith("line 2: ") and message in error.value.problems[0]


SCRIPT = [
    '{"type": "order", "side": "sell", "price": 101, "quantity": 4}',
    line(side="buy", quantity=10, note="sweeps"),
    line(side="buy", quantity=3),
]


def test_replay_runs_market_events():
    engine, steps = replay(parse_script(SCRIPT))
    assert [s.result.status for s in steps] == [Status.RESTING, Status.PARTIALLY_FILLED_CANCELLED, Status.UNFILLED]
    assert steps[1].best_ask is None
    engine.check()


def test_text_output_shows_market_order():
    text = format_text(*replay(parse_script(SCRIPT)))
    assert "market buy 10" in text
    assert "3 orders" in text


def test_json_output_has_no_price_for_market():
    rows = [json.loads(x) for x in format_json(replay(parse_script(SCRIPT))[1]).splitlines()]
    market = rows[1]
    assert market["type"] == "market" and "price" not in market
    assert (market["side"], market["quantity"], market["status"], market["filled"]) == \
        ("buy", 10, "partially_filled_cancelled", 4)
    assert market["trades"] == [{"trade_id": 1, "price": 101, "quantity": 4, "buy_order_id": 2, "sell_order_id": 1}]
    assert rows[2]["status"] == "unfilled" and rows[0]["price"] == 101


def test_view_handles_market_orders():
    data = build_view(parse_script(SCRIPT))
    step = data["steps"][1]
    assert step["headline"] == "Market buy 10" and "price" not in step and step["kind"] == "order"
    assert len(step["trades"]) == 1
    assert data["steps"][2]["trades"] == []


def test_cli_replay_and_view(tmp_path, capsys):
    path = tmp_path / "m.jsonl"
    path.write_text("\n".join(SCRIPT) + "\n")
    assert main(["replay", str(path)]) == EXIT_OK
    assert "market buy 10" in capsys.readouterr().out
    assert main(["replay", str(path), "--format", "json"]) == EXIT_OK
    capsys.readouterr()
    assert main(["view", str(path), "-o", str(tmp_path / "m.html")]) == EXIT_OK
