# Polymarket 95c Crypto Bot

This project runs a trading bot that:

- Watches active Polymarket **crypto** markets (`tag_id=21`) from Gamma API.
- Finds outcomes priced at **$0.95 or higher**.
- Opens a position, holds it for **5 minutes**, then exits.
- Supports both `paper` mode and `live` mode.

## Important Risk Notes

- `live` mode places real orders and can lose money.
- You must configure wallet keys, funder, balances, and token allowances before live trading.
- Start in `paper` mode and verify behavior first.

## APIs and SDK Used

- Gamma markets/events API (`https://gamma-api.polymarket.com`) for market discovery and outcome prices.
- CLOB API via `py-clob-client-v2` for authenticated order placement and heartbeats.

Implementation follows Polymarket docs:

- [Gamma markets/events docs](https://docs.polymarket.com/developers/gamma-markets-api/get-markets)
- [CLOB quickstart](https://docs.polymarket.com/developers/CLOB/quickstart)
- [Create order docs](https://docs.polymarket.com/developers/CLOB/orders/create-order)

## Project Structure

- `src/polybot/config.py` - environment config parsing and validation.
- `src/polybot/polymarket.py` - Gamma client + live trading adapter.
- `src/polybot/bot.py` - strategy loop, position management, paper/live execution paths.
- `src/polybot/main.py` - app entrypoint.
- `src/polybot/dashboard.py` - local web dashboard (start/stop, mode/stake controls, runtime status).
- `src/polybot/storage.py` - persistent state store for positions/orders/cooldowns.
- `.env.example` - environment variables template.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env
```

## Configuration

Key settings in `.env`:

- `BOT_MODE=paper` or `BOT_MODE=live`
- `BOT_HOLD_MINUTES=5`
- `BOT_MIN_PRICE=0.95`
- `BOT_STAKE_USD=5`
- `BOT_MAX_OPEN_POSITIONS=25`
- `STATE_DB_URL=sqlite:///./polybot_state.db` (or Postgres URL)

For live mode also set:

- `POLY_PRIVATE_KEY`
- `POLY_FUNDER`
- `POLY_SIGNATURE_TYPE` (`0`, `1`, or `2`)
- `LIVE_FILL_TIMEOUT_SECONDS` (wait before replace flow starts)
- `LIVE_REPLACE_INTERVAL_SECONDS` (minimum spacing between replacements)
- `LIVE_MAX_REPLACEMENTS` (max cancel/replace attempts per order)
- `LIVE_MAX_SLIPPAGE_BPS` (replacement price bound from original quote)

## Run

```bash
source .venv/bin/activate
polybot
```

or:

```bash
python -m polybot.main
```

## Dashboard

Run a local dashboard with controls for:

- switching between `paper` and `live`
- changing `BOT_STAKE_USD` from the UI
- starting/stopping/restarting the bot
- viewing open positions, last tick candidates, paper cash/PnL, and recent activity

```bash
source .venv/bin/activate
polybot-dashboard
```

Then open `http://127.0.0.1:8080` (or your `DASHBOARD_HOST` / `DASHBOARD_PORT`).

## How the Strategy Works

1. Pull active crypto events from Gamma using `tag_id=21`.
2. Parse markets and select outcomes with price in `[BOT_MIN_PRICE, BOT_MAX_PRICE]`.
3. Enter with notional size `BOT_STAKE_USD` (converted to shares at entry price).
4. Hold each position for `BOT_HOLD_MINUTES`.
5. Exit and apply cooldown (`BOT_COOLDOWN_MINUTES`) before re-entering same token.

## Paper vs Live

- **Paper mode**:
  - Simulates fills at quoted outcome prices from Gamma snapshots.
  - Tracks cash and realized PnL.

- **Live mode**:
  - Places real BUY and SELL limit orders through CLOB.
  - Uses `create_or_derive_api_key()` and sends heartbeat each loop.
  - Requires wallet credentials and funded account.
  - Confirms fills by polling open orders/order status.
  - Applies cancel/replace behavior on stale orders.
  - Enforces max slippage cap during replacement.

## Persistence and Restart Safety

State is persisted continuously to `STATE_DB_URL` (SQLite or Postgres):

- open positions
- pending entry/exit orders
- cooldown timers
- paper cash and realized PnL

On restart, the bot restores state and continues managing existing positions/orders.

## Next Hardening Steps (recommended before production)

- Add deeper trade-level reconciliation using `get_trades()` for partial fill precision.
- Add circuit breakers (max daily loss, max orders/hour).
- Add alerts/monitoring (Discord/Telegram/Webhook).

