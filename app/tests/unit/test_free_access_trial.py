from datetime import datetime, timedelta

from app.models.subscription import Subscription, SubscriptionType
from app.services.school_access import (
    CONTRIBUTION_GRANT_SOURCE,
    INVITE_GRANT_SOURCE,
    INVOICE_PENDING_GRANT_SOURCE,
    STAFF_COMP_GRANT_SOURCE,
)
from app.services.school_billing_status import free_access_trial_end

NOW = datetime(2026, 12, 11, 9, 0, 0)


def _grant(source, expiration, *, is_active=True, customer=""):
    return Subscription(
        id=f"grant_{source}_{expiration.isoformat()}",
        type=SubscriptionType.SCHOOL,
        stripe_customer_id=customer,
        is_active=is_active,
        expiration=expiration,
        product_id="comp",
        info={"source": source} if source else {},
    )


def test_no_grant_means_paying_now():
    assert free_access_trial_end([], NOW) is None


def test_trial_ends_with_the_latest_free_grant():
    invite_end = NOW + timedelta(days=90)
    staff_end = NOW + timedelta(days=30)
    subscriptions = [
        _grant(INVITE_GRANT_SOURCE, invite_end),
        _grant(STAFF_COMP_GRANT_SOURCE, staff_end),
    ]

    assert free_access_trial_end(subscriptions, NOW) == invite_end


def test_contribution_grant_counts_as_free_access():
    end = NOW + timedelta(days=30)
    assert free_access_trial_end([_grant(CONTRIBUTION_GRANT_SOURCE, end)], NOW) == end


def test_grant_under_48_hours_away_means_paying_now():
    assert (
        free_access_trial_end(
            [_grant(INVITE_GRANT_SOURCE, NOW + timedelta(hours=48))], NOW
        )
        is None
    )
    end = NOW + timedelta(hours=49)
    assert free_access_trial_end([_grant(INVITE_GRANT_SOURCE, end)], NOW) == end


def test_grant_beyond_stripe_longest_trial_means_no_trial():
    assert (
        free_access_trial_end(
            [_grant(STAFF_COMP_GRANT_SOURCE, NOW + timedelta(days=731))], NOW
        )
        is None
    )


def test_ignores_inactive_expired_and_billing_rows():
    subscriptions = [
        _grant(INVITE_GRANT_SOURCE, NOW + timedelta(days=60), is_active=False),
        _grant(INVITE_GRANT_SOURCE, NOW - timedelta(days=1)),
        _grant(INVOICE_PENDING_GRANT_SOURCE, NOW + timedelta(days=44)),
        _grant(None, NOW + timedelta(days=365), customer="cus_paid"),
    ]

    assert free_access_trial_end(subscriptions, NOW) is None
