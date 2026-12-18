"""A child logs reading, their supporters are emailed, and a supporter cheers."""

import re
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import delete, select

from app.api.dependencies.security import create_user_access_token
from app.models.event import Event
from app.services import cheers
from app.services.events import process_reading_logged_event
from app.models.parent import Parent
from app.models.public_reader import PublicReader
from app.models.reader_guardian import ReaderGuardian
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
    yield session.get(Event, event_id)

    client.delete(f"/v1/collection/{collection_id}", headers=test_user_account_headers)


def test_parent_can_read_their_child(client, family, test_user_account_headers):
    _, child = family
    response = client.get(f"/v1/user/{child.id}", headers=test_user_account_headers)
    assert response.status_code == 200, response.text


@pytest.fixture()
def outbox(monkeypatch):
    """Emails queued for sending, keyed by who they went to."""
    sent = []

    def capture_sync(db, email_data, **kwargs):
        sent.append(email_data)

    async def capture(db, email_data, **kwargs):
        sent.append(email_data)

    monkeypatch.setattr(cheers, "send_email_reliable_sync", capture_sync)
    monkeypatch.setattr(cheers, "send_email_reliable", capture)
    return sent


def _links(email_data) -> dict[str, dict]:
    """The app links in an alert's plain text, keyed by page."""
    found = {}
    for url in re.findall(r"https?://\S+", email_data["text_content"]):
        parsed = urlparse(url)
        found[parsed.path] = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    return found


def _alert(session, reading_log, outbox, nana) -> dict:
    process_reading_logged_event(session, reading_log)
    [mail] = [m for m in outbox if m["to_emails"] == [nana.email]]
    return mail


def test_supporter_is_alerted_at_most_once_a_day(
    session, family, supporter, reading_log, outbox
):
    nana, link = supporter
    mail = _alert(session, reading_log, outbox, nana)
    assert mail["subject"].startswith("Ava read ")
    assert mail["reply_to"] == session.get(User, family[0]).email
    assert "Nana" in mail["html_content"]
    assert mail["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    session.refresh(link)
    assert link.last_alerted_at is not None

    process_reading_logged_event(session, reading_log)
    assert len(outbox) == 1


def test_paused_supporter_is_not_alerted(session, supporter, reading_log, outbox):
    _, link = supporter
    link.allow_email = False
    session.commit()

    process_reading_logged_event(session, reading_log)
    assert outbox == []


def test_supporter_cheers_from_the_email(
    client, session, family, supporter, reading_log, outbox, test_user_account_headers
):
    _, child = family
    nana, _ = supporter
    token = _links(_alert(session, reading_log, outbox, nana))["/cheer/"]["t"]

    preview = client.post("/v1/cheers/preview", json={"token": token})
    assert preview.status_code == 200, preview.text
    assert preview.json()["child_name"] == "Ava"
    assert preview.json()["nickname"] == "Nana"
    assert preview.json()["sent"] is None

    body = {"token": token, "emoji": "star_struck", "message": "  So proud\nof you! "}
    sent = client.post("/v1/cheers", json=body)
    assert sent.status_code == 201, sent.text
    assert sent.json()["sent"] == {
        "emoji": "🤩",
        "message": "So proud of you!",
        "created_at": sent.json()["sent"]["created_at"],
    }
    parent_mail = outbox[-1]
    assert parent_mail["subject"] == "Nana sent Ava a cheer 🤩"
    assert "So proud of you!" in parent_mail["text_content"]

    assert client.post("/v1/cheers", json=body).status_code == 409

    url = f"/v1/family/children/{child.id}/cheers"
    [cheer] = client.get(url, headers=test_user_account_headers).json()
    assert cheer["from_nickname"] == "Nana"
    assert cheer["message"] == "So proud of you!"
    assert cheer["seen"] is False

    seen = client.post(f"{url}/seen", headers=test_user_account_headers)
    assert seen.status_code == 204
    unseen = client.get(
        url, headers=test_user_account_headers, params={"unseen_only": True}
    )
    assert unseen.json() == []

    deleted = client.delete(f"{url}/{cheer['id']}", headers=test_user_account_headers)
    assert deleted.status_code == 204
    assert client.get(url, headers=test_user_account_headers).json() == []


def test_every_grown_up_hears_about_a_cheer(
    client, session, family, supporter, reading_log, outbox
):
    parent_id, child = family
    nana, _ = supporter
    other = Parent(name="Sam", email=f"{random_lower_string(8)}@example.com")
    session.add(other)
    session.flush()
    session.add(
        ReaderGuardian(reader_id=child.id, user_id=other.id, added_by=parent_id)
    )
    session.commit()
    try:
        token = _links(_alert(session, reading_log, outbox, nana))["/cheer/"]["t"]
        sent = client.post("/v1/cheers", json={"token": token, "emoji": "star_struck"})
        assert sent.status_code == 201, sent.text
        parent_email = session.get(User, parent_id).email
        copies = [m["to_emails"] for m in outbox if "cheer" in m["subject"]]
        assert sorted(copies) == sorted([[parent_email], [other.email]])
    finally:
        session.rollback()
        session.execute(delete(User).where(User.id == other.id))
        session.commit()


def test_ready_messages_only_when_free_text_is_off(
    client, session, supporter, reading_log, outbox
):
    nana, link = supporter
    link.allow_free_text = False
    session.commit()
    token = _links(_alert(session, reading_log, outbox, nana))["/cheer/"]["t"]

    custom = {"token": token, "emoji": "clap", "message": "Call me tonight"}
    assert client.post("/v1/cheers", json=custom).status_code == 422
    ready = {"token": token, "emoji": "clap", "message": cheers.READY_MESSAGES[0]}
    assert client.post("/v1/cheers", json=ready).status_code == 201


def test_unknown_emoji_is_refused(client, session, supporter, reading_log, outbox):
    nana, _ = supporter
    token = _links(_alert(session, reading_log, outbox, nana))["/cheer/"]["t"]
    response = client.post("/v1/cheers", json={"token": token, "emoji": "🙂"})
    assert response.status_code == 422


def test_cheer_link_stops_working_when_supporter_is_removed(
    client, session, supporter, reading_log, outbox
):
    nana, link = supporter
    token = _links(_alert(session, reading_log, outbox, nana))["/cheer/"]["t"]
    link.is_active = False
    session.commit()

    assert client.post("/v1/cheers/preview", json={"token": token}).status_code == 404


def test_email_links_are_not_interchangeable(
    client, session, supporter, reading_log, outbox
):
    nana, _ = supporter
    links = _links(_alert(session, reading_log, outbox, nana))
    prefs = links["/cheer/emails/"]["t"]
    assert client.post("/v1/cheers/preview", json={"token": prefs}).status_code == 404
    forged = links["/cheer/"]["t"][:-4] + "AAAA"
    assert client.post("/v1/cheers/preview", json={"token": forged}).status_code == 404


def test_supporter_can_pause_resume_and_leave(
    client, session, supporter, reading_log, outbox
):
    nana, link = supporter
    reader_id = link.reader_id
    prefs = _links(_alert(session, reading_log, outbox, nana))["/cheer/emails/"]["t"]

    one_click = client.post(
        "/v1/cheers/unsubscribe",
        params={"t": prefs},
        data={"List-Unsubscribe": "One-Click"},
    )
    assert one_click.status_code == 204
    session.refresh(link)
    assert link.allow_email is False

    resumed = client.post(
        "/v1/cheers/email-preferences", json={"token": prefs, "action": "resume"}
    )
    assert resumed.json() == {
        "child_name": "Ava",
        "supporting": True,
        "receiving_emails": True,
    }

    left = client.post(
        "/v1/cheers/email-preferences", json={"token": prefs, "action": "leave"}
    )
    assert left.json()["supporting"] is False
    session.expire_all()
    assert (
        session.get(
            SupporterReaderAssociation,
            {"supporter_id": nana.id, "reader_id": reader_id},
        )
        is None
    )


def test_other_accounts_cannot_see_a_childs_cheers(
    client, family, test_public_user_hacker_headers
):
    _, child = family
    response = client.get(
        f"/v1/family/children/{child.id}/cheers",
        headers=test_public_user_hacker_headers,
    )
    assert response.status_code in (403, 404)
