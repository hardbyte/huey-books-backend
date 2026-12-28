import stripe

from app.services.stripe_client import STRIPE_API_VERSION, configure_stripe


def test_configured_version_overrides_the_sdk_default(monkeypatch):
    monkeypatch.setattr(stripe, "api_version", "sdk-default")
    monkeypatch.setattr(stripe, "api_key", None)
    configure_stripe()
    assert stripe.api_version == STRIPE_API_VERSION
