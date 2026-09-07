"""Service singletons registered into services.registry at import time."""
from services.registry import registry


def register_all():
    from services.ad_poster import AdPosterService
    registry.setdefault("poster", AdPosterService())
    # "alerts" / "deals" register as their phases land (P3 / P4).
