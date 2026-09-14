"""Service singletons registered into services.registry at import time."""
from services.registry import registry


def register_all():
    from services.ad_poster import AdPosterService
    from services.trade_alerter import TradeAlertsService
    from services.adurite_deals import DealsService
    from services.discord_sender import DiscordSenderService
    registry.setdefault("poster", AdPosterService())
    registry.setdefault("alerts", TradeAlertsService())
    registry.setdefault("deals", DealsService())
    registry.setdefault("dsender", DiscordSenderService())
