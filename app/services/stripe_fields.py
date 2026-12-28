"""Version-safe field access for Stripe objects.

stripe-python v15 removed dict-style ``.get()`` from resource objects
(``StripeObject``) — calling it raises ``AttributeError``. Our webhook payloads
arrive as plain dicts (JSON from Cloud Tasks), but objects returned by
``.retrieve()`` / ``.create()`` are resource objects. ``stripe_field`` reads a
field safely from either, preserving the ``.get(key, default)`` semantics the
code relied on.
"""

from typing import Any


def stripe_field(stripe_object: Any, key: str, default: Any = None) -> Any:
    if stripe_object is None:
        return default
    if not isinstance(stripe_object, dict) and hasattr(stripe_object, "to_dict"):
        stripe_object = stripe_object.to_dict()
    if isinstance(stripe_object, dict):
        return stripe_object.get(key, default)
    return default


def subscription_period_end(subscription: Any) -> int | None:
    """Return when a subscription's current billing period ends, as a Unix time.

    Stripe API versions from 2025-03-31 report it on each subscription item; events
    created under an earlier version carry it on the subscription itself.
    """
    period_end = stripe_field(subscription, "current_period_end")
    if period_end is not None:
        return period_end
    items = (stripe_field(subscription, "items") or {}).get("data") or []
    return items[0].get("current_period_end") if items else None
