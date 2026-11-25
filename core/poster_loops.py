"""Read the two posting queues, including older shared-loop saves."""
import json
import os
import re

from core import state
from core.routility_ads import requires_routility

PROVIDERS = {"rolimons": "Rolimons", "routility": "RoUtility"}


def safe_save_name(name):
    return re.sub(r"[^\w\- ]+", "", str(name or "")).strip()[:60]


def saves_dir(provider=None):
    parts = ("trade loops", provider) if provider else ("trade loops",)
    path = state.store_path(*parts)
    os.makedirs(path, exist_ok=True)
    return path


def save_path(name, provider=None):
    return os.path.join(saves_dir(provider), safe_save_name(name) + ".json")


def read_save(name, provider=None):
    with open(save_path(name, provider), encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, dict):
        raise ValueError("Invalid loop save")
    return data


def _trades(value):
    return [trade for trade in value if isinstance(trade, dict)] if isinstance(value, list) else []


def read(data, legacy_key="trade_loop"):
    grouped = data.get("trade_loops")
    if isinstance(grouped, dict):
        rolimons = _trades(grouped.get("rolimons"))
        routility = _trades(grouped.get("routility"))
    else:
        rolimons = routility = _trades(data.get(legacy_key))
    return {
        "rolimons": [trade for trade in rolimons if not requires_routility(trade)],
        "routility": list(routility),
    }


def read_saved_loops(data, provider=None):
    """Determine which site owns a saved loop, including old flat saves."""
    if isinstance(data.get("trade_loops"), dict):
        return read(data)
    trades = _trades(data.get("trades"))
    site = provider or ("routility" if any(map(requires_routility, trades)) else "rolimons")
    return {key: trades if key == site else [] for key in PROVIDERS}


def signature(trades):
    try:
        return json.dumps(trades, sort_keys=True)
    except (TypeError, ValueError):
        return None
