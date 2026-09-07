"""Service singletons registered into services.registry at import time."""
from services.registry import registry


def register_all():
    from services.ad_poster import AdPosterService
    from services.trade_alerter import TradeAlertsService
    registry.setdefault("poster", AdPosterService())
    registry.setdefault("alerts", TradeAlertsService())
    # "deals" registers when its phase lands (P4).
