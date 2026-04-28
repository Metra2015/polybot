from __future__ import annotations

import logging
import time
from collections import defaultdict
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .config import BotConfig
from .models import OpenPosition, PendingOrder, TradeCandidate
from .polymarket import GammaClient, LiveTrader
from .storage import StateStore

LOGGER = logging.getLogger(__name__)


@dataclass
class PaperAccount:
    cash_usd: float
    realized_pnl: float = 0.0


class CentsBot:
    def __init__(self, config: BotConfig) -> None:
        self.config = config
        self.gamma = GammaClient(config.gamma_base_url)
        self.live = LiveTrader(config) if config.mode == "live" else None
        self.store = StateStore(config.state_db_url)
        self.paper_account = PaperAccount(config.paper_starting_balance)
        self.open_positions: dict[str, OpenPosition] = {}
        self.pending_orders: dict[str, PendingOrder] = {}
        self.cooldowns: dict[str, datetime] = {}
        self._heartbeat_id = ""
        self.last_tick_at: datetime | None = None
        self.last_candidates_count = 0
        self.activity_log: deque[str] = deque(maxlen=200)
        self._restore_state()

    def run_forever(self) -> None:
        self._record_event("Bot run loop started")
        LOGGER.info(
            "Starting bot mode=%s hold=%dmin price=[%.4f, %.4f] poll=%ss stake=$%.2f",
            self.config.mode,
            self.config.hold_minutes,
            self.config.min_price,
            self.config.max_price,
            self.config.poll_seconds,
            self.config.stake_usd,
        )
        while True:
            try:
                self._tick()
            except Exception:
                LOGGER.exception("Tick failed")
                self._record_event("Tick failed (see logs)")
            time.sleep(self.config.poll_seconds)

    def _tick(self) -> None:
        now = datetime.now(timezone.utc)
        self.last_tick_at = now
        if self.live is not None:
            try:
                self._heartbeat_id = self.live.keepalive(self._heartbeat_id)
            except Exception:
                LOGGER.exception("Heartbeat failed; continuing")
                self._record_event("Heartbeat failed")
            self._poll_and_reconcile_live_orders(now)

        self._close_due_positions(now)
        exposure = len(self.open_positions) + self._pending_entries_count()
        if exposure >= self.config.max_open_positions:
            LOGGER.info(
                "Max open exposure reached (%d), skipping new entries",
                self.config.max_open_positions,
            )
            self._record_event("Max open exposure reached; skipped new entries")
            return

        events = self.gamma.fetch_active_crypto_events(self.config.crypto_tag_id)
        candidates = self.gamma.extract_trade_candidates(
            events,
            min_price=self.config.min_price,
            max_price=self.config.max_price,
        )
        self.last_candidates_count = len(candidates)
        self._enter_from_candidates(candidates, now)
        self._log_status()

    def _enter_from_candidates(self, candidates: list[TradeCandidate], now: datetime) -> None:
        # Prefer highest price first to match the "95+ cents" behavior.
        sorted_candidates = sorted(candidates, key=lambda c: c.quoted_price, reverse=True)
        opened = 0
        seen_market_outcome = set()
        for c in sorted_candidates:
            key = f"{c.market_id}:{c.outcome}"
            if key in seen_market_outcome:
                continue
            seen_market_outcome.add(key)

            if c.token_id in self.open_positions:
                continue
            if self._has_pending_for_token(c.token_id):
                continue

            cooldown_until = self.cooldowns.get(c.token_id)
            if cooldown_until and now < cooldown_until:
                continue

            exposure = len(self.open_positions) + self._pending_entries_count()
            if exposure >= self.config.max_open_positions:
                break

            if self.config.mode == "paper":
                if self.paper_account.cash_usd < self.config.stake_usd:
                    LOGGER.warning("Paper balance too low to open more positions")
                    self._record_event("Paper balance too low; skipped entries")
                    break
                self._paper_open(c, now)
            else:
                self._live_open_pending(c, now)

            opened += 1

        if opened:
            LOGGER.info("Opened %d new positions", opened)

    def _paper_open(self, candidate: TradeCandidate, now: datetime) -> None:
        shares = round(self.config.stake_usd / candidate.quoted_price, 6)
        self.paper_account.cash_usd -= self.config.stake_usd
        self.store.save_paper_state(self.paper_account.cash_usd, self.paper_account.realized_pnl)
        self.open_positions[candidate.token_id] = OpenPosition(
            token_id=candidate.token_id,
            market_id=candidate.market_id,
            market_question=candidate.market_question,
            outcome=candidate.outcome,
            entry_time=now,
            entry_price=candidate.quoted_price,
            shares=shares,
            notional_usd=self.config.stake_usd,
            entry_ref=f"paper:{candidate.market_id}",
        )
        self.store.save_position(self.open_positions[candidate.token_id])
        LOGGER.info(
            "PAPER BUY token=%s outcome=%s price=%.4f shares=%.4f",
            candidate.token_id,
            candidate.outcome,
            candidate.quoted_price,
            shares,
        )
        self._record_event(
            f"PAPER BUY {candidate.outcome} @ {candidate.quoted_price:.4f} "
            f"for market {candidate.market_id}"
        )

    def _live_open_pending(self, candidate: TradeCandidate, now: datetime) -> None:
        assert self.live is not None
        order_id, shares = self.live.open_position(candidate, stake_usd=self.config.stake_usd)
        pending = PendingOrder(
            order_id=order_id,
            kind="entry",
            token_id=candidate.token_id,
            market_id=candidate.market_id,
            market_question=candidate.market_question,
            outcome=candidate.outcome,
            shares=shares,
            notional_usd=self.config.stake_usd,
            tick_size=candidate.tick_size,
            neg_risk=candidate.neg_risk,
            base_price=candidate.quoted_price,
            limit_price=candidate.quoted_price,
            submitted_at=now,
            last_update_at=now,
        )
        self.pending_orders[order_id] = pending
        self.store.save_pending_order(pending)
        LOGGER.info(
            "LIVE BUY SUBMITTED token=%s outcome=%s order=%s price=%.4f shares=%.4f",
            candidate.token_id,
            candidate.outcome,
            order_id,
            candidate.quoted_price,
            shares,
        )
        self._record_event(
            f"LIVE BUY submitted {candidate.outcome} @ {candidate.quoted_price:.4f} "
            f"order={order_id or 'n/a'}"
        )

    def _close_due_positions(self, now: datetime) -> None:
        due_tokens = [
            token_id
            for token_id, pos in self.open_positions.items()
            if now - pos.entry_time >= timedelta(seconds=self.config.hold_seconds)
        ]
        for token_id in due_tokens:
            position = self.open_positions[token_id]
            snapshot = self.gamma.fetch_market_snapshot(position.market_id)
            exit_price = self._resolve_outcome_price(snapshot, position.outcome)

            if self.config.mode == "paper":
                proceeds = position.shares * exit_price
                pnl = proceeds - position.notional_usd
                self.paper_account.cash_usd += proceeds
                self.paper_account.realized_pnl += pnl
                self.store.save_paper_state(self.paper_account.cash_usd, self.paper_account.realized_pnl)
                LOGGER.info(
                    "PAPER SELL token=%s outcome=%s entry=%.4f exit=%.4f shares=%.4f pnl=$%.4f",
                    token_id,
                    position.outcome,
                    position.entry_price,
                    exit_price,
                    position.shares,
                    pnl,
                )
                self._record_event(
                    f"PAPER SELL {position.outcome} entry={position.entry_price:.4f} "
                    f"exit={exit_price:.4f} pnl={pnl:.4f}"
                )
                del self.open_positions[token_id]
                self.store.delete_position(token_id)
                self.cooldowns[token_id] = now + timedelta(seconds=self.config.cooldown_seconds)
                self.store.save_cooldown(token_id, self.cooldowns[token_id])
            else:
                assert self.live is not None
                if self._has_pending_exit(token_id):
                    continue
                close_ref = self.live.close_position(
                    token_id=token_id,
                    shares=position.shares,
                    tick_size=snapshot.tick_size,
                    neg_risk=snapshot.neg_risk,
                    quote_price=exit_price,
                )
                pending = PendingOrder(
                    order_id=close_ref,
                    kind="exit",
                    token_id=token_id,
                    market_id=position.market_id,
                    market_question=position.market_question,
                    outcome=position.outcome,
                    shares=position.shares,
                    notional_usd=position.notional_usd,
                    tick_size=snapshot.tick_size,
                    neg_risk=snapshot.neg_risk,
                    base_price=exit_price,
                    limit_price=exit_price,
                    submitted_at=now,
                    last_update_at=now,
                )
                self.pending_orders[close_ref] = pending
                self.store.save_pending_order(pending)
                LOGGER.info(
                    "LIVE SELL SUBMITTED token=%s outcome=%s order=%s entry=%.4f quoted_exit=%.4f shares=%.4f",
                    token_id,
                    position.outcome,
                    close_ref,
                    position.entry_price,
                    exit_price,
                    position.shares,
                )
                self._record_event(
                    f"LIVE SELL submitted {position.outcome} entry={position.entry_price:.4f} "
                    f"exit_quote={exit_price:.4f} order={close_ref or 'n/a'}"
                )

    @staticmethod
    def _resolve_outcome_price(snapshot, outcome: str) -> float:
        for idx, name in enumerate(snapshot.outcomes):
            if name == outcome and idx < len(snapshot.outcome_prices):
                return snapshot.outcome_prices[idx]
        if snapshot.outcome_prices:
            return snapshot.outcome_prices[0]
        return 0.0

    def _log_status(self) -> None:
        if self.config.mode == "paper":
            LOGGER.info(
                "Status open=%d pending=%d cash=$%.2f realized_pnl=$%.2f",
                len(self.open_positions),
                len(self.pending_orders),
                self.paper_account.cash_usd,
                self.paper_account.realized_pnl,
            )
            self._record_event(
                f"Status open={len(self.open_positions)} pending={len(self.pending_orders)} "
                f"cash={self.paper_account.cash_usd:.2f} "
                f"realized_pnl={self.paper_account.realized_pnl:.2f}"
            )
            return
        by_outcome = defaultdict(int)
        for pos in self.open_positions.values():
            by_outcome[pos.outcome] += 1
        LOGGER.info(
            "Status open=%d pending=%d by_outcome=%s",
            len(self.open_positions),
            len(self.pending_orders),
            dict(by_outcome),
        )
        self._record_event(
            f"Status open={len(self.open_positions)} pending={len(self.pending_orders)} "
            f"by_outcome={dict(by_outcome)}"
        )

    def _record_event(self, message: str) -> None:
        timestamp = datetime.now(timezone.utc).isoformat()
        self.activity_log.appendleft(f"{timestamp} | {message}")

    def _restore_state(self) -> None:
        state = self.store.load_all()
        self.open_positions = state["positions"]
        self.pending_orders = state["pending_orders"]
        self.cooldowns = state["cooldowns"]

        if state["paper_cash_usd"] is not None:
            self.paper_account.cash_usd = float(state["paper_cash_usd"])
        if state["paper_realized_pnl"] is not None:
            self.paper_account.realized_pnl = float(state["paper_realized_pnl"])

        self._record_event(
            f"State restored positions={len(self.open_positions)} pending={len(self.pending_orders)} "
            f"cooldowns={len(self.cooldowns)}"
        )

    def _has_pending_for_token(self, token_id: str) -> bool:
        return any(order.token_id == token_id for order in self.pending_orders.values())

    def _has_pending_exit(self, token_id: str) -> bool:
        return any(
            order.token_id == token_id and order.kind == "exit" for order in self.pending_orders.values()
        )

    def _pending_entries_count(self) -> int:
        return sum(1 for order in self.pending_orders.values() if order.kind == "entry")

    def _poll_and_reconcile_live_orders(self, now: datetime) -> None:
        assert self.live is not None
        try:
            open_orders = self.live.get_open_orders()
        except Exception:
            LOGGER.exception("Failed polling open orders")
            self._record_event("Failed polling open orders")
            return
        try:
            trades = self.live.get_trades()
        except Exception:
            trades = []
            LOGGER.exception("Failed polling trades")
            self._record_event("Failed polling trades")
        trade_fill_map = self._build_trade_fill_map(trades)

        open_ids = set()
        for order in open_orders:
            oid = str(order.get("id") or order.get("orderID") or "")
            if oid:
                open_ids.add(oid)

        for order_id, pending in list(self.pending_orders.items()):
            if order_id in open_ids:
                self._maybe_replace_open_order(pending, now)
                continue
            self._finalize_closed_pending_order(pending, now, trade_fill_map)

    def _maybe_replace_open_order(self, pending: PendingOrder, now: datetime) -> None:
        assert self.live is not None
        if now - pending.submitted_at < timedelta(seconds=self.config.live_fill_timeout_seconds):
            return
        if now - pending.last_update_at < timedelta(seconds=self.config.live_replace_interval_seconds):
            return

        if pending.replacements >= self.config.live_max_replacements:
            self.live.cancel_order(pending.order_id)
            self.pending_orders.pop(pending.order_id, None)
            self.store.delete_pending_order(pending.order_id)
            self._record_event(f"Canceled {pending.kind} order {pending.order_id} after max replacements")
            return

        try:
            self.live.cancel_order(pending.order_id)
        except Exception:
            LOGGER.exception("Failed cancel for replace order=%s", pending.order_id)
            self._record_event(f"Cancel failed for order={pending.order_id}")
            return

        new_price = self._next_replacement_price(pending)
        side = "BUY" if pending.kind == "entry" else "SELL"
        try:
            new_order_id = self.live.place_limit_order(
                token_id=pending.token_id,
                shares=pending.shares,
                side=side,
                price=new_price,
                tick_size=pending.tick_size,
                neg_risk=pending.neg_risk,
            )
        except Exception:
            LOGGER.exception("Replace order failed")
            self._record_event(f"Replace failed for order={pending.order_id}")
            return

        old_id = pending.order_id
        self.pending_orders.pop(old_id, None)
        self.store.delete_pending_order(old_id)
        pending.order_id = new_order_id
        pending.limit_price = new_price
        pending.replacements += 1
        pending.last_update_at = now
        self.pending_orders[new_order_id] = pending
        self.store.save_pending_order(pending)
        self._record_event(
            f"Replaced {pending.kind} order old={old_id} new={new_order_id} "
            f"price={new_price:.4f} replacement={pending.replacements}"
        )

    def _next_replacement_price(self, pending: PendingOrder) -> float:
        snap = self.gamma.fetch_market_snapshot(pending.market_id)
        market_price = self._resolve_outcome_price(snap, pending.outcome)
        slippage_factor = self.config.live_max_slippage_bps / 10000.0
        if pending.kind == "entry":
            max_price = min(0.9999, pending.base_price * (1 + slippage_factor))
            candidate = max(market_price, pending.limit_price + pending.tick_size)
            bounded = min(max_price, candidate)
        else:
            min_price = max(pending.tick_size, pending.base_price * (1 - slippage_factor))
            candidate = min(market_price, pending.limit_price - pending.tick_size)
            bounded = max(min_price, candidate)
        rounded_units = round(bounded / pending.tick_size)
        return round(rounded_units * pending.tick_size, 6)

    def _finalize_closed_pending_order(
        self,
        pending: PendingOrder,
        now: datetime,
        trade_fill_map: dict[str, tuple[float, float]],
    ) -> None:
        assert self.live is not None
        order_info: dict = {}
        try:
            order_info = self.live.get_order(pending.order_id) or {}
        except Exception:
            LOGGER.exception("Failed to fetch order details order=%s", pending.order_id)
            self._record_event(f"Order details fetch failed for order={pending.order_id}")

        payload = order_info.get("data") if isinstance(order_info, dict) and "data" in order_info else order_info
        status = str((payload or {}).get("status", "")).lower()
        filled_shares = self._extract_filled_size(payload, pending.shares)
        fill_price = self._extract_fill_price(payload, pending.limit_price)
        trade_fill = trade_fill_map.get(pending.order_id)
        if trade_fill:
            trade_filled_shares, trade_avg_price = trade_fill
            if trade_filled_shares > filled_shares:
                filled_shares = trade_filled_shares
                fill_price = trade_avg_price or fill_price

        self.pending_orders.pop(pending.order_id, None)
        self.store.delete_pending_order(pending.order_id)

        if pending.kind == "entry":
            if filled_shares <= 0:
                self._record_event(
                    f"Entry order {pending.order_id} closed without fill (status={status or 'unknown'})"
                )
                return
            position = OpenPosition(
                token_id=pending.token_id,
                market_id=pending.market_id,
                market_question=pending.market_question,
                outcome=pending.outcome,
                entry_time=now,
                entry_price=fill_price,
                shares=filled_shares,
                notional_usd=filled_shares * fill_price,
                entry_ref=pending.order_id,
            )
            self.open_positions[pending.token_id] = position
            self.store.save_position(position)
            self._record_event(
                f"Entry fill confirmed order={pending.order_id} shares={filled_shares:.4f} "
                f"price={fill_price:.4f}"
            )
            return

        position = self.open_positions.get(pending.token_id)
        if not position:
            self._record_event(f"Exit order {pending.order_id} resolved; position already absent")
            return
        if filled_shares <= 0:
            self._record_event(
                f"Exit order {pending.order_id} closed without fill (status={status or 'unknown'})"
            )
            return

        if filled_shares >= position.shares - 1e-9:
            del self.open_positions[pending.token_id]
            self.store.delete_position(pending.token_id)
            self.cooldowns[pending.token_id] = now + timedelta(seconds=self.config.cooldown_seconds)
            self.store.save_cooldown(pending.token_id, self.cooldowns[pending.token_id])
            self._record_event(
                f"Exit fill confirmed order={pending.order_id} shares={filled_shares:.4f} full close"
            )
            return

        original_shares = position.shares
        position.shares = max(0.0, position.shares - filled_shares)
        if original_shares > 0:
            position.notional_usd = position.notional_usd * (position.shares / original_shares)
        self.open_positions[pending.token_id] = position
        self.store.save_position(position)
        self._record_event(
            f"Partial exit fill order={pending.order_id} filled={filled_shares:.4f} "
            f"remaining={position.shares:.4f}"
        )

    @staticmethod
    def _build_trade_fill_map(trades: list[dict]) -> dict[str, tuple[float, float]]:
        grouped: dict[str, tuple[float, float]] = {}
        for trade in trades or []:
            order_id = str(
                trade.get("order_id")
                or trade.get("orderID")
                or trade.get("maker_order_id")
                or trade.get("makerOrderId")
                or ""
            )
            if not order_id:
                continue
            try:
                size = float(trade.get("size") or trade.get("amount") or trade.get("filled_size") or 0)
            except (TypeError, ValueError):
                size = 0.0
            try:
                price = float(trade.get("price") or trade.get("avg_price") or 0)
            except (TypeError, ValueError):
                price = 0.0
            existing_size, existing_notional = grouped.get(order_id, (0.0, 0.0))
            grouped[order_id] = (existing_size + size, existing_notional + (size * price))

        fill_map: dict[str, tuple[float, float]] = {}
        for order_id, (size, notional) in grouped.items():
            avg_price = (notional / size) if size > 0 else 0.0
            fill_map[order_id] = (size, avg_price)
        return fill_map

    @staticmethod
    def _extract_filled_size(order_payload: dict | None, fallback_shares: float) -> float:
        if not isinstance(order_payload, dict):
            return 0.0
        keys = (
            "size_matched",
            "sizeMatched",
            "matchedSize",
            "filled_size",
            "filledSize",
            "filledAmount",
            "filled",
        )
        for key in keys:
            value = order_payload.get(key)
            try:
                if value is not None:
                    return max(0.0, float(value))
            except (TypeError, ValueError):
                continue
        status = str(order_payload.get("status", "")).lower()
        if status in {"matched", "filled", "executed"}:
            return fallback_shares
        return 0.0

    @staticmethod
    def _extract_fill_price(order_payload: dict | None, fallback_price: float) -> float:
        if not isinstance(order_payload, dict):
            return fallback_price
        keys = ("avg_price", "avgPrice", "match_price", "matchedPrice", "price")
        for key in keys:
            value = order_payload.get(key)
            try:
                if value is not None:
                    return float(value)
            except (TypeError, ValueError):
                continue
        return fallback_price

    def snapshot(self) -> dict:
        now = datetime.now(timezone.utc)
        open_positions = []
        for pos in self.open_positions.values():
            age_seconds = int((now - pos.entry_time).total_seconds())
            open_positions.append(
                {
                    "token_id": pos.token_id,
                    "market_id": pos.market_id,
                    "market_question": pos.market_question,
                    "outcome": pos.outcome,
                    "entry_time": pos.entry_time.isoformat(),
                    "entry_price": pos.entry_price,
                    "shares": pos.shares,
                    "notional_usd": pos.notional_usd,
                    "entry_ref": pos.entry_ref,
                    "age_seconds": age_seconds,
                }
            )
        pending_orders = []
        for pending in self.pending_orders.values():
            age_seconds = int((now - pending.submitted_at).total_seconds())
            pending_orders.append(
                {
                    "order_id": pending.order_id,
                    "kind": pending.kind,
                    "token_id": pending.token_id,
                    "market_question": pending.market_question,
                    "outcome": pending.outcome,
                    "shares": pending.shares,
                    "limit_price": pending.limit_price,
                    "replacements": pending.replacements,
                    "age_seconds": age_seconds,
                }
            )

        return {
            "mode": self.config.mode,
            "stake_usd": self.config.stake_usd,
            "poll_seconds": self.config.poll_seconds,
            "hold_minutes": self.config.hold_minutes,
            "min_price": self.config.min_price,
            "max_price": self.config.max_price,
            "open_positions_count": len(self.open_positions),
            "pending_orders_count": len(self.pending_orders),
            "last_candidates_count": self.last_candidates_count,
            "last_tick_at": self.last_tick_at.isoformat() if self.last_tick_at else None,
            "paper_cash_usd": self.paper_account.cash_usd,
            "paper_realized_pnl": self.paper_account.realized_pnl,
            "open_positions": open_positions,
            "pending_orders": pending_orders,
            "recent_activity": list(self.activity_log)[:40],
        }

