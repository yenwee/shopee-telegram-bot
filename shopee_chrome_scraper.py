#!/usr/bin/env python3
"""
Shopee scraper using Chrome DevTools Protocol to capture API requests
"""
import json
import logging
import subprocess
import platform
import time
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse, parse_qs
import pychrome

logger = logging.getLogger(__name__)

class ShopeeChromeScraper:
    """Scraper using Chrome DevTools Protocol to capture API requests"""
    
    def __init__(self, config_path: str = "config.json"):
        self.config = self._load_config(config_path)
        self.site = self.config.get("shopee", {}).get("site", "my")
        self.base_url = self._get_base_url(self.site)
        self.remote_port = 9222
        self.chrome_proc = None
        self.browser = None
        self.tab = None
        self.captured_requests = []
        
    def _load_config(self, config_path: str) -> dict:
        """Load configuration from JSON file"""
        try:
            with open(config_path, 'r') as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Failed to load config: {e}")
            return {}
    
    def _get_base_url(self, site: str) -> str:
        """Get base URL for the site"""
        domain_map = {
            'my': 'https://shopee.com.my',
            'sg': 'https://shopee.sg',
            'th': 'https://shopee.co.th',
            'id': 'https://shopee.co.id',
            'vn': 'https://shopee.vn',
            'ph': 'https://shopee.ph'
        }
        return domain_map.get(site, 'https://shopee.com.my')
    
    def _find_chrome(self) -> str:
        """Find Chrome binary path"""
        system = platform.system()
        if system == "Darwin":
            # Try multiple Chrome paths on macOS
            paths = [
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
                "/Applications/Chromium.app/Contents/MacOS/Chromium"
            ]
            for path in paths:
                if Path(path).exists():
                    return path
            raise FileNotFoundError("Chrome/Brave/Chromium not found on macOS")
        elif system == "Windows":
            paths = [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            ]
            for p in paths:
                if Path(p).exists():
                    return p
            raise FileNotFoundError("Chrome/Brave not found on Windows")
        elif system == "Linux":
            return "google-chrome"
        else:
            raise OSError(f"Unsupported OS: {system}")
    
    def start_chrome(self) -> bool:
        """Start Chrome in remote debugging mode"""
        try:
            chrome_path = self._find_chrome()
            logger.info(f"Starting Chrome from: {chrome_path}")
            
            # Start Chrome with remote debugging
            self.chrome_proc = subprocess.Popen([
                chrome_path,
                f"--remote-debugging-port={self.remote_port}",
                "--user-data-dir=/tmp/shopee_chrome_profile",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--start-maximized"
            ])
            
            time.sleep(5)  # Wait for Chrome to start
            
            # Connect to Chrome
            self.browser = pychrome.Browser(url=f"http://127.0.0.1:{self.remote_port}")
            tabs = self.browser.list_tab()
            if not tabs:
                # Create a new tab
                self.tab = self.browser.new_tab()
            else:
                self.tab = tabs[0]
            
            self.tab.start()
            self.tab.Network.enable()
            self.tab.Page.enable()
            
            # Set up request capture
            self._setup_request_capture()
            
            logger.info("✅ Chrome started and connected successfully")
            return True
            
        except Exception as e:
            logger.error(f"Failed to start Chrome: {e}")
            return False
    
    def _setup_request_capture(self):
        """Set up request interception for API calls"""
        self.captured_requests = []
        
        def capture_request(**kwargs):
            req = kwargs.get("request", {})
            url = req.get("url", "")
            
            # Capture relevant Shopee API requests
            if any(endpoint in url for endpoint in [
                "api/v4/shop/get_shop_tab",
                "api/v4/pdp/get_pc", 
                "api/v4/shop/search_items",
                "api/v4/shop/get_shop_detail",
                "api/v4/shop/get_shop_items",
                "api/v4/recommend/recommend"
            ]):
                logger.info(f"📡 Captured API request: {url}")
                self.captured_requests.append({
                    "url": url,
                    "method": req.get("method", "GET"),
                    "headers": req.get("headers", {}),
                    "postData": req.get("postData", "")
                })
        
        self.tab.Network.requestWillBeSent = capture_request
    
    def navigate_and_capture(self, url: str, wait_time: int = 10) -> List[Dict]:
        """Navigate to URL and capture API requests"""
        if not self.tab:
            logger.error("Chrome tab not available")
            return []
        
        try:
            logger.info(f"🌐 Navigating to: {url}")
            
            # Clear previous captures
            self.captured_requests = []
            
            # Navigate to the URL
            self.tab.Page.navigate(url=url)
            
            # Wait for page to load and XHR requests to complete
            time.sleep(wait_time)
            
            # If this is a shortened URL, we might need to wait for redirects and additional loading
            if "shp.ee" in url:
                logger.info("Shortened URL detected, waiting longer for redirects and shop data to load...")
                time.sleep(15)  # Wait longer for shop page to fully load
                
                # Try to scroll down to trigger more API calls
                try:
                    self.tab.Runtime.evaluate(expression="window.scrollTo(0, document.body.scrollHeight);")
                    time.sleep(5)
                    self.tab.Runtime.evaluate(expression="window.scrollTo(0, 0);")
                    time.sleep(5)
                except:
                    pass
            
            logger.info(f"📡 Captured {len(self.captured_requests)} API requests")
            return self.captured_requests.copy()
            
        except Exception as e:
            logger.error(f"Failed to navigate and capture: {e}")
            return []
    
    def get_cookies(self) -> str:
        """Get all cookies as a header string"""
        try:
            cookies = self.tab.Network.getAllCookies().get("cookies", [])
            return "; ".join(f"{c['name']}={c['value']}" for c in cookies)
        except Exception as e:
            logger.error(f"Failed to get cookies: {e}")
            return ""
    
    def replay_request(self, request: Dict) -> Optional[Dict]:
        """Replay a captured request using curl"""
        try:
            # Build curl command
            curl_cmd = ["curl", "-s", "-X", request["method"], request["url"]]
            
            # Add headers from captured request
            for k, v in request.get("headers", {}).items():
                if k.lower() != "cookie":  # Handle cookies separately
                    curl_cmd += ["-H", f"{k}: {v}"]
            
            # Add cookies
            cookie_header = self.get_cookies()
            if cookie_header:
                curl_cmd += ["-b", cookie_header]
            
            # Add essential headers if missing
            essential_headers = {
                "sec-fetch-site": "same-origin",
                "sec-fetch-mode": "cors",
                "sec-fetch-dest": "empty",
                "sec-gpc": "1",
                "priority": "u=1, i"
            }
            for h, v in essential_headers.items():
                curl_cmd += ["-H", f"{h}: {v}"]
            
            # Add POST data if present
            if request.get("postData"):
                curl_cmd += ["--data-raw", request["postData"]]
            
            logger.info(f"🔄 Replaying request to: {request['url']}")
            
            # Execute curl
            result = subprocess.run(curl_cmd, capture_output=True, text=True)
            
            if result.returncode == 0:
                try:
                    return json.loads(result.stdout)
                except json.JSONDecodeError:
                    logger.error("Failed to parse JSON response")
                    return None
            else:
                logger.error(f"Curl failed: {result.stderr}")
                return None
                
        except Exception as e:
            logger.error(f"Failed to replay request: {e}")
            return None
    
    def extract_shop_id_from_url(self, url: str) -> Optional[int]:
        """Extract shop ID from various URL formats"""
        try:
            # Handle different URL formats
            if "/shop/" in url:
                # Direct shop URL: https://shopee.com.my/shop/255807619
                match = re.search(r"/shop/(\d+)", url)
                if match:
                    return int(match.group(1))
            elif "/product/" in url:
                # Product URL: https://shopee.com.my/product/255807619/26286856960
                match = re.search(r"/product/(\d+)/", url)
                if match:
                    return int(match.group(1))
            elif "my.shp.ee" in url or "shp.ee" in url:
                # Shortened URL - need to follow redirect or extract from page
                logger.warning(f"Shortened URL detected: {url}")
                return None
            
            return None
        except Exception as e:
            logger.error(f"Failed to extract shop ID from {url}: {e}")
            return None
    
    def extract_product_ids_from_url(self, url: str) -> Optional[Tuple[int, int]]:
        """Extract shop_id and item_id from product URL"""
        try:
            # Product URL: https://shopee.com.my/product/255807619/26286856960
            match = re.search(r"/product/(\d+)/(\d+)", url)
            if match:
                shop_id = int(match.group(1))
                item_id = int(match.group(2))
                return shop_id, item_id
            return None
        except Exception as e:
            logger.error(f"Failed to extract product IDs from {url}: {e}")
            return None
    
    def get_shop_items(self, shop_url: str) -> List[Dict]:
        """Get shop items by navigating to shop URL and capturing API requests"""
        try:
            logger.info(f"🏪 Getting shop items from: {shop_url}")
            
            # Navigate to shop URL and capture requests
            requests = self.navigate_and_capture(shop_url)
            
            # Find shop API requests
            shop_requests = [r for r in requests if "get_shop_tab" in r["url"]]
            
            if not shop_requests:
                logger.warning("No shop API requests captured")
                return []
            
            # Replay the shop request
            shop_data = self.replay_request(shop_requests[0])
            if not shop_data:
                logger.error("Failed to get shop data")
                return []
            
            # Extract items from response
            items = self._extract_items_from_shop_data(shop_data)
            logger.info(f"✅ Found {len(items)} shop items")
            return items
            
        except Exception as e:
            logger.error(f"Failed to get shop items: {e}")
            return []
    
    def get_product_detail(self, product_url: str) -> Optional[Dict]:
        """Get product details by navigating to product URL and capturing API requests"""
        try:
            logger.info(f"📦 Getting product details from: {product_url}")
            
            # Navigate to product URL and capture requests
            requests = self.navigate_and_capture(product_url)
            
            # Find product API requests
            product_requests = [r for r in requests if "get_pc" in r["url"]]
            
            if not product_requests:
                logger.warning("No product API requests captured")
                return None
            
            # Replay the product request
            product_data = self.replay_request(product_requests[0])
            if not product_data:
                logger.error("Failed to get product data")
                return None
            
            # Extract product info from response
            product = self._extract_product_from_data(product_data)
            logger.info(f"✅ Got product details: {product.get('name', 'Unknown')}")
            return product
            
        except Exception as e:
            logger.error(f"Failed to get product details: {e}")
            return None
    
    def _extract_items_from_shop_data(self, data: Dict) -> List[Dict]:
        """Extract item information from shop API response"""
        items = []
        
        logger.debug(f"Shop data keys: {list(data.keys()) if data else 'None'}")
        
        def walk_data(obj, path=""):
            """Recursively walk through data to find items"""
            if isinstance(obj, dict):
                # Check if this looks like an item
                if ('itemid' in obj or 'item_id' in obj) and ('shopid' in obj or 'shop_id' in obj):
                    logger.debug(f"Found potential item at {path}: {list(obj.keys())}")
                    
                    # Extract price from item_card_display_price
                    price = "Unknown"
                    if 'item_card_display_price' in obj and obj['item_card_display_price']:
                        price_data = obj['item_card_display_price']
                        if isinstance(price_data, dict) and 'price' in price_data:
                            # Price is in cents, convert to currency
                            price = self._format_price(price_data['price'])
                    
                    # Extract name from item_card_displayed_asset
                    name = "Unknown"
                    if 'item_card_displayed_asset' in obj and obj['item_card_displayed_asset']:
                        asset_data = obj['item_card_displayed_asset']
                        if isinstance(asset_data, dict) and 'name' in asset_data:
                            name = asset_data['name']
                    
                    # Extract sold count from item_card_display_sold_count
                    sold = 0
                    if 'item_card_display_sold_count' in obj and obj['item_card_display_sold_count']:
                        sold_data = obj['item_card_display_sold_count']
                        if isinstance(sold_data, dict):
                            # Try different text fields
                            sold_text = sold_data.get('historical_sold_count_text') or sold_data.get('monthly_sold_count_text', '')
                            if sold_text:
                                # Extract number from text like "123 sold"
                                import re
                                match = re.search(r'(\d+)', str(sold_text))
                                if match:
                                    sold = int(match.group(1))
                            elif 'historical_sold_count' in sold_data:
                                sold = sold_data['historical_sold_count']
                    
                    item_info = {
                        'item_id': obj.get('itemid') or obj.get('item_id'),
                        'shop_id': obj.get('shopid') or obj.get('shop_id'),
                        'name': name,
                        'price': price,
                        'stock': obj.get('stock', 0),  # Stock might not be available in shop listing
                        'sold': sold,
                        'rating': obj.get('item_rating', {}).get('rating_star', 0) if isinstance(obj.get('item_rating'), dict) else 0,
                        'is_sold_out': obj.get('is_sold_out', False),
                    }
                    logger.debug(f"Extracted item: {item_info}")
                    items.append(item_info)
                
                # Continue walking
                for key, value in obj.items():
                    walk_data(value, f"{path}.{key}")
            elif isinstance(obj, list):
                for i, item in enumerate(obj):
                    walk_data(item, f"{path}[{i}]")
        
        walk_data(data)
        logger.info(f"Total items extracted: {len(items)}")
        return items
    
    def _extract_product_from_data(self, data: Dict) -> Dict:
        """Extract product information from product API response"""
        try:
            logger.debug(f"Raw product data keys: {list(data.keys()) if data else 'None'}")
            
            # Handle different response structures
            item_data = {}
            if 'data' in data and isinstance(data['data'], dict):
                if 'item' in data['data']:
                    item_data = data['data']['item']
                else:
                    # Sometimes the item data is directly in 'data'
                    item_data = data['data']
            elif 'item' in data:
                item_data = data['item']
            else:
                # Fallback: use the data directly
                item_data = data
            
            logger.debug(f"Item data keys: {list(item_data.keys()) if item_data else 'None'}")
            
            # Extract stock from various possible locations
            stock = 0
            if 'stock' in item_data:
                stock = item_data['stock']
            elif 'models' in item_data and item_data['models']:
                # Sum stock from all models/variations
                stock = sum(model.get('stock', 0) for model in item_data['models'])
            
            # Extract price
            price = "Unknown"
            if 'price_min' in item_data and 'price_max' in item_data:
                price_min = self._format_price(item_data['price_min'])
                price_max = self._format_price(item_data['price_max'])
                if price_min == price_max:
                    price = price_min
                else:
                    price = f"{price_min} - {price_max}"
            elif 'price' in item_data:
                price = self._format_price(item_data['price'])
            
            # Extract name with fallbacks
            name = item_data.get('name') or item_data.get('title') or 'Unknown'
            
            result = {
                'item_id': item_data.get('itemid') or item_data.get('item_id'),
                'shop_id': item_data.get('shopid') or item_data.get('shop_id'),
                'name': name,
                'price': price,
                'stock': stock,
                'sold': item_data.get('sold', item_data.get('historical_sold', 0)),
                'rating': item_data.get('item_rating', {}).get('rating_star', 0) if isinstance(item_data.get('item_rating'), dict) else 0,
                'description': item_data.get('description', ''),
            }
            
            logger.debug(f"Extracted product: {result}")
            return result
            
        except Exception as e:
            logger.error(f"Error extracting product data: {e}")
            logger.error(f"Data structure: {data}")
            return {}
    
    def _format_price(self, price_cents: int) -> str:
        """Format price from cents to currency string"""
        if price_cents == 0:
            return "Unknown"
        return f"RM {price_cents / 100000:.2f}"
    
    def close(self):
        """Close Chrome and clean up"""
        try:
            if self.tab:
                self.tab.stop()
            if self.chrome_proc:
                self.chrome_proc.terminate()
                self.chrome_proc.wait(timeout=5)
            logger.info("✅ Chrome closed successfully")
        except Exception as e:
            logger.error(f"Error closing Chrome: {e}")


# Async wrapper for compatibility
class AsyncShopeeChromeScraper:
    """Async wrapper for ShopeeChromeScraper"""
    
    def __init__(self, config_path: str = "config.json"):
        self.scraper = ShopeeChromeScraper(config_path)
        self.initialized = False
        self._executor = None
    
    async def initialize(self) -> bool:
        """Initialize the scraper"""
        if not self.initialized:
            import asyncio
            import concurrent.futures
            
            # Create a thread pool executor for blocking operations
            self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            loop = asyncio.get_event_loop()
            
            try:
                self.initialized = await loop.run_in_executor(self._executor, self.scraper.start_chrome)
            except Exception as e:
                logger.error(f"Failed to initialize Chrome scraper: {e}")
                self.initialized = False
                
        return self.initialized
    
    async def get_shop_items(self, shop_id: int) -> List[Dict]:
        """Get shop items from config"""
        if not self.initialized:
            await self.initialize()
        
        # Find shop URL from config
        shops = self.scraper.config.get("shopee", {}).get("shops", [])
        for shop in shops:
            if shop.get("url"):
                import asyncio
                loop = asyncio.get_event_loop()
                try:
                    return await loop.run_in_executor(
                        self._executor, 
                        self.scraper.get_shop_items, 
                        shop["url"]
                    )
                except Exception as e:
                    logger.error(f"Error getting shop items: {e}")
                    return []
        
        logger.warning("No shop URLs found in config")
        return []
    
    async def get_product_detail(self, shop_id: int, item_id: int) -> Optional[Dict]:
        """Get product details from config"""
        if not self.initialized:
            await self.initialize()
        
        # Find product URL from config
        products = self.scraper.config.get("shopee", {}).get("products", [])
        for product in products:
            if product.get("url"):
                import asyncio
                loop = asyncio.get_event_loop()
                try:
                    return await loop.run_in_executor(
                        self._executor, 
                        self.scraper.get_product_detail, 
                        product["url"]
                    )
                except Exception as e:
                    logger.error(f"Error getting product details: {e}")
                    return None
        
        logger.warning("No product URLs found in config")
        return None
    
    async def close(self):
        """Close the scraper"""
        if self.initialized:
            import asyncio
            loop = asyncio.get_event_loop()
            try:
                await loop.run_in_executor(self._executor, self.scraper.close)
            except Exception as e:
                logger.error(f"Error closing scraper: {e}")
            finally:
                if self._executor:
                    self._executor.shutdown(wait=True)
                self.initialized = False


# Test function
async def main():
    """Test the Chrome scraper with config URLs"""
    import asyncio
    
    logging.basicConfig(level=logging.INFO)
    scraper = AsyncShopeeChromeScraper()
    
    try:
        print("🚀 Starting Chrome scraper...")
        if await scraper.initialize():
            print("✅ Chrome scraper initialized!")
            
            print("\n🏪 Getting shop items...")
            shop_items = await scraper.get_shop_items(0)  # shop_id not used, gets from config
            print(f"Found {len(shop_items)} shop items")
            
            if shop_items:
                for i, item in enumerate(shop_items[:3]):
                    print(f"  {i+1}. {item.get('name', 'Unknown')[:50]}...")
                    print(f"      Price: {item.get('price', 'Unknown')}")
                    print(f"      Stock: {item.get('stock', 'Unknown')}")
            
            print("\n📦 Getting product details...")
            product = await scraper.get_product_detail(0, 0)  # IDs not used, gets from config
            if product:
                print(f"Product: {product.get('name', 'Unknown')}")
                print(f"Price: {product.get('price', 'Unknown')}")
                print(f"Stock: {product.get('stock', 'Unknown')}")
            
        else:
            print("❌ Failed to initialize Chrome scraper")
    
    except Exception as e:
        print(f"❌ Error: {e}")
    
    finally:
        await scraper.close()
        print("✅ Test completed")


if __name__ == "__main__":
    import asyncio
    asyncio.run(main()) 