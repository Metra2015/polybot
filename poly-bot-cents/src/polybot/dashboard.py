from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from flask import Flask, redirect, render_template_string, request, url_for

from .bot import CentsBot
from .config import BotConfig, load_config
from .main import configure_logging

LOGGER = logging.getLogger(__name__)


HTML_TEMPLATE = """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta http-equiv="refresh" content="5">
  <title>PolyBot Dashboard</title>
  <style>
    body { font-family: Arial, sans-serif; margin: 24px; background: #0f1115; color: #ececec; }
    .row { display: flex; gap: 14px; flex-wrap: wrap; }
    .card { border: 1px solid #30333b; border-radius: 10px; padding: 14px; background: #171a21; min-width: 220px; }
    .title { font-size: 13px; color: #b0b7c3; margin-bottom: 6px; }
    .value { font-size: 24px; font-weight: 700; }
    table { width: 100%; border-collapse: collapse; margin-top: 14px; }
    th, td { border-bottom: 1px solid #2b2f37; padding: 8px; text-align: left; font-size: 13px; }
    th { color: #b0b7c3; font-weight: 600; }
    input, select, button { padding: 8px; border-radius: 6px; border: 1px solid #31353f; background: #111319; color: #ececec; }
    button { cursor: pointer; }
    .ok { color: #6ad996; }
    .warn { color: #f5bf55; }
    .err { color: #ff7b7b; }
    .formline { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 12px; }
  </style>
</head>
<body>
  <h1>PolyBot Dashboard</h1>
  {% if message %}
    <p class="ok">{{ message }}</p>
  {% endif %}
  {% if error %}
    <p class="err">{{ error }}</p>
  {% endif %}

  <form method="post" action="{{ url_for('apply_settings') }}">
    <div class="formline">
      <label>Mode:</label>
      <select name="mode">
        <option value="paper" {% if selected_mode == "paper" %}selected{% endif %}>paper</option>
        <option value="live" {% if selected_mode == "live" %}selected{% endif %}>live</option>
      </select>
      <label>Stake USD:</label>
      <input type="number" min="0.1" step="0.1" name="stake_usd" value="{{ selected_stake }}" />
      <button type="submit">Apply + Start/Restart</button>
    </div>
  </form>

  <form method="post" action="{{ url_for('stop_bot') }}">
    <button type="submit">Stop Bot</button>
  </form>

  <div class="row" style="margin-top: 14px;">
    <div class="card">
      <div class="title">Bot Status</div>
      <div class="value {% if running %}ok{% else %}warn{% endif %}">{{ "RUNNING" if running else "STOPPED" }}</div>
    </div>
    <div class="card">
      <div class="title">Current Mode</div>
      <div class="value">{{ state.mode or "-" }}</div>
    </div>
    <div class="card">
      <div class="title">Stake (USD)</div>
      <div class="value">{{ "%.2f"|format(state.stake_usd or 0) }}</div>
    </div>
    <div class="card">
      <div class="title">Open Positions</div>
      <div class="value">{{ state.open_positions_count or 0 }}</div>
    </div>
    <div class="card">
      <div class="title">Pending Orders</div>
      <div class="value">{{ state.pending_orders_count or 0 }}</div>
    </div>
    <div class="card">
      <div class="title">Candidates Last Tick</div>
      <div class="value">{{ state.last_candidates_count or 0 }}</div>
    </div>
    <div class="card">
      <div class="title">Paper Cash</div>
      <div class="value">{{ "%.2f"|format(state.paper_cash_usd or 0) }}</div>
    </div>
    <div class="card">
      <div class="title">Paper Realized PnL</div>
      <div class="value">{{ "%.2f"|format(state.paper_realized_pnl or 0) }}</div>
    </div>
  </div>

  <p style="margin-top:10px;">Last Tick: {{ state.last_tick_at or "-" }}</p>

  <h2>Open Positions</h2>
  <table>
    <thead>
      <tr>
        <th>Market</th><th>Outcome</th><th>Entry</th><th>Shares</th><th>Notional</th><th>Age (s)</th>
      </tr>
    </thead>
    <tbody>
      {% for p in state.open_positions %}
      <tr>
        <td>{{ p.market_question }}</td>
        <td>{{ p.outcome }}</td>
        <td>{{ "%.4f"|format(p.entry_price) }}</td>
        <td>{{ "%.4f"|format(p.shares) }}</td>
        <td>{{ "%.2f"|format(p.notional_usd) }}</td>
        <td>{{ p.age_seconds }}</td>
      </tr>
      {% endfor %}
      {% if not state.open_positions %}
      <tr><td colspan="6">No open positions.</td></tr>
      {% endif %}
    </tbody>
  </table>

  <h2>Pending Orders</h2>
  <table>
    <thead>
      <tr>
        <th>Kind</th><th>Market</th><th>Outcome</th><th>Limit</th><th>Shares</th><th>Replacements</th><th>Age (s)</th>
      </tr>
    </thead>
    <tbody>
      {% for p in state.pending_orders %}
      <tr>
        <td>{{ p.kind }}</td>
        <td>{{ p.market_question }}</td>
        <td>{{ p.outcome }}</td>
        <td>{{ "%.4f"|format(p.limit_price) }}</td>
        <td>{{ "%.4f"|format(p.shares) }}</td>
        <td>{{ p.replacements }}</td>
        <td>{{ p.age_seconds }}</td>
      </tr>
      {% endfor %}
      {% if not state.pending_orders %}
      <tr><td colspan="7">No pending orders.</td></tr>
      {% endif %}
    </tbody>
  </table>

  <h2>Recent Activity</h2>
  <table>
    <thead><tr><th>Event</th></tr></thead>
    <tbody>
      {% for entry in state.recent_activity %}
        <tr><td>{{ entry }}</td></tr>
      {% endfor %}
      {% if not state.recent_activity %}
        <tr><td>No activity yet.</td></tr>
      {% endif %}
    </tbody>
  </table>
</body>
</html>
"""


class BotManager:
    def __init__(self, base_config: BotConfig) -> None:
        self._base_config = base_config
        self._running = False
        self._thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None
        self._lock = threading.Lock()
        self._bot: CentsBot | None = None
        self._last_error = ""
        self._selected_mode = base_config.mode
        self._selected_stake = base_config.stake_usd
        self._last_state: dict[str, Any] = {
            "mode": base_config.mode,
            "stake_usd": base_config.stake_usd,
            "open_positions_count": 0,
            "pending_orders_count": 0,
            "last_candidates_count": 0,
            "paper_cash_usd": base_config.paper_starting_balance,
            "paper_realized_pnl": 0.0,
            "open_positions": [],
            "pending_orders": [],
            "recent_activity": [],
            "last_tick_at": None,
        }

    def _make_config(self, mode: str, stake_usd: float) -> BotConfig:
        cfg = replace(self._base_config, mode=mode, stake_usd=stake_usd)
        if cfg.mode == "live" and (not cfg.private_key or not cfg.funder):
            raise ValueError("Live mode requires POLY_PRIVATE_KEY and POLY_FUNDER in .env")
        return cfg

    def start_or_restart(self, mode: str, stake_usd: float) -> None:
        self._selected_mode = mode
        self._selected_stake = stake_usd
        self.stop()
        cfg = self._make_config(mode, stake_usd)
        stop_event = threading.Event()
        thread = threading.Thread(target=self._run_loop, args=(cfg, stop_event), daemon=True)
        self._stop_event = stop_event
        self._thread = thread
        self._running = True
        self._last_error = ""
        thread.start()

    def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=5)
        self._running = False

    def _run_loop(self, cfg: BotConfig, stop_event: threading.Event) -> None:
        bot = CentsBot(cfg)
        with self._lock:
            self._bot = bot
            self._last_state = bot.snapshot()
        while not stop_event.is_set():
            try:
                bot._tick()
                with self._lock:
                    self._last_state = bot.snapshot()
            except Exception as exc:
                LOGGER.exception("Dashboard-managed bot tick failed")
                with self._lock:
                    self._last_error = str(exc)
            stop_event.wait(cfg.poll_seconds)
        with self._lock:
            self._running = False

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "state": dict(self._last_state),
                "selected_mode": self._selected_mode,
                "selected_stake": self._selected_stake,
                "error": self._last_error,
            }


def create_app() -> Flask:
    base_cfg = load_config()
    manager = BotManager(base_cfg)
    app = Flask(__name__)

    @app.route("/", methods=["GET"])
    def index():
        status = manager.status()
        return render_template_string(
            HTML_TEMPLATE,
            running=status["running"],
            state=status["state"],
            selected_mode=status["selected_mode"],
            selected_stake=status["selected_stake"],
            error=status["error"],
            message=request.args.get("message", ""),
        )

    @app.route("/apply", methods=["POST"])
    def apply_settings():
        mode = request.form.get("mode", "paper").strip().lower()
        if mode not in {"paper", "live"}:
            return redirect(url_for("index", message="Invalid mode"))
        try:
            stake = float(request.form.get("stake_usd", "5").strip())
            if stake <= 0:
                raise ValueError("Stake must be positive")
            manager.start_or_restart(mode=mode, stake_usd=stake)
            return redirect(url_for("index", message=f"Bot restarted in {mode} mode with stake ${stake:.2f}"))
        except Exception as exc:
            return redirect(url_for("index", message=f"Failed to start bot: {exc}"))

    @app.route("/stop", methods=["POST"])
    def stop_bot():
        manager.stop()
        return redirect(url_for("index", message="Bot stopped"))

    return app


def main() -> None:
    configure_logging()
    app = create_app()
    host = os.getenv("DASHBOARD_HOST", "127.0.0.1")
    port = int(os.getenv("DASHBOARD_PORT", "8080"))
    LOGGER.info("Starting dashboard at http://%s:%d", host, port)
    app.run(host=host, port=port, debug=False)


if __name__ == "__main__":
    main()

