from pathlib import Path

from polymarket_smart_bot import (
    BotConfig,
    ExecutedTrade,
    Market,
    MarketToken,
    PolymarketGammaClient,
    StrategyEngine,
    TelegramFormatter,
    TradeSignal,
    ReportWriter,
)


class DummyHttp:
    def __init__(self, payload):
        self.payload = payload

    def get_json(self, url, params=None, timeout=20):
        return self.payload


def sample_market(price=0.961, liquidity=5000):
    return Market(
        condition_id="cond-1",
        question="Jacob Elordi announced as next James Bond?",
        slug="jacob-elordi-bond",
        end_date=None,
        liquidity=liquidity,
        volume24hr=1200,
        enable_order_book=True,
        neg_risk=False,
        tokens=[
            MarketToken("YES", 0.039, "token-yes"),
            MarketToken("NO", price, "token-no"),
        ],
        raw={"minimum_tick_size": "0.01"},
    )


def test_gamma_parser_handles_string_arrays():
    payload = [
        {
            "conditionId": "abc",
            "question": "Will BTC be up?",
            "slug": "btc-up",
            "outcomes": '["Yes", "No"]',
            "outcomePrices": '["0.41", "0.59"]',
            "clobTokenIds": '["1", "2"]',
            "liquidity": "1000",
            "volume24hr": 50,
            "enableOrderBook": True,
            "negRisk": False,
        }
    ]
    client = PolymarketGammaClient(DummyHttp(payload))
    markets = client.list_markets(limit=10)
    assert len(markets) == 1
    assert markets[0].tokens[1].token_id == "2"
    assert markets[0].tokens[0].price == 0.41


def test_strategy_finds_bond_candidate():
    engine = StrategyEngine(BotConfig())
    candidates = engine.find_bond_candidates([sample_market()])
    assert len(candidates) == 1
    assert candidates[0].token.outcome == "NO"
    assert candidates[0].strategy == "BOND"


def test_telegram_card_contains_reason_and_mode():
    market = sample_market()
    signal = TradeSignal(
        strategy="BOND",
        market=market,
        token=market.tokens[1],
        side="BUY",
        price=0.961,
        confidence=0.961,
        reason="Контракт почти у погашения.",
        expected_roi=4.05,
    )
    trade = ExecutedTrade(signal=signal, stake=1.46, expected_profit=0.06, balance_after=108.53, mode="PAPER", order_id=None)
    card = TelegramFormatter.trade_card(trade, 100.0, "Осторожный", 8.53)
    assert "СИМУЛЯЦИЯ" in card
    assert "Почему вошли" in card
    assert "Jacob Elordi" in card


def test_report_writer_creates_files(tmp_path: Path):
    market = sample_market()
    signal = TradeSignal(
        strategy="BOND",
        market=market,
        token=market.tokens[1],
        side="BUY",
        price=0.961,
        confidence=0.961,
        reason="Контракт почти у погашения.",
        expected_roi=4.05,
    )
    trade = ExecutedTrade(signal=signal, stake=1.46, expected_profit=0.06, balance_after=108.53, mode="PAPER", order_id=None)
    writer = ReportWriter(tmp_path)
    csv_path, md_path = writer.write([trade], 100.0, 108.53)
    assert csv_path.exists()
    assert md_path.exists()
    assert "Jacob Elordi" in md_path.read_text(encoding="utf-8")
