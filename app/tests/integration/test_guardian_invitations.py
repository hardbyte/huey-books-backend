"""A grown-up invites another grown-up to look after some of their children."""

import re
from datetime import datetime, timedelta

import pytest
from sqlalchemy import delete, select

from app.api.dependencies.security import create_user_access_token
from app.models.guardian_invitation import GuardianInvitation
from app.models.product import Product
from app.models.reader_guardian import ReaderGuardian
from app.models.subscription import Subscription
from app.models.supporter import Supporter
from app.models.user import User, UserAccountType
from app.services import guardians
from app.tests.integration.test_reader_guardians import (
    two_households as two_households,  # noqa: F401
)
from app.tests.util.random_strings import random_lower_string


@pytest.fixture()
def outbox(monkeypatch):
    sent = []

    async def capture(db, email_data, **kwargs):
        sent.append(email_data)

    monkeypatch.setattr(guardians, "send_email_reliable", capture)
    return sent


def _headers(user_id) -> dict:
    return {"Authorization": f"bearer {create_user_access_token(User(id=user_id))}"}


def _token(email_data) -> str:
    return re.search(r"token=([\w-]+)", email_data["text_content"]).group(1)


def _email_of(session, user_id) -> str:
    return session.scalar(select(User.email).where(User.id == user_id))


def _invite(client, headers, email, child_ids, name="Sam"):
    return client.post(
        "/v1/family/guardian-invitations",
        headers=headers,
        json={"name": name, "email": email, "child_ids": [str(c) for c in child_ids]},
    )


def _guardian_ids(session, child_id):
    session.expire_all()
    return set(
        session.scalars(
            select(ReaderGuardian.user_id).where(ReaderGuardian.reader_id == child_id)
        )
    )


@pytest.fixture()
def shared(client, session, two_households, outbox):
    """Pat invites Sam to look after Ava, and Sam accepts."""
    (pat_id, pat_headers, ava_id), (sam_id, sam_headers, leo_id) = two_households
    sam_email = _email_of(session, sam_id)
    invited = _invite(client, pat_headers, sam_email.upper(), [ava_id])
    assert invited.status_code == 201, invited.text
    accepted = client.post(
        "/v1/guardian-invitations/accept",
        headers=sam_headers,
        json={"token": _token(outbox[0])},
    )
    assert accepted.status_code == 200, accepted.text
    return two_households


def test_a_grown_up_invites_another_who_accepts(
    client, session, two_households, outbox
):
    (pat_id, pat_headers, ava_id), (sam_id, sam_headers, leo_id) = two_households
    sam_email = _email_of(session, sam_id)

    invited = _invite(client, pat_headers, sam_email, [ava_id])
    assert invited.status_code == 201, invited.text
    [mail] = outbox
    assert mail["to_emails"] == [sam_email]
    assert mail["subject"] == "Pat invited you to help with Ava's reading"
    assert mail["reply_to"] == _email_of(session, pat_id)
    token = _token(mail)

    listed = client.get(f"/v1/family/children/{ava_id}/guardians", headers=pat_headers)
    assert [i["email"] for i in listed.json()["invitations"]] == [sam_email]

    preview = client.post("/v1/guardian-invitations/preview", json={"token": token})
    assert preview.status_code == 200, preview.text
    assert preview.json()["inviter_first_name"] == "Pat"
    assert preview.json()["email_hint"].endswith(sam_email.split("@")[1])
    assert "Ava" not in preview.text

    accepted = client.post(
        "/v1/guardian-invitations/accept", headers=sam_headers, json={"token": token}
    )
    assert accepted.status_code == 200, accepted.text
    assert [c["name"] for c in accepted.json()["children"]] == ["Ava"]
    assert _guardian_ids(session, ava_id) == {pat_id, sam_id}
    joined = outbox[-1]
    assert joined["to_emails"] == [_email_of(session, pat_id)]
    assert "Ava" in joined["subject"]

    again = client.post(
        "/v1/guardian-invitations/accept", headers=sam_headers, json={"token": token}
    )
    assert again.status_code == 200

    names = {
        c["name"] for c in client.get("/v1/family/children", headers=sam_headers).json()
    }
    assert names == {"Ava", "Leo"}
    pat_view = client.get(
        f"/v1/family/children/{ava_id}/guardians", headers=pat_headers
    )
    people = {g["name"]: g for g in pat_view.json()["guardians"]}
    assert pat_view.json()["invitations"] == []
    assert people["Pat"]["is_you"] and people["Pat"]["is_creator"]
    assert people["Sam"]["can_remove"] is True


def test_accepting_needs_the_invited_address(client, session, two_households, outbox):
    (pat_id, pat_headers, ava_id), (sam_id, sam_headers, _) = two_households
    _invite(client, pat_headers, f"{random_lower_string(8)}@example.com", [ava_id])
    response = client.post(
        "/v1/guardian-invitations/accept",
        headers=sam_headers,
        json={"token": _token(outbox[0])},
    )
    assert response.status_code == 403
    assert _guardian_ids(session, ava_id) == {pat_id}


def test_a_supporter_becomes_a_parent_on_accepting(
    client, session, two_households, outbox
):
    (pat_id, pat_headers, ava_id), _ = two_households
    nana = Supporter(name="Jo", email=f"{random_lower_string(8)}@example.com")
    session.add(nana)
    session.commit()
    nana_id = nana.id
    try:
        _invite(client, pat_headers, nana.email, [ava_id], name="Jo")
        accepted = client.post(
            "/v1/guardian-invitations/accept",
            headers=_headers(nana_id),
            json={"token": _token(outbox[0])},
        )
        assert accepted.status_code == 200, accepted.text
        session.expire_all()
        assert session.get(User, nana_id).type == UserAccountType.PARENT
        listed = client.get("/v1/family/children", headers=_headers(nana_id))
        assert [c["name"] for c in listed.json()] == ["Ava"]
    finally:
        session.rollback()
        session.execute(delete(User).where(User.id == nana_id))
        session.commit()


def test_staff_accounts_cannot_accept(
    client, session, two_households, outbox, test_wrivetedadmin_account
):
    (pat_id, pat_headers, ava_id), _ = two_households
    admin_id, admin_email = (
        test_wrivetedadmin_account.id,
        test_wrivetedadmin_account.email,
    )
    _invite(client, pat_headers, admin_email, [ava_id])
    response = client.post(
        "/v1/guardian-invitations/accept",
        headers=_headers(admin_id),
        json={"token": _token(outbox[0])},
    )
    assert response.status_code == 403
    assert "school or staff" in response.json()["detail"]


def test_withdrawn_and_expired_invitations_stop_working(
    client, session, two_households, outbox
):
    (pat_id, pat_headers, ava_id), (sam_id, sam_headers, _) = two_households
    sam_email = _email_of(session, sam_id)
    first = _invite(client, pat_headers, sam_email, [ava_id]).json()
    revoked = client.delete(
        f"/v1/family/guardian-invitations/{first['id']}", headers=sam_headers
    )
    assert revoked.status_code == 404
    revoked = client.delete(
        f"/v1/family/guardian-invitations/{first['id']}", headers=pat_headers
    )
    assert revoked.status_code == 204
    token = _token(outbox[0])
    assert (
        client.post(
            "/v1/guardian-invitations/preview", json={"token": token}
        ).status_code
        == 404
    )

    _invite(client, pat_headers, sam_email, [ava_id])
    session.execute(
        GuardianInvitation.__table__.update()
        .where(GuardianInvitation.invited_by == pat_id)
        .values(expires_at=datetime.utcnow() - timedelta(minutes=1))
    )
    session.commit()
    expired = client.post(
        "/v1/guardian-invitations/accept",
        headers=sam_headers,
        json={"token": _token(outbox[1])},
    )
    assert expired.status_code == 404
    assert _guardian_ids(session, ava_id) == {pat_id}


def test_you_cannot_invite_someone_already_looking_after_the_child(
    client, session, shared
):
    (pat_id, pat_headers, ava_id), (sam_id, _, _) = shared
    response = _invite(client, pat_headers, _email_of(session, sam_id), [ava_id])
    assert response.status_code == 409
    other = _invite(client, pat_headers, "someone@example.com", [ava_id])
    assert other.status_code == 201
    leo_id = shared[1][2]
    not_mine = _invite(client, pat_headers, "someone@example.com", [leo_id])
    assert not_mine.status_code == 404


def test_leaving_and_removing(client, session, shared):
    (pat_id, pat_headers, ava_id), (sam_id, sam_headers, _) = shared
    url = f"/v1/family/children/{ava_id}"

    assert (
        client.delete(f"{url}/guardians/{pat_id}", headers=sam_headers).status_code
        == 403
    )
    assert client.delete(url, headers=pat_headers).status_code == 409
    assert client.delete(url, headers=sam_headers).status_code == 409

    assert (
        client.delete(f"{url}/guardians/{sam_id}", headers=pat_headers).status_code
        == 204
    )
    assert _guardian_ids(session, ava_id) == {pat_id}
    assert client.get(f"{url}/guardians", headers=sam_headers).status_code == 404
    assert (
        client.delete(f"{url}/guardians/{pat_id}", headers=pat_headers).status_code
        == 409
    )


def test_a_grown_up_can_leave(client, session, shared):
    (pat_id, _, ava_id), (sam_id, sam_headers, _) = shared
    url = f"/v1/family/children/{ava_id}/guardians/{sam_id}"
    assert client.delete(url, headers=sam_headers).status_code == 204
    assert _guardian_ids(session, ava_id) == {pat_id}


def test_a_new_child_is_shared_with_the_other_grown_ups(client, session, shared):
    (pat_id, pat_headers, ava_id), (sam_id, sam_headers, leo_id) = shared
    co = client.get("/v1/family/co-guardians", headers=pat_headers).json()
    assert [g["user_id"] for g in co] == [str(sam_id)]

    added = client.post(
        "/v1/family/children",
        headers=pat_headers,
        json={"name": "Mia", "share_with": [str(sam_id)]},
    )
    assert added.status_code == 201, added.text
    mia_id = added.json()["id"]
    try:
        names = {
            c["name"]
            for c in client.get("/v1/family/children", headers=sam_headers).json()
        }
        assert names == {"Ava", "Leo", "Mia"}
        stranger = client.post(
            "/v1/family/children",
            headers=sam_headers,
            json={"name": "Zed", "share_with": [str(pat_id), str(ava_id)]},
        )
        assert stranger.status_code == 422
    finally:
        session.rollback()
        session.execute(delete(User).where(User.id == mia_id))
        session.commit()


def test_other_grown_ups_see_who_supports_the_family(client, session, shared):
    (pat_id, _, _), (sam_id, sam_headers, _) = shared
    product_id = f"price_{random_lower_string(8)}"
    session.merge(Product(id=product_id, name="Growing Reader"))
    session.add(
        Subscription(
            id=f"sub_{random_lower_string(8)}",
            parent_id=pat_id,
            stripe_customer_id="cus_guardian_test",
            is_active=True,
            expiration=datetime.utcnow() + timedelta(days=30),
            product_id=product_id,
        )
    )
    session.commit()
    try:
        status = client.get("/v1/family/membership", headers=sam_headers).json()
        assert status["supporting"] is False
        assert status["supported_by"] == "Pat"
        assert status["can_manage"] is False
    finally:
        session.execute(delete(Subscription).where(Subscription.parent_id == pat_id))
        session.execute(delete(Product).where(Product.id == product_id))
        session.commit()


def test_an_invitation_stops_working_when_its_sender_leaves(
    client, session, shared, outbox
):
    (pat_id, pat_headers, ava_id), (sam_id, sam_headers, _) = shared
    nana = Supporter(name="Jo", email=f"{random_lower_string(8)}@example.com")
    session.add(nana)
    session.commit()
    nana_id = nana.id
    try:
        invited = _invite(client, sam_headers, nana.email, [ava_id], name="Jo")
        assert invited.status_code == 201, invited.text
        token = _token(outbox[-1])
        removed = client.delete(
            f"/v1/family/children/{ava_id}/guardians/{sam_id}", headers=pat_headers
        )
        assert removed.status_code == 204

        accepted = client.post(
            "/v1/guardian-invitations/accept",
            headers=_headers(nana_id),
            json={"token": token},
        )
        assert accepted.status_code == 404
        assert _guardian_ids(session, ava_id) == {pat_id}
    finally:
        session.rollback()
        session.execute(delete(User).where(User.id == nana_id))
        session.commit()


def test_replaying_an_accepted_invitation_shows_only_current_children(
    client, session, two_households, outbox
):
    (pat_id, pat_headers, ava_id), (sam_id, sam_headers, _) = two_households
    _invite(client, pat_headers, _email_of(session, sam_id), [ava_id])
    token = _token(outbox[0])
    body = {"token": token}
    assert (
        client.post(
            "/v1/guardian-invitations/accept", headers=sam_headers, json=body
        ).status_code
        == 200
    )
    client.delete(
        f"/v1/family/children/{ava_id}/guardians/{sam_id}", headers=pat_headers
    )
    replay = client.post(
        "/v1/guardian-invitations/accept", headers=sam_headers, json=body
    )
    assert replay.status_code == 200
    assert replay.json()["children"] == []


def test_a_shared_child_is_in_the_profile_list(client, shared):
    (pat_id, _, ava_id), (sam_id, sam_headers, leo_id) = shared
    me = client.get("/v1/auth/me", headers=sam_headers).json()
    assert {c["id"] for c in me["user"]["children"]} == {str(ava_id), str(leo_id)}


def test_a_supporter_who_becomes_a_grown_up_stops_being_a_supporter(
    client, session, two_households, outbox
):
    """A parent first invited to cheer as "Mum" is made a grown-up instead."""
    from app.models.supporter_reader_association import SupporterReaderAssociation

    (pat_id, pat_headers, ava_id), _ = two_households
    mum = Supporter(name="Sarah", email=f"{random_lower_string(8)}@example.com")
    session.add(mum)
    session.commit()
    mum_id, mum_email = mum.id, mum.email
    session.add(
        SupporterReaderAssociation(
            supporter_id=mum_id, reader_id=ava_id, supporter_nickname="Mum"
        )
    )
    session.commit()
    try:
        listed = client.get(
            f"/v1/family/children/{ava_id}/supporters", headers=pat_headers
        ).json()
        [supporter] = listed["supporters"]
        assert supporter["email"] == mum_email

        _invite(client, pat_headers, supporter["email"], [ava_id], name="Sarah")
        accepted = client.post(
            "/v1/guardian-invitations/accept",
            headers=_headers(mum_id),
            json={"token": _token(outbox[0])},
        )
        assert accepted.status_code == 200, accepted.text
        assert _guardian_ids(session, ava_id) == {pat_id, mum_id}
        listed = client.get(
            f"/v1/family/children/{ava_id}/supporters", headers=pat_headers
        ).json()
        assert listed["supporters"] == []
    finally:
        session.rollback()
        session.execute(delete(User).where(User.id == mum_id))
        session.commit()


def _invite_supporter(client, headers, child_id, email):
    return client.post(
        f"/v1/family/children/{child_id}/supporter-invitations",
        headers=headers,
        json={"name": "Sam", "email": email, "nickname": "Dad"},
    )


def test_a_grown_up_cannot_be_invited_as_a_supporter(client, session, shared):
    (pat_id, pat_headers, ava_id), (sam_id, _, _) = shared
    refused = _invite_supporter(
        client, pat_headers, ava_id, _email_of(session, sam_id).upper()
    )
    assert refused.status_code == 409, refused.text
    assert "already looks after" in refused.json()["detail"]


def test_someone_invited_as_a_grown_up_cannot_be_invited_as_a_supporter(
    client, session, two_households, outbox
):
    (_, pat_headers, ava_id), _ = two_households
    email = f"{random_lower_string(8)}@example.com"
    assert _invite(client, pat_headers, email, [ava_id]).status_code == 201
    refused = _invite_supporter(client, pat_headers, ava_id, email)
    assert refused.status_code == 409, refused.text
