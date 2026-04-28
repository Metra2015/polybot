from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True)
class BotConfig:
    mode: str
    poll_seconds: int
    hold_minutes: int
    min_price: float
    max_price: float
    stake_usd: float
    max_open_positions: int
    cooldown_minutes: int
    gamma_base_url: str
    clob_host: str
    chain_id: int
    crypto_tag_id: int
    paper_starting_balance: float
    signature_type: int
    private_key: str | None
    funder: str | None
    state_db_url: str
    live_fill_timeout_seconds: int
    live_replace_interval_seconds: int
    live_max_replacements: int
    live_max_slippage_bps: int

    @property
    def hold_seconds(self) -> int:
        return self.hold_minutes * 60

    @property
    def cooldown_seconds(self) -> int:
        return self.cooldown_minutes * 60


def _get_required_float(name: str, default: float) -> float:
    raw = os.getenv(name, str(default)).strip()
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a float, got: {raw}") from exc


def _get_required_int(name: str, default: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got: {raw}") from exc


def load_config() -> BotConfig:
    load_dotenv()

    mode = os.getenv("BOT_MODE", "paper").strip().lower()
    if mode not in {"paper", "live"}:
        raise ValueError("BOT_MODE must be either 'paper' or 'live'")

    cfg = BotConfig(
        mode=mode,
        poll_seconds=_get_required_int("BOT_POLL_SECONDS", 20),
        hold_minutes=_get_required_int("BOT_HOLD_MINUTES", 5),
        min_price=_get_required_float("BOT_MIN_PRICE", 0.95),
        max_price=_get_required_float("BOT_MAX_PRICE", 0.9999),
        stake_usd=_get_required_float("BOT_STAKE_USD", 5.0),
        max_open_positions=_get_required_int("BOT_MAX_OPEN_POSITIONS", 25),
        cooldown_minutes=_get_required_int("BOT_COOLDOWN_MINUTES", 10),
        gamma_base_url=os.getenv("GAMMA_BASE_URL", "https://gamma-api.polymarket.com").strip(),
        clob_host=os.getenv("CLOB_HOST", "https://clob.polymarket.com").strip(),
        chain_id=_get_required_int("CHAIN_ID", 137),
        crypto_tag_id=_get_required_int("CRYPTO_TAG_ID", 21),
        paper_starting_balance=_get_required_float("PAPER_STARTING_BALANCE", 1000.0),
        signature_type=_get_required_int("POLY_SIGNATURE_TYPE", 0),
        private_key=os.getenv("POLY_PRIVATE_KEY"),
        funder=os.getenv("POLY_FUNDER"),
        state_db_url=os.getenv("STATE_DB_URL", "sqlite:///./polybot_state.db").strip(),
        live_fill_timeout_seconds=_get_required_int("LIVE_FILL_TIMEOUT_SECONDS", 45),
        live_replace_interval_seconds=_get_required_int("LIVE_REPLACE_INTERVAL_SECONDS", 20),
        live_max_replacements=_get_required_int("LIVE_MAX_REPLACEMENTS", 3),
        live_max_slippage_bps=_get_required_int("LIVE_MAX_SLIPPAGE_BPS", 50),
    )

    if not (0 < cfg.min_price <= 1.0 and 0 < cfg.max_price <= 1.0 and cfg.min_price <= cfg.max_price):
        raise ValueError("Price bounds must satisfy: 0 < BOT_MIN_PRICE <= BOT_MAX_PRICE <= 1.0")

    if cfg.mode == "live":
        if not cfg.private_key:
            raise ValueError("POLY_PRIVATE_KEY is required in live mode")
        if not cfg.funder:
            raise ValueError("POLY_FUNDER is required in live mode")
    if cfg.live_fill_timeout_seconds <= 0:
        raise ValueError("LIVE_FILL_TIMEOUT_SECONDS must be > 0")
    if cfg.live_replace_interval_seconds <= 0:
        raise ValueError("LIVE_REPLACE_INTERVAL_SECONDS must be > 0")
    if cfg.live_max_replacements < 0:
        raise ValueError("LIVE_MAX_REPLACEMENTS must be >= 0")
    if cfg.live_max_slippage_bps < 0:
        raise ValueError("LIVE_MAX_SLIPPAGE_BPS must be >= 0")

    return cfg

