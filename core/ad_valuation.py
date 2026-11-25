"""Price trade-ad components in the selected alert or display basis."""
from decimal import Decimal, DecimalException, InvalidOperation
from math import isfinite

BASIS_LABELS = {"rolimons_value": "Rolimons", "routility_value": "RoUtility", "routility_usd": "USD"}
DEFAULT_BASIS = "rolimons_value"
USD_BASIS = "routility_usd"
CASH_FIELDS = ("offer_usd", "request_usd")


def item_filters(config):
    """Migrate ranges from the former global selector, preferring its active source."""
    saved = config.get("item_value_filters")
    if isinstance(saved, dict):
        return saved
    by_basis = config.get("value_filters_by_basis")
    if not isinstance(by_basis, dict) or not by_basis:
        return None
    sources = {**by_basis, DEFAULT_BASIS: config.get("value_filters")}
    active = config.get("alert_value_basis")
    order = sorted(BASIS_LABELS, key=lambda basis: basis == active)
    return {str(item): dict(bounds, basis=basis)
            for basis in order if isinstance(sources.get(basis), dict)
            for item, bounds in sources[basis].items() if isinstance(bounds, dict)}


def amount(value, *, cents=False):
    if type(value) not in (str, int, float, Decimal) or len(str(value)) > 32:
        return None
    try:
        number = Decimal(str(value))
        if not number.is_finite() or not 0 <= number <= 10**9:
            return None
        if cents and number != number.quantize(Decimal("0.01")):
            return None
        return number
    except (ValueError, InvalidOperation):
        return None


def has_cash(trade):
    return any(trade.get(field) for field in CASH_FIELDS)


def cash_caption(trade):
    amounts = []
    for key, label in zip(CASH_FIELDS, ("offered", "requested")):
        cash = amount(trade.get(key, 0))
        if cash:
            amounts.append(f"${cash:,.2f} {label}")
    return "USD cash · " + ", ".join(amounts) if amounts else ""


def valid_loop_cash(trades):
    return all(not isinstance(trade, dict) or all(
        key not in trade or amount(trade[key], cents=True) is not None
        for key in CASH_FIELDS
    ) for trade in trades)


def needs_robux_rate(trade, basis, *, sides=("offer", "request")):
    currency = "robux" if basis == USD_BASIS else "usd"
    return any(trade.get(side + "_" + currency) for side in sides)


def price_trade(trade, basis, prices, rate, *, sides=("offer", "request")):
    """Return item prices and complete side totals, or None for missing inputs."""
    if not rate and needs_robux_rate(trade, basis, sides=sides):
        return None
    valued = dict(trade)
    for side in sides:
        robux_multiplier = Decimal("0.7") if side == "offer" else Decimal(1)
        items = []
        total = Decimal(0)
        for item in trade[side + "_items"]:
            price = Decimal(0) if item.get("is_tag") else amount(
                item["value"] if basis == DEFAULT_BASIS else prices.get(str(item["id"]), {}).get(basis)
            )
            if price is None:
                return None
            items.append(dict(item, value=float(price)))
            total += price
        actual_cash = amount(trade.get(side + "_usd", 0))
        if actual_cash is None:
            return None
        if basis == USD_BASIS:
            total += actual_cash
            robux = trade.get(side + "_robux") or 0
            if robux:
                total += Decimal(robux) * robux_multiplier * rate / 1000
        elif actual_cash:
            try:
                # A Robux-equivalent unit counts as one unit of item Value.
                total += actual_cash * 1000 / rate
            except DecimalException:
                return None
        value = float(total)
        if not isfinite(value):
            return None
        valued[side + "_items"] = items
        valued[side + "_value"] = value
    valued["value_basis"] = basis
    return valued
