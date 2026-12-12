"""A supporter encourages a child's logged reading, and the child is notified."""

import pytest
from sqlalchemy import delete, select

from app.api.dependencies.security import create_user_access_token
from app.models.event import Event
from app.models.public_reader import PublicReader
from app.models.supporter import Supporter
from app.models.supporter_reader_association import SupporterReaderAssociation
from app.models.user import User
from app.tests.util.random_strings import random_lower_string

READING_LOGGED = "Reader timeline event: Reading logged"


def _headers(user) -> dict:
    return {"Authorization": f"bearer {create_user_access_token(user)}"}


@pytest.fixture()
def family(client, session, test_user_account, test_user_account_headers):
    # Onboarding promotes the account to a parent in SQL, so read the id first.
    parent_id = test_user_account.id
    response = client.post(
        "/v1/onboarding/family",
        headers=test_user_account_headers,
        json={"parent_name": "Pat", "children": [{"name": "Ava", "age": 8}]},
    )
    assert response.status_code == 200, response.text
    session.expunge(test_user_account)
    child = session.scalars(
        select(PublicReader).where(PublicReader.parent_id == parent_id)
    ).one()
    yield parent_id, child

    session.rollback()
    session.execute(delete(Event).where(Event.user_id == child.id))
    session.execute(delete(User).where(User.id == child.id))
    session.commit()


@pytest.fixture()
def supporter(session, family):
    _, child = family
    nana = Supporter(name="Jo", email=f"{random_lower_string(8)}@example.com")
    session.add(nana)
    session.flush()
    link = SupporterReaderAssociation(
        supporter_id=nana.id, reader_id=child.id, supporter_nickname="Nana"
    )
    session.add(link)
    session.commit()
    yield nana, link

    session.rollback()
    session.execute(
        delete(SupporterReaderAssociation).where(
            SupporterReaderAssociation.supporter_id == nana.id
        )
    )
    session.execute(delete(Event).where(Event.user_id == nana.id))
    session.execute(delete(User).where(User.id == nana.id))
    session.commit()


@pytest.fixture()
def reading_log(
    client, session, family, test_unhydrated_editions, test_user_account_headers
):
    """The parent logs reading for their child, as the site does."""
    _, child = family
    collection = client.post(
        "/v1/collection",
        headers=test_user_account_headers,
        json={"name": "Ava's books", "user_id": str(child.id)},
    )
    assert collection.status_code == 200, collection.text
    collection_id = collection.json()["id"]
    client.put(
        f"/v1/collection/{collection_id}/items",
        headers=test_user_account_headers,
        json=[{"edition_isbn": test_unhydrated_editions[0].isbn, "copies_total": 1}],
    ).raise_for_status()
    items = client.get(
        f"/v1/collection/{collection_id}/items", headers=test_user_account_headers
    )
    items.raise_for_status()
    item_id = items.json()["data"][0]["id"]

    event = client.post(
        "/v1/events",
        headers=test_user_account_headers,
        json={
            "title": READING_LOGGED,
            "description": "Ava logged some reading",
            "level": "normal",
            "user_id": str(child.id),
            "info": {
                "collection_item_id": item_id,
                "collection_id": collection_id,
                "timestamp": "2026-12-12T08:00:00Z",
                "descriptor": "exciting",
                "emoji": "🤪",
                "finished": False,
            },
        },
    )
    assert event.status_code == 200, event.text
    # Supporters get the event id from their alert email; the API response omits it.
    event_id = session.scalars(
        select(Event.id).where(Event.user_id == child.id, Event.title == READING_LOGGED)
    ).one()
    yield str(event_id)

    client.delete(f"/v1/collection/{collection_id}", headers=test_user_account_headers)


def test_parent_can_read_their_child(client, family, test_user_account_headers):
    _, child = family
    response = client.get(f"/v1/user/{child.id}", headers=test_user_account_headers)
    assert response.status_code == 200, response.text


def test_supporter_sees_reading_log(client, supporter, reading_log):
    nana, _ = supporter
    response = client.get(f"/v1/feedback/{reading_log}", headers=_headers(nana))

    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["reader_name"] == "Ava"
    assert detail["supporter_nickname"] == "Nana"
    assert detail["emoji"] == "🤪"
    assert detail["descriptor"] == "exciting"


def test_supporter_feedback_notifies_child_once(
    client, family, supporter, reading_log, test_user_account_headers
):
    _, child = family
    nana, _ = supporter
    body = {
        "event_id": reading_log,
        "comment": "So proud of you, keep going!",
        "gif_url": "https://example.com/cheer.gif",
    }

    sent = client.post(f"/v1/feedback/{reading_log}", headers=_headers(nana), json=body)
    assert sent.status_code == 200, sent.text
    assert sent.json()["info"]["notification_from_name"] == "Nana"

    again = client.post(
        f"/v1/feedback/{reading_log}", headers=_headers(nana), json=body
    )
    assert again.status_code == 409

    notifications = client.get(
        "/v1/events",
        headers=test_user_account_headers,
        params={
            "query": "Notification: Supporter left feedback",
            "user_id": str(child.id),
        },
    )
    notifications.raise_for_status()
    [notification] = notifications.json()["data"]
    assert notification["info"]["notification_body_text"] == body["comment"]


def test_paused_supporter_is_refused(client, session, supporter, reading_log):
    nana, link = supporter
    link.is_active = False
    session.commit()

    response = client.get(f"/v1/feedback/{reading_log}", headers=_headers(nana))
    assert response.status_code == 403


def test_unrelated_user_is_refused(
    client, reading_log, test_public_user_hacker_headers
):
    response = client.get(
        f"/v1/feedback/{reading_log}", headers=test_public_user_hacker_headers
    )
    assert response.status_code == 403
