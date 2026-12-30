"""The feed for the student chat that runs elsewhere, and its reports back."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import delete, select, text

from app.config import get_settings
from app.models import CollectionItem, Edition, Event, LabelSet, Work
from app.models.author import Author
from app.models.campaign import Campaign
from app.models.cms import (
    ContentVisibility,
    ConversationHistory,
    ConversationSession,
    NodeType,
)
from app.models.collection import Collection
from app.models.labelset import RecommendStatus
from app.services.editions import generate_random_valid_isbn13
from app.tests.integration.test_chat_runtime import _create_flow
from app.tests.integration.test_chat_runtime import (  # noqa: F401
    cleanup_flow as cleanup_flow,
)

HEADERS = {"Authorization": "Bearer edge-test-token"}
START = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def edge_token(monkeypatch):
    monkeypatch.setattr(get_settings(), "EDGE_CHAT_TOKEN", SecretStr("edge-test-token"))


@pytest.fixture
def book(session, test_school):
    """A work whose recommended edition the school lacks but whose other edition
    it holds."""
    collection = Collection(name="Shelf", school_id=test_school.wriveted_identifier)
    work = Work(
        leading_article="The",
        title="Work title",
        authors=[Author(first_name="Test", last_name=f"S{uuid4().hex}")],
    )
    session.add_all([collection, work])
    session.flush()
    first, second = sorted(generate_random_valid_isbn13() for _ in range(2))
    session.add_all(
        [
            Edition(
                isbn=first,
                work_id=work.id,
                edition_title="Edition title",
                cover_url="https://covers.example.com/a.jpg",
            ),
            Edition(isbn=second, work_id=work.id),
            LabelSet(
                work_id=work.id,
                min_age=5,
                max_age=12,
                huey_summary="A good read",
                recommend_status=RecommendStatus.GOOD,
            ),
        ]
    )
    session.flush()
    session.add(CollectionItem(collection_id=collection.id, edition_isbn=second))
    session.commit()
    refresh(session)
    ids = (work.id, collection.id, work.authors[0].id)
    yield {"work_id": work.id, "cover": first, "collection_id": collection.id}
    session.rollback()
    work_id, collection_id, author_id = ids
    session.execute(
        delete(CollectionItem).where(CollectionItem.collection_id == collection_id)
    )
    session.execute(delete(Collection).where(Collection.id == collection_id))
    session.execute(delete(LabelSet).where(LabelSet.work_id == work_id))
    session.execute(delete(Edition).where(Edition.work_id == work_id))
    session.execute(
        text("DELETE FROM author_work_association WHERE work_id = :id"), {"id": work_id}
    )
    session.execute(delete(Work).where(Work.id == work_id))
    session.execute(delete(Author).where(Author.id == author_id))
    refresh(session)


def refresh(session):
    session.execute(text("REFRESH MATERIALIZED VIEW recommendable_editions"))
    session.commit()


async def test_the_feed_is_closed_without_the_token(async_client, monkeypatch):
    assert (await async_client.get("/v1/edge/works")).status_code == 401
    wrong = {"Authorization": "Bearer edge-test-tokem"}
    assert (await async_client.get("/v1/edge/works", headers=wrong)).status_code == 401
    monkeypatch.setattr(get_settings(), "EDGE_CHAT_TOKEN", None)
    response = await async_client.get("/v1/edge/works", headers=HEADERS)
    assert response.status_code == 404


async def test_books_are_sent_once_until_they_change(async_client, session, book):
    bucket = book["work_id"] // 500
    path = f"/v1/edge/works/{bucket}"
    digests = await async_client.get("/v1/edge/works", headers=HEADERS)
    assert digests.status_code == 200, digests.text
    works = (await async_client.get(path, headers=HEADERS)).json()
    sent = next(work for work in works if work["id"] == book["work_id"])
    assert sent["isbn"] == book["cover"]
    # The recommended edition's own title wins, as it does in /recommend.
    assert sent["title"] == "Edition title"
    assert sent["good"] is True

    unchanged = {**HEADERS, "If-None-Match": digests.headers["etag"]}
    again = await async_client.get("/v1/edge/works", headers=unchanged)
    assert again.status_code == 304

    session.execute(
        text("UPDATE labelsets SET huey_summary = 'New' WHERE work_id = :id"),
        {"id": book["work_id"]},
    )
    session.commit()
    after = await async_client.get("/v1/edge/works", headers=unchanged)
    assert after.status_code == 200
    changed = {
        key for key, value in after.json().items() if digests.json().get(key) != value
    }
    assert changed == {str(bucket)}


async def test_holdings_tell_the_recommended_edition_from_others(
    async_client, session, test_school, book
):
    path = f"/v1/edge/libraries/{test_school.wriveted_identifier}/holdings"
    response = await async_client.get(path, headers=HEADERS)
    assert response.json() == {"held": [book["work_id"]], "preferred": []}
    session.add(
        CollectionItem(collection_id=book["collection_id"], edition_isbn=book["cover"])
    )
    session.commit()
    response = await async_client.get(path, headers=HEADERS)
    assert response.json() == {
        "held": [book["work_id"]],
        "preferred": [book["work_id"]],
    }


async def test_a_campaign_keeps_the_library_here(async_client, session, test_school):
    library = str(test_school.wriveted_identifier)
    path = f"/v1/edge/content?library={library}&library={uuid4()}"
    session.execute(delete(Campaign))
    session.commit()
    before = (await async_client.get(path, headers=HEADERS)).json()["libraries"]
    assert list(before) == [library]
    assert before[library]["available"] is True
    assert before[library]["campaign"] is False

    campaign = Campaign(
        name="Holiday reading",
        is_active=True,
        school_id=test_school.id,
        school_ids=[test_school.id],
        visibility=ContentVisibility.SCHOOL,
    )
    session.add(campaign)
    session.commit()
    try:
        after = (await async_client.get(path, headers=HEADERS)).json()["libraries"]
        assert after[library]["campaign"] is True
    finally:
        session.delete(campaign)
        session.commit()


@pytest.fixture
def make_flow(session, cleanup_flow):  # noqa: F811
    def make(name, content, **node):
        flow = _create_flow(
            session,
            name=name,
            entry_node_id="ask",
            flow_data={},
            nodes=[
                {"node_id": "ask", "node_type": NodeType.QUESTION, **node}
                | {"content": content}
            ],
            connections=[],
        )
        cleanup_flow[0].append(flow.id)
        return flow

    return make


@pytest.fixture
def flow(make_flow):
    return make_flow("Reported", {"question": {"text": "Hi?"}, "input_type": "text"})


async def test_every_flow_the_bookbot_can_enter_is_sent(
    async_client, session, make_flow, monkeypatch
):
    joke = make_flow("Jokes", {"question": {"text": "Joke?"}})
    make_flow("Not entered", {})
    bookbot = make_flow(
        "Bookbot",
        {"composite_flow_id": str(joke.id)},
        node_type=NodeType.COMPOSITE,
    )

    async def default_flow_id(_):
        return bookbot.id

    monkeypatch.setattr(
        "app.repositories.library_chat.default_flow_id", default_flow_id
    )
    response = await async_client.get("/v1/edge/content", headers=HEADERS)
    assert response.status_code == 200, response.text
    sent = response.json()
    assert sent["default_flow_id"] == str(bookbot.id)
    assert {flow["name"] for flow in sent["flows"]} == {"Bookbot", "Jokes"}


def report(flow, school, **changes):
    return {
        "flow_id": str(flow.id),
        "current_node_id": "ask",
        "library_uuid": str(school.wriveted_identifier),
        "library_name": school.name,
        "policy": {"catalogue_policy": "prefer_library"},
        "state": {"temp": {"name": "first"}},
        "status": "ACTIVE",
        "revision": 1,
        "started_at": START.isoformat(),
        "last_activity_at": START.isoformat(),
        "history": [
            {
                "sequence": sequence,
                "at": START.isoformat(),
                "node_id": "ask",
                "interaction_type": kind,
                "content": {"n": sequence},
            }
            for sequence, kind in enumerate(["MESSAGE", "INPUT"])
        ],
        "events": [
            {
                "sequence": 2,
                "at": START.isoformat(),
                "title": "Huey: Chat started",
                "description": "Started",
                "info": {"chatbot": "Huey Bookbot"},
            }
        ],
        **changes,
    }


async def test_a_repeated_or_late_report_changes_nothing(
    async_client, async_session, flow, test_school
):
    chat_id = uuid4()
    path = f"/v1/edge/chats/{chat_id}"
    first = report(flow, test_school)
    later = report(
        flow,
        test_school,
        revision=2,
        status="COMPLETED",
        state={"temp": {"name": "second"}},
        last_activity_at=(START + timedelta(minutes=5)).isoformat(),
        ended_at=(START + timedelta(minutes=5)).isoformat(),
        history=[],
        events=[],
    )
    for body in (first, first, later, first):
        response = await async_client.put(path, headers=HEADERS, json=body)
        assert response.status_code == 204, response.text

    stored = await async_session.get(ConversationSession, chat_id)
    assert stored.revision == 2
    assert stored.status.value == "completed"
    assert stored.state["temp"]["name"] == "second"
    assert stored.library_id == test_school.wriveted_identifier
    assert stored.started_at == START.replace(tzinfo=None)
    history = (
        await async_session.scalars(
            select(ConversationHistory)
            .where(ConversationHistory.session_id == chat_id)
            .order_by(ConversationHistory.created_at)
        )
    ).all()
    assert [entry.content["n"] for entry in history] == [0, 1]
    events = (
        await async_session.scalars(
            select(Event).where(Event.school_id == test_school.id)
        )
    ).all()
    chat_events = [event for event in events if event.title == "Huey: Chat started"]
    assert [event.info["description"] for event in chat_events] == ["Started"]
    for event in chat_events:
        await async_session.delete(event)
    await async_session.commit()


async def test_a_report_cannot_replace_a_chat_that_ran_here(
    async_client, async_session, flow, test_school
):
    here = ConversationSession(flow_id=flow.id, session_token=uuid4().hex, revision=1)
    async_session.add(here)
    await async_session.commit()
    chat_id = here.id
    response = await async_client.put(
        f"/v1/edge/chats/{chat_id}",
        headers=HEADERS,
        json=report(flow, test_school, revision=9),
    )
    assert response.status_code == 409
    history = await async_session.scalars(
        select(ConversationHistory).where(ConversationHistory.session_id == chat_id)
    )
    assert history.all() == []
