#!/usr/bin/env python3
"""
Adurite Deal Monitor
Scrapes https://adurite.com/ for deals under specified rate thresholds
Detects payment methods via SVG icons on each listing card
Sends alerts to Discord webhook
"""

import json
import time
import re
import requests
from datetime import datetime, timezone
from typing import List, Dict, Optional
import sys
import os

from selenium import webdriver
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException,
    NoSuchElementException,
    StaleElementReferenceException,
    WebDriverException,
)

try:
    from webdriver_manager.chrome import ChromeDriverManager
except ImportError:
    ChromeDriverManager = None


# ---------------------------------------------------------------------------
# Payment-method icon signatures (from the SVGs on each listing card)
# ---------------------------------------------------------------------------
PAYPAL_IDENTIFIERS = ["fa-paypal", 'data-icon="paypal"']
APPLEPAY_VIEWBOX = "0 0 28 12"
CARD_PATH_PREFIX = "M64 32C28.7"


class AduriteMonitor:
    def __init__(self, config_path: str = "config.json"):
        """Initialize the monitor with configuration"""
        self.config = self.load_config(config_path)
        self.base_url = "https://adurite.com"
        self.session = requests.Session()  # kept for webhook calls
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        })
        self.seen_deals = set()
        self.driver: Optional[webdriver.Chrome] = None

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------
    def load_config(self, config_path: str) -> dict:
        """Load configuration from JSON file"""
        try:
            with open(config_path, "r") as f:
                config = json.load(f)
            print("✓ Configuration loaded successfully")
            print(f"  Max rate: {config['max_rate']} per 1k")
            print(f"  Payment methods: {', '.join(config['payment_methods'])}")
            if config.get("min_value"):
                print(f"  Min value: {config['min_value']}")
            if config.get("max_value"):
                print(f"  Max value: {config['max_value']}")
            if config.get("discord_webhook_url"):
                print("  Discord webhook: Configured ✓")
            else:
                print("  Discord webhook: Not configured (console only)")
            print(f"  Check interval: {config['check_interval']}s")
            print(f"  Headless mode: {config.get('headless', True)}")
            return config
        except FileNotFoundError:
            print(f"✗ Config file not found: {config_path}")
            sys.exit(1)
        except json.JSONDecodeError:
            print("✗ Invalid JSON in config file")
            sys.exit(1)

    # ------------------------------------------------------------------
    # Browser setup / teardown
    # ------------------------------------------------------------------
    def setup_browser(self):
        """Launch Chrome (headless or visible) via Selenium"""
        print("\n⏳ Launching Chrome browser...")
        options = ChromeOptions()

        if self.config.get("headless", True):
            options.add_argument("--headless=new")

        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--window-size=1920,1080")
        options.add_argument(
            "--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
        # Suppress noisy logs
        options.add_argument("--log-level=3")
        options.add_experimental_option("excludeSwitches", ["enable-logging"])

        # Stealth settings to avoid detection
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option('useAutomationExtension', False)
        options.add_experimental_option("detach", True)

        try:
            if ChromeDriverManager is not None:
                service = ChromeService(ChromeDriverManager().install())
                self.driver = webdriver.Chrome(service=service, options=options)
            else:
                # Fall back to system chromedriver
                self.driver = webdriver.Chrome(options=options)
            
            # Execute CDP commands to prevent detection
            self.driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
                "source": """
                    Object.defineProperty(navigator, 'webdriver', {
                        get: () => undefined
                    })
                """
            })
            
            print("✓ Chrome launched successfully")
        except WebDriverException as exc:
            print(f"✗ Failed to launch Chrome: {exc}")
            sys.exit(1)

    def teardown_browser(self):
        """Quit the browser cleanly"""
        if self.driver:
            try:
                self.driver.quit()
            except Exception:
                pass
            self.driver = None

    # ------------------------------------------------------------------
    # Page loading
    # ------------------------------------------------------------------
    def load_page(self, max_wait: int = 30) -> bool:
        """Navigate to the market page and wait for listings to appear"""
        try:
            self.driver.get(self.base_url)

            # Wait for the item grid to contain at least one child element
            WebDriverWait(self.driver, max_wait).until(
                lambda d: len(
                    d.find_elements(By.CSS_SELECTOR, "div.grid_root__8niFy > *")
                )
                > 0
            )
            return True
        except TimeoutException:
            print("✗ Timed out waiting for listings to load")
            try:
                title = self.driver.title
                print(f"  Current page title: '{title}'")
                if "Just a moment" in title or "Cloudflare" in title:
                    print("  ⚠️ CLOUDFLARE BLOCK DETECTED")
                    print("  Try setting 'headless': false in config.json to solve the captcha manually.")
            except Exception:
                pass
            return False
        except WebDriverException as exc:
            print(f"✗ Browser error loading page: {exc}")
            return False

    def refresh_page(self, max_wait: int = 15) -> bool:
        """Refresh and wait for listings to re-appear"""
        try:
            self.driver.refresh()

            WebDriverWait(self.driver, max_wait).until(
                lambda d: len(
                    d.find_elements(By.CSS_SELECTOR, "div.grid_root__8niFy > *")
                )
                > 0
            )
            return True
        except TimeoutException:
            print("✗ Timed out waiting for listings after refresh")
            return False
        except WebDriverException as exc:
            print(f"✗ Browser error refreshing page: {exc}")
            return False

    # ------------------------------------------------------------------
    # Payment method detection (icon-based)
    # ------------------------------------------------------------------
    @staticmethod
    def detect_payment_method(card_element) -> str:
        """
        Detect the payment method from a listing card's SVG icon.

        Returns one of: 'paypal', 'card', 'apple_pay', or 'unknown'.
        """
        try:
            outer_html = card_element.get_attribute("innerHTML")
        except StaleElementReferenceException:
            return "unknown"

        if not outer_html:
            return "unknown"

        # PayPal — FontAwesome icon
        for sig in PAYPAL_IDENTIFIERS:
            if sig in outer_html:
                return "paypal"

        # Apple Pay — unique viewBox
        if APPLEPAY_VIEWBOX in outer_html:
            return "apple_pay"

        # Card — credit-card path
        if CARD_PATH_PREFIX in outer_html:
            return "card"

        return "unknown"

    # ------------------------------------------------------------------
    # Scraping item cards
    # ------------------------------------------------------------------
    def _parse_number(self, text: str) -> float:
        """
        Parse a number from text that may include currency symbols,
        commas, 'k' suffix, etc.  Examples:
            "$12.50"  -> 12.50
            "€12.50"  -> 12.50
            "12,500"  -> 12500
            "12.5k"   -> 12500
            "10K"     -> 10000
        """
        if not text:
            return 0.0
        cleaned = re.sub(r"[^\d.,kK]", "", text.strip())
        if not cleaned:
            return 0.0

        # Handle 'k' / 'K' suffix
        multiplier = 1
        if cleaned[-1] in ("k", "K"):
            multiplier = 1000
            cleaned = cleaned[:-1]

        # Handle European formatting (comma as decimal)
        if "," in cleaned and "." in cleaned:
            # 12,500.00 style
            cleaned = cleaned.replace(",", "")
        elif "," in cleaned:
            # Could be 12,500 or 12,50
            parts = cleaned.split(",")
            if len(parts[-1]) == 3:
                cleaned = cleaned.replace(",", "")
            else:
                cleaned = cleaned.replace(",", ".")

        try:
            return float(cleaned) * multiplier
        except ValueError:
            return 0.0

    def scrape_item_cards(self) -> List[Dict]:
        """
        Parse every item card inside the grid and return structured data.

        Card DOM varies, so we try several heuristics to locate
        name, price, RAP/value, and rate inside each card.
        """
        listings: List[Dict] = []

        if not self.driver:
            return listings

        try:
            grid = self.driver.find_elements(By.CSS_SELECTOR, "div.grid_root__8niFy > *")
            if not grid:
                return listings

            for card in grid:
                try:
                    data = self._parse_single_card(card)
                    if data:
                        listings.append(data)
                except StaleElementReferenceException:
                    continue
                except Exception:
                    continue
        except Exception:
            pass

        return listings

    def _parse_single_card(self, card) -> Optional[Dict]:
        """Extract listing data from a single card element."""
        inner = card.get_attribute("innerHTML") or ""
        text = card.text or ""

        if not text.strip():
            return None

        # Payment method from icon
        payment_method = self.detect_payment_method(card)

        # Try to find a link to the item page for the item ID / URL
        item_url = ""
        item_id = ""
        try:
            link_el = card.find_element(By.TAG_NAME, "a")
            item_url = link_el.get_attribute("href") or ""
            # Extract item id from URL patterns like /item/12345 or /listing/12345
            id_match = re.search(r"/(?:item|listing|limiteds)/(\d+)", item_url)
            if id_match:
                item_id = id_match.group(1)
        except NoSuchElementException:
            pass

        # Try to find the item thumbnail for the Roblox asset ID
        roblox_asset_id = ""
        try:
            img_els = card.find_elements(By.TAG_NAME, "img")
            for img in img_els:
                src = img.get_attribute("src") or ""
                asset_match = re.search(r"assetId[=](\d+)", src)
                if asset_match:
                    roblox_asset_id = asset_match.group(1)
                    break
        except Exception:
            pass

        # ---- Extract text fields ----
        lines = [ln.strip() for ln in text.split("\n") if ln.strip()]

        item_name = ""
        price = 0.0
        rap = 0.0
        value = 0.0
        rate = 0.0

        for i, line in enumerate(lines):
            lower = line.lower()

            # Price line (starts with currency symbol or contains $/€/£)
            if re.match(r"^[\$€£A¥C]", line) or re.match(r"^\d+[\.,]\d{2}$", line):
                if price == 0.0:
                    price = self._parse_number(line)
                continue

            # RAP line
            if "rap" in lower:
                nums = re.findall(r"[\d.,kK]+", line)
                if nums:
                    rap = self._parse_number(nums[-1])
                continue

            # Value line
            if "value" in lower and "overpay" not in lower:
                nums = re.findall(r"[\d.,kK]+", line)
                if nums:
                    value = self._parse_number(nums[-1])
                continue

            # Rate line
            if "rate" in lower or "/1k" in lower or "per 1k" in lower:
                nums = re.findall(r"[\d.,]+", line)
                if nums:
                    rate = self._parse_number(nums[0])
                continue

            # If we haven't found the name yet and this line looks like text
            if not item_name and not re.match(r"^[\d$€£]", line) and len(line) > 1:
                item_name = line

        # If we still don't have a name, grab the first line
        if not item_name and lines:
            item_name = lines[0]

        # If rate was parsed from the card directly, great.
        # Otherwise compute it from price / rap (or value).
        rap_or_value = rap if rap > 0 else value
        if rate == 0.0 and price > 0 and rap_or_value > 0:
            rate = (price / rap_or_value) * 1000

        return {
            "id": item_id or roblox_asset_id,
            "name": item_name,
            "price": price,
            "rap": rap,
            "value": value,
            "rate": rate,
            "payment_method": payment_method,
            "url": item_url or (f"{self.base_url}/item/{item_id}" if item_id else self.base_url),
        }

    # ------------------------------------------------------------------
    # Fetch listings (main entry point for the scrape cycle)
    # ------------------------------------------------------------------
    def fetch_listings(self) -> Optional[List[Dict]]:
        """
        Scrape the current page and return parsed listing dicts.
        On the first call we do a full page load; on subsequent calls we
        refresh.
        """
        # If driver exists but is dead, restart it
        if self.driver is not None:
            try:
                # simple check if session is active
                _ = self.driver.window_handles
            except WebDriverException:
                print("⚠ Browser session dead, restarting...")
                self.teardown_browser()

        if self.driver is None:
            self.setup_browser()

        try:
            current_url = self.driver.current_url
        except WebDriverException:
            # If we still can't get URL after potential restart, force restart
            print("⚠ Connection lost, restarting browser...")
            self.teardown_browser()
            self.setup_browser()
            current_url = ""

        if not current_url or "adurite.com" not in current_url:
            ok = self.load_page()
        else:
            ok = self.refresh_page()

        if not ok:
            return None

        # Small extra wait for any animations / lazy-loaded data
        time.sleep(1.5)

        return self.scrape_item_cards()

    # ------------------------------------------------------------------
    # Deal checking & filtering
    # ------------------------------------------------------------------
    def calculate_rate(self, price: float, rap_or_value: float) -> float:
        """Rate = (Price / RAP) * 1000"""
        if rap_or_value == 0:
            return float("inf")
        return (price / rap_or_value) * 1000

    def filter_by_payment_method(self, listings: List[Dict]) -> List[Dict]:
        """Filter listings by allowed payment methods from config"""
        allowed = {m.lower().replace("_", "").replace(" ", "") for m in self.config["payment_methods"]}

        filtered = []
        for listing in listings:
            pm = listing.get("payment_method", "unknown").lower().replace("_", "").replace(" ", "")
            if pm in allowed or "unknown" in allowed:
                filtered.append(listing)
        return filtered

    def check_deals(self, listings: List[Dict]) -> List[Dict]:
        """Return listings that qualify as good deals"""
        good_deals = []

        for listing in listings:
            price = listing.get("price", 0)
            rap = listing.get("rap", 0)
            value = listing.get("value", 0)
            rap_or_value = rap if rap > 0 else value

            if rap_or_value == 0:
                continue

            # Price filters
            min_price = self.config.get("min_price")
            max_price = self.config.get("max_price")
            if min_price and price < min_price:
                continue
            if max_price and price > max_price:
                continue

            # Value filters
            if self.config.get("min_value") and rap_or_value < self.config["min_value"]:
                continue
            if self.config.get("max_value") and rap_or_value > self.config["max_value"]:
                continue

            # Rate check
            rate = listing.get("rate", 0)
            if rate == 0 and price > 0 and rap_or_value > 0:
                rate = self.calculate_rate(price, rap_or_value)
                listing["rate"] = rate

            if rate <= self.config["max_rate"]:
                good_deals.append(listing)

        return good_deals

    # ------------------------------------------------------------------
    # Notifications
    # ------------------------------------------------------------------
    def send_discord_notification(self, deal: Dict):
        """Send deal notification to Discord webhook"""
        webhook_url = self.config.get("discord_webhook_url")
        if not webhook_url:
            return

        user_id = self.config.get("discord_user_id", "")
        user_mention = f"<@{user_id}>" if user_id else ""

        # Color based on deal quality
        rate_ratio = deal["rate"] / self.config["max_rate"] if self.config["max_rate"] > 0 else 1
        if rate_ratio <= 0.7:
            color = 0x00FF00  # Green – excellent
        elif rate_ratio <= 0.85:
            color = 0xFFFF00  # Yellow – good
        else:
            color = 0xFF8C00  # Orange – decent

        embed = {
            "title": "🎯 New Deal Found!",
            "description": f"{user_mention}\n\n**{deal['name']}**",
            "color": color,
            "fields": [
                {"name": "💰 Price", "value": f"${deal['price']:.2f}", "inline": True},
                {
                    "name": "📊 RAP/Value",
                    "value": f"{deal.get('rap') or deal.get('value', 0):,.0f}",
                    "inline": True,
                },
                {
                    "name": "📈 Rate",
                    "value": f"**{deal['rate']:.3f}** per 1k\n(max: {self.config['max_rate']})",
                    "inline": True,
                },
                {
                    "name": "💳 Payment",
                    "value": deal["payment_method"].replace("_", " ").title(),
                    "inline": True,
                },
                {
                    "name": "🔗 Link",
                    "value": f"[View Item]({deal['url']})",
                    "inline": True,
                },
                {
                    "name": "⏰ Time",
                    "value": datetime.now().strftime("%I:%M:%S %p"),
                    "inline": True,
                },
            ],
            "footer": {"text": "Adurite Deal Monitor"},
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        if deal.get("id"):
            embed["thumbnail"] = {
                "url": f"https://www.roblox.com/Thumbs/Asset.ashx?width=420&height=420&assetId={deal['id']}"
            }

        payload = {"content": user_mention or None, "embeds": [embed]}

        try:
            resp = self.session.post(webhook_url, json=payload, timeout=10)
            if resp.status_code == 204:
                print("  ✓ Discord notification sent")
            else:
                print(f"  ✗ Discord webhook failed: {resp.status_code}")
        except Exception as exc:
            print(f"  ✗ Discord webhook error: {exc}")

    def notify_deal(self, deal: Dict):
        """Notify about a good deal (console + Discord + log)"""
        deal_sig = f"{deal['id']}_{deal['rate']:.4f}_{deal['payment_method']}"
        if deal_sig in self.seen_deals:
            return
        self.seen_deals.add(deal_sig)

        print("\n" + "=" * 60)
        print("🎯 GOOD DEAL FOUND!")
        print("=" * 60)
        print(f"Item:    {deal['name']}")
        print(f"Price:   ${deal['price']:.2f}")
        print(f"RAP:     {deal.get('rap', 0):,.0f}")
        print(f"Value:   {deal.get('value', 0):,.0f}")
        print(f"Rate:    {deal['rate']:.3f} per 1k  (max {self.config['max_rate']})")
        print(f"Payment: {deal['payment_method'].replace('_', ' ').title()}")
        print(f"URL:     {deal['url']}")
        print("=" * 60 + "\n")

        self.send_discord_notification(deal)

        if self.config.get("notification_sound"):
            self.play_notification_sound()

        self.log_deal(deal)

    def play_notification_sound(self):
        try:
            if sys.platform == "win32":
                import winsound
                winsound.Beep(1000, 500)
            elif sys.platform == "darwin":
                os.system("afplay /System/Library/Sounds/Glass.aiff")
            else:
                os.system(
                    "paplay /usr/share/sounds/freedesktop/stereo/complete.oga 2>/dev/null || beep"
                )
        except Exception:
            print("🔔")

    def log_deal(self, deal: Dict):
        log_file = self.config.get("log_file", "deals.log")
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(log_file, "a") as f:
            f.write(
                f"{ts} | {deal['name']} | ${deal['price']:.2f} | "
                f"Rate: {deal['rate']:.3f} | {deal['payment_method']} | {deal['url']}\n"
            )

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------
    def run(self):
        """Main monitoring loop"""
        print("\n🔍 Adurite Deal Monitor Started")
        print(f"Monitoring for deals ≤ {self.config['max_rate']} per 1k\n")

        self.setup_browser()
        check_count = 0

        try:
            while True:
                check_count += 1
                ts = datetime.now().strftime("%H:%M:%S")
                print(f"[{ts}] Check #{check_count} — Scraping listings...", end=" ")

                listings = self.fetch_listings()

                if listings is None:
                    print("✗ Failed to scrape listings")
                    time.sleep(self.config["check_interval"])
                    continue

                print(f"✓ Found {len(listings)} listings")

                # Show payment method breakdown
                pm_counts: Dict[str, int] = {}
                for li in listings:
                    pm = li.get("payment_method", "unknown")
                    pm_counts[pm] = pm_counts.get(pm, 0) + 1
                pm_summary = ", ".join(f"{k}: {v}" for k, v in sorted(pm_counts.items()))
                print(f"  Payment methods → {pm_summary}")

                # Filter by payment method
                filtered = self.filter_by_payment_method(listings)
                print(f"  After payment filter: {len(filtered)} listings")

                # Check for good deals
                good_deals = self.check_deals(filtered)

                if good_deals:
                    print(f"  🎯 Found {len(good_deals)} good deal(s)!")
                    for deal in good_deals:
                        self.notify_deal(deal)
                else:
                    print(f"  No deals found under {self.config['max_rate']} per 1k")

                time.sleep(self.config["check_interval"])

        except KeyboardInterrupt:
            print("\n\n⏹ Monitor stopped by user")
        finally:
            self.teardown_browser()


def main():
    """Entry point"""
    print(
        """
    ╔═══════════════════════════════════════╗
    ║     Adurite Deal Monitor v2.1         ║
    ║  Webpage Scraper + Payment Detection  ║
    ╚═══════════════════════════════════════╝
    """
    )

    script_dir = os.path.dirname(os.path.abspath(__file__))
    config_file = os.path.join(script_dir, "config.json")

    if len(sys.argv) > 1:
        config_file = sys.argv[1]

    monitor = AduriteMonitor(config_file)
    monitor.run()


if __name__ == "__main__":
    main()
