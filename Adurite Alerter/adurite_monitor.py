#!/usr/bin/env python3
"""
Adurite Deal Monitor
Monitors https://adurite.com/ for deals under specified rate thresholds
Sends alerts to Discord webhook
"""

import json
import time
import requests
from datetime import datetime
from typing import List, Dict, Optional
import sys
import os


class AduriteMonitor:
    def __init__(self, config_path: str = "config.json"):
        """Initialize the monitor with configuration"""
        self.config = self.load_config(config_path)
        self.base_url = "https://adurite.com"
        self.api_url = "https://adurite.com/api"
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Accept': 'application/json',
            'Referer': 'https://adurite.com/'
        })
        self.seen_deals = set()
        
    def load_config(self, config_path: str) -> dict:
        """Load configuration from JSON file"""
        try:
            with open(config_path, 'r') as f:
                config = json.load(f)
            print(f"✓ Configuration loaded successfully")
            print(f"  Max rate: {config['max_rate']} per 1k")
            print(f"  Payment methods: {', '.join(config['payment_methods'])}")
            if config.get('min_value'):
                print(f"  Min value: {config['min_value']}")
            if config.get('max_value'):
                print(f"  Max value: {config['max_value']}")
            if config.get('discord_webhook_url'):
                print(f"  Discord webhook: Configured ✓")
            else:
                print(f"  Discord webhook: Not configured (console only)")
            print(f"  Check interval: {config['check_interval']}s")
            return config
        except FileNotFoundError:
            print(f"✗ Config file not found: {config_path}")
            sys.exit(1)
        except json.JSONDecodeError:
            print(f"✗ Invalid JSON in config file")
            sys.exit(1)
    
    def fetch_listings(self) -> Optional[List[Dict]]:
        """
        Fetch current listings from Adurite
        
        Note: The exact API endpoint may vary. Common patterns:
        - /api/listings
        - /api/market/limiteds
        - /api/items
        """
        endpoints_to_try = [
            f"{self.api_url}/listings",
            f"{self.api_url}/market/limiteds",
            f"{self.api_url}/items",
            f"{self.api_url}/market/items",
            f"{self.base_url}/api/trpc/listings.getAll",
        ]
        
        for endpoint in endpoints_to_try:
            try:
                response = self.session.get(endpoint, timeout=10)
                if response.status_code == 200:
                    data = response.json()
                    
                    # Handle different response structures
                    if isinstance(data, list):
                        return data
                    elif isinstance(data, dict):
                        # Try common keys
                        for key in ['items', 'listings', 'data', 'results']:
                            if key in data:
                                return data[key]
                    
                    print(f"✓ Connected to API: {endpoint}")
                    return data
                    
            except requests.exceptions.RequestException as e:
                continue
        
        print("✗ Could not find API endpoint. Trying alternative method...")
        return self.fetch_with_browser_method()
    
    def fetch_with_browser_method(self) -> Optional[List[Dict]]:
        """
        Alternative: Use browser automation if API is not accessible
        This requires selenium or playwright to be installed
        """
        print("ℹ To use browser automation, install: pip install selenium")
        print("  Then uncomment the browser automation code in this function")
        
        # Uncomment below if you want to use Selenium:
        """
        from selenium import webdriver
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC
        
        options = webdriver.ChromeOptions()
        options.add_argument('--headless')
        options.add_argument('--no-sandbox')
        
        driver = webdriver.Chrome(options=options)
        driver.get(self.base_url)
        
        # Wait for items to load
        wait = WebDriverWait(driver, 10)
        wait.until(EC.presence_of_element_located((By.CLASS_NAME, "grid_root__8niFy")))
        
        # Extract data from page
        # Parse the DOM and extract item information
        
        driver.quit()
        """
        
        return None
    
    def calculate_rate(self, price: float, rap_or_value: float) -> float:
        """
        Calculate rate per 1k RAP/value
        Rate = (Price / RAP) * 1000
        """
        if rap_or_value == 0:
            return float('inf')
        return (price / rap_or_value) * 1000
    
    def filter_by_payment_method(self, listings: List[Dict]) -> List[Dict]:
        """Filter listings by allowed payment methods"""
        allowed_methods = [method.lower() for method in self.config['payment_methods']]
        filtered = []
        
        for listing in listings:
            # The payment method key might vary
            payment_method = listing.get('payment_method', '').lower()
            if not payment_method:
                payment_method = listing.get('paymentMethod', '').lower()
            
            # Handle variations like "apple_pay" vs "applepay"
            payment_method_normalized = payment_method.replace('_', '').replace(' ', '')
            
            for allowed in allowed_methods:
                allowed_normalized = allowed.replace('_', '').replace(' ', '')
                if allowed_normalized in payment_method_normalized:
                    filtered.append(listing)
                    break
        
        return filtered
    
    def check_deals(self, listings: List[Dict]) -> List[Dict]:
        """Check for deals under the configured rate"""
        good_deals = []
        
        for listing in listings:
            # Extract relevant fields (adjust keys based on actual API response)
            item_id = listing.get('id') or listing.get('itemId')
            name = listing.get('name') or listing.get('itemName', 'Unknown Item')
            price = float(listing.get('price', 0))
            rap = float(listing.get('rap', 0))
            value = float(listing.get('value', 0))
            payment_method = listing.get('payment_method') or listing.get('paymentMethod', 'Unknown')
            
            # Use RAP if available, otherwise use value
            rap_or_value = rap if rap > 0 else value
            
            if rap_or_value == 0:
                continue
            
            # Apply price filters if configured
            if self.config['min_price'] and price < self.config['min_price']:
                continue
            if self.config['max_price'] and price > self.config['max_price']:
                continue
            
            # Apply value filters if configured
            if self.config.get('min_value') and rap_or_value < self.config['min_value']:
                continue
            if self.config.get('max_value') and rap_or_value > self.config['max_value']:
                continue
            
            # Calculate rate
            rate = self.calculate_rate(price, rap_or_value)
            
            # Check if it's a good deal
            if rate <= self.config['max_rate']:
                deal_info = {
                    'id': item_id,
                    'name': name,
                    'price': price,
                    'rap': rap,
                    'value': value,
                    'rate': rate,
                    'payment_method': payment_method,
                    'url': f"{self.base_url}/item/{item_id}" if item_id else self.base_url
                }
                good_deals.append(deal_info)
        
        return good_deals
    
    def send_discord_notification(self, deal: Dict):
        """Send deal notification to Discord webhook"""
        webhook_url = self.config.get('discord_webhook_url')
        if not webhook_url:
            return
        
        user_id = self.config.get('discord_user_id', '')
        user_mention = f"<@{user_id}>" if user_id else ""
        
        # Determine color based on how good the deal is
        rate_ratio = deal['rate'] / self.config['max_rate']
        if rate_ratio <= 0.7:
            color = 0x00FF00  # Green - Excellent deal
        elif rate_ratio <= 0.85:
            color = 0xFFFF00  # Yellow - Good deal
        else:
            color = 0xFF8C00  # Orange - Decent deal
        
        # Create embed
        embed = {
            "title": "🎯 New Deal Found!",
            "description": f"{user_mention}\n\n**{deal['name']}**",
            "color": color,
            "fields": [
                {
                    "name": "💰 Price",
                    "value": f"${deal['price']:.2f}",
                    "inline": True
                },
                {
                    "name": "📊 RAP/Value",
                    "value": f"{deal.get('rap', deal.get('value', 0)):,.0f}",
                    "inline": True
                },
                {
                    "name": "📈 Rate",
                    "value": f"**{deal['rate']:.3f}** per 1k\n(max: {self.config['max_rate']})",
                    "inline": True
                },
                {
                    "name": "💳 Payment Method",
                    "value": deal['payment_method'].title(),
                    "inline": True
                },
                {
                    "name": "🔗 Link",
                    "value": f"[View Item]({deal['url']})",
                    "inline": True
                },
                {
                    "name": "⏰ Time",
                    "value": datetime.now().strftime('%I:%M:%S %p'),
                    "inline": True
                }
            ],
            "footer": {
                "text": "Adurite Deal Monitor"
            },
            "timestamp": datetime.utcnow().isoformat()
        }
        
        # Add thumbnail if we have item ID (using Roblox asset thumbnail)
        if deal.get('id'):
            embed["thumbnail"] = {
                "url": f"https://www.roblox.com/Thumbs/Asset.ashx?width=420&height=420&assetId={deal['id']}"
            }
        
        payload = {
            "content": user_mention if user_mention else None,
            "embeds": [embed]
        }
        
        try:
            response = self.session.post(
                webhook_url,
                json=payload,
                timeout=10
            )
            if response.status_code == 204:
                print("  ✓ Discord notification sent")
            else:
                print(f"  ✗ Discord webhook failed: {response.status_code}")
        except Exception as e:
            print(f"  ✗ Discord webhook error: {e}")
    
    def notify_deal(self, deal: Dict):
        """Notify about a good deal"""
        deal_signature = f"{deal['id']}_{deal['rate']}"
        
        # Skip if we've already seen this exact deal
        if deal_signature in self.seen_deals:
            return
        
        self.seen_deals.add(deal_signature)
        
        # Print notification
        print("\n" + "="*60)
        print("🎯 GOOD DEAL FOUND!")
        print("="*60)
        print(f"Item: {deal['name']}")
        print(f"Price: ${deal['price']:.2f}")
        print(f"RAP/Value: {deal.get('rap', deal.get('value', 0)):.0f}")
        print(f"Rate: {deal['rate']:.2f} per 1k (max: {self.config['max_rate']})")
        print(f"Payment: {deal['payment_method']}")
        print(f"URL: {deal['url']}")
        print("="*60 + "\n")
        
        # Send to Discord
        self.send_discord_notification(deal)
        
        # Play sound if configured
        if self.config.get('notification_sound'):
            self.play_notification_sound()
        
        # Log to file
        self.log_deal(deal)
    
    def play_notification_sound(self):
        """Play a notification sound (cross-platform)"""
        try:
            if sys.platform == 'darwin':  # macOS
                os.system('afplay /System/Library/Sounds/Glass.aiff')
            elif sys.platform == 'win32':  # Windows
                import winsound
                winsound.Beep(1000, 500)
            else:  # Linux
                os.system('paplay /usr/share/sounds/freedesktop/stereo/complete.oga 2>/dev/null || beep')
        except:
            print("🔔")  # Fallback to visual notification
    
    def log_deal(self, deal: Dict):
        """Log deal to file"""
        log_file = self.config.get('log_file', 'deals.log')
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        
        with open(log_file, 'a') as f:
            f.write(f"{timestamp} | {deal['name']} | ${deal['price']:.2f} | "
                   f"Rate: {deal['rate']:.2f} | {deal['payment_method']} | {deal['url']}\n")
    
    def run(self):
        """Main monitoring loop"""
        print("\n🔍 Adurite Deal Monitor Started")
        print(f"Monitoring for deals ≤ {self.config['max_rate']} per 1k\n")
        
        check_count = 0
        
        while True:
            try:
                check_count += 1
                timestamp = datetime.now().strftime('%H:%M:%S')
                print(f"[{timestamp}] Check #{check_count} - Fetching listings...", end=' ')
                
                # Fetch listings
                listings = self.fetch_listings()
                
                if listings is None:
                    print("✗ Failed to fetch listings")
                    time.sleep(self.config['check_interval'])
                    continue
                
                print(f"✓ Found {len(listings)} listings")
                
                # Filter by payment method
                filtered = self.filter_by_payment_method(listings)
                print(f"  Filtered to {len(filtered)} with valid payment methods")
                
                # Check for good deals
                good_deals = self.check_deals(filtered)
                
                if good_deals:
                    print(f"  🎯 Found {len(good_deals)} good deal(s)!")
                    for deal in good_deals:
                        self.notify_deal(deal)
                else:
                    print(f"  No deals found under {self.config['max_rate']} per 1k")
                
                # Wait before next check
                time.sleep(self.config['check_interval'])
                
            except KeyboardInterrupt:
                print("\n\n⏹ Monitor stopped by user")
                break
            except Exception as e:
                print(f"\n✗ Error: {e}")
                time.sleep(self.config['check_interval'])


def main():
    """Entry point"""
    print("""
    ╔═══════════════════════════════════════╗
    ║     Adurite Deal Monitor v1.0         ║
    ║  Monitoring ROBLOX Limited Deals      ║
    ╚═══════════════════════════════════════╝
    """)
    
    script_dir = os.path.dirname(os.path.abspath(__file__))
    config_file = os.path.join(script_dir, "config.json")
    
    if len(sys.argv) > 1:
        config_file = sys.argv[1]
    
    monitor = AduriteMonitor(config_file)
    monitor.run()


if __name__ == "__main__":
    main()
