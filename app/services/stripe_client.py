"""Stripe SDK configuration shared by every caller."""

import stripe

from app.config import get_settings

# Each stripe-python release defaults to the newest API version, so without this
# an SDK upgrade would also change request and response shapes. Move it together
# with the webhook endpoint's version.
STRIPE_API_VERSION = "2026-08-26.dahlia"


def configure_stripe() -> None:
    stripe.api_key = get_settings().STRIPE_SECRET_KEY
    stripe.api_version = STRIPE_API_VERSION
