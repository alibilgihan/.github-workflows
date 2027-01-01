import os
import sys
import requests
from signal_config import SignalConfig, load_config_from_env


def build_cornix_signal(cfg: SignalConfig) -> str:
    lines = [
        f"#{cfg.symbol} ({cfg.exchange})",
        f"Side: {cfg.side}",
    ]
    if cfg.leverage is not None:
        lines.append(f"Leverage: {cfg.leverage}x")
    for idx, price in enumerate(cfg.entries, start=1):
        lines.append(f"Entry {idx}: {price}")
    for idx, price in enumerate(cfg.targets, start=1):
        lines.append(f"TP {idx}: {price}")
    lines.append(f"SL: {cfg.stop_loss}")
    return "\n".join(lines)


def send_telegram_message(bot_token: str, chat_id: str, text: str) -> bool:
    if not bot_token or not chat_id:
        print("[ERROR] TG_BOT_TOKEN or TG_CHAT_ID is missing")
        return False

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {"chat_id": chat_id, "text": text}
    try:
        res = requests.post(url, json=payload, timeout=15)
        if not res.ok:
            print("[ERROR] telegram response:", res.status_code, res.text[:300])
            return False
        return True
    except requests.RequestException as exc:
        print("[ERROR] telegram request failed:", exc)
        return False


def main() -> int:
    cfg = load_config_from_env()
    if not cfg.entries or not cfg.targets or not cfg.stop_loss:
        print("[ERROR] entries, targets, or stop_loss is empty")
        return 1

    signal_text = build_cornix_signal(cfg)
    print("--- CORNIX SIGNAL ---")
    print(signal_text)
    print("---------------------")

    if not cfg.send_telegram:
        print("[INFO] send_telegram=false, copy-paste mode only.")
        return 0

    ok = send_telegram_message(cfg.bot_token, cfg.chat_id, signal_text)
    if not ok:
        return 1
    print("[INFO] signal sent to Telegram.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
