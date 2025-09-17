#!/usr/bin/env python3
"""
Shopee Telegram Bot - Monitors Shopee shops and products for changes
"""

import asyncio
import json
import logging
import os
import re
from datetime import datetime
from typing import Dict, List, Optional, Any
from urllib.parse import urlparse

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters
from telegram.error import TelegramError

# Import our browser-based scraper instead of session-based
from shopee_chrome_scraper import AsyncShopeeChromeScraper


# Configure logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)


class State:
    """Manages bot state persistence"""
    
    def __init__(self, state_file: str = "state.json"):
        self.state_file = state_file
        self.data = self._load_state()

    def _load_state(self) -> Dict:
        """Load state from file"""
        try:
            if os.path.exists(self.state_file):
                with open(self.state_file, 'r') as f:
                    data = json.load(f)
                    # Backfill missing keys for backward compatibility
                    data.setdefault("known_products", {})
                    data.setdefault("last_stock_counts", {})
                    data.setdefault("last_stock_updated_at", {})
                    data.setdefault("last_scraped_at", {})
                    data.setdefault("discovered_chats", [])
                    data.setdefault("known_shop_items", {})
                    data.setdefault("last_item_details", {})
                    data.setdefault("shop_status", {})  # shop_id -> {last_checked_at, last_item_count}
                    data.setdefault("shop_status_by_url", {})  # url -> {last_checked_at, last_item_count}
                    # URL-keyed known shop items map
                    data.setdefault("known_shop_items_by_url", {})
                    return data
        except Exception as e:
            logger.warning(f"Failed to load state: {e}")
        
        return {
            "known_products": {},
            "last_stock_counts": {},
            "last_stock_updated_at": {},
            "last_scraped_at": {},
            "discovered_chats": [],
            "known_shop_items": {},  # shop_id -> set of item_ids we've seen
            "known_shop_items_by_url": {},  # shop_url -> set of item_ids we've seen
            "last_item_details": {},  # item_id -> last known product details
            "shop_status": {},  # shop_id -> {last_checked_at, last_item_count}
            "shop_status_by_url": {}  # url -> {last_checked_at, last_item_count}
        }

    def save_state(self):
        """Save current state to file"""
        try:
            with open(self.state_file, 'w') as f:
                json.dump(self.data, f, indent=2)
        except Exception as e:
            logger.error(f"Failed to save state: {e}")

    def get_last_stock(self, product_url: str) -> Optional[int]:
        """Get last known stock count for a product"""
        return self.data.get("last_stock_counts", {}).get(product_url)

    def update_stock(self, product_url: str, stock: int):
        """Update stock count and timestamp for a product"""
        self.data.setdefault("last_stock_counts", {})[product_url] = stock
        now_iso = datetime.now().isoformat()
        self.data.setdefault("last_stock_updated_at", {})[product_url] = now_iso
        self.data.setdefault("last_scraped_at", {})[product_url] = now_iso
        self.save_state()

    def is_known_product(self, product_url: str) -> bool:
        """Check if product is already known"""
        return product_url in self.data["known_products"]

    def add_product(self, product_url: str, product_data: Dict):
        """Add a new product to known products"""
        self.data["known_products"][product_url] = {
            **product_data,
            "first_seen": datetime.now().isoformat()
        }
        self.save_state()

    def add_discovered_chat(self, chat_id: int):
        """Add a newly discovered chat ID"""
        if chat_id not in self.data["discovered_chats"]:
            self.data["discovered_chats"].append(chat_id)
            self.save_state()
            logger.info(f"Added new chat ID: {chat_id}")

    def get_all_chat_ids(self, config_chat_ids: List[int]) -> List[int]:
        """Get all chat IDs (configured + discovered)"""
        all_chats = set(config_chat_ids)
        all_chats.update(self.data["discovered_chats"])
        return list(all_chats)

    def get_known_shop_items(self, shop_id: int) -> set:
        """Get set of known item IDs for a shop"""
        return set(self.data["known_shop_items"].get(str(shop_id), []))
    
    def get_known_shop_items_by_url(self, shop_url: str) -> set:
        """Get set of known item IDs for a shop by URL"""
        return set(self.data.get("known_shop_items_by_url", {}).get(shop_url, []))
    
    def update_shop_items(self, shop_id: int, current_items: List[int]) -> List[int]:
        """Update shop items and return list of new items. On first encounter, baseline without alerting."""
        shop_id_str = str(shop_id)
        current_items_set = set(current_items)
        
        # First time: baseline and do not alert
        if shop_id_str not in self.data.get("known_shop_items", {}):
            self.data.setdefault("known_shop_items", {})[shop_id_str] = list(current_items_set)
            self.save_state()
            logger.info(f"Shop {shop_id}: initialized with {len(current_items_set)} items (baseline, no alerts)")
            return []
        
        known_items = set(self.data["known_shop_items"].get(shop_id_str, []))
        new_items = current_items_set - known_items
        self.data["known_shop_items"][shop_id_str] = list(current_items_set)
        
        if new_items:
            self.save_state()
            logger.info(f"Shop {shop_id}: Found {len(new_items)} new items")
        
        return list(new_items)
    
    def update_shop_items_by_url(self, shop_url: str, current_items: List[int]) -> List[int]:
        """URL-keyed variant to avoid shop_id extraction instability"""
        current_items_set = set(current_items)
        url_map = self.data.setdefault("known_shop_items_by_url", {})
        if shop_url not in url_map:
            url_map[shop_url] = list(current_items_set)
            self.save_state()
            logger.info(f"Shop URL {shop_url}: initialized with {len(current_items_set)} items (baseline, no alerts)")
            return []
        known_items = set(url_map.get(shop_url, []))
        new_items = current_items_set - known_items
        url_map[shop_url] = list(current_items_set)
        if new_items:
            self.save_state()
            logger.info(f"Shop URL {shop_url}: Found {len(new_items)} new items")
        return list(new_items)
    
    def get_last_item_details(self, item_id: int) -> Optional[Dict]:
        """Get last known details for an item"""
        return self.data["last_item_details"].get(str(item_id))
    
    def update_item_details(self, item_id: int, details: Dict) -> Dict[str, Any]:
        """Update item details and return changes detected"""
        item_id_str = str(item_id)
        last_details = self.data["last_item_details"].get(item_id_str, {})
        
        changes = {}
        
        # Check for stock changes
        last_stock = last_details.get("stock")
        current_stock = details.get("stock", 0)
        if last_stock is None or last_stock != current_stock:
            changes["stock"] = {"old": last_stock if last_stock is not None else 0, "new": current_stock}
        
        # No price change alerts
        
        # Update stored details
        self.data["last_item_details"][item_id_str] = details
        
        if changes:
            self.save_state()
            logger.info(f"Item {item_id}: Detected changes: {list(changes.keys())}")
        
        return changes

    def update_shop_status(self, shop_id: int, item_count: int, shop_url: Optional[str] = None):
        """Update shop last checked time and item count"""
        now_iso = datetime.now().isoformat()
        shop_id_str = str(shop_id)
        self.data.setdefault("shop_status", {})[shop_id_str] = {
            "last_checked_at": now_iso,
            "last_item_count": item_count,
        }
        if shop_url:
            self.data.setdefault("shop_status_by_url", {})[shop_url] = {
                "last_checked_at": now_iso,
                "last_item_count": item_count,
            }
        self.save_state()


def load_config() -> Dict:
    """Load configuration from file"""
    try:
        with open('config.json', 'r') as f:
            return json.load(f)
    except Exception as e:
        logger.error(f"Failed to load config: {e}")
        raise


async def send_to_all_chats(application: Application, message: str, config: Dict, state: State):
    """Send message to all configured and discovered chats"""
    chat_ids = state.get_all_chat_ids(config["telegram"]["chat_ids"])
    
    for chat_id in chat_ids:
        try:
            await application.bot.send_message(chat_id=chat_id, text=message, parse_mode='HTML')
            logger.info(f"Sent message to chat {chat_id}")
        except TelegramError as e:
            logger.error(f"Failed to send message to chat {chat_id}: {e}")


async def check_and_notify(context: ContextTypes.DEFAULT_TYPE, reply_to_chat_id=None):
    """Check shops and products and send notifications
    
    Args:
        context: Job or Update context
        reply_to_chat_id: If provided, send notifications only to this chat (for manual checks)
    """
    config = context.job.data["config"]
    state = context.job.data["state"]
    shopee_client = context.job.data["shopee_client"]
    
    logger.info("🔍 Starting product and shop check...")
    
    notifications = []
    
    # Check all configured shops for new items
    for shop_config in config["shopee"].get("shops", []):
        shop_url = shop_config["url"]
        shop_alias = shop_config.get("alias", "Unknown Shop")
        
        try:
            logger.info(f"Checking shop: {shop_alias}")
            
            # Get current shop items (wrapper uses config URLs)
            current_items = await shopee_client.get_shop_items(0)
            
            # Derive shop_id from items if not parseable from URL
            shop_id = extract_shop_id_from_url(shop_url)
            if not shop_id and current_items:
                shop_id = current_items[0].get('shop_id')
            if not current_items:
                logger.warning(f"No items found for shop {shop_alias}")
                continue
            
            # Extract item IDs
            current_item_ids = [item['item_id'] for item in current_items if item.get('item_id')]
            
            # Get previous item count for comparison from last status (URL-based)
            prev_status = state.data.get("shop_status_by_url", {}).get(shop_url, {})
            previous_count = prev_status.get("last_item_count", 0)
            current_count = len(current_item_ids)
            
            # Update URL-keyed known items and compute new IDs
            new_item_ids = state.update_shop_items_by_url(shop_url, current_item_ids)
            
            # Always send shop status report
            notification = f"🏪 <b>{shop_alias} - Status Update</b>\n\n"
            notification += f"📊 Total Products: {current_count}"
            
            # Show change in product count using persisted previous_count
            count_change = current_count - previous_count
            if previous_count == 0 and not state.data.get("known_shop_items_by_url", {}).get(shop_url):
                # True initial: baseline silently and mark as no change message
                notification += f" (initial baseline)\n"
            elif count_change > 0:
                notification += f" (+{count_change} new)\n"
            elif count_change < 0:
                notification += f" ({count_change} removed)\n"
            else:
                notification += f" (no change)\n"
            
            # Add details about new items if any
            if new_item_ids:
                notification += f"\n🆕 <b>New Items Found:</b>\n"
                # Get details for new items (cap to first 3 to avoid long messages)
                new_items_details = []
                for item_id in list(new_item_ids)[:3]:
                    item_detail = await shopee_client.get_product_detail(shop_url and 0 or 0, item_id)  # wrapper ignores ids
                    if item_detail:
                        new_items_details.append(item_detail)
                
                for item in new_items_details:
                    notification += f"📦 {item.get('name', 'Unknown')[:40]}...\n"
                    notification += f"💰 {item.get('price', 'Unknown')} | 📊 Stock: {item.get('stock', 0)}\n"
                
                if len(new_item_ids) > 3:
                    notification += f"... and {len(new_item_ids) - 3} more new items\n"
            
            notifications.append(notification)
            
            # Persist current count for next comparison
            state.update_shop_status(shop_id or 0, current_count, shop_url)
            
            logger.info(f"✅ {shop_alias}: {current_count} items (was {previous_count}), {len(new_item_ids)} new")
            
        except Exception as e:
            logger.error(f"Error checking shop {shop_alias}: {e}")
    
    # Check all configured individual products
    for product_config in config["shopee"]["products"]:
        product_url = product_config["url"]
        product_alias = product_config.get("alias", "Unknown Product")
        min_stock_alert = product_config.get("min_stock_alert", 0)
        
        try:
            logger.info(f"Checking product: {product_alias}")
            
            # Extract IDs from URL
            shop_id, item_id = extract_ids_from_url(product_url)
            if not shop_id or not item_id:
                logger.warning(f"Could not extract IDs from {product_url}")
                continue
            
            # Get current product details
            product_data = await shopee_client.get_product_detail(shop_id, item_id)
            
            if not product_data:
                logger.warning(f"Failed to get data for {product_alias}")
                continue
            
            # Check for changes
            changes = state.update_item_details(item_id, product_data)
            current_stock = product_data.get('stock', 0)
            
            # Update simple last_stock map for /status
            state.update_stock(product_url, current_stock)
            
            # Check if this is a new product being monitored
            last_details = state.get_last_item_details(item_id)
            if not last_details:
                notifications.append(
                    f"🆕 <b>New Product Monitored</b>\n"
                    f"📦 {product_alias}\n"
                    f"📊 Current Stock: {current_stock}\n"
                    f"💰 Price: {product_data.get('price', 'Unknown')}\n"
                    f"🏪 Item ID: {item_id}"
                )
            
            # Alert on availability (>= min_stock)
            elif current_stock >= min_stock_alert and min_stock_alert > 0:
                notifications.append(
                    f"🔔 <b>Stock Available</b>\n"
                    f"📦 {product_alias}\n"
                    f"📊 Stock: {current_stock}\n"
                    f"💰 Price: {product_data.get('price', 'Unknown')}"
                )
            

            
            # Check for low stock alert
            if min_stock_alert > 0 and current_stock <= min_stock_alert and current_stock > 0:
                last_stock = last_details.get('stock', 0) if last_details else 0
                if last_stock > min_stock_alert:
                    notifications.append(
                        f"⚠️ <b>Low Stock Alert</b>\n"
                        f"📦 {product_alias}\n"
                        f"📊 Only {current_stock} left in stock!\n"
                        f"💰 Price: {product_data.get('price', 'Unknown')}"
                    )
            
            # Check for out of stock
            if current_stock == 0:
                last_stock = last_details.get('stock', 0) if last_details else 0
                if last_stock > 0:
                    notifications.append(
                        f"❌ <b>Out of Stock</b>\n"
                        f"📦 {product_alias}\n"
                        f"📊 Product is now out of stock\n"
                        f"💰 Price: {product_data.get('price', 'Unknown')}"
                    )
            
            logger.info(f"✅ {product_alias}: Stock = {current_stock}")
            
        except Exception as e:
            logger.error(f"Error checking product {product_alias}: {e}")
            notifications.append(
                f"❌ <b>Monitoring Error</b>\n"
                f"📦 {product_alias}\n"
                f"🚫 Failed to check product: {str(e)}"
            )
    
    # Send all notifications
    if reply_to_chat_id:
        # Manual check - send only to requesting chat
        for notification in notifications:
            try:
                await context.application.bot.send_message(
                    chat_id=reply_to_chat_id, 
                    text=notification, 
                    parse_mode='HTML'
                )
                logger.info(f"Sent manual check result to chat {reply_to_chat_id}")
            except TelegramError as e:
                logger.error(f"Failed to send manual check result to chat {reply_to_chat_id}: {e}")
    else:
        # Scheduled check - send to all chats
        for notification in notifications:
            await send_to_all_chats(context.application, notification, config, state)
    
    if notifications:
        logger.info(f"📤 Sent {len(notifications)} notifications")
    else:
        logger.info("✅ Check completed - no changes to report")


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /start command"""
    welcome_message = (
        "🤖 *Welcome to Shopee Telegram Bot!*\n\n"
        "I monitor Shopee products and notify you about stock changes.\n\n"
        "*Available Commands:*\n"
        "/start - Show this welcome message\n"
        "/help - Show available commands\n"
        "/status - Check bot status and monitoring info\n"
        "/check - Force check products now\n\n"
        "I'll automatically check for updates every hour and notify you of any changes! 🔔"
    )
    await update.message.reply_text(welcome_message, parse_mode="Markdown")


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /help command"""
    help_message = (
        "🤖 Shopee Telegram Bot Help\n\n"
        "Basic Commands:\n"
        "/start - Welcome message\n"
        "/help - Show this help\n"
        "/status - Show monitored shops/products, stock counts, last checked times\n"
        "/check - Force an immediate manual check (results sent only to you)\n"
        "/ping - Quick health check\n\n"
        "Management Commands (Admin only):\n"
        "/addshop <shop_url> [alias] - Add a shop to monitor\n"
        "/additem <product_url> [alias] [min_stock] - Add a product to monitor\n"
        "/removeshop <shop_url_or_alias> - Stop monitoring a shop\n"
        "/removeitem <product_url_or_alias> - Stop monitoring a product\n"
        "/setstock <product_url_or_alias> <min_stock> - Change stock alert threshold\n"
        "/activechats - Show all active chat users\n\n"
        "Examples:\n"
        "• /addshop https://my.shp.ee/7NbwoL7 TNG Shop\n"
        "• /additem https://shopee.com.my/product/255807619/26286856960 TNG LED Card 1\n"
        "• /setstock TNG LED Card 5\n"
        "• /removeshop TNG Shop\n\n"
        "Automatic Notifications:\n"
        "• Stock alerts: Sent to all chats whenever stock >= min_stock_alert (default: 1)\n"
        "• New shop items: Only truly new items trigger alerts (existing items are baselined on first run)\n"
        "• Manual checks: Results sent only to the requesting chat\n"
        "• Scheduled checks: Results broadcast to all configured + discovered chats\n\n"
        "Admin Access:\n"
        "Users Wee and Bill (if found in chats) plus configured chat_ids have admin privileges"
    )
    await update.message.reply_text(help_message)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle regular text messages"""
    await update.message.reply_text(
        "👋 Hi! I'm your Shopee monitoring bot.\n\n"
        "Use /help to see available commands or /status to check what I'm monitoring."
    )



async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /status command"""
    try:
        config = context.bot_data["config"]
        state = context.bot_data["state"]
        shopee_client = context.bot_data["shopee_client"]
        
        # Auto-discover this chat if enabled
        if config["telegram"].get("auto_discover_chats", False):
            state.add_discovered_chat(update.effective_chat.id)
        
        status_message = "📊 <b>Shopee Bot Status</b>\n\n"
        
        # Show monitored products
        status_message += f"📦 <b>Monitored Products:</b> {len(config['shopee']['products'])}\n"
        
        for product_config in config["shopee"]["products"]:
            alias = product_config.get("alias", "Unknown")
            last_stock = state.get_last_stock(product_config["url"])
            last_updated = state.data.get("last_stock_updated_at", {}).get(product_config["url"]) if last_stock is not None else None
            stock_text = str(last_stock) if last_stock is not None else "Unknown"
            updated_text = f" (updated {last_updated})" if last_updated else ""
            status_message += f"   • {alias}: {stock_text} in stock{updated_text}\n"
        
        # Show monitored shops
        shops = config["shopee"].get("shops", [])
        status_message += f"\n🏪 <b>Monitored Shops:</b> {len(shops)}\n"
        for shop in shops:
            shop_alias = shop.get("alias", shop.get("name", "Shop"))
            shop_url = shop["url"]
            shop_id = extract_shop_id_from_url(shop_url) or 0
            # Prefer URL-based status if available
            shop_state = state.data.get("shop_status_by_url", {}).get(shop_url) or state.data.get("shop_status", {}).get(str(shop_id), {})
            last_checked = shop_state.get("last_checked_at")
            last_count = shop_state.get("last_item_count")

            # Fallback: fetch now if missing
            if last_count is None:
                try:
                    items_now = await context.bot_data["shopee_client"].get_shop_items(0)
                    count_now = len(items_now)
                    # derive shop_id from items if needed
                    sid = shop_id
                    if not sid and items_now:
                        sid = items_now[0].get('shop_id')
                    state.update_shop_status(sid or 0, count_now, shop_url)
                    last_count = count_now
                    last_checked = state.data.get("shop_status_by_url", {}).get(shop_url, {}).get("last_checked_at")
                except Exception:
                    pass

            # Convert last_checked to GMT+8 if present
            if last_checked:
                from datetime import datetime, timedelta
                try:
                    dt = datetime.fromisoformat(last_checked)
                    last_checked = (dt + timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S') + " GMT+8"
                except Exception:
                    pass
            meta = []
            if last_count is not None:
                meta.append(f"items={last_count}")
            if last_checked:
                meta.append(f"checked={last_checked}")
            meta_text = f" ({', '.join(meta)})" if meta else ""
            status_message += f"   • {shop_alias}{meta_text}\n"
        
        # Show chat info
        all_chats = state.get_all_chat_ids(config["telegram"]["chat_ids"])
        status_message += f"\n💬 <b>Active Chats:</b> {len(all_chats)}\n"
        
        # Show next check time
        jobs = context.job_queue.get_jobs_by_name("product_check")
        if jobs:
            next_run = jobs[0].next_t
            if next_run:
                from datetime import timedelta
                local_run = next_run + timedelta(hours=8)
                status_message += f"\n⏰ <b>Next Check:</b> {local_run.strftime('%Y-%m-%d %H:%M:%S')} GMT+8"
        
        await update.message.reply_text(status_message, parse_mode='HTML')
        
    except Exception as e:
        logger.error(f"Status command error: {e}")
        await update.message.reply_text("❌ Error getting status")


async def check_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /check command - manual check"""
    try:
        config = context.bot_data["config"]
        state = context.bot_data["state"]
        
        # Auto-discover this chat if enabled
        if config["telegram"].get("auto_discover_chats", False):
            state.add_discovered_chat(update.effective_chat.id)
        
        await update.message.reply_text("🔍 Running manual product check...")
        
        # Create a temporary job context for the check
        job_context = type('JobContext', (), {
            'job': type('Job', (), {
                'data': {
                    "config": config,
                    "state": state,
                    "shopee_client": context.bot_data["shopee_client"]
                }
            })(),
            'application': context.application
        })()
        
        await check_and_notify(job_context, reply_to_chat_id=update.effective_chat.id)
        
    except Exception as e:
        logger.error(f"Check command error: {e}")
        await update.message.reply_text("❌ Error running manual check")


async def addshop_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/addshop <shop_url> [alias] — add a shop to monitor and baseline items"""
    try:
        if not context.args:
            await update.message.reply_text("Usage: /addshop <shop_url> [alias]")
            return
        shop_url = context.args[0].strip()
        alias = " ".join(context.args[1:]).strip() if len(context.args) > 1 else None
        
        config = context.bot_data["config"]
        state = context.bot_data["state"]
        shopee_client = context.bot_data["shopee_client"]
        
        # Append to config.json
        import json
        with open('config.json','r') as f:
            cfg = json.load(f)
        shops = cfg.setdefault('shopee', {}).setdefault('shops', [])
        if any(s.get('url') == shop_url for s in shops):
            await update.message.reply_text("⚠️ Shop already exists in configuration")
            return
        name = alias or f"Shop {len(shops)+1}"
        shops.append({"name": name, "url": shop_url, "alias": alias or name})
        with open('config.json','w') as f:
            json.dump(cfg, f, indent=2)
        
        # Update live config in memory
        config['shopee']['shops'] = shops
        
        # Baseline known items (no alerts)
        shop_id = extract_shop_id_from_url(shop_url)
        if shop_id:
            items = await shopee_client.get_shop_items(shop_id)
            current_item_ids = [item.get('item_id') for item in items if item.get('item_id')]
            state.update_shop_items(shop_id, current_item_ids)  # first-time baseline returns []
            state.update_shop_status(shop_id, len(current_item_ids), shop_url)
        
        await update.message.reply_text(f"✅ Added shop: {name}\n🔗 {shop_url}\n📦 Baseline items: {len(current_item_ids) if shop_id else 0}")
    except Exception as e:
        logger.error(f"addshop error: {e}")
        await update.message.reply_text(f"❌ Failed to add shop: {e}")


async def additem_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/additem <product_url> [alias] [min_stock] — add a product to monitor and baseline stock"""
    try:
        if not context.args:
            await update.message.reply_text("Usage: /additem <product_url> [alias] [min_stock]")
            return
        product_url = context.args[0].strip()
        alias = None
        min_stock = 1
        if len(context.args) >= 2:
            alias = context.args[1]
        if len(context.args) >= 3:
            try:
                min_stock = int(context.args[2])
            except:
                min_stock = 1
        
        config = context.bot_data["config"]
        state = context.bot_data["state"]
        shopee_client = context.bot_data["shopee_client"]
        
        # Append to config.json
        import json
        with open('config.json','r') as f:
            cfg = json.load(f)
        products = cfg.setdefault('shopee', {}).setdefault('products', [])
        if any(p.get('url') == product_url for p in products):
            await update.message.reply_text("⚠️ Product already exists in configuration")
            return
        # Determine default alias from URL
        default_alias = alias or "Product"
        products.append({
            "name": default_alias,
            "url": product_url,
            "alias": default_alias,
            "min_stock_alert": min_stock
        })
        with open('config.json','w') as f:
            json.dump(cfg, f, indent=2)
        
        # Update live config
        config['shopee']['products'] = products
        
        # Baseline stock via detail fetch
        shop_id, item_id = extract_ids_from_url(product_url)
        baseline_stock = None
        if shop_id and item_id:
            details = await shopee_client.get_product_detail(shop_id, item_id)
            if details:
                baseline_stock = details.get('stock', 0)
                state.update_stock(product_url, baseline_stock)
                state.data.setdefault('last_item_details', {})[default_alias] = details
                state.save_state()
        
        msg = f"✅ Added product: {default_alias}\n🔗 {product_url}"
        if baseline_stock is not None:
            msg += f"\n📊 Baseline stock: {baseline_stock}"
        await update.message.reply_text(msg)
    except Exception as e:
        logger.error(f"additem error: {e}")
        await update.message.reply_text(f"❌ Failed to add product: {e}")


def extract_shop_id_from_url(url: str) -> Optional[int]:
    """Extract shop_id from a Shopee URL"""
    try:
        # Handle different URL formats
        if '/shop/' in url:
            # Format: /shop/shop_id
            parts = url.split('/shop/')[-1].split('/')[0]
            return int(parts)
        elif '.i.' in url:
            # Format: /Product-Name-i.shop_id.item_id
            match = re.search(r'\.i\.(\d+)\.(\d+)', url)
            if match:
                return int(match.group(1))
    except (ValueError, AttributeError) as e:
        logger.debug(f"Error extracting shop_id from URL {url}: {e}")
    return None


def extract_ids_from_url(url: str) -> tuple[Optional[int], Optional[int]]:
    """Extract shop_id and item_id from a Shopee URL"""
    try:
        # Handle different URL formats
        if '/product/' in url:
            # Format: /product/shop_id/item_id
            parts = url.split('/product/')[-1].split('/')
            if len(parts) >= 2:
                return int(parts[0]), int(parts[1])
        elif '.i.' in url:
            # Format: /Product-Name-i.shop_id.item_id
            match = re.search(r'\.i\.(\d+)\.(\d+)', url)
            if match:
                return int(match.group(1)), int(match.group(2))
    except (ValueError, AttributeError) as e:
        logger.debug(f"Error extracting IDs from URL {url}: {e}")
    return None, None


def build_clients(config: Dict) -> tuple:
    """Build Shopee client and state manager"""
    # Initialize Chrome-based Shopee client
    shopee_client = AsyncShopeeChromeScraper(config_path="config.json")
    
    # Initialize state manager
    state = State()
    
    return shopee_client, state


def is_admin(config: Dict, chat_id: int) -> bool:
    admins = set(config["telegram"].get("chat_ids", []))
    # Optionally support discovered admin names in future
    return chat_id in admins


async def ping_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Quick health check"""
    config = context.bot_data["config"]
    state = context.bot_data["state"]
    shopee_client = context.bot_data["shopee_client"]
    jobs = context.job_queue.get_jobs_by_name("product_check")
    next_run_text = "Unknown"
    if jobs and jobs[0].next_t:
        from datetime import timedelta
        local_run = jobs[0].next_t + timedelta(hours=8)
        next_run_text = f"{local_run.strftime('%Y-%m-%d %H:%M:%S')} GMT+8"
    await update.message.reply_text(
        "🏓 Pong!\n\n"
        f"Scraper: {'✅' if shopee_client is not None else '❌'}\n"
        f"Monitored shops: {len(config['shopee'].get('shops', []))}\n"
        f"Monitored products: {len(config['shopee'].get('products', []))}\n"
        f"Next check: {next_run_text}"
    )


async def removeshop_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/removeshop <shop_url> — remove a shop from monitoring"""
    config = context.bot_data["config"]
    if not is_admin(config, update.effective_chat.id):
        await update.message.reply_text("❌ Admin only command")
        return
    if not context.args:
        await update.message.reply_text("Usage: /removeshop <shop_url>")
        return
    shop_url = context.args[0].strip()
    import json
    with open('config.json','r') as f:
        cfg = json.load(f)
    shops = cfg.setdefault('shopee', {}).setdefault('shops', [])
    before = len(shops)
    shops = [s for s in shops if s.get('url') != shop_url]
    cfg['shopee']['shops'] = shops
    with open('config.json','w') as f:
        json.dump(cfg, f, indent=2)
    # update live config
    config['shopee']['shops'] = shops
    removed = before - len(shops)
    await update.message.reply_text("✅ Removed" if removed else "ℹ️ Shop not found")


async def removeitem_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/removeitem <product_url> — remove a product from monitoring"""
    config = context.bot_data["config"]
    if not is_admin(config, update.effective_chat.id):
        await update.message.reply_text("❌ Admin only command")
        return
    if not context.args:
        await update.message.reply_text("Usage: /removeitem <product_url>")
        return
    product_url = context.args[0].strip()
    import json
    with open('config.json','r') as f:
        cfg = json.load(f)
    products = cfg.setdefault('shopee', {}).setdefault('products', [])
    before = len(products)
    products = [p for p in products if p.get('url') != product_url]
    cfg['shopee']['products'] = products
    with open('config.json','w') as f:
        json.dump(cfg, f, indent=2)
    config['shopee']['products'] = products
    removed = before - len(products)
    await update.message.reply_text("✅ Removed" if removed else "ℹ️ Product not found")


async def setstock_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/setstock <product_url> <min_stock> — set alert threshold"""
    config = context.bot_data["config"]
    if not is_admin(config, update.effective_chat.id):
        await update.message.reply_text("❌ Admin only command")
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /setstock <product_url> <min_stock>")
        return
    product_url = context.args[0].strip()
    try:
        min_stock = int(context.args[1])
    except:
        await update.message.reply_text("❌ min_stock must be an integer")
        return
    import json
    with open('config.json','r') as f:
        cfg = json.load(f)
    products = cfg.setdefault('shopee', {}).setdefault('products', [])
    updated = False
    for p in products:
        if p.get('url') == product_url:
            p['min_stock_alert'] = min_stock
            updated = True
            break
    if updated:
        with open('config.json','w') as f:
            json.dump(cfg, f, indent=2)
        config['shopee']['products'] = products
        await update.message.reply_text(f"✅ Updated min_stock_alert to {min_stock}")
    else:
        await update.message.reply_text("ℹ️ Product not found")


async def activechats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """List active chats known to the bot"""
    if not is_admin(update.effective_user):
        await update.message.reply_text("❌ Admin access required")
        return
        
    config = context.bot_data["config"]
    state = context.bot_data["state"]
    chats = state.get_all_chat_ids(config["telegram"].get("chat_ids", []))
    if not chats:
        await update.message.reply_text("No active chats yet")
        return
        
    lines = ["💬 Active Chats:"]
    for cid in chats:
        try:
            # Try to get chat information from Telegram API
            chat = await context.bot.get_chat(cid)
            if chat.type == "private":
                # Private chat - show user info
                name_parts = []
                if chat.first_name:
                    name_parts.append(chat.first_name)
                if chat.last_name:
                    name_parts.append(chat.last_name)
                full_name = " ".join(name_parts) if name_parts else "Unknown"
                
                username = f"@{chat.username}" if chat.username else "No username"
                lines.append(f"• {full_name} ({username}) - ID: {cid}")
            else:
                # Group chat
                chat_title = chat.title if chat.title else "Unknown Group"
                lines.append(f"• {chat_title} (Group) - ID: {cid}")
        except Exception as e:
            # If we can't get chat info, just show the ID
            lines.append(f"• ID: {cid} (info unavailable)")
    
    await update.message.reply_text("\n".join(lines))


def main():
    """Synchronous main that lets PTB manage the event loop"""
    # Load configuration
    config = load_config()

    # Build clients (async client, but we'll initialize it in the app loop)
    shopee_client, state = build_clients(config)



    # Define startup task to init scraper and announce
    async def on_startup(app: Application):
        logger.info("🌐 Initializing browser scraper...")
        logger.info("📋 A browser window will open for you to log in to Shopee")
        logger.info("⏳ Please complete the login process in the browser")
        logger.info("💡 The browser will stay open to maintain your session")
        logger.info("🔐 Log in with your Shopee account, then the bot will continue automatically")

        if not await shopee_client.initialize():
            logger.error("Failed to initialize browser scraper")
            return

        logger.info("✅ Browser scraper initialized successfully!")

        # Send startup notification
        for chat_id in config["telegram"]["chat_ids"]:
            try:
                await app.bot.send_message(
                    chat_id=chat_id,
                    text=(
                        "🤖 *Shopee Telegram Bot Started!*\n\n"
                        f"📅 Check interval: {config['scheduling']['check_interval_hours']} hour(s)\n"
                        f"🏪 Monitoring {len(config.get('shopee', {}).get('shops', []))} shops\n"
                        f"📦 Monitoring {len(config.get('shopee', {}).get('products', []))} products\n\n"
                        f"⏰ First automatic check will start in {config['scheduling']['startup_delay_seconds']} seconds\n\n"
                        "Use /help to see available commands.\n"
                        "Bot is now running and waiting for your messages! 🎉"
                    ),
                    parse_mode="Markdown"
                )
            except Exception as e:
                logger.error(f"Failed to send startup message to {chat_id}: {e}")

        # Schedule periodic job after initialization
        async def periodic_job(ctx):
            # Create proper context with job data for check_and_notify
            ctx.job.data = {
                "config": config,
                "state": state, 
                "shopee_client": shopee_client
            }
            await check_and_notify(ctx)

        app.job_queue.run_repeating(
            periodic_job,
            interval=config["scheduling"]["check_interval_hours"] * 3600,
            first=config["scheduling"]["startup_delay_seconds"],
            name="product_check"
        )

        logger.info("🤖 Shopee Telegram Bot started!")
        logger.info(f"📅 Check interval: {config['scheduling']['check_interval_hours']} hours")
        logger.info(f"⏰ First check in: {config['scheduling']['startup_delay_seconds']} seconds")
        logger.info(f"🏪 Monitoring {len(config.get('shopee', {}).get('shops', []))} shops")
        logger.info(f"📦 Monitoring {len(config.get('shopee', {}).get('products', []))} individual products")

    # Create application and register handlers once
    application = Application.builder().token(config["telegram"]["bot_token"]).post_init(on_startup).build()

    # Store shared objects
    application.bot_data["shopee_client"] = shopee_client
    application.bot_data["state"] = state
    application.bot_data["config"] = config

    # Add handlers
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("status", status_command))
    application.add_handler(CommandHandler("check", check_command))
    application.add_handler(CommandHandler("addshop", addshop_command))
    application.add_handler(CommandHandler("additem", additem_command))
    application.add_handler(CommandHandler("ping", ping_command))
    application.add_handler(CommandHandler("removeshop", removeshop_command))
    application.add_handler(CommandHandler("removeitem", removeitem_command))
    application.add_handler(CommandHandler("setstock", setstock_command))
    application.add_handler(CommandHandler("activechats", activechats_command))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))


    # Run (PTB manages the event loop). post_init is set on builder above
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True
    )


if __name__ == "__main__":
    # Let PTB manage the event loop; no asyncio.run here
    main() 