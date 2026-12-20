"""A parent manages their children and invites supporters to cheer them on."""

import re

import pytest
from sqlalchemy import delete, select

from app.models.event import Event
from app.models.public_reader import PublicReader
from app.models.supporter_invitation import SupporterInvitation
from app.models.supporter_reader_association import SupporterReaderAssociation
from app.models.user import User, UserAccountType
from app.tests.util.random_strings import random_lower_string


@pytest.fixture()
def sent_emails(monkeypatch):
    sent = []

    async def capture(db, email_data, **kwargs):
        sent.append(email_data)

    monkeypatch.setattr("app.services.family.send_email_reliable", capture)
    return sent


def _token_from(email_data) -> str:
    return re.search(r"token=([\w-]+)", email_data["text_content"]).group(1)


@pytest.fixture()
def parent(client, session, test_user_account, test_user_account_headers):
    # Onboarding promotes the account to a parent in SQL, so read the id first.
    parent_id = test_user_account.id
    response = client.post(
        "/v1/onboarding/family",
        headers=test_user_account_headers,
        json={"parent_name": "Pat", "children": [{"name": "Ava", "age": 8}]},
    )
    assert response.status_code == 200, response.text
    session.expunge(test_user_account)
    yield parent_id, test_user_account_headers

    session.rollback()
    children = select(PublicReader.id).where(PublicReader.parent_id == parent_id)
    session.execute(
        delete(SupporterReaderAssociation).where(
            SupporterReaderAssociation.reader_id.in_(children)
        )
    )
    session.execute(delete(User).where(User.id.in_(children)))
    session.commit()


@pytest.fixture()
def cleanup_emails(session):
    emails = []
    yield emails
    session.rollback()
    users = select(User.id).where(User.email.in_(emails))
    session.execute(
        delete(SupporterReaderAssociation).where(
            SupporterReaderAssociation.supporter_id.in_(users)
        )
    )
    session.execute(delete(User).where(User.email.in_(emails)))
    session.commit()


def _first_child(client, headers) -> dict:
    response = client.get("/v1/family/children", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()[0]


def _invite(client, headers, child_id, email, nickname="Nana"):
    return client.post(
        f"/v1/family/children/{child_id}/supporter-invitations",
        headers=headers,
        json={"name": "Jo", "email": email, "nickname": nickname},
    )


def test_parent_adds_edits_and_caps_children(client, parent):
    _, headers = parent
    added = client.post(
        "/v1/family/children",
        headers=headers,
        json={"name": "Max", "age": 6, "reading_ability": "SPOT"},
    )
    assert added.status_code == 201, added.text
    max_id = added.json()["id"]

    renamed = client.patch(
        f"/v1/family/children/{max_id}", headers=headers, json={"name": "Maxi"}
    )
    assert renamed.json() == {
        "id": max_id,
        "name": "Maxi",
        "age": 6,
        "reading_ability": "SPOT",
        "school_name": None,
    }
    # The rest of the API reads the level in its stored list form.
    detail = client.get(f"/v1/user/{max_id}", headers=headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["huey_attributes"]["reading_ability"] == ["SPOT"]

    for name in ("Kit", "Lou"):
        assert (
            client.post(
                "/v1/family/children", headers=headers, json={"name": name}
            ).status_code
            == 201
        )
    fifth = client.post("/v1/family/children", headers=headers, json={"name": "Sam"})
    assert fifth.status_code == 409


def test_only_the_parent_can_see_a_child(
    client, parent, test_public_user_hacker_headers
):
    _, headers = parent
    child = _first_child(client, headers)

    assert (
        client.get("/v1/family/children", headers=test_public_user_hacker_headers)
    ).status_code == 403
    assert (
        client.get(
            f"/v1/family/children/{child['id']}/supporters",
            headers=test_public_user_hacker_headers,
        )
    ).status_code == 403


def test_supporter_invitation_round_trip(
    client, session, parent, sent_emails, cleanup_emails
):
    _, headers = parent
    child = _first_child(client, headers)
    email = f"{random_lower_string(8)}@example.com"
    cleanup_emails.append(email)

    invited = _invite(client, headers, child["id"], email.upper())
    assert invited.status_code == 201, invited.text
    assert invited.json()["email"] == email
    [mail] = sent_emails
    assert mail["to_emails"] == [email]
    assert mail["subject"] == "Pat invited you to cheer on Ava's reading"
    # Replies go to the Huey Books inbox, so the inviter's email stays private.
    assert "reply_to" not in mail
    assert "go to the Huey Books team" in mail["text_content"]
    # What Ava calls them signs their cheers; it isn't a role offered by email.
    assert "Nana" not in mail["html_content"]
    token = _token_from(mail)

    listed = client.get(
        f"/v1/family/children/{child['id']}/supporters", headers=headers
    )
    assert listed.json()["supporters"] == []
    assert [i["email"] for i in listed.json()["invitations"]] == [email]

    preview = client.post("/v1/supporter-invitations/preview", json={"token": token})
    assert preview.status_code == 200, preview.text
    assert preview.json() == {
        "child_name": "Ava",
        "nickname": "Nana",
        "supporter_name": "Jo",
        "inviter_name": "Pat",
        "accepted": False,
    }

    accepted = client.post("/v1/supporter-invitations/accept", json={"token": token})
    assert accepted.status_code == 200, accepted.text
    [joined] = sent_emails[1:]
    inviter_email = session.get(User, parent[0]).email
    assert joined["to_emails"] == [inviter_email]
    assert joined["subject"] == "Jo is now cheering on Ava's reading"
    assert email not in joined["text_content"]
    again = client.post("/v1/supporter-invitations/accept", json={"token": token})
    assert again.status_code == 200
    assert len(sent_emails) == 2, "accepting twice tells the inviter once"

    supporter = session.scalars(select(User).where(User.email == email)).one()
    assert supporter.type == UserAccountType.SUPPORTER

    listed = client.get(
        f"/v1/family/children/{child['id']}/supporters", headers=headers
    ).json()
    assert listed["invitations"] == []
    assert listed["supporters"] == [
        {
            "supporter_id": str(supporter.id),
            "name": "Jo",
            "email": email,
            "nickname": "Nana",
            "is_active": True,
            "allow_free_text": True,
        }
    ]

    paused = client.patch(
        f"/v1/family/children/{child['id']}/supporters/{supporter.id}",
        headers=headers,
        json={"is_active": False, "allow_free_text": False},
    )
    assert paused.json()["is_active"] is False
    assert paused.json()["allow_free_text"] is False

    removed = client.delete(
        f"/v1/family/children/{child['id']}/supporters/{supporter.id}",
        headers=headers,
    )
    assert removed.status_code == 204
    listed = client.get(
        f"/v1/family/children/{child['id']}/supporters", headers=headers
    ).json()
    assert listed["supporters"] == []


def test_resending_replaces_the_link_and_revoking_kills_it(client, parent, sent_emails):
    _, headers = parent
    child = _first_child(client, headers)
    email = f"{random_lower_string(8)}@example.com"

    _invite(client, headers, child["id"], email)
    second = _invite(client, headers, child["id"], email, nickname="Grandma")
    first_token, second_token = (_token_from(m) for m in sent_emails)

    assert (
        client.post(
            "/v1/supporter-invitations/preview", json={"token": first_token}
        ).status_code
        == 404
    )
    revoked = client.delete(
        f"/v1/family/children/{child['id']}/supporter-invitations/{second.json()['id']}",
        headers=headers,
    )
    assert revoked.status_code == 204
    assert (
        client.post(
            "/v1/supporter-invitations/accept", json={"token": second_token}
        ).status_code
        == 404
    )


def test_supporter_cap(client, parent, sent_emails):
    _, headers = parent
    child = _first_child(client, headers)
    for _ in range(6):
        response = _invite(
            client, headers, child["id"], f"{random_lower_string(8)}@example.com"
        )
        assert response.status_code == 201
    seventh = _invite(
        client, headers, child["id"], f"{random_lower_string(8)}@example.com"
    )
    assert seventh.status_code == 409


def test_existing_account_is_linked_without_changing_it(
    client, session, parent, sent_emails, test_public_user_hacker
):
    _, headers = parent
    child = _first_child(client, headers)
    existing_id, existing_email = (
        test_public_user_hacker.id,
        test_public_user_hacker.email,
    )

    _invite(client, headers, child["id"], existing_email)
    token = _token_from(sent_emails[0])
    assert (
        client.post("/v1/supporter-invitations/accept", json={"token": token})
    ).status_code == 200

    session.expire_all()
    user = session.get(User, existing_id)
    assert user.type == UserAccountType.PUBLIC
    linked = client.get(
        f"/v1/family/children/{child['id']}/supporters", headers=headers
    ).json()["supporters"]
    assert [s["supporter_id"] for s in linked] == [str(existing_id)]
    session.execute(
        delete(SupporterReaderAssociation).where(
            SupporterReaderAssociation.supporter_id == existing_id
        )
    )
    session.commit()


def test_deleting_a_child_removes_their_links(
    client, session, parent, sent_emails, cleanup_emails
):
    _, headers = parent
    child = _first_child(client, headers)
    email = f"{random_lower_string(8)}@example.com"
    cleanup_emails.append(email)
    _invite(client, headers, child["id"], email)
    client.post(
        "/v1/supporter-invitations/accept",
        json={"token": _token_from(sent_emails[0])},
    ).raise_for_status()

    client.post(
        "/v1/events",
        headers=headers,
        json={
            "title": "Reader timeline event: Reading logged",
            "level": "normal",
            "user_id": child["id"],
            "info": {"descriptor": "funny", "emoji": "😂"},
        },
    ).raise_for_status()

    deleted = client.delete(f"/v1/family/children/{child['id']}", headers=headers)
    assert deleted.status_code == 204, deleted.text

    session.expire_all()
    assert session.get(PublicReader, child["id"]) is None
    assert (
        session.scalars(
            select(SupporterReaderAssociation).where(
                SupporterReaderAssociation.reader_id == child["id"]
            )
        ).all()
        == []
    )
    assert (
        session.scalars(
            select(SupporterInvitation).where(
                SupporterInvitation.reader_id == child["id"]
            )
        ).all()
        == []
    )
    assert (
        session.scalars(select(Event).where(Event.user_id == child["id"])).all() == []
    )
    assert client.get("/v1/family/children", headers=headers).json() == []
