import json
import os
import requests
import time
import csv
from io import StringIO
from datetime import datetime


# Global cache for item names
ITEM_NAMES_CACHE = {}

# Tag mapping - Rolimons uses numeric values for tags
TAG_MAP = {
    "upgrade": 0,
    "downgrade": 1,
    "any": 2,
    "demand": 3,
    "rap": 4,
    "wishlist": 5,
    "robux": 6,
    "adds": 7,
    "projecteds": 8,
    "projected": 8,
    "rare items": 9,
    "rap items": 10
}

def parse_tags(tag_string):
    """Convert comma-separated tag strings to their numeric values"""
    if not tag_string or not isinstance(tag_string, str):
        return []
    
    tags = []
    for tag in tag_string.split(','):
        tag = tag.strip().lower()
        if tag in TAG_MAP:
            tags.append(TAG_MAP[tag])
    return tags

def parse_item_ids(id_string):
    """Convert comma-separated item IDs to a list of integers"""
    if not id_string or not isinstance(id_string, str):
        return []
    
    ids = []
    for item_id in id_string.split(','):
        item_id = item_id.strip()
        if item_id and item_id.isdigit():
            ids.append(int(item_id))
    return ids

def load_item_names_cache():
    """Load cached item names to avoid repeated API calls"""
    global ITEM_NAMES_CACHE
    # Ensure directory exists
    os.makedirs('caches/item caches', exist_ok=True)
    
    cache_file = 'caches/item caches/item_names_cache.json'
    try:
        if os.path.exists(cache_file):
            with open(cache_file, 'r') as f:
                ITEM_NAMES_CACHE = json.load(f)
                print(f"✅ Loaded {len(ITEM_NAMES_CACHE)} item names from cache")
    except (json.JSONDecodeError, Exception) as e:
        print(f"Warning: Could not load item names cache: {e}")

def save_item_names_cache():
    """Save item names cache to disk"""
    cache_file = 'caches/item caches/item_names_cache.json'
    try:
        os.makedirs('caches/item caches', exist_ok=True)
        with open(cache_file, 'w') as f:
            json.dump(ITEM_NAMES_CACHE, f, indent=2)
    except Exception as e:
        print(f"Warning: Could not save item names cache: {e}")

def get_item_name(asset_id):
    """Get item name from cache or ID if not found"""
    return ITEM_NAMES_CACHE.get(str(asset_id), str(asset_id))

def auto_fetch_item_names(trades):
    """Automatically fetch item names for asset IDs in trades with rate limit protection"""
    print("\nAuto-fetching item names for trades...")
    
    # Collect all unique asset IDs from offering and required items
    all_asset_ids = set()
    
    for trade in trades:
        # Add offering items
        for asset_id in trade.get('offering', []):
            all_asset_ids.add(asset_id)
        
        # Add asking ids
        for asset_id in trade.get('asking_ids', []):
            all_asset_ids.add(asset_id)
    
    if not all_asset_ids:
        print("No asset IDs found in trades")
        return
    
    print(f"Found {len(all_asset_ids)} unique asset IDs to fetch names for")
    
    # Track rate limiting and success
    rate_limit_hits = 0
    successful_fetches = 0
    failed_fetches = 0
    
    # Fetch names for each asset ID with rate limit protection
    session = requests.Session()
    
    # Sort for consistent processing order
    sorted_ids = sorted(list(all_asset_ids))
    
    for i, asset_id in enumerate(sorted_ids):
        # Check cache first
        if str(asset_id) in ITEM_NAMES_CACHE:
            # cached_name = ITEM_NAMES_CACHE[str(asset_id)]
            # print(f"  ✓ Using cached name for asset {asset_id}: {cached_name}")
            successful_fetches += 1
            continue
        
        try:
            # Add delay every 5 requests to avoid rate limiting
            # Only count actual requests (non-cached) for the delay
            actual_request_count = i - successful_fetches + failed_fetches # This isn't quite right for "every 5 requests"
            # Simpler approach: verify how many NON-CACHED requests we've made
            # But the user logic was: if i > 0 and i % 5 == 0: sleep(2).
            # User instructions: "Also do not count cached names for the delay to bypass rate limiting."
            # So we should track requests_made count.
            
            requests_made = (successful_fetches + failed_fetches + rate_limit_hits) - (i - len(sorted_ids) + len(sorted_ids)) # logic is getting messy
            # Let's track strictly requests made in this session
            current_request_index = failed_fetches + (successful_fetches - len([id for id in sorted_ids[:i] if str(id) in ITEM_NAMES_CACHE])) 
            # Actually easier: just maintain a separate counter
            
            # Reset logic for request counting
            # We already skipped cached. So this block IS a request.
            
            # We need a counter for actual requests made
            pass
        except:
            pass
            
    # Refined loop
    usage_counter = 0
    
    for i, asset_id in enumerate(sorted_ids):
        if str(asset_id) in ITEM_NAMES_CACHE:
            continue
            
        usage_counter += 1
        
        if usage_counter > 1 and usage_counter % 5 == 1: # After 5 requests (so on the 6th, etc. or just every 5)
             # User said "every 5 requests... time.sleep(2)"
             # Logic: if requests > 0 and requests % 5 == 0 -> sleep.
             if (usage_counter - 1) % 5 == 0:
                 print(f"  Adding delay to avoid rate limiting... (request {usage_counter})")
                 time.sleep(2)

        try:
            # Try to get item info from Roblox API
            url = f"https://economy.roblox.com/v2/assets/{asset_id}/details"
            response = session.get(url)
            
            if response.status_code == 200:
                data = response.json()
                item_name = data.get('Name', str(asset_id))
                
                # Cache the fetched name
                ITEM_NAMES_CACHE[str(asset_id)] = item_name
                print(f"  ✓ Fetched name for asset {asset_id}: {item_name}")
                successful_fetches += 1
            
            elif response.status_code == 429:
                rate_limit_hits += 1
                print(f"  ⚠ Rate limited for asset {asset_id}")
                
                # Wait longer if rate limited
                if rate_limit_hits <= 3:
                    print(f"  Waiting 5 seconds before continuing...")
                    time.sleep(5)
                else:
                    print(f"  Too many rate limits, skipping remaining fetches")
                    break
            
            else:
                print(f"  ✗ Could not fetch name for asset {asset_id} (status {response.status_code})")
                failed_fetches += 1
                
        except Exception as e:
            print(f"  ✗ Error fetching name for asset {asset_id}: {e}")
            failed_fetches += 1

    print(f"Auto-fetching item names completed!")
    print(f"  New fetches: {successful_fetches}")
    print(f"  Rate limit hits: {rate_limit_hits}")
    print(f"  Failed fetches: {failed_fetches}")
    
    # Save the updated cache
    save_item_names_cache()

def download_trades_from_sheet(sheet_id):
    """Download the TSV from Google Sheets"""
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=tsv"
    try:
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        return response.text
    except Exception as e:
        print(f"❌ Error downloading sheet: {e}")
        return None

def parse_trades(tsv_content):
    """Parse TSV content into a list of trade dictionaries"""
    trades = []
    reader = csv.DictReader(StringIO(tsv_content), delimiter='\t')
    
    for row in reader:
        try:
            offering_ids = parse_item_ids(row.get('Offering', ''))
            asking_input = row.get('Asking', '')
            
            # Parse asking - could be item IDs or tags
            asking_ids = []
            asking_tags = []
            
            for item in asking_input.split(','):
                item = item.strip()
                if item.lower() in TAG_MAP:
                    asking_tags.append(TAG_MAP[item.lower()])
                elif item.isdigit():
                    asking_ids.append(int(item))
            
            # Limit to 4 items on each side (Rolimons restriction)
            offering_ids = offering_ids[:4]
            asking_ids = asking_ids[:4]
            
            if offering_ids or asking_ids or asking_tags:
                trades.append({
                    'name': row.get('Trade Ad Name', 'Unnamed Trade'),
                    'offering': offering_ids,
                    'asking_ids': asking_ids,
                    'asking_tags': asking_tags
                })
        except Exception as e:
            print(f"⚠️  Error parsing row: {e}")
            continue
    
    return trades

def send_to_discord(webhook_url, trade_info, success=True):
    """Send trade ad info to Discord webhook"""
    if not webhook_url:
        return
    
    try:

        # Use item names instead of IDs
        offering_names = [get_item_name(x) for x in trade_info['offering']]
        offering_str = ', '.join(offering_names) if offering_names else "None"
        
        asking_ids_names = [get_item_name(x) for x in trade_info['asking_ids']]
        asking_ids_str = ', '.join(asking_ids_names) if asking_ids_names else ""
        
        # Capitalize tags
        asking_tags_str = ', '.join([k.title() for k, v in TAG_MAP.items() if v in trade_info['asking_tags']]) if trade_info['asking_tags'] else ""
        
        asking_str = f"{asking_ids_str}{', ' if asking_ids_str and asking_tags_str else ''}{asking_tags_str}" if (asking_ids_str or asking_tags_str) else "None"
        
        status = "✅ Posted" if success else "❌ Failed"
        color = 0x00ff00 if success else 0xff0000
        
        embed = {
            "title": f"{status}: {trade_info['name']}",
            "color": color,
            "fields": [
                {"name": "Offering", "value": offering_str, "inline": True},
                {"name": "Asking", "value": asking_str, "inline": True}
            ],
            "timestamp": datetime.utcnow().isoformat(),
            "footer": {"text": "Rolimons Trade Ad Bot"}
        }
        
        requests.post(webhook_url, json={"embeds": [embed]}, timeout=5)
    except Exception as e:
        print(f"⚠️  Failed to send Discord webhook: {e}")

def post_trade_ad(trade, player_id, roli_verification, test_mode=False, webhook_url=None):
    """Post a trade ad to Rolimons API"""
    if test_mode:
        print(f"🧪 TEST MODE - Would post: {trade['name']}")
        
        # Display with names
        offering_names = [get_item_name(x) for x in trade['offering']]
        asking_names = [get_item_name(x) for x in trade['asking_ids']]
        asking_tags_display = [k.title() for k, v in TAG_MAP.items() if v in trade['asking_tags']]
        
        print(f"   Offering: {', '.join(offering_names) if offering_names else 'None'}")
        print(f"   Asking Items: {', '.join(asking_names) if asking_names else 'None'}")
        print(f"   Asking Tags: {', '.join(asking_tags_display) if asking_tags_display else 'None'}")
        
        if webhook_url:
            send_to_discord(webhook_url, trade, success=True)
        return True
    
    url = "https://api.rolimons.com/tradeads/v1/createad"
    
    payload = {
        "player_id": player_id,
        "offer_item_ids": trade['offering'],
        "request_item_ids": trade['asking_ids'],
        "request_tags": trade['asking_tags']
    }
    
    headers = {
        "Cookie": f"_RoliVerification={roli_verification}",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }
    
    try:
        response = requests.post(url, json=payload, headers=headers, timeout=10)
        
        if response.status_code == 200:
            print(f"✅ Successfully posted: {trade['name']}")
            if webhook_url:
                send_to_discord(webhook_url, trade, success=True)
            return True
        else:
            print(f"❌ Failed to post: {trade['name']} - Status {response.status_code}")
            print(f"   Response: {response.text}")
            if webhook_url:
                send_to_discord(webhook_url, trade, success=False)
            return False
            
    except Exception as e:
        print(f"❌ Error posting trade ad: {e}")
        if webhook_url:
            send_to_discord(webhook_url, trade, success=False)
        return False

def main():
    print("=" * 60)
    print("🤖 ROLIMONS TRADE AD AUTOMATION BOT")
    print("=" * 60)
    
    # Download and parse trades
    print(f"\n📥 Downloading trades from Google Sheet...")
    tsv_content = download_trades_from_sheet(CONFIG['sheet_id'])
    
    if not tsv_content:
        print("❌ Failed to download sheet. Exiting.")
        return
    
    trades = parse_trades(tsv_content)
    
    if not trades:
        print("❌ No valid trades found in sheet. Exiting.")
        return
    
    print(f"✅ Loaded {len(trades)} trade(s) from sheet\n")
    
    # Load and fetch item names
    load_item_names_cache()
    auto_fetch_item_names(trades)
    print()
    
    # Display configuration
    print(f"⚙️  Configuration:")
    print(f"   Test Mode: {'ON' if CONFIG['test_mode'] else 'OFF'}")
    print(f"   Delay: {CONFIG['delay_minutes']} minutes")
    print(f"   Player ID: {CONFIG['player_id']}")
    print(f"   Webhook: {'Enabled' if CONFIG['webhook_url'] else 'Disabled'}")
    print(f"\n{'🧪 RUNNING IN TEST MODE - No ads will be posted!' if CONFIG['test_mode'] else '🚀 LIVE MODE - Ads will be posted!'}\n")
    
    current_index = 0
    
    try:
        while True:
            trade = trades[current_index]
            
            print(f"\n⏰ {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
            print(f"📤 Posting trade {current_index + 1}/{len(trades)}: {trade['name']}")
            
            post_trade_ad(
                trade,
                CONFIG['player_id'],
                CONFIG['roli_verification'],
                CONFIG['test_mode'],
                CONFIG['webhook_url'] if CONFIG['use_webhook'] else None
            )
            
            # Move to next trade
            current_index = (current_index + 1) % len(trades)
            
            # Wait for the configured delay
            wait_seconds = CONFIG['delay_minutes'] * 60
            print(f"⏳ Waiting {CONFIG['delay_minutes']} minutes until next ad...")
            time.sleep(wait_seconds)
            
    except KeyboardInterrupt:
        print("\n\n🛑 Bot stopped by user")
    except Exception as e:
        print(f"\n\n❌ Unexpected error: {e}")

# ============================================================================
# CONFIGURATION SECTION - Edit the values below
# ============================================================================

CONFIG = {
    # Your Roblox Player ID
    'player_id': 0,  # Replace with your Roblox user ID
    
    # Your Rolimons _RoliVerification cookie value
    'roli_verification': 'REDACTED_CREDENTIAL',  # Get this from browser cookies
    
    # Google Sheet ID (from the URL)
    # Example: https://docs.google.com/spreadsheets/d/SHEET_ID_HERE/edit
    'sheet_id': "",
    
    # Test mode - If True, won't actually post ads (for testing config)
    'test_mode': True,
    
    # Delay between ads in minutes (Rolimons minimum is 15)
    'delay_minutes': 0.5,
    
    # Discord webhook settings
    'use_webhook': 0,  # Enable/disable webhook logging
    'webhook_url': "",  # Your Discord webhook URL (optional)
}

# ============================================================================
# END OF CONFIGURATION
# ============================================================================

if __name__ == "__main__":
    main()