import os
from dataclasses import dataclass


@dataclass(frozen=True)
class SignalConfig:
    bot_token: str
    chat_id: str
    symbol: str
    exchange: str
    side: str
    leverage: int | None
    entries: list[str]
    targets: list[str]
    stop_loss: str
    send_telegram: bool


def _parse_csv_list(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def load_config_from_env() -> SignalConfig:
    lev_raw = os.environ.get("SIG_LEVERAGE", "").strip()
    leverage = int(lev_raw) if lev_raw.isdigit() and int(lev_raw) > 0 else None
    send_raw = os.environ.get("SIG_SEND_TELEGRAM", "false").strip().lower()

    return SignalConfig(
        bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        symbol=os.environ.get("SIG_SYMBOL", "BTCUSDT").strip().upper(),
        exchange=os.environ.get("SIG_EXCHANGE", "BYBIT").strip().upper(),
        side=os.environ.get("SIG_SIDE", "LONG").strip().upper(),
        leverage=leverage,
        entries=_parse_csv_list(os.environ.get("SIG_ENTRIES", "")),
        targets=_parse_csv_list(os.environ.get("SIG_TARGETS", "")),
        stop_loss=os.environ.get("SIG_STOP_LOSS", "").strip(),
        send_telegram=send_raw in ("1", "true", "yes"),
    )
