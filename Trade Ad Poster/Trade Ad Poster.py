import json
import os
import sys
import requests
import time
import csv
from io import StringIO
from datetime import datetime, timezone
import random
from collections import Counter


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
    """Convert comma-separated item IDs to (list of IDs, robux_amount)"""
    if not id_string or not isinstance(id_string, str):
        return [], 0
    
    ids = []
    robux = 0
    for part in id_string.split(','):
        part = part.strip().lower()
        if not part:
            continue
            
        if part.startswith('robux '):
            try:
                robux = int(part.replace('robux ', '').strip())
            except ValueError:
                print(f"⚠️  Warning: Could not parse robux amount '{part}'")
        elif 'x' in part:
            # Handle quantity syntax like "123 x 2" or "Random x 2"
            try:
                item_str, quantity_str = part.split('x', 1)
                item_str = item_str.strip()
                quantity = int(quantity_str.strip())
                
                # Cap quantity
                if quantity > 10:
                    quantity = 10
                
                if item_str == "random":
                    ids.extend(["__RANDOM__"] * quantity)
                else:
                    item_id = int(item_str)
                    ids.extend([item_id] * quantity)
            except ValueError:
                print(f"⚠️  Warning: Could not parse item entry '{part}'")
        elif part == "random":
             ids.append("__RANDOM__")
        elif part.isdigit():
            ids.append(int(part))
            
    return ids, robux

def fetch_collectibles(user_id):
    """Fetch user's collectibles to pick random items from"""
    url = f"https://inventory.roblox.com/v1/users/{user_id}/assets/collectibles?limit=100&sortOrder=Asc"
    try:
        response = requests.get(url, timeout=10)
        if response.status_code == 200:
            data = response.json()
            return data.get('data', [])
        else:
            print(f"⚠️  Failed to fetch inventory: {response.status_code}")
            return []
    except Exception as e:
        print(f"⚠️  Error fetching inventory: {e}")
        return []

def resolve_offer_items(offer_items, player_id):
    """Validate fixed items are off-hold and replace '__RANDOM__' placeholders with actual available item IDs"""
    
    # Fetch inventory ALWAYS to validate off-hold status of ALL items
    collectibles = fetch_collectibles(player_id)
    if not collectibles:
        print("⚠️  No collectibles found or API failed.")
        return [x for x in offer_items if x != "__RANDOM__"]

    # We first group inventory by assetId to count how many valid off-hold copies we have
    inventory_counts = Counter()
    
    for item in collectibles:
        # Skip items on hold
        if item.get('isOnHold'):
            continue
            
        asset_id = item.get('assetId')
        inventory_counts[asset_id] += 1

    # Count fixed items (to ensure we don't double-dip if user doesn't have enough)
    fixed_counts = Counter(x for x in offer_items if x != "__RANDOM__")
    
    # Before proceeding, validate we have enough off-hold copies of the fixed items
    for asset_id, count in fixed_counts.items():
        if inventory_counts[asset_id] < count:
            print(f"⚠️  Not enough off-hold copies of fixed item ID {asset_id}. Skipping ad.")
            return None # Indicate failure so the main loop can skip this ad
            
        # Subtract fixed items from available inventory so random slots don't reuse them
        inventory_counts[asset_id] -= count
        
    # If there are no random items, we are done checking!
    if "__RANDOM__" not in offer_items:
        return [x for x in offer_items if x != "__RANDOM__"]

    # Build a pool of available asset IDs for the __RANDOM__ slots
    available_pool = []
    
    # Create the selection pool from remaining count
    for asset_id, count in inventory_counts.items():
        if count > 0:
            available_pool.extend([asset_id] * count)
            
    # Resolve the list
    resolved_offer = []
    
    random.shuffle(available_pool)
    
    for item in offer_items:
        if item == "__RANDOM__":
            if available_pool:
                # Pick a random one from the valid candidates
                # Since available_pool accurately reflects multiple copies, we allow duplicates
                choice = random.choice(available_pool)
                resolved_offer.append(choice)
                # Remove one instance of this choice from the available_pool
                available_pool.remove(choice)
            else:
                print("⚠️  Not enough available items to fill Random slot.")
        else:
            resolved_offer.append(item)
            
    return resolved_offer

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
    if str(asset_id) == "__RANDOM__":
        return "Random Item"
    return ITEM_NAMES_CACHE.get(str(asset_id), str(asset_id))

def auto_fetch_item_names(trades):
    """Automatically fetch item names for asset IDs in trades using the Catalog Batch API"""
    print("\nAuto-fetching item names for trades...")
    
    # Collect all unique asset IDs
    all_asset_ids = set()
    for trade in trades:
        for asset_id in trade.get('offering', []):
            if str(asset_id) != "__RANDOM__":
                all_asset_ids.add(asset_id)
        for asset_id in trade.get('asking_ids', []):
            all_asset_ids.add(asset_id)
            
    # Filter out already cached IDs
    ids_to_fetch = [id for id in all_asset_ids if str(id) not in ITEM_NAMES_CACHE]
    
    if not ids_to_fetch:
        print("All item names are already cached.")
        return
    
    print(f"Found {len(ids_to_fetch)} unique asset IDs to fetch names for.")
    
    # Warning for suspicious IDs


    # Batch process in chunks of 120 (API limit)
    BATCH_SIZE = 120
    chunks = [ids_to_fetch[i:i + BATCH_SIZE] for i in range(0, len(ids_to_fetch), BATCH_SIZE)]
    
    session = requests.Session()
    # IMPORTANT: Roblox blocks default python-requests User-Agent
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
        "Accept": "application/json",
        "Content-Type": "application/json"
    })

    successful_fetches = 0
    failed_fetches = 0
    
    url = "https://catalog.roblox.com/v1/catalog/items/details"
    
    for i, chunk in enumerate(chunks):
        if i > 0:
            time.sleep(1) # Gentle delay between batches
            
        payload = {
            "items": [{"itemType": "Asset", "id": int(id)} for id in chunk]
        }
        
        try:
            response = session.post(url, json=payload, timeout=10)
            
            # Handle CSRF validation if necessary (though usually public reads don't need it)
            if response.status_code == 403 and "x-csrf-token" in response.headers:
                print("  ℹ️  CSRF Token required, retrying...")
                session.headers.update({"X-CSRF-TOKEN": response.headers["x-csrf-token"]})
                response = session.post(url, json=payload, timeout=10)
            
            if response.status_code == 200:
                data = response.json()
                # Process results
                if 'data' in data:
                    for item in data['data']:
                        item_id = str(item.get('id'))
                        item_name = item.get('name', item_id)
                        ITEM_NAMES_CACHE[item_id] = item_name
                        successful_fetches += 1
                        # print(f"  ✓ Fetched: {item_name} ({item_id})")
                else:
                    print(f"  ⚠️  Unexpected response format for batch {i+1}")
            elif response.status_code == 429:
                print(f"  ⚠️  Rate limited on batch {i+1}. Wait and retry...")
                time.sleep(5)
                # Simple retry once
                response = session.post(url, json=payload, timeout=10)
                if response.status_code == 200:
                     data = response.json()
                     for item in data.get('data', []):
                        ITEM_NAMES_CACHE[str(item.get('id'))] = item.get('name')
                        successful_fetches += 1
                else:
                    print(f"  ❌ Batch {i+1} failed after retry: {response.status_code}")
                    failed_fetches += len(chunk)
            else:
                print(f"  ❌ Failed batch {i+1}: Status {response.status_code}")
                # print(response.text)
                failed_fetches += len(chunk)
                
        except Exception as e:
            print(f"  ❌ Error fetching batch {i+1}: {e}")
            failed_fetches += len(chunk)
            
    print(f"Auto-fetching complete. Success: {successful_fetches}, Failed: {failed_fetches}")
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
            offering_ids, offer_robux = parse_item_ids(row.get('Offering', ''))
            asking_input = row.get('Asking', '')
            
            # Parse asking - could be item IDs or tags
            asking_ids = []
            asking_tags = []
            
            # Use parse_item_ids to handle numeric IDs (discarding any robux in asking for now as per req)
            parsing_asking_ids, _ = parse_item_ids(asking_input)
            
            for item in asking_input.split(','):
                item = item.strip()
                if item.lower() in TAG_MAP:
                    asking_tags.append(TAG_MAP[item.lower()])
            
            asking_ids = [x for x in parsing_asking_ids if isinstance(x, int)]
            
            # Limit to 4 items on each side (Rolimons restriction)
            offering_ids = offering_ids[:4]
            asking_ids = asking_ids[:4]
            
            if offering_ids or asking_ids or asking_tags or offer_robux:
                trades.append({
                    'name': row.get('Trade Ad Name', 'Unnamed Trade'),
                    'offering': offering_ids,
                    'offer_robux': offer_robux,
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
        if trade_info.get('offer_robux', 0) > 0:
            offering_names.append(f"{trade_info['offer_robux']} Robux")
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
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "footer": {"text": "Rolimons Trade Ad Bot"}
        }
        
        print(f"DEBUG: Webhook success={success}")
        requests.post(webhook_url, json={"embeds": [embed]}, timeout=5)
    except Exception as e:
        print(f"⚠️  Failed to send Discord webhook: {e}")

def post_trade_ad(trade, player_id, roli_verification, test_mode=False, webhook_url=None):
    """Post a trade ad to Rolimons API"""
    if test_mode:
        print(f"🧪 TEST MODE - Would post: {trade['name']}")
        
        # Display with names
        offering_names = [get_item_name(x) for x in trade['offering']]
        if trade.get('offer_robux', 0) > 0:
            offering_names.append(f"{trade['offer_robux']} Robux")
            
        asking_names = [get_item_name(x) for x in trade['asking_ids']]
        asking_tags_display = [k.title() for k, v in TAG_MAP.items() if v in trade['asking_tags']]
        
        print(f"   Offering: {', '.join(offering_names) if offering_names else 'None'}")
        print(f"   Asking Items: {', '.join(asking_names) if asking_names else 'None'}")
        print(f"   Asking Tags: {', '.join(asking_tags_display) if asking_tags_display else 'None'}")
        
        if webhook_url:
            send_to_discord(webhook_url, trade, success=True)
        return True
    
    url = "https://api.rolimons.com/tradeads/v1/createad"
    
    # Convert numeric tags back to string names for the API
    id_to_tag = {v: k for k, v in TAG_MAP.items()}
    request_tags_strings = [id_to_tag.get(tag_id) for tag_id in trade['asking_tags'] if tag_id in id_to_tag]

    payload = {
        "player_id": player_id,
        "offer_item_ids": trade['offering'],
        "request_item_ids": trade['asking_ids'],
        "request_tags": request_tags_strings
    }
    
    if trade.get('offer_robux', 0) > 0:
        payload["offer_robux"] = trade['offer_robux']
    
    # Debug: Print payload
    print(f"DEBUG: Payload: {json.dumps(payload)}")
    
    headers = {
        "Cookie": f"_RoliVerification={roli_verification}",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }
    
    try:
        response = requests.post(url, json=payload, headers=headers, timeout=10)
        
        try:
            response_json = response.json()
        except ValueError:
            response_json = {}

        # Check for both status code and API success flag
        api_success = response.status_code in [200, 201] and response_json.get('success', False)
        
        if api_success:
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
    # Fix encoding for Windows terminals to support emojis
    if sys.platform == 'win32':
        sys.stdout.reconfigure(encoding='utf-8')
        
    # Ensure legitimate file paths by changing to script directory
    os.chdir(os.path.dirname(os.path.abspath(__file__)))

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
            # Create a copy of the trade so we don't modify the original template
            base_trade = trades[current_index]
            trade = base_trade.copy()
            
            # Resolve random and fixed items checking for off-hold status
            resolved_offering = resolve_offer_items(base_trade['offering'], CONFIG['player_id'])
            
            print(f"\n⏰ {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
            print(f"📤 Preparing trade {current_index + 1}/{len(trades)}: {trade['name']}")
            
            if resolved_offering is None:
                print(f"⏭️  Skipping trade '{trade['name']}' due to missing or on-hold items (Waiting 60 seconds).")
                current_index = (current_index + 1) % len(trades)
                time.sleep(60)
                continue
                
            trade['offering'] = resolved_offering
            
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
    'test_mode': False,
    
    # Delay between ads in minutes (Rolimons minimum is 15)
    'delay_minutes': 24,
    
    # Discord webhook settings
    'use_webhook': 0,  # Enable/disable webhook logging
    'webhook_url': "",  # Your Discord webhook URL (optional)
}

# ============================================================================
# END OF CONFIGURATION
# ============================================================================

if __name__ == "__main__":
    main()