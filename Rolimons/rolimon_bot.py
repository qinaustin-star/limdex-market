import requests
import re
import json
import time
import logging
from datetime import datetime
from bs4 import BeautifulSoup
import os
import sys

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

class RolimonTradeBot:
    def __init__(self, discord_webhook_url, discord_user_id, inventory_file="my_inventory.txt", wanted_file="wanted_items.txt", min_profit_percent=10, avoid_projected_offers=True, require_all_requested_items_owned=True):
        self.discord_webhook_url = discord_webhook_url
        self.discord_user_id = discord_user_id  # New: Your Discord user ID for mentions
        self.inventory_file = inventory_file
        self.wanted_file = wanted_file
        self.min_profit_percent = min_profit_percent
        self.avoid_projected_offers = avoid_projected_offers
        self.require_all_requested_items_owned = require_all_requested_items_owned
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'
        })
        # Store trade signatures (user_id + offer_items + request_items + robux) to avoid duplicates
        self.processed_ads = set()
        
        # Special tag items that have no value/RAP
        self.SPECIAL_TAGS = {
            1: "Demand", 2: "Rares", 3: "Robux", 4: "Any", 
            5: "Upgrade", 6: "Downgrade", 7: "Rap", 8: "Wishlist",
            9: "Projecteds", 10: "Adds"
        }
        
        # Load both inventory and wanted items
        self.my_inventory = self.load_item_file(self.inventory_file, "inventory")
        self.wanted_items = self.load_item_file(self.wanted_file, "wanted")
        
    def load_item_file(self, filename, file_type):
        """Load items from a text file - inventory or wanted items"""
        items = set()
        
        # Try to find the file
        file_path = self.find_file(filename)
        
        if not file_path:
            logger.info(f"{file_type.capitalize()} file not found: {filename}")
            return items
        
        # File exists, try to read it
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()
                lines = content.replace('\r\n', '\n').replace('\r', '\n').split('\n')
                
                for line in lines:
                    item_name = line.strip()
                    # Skip empty lines and comments
                    if item_name and not item_name.startswith('#'):
                        normalized_name = self.normalize_item_name(item_name)
                        if normalized_name:
                            items.add(normalized_name)
                            logger.debug(f"Added to {file_type}: {normalized_name}")
            
            logger.info(f"Successfully loaded {len(items)} items from {file_type} file: {file_path}")
            logger.info(f"{file_type.capitalize()} items: {list(items)}")
            return items
            
        except Exception as e:
            logger.error(f"Error reading {file_type} file '{file_path}': {e}")
            return items
    
    def find_file(self, filename):
        """Try to find a file in multiple locations"""
        possible_paths = [
            os.path.join(os.path.dirname(os.path.abspath(__file__)), filename),
            os.path.join(os.getcwd(), filename),
            filename,
            os.path.join(os.path.expanduser("~"), filename)
        ]
        
        for path in possible_paths:
            if os.path.exists(path):
                return path
                
        return None
    
    def normalize_item_name(self, item_name):
        """Normalize item name for comparison"""
        item_name = re.sub(r'[\(\[].*?[\)\]]', '', item_name)
        item_name = re.sub(r'\d+\.?\d*\s*[kmKM]', '', item_name)
        item_name = re.sub(r'\d{1,3}(,\d{3})*', '', item_name)
        
        item_name = item_name.strip()
        item_name = ' '.join(item_name.split())
        
        return item_name.lower()
    
    def item_in_list(self, item_name, item_list):
        """Check if an item is in a list (inventory or wanted)"""
        if not item_list:
            return False
            
        normalized_target = self.normalize_item_name(item_name)
        
        if not normalized_target:
            return False
            
        # Exact match only - no partial matching to avoid false positives
        return normalized_target in item_list
    
    def all_requested_items_owned(self, trade):
        """Check if all real requested items are in the user's inventory"""
        if not self.my_inventory:
            return False
            
        for item in trade['request_items']:
            if not item['is_tag']:
                if not self.item_in_list(item['name'], self.my_inventory):
                    return False
        return True
    
    def any_requested_item_owned(self, trade):
        if not self.my_inventory:
            return False
        for item in trade['request_items']:
            if not item['is_tag']:
                if self.item_in_list(item['name'], self.my_inventory):
                    return True
        return False
    
    def has_wanted_items_offered(self, trade):
        """Check if any offered real items are in the wanted list"""
        if not self.wanted_items:
            return False
            
        for item in trade['offer_items']:
            if not item['is_tag']:
                if self.item_in_list(item['name'], self.wanted_items):
                    return True
        return False
    
    def has_projected_items_offered(self, trade):
        """Check if any offered items are projected (to avoid)"""
        for item in trade['offer_items']:
            if item.get('is_projected', False):
                return True
        return False
    
    def should_alert_trade(self, trade):
        """
        Determine if we should alert for this trade based on:
        1. Inventory filter: We have all requested items OR
        2. Wanted filter: They're offering items we want OR  
        3. Both empty: Show all good deals
        4. Avoid projected offers if enabled
        """
        # If avoiding projected offers and they're offering projected items, skip
        if self.avoid_projected_offers and self.has_projected_items_offered(trade):
            logger.debug(f"Skipping trade {trade['id']} - offering projected items")
            return False
            
        # If both files are empty, show all good deals
        if not self.my_inventory and not self.wanted_items:
            return True
            
        inventory_match = self.all_requested_items_owned(trade) if self.require_all_requested_items_owned else self.any_requested_item_owned(trade)
        
        wanted_match = self.has_wanted_items_offered(trade)
        
        return inventory_match or wanted_match

    def extract_js_variable(self, html, variable_name):
        """Extract JavaScript variable from HTML"""
        try:
            pattern = rf'var {variable_name}\s*=\s*(\[.*?\]|\{{.*?\}});'
            match = re.search(pattern, html, re.DOTALL)
            if match:
                json_str = match.group(1)
                json_str = re.sub(r',\s*([}\]])', r'\1', json_str)
                return json.loads(json_str)
        except Exception as e:
            logger.error(f"Error extracting {variable_name}: {e}")
        return None
    
    def scrape_trades_page(self):
        """Scrape the trades page and extract data from JavaScript"""
        try:
            url = "https://www.rolimons.com/trades"
            response = self.session.get(url)
            response.raise_for_status()
            
            html_content = response.text
            trade_ads_data = self.extract_js_variable(html_content, "trade_ads")
            item_details_data = self.extract_js_variable(html_content, "item_details")
            
            if not trade_ads_data:
                trade_ads_data = self.extract_js_variable(html_content, "trade_ads_full")
            
            if not trade_ads_data or not item_details_data:
                logger.error("Could not extract required data from page")
                return []
            
            processed_trades = self.process_trade_ads(trade_ads_data, item_details_data)
            logger.info(f"Found {len(processed_trades)} total trade ads")
            return processed_trades
            
        except Exception as e:
            logger.error(f"Error scraping trades page: {e}")
            return []
    
    def is_special_tag(self, item_id):
        """Check if an item ID is a special tag with no value"""
        return item_id in self.SPECIAL_TAGS
    
    def get_item_name(self, item_id, item_details):
        """Get item name, handling special tags"""
        if self.is_special_tag(item_id):
            return self.SPECIAL_TAGS.get(item_id, f"Tag_{item_id}")
        
        item_info = item_details.get(str(item_id), [])
        return item_info[0] if len(item_info) > 0 else f"Item_{item_id}"
    
    def has_real_request_items(self, trade):
        """Check if the requesting side has any real items (not just special tags)"""
        for item in trade['request_items']:
            if not item['is_tag']:
                return True
        return False
    
    def get_trade_signature(self, trade):
        """Generate a unique signature for a trade based on user and trade content"""
        # Get sorted list of offer item IDs
        offer_item_ids = sorted([item['id'] for item in trade['offer_items']])
        
        # Get sorted list of request item IDs
        request_item_ids = sorted([item['id'] for item in trade['request_items']])
        
        # Include robux if present
        robux = trade.get('offer_robux', 0) or 0
        
        # Create a unique signature: player_id + offer_items + request_items + robux
        signature = (
            str(trade['player_id']),
            tuple(offer_item_ids),
            tuple(request_item_ids),
            robux
        )
        return signature
    
    def process_trade_ads(self, trade_ads, item_details):
        """Process raw trade ads data into usable format"""
        processed = []
        
        for ad_data in trade_ads:
            try:
                if len(ad_data) < 6:
                    continue
                    
                ad_id = ad_data[0]
                timestamp = ad_data[1]
                player_id = ad_data[2]
                player_name = ad_data[3]
                offer_data = ad_data[4]
                request_data = ad_data[5]
                
                # Process offered items (max 4)
                offer_items = []
                offer_value = 0
                offer_rap = 0
                offer_robux = None
                
                if offer_data and 'items' in offer_data:
                    for item_id in offer_data['items'][:4]:
                        if self.is_special_tag(item_id):
                            offer_items.append({
                                'name': self.get_item_name(item_id, item_details),
                                'value': 0,
                                'rap': 0,
                                'id': item_id,
                                'is_tag': True,
                                'is_projected': False
                            })
                        else:
                            item_info = item_details.get(str(item_id), [])
                            if len(item_info) >= 4:
                                item_name = item_info[0]
                                item_rap = item_info[2] or 0
                                item_value = item_info[3] or item_rap
                                # Check if item is projected (index 5 in item_details)
                                is_projected = len(item_info) > 5 and item_info[5]
                                
                                offer_items.append({
                                    'name': item_name,
                                    'value': item_value,
                                    'rap': item_rap,
                                    'id': item_id,
                                    'is_tag': False,
                                    'is_projected': is_projected
                                })
                                offer_value += item_value
                                offer_rap += item_rap
                
                if offer_data and 'robux' in offer_data:
                    offer_robux = offer_data['robux']
                
                # Process requested items (max 4)  
                request_items = []
                request_value = 0
                request_rap = 0
                request_tags = []
                
                if request_data:
                    if 'items' in request_data:
                        for item_id in request_data['items'][:4]:
                            if self.is_special_tag(item_id):
                                request_items.append({
                                    'name': self.get_item_name(item_id, item_details),
                                    'value': 0,
                                    'rap': 0,
                                    'id': item_id,
                                    'is_tag': True,
                                    'is_projected': False
                                })
                            else:
                                item_info = item_details.get(str(item_id), [])
                                if len(item_info) >= 4:
                                    item_name = item_info[0]
                                    item_rap = item_info[2] or 0
                                    item_value = item_info[3] or item_rap
                                    is_projected = len(item_info) > 5 and item_info[5]
                                    
                                    request_items.append({
                                        'name': item_name,
                                        'value': item_value,
                                        'rap': item_rap,
                                        'id': item_id,
                                        'is_tag': False,
                                        'is_projected': is_projected
                                    })
                                    request_value += item_value
                                    request_rap += item_rap
                    
                    if 'tags' in request_data:
                        for tag_id in request_data['tags']:
                            if tag_id in self.SPECIAL_TAGS:
                                request_tags.append(self.SPECIAL_TAGS[tag_id])
                
                trade_info = {
                    'id': ad_id,
                    'timestamp': timestamp,
                    'player_id': player_id,
                    'player_name': player_name,
                    'offer_items': offer_items,
                    'offer_value': offer_value,
                    'offer_rap': offer_rap,
                    'offer_robux': offer_robux,
                    'request_items': request_items,
                    'request_value': request_value,
                    'request_rap': request_rap,
                    'request_tags': request_tags,
                    'scraped_at': datetime.now().isoformat()
                }
                
                if self.has_real_request_items(trade_info):
                    processed.append(trade_info)
                else:
                    logger.debug(f"Skipping trade {ad_id} - requesting side has only special tags")
                
            except Exception as e:
                logger.warning(f"Error processing trade ad: {e}")
                continue
        
        return processed
    
    def analyze_trade(self, trade):
        """Analyze trade - now using percentage-based profit threshold"""
        try:
            value_difference = trade['offer_value'] - trade['request_value']
            rap_difference = trade['offer_rap'] - trade['request_rap']
            
            # Add robux to value difference (70% after tax)
            robux_value = 0
            if trade['offer_robux']:
                robux_value = trade['offer_robux'] * 0.7
                value_difference += robux_value
            
            # Calculate profit percentage (based on requested value)
            if trade['request_value'] > 0:
                profit_percentage = (value_difference / trade['request_value']) * 100
            else:
                # If requested value is 0, any profit is infinite percentage
                profit_percentage = float('inf') if value_difference > 0 else 0
            
            # Check if it meets the minimum percentage threshold
            is_good_deal = profit_percentage >= self.min_profit_percent
            
            return {
                'value_difference': value_difference,
                'rap_difference': rap_difference,
                'profit_percentage': profit_percentage,
                'robux_value': robux_value,
                'profit': value_difference,
                'is_good_deal': is_good_deal
            }
            
        except Exception as e:
            logger.error(f"Error analyzing trade: {e}")
            return None
    
    def format_value(self, value):
        """Format values like Rolimon's (with k for thousands)"""
        if value == 0:
            return "0"
        elif value >= 1000000:
            return f"{value/1000000:.1f}m"
        elif value >= 1000:
            return f"{value/1000:.1f}k"
        else:
            return str(value)
    
    def create_discord_embed(self, trade, analysis):
        """Create a Discord embed with both inventory and wanted indicators"""
        
        value_diff_str = f"+{self.format_value(analysis['value_difference'])}" if analysis['value_difference'] >= 0 else self.format_value(analysis['value_difference'])
        rap_diff_str = f"+{self.format_value(analysis['rap_difference'])}" if analysis['rap_difference'] >= 0 else self.format_value(analysis['rap_difference'])
        profit_percent_str = f"+{analysis['profit_percentage']:.1f}%"
        
        main_item_name = "Multiple Items"
        for item in trade['offer_items']:
            if not item['is_tag']:
                main_item_name = item['name']
                break
        if main_item_name == "Multiple Items" and trade['offer_items']:
            main_item_name = trade['offer_items'][0]['name']
        
        # Determine why this trade was alerted (inventory match, wanted match, or both)
        inventory_match = (self.all_requested_items_owned(trade) if self.require_all_requested_items_owned else self.any_requested_item_owned(trade)) if self.my_inventory else False
        wanted_match = self.has_wanted_items_offered(trade) if self.wanted_items else False
        
        if inventory_match and wanted_match:
            title = f"🎯💰 Good Deal {profit_percent_str} with {main_item_name} by {trade['player_name']}"
        elif inventory_match:
            title = f"💰 Good Deal {profit_percent_str} with {main_item_name} by {trade['player_name']}"
        elif wanted_match:
            title = f"🎯 Good Deal {profit_percent_str} with {main_item_name} by {trade['player_name']}"
        else:
            title = f"Good Deal {profit_percent_str} with {main_item_name} by {trade['player_name']}"
        
        fields = [
            {
                "name": "Item",
                "value": main_item_name,
                "inline": True
            },
            {
                "name": "Value Difference",
                "value": value_diff_str,
                "inline": True
            },
            {
                "name": "RAP Difference", 
                "value": rap_diff_str,
                "inline": True
            },
            {
                "name": "Profit %",
                "value": profit_percent_str,
                "inline": True
            }
        ]
        
        # Add match type indicator
        match_type = []
        if inventory_match:
            match_type.append("✅ Inventory Match")
        if wanted_match:
            match_type.append("🎯 Wanted Item Offered")
        if not inventory_match and not wanted_match and not self.my_inventory and not self.wanted_items:
            match_type.append("📋 No Filters (showing all)")
        
        if match_type:
            fields.append({
                "name": "Match Type",
                "value": " | ".join(match_type),
                "inline": False
            })
        
        fields.extend([
            {
                "name": "Rolimon's Profile",
                "value": f"[View Profile](https://www.rolimons.com/player/{trade['player_id']})",
                "inline": True
            },
            {
                "name": "Roblox Trade Link", 
                "value": f"[Send Trade](https://www.roblox.com/users/{trade['player_id']}/trade)",
                "inline": True
            },
            {
                "name": "Min Profit %",
                "value": f"{self.min_profit_percent}%",
                "inline": True
            }
        ])
        
        # Format offered items with wanted and projected indicators
        offered_items_text = ""
        for item in trade['offer_items'][:4]:
            if item['is_tag']:
                offered_items_text += f"{item['name']}\n"
            else:
                prefix = ""
                if self.item_in_list(item['name'], self.wanted_items):
                    prefix = "🎯 "
                elif item.get('is_projected', False):
                    prefix = "⚠️ "  # Warning icon for projected items
                
                offered_items_text += f"{prefix}{item['name']} ({self.format_value(item['value'])})\n"
        
        if trade['offer_robux']:
            robux_after_tax = int(trade['offer_robux'] * 0.7)
            offered_items_text += f"Robux ({self.format_value(robux_after_tax)} after tax)\n"
        
        # Format requested items with inventory indicators
        requested_items_text = ""
        for item in trade['request_items'][:4]:
            if item['is_tag']:
                requested_items_text += f"{item['name']}\n"
            else:
                if self.item_in_list(item['name'], self.my_inventory):
                    requested_items_text += f"✅ {item['name']} ({self.format_value(item['value'])})\n"
                else:
                    requested_items_text += f"{item['name']} ({self.format_value(item['value'])})\n"
        
        if trade['request_tags']:
            requested_items_text += f"\nTags: {', '.join(trade['request_tags'])}"
        
        fields.extend([
            {
                "name": "Offered",
                "value": offered_items_text or "Nothing",
                "inline": True
            },
            {
                "name": "Requested",
                "value": requested_items_text or "Nothing", 
                "inline": True
            }
        ])
        
        total_offered_value = trade['offer_value'] + (trade['offer_robux'] * 0.7 if trade['offer_robux'] else 0)
        total_requested_value = trade['request_value']
        
        fields.append({
            "name": "Trade* Total Value",
            "value": f"Offered: {self.format_value(total_offered_value)}\nRequested: {self.format_value(total_requested_value)}",
            "inline": False
        })
        
        # Add projected items warning if any are offered
        if self.has_projected_items_offered(trade) and not self.avoid_projected_offers:
            fields.append({
                "name": "⚠️ Warning",
                "value": "This trade contains projected items in the offer (value may drop)",
                "inline": False
            })
        
        embed = {
            "title": title,
            "color": 16753920 if self.has_projected_items_offered(trade) and not self.avoid_projected_offers else 65280,  # Orange if projected, else green
            "fields": fields,
            "footer": {
                "text": f"Rolimon Trade Bot • {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
            },
            "thumbnail": {
                "url": "https://www.rolimons.com/favicon.ico"
            }
        }
        
        return embed
    
    def send_discord_alert(self, trade, analysis):
        """Send the formatted Discord alert with rate limiting and user mention"""
        try:
            embed = self.create_discord_embed(trade, analysis)
            
            # Create mention string if user ID is provided
            mention_content = f"<@{self.discord_user_id}>" if self.discord_user_id else ""
            
            payload = {
                "content": mention_content,  # This will @mention you
                "embeds": [embed],
                "username": "",
                "avatar_url": "https://www.rolimons.com/favicon.ico"
            }
            
            response = requests.post(self.discord_webhook_url, json=payload)
            
            # Check for rate limiting
            if response.status_code == 429:
                # Discord rate limited us - wait and retry
                retry_after = response.json().get('retry_after', 1.0)  # Default 1 second
                logger.warning(f"Discord rate limit hit. Waiting {retry_after} seconds...")
                time.sleep(retry_after)
                # Retry the request
                response = requests.post(self.discord_webhook_url, json=payload)
            
            response.raise_for_status()
            
            # Log the reason for the alert
            inventory_match = (self.all_requested_items_owned(trade) if self.require_all_requested_items_owned else self.any_requested_item_owned(trade)) if self.my_inventory else False
            wanted_match = self.has_wanted_items_offered(trade) if self.wanted_items else False
            has_projected = self.has_projected_items_offered(trade)
            
            reason_parts = []
            if inventory_match:
                reason_parts.append("inventory match")
            if wanted_match:
                reason_parts.append("wanted items offered")
            if not inventory_match and not wanted_match and not self.my_inventory and not self.wanted_items:
                reason_parts.append("no filters")
            if has_projected and not self.avoid_projected_offers:
                reason_parts.append("(contains projected)")
                
            reason = " + ".join(reason_parts)
                
            logger.info(f"Sent alert for trade with {trade['player_name']} (Profit: +{analysis['profit_percentage']:.1f}%, Value: +{analysis['value_difference']:,.0f}, Reason: {reason})")
            
        except Exception as e:
            logger.error(f"Error sending Discord alert: {e}")
    
    def run(self):
        """Main loop with rate limiting"""
        logger.info("Starting Rolimon Trade Bot (With User Mentions)")
        logger.info(f"Inventory file: {self.inventory_file} - {len(self.my_inventory)} items")
        logger.info(f"Wanted file: {self.wanted_file} - {len(self.wanted_items)} items")
        logger.info(f"Minimum profit threshold: {self.min_profit_percent}%")
        logger.info(f"Avoid projected offers: {self.avoid_projected_offers}")
        logger.info(f"Discord user ID for mentions: {self.discord_user_id}")
        logger.info(f"Check interval: 30 seconds")
        
        # Send startup notification with mention
        try:
            startup_embed = {
                "title": "🤖 Rolimon Trade Bot Started!",
                "description": "I'll ping you for every good trade deal I find!",
                "color": 65280,
                "fields": [
                    {
                        "name": "Settings",
                        "value": f"Profit Threshold: {self.min_profit_percent}%\nAvoid Projected: {self.avoid_projected_offers}\nRequested Match: {'All' if self.require_all_requested_items_owned else 'Any'}\nCheck Interval: 30s",
                        "inline": False
                    }
                ]
            }
            mention_content = f"<@{self.discord_user_id}>" if self.discord_user_id else ""
            startup_payload = {
                "content": f"{mention_content} Bot started successfully!",
                "embeds": [startup_embed],
                "username": "",
                "avatar_url": "https://www.rolimons.com/favicon.ico"
            }
            requests.post(self.discord_webhook_url, json=startup_payload)
        except Exception as e:
            logger.error(f"Could not send startup message: {e}")
        
        if not self.my_inventory and not self.wanted_items:
            logger.info("Filter: No filters active - showing all good deals")
        else:
            if self.my_inventory:
                logger.info("Filter: Requested section must include one of my items" if not self.require_all_requested_items_owned else "Filter: Requested section must be entirely my items")
            if self.wanted_items:
                logger.info("Filter: Will alert for trades offering wanted items")
        
        while True:
            try:
                logger.info("Scraping trades page...")
                trades = self.scrape_trades_page()
                
                new_good_deals = 0
                for trade in trades:
                    # Generate unique signature based on user and trade content
                    trade_signature = self.get_trade_signature(trade)
                    if trade_signature in self.processed_ads:
                        continue
                    
                    if not self.has_real_request_items(trade):
                        continue
                    
                    # Use the dual filter system with projected items check
                    if not self.should_alert_trade(trade):
                        continue
                    
                    analysis = self.analyze_trade(trade)
                    if analysis and analysis['is_good_deal']:
                        self.send_discord_alert(trade, analysis)
                        new_good_deals += 1
                        self.processed_ads.add(trade_signature)
                        # No delay between messages
                
                if new_good_deals:
                    logger.info(f"Found {new_good_deals} new good deals!")
                else:
                    logger.info("No matching good deals found this scan")
                
                wait_time = 30  # Your 30-second interval
                logger.info(f"Waiting {wait_time} seconds before next scan...")
                time.sleep(wait_time)
                
            except KeyboardInterrupt:
                logger.info("Bot stopped by user")
                break
            except Exception as e:
                logger.error(f"Error in main loop: {e}")
                time.sleep(30)  # Shorter error wait time to match your interval

# Configuration
if __name__ == "__main__":
    DISCORD_WEBHOOK_URL = ""
    DISCORD_USER_ID = ""  # ← REPLACE WITH YOUR DISCORD USER ID
    
    INVENTORY_FILE = "my_inventory.txt"  
    WANTED_FILE = "wanted_items.txt"
    MIN_PROFIT_PERCENT = -100
    AVOID_PROJECTED_OFFERS = True
    REQUIRE_ALL_REQUESTED_ITEMS = False
    
    bot = RolimonTradeBot(DISCORD_WEBHOOK_URL, DISCORD_USER_ID, INVENTORY_FILE, WANTED_FILE, MIN_PROFIT_PERCENT, AVOID_PROJECTED_OFFERS, REQUIRE_ALL_REQUESTED_ITEMS)
    bot.run()