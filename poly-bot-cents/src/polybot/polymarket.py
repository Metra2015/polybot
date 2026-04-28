from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import requests

from .config import BotConfig
from .models import TradeCandidate

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class MarketSnapshot:
    market_id: str
    question: str
    outcomes: list[str]
    outcome_prices: list[float]
    clob_token_ids: list[str]
    tick_size: float
    neg_risk: bool
    accepting_orders: bool
    active: bool
    closed: bool


class GammaClient:
    def __init__(self, base_url: str, timeout_seconds: int = 20) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._session = requests.Session()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}/{path.lstrip('/')}"
        response = self._session.get(url, params=params, timeout=self.timeout_seconds)
        response.raise_for_status()
        return response.json()

    @staticmethod
    def _parse_json_array(field: Any) -> list[Any]:
        if isinstance(field, list):
            return field
        if isinstance(field, str):
            return json.loads(field)
        raise ValueError(f"Unsupported array field type: {type(field)}")

    def fetch_active_crypto_events(self, crypto_tag_id: int, page_size: int = 100) -> list[dict[str, Any]]:
        all_events: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = self._get(
                "/events",
                params={
                    "tag_id": crypto_tag_id,
                    "active": "true",
                    "closed": "false",
                    "limit": page_size,
                    "offset": offset,
                },
            )
            if not page:
                break
            all_events.extend(page)
            if len(page) < page_size:
                break
            offset += page_size
        return all_events

    def fetch_market_snapshot(self, market_id: str) -> MarketSnapshot:
        raw = self._get(f"/markets/{market_id}")
        outcomes = [str(x) for x in self._parse_json_array(raw.get("outcomes", []))]
        prices = [float(x) for x in self._parse_json_array(raw.get("outcomePrices", []))]
        token_ids = [str(x) for x in self._parse_json_array(raw.get("clobTokenIds", []))]
        return MarketSnapshot(
            market_id=str(raw["id"]),
            question=str(raw.get("question", "")),
            outcomes=outcomes,
            outcome_prices=prices,
            clob_token_ids=token_ids,
            tick_size=float(raw.get("orderPriceMinTickSize", 0.01)),
            neg_risk=bool(raw.get("negRisk", False)),
            accepting_orders=bool(raw.get("acceptingOrders", False)),
            active=bool(raw.get("active", False)),
            closed=bool(raw.get("closed", True)),
        )

    def extract_trade_candidates(
        self,
        events: list[dict[str, Any]],
        min_price: float,
        max_price: float,
    ) -> list[TradeCandidate]:
        candidates: list[TradeCandidate] = []
        for event in events:
            event_id = str(event.get("id", ""))
            event_title = str(event.get("title", ""))
            markets = event.get("markets") or []

            for market in markets:
                if not market.get("active") or market.get("closed") or not market.get("acceptingOrders"):
                    continue
                if not market.get("enableOrderBook", False):
                    continue

                outcomes_raw = self._parse_json_array(market.get("outcomes", []))
                prices_raw = self._parse_json_array(market.get("outcomePrices", []))
                token_ids_raw = self._parse_json_array(market.get("clobTokenIds", []))

                if not (len(outcomes_raw) == len(prices_raw) == len(token_ids_raw)):
                    continue

                tick_size = float(market.get("orderPriceMinTickSize", 0.01))
                neg_risk = bool(market.get("negRisk", False))
                market_id = str(market.get("id"))
                market_question = str(market.get("question", ""))

                for idx, outcome_name in enumerate(outcomes_raw):
                    price = float(prices_raw[idx])
                    if min_price <= price <= max_price:
                        candidates.append(
                            TradeCandidate(
                                event_id=event_id,
                                event_title=event_title,
                                market_id=market_id,
                                market_question=market_question,
                                outcome=str(outcome_name),
                                token_id=str(token_ids_raw[idx]),
                                quoted_price=price,
                                tick_size=tick_size,
                                neg_risk=neg_risk,
                            )
                        )
        return candidates


class LiveTrader:
    def __init__(self, config: BotConfig) -> None:
        try:
            from py_clob_client_v2 import ClobClient
            from py_clob_client_v2 import OrderArgs, OrderType, PartialCreateOrderOptions
            from py_clob_client_v2 import OpenOrderParams, OrderPayload
            from py_clob_client_v2.order_builder.constants import BUY, SELL
        except ImportError as exc:
            raise RuntimeError(
                "py-clob-client-v2 is required for live mode. Install dependencies first."
            ) from exc

        if not config.private_key or not config.funder:
            raise ValueError("Live mode requires POLY_PRIVATE_KEY and POLY_FUNDER")

        host = config.clob_host
        temp_client = ClobClient(host, key=config.private_key, chain_id=config.chain_id)
        api_creds = temp_client.create_or_derive_api_key()

        self.client = ClobClient(
            host,
            key=config.private_key,
            chain_id=config.chain_id,
            creds=api_creds,
            signature_type=config.signature_type,
            funder=config.funder,
        )
        self.OrderArgs = OrderArgs
        self.OrderType = OrderType
        self.PartialCreateOrderOptions = PartialCreateOrderOptions
        self.OpenOrderParams = OpenOrderParams
        self.OrderPayload = OrderPayload
        self.BUY = BUY
        self.SELL = SELL

    @staticmethod
    def _tick_round(price: float, tick: float) -> float:
        units = round(price / tick)
        rounded = units * tick
        return min(0.9999, max(tick, round(rounded, 6)))

    def open_position(self, candidate: TradeCandidate, stake_usd: float) -> tuple[str, float]:
        price = self._tick_round(candidate.quoted_price, candidate.tick_size)
        shares = round(stake_usd / price, 6)
        order = self.OrderArgs(
            token_id=candidate.token_id,
            price=price,
            size=shares,
            side=self.BUY,
        )
        resp = self._create_and_post_limit_order(
            token_id=candidate.token_id,
            shares=shares,
            side=self.BUY,
            price=price,
            tick_size=candidate.tick_size,
            neg_risk=candidate.neg_risk,
        )
        order_id = str(resp.get("orderID") or resp.get("id") or "")
        return order_id, shares

    def close_position(
        self,
        token_id: str,
        shares: float,
        tick_size: float,
        neg_risk: bool,
        quote_price: float,
    ) -> str:
        price = self._tick_round(quote_price, tick_size)
        resp = self._create_and_post_limit_order(
            token_id=token_id,
            shares=shares,
            side=self.SELL,
            price=price,
            tick_size=tick_size,
            neg_risk=neg_risk,
        )
        return str(resp.get("orderID") or resp.get("id") or "")

    def place_limit_order(
        self,
        token_id: str,
        shares: float,
        side: str,
        price: float,
        tick_size: float,
        neg_risk: bool,
    ) -> str:
        side_const = self.BUY if side.upper() == "BUY" else self.SELL
        rounded_price = self._tick_round(price, tick_size)
        resp = self._create_and_post_limit_order(
            token_id=token_id,
            shares=shares,
            side=side_const,
            price=rounded_price,
            tick_size=tick_size,
            neg_risk=neg_risk,
        )
        return str(resp.get("orderID") or resp.get("id") or "")

    def _create_and_post_limit_order(
        self,
        token_id: str,
        shares: float,
        side,
        price: float,
        tick_size: float,
        neg_risk: bool,
    ) -> dict:
        order = self.OrderArgs(
            token_id=token_id,
            price=price,
            size=shares,
            side=side,
        )
        return self.client.create_and_post_order(
            order,
            options=self.PartialCreateOrderOptions(
                tick_size=str(tick_size),
                neg_risk=neg_risk,
            ),
            order_type=self.OrderType.GTC,
        )

    def get_open_orders(self) -> list[dict]:
        return self.client.get_open_orders(self.OpenOrderParams())

    def get_order(self, order_id: str) -> dict:
        return self.client.get_order(order_id)

    def get_trades(self) -> list[dict]:
        return self.client.get_trades()

    def cancel_order(self, order_id: str) -> dict:
        return self.client.cancel_order(self.OrderPayload(orderID=order_id))

    def keepalive(self, heartbeat_id: str) -> str:
        response = self.client.post_heartbeat(heartbeat_id)
        return str(response.get("heartbeat_id", ""))


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def safe_float(value: Any, fallback: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback

