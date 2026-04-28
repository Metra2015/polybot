from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import Float, Integer, String, create_engine, delete, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from .models import OpenPosition, PendingOrder


class Base(DeclarativeBase):
    pass


class PositionRow(Base):
    __tablename__ = "positions"

    token_id: Mapped[str] = mapped_column(String, primary_key=True)
    market_id: Mapped[str] = mapped_column(String, nullable=False)
    market_question: Mapped[str] = mapped_column(String, nullable=False)
    outcome: Mapped[str] = mapped_column(String, nullable=False)
    entry_time: Mapped[str] = mapped_column(String, nullable=False)
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    shares: Mapped[float] = mapped_column(Float, nullable=False)
    notional_usd: Mapped[float] = mapped_column(Float, nullable=False)
    entry_ref: Mapped[str] = mapped_column(String, nullable=False)


class PendingOrderRow(Base):
    __tablename__ = "pending_orders"

    order_id: Mapped[str] = mapped_column(String, primary_key=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    token_id: Mapped[str] = mapped_column(String, nullable=False)
    market_id: Mapped[str] = mapped_column(String, nullable=False)
    market_question: Mapped[str] = mapped_column(String, nullable=False)
    outcome: Mapped[str] = mapped_column(String, nullable=False)
    shares: Mapped[float] = mapped_column(Float, nullable=False)
    notional_usd: Mapped[float] = mapped_column(Float, nullable=False)
    tick_size: Mapped[float] = mapped_column(Float, nullable=False)
    neg_risk: Mapped[int] = mapped_column(Integer, nullable=False)
    base_price: Mapped[float] = mapped_column(Float, nullable=False)
    limit_price: Mapped[float] = mapped_column(Float, nullable=False)
    submitted_at: Mapped[str] = mapped_column(String, nullable=False)
    last_update_at: Mapped[str] = mapped_column(String, nullable=False)
    replacements: Mapped[int] = mapped_column(Integer, nullable=False)


class CooldownRow(Base):
    __tablename__ = "cooldowns"

    token_id: Mapped[str] = mapped_column(String, primary_key=True)
    cooldown_until: Mapped[str] = mapped_column(String, nullable=False)


class PaperStateRow(Base):
    __tablename__ = "paper_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cash_usd: Mapped[float] = mapped_column(Float, nullable=False)
    realized_pnl: Mapped[float] = mapped_column(Float, nullable=False)


class KeyValueRow(Base):
    __tablename__ = "bot_meta"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(String, nullable=False)


class StateStore:
    def __init__(self, db_url: str) -> None:
        self.engine = create_engine(db_url, future=True)
        Base.metadata.create_all(self.engine)

    def load_all(self) -> dict[str, Any]:
        with Session(self.engine) as session:
            positions_rows = session.execute(select(PositionRow)).scalars().all()
            pending_rows = session.execute(select(PendingOrderRow)).scalars().all()
            cooldown_rows = session.execute(select(CooldownRow)).scalars().all()
            paper_state = session.get(PaperStateRow, 1)

            positions = {
                row.token_id: OpenPosition(
                    token_id=row.token_id,
                    market_id=row.market_id,
                    market_question=row.market_question,
                    outcome=row.outcome,
                    entry_time=datetime.fromisoformat(row.entry_time),
                    entry_price=row.entry_price,
                    shares=row.shares,
                    notional_usd=row.notional_usd,
                    entry_ref=row.entry_ref,
                )
                for row in positions_rows
            }
            pending = {
                row.order_id: PendingOrder(
                    order_id=row.order_id,
                    kind=row.kind,
                    token_id=row.token_id,
                    market_id=row.market_id,
                    market_question=row.market_question,
                    outcome=row.outcome,
                    shares=row.shares,
                    notional_usd=row.notional_usd,
                    tick_size=row.tick_size,
                    neg_risk=bool(row.neg_risk),
                    base_price=row.base_price,
                    limit_price=row.limit_price,
                    submitted_at=datetime.fromisoformat(row.submitted_at),
                    last_update_at=datetime.fromisoformat(row.last_update_at),
                    replacements=row.replacements,
                )
                for row in pending_rows
            }
            cooldowns = {
                row.token_id: datetime.fromisoformat(row.cooldown_until) for row in cooldown_rows
            }

            return {
                "positions": positions,
                "pending_orders": pending,
                "cooldowns": cooldowns,
                "paper_cash_usd": paper_state.cash_usd if paper_state else None,
                "paper_realized_pnl": paper_state.realized_pnl if paper_state else None,
            }

    def save_position(self, position: OpenPosition) -> None:
        with Session(self.engine) as session:
            row = PositionRow(
                token_id=position.token_id,
                market_id=position.market_id,
                market_question=position.market_question,
                outcome=position.outcome,
                entry_time=position.entry_time.isoformat(),
                entry_price=position.entry_price,
                shares=position.shares,
                notional_usd=position.notional_usd,
                entry_ref=position.entry_ref,
            )
            session.merge(row)
            session.commit()

    def delete_position(self, token_id: str) -> None:
        with Session(self.engine) as session:
            session.execute(delete(PositionRow).where(PositionRow.token_id == token_id))
            session.commit()

    def save_pending_order(self, pending: PendingOrder) -> None:
        with Session(self.engine) as session:
            row = PendingOrderRow(
                order_id=pending.order_id,
                kind=pending.kind,
                token_id=pending.token_id,
                market_id=pending.market_id,
                market_question=pending.market_question,
                outcome=pending.outcome,
                shares=pending.shares,
                notional_usd=pending.notional_usd,
                tick_size=pending.tick_size,
                neg_risk=1 if pending.neg_risk else 0,
                base_price=pending.base_price,
                limit_price=pending.limit_price,
                submitted_at=pending.submitted_at.isoformat(),
                last_update_at=pending.last_update_at.isoformat(),
                replacements=pending.replacements,
            )
            session.merge(row)
            session.commit()

    def delete_pending_order(self, order_id: str) -> None:
        with Session(self.engine) as session:
            session.execute(delete(PendingOrderRow).where(PendingOrderRow.order_id == order_id))
            session.commit()

    def save_cooldown(self, token_id: str, cooldown_until: datetime) -> None:
        with Session(self.engine) as session:
            row = CooldownRow(token_id=token_id, cooldown_until=cooldown_until.isoformat())
            session.merge(row)
            session.commit()

    def delete_cooldown(self, token_id: str) -> None:
        with Session(self.engine) as session:
            session.execute(delete(CooldownRow).where(CooldownRow.token_id == token_id))
            session.commit()

    def save_paper_state(self, cash_usd: float, realized_pnl: float) -> None:
        with Session(self.engine) as session:
            row = PaperStateRow(id=1, cash_usd=cash_usd, realized_pnl=realized_pnl)
            session.merge(row)
            session.commit()

    def set_meta(self, key: str, value: Any) -> None:
        with Session(self.engine) as session:
            row = KeyValueRow(key=key, value=json.dumps(value))
            session.merge(row)
            session.commit()

    def get_meta(self, key: str, default: Any = None) -> Any:
        with Session(self.engine) as session:
            row = session.get(KeyValueRow, key)
            if not row:
                return default
            try:
                return json.loads(row.value)
            except Exception:
                return default

