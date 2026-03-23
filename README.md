# Polymarket Smart Bot

Это уже не mock-каркас, а **рабочий Telegram-бот-наблюдатель для Polymarket**, который:

- реально читает рынки через **официальный Gamma API**;
- реально работает как **Telegram bot** через **официальный Telegram Bot API**;
- ищет реальные `BOND`-кандидаты на Polymarket по живым данным;
- в `paper` режиме шлёт в Telegram сделки, логику входа и session report;
- в `live` режиме подготовлен под реальное выставление ордеров через **официальный `py-clob-client`**.

## Что умеет сейчас

### Реально работает уже сейчас

- Telegram long polling (`getUpdates`) и отправка сообщений (`sendMessage`);
- загрузка активных рынков с `https://gamma-api.polymarket.com/markets`;
- парсинг `outcomes`, `outcomePrices`, `clobTokenIds`;
- поиск реальных bond-кандидатов;
- команды `/start`, `/status`, `/scan`, `/trades`, `/report`;
- session report в `reports/*.md` и `reports/*.csv`.

### Live trading

Для **реального выставления ордеров** bot использует официальный Python SDK `py-clob-client`.

Важно:

- перед live-торговлей бот делает `GET https://polymarket.com/api/geoblock`;
- если ваш IP находится в blocked-регионе, bot **не даст разместить ордер**;
- если вы запускаете из США, официальная документация Polymarket указывает, что `US` blocked для order placement.

## Настройка

```bash
export TELEGRAM_BOT_TOKEN="..."
export TELEGRAM_CHAT_ID="..."
export PAPER_TRADING="true"
python3 polymarket_smart_bot.py --once
```

## Постоянный режим

```bash
python3 polymarket_smart_bot.py
```

## Реальный live режим

```bash
export TELEGRAM_BOT_TOKEN="..."
export TELEGRAM_CHAT_ID="..."
export POLYMARKET_PRIVATE_KEY="0x..."
export POLYMARKET_FUNDER="0x..."
python3 polymarket_smart_bot.py --live
```

## Команды Telegram

- `/start` — стартовый статус
- `/status` — текущий баланс/тир
- `/scan` — вручную просканировать рынки и отправить найденные сделки
- `/trades` — последние сделки за сессию
- `/report` — сохранить отчёт в Markdown/CSV

## Ограничения

- стратегия `LATENCY`/Binance-arb здесь **ещё не реализована**; в этой версии сделан реальный рабочий путь для `BOND`;
- для live-ордеров в вашей среде должен быть установлен официальный `py-clob-client`;
- в sandbox этой задачи я не смог проверить реальное размещение live-ордера, потому что нет ваших ключей/разрешённого региона.

## Тесты

```bash
python3 -m pytest tests/test_bot.py
```
