import pytest
import stripe

from app.services.stripe_fields import subscription_period_end


@pytest.mark.parametrize("as_resource", [False, True])
@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"items": {"data": [{"current_period_end": 200}]}}, 200),
        ({"current_period_end": 100, "items": {"data": [{}]}}, 100),
        ({"items": {"data": []}}, None),
        ({}, None),
    ],
)
def test_period_end_is_found_in_either_api_shape(payload, expected, as_resource):
    subscription = (
        stripe.Subscription.construct_from(payload, "sk_test")
        if as_resource
        else payload
    )
    assert subscription_period_end(subscription) == expected
