from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class TradeCandidate:
    event_id: str
    event_title: str
    market_id: str
    market_question: str
    outcome: str
    token_id: str
    quoted_price: float
    tick_size: float
    neg_risk: bool


@dataclass
class OpenPosition:
    token_id: str
    market_id: str
    market_question: str
    outcome: str
    entry_time: datetime
    entry_price: float
    shares: float
    notional_usd: float
    entry_ref: str

    @property
    def hold_seconds(self) -> int:
        now = datetime.now(timezone.utc)
        return int((now - self.entry_time).total_seconds())


@dataclass
class PendingOrder:
    order_id: str
    kind: str  # "entry" or "exit"
    token_id: str
    market_id: str
    market_question: str
    outcome: str
    shares: float
    notional_usd: float
    tick_size: float
    neg_risk: bool
    base_price: float
    limit_price: float
    submitted_at: datetime
    last_update_at: datetime
    replacements: int = 0

