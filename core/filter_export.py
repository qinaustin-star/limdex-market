"""Re-run the extension's catalog export filters server-side.

The Chrome extension exports items by applying its filter state (native
Rolimons range filters + demand/trend/rare/projected toggles, upmark %,
custom numeric filters, deleted items, drop detection) to the /catalog page's
embedded item_details blob. This module mirrors that pipeline in Python:
scrape the same blob, then evaluate a staged filter snapshot (the extension's
raw rcf_* localStorage keys, staged via native messaging) against it so the
App can re-derive the export on fresh data without running the extension.

Blob rows are the 26-field /catalog layout:
[5] best price [7] sellers [8] rap [9] owners [11] total copies
[12] deleted copies [13] premium copies [14] hoarded copies
[16] value [17] demand [18] trend [19] projected
[21] rare [22] default value [24] type flag (1=asset 2=bundle)
Keys are "1:<item_id>" (asset) or "2:<item_id>" (bundle).
"""
import json
import math
import re
import time

import requests

CATALOG_PAGE_URL = "https://www.rolimons.com/catalog"
BLOB_TTL = 1800
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

_CACHE = {"at": 0.0, "data": None}

# 26-field /catalog layout indices
BP, SELLERS, RAP, OWNERS = 5, 7, 8, 9
COPIES, DELETED_COPIES, PREM_COPIES, HOARDED_COPIES = 11, 12, 13, 14
VALUE, DEMAND, TREND, PROJECTED, RARE, DEFAULT_VALUE = 16, 17, 18, 19, 21, 22
TYPE_FLAG = 24
ITEM_ID = 25

DEMAND_VALUES = {"amazing": 4, "high": 3, "normal": 2, "low": 1, "terrible": 0}
TREND_VALUES = {"lowering": 0, "unstable": 1, "stable": 2, "raising": 3,
                "fluctuating": 4}
ASSET_TYPES = ["hats", "faces", "gears", "hair-accessories",
               "face-accessories", "neck-accessories", "shoulder-accessories",
               "front-accessories", "back-accessories", "waist-accessories",
               "jacket-accessories", "sweater-accessories",
               "dress-skirt-accessories"]
BUNDLE_TYPES = ["shoes", "dynamic-head"]

# Native button ids that map onto blob data; anything else (asset/bundle
# subtypes, tablets, unobtainables) has no per-item field in the blob.
DATA_BUTTONS = ([f"filter-button-demand-{s}" for s in DEMAND_VALUES]
                + [f"filter-button-trend-{s}" for s in TREND_VALUES]
                + ["filter-button-demand-unassigned", "filter-button-trend-unassigned",
                   "filter-button-category-only-rares",
                   "filter-button-category-only-projecteds"])
SKIPPED_BUTTONS = ([f"filter-button-asset-types-{s}" for s in ASSET_TYPES]
                   + [f"filter-button-bundle-types-{s}" for s in BUNDLE_TYPES]
                   + ["filter-button-category-tablets",
                      "filter-button-category-unobtainables"])


# ---- blob scrape + parse ----------------------------------------------------

def _scan_bracket(text, start):
    """String-aware scan from '[' (at start) to its matching ']'.
    Returns index one past the closing bracket."""
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return i + 1
    raise ValueError("unterminated array in item_details blob")


_BLOB_KEY_RE = re.compile(r'"(\d+:\d+)":\[')


def parse_item_details(html):
    """Extract the embedded item_details object -> {key: row list}."""
    m = re.search(r"item_details\s*=\s*\{", html)
    if not m:
        raise ValueError("item_details blob not found in page HTML")
    obj_start = m.end() - 1  # at '{'
    # object itself is wrapped in {} not [], so reuse the scanner by treating
    # '{' as a depth-1 bracket: scan for the matching '}'
    obj_end = None
    depth, in_str, esc = 0, False, False
    for i in range(obj_start, len(html)):
        c = html[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                obj_end = i + 1
                break
    else:
        raise ValueError("unterminated item_details object")
    obj_text = html[obj_start:obj_end]
    out = {}
    pos = 0
    while True:
        km = _BLOB_KEY_RE.search(obj_text, pos)
        if not km:
            break
        arr_start = km.end() - 1
        arr_end = _scan_bracket(obj_text, arr_start)
        try:
            row = json.loads(obj_text[arr_start:arr_end])
        except ValueError:
            row = None
        if isinstance(row, list):
            out[km.group(1)] = row
        pos = arr_end
    if not out:
        raise ValueError("item_details blob is empty")
    return out


def get_blob(fetcher=None, now=None):
    """item_details blob from the live /catalog page (BLOB_TTL cache)."""
    at = (now or time.time)()
    if _CACHE["data"] is None or at - _CACHE["at"] >= BLOB_TTL:
        get = fetcher or requests.get
        resp = get(CATALOG_PAGE_URL, timeout=25, headers={"User-Agent": _UA})
        resp.raise_for_status()
        _CACHE["data"] = parse_item_details(resp.text)
        _CACHE["at"] = at
    return _CACHE["data"]


# ---- filter snapshot -> structured filter -----------------------------------

def _num(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v == v else None


def _txt_range(snapshot, prop):
    """(lo, hi) floats from the native textbox keys; None = unset."""
    lo = _num(snapshot.get("rcf_native_txt_filter-%s-min" % prop, ""))
    hi = _num(snapshot.get("rcf_native_txt_filter-%s-max" % prop, ""))
    return (lo, hi)


def _custom_range(snapshot, fid):
    return (_num(snapshot.get("rcf_custom_%s_min" % fid, "")),
            _num(snapshot.get("rcf_custom_%s_max" % fid, "")))


def build_filter(snapshot):
    """Parse the raw rcf_* key dict into (filter_struct, skipped_names)."""
    snapshot = snapshot or {}

    def btn(suffix):
        return snapshot.get("rcf_native_btn_filter-button-" + suffix) == "true"

    f = {
        "value": _txt_range(snapshot, "value"),
        "rap": _txt_range(snapshot, "rap"),
        "bp": _txt_range(snapshot, "best-price"),
        "avail": _txt_range(snapshot, "available-copies"),
        "prem": _txt_range(snapshot, "premium-copies"),
        "upmark": (_num(snapshot.get("rcf_premium_min", "")),
                   _num(snapshot.get("rcf_premium_max", ""))),
        "copies": _custom_range(snapshot, "copies"),
        "hoarded": _custom_range(snapshot, "hoarded"),
        "sellers": _custom_range(snapshot, "sellers"),
        "owners": _custom_range(snapshot, "owners"),
    }

    f["demand"] = sorted({DEMAND_VALUES[s] for s in DEMAND_VALUES
                          if btn("demand-" + s)})
    f["demand_unassigned"] = btn("demand-unassigned")
    f["trend"] = sorted({TREND_VALUES[s] for s in TREND_VALUES
                         if btn("trend-" + s)})
    f["trend_unassigned"] = btn("trend-unassigned")
    f["rares"] = btn("category-only-rares")
    f["projecteds"] = btn("category-only-projecteds")

    asset_on = any(btn("asset-types-" + s) for s in ASSET_TYPES)
    bundle_on = any(btn("bundle-types-" + s) for s in BUNDLE_TYPES)
    # Subtype buttons carry no per-item data in the blob; the asset/bundle
    # split is the only part we can honor faithfully.
    if asset_on and not bundle_on:
        f["types"] = ("1",)
    elif bundle_on and not asset_on:
        f["types"] = ("2",)
    else:
        f["types"] = ()

    skipped = []
    for full_id in SKIPPED_BUTTONS:
        if btn(full_id[len("filter-button-"):]):
            skipped.append(full_id)

    deleted = set()
    try:
        parsed = json.loads(snapshot.get("rcf_deleted_items") or "[]")
        if isinstance(parsed, list):
            deleted = {str(x) for x in parsed}
    except ValueError:
        pass
    f["deleted"] = deleted

    f["drop"] = snapshot.get("rcf_drop_enabled") == "true"
    f["drop_cfg"] = None
    if f["drop"]:
        try:
            cfg = json.loads(snapshot.get("rcf_drop_cfg") or "")
            if isinstance(cfg, dict):
                f["drop_cfg"] = cfg
        except ValueError:
            pass
    return f, skipped


def _get(item, i):
    return item[i] if isinstance(item, list) and i < len(item) else None


def _numf(v):
    return v if isinstance(v, (int, float)) and v == v else None


def _in_range(v, rng):
    lo, hi = rng
    if not isinstance(v, (int, float)):
        return False  # null/missing never passes an active range
    if lo is not None and v < lo:
        return False
    if hi is not None and v > hi:
        return False
    return True


def _active(rng):
    return rng[0] is not None or rng[1] is not None


def _flagged(item, idx):
    return _numf(_get(item, idx)) == 1


def _toggle_passes(item, idx, active_values, unassigned):
    if not active_values and not unassigned:
        return True
    v = _numf(_get(item, idx))
    if v is None:
        return bool(unassigned)
    return int(v) in active_values


def _custom_value(item, fid):
    total = _numf(_get(item, COPIES))
    if fid == "copies":
        return total
    if fid == "hoarded":
        total, deleted, hoarded = (_get(item, idx) for idx in (COPIES, DELETED_COPIES, HOARDED_COPIES))
        try:
            if any(type(v) not in (int, float) or not math.isfinite(v) for v in (total, deleted, hoarded)):
                return None
        except OverflowError:
            return None
        available = total - deleted
        if total <= 0 or deleted < 0 or available <= 0 or not 0 <= hoarded <= available:
            return None
        return (hoarded / available) * 100
    if fid == "sellers":
        return _numf(_get(item, SELLERS))
    if fid == "owners":
        return _numf(_get(item, OWNERS))
    return None


# Match Catalog and Trades even when replaying an older staged filter.
DEFAULT_VALUE_TIERS = (
    3000, 3500, 4000, 4500, 5000, 6000, 7000, 8000, 9000, 10000,
    11000, 12000, 13000, 14000, 15000, 16000, 18000, 20000, 22000, 24000,
    26000, 28000, 30000, 32000, 35000, 38000, 40000, 42000, 45000, 48000,
    50000, 55000, 60000, 65000, 70000, 75000, 80000, 85000, 90000, 95000,
    100000,
)


def _is_drop_candidate(item, cfg):
    """Mirror of the extension's isDropCandidate (content.js)."""
    value = _numf(_get(item, VALUE))
    if value is None or value <= 0:
        value = _numf(_get(item, DEFAULT_VALUE))
    if value is None or value <= 0:
        return False
    try:
        if value > float(cfg.get("max_value_threshold", 100000)):
            return False
    except (TypeError, ValueError):
        return False
    whitelist = cfg.get("whitelist") or []
    if str(_get(item, ITEM_ID)) in [str(w) for w in whitelist]:
        return False
    prev = None
    for t in DEFAULT_VALUE_TIERS:
        if t < value:
            prev = t
    if prev is None:
        return False
    tol = None
    for r in (cfg.get("price_ranges") or []):
        try:
            if value >= float(r.get("low")) and value <= float(r.get("high")):
                tol = float(r.get("tol"))
        except (TypeError, ValueError, AttributeError):
            continue
    if tol is None:
        return False
    rap, bp = _numf(_get(item, RAP)), _numf(_get(item, BP))
    if rap is None or bp is None:
        return False
    if _flagged(item, PROJECTED):
        return bp < prev
    if rap < prev and bp < prev:
        return True
    if rap >= prev and bp < prev - tol:
        return True
    if bp >= prev and rap < prev - tol:
        return True
    return False


def passes(item, key, f):
    """One blob row vs. one parsed filter struct."""
    if f["types"] and key.split(":", 1)[0] not in f["types"]:
        return False
    total, prem = _numf(_get(item, COPIES)), _numf(_get(item, PREM_COPIES))
    deleted = _numf(_get(item, DELETED_COPIES))
    if _active(f["value"]) and not _in_range(_numf(_get(item, DEFAULT_VALUE)), f["value"]):
        return False
    if _active(f["rap"]) and not _in_range(_numf(_get(item, RAP)), f["rap"]):
        return False
    if _active(f["bp"]) and not _in_range(_numf(_get(item, BP)), f["bp"]):
        return False
    if _active(f["avail"]) and not _in_range(
            total - deleted if total is not None and deleted is not None else None,
            f["avail"]):
        return False
    if _active(f["prem"]) and not _in_range(prem, f["prem"]):
        return False
    if not _toggle_passes(item, DEMAND, f["demand"], f["demand_unassigned"]):
        return False
    if not _toggle_passes(item, TREND, f["trend"], f["trend_unassigned"]):
        return False
    if f["rares"] and not _flagged(item, RARE):
        return False
    if f["projecteds"] and not _flagged(item, PROJECTED):
        return False
    if _active(f["upmark"]):
        bp = _numf(_get(item, BP))
        if bp is None or bp <= 0:
            return False
        base = _numf(_get(item, VALUE))
        if base is None or base <= 0:
            base = _numf(_get(item, RAP))
        if base is None or base <= 0:
            return False
        if not _in_range((bp - base) / base * 100, f["upmark"]):
            return False
    for fid, rng in (("copies", f["copies"]), ("hoarded", f["hoarded"]),
                     ("sellers", f["sellers"]), ("owners", f["owners"])):
        if _active(rng) and not _in_range(_custom_value(item, fid), rng):
            return False
    if f["drop"] and _is_drop_candidate(item, f["drop_cfg"] or {}):
        return False
    return True


def evaluate_filters(snapshot, blob):
    """Filter the blob with a raw rcf_* snapshot -> (ids, skipped_names).

    ids are numeric item ids in blob order (mirrors the extension's export
    order over the full catalog; the extension walks the site's filtered
    displayable array, but the AND-composition makes order irrelevant)."""
    f, skipped = build_filter(snapshot)
    ids = []
    for key, item in (blob or {}).items():
        if not isinstance(item, list):
            continue
        if key in f["deleted"]:
            continue
        if passes(item, key, f):
            try:
                ids.append(int(key.rsplit(":", 1)[-1]))
            except (ValueError, AttributeError):
                continue
    return ids, skipped
