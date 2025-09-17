# Shopee Listing Tracker (Telegram Bot)

A Telegram bot that monitors Shopee shops and individual products using a real browser (Chrome DevTools Protocol) to avoid automated scraping detection. It periodically reports total listings per shop, detects newly listed products, and notifies when product stock is available above a configurable threshold.

## Demo

![Bot Demo](docs/videos/BotDemo.gif)

*Bot Demo showing shop monitoring and notifications*

## Bot Information

![Bot Information](docs/images/BotInfo.png)

*Bot profile showing name, description, and available commands*

## Features

- Uses a real Chrome session via CDP (pychrome) to capture and replay Shopee API calls
- Monitors one or more shops using their URLs (including shortened `shp.ee` links)
- Monitors one or more individual product pages for stock availability
- Reports shop total listing counts on every scheduled run and highlights deltas (+added/−removed)
- Reports product stock status on every run when stock is above the configured threshold
- Baselines existing shop listings on first scan to avoid false "new item" alerts
- Telegram commands for status, manual checks, and admin management of shops/products
- Single-instance launch scripts for macOS/Linux and Windows

## Architecture Overview

- `bot.py`: Telegram bot application (python-telegram-bot job queue for scheduling). Coordinates scraping and notifications, maintains persistent state.
- `shopee_chrome_scraper.py`: CDP-based scraper that opens Chrome with remote debugging, captures relevant network requests, and replays them to fetch data reliably.
- `state.json`: Persistent state file tracking known shop items, last counts, timestamps, and last product details.
- `config.json`: Configuration for the bot, shops/products to monitor, and scheduling.

High-level flow:
1. Bot starts, opens Chrome in remote debugging mode, and requests user login to Shopee in the opened browser.
2. For shops: navigate to the shop URL, capture relevant API calls, replay and parse JSON, extract item cards, update state.
3. For products: navigate to the product URL, capture product API calls, replay to obtain stock/price, update state.
4. Notifications are sent to configured and discovered chats according to scheduling and command usage.

## Requirements

- Python 3.9+
- Google Chrome (or Brave/Chromium) installed locally
- A Telegram Bot Token

Install Python dependencies:

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Configuration

Create a `config.json` (not committed; excluded by `.gitignore`). Example:

```json
{
  "telegram": {
    "bot_token": "YOUR_TELEGRAM_BOT_TOKEN",
    "chat_ids": [123456789],
    "auto_discover_chats": true
  },
  "shopee": {
    "site": "my",
    "headless_browser": false,
    "shops": [
      { "name": "Touch n Go Card Shop", "url": "https://my.shp.ee/7NbwoL7", "alias": "TNG Shop" }
    ],
    "products": [
      { "name": "Touch 'n Go LED Card", "url": "https://shopee.com.my/product/255807619/26286856960", "alias": "TNG LED Card", "min_stock_alert": 1 }
    ]
  },
  "scheduling": {
    "check_interval_hours": 1,
    "startup_delay_seconds": 30
  },
  "http": {
    "timeout_seconds": 30,
    "retry_attempts": 3,
    "retry_delay_seconds": 5,
    "rate_limit_delay_seconds": 2
  }
}
```

Notes:
- `chat_ids` are initial recipients. If `auto_discover_chats` is true, the bot will add any chat that messages the bot to the notification list.
- `min_stock_alert`: minimum stock required to trigger product availability messages.

## Running the Bot

### macOS/Linux (single instance)

Use the single-instance starter (ensure it exists as `start_bot` and is executable):

```bash
chmod +x start_bot
./start_bot
```

This script:
- Stops the PID in `bot.pid` if still running
- Kills stray `bot.py` processes as a safety check
- Starts one bot and validates exactly one process is running

You can also run manually:

```bash
source .venv/bin/activate
python bot.py
```

### Windows (single instance)

Use:

```bat
start_bot.bat
```

This batch script mirrors the single-instance behavior on Windows, writes `bot.pid`, and validates only one `bot.py` process is running.

### Logs

- The bot writes logs to `bot.log` when started via the shell scripts.

## Telegram Commands

![Bot Commands Screenshot](docs/images/BotScreenshot.png)

*Screenshot showing the bot's command interface and responses*

- `/start` – Welcome message
- `/help` – Command list and usage notes
- `/status` – Shows monitored products and shops, with last stock counts and shop listing counts. Timestamps are in GMT+8.
- `/check` – Manual check now. Returns both shop listing status and product stock messages.
- `/ping` – Health check with next scheduled run time.
- `/addshop <shop_url> [alias]` – Admin only. Adds a shop and baselines listings without alerts.
- `/additem <product_url> [alias] [min_stock]` – Admin only. Adds a product and baselines stock.
- `/removeshop <shop_url>` – Admin only. Removes a shop from monitoring.
- `/removeitem <product_url>` – Admin only. Removes a product from monitoring.
- `/setstock <product_url> <min_stock>` – Admin only. Updates the alert threshold for a product.
- `/activechats` – Admin only. Shows active chat users (names and usernames where available).

## Scheduling and Notification Behavior

- The bot runs on an interval defined by `check_interval_hours`.
- For shops:
  - First encounter: baselines the existing listings by URL without sending "new item" alerts.
  - Every run: sends a status update with total listing count and the delta compared to the previous run.
  - If there are new items: includes up to three new item details.
- For products:
  - Every run: if stock is at or above `min_stock_alert`, sends availability.
  - The bot always includes product data in manual `/check` runs.

## State and Persistence

The bot uses `state.json` for persistence (excluded by `.gitignore`). Key contents include:
- `known_shop_items_by_url`: last seen item IDs per shop URL
- `shop_status_by_url`: last listing count and last checked time per shop URL
- `last_stock_counts`, `last_stock_updated_at`: last known product stock and timestamps
- `last_item_details`: last known product details keyed by item_id
- `discovered_chats`: list of chats discovered at runtime

If the `/status` command lacks shop counts, it will fetch once and immediately populate the state for display.

## Troubleshooting

- Multiple instances / Telegram 409 Conflict:
  - Use `start_bot` (macOS/Linux) or `start_bot.bat` (Windows) to enforce a single running instance.
  - Avoid running the bot simultaneously from multiple terminals.
- Browser fails to attach or no data captured:
  - Ensure Chrome is installed and not blocked by system policies.
  - The scraper uses port 9222 for remote debugging.
- No listing/stock messages:
  - Verify `config.json` URLs are valid and reachable when logged in.
  - Ensure you complete login in the browser window that opens on startup.

## Security and Privacy

- `config.json` contains the Telegram bot token and is excluded from version control.
- The bot stores only minimal data required for monitoring (chat IDs, shop/product URLs, counts, and timestamps). No data is shared with third parties.

## Support

If you find this project helpful, consider supporting its development:

[![Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/yenwee)

## Development

- Linting/config caches and virtual environments are excluded via `.gitignore`.
- Main entry point: `bot.py`
- Scraper: `shopee_chrome_scraper.py`

---

If you plan to contribute or extend, consider adding integration tests around the scraper and shop/product parsers, as Shopee responses and page structures may change. 