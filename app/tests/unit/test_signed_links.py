from datetime import timedelta

import pytest

from app.services import signed_links


def test_round_trip():
    token = signed_links.sign("cheer", {"s": "1"}, timedelta(minutes=5))
    assert signed_links.verify("cheer", token) == {"s": "1"}


def test_bound_to_its_purpose():
    token = signed_links.sign("cheer", {"s": "1"}, timedelta(minutes=5))
    with pytest.raises(signed_links.InvalidLink):
        signed_links.verify("email-preferences", token)


def test_tampered_claims_are_rejected():
    token = signed_links.sign("cheer", {"s": "1"}, timedelta(minutes=5))
    _, mac = token.split(".")
    forged = signed_links.sign("cheer", {"s": "2"}, timedelta(minutes=5)).split(".")[0]
    with pytest.raises(signed_links.InvalidLink):
        signed_links.verify("cheer", f"{forged}.{mac}")


def test_expired_links_are_rejected():
    token = signed_links.sign("cheer", {"s": "1"}, timedelta(seconds=-1))
    with pytest.raises(signed_links.InvalidLink):
        signed_links.verify("cheer", token)


@pytest.mark.parametrize("token", ["", "abc", "a.b.c", "!!!.???"])
def test_malformed_links_are_rejected(token):
    with pytest.raises(signed_links.InvalidLink):
        signed_links.verify("cheer", token)
