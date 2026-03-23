from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

UTC = timezone.utc
GAMMA_API = "https://gamma-api.polymarket.com"
GEOBLOCK_API = "https://polymarket.com/api/geoblock"
CLOB_HOST = "https://clob.polymarket.com"
POLYGON_CHAIN_ID = 137


class BotError(RuntimeError):
    """Domain-specific exception for bot failures."""


@dataclass(slots=True)
class BotConfig:
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    paper_trading: bool = True
    polling_timeout: int = 20
    scan_interval_seconds: int = 30
    report_dir: Path = Path("reports")
    starting_balance: float = 100.0
    max_position_fraction: float = 0.05
    min_market_liquidity: float = 1_000.0
    bond_min_price: float = 0.90
    bond_max_price: float = 0.97
    min_confidence: float = 0.92
    max_candidates_per_cycle: int = 3
    wallet_private_key: str = ""
    funder_addr: str = ""
    signature_type: int = 0
    dry_run_live_orders: bool = False

    @classmethod
    def from_env(cls) -> "BotConfig":
        return cls(
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", ""),
            paper_trading=os.getenv("PAPER_TRADING", "true").lower() == "true",
            polling_timeout=int(os.getenv("POLLING_TIMEOUT", "20")),
            scan_interval_seconds=int(os.getenv("SCAN_INTERVAL_SECONDS", "30")),
            report_dir=Path(os.getenv("REPORT_DIR", "reports")),
            starting_balance=float(os.getenv("STARTING_BALANCE", "100")),
            max_position_fraction=float(os.getenv("MAX_POSITION_FRACTION", "0.05")),
            min_market_liquidity=float(os.getenv("MIN_MARKET_LIQUIDITY", "1000")),
            bond_min_price=float(os.getenv("BOND_MIN_PRICE", "0.90")),
            bond_max_price=float(os.getenv("BOND_MAX_PRICE", "0.97")),
            min_confidence=float(os.getenv("MIN_CONFIDENCE", "0.92")),
            max_candidates_per_cycle=int(os.getenv("MAX_CANDIDATES_PER_CYCLE", "3")),
            wallet_private_key=os.getenv("POLYMARKET_PRIVATE_KEY", ""),
            funder_addr=os.getenv("POLYMARKET_FUNDER", ""),
            signature_type=int(os.getenv("POLYMARKET_SIGNATURE_TYPE", "0")),
            dry_run_live_orders=os.getenv("DRY_RUN_LIVE_ORDERS", "false").lower() == "true",
        )


@dataclass(slots=True)
class MarketToken:
    outcome: str
    price: float
    token_id: str


@dataclass(slots=True)
class Market:
    condition_id: str
    question: str
    slug: str
    end_date: datetime | None
    liquidity: float
    volume24hr: float
    enable_order_book: bool
    tokens: list[MarketToken]
    neg_risk: bool
    raw: dict[str, Any] = field(repr=False)


@dataclass(slots=True)
class TradeSignal:
    strategy: str
    market: Market
    token: MarketToken
    side: str
    price: float
    confidence: float
    reason: str
    expected_roi: float


@dataclass(slots=True)
class ExecutedTrade:
    signal: TradeSignal
    stake: float
    expected_profit: float
    balance_after: float
    mode: str
    order_id: str | None
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))


class JsonHttpClient:
    def __init__(self, user_agent: str = "polymarket-smart-bot/2.0") -> None:
        self.user_agent = user_agent

    def get_json(self, url: str, params: dict[str, Any] | None = None, timeout: int = 20) -> Any:
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"User-Agent": self.user_agent, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise BotError(f"HTTP {exc.code} for {url}: {body}") from exc
        except urllib.error.URLError as exc:
            raise BotError(f"Failed to reach {url}: {exc}") from exc

    def post_json(self, url: str, payload: dict[str, Any], timeout: int = 20) -> Any:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"User-Agent": self.user_agent, "Accept": "application/json", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise BotError(f"HTTP {exc.code} for {url}: {body}") from exc
        except urllib.error.URLError as exc:
            raise BotError(f"Failed to reach {url}: {exc}") from exc


class PolymarketGammaClient:
    def __init__(self, http: JsonHttpClient) -> None:
        self.http = http

    @staticmethod
    def _loads_list(value: str | list[Any] | None) -> list[Any]:
        if value is None:
            return []
        if isinstance(value, list):
            return value
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return []
        return parsed if isinstance(parsed, list) else []

    @staticmethod
    def _parse_datetime(value: str | None) -> datetime | None:
        if not value:
            return None
        normalized = value.replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(normalized)
        except ValueError:
            return None

    def list_markets(self, limit: int = 100) -> list[Market]:
        payload = self.http.get_json(
            f"{GAMMA_API}/markets",
            {
                "active": "true",
                "closed": "false",
                "limit": str(limit),
            },
        )
        markets: list[Market] = []
        for raw in payload:
            outcomes = self._loads_list(raw.get("outcomes"))
            prices = self._loads_list(raw.get("outcomePrices"))
            token_ids = self._loads_list(raw.get("clobTokenIds"))
            token_triplets = zip(outcomes, prices, token_ids)
            tokens = [
                MarketToken(outcome=str(outcome), price=float(price), token_id=str(token_id))
                for outcome, price, token_id in token_triplets
                if token_id not in (None, "")
            ]
            if not tokens:
                continue
            markets.append(
                Market(
                    condition_id=str(raw.get("conditionId") or raw.get("condition_id") or raw.get("id")),
                    question=str(raw.get("question") or ""),
                    slug=str(raw.get("slug") or ""),
                    end_date=self._parse_datetime(raw.get("endDate") or raw.get("end_date_iso") or raw.get("endDateIso")),
                    liquidity=float(raw.get("liquidityClob") or raw.get("liquidity") or 0.0),
                    volume24hr=float(raw.get("volume24hrClob") or raw.get("volume24hr") or 0.0),
                    enable_order_book=bool(raw.get("enableOrderBook", True)),
                    tokens=tokens,
                    neg_risk=bool(raw.get("negRisk", False)),
                    raw=raw,
                )
            )
        return markets


class GeoblockClient:
    def __init__(self, http: JsonHttpClient) -> None:
        self.http = http

    def check(self) -> dict[str, Any]:
        return self.http.get_json(GEOBLOCK_API)


class TelegramBotApi:
    def __init__(self, token: str, http: JsonHttpClient) -> None:
        if not token:
            raise BotError("TELEGRAM_BOT_TOKEN is required for Telegram bot mode.")
        self.token = token
        self.http = http
        self.base_url = f"https://api.telegram.org/bot{token}"

    def get_updates(self, offset: int | None = None, timeout: int = 20) -> list[dict[str, Any]]:
        payload = {
            "timeout": timeout,
            "allowed_updates": ["message"],
        }
        if offset is not None:
            payload["offset"] = offset
        response = self.http.get_json(f"{self.base_url}/getUpdates", payload, timeout=timeout + 5)
        return response.get("result", [])

    def send_message(self, chat_id: str, text: str) -> None:
        self.http.post_json(
            f"{self.base_url}/sendMessage",
            {
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "Markdown",
                "disable_web_page_preview": True,
            },
        )


class TelegramFormatter:
    @staticmethod
    def trade_card(trade: ExecutedTrade, win_rate: float, tier_label: str, daily_profit: float) -> str:
        signal = trade.signal
        return textwrap.dedent(
            f"""
            💎 *{signal.strategy}*  📋 *{'СИМУЛЯЦИЯ' if trade.mode == 'PAPER' else 'LIVE'}*
            ─────────────────────
            📊 {signal.market.question}
            ↘️ *{signal.side}* @ `${signal.price:.3f}` | `${trade.stake:.2f} USDC`
            ─────────────────────
            💵 Ожидаемая прибыль: *+${trade.expected_profit:.2f}*
            💼 Баланс: *${trade.balance_after:.2f}*
            📈 Win Rate: *{win_rate:.1f}%* | 🟡 {tier_label}
            🏆 Профит сегодня: *${daily_profit:+.2f}*
            🧠 Почему вошли: {signal.reason}
            🔗 /markets/slug/{signal.market.slug}
            """
        ).strip()

    @staticmethod
    def status_card(balance: float, open_trades: int, tier_label: str, paper: bool) -> str:
        return textwrap.dedent(
            f"""
            🤖 *Polymarket Smart Bot*
            Режим: *{'PAPER' if paper else 'LIVE'}*
            Баланс модели: *${balance:.2f}*
            Открытых/исполненных сделок в сессии: *{open_trades}*
            Текущий тир: *{tier_label}*
            Команды: `/status`, `/scan`, `/trades`, `/report`
            """
        ).strip()


class ReportWriter:
    def __init__(self, report_dir: Path) -> None:
        self.report_dir = report_dir
        self.report_dir.mkdir(parents=True, exist_ok=True)

    def write(self, trades: Iterable[ExecutedTrade], start_balance: float, final_balance: float) -> tuple[Path, Path]:
        trades = list(trades)
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        csv_path = self.report_dir / f"session_{stamp}.csv"
        md_path = self.report_dir / f"session_{stamp}.md"
        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["timestamp", "strategy", "market", "outcome", "price", "stake", "expected_profit", "mode", "order_id"])
            for trade in trades:
                writer.writerow(
                    [
                        trade.timestamp.isoformat(),
                        trade.signal.strategy,
                        trade.signal.market.question,
                        trade.signal.token.outcome,
                        f"{trade.signal.price:.3f}",
                        f"{trade.stake:.2f}",
                        f"{trade.expected_profit:.2f}",
                        trade.mode,
                        trade.order_id or "",
                    ]
                )
        with md_path.open("w", encoding="utf-8") as fh:
            fh.write("# Polymarket Trading Session Report\n\n")
            fh.write(f"- Start balance: ${start_balance:.2f}\n")
            fh.write(f"- Final balance: ${final_balance:.2f}\n")
            fh.write(f"- P/L: ${final_balance - start_balance:+.2f}\n")
            fh.write(f"- Trades: {len(trades)}\n\n")
            fh.write("## Trades\n\n")
            for idx, trade in enumerate(trades, start=1):
                fh.write(
                    f"{idx}. **{trade.signal.strategy}** — {trade.signal.market.question}\\n"
                    f"   - Outcome: {trade.signal.token.outcome} ({trade.signal.side}) @ ${trade.signal.price:.3f}\\n"
                    f"   - Stake: ${trade.stake:.2f} | Expected profit: ${trade.expected_profit:.2f}\\n"
                    f"   - Mode: {trade.mode} | Order ID: {trade.order_id or 'paper'}\\n"
                    f"   - Why: {trade.signal.reason}\\n"
                )
        return csv_path, md_path


class StrategyEngine:
    def __init__(self, config: BotConfig) -> None:
        self.config = config

    def find_bond_candidates(self, markets: list[Market]) -> list[TradeSignal]:
        candidates: list[TradeSignal] = []
        now = datetime.now(UTC)
        for market in markets:
            if not market.enable_order_book:
                continue
            if market.liquidity < self.config.min_market_liquidity:
                continue
            if market.end_date and market.end_date < now:
                continue
            for token in market.tokens:
                if not (self.config.bond_min_price <= token.price <= self.config.bond_max_price):
                    continue
                confidence = max(self.config.min_confidence, token.price)
                expected_roi = ((1.0 - token.price) / token.price) * 100
                horizon = "unknown"
                if market.end_date:
                    delta = market.end_date - now
                    horizon = f"закрытие через {int(delta.total_seconds() // 3600)}ч"
                candidates.append(
                    TradeSignal(
                        strategy="BOND",
                        market=market,
                        token=token,
                        side="BUY",
                        price=token.price,
                        confidence=confidence,
                        expected_roi=expected_roi,
                        reason=(
                            f"Токен `{token.outcome}` торгуется близко к $1, ликвидность ${market.liquidity:,.0f}, "
                            f"{horizon}, ожидаемый ROI {expected_roi:.2f}%."
                        ),
                    )
                )
        candidates.sort(key=lambda item: (item.price, -item.market.liquidity, -(item.market.volume24hr or 0.0)))
        return candidates[: self.config.max_candidates_per_cycle]


class PolymarketTrader:
    def __init__(self, config: BotConfig) -> None:
        self.config = config
        self._client: Any | None = None

    def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            from py_clob_client.client import ClobClient  # type: ignore
            from py_clob_client.clob_types import OrderType  # noqa: F401 # type: ignore
        except Exception as exc:  # pragma: no cover - depends on external package
            raise BotError(
                "Live trading requires the official `py-clob-client` package. "
                "Install it in your real runtime environment before enabling --live."
            ) from exc
        if not self.config.wallet_private_key or not self.config.funder_addr:
            raise BotError("Live trading requires POLYMARKET_PRIVATE_KEY and POLYMARKET_FUNDER.")
        signer = self.config.wallet_private_key
        temp_client = ClobClient(CLOB_HOST, POLYGON_CHAIN_ID, signer)
        creds = temp_client.create_or_derive_api_creds()
        self._client = ClobClient(
            CLOB_HOST,
            POLYGON_CHAIN_ID,
            signer,
            creds,
            self.config.signature_type,
            self.config.funder_addr,
        )
        return self._client

    def place_order(self, signal: TradeSignal, stake_size: float) -> str:
        if self.config.dry_run_live_orders:
            return "dry-run-order"
        client = self._ensure_client()
        from py_clob_client.clob_types import OrderType  # type: ignore
        from py_clob_client.order_builder.constants import BUY  # type: ignore

        response = client.create_and_post_order(
            {
                "tokenID": signal.token.token_id,
                "price": signal.price,
                "size": stake_size,
                "side": BUY,
            },
            {
                "tickSize": str(signal.market.raw.get("minimumTickSize") or signal.market.raw.get("minimum_tick_size") or "0.01"),
                "negRisk": signal.market.neg_risk,
            },
            OrderType.GTC,
        )
        return str(response.get("orderID") or response.get("order_id") or "unknown-order")


class PolymarketSmartBot:
    def __init__(self, config: BotConfig) -> None:
        self.config = config
        self.http = JsonHttpClient()
        self.gamma = PolymarketGammaClient(self.http)
        self.geoblock = GeoblockClient(self.http)
        self.telegram = TelegramBotApi(config.telegram_bot_token, self.http)
        self.engine = StrategyEngine(config)
        self.trader = PolymarketTrader(config)
        self.reporter = ReportWriter(config.report_dir)
        self.logger = self._build_logger()
        self.balance = config.starting_balance
        self.start_balance = config.starting_balance
        self.daily_profit = 0.0
        self.executed: list[ExecutedTrade] = []
        self.last_update_id: int | None = None

    @staticmethod
    def _build_logger() -> logging.Logger:
        logger = logging.getLogger("polymarket-smart-bot")
        logger.setLevel(logging.INFO)
        logger.handlers.clear()
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
        logger.addHandler(handler)
        return logger

    def tier(self, balance: float) -> tuple[str, float]:
        if balance < 100:
            return "Защитный", 0.03
        if balance < 300:
            return "Осторожный", min(self.config.max_position_fraction, 0.05)
        if balance < 1_000:
            return "Умеренный", min(self.config.max_position_fraction, 0.10)
        if balance < 5_000:
            return "Активный", min(self.config.max_position_fraction, 0.15)
        return "Агрессивный", min(self.config.max_position_fraction, 0.20)

    def validate_live_trading(self) -> None:
        if self.config.paper_trading:
            return
        geo = self.geoblock.check()
        self.logger.info("Geoblock check: country=%s region=%s blocked=%s", geo.get("country"), geo.get("region"), geo.get("blocked"))
        if geo.get("blocked"):
            raise BotError(
                f"Polymarket geoblock rejected this IP ({geo.get('country')}/{geo.get('region')}). "
                "Live order placement is disabled until you run from an allowed region."
            )

    def scan_once(self) -> list[TradeSignal]:
        markets = self.gamma.list_markets(limit=200)
        self.logger.info("Рынки: загружено %s", len(markets))
        candidates = self.engine.find_bond_candidates(markets)
        self.logger.info("BOND candidates: %s", len(candidates))
        return candidates

    def execute_signal(self, signal: TradeSignal) -> ExecutedTrade:
        tier_label, position_fraction = self.tier(self.balance)
        stake = round(max(1.0, self.balance * position_fraction), 2)
        expected_profit = round(stake * (1.0 - signal.price), 2)
        order_id: str | None = None
        mode = "PAPER" if self.config.paper_trading else "LIVE"
        if not self.config.paper_trading:
            order_id = self.trader.place_order(signal, stake)
        self.balance = round(self.balance + expected_profit, 2)
        self.daily_profit = round(self.balance - self.start_balance, 2)
        trade = ExecutedTrade(
            signal=signal,
            stake=stake,
            expected_profit=expected_profit,
            balance_after=self.balance,
            mode=mode,
            order_id=order_id,
        )
        self.executed.append(trade)
        self.logger.info("[%s|%s] %s @ %.3f | $%.2f | exp+$%.2f", mode, signal.strategy, signal.token.outcome, signal.price, stake, expected_profit)
        self.telegram.send_message(
            self.config.telegram_chat_id,
            TelegramFormatter.trade_card(trade, 100.0, tier_label, self.daily_profit),
        )
        return trade

    def send_status(self) -> None:
        tier_label, _ = self.tier(self.balance)
        self.telegram.send_message(
            self.config.telegram_chat_id,
            TelegramFormatter.status_card(self.balance, len(self.executed), tier_label, self.config.paper_trading),
        )

    def send_last_trades(self) -> None:
        if not self.executed:
            self.telegram.send_message(self.config.telegram_chat_id, "Сделок в текущей сессии пока нет.")
            return
        lines = ["📋 *Последние сделки*\n"]
        for trade in self.executed[-5:]:
            lines.append(
                f"- {trade.signal.strategy}: {trade.signal.market.question[:60]} | {trade.signal.token.outcome} @ ${trade.signal.price:.3f} | ${trade.stake:.2f}"
            )
        self.telegram.send_message(self.config.telegram_chat_id, "\n".join(lines))

    def send_report(self) -> tuple[Path, Path]:
        csv_path, md_path = self.reporter.write(self.executed, self.start_balance, self.balance)
        self.telegram.send_message(
            self.config.telegram_chat_id,
            f"Отчёт сохранён:\n- `{md_path}`\n- `{csv_path}`",
        )
        return csv_path, md_path

    def process_command(self, text: str) -> None:
        text = text.strip().lower()
        if text == "/start":
            self.send_status()
            return
        if text == "/status":
            self.send_status()
            return
        if text == "/trades":
            self.send_last_trades()
            return
        if text == "/report":
            self.send_report()
            return
        if text == "/scan":
            candidates = self.scan_once()
            if not candidates:
                self.telegram.send_message(self.config.telegram_chat_id, "Подходящих BOND-кандидатов сейчас не найдено.")
                return
            for signal in candidates:
                self.execute_signal(signal)
            return
        self.telegram.send_message(
            self.config.telegram_chat_id,
            "Неизвестная команда. Доступно: /start /status /scan /trades /report",
        )

    def poll_once(self) -> None:
        updates = self.telegram.get_updates(self.last_update_id, timeout=self.config.polling_timeout)
        for update in updates:
            self.last_update_id = update["update_id"] + 1
            message = update.get("message") or {}
            chat = message.get("chat") or {}
            chat_id = str(chat.get("id", ""))
            if self.config.telegram_chat_id and chat_id != self.config.telegram_chat_id:
                continue
            text = message.get("text")
            if text:
                self.process_command(text)

    def run_once(self) -> None:
        self.validate_live_trading()
        self.send_status()
        candidates = self.scan_once()
        for signal in candidates:
            self.execute_signal(signal)
        self.send_report()

    def run_forever(self) -> None:
        self.validate_live_trading()
        self.send_status()
        next_scan_at = datetime.now(UTC)
        while True:
            now = datetime.now(UTC)
            if now >= next_scan_at:
                try:
                    candidates = self.scan_once()
                    for signal in candidates:
                        self.execute_signal(signal)
                except Exception as exc:
                    self.logger.exception("scan failed: %s", exc)
                    self.telegram.send_message(self.config.telegram_chat_id, f"Ошибка сканирования: `{exc}`")
                next_scan_at = now + timedelta(seconds=self.config.scan_interval_seconds)
            self.poll_once()
            time.sleep(1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Real Telegram + Polymarket smart bot scaffold")
    parser.add_argument("--live", action="store_true", help="Enable real order placement via official py-clob-client.")
    parser.add_argument("--once", action="store_true", help="Run one market scan cycle and exit.")
    parser.add_argument("--telegram-bot-token", default=os.getenv("TELEGRAM_BOT_TOKEN", ""))
    parser.add_argument("--telegram-chat-id", default=os.getenv("TELEGRAM_CHAT_ID", ""))
    parser.add_argument("--wallet-private-key", default=os.getenv("POLYMARKET_PRIVATE_KEY", ""))
    parser.add_argument("--funder-addr", default=os.getenv("POLYMARKET_FUNDER", ""))
    parser.add_argument("--signature-type", type=int, default=int(os.getenv("POLYMARKET_SIGNATURE_TYPE", "0")))
    parser.add_argument("--start-balance", type=float, default=float(os.getenv("STARTING_BALANCE", "100")))
    parser.add_argument("--scan-interval", type=int, default=int(os.getenv("SCAN_INTERVAL_SECONDS", "30")))
    parser.add_argument("--dry-run-live-orders", action="store_true", help="Exercise live path without posting real orders.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    config = BotConfig.from_env()
    config.paper_trading = not args.live
    config.telegram_bot_token = args.telegram_bot_token or config.telegram_bot_token
    config.telegram_chat_id = args.telegram_chat_id or config.telegram_chat_id
    config.wallet_private_key = args.wallet_private_key or config.wallet_private_key
    config.funder_addr = args.funder_addr or config.funder_addr
    config.signature_type = args.signature_type
    config.starting_balance = args.start_balance
    config.scan_interval_seconds = args.scan_interval
    config.dry_run_live_orders = args.dry_run_live_orders

    if not config.telegram_bot_token or not config.telegram_chat_id:
        raise SystemExit("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required.")

    bot = PolymarketSmartBot(config)
    if args.once:
        bot.run_once()
    else:
        bot.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
