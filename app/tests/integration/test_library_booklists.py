"""Librarian-owned booklists, and promoting one in the library's own Bookbot."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text

from app.models import (
    Collection,
    CollectionItem,
    Edition,
    Event,
    LabelSet,
    School,
    Work,
)
from app.models.author import Author
from app.models.booklist import BookList, ListType
from app.models.campaign import Campaign
from app.models.cms import ConnectionType, NodeType
from app.models.labelset import RecommendStatus
from app.services.editions import generate_random_valid_isbn13
from app.tests.integration.test_chat_runtime import _create_flow
from app.tests.integration.test_chat_runtime import (  # noqa: F401
    cleanup_flow as cleanup_flow,
)
from app.tests.integration.test_organisation_workspace import (  # noqa: F401
    workspace as workspace,
)

RECOMMENDATION_FLOW = (
    Path(__file__).parents[3] / "scripts/fixtures/huey-recommendation-flow.json"
)


@pytest.fixture
def shelf(session):
    """Create catalogue works; everything made here is removed afterwards."""
    made: list[int] = []
    authors: list[int] = []
    session.execute(delete(Campaign))
    session.commit()

    def add(
        title,
        *,
        surname=None,
        ages=(5, 12),
        cover=True,
        status=RecommendStatus.GOOD,
        labelled=True,
        holder=None,
    ):
        author = Author(first_name="Test", last_name=surname or f"S{uuid4().hex}")
        existing = session.scalar(
            select(Author).where(Author.last_name == author.last_name)
        )
        author = existing or author
        work = Work(title=title, authors=[author])
        session.add(work)
        session.flush()
        edition = Edition(
            isbn=generate_random_valid_isbn13(),
            work_id=work.id,
            cover_url="https://covers.example.com/a.jpg" if cover else None,
        )
        session.add(edition)
        if labelled:
            session.add(
                LabelSet(
                    work_id=work.id,
                    min_age=ages[0],
                    max_age=ages[1],
                    huey_summary="A good read",
                    recommend_status=status,
                )
            )
        session.flush()
        if holder:
            session.add(CollectionItem(collection_id=holder, edition_isbn=edition.isbn))
        session.commit()
        made.append(work.id)
        authors.append(author.id)
        return work.id, edition.isbn

    yield add
    session.rollback()
    session.execute(delete(Campaign))
    isbns = select(Edition.isbn).where(Edition.work_id.in_(made))
    session.execute(
        delete(CollectionItem).where(CollectionItem.edition_isbn.in_(isbns))
    )
    session.execute(delete(LabelSet).where(LabelSet.work_id.in_(made)))
    session.execute(delete(Edition).where(Edition.work_id.in_(made)))
    session.execute(
        text("DELETE FROM author_work_association WHERE work_id = ANY(:ids)"),
        {"ids": made},
    )
    session.execute(delete(Work).where(Work.id.in_(made)))
    session.execute(delete(Author).where(Author.id.in_(authors)))
    session.execute(text("REFRESH MATERIALIZED VIEW recommendable_editions"))
    session.commit()


@pytest.fixture
async def library(async_client, workspace, test_wrivetedadmin_account_headers):  # noqa: F811
    """An open library whose Bookbot may recommend beyond its own shelves."""
    library_uuid = workspace[1][0]
    response = await async_client.put(
        f"/v1/libraries/{library_uuid}/chat-settings",
        headers=test_wrivetedadmin_account_headers,
        json={
            "enabled": True,
            "catalogue_policy": "prefer_library",
            "expected_revision": 0,
        },
    )
    assert response.status_code == 200, response.text
    return library_uuid


async def set_role(client, library, account, staff, role):
    response = await client.put(
        f"/v1/libraries/{library}/members/{account.id}",
        headers=staff,
        json={"role": role},
    )
    assert response.status_code == 200, response.text


async def create(client, library, headers, work_ids, name="Our list", **extra):
    response = await client.post(
        f"/v1/libraries/{library}/booklists",
        headers=headers,
        json={"name": name, "work_ids": work_ids, **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_rows_match_by_isbn_then_title_and_author(
    async_client, library, shelf, test_wrivetedadmin_account_headers
):
    unique = uuid4().hex
    by_isbn, isbn = shelf(f"Isbn {unique}")
    by_title, _ = shelf(f"The Lost {unique}", surname=f"Dahl{unique}")
    shelf(f"Shared {unique}")
    shelf(f"Shared {unique}")
    unlabelled, _ = shelf(f"Twice {unique}", surname=f"Fox{unique}", labelled=False)
    ready, _ = shelf(f"Twice {unique}", surname=f"Fox{unique}")
    rows = [
        {"isbn": f"{isbn[:3]}-{isbn[3:]}", "title": "Whatever the sheet says"},
        {"title": f"lost {unique.upper()}", "author": f"Dahl{unique}, Roald"},
        {"title": f"The Lost {unique}", "author": "Somebody Else"},
        {"title": f"Shared {unique}"},
        {"title": f"Twice {unique}", "author": f"T. Fox{unique}"},
        {"isbn": "not an isbn"},
        {"isbn": generate_random_valid_isbn13()},
    ]
    response = await async_client.post(
        f"/v1/libraries/{library}/booklists/match",
        headers=test_wrivetedadmin_account_headers,
        json={"items": rows},
    )
    assert response.status_code == 200, response.text
    found = [
        (item["matched_by"], item["book"] and item["book"]["work_id"])
        for item in response.json()["data"]
    ]
    assert found == [
        ("isbn", by_isbn),
        ("title", by_title),
        (None, None),
        (None, None),
        ("title", ready),
        (None, None),
        (None, None),
    ]
    assert unlabelled != ready


async def test_list_lifecycle_and_readiness(
    async_client,
    library,
    workspace,  # noqa: F811
    shelf,
    test_wrivetedadmin_account_headers,
):
    staff = test_wrivetedadmin_account_headers
    held, _ = shelf("Held", holder=workspace[2][0])
    books = {
        "ready": shelf("Ready")[0],
        "needs_labels": shelf("Unlabelled", labelled=False)[0],
        "needs_cover": shelf("Coverless", cover=False)[0],
        "not_recommended": shelf("Boring", status=RecommendStatus.BAD_BORING)[0],
    }
    waiting = [{"title": "Not published yet", "author": "A Writer"}]
    created = await create(
        async_client,
        library,
        staff,
        [*books.values(), held, held],
        unmatched=waiting,
    )
    assert [b["work_id"] for b in created["books"]] == [*books.values(), held]
    readiness = {b["work_id"]: b["readiness"] for b in created["books"]}
    assert readiness == {**{v: k for k, v in books.items()}, held: "ready"}
    assert [row["title"] for row in created["unmatched"]] == ["Not published yet"]

    path = f"/v1/libraries/{library}/booklists/{created['id']}"
    updated = await async_client.patch(
        path,
        headers=staff,
        json={
            "name": "Renamed",
            "remove_work_ids": [books["ready"]],
            "add_work_ids": [books["ready"], held],
            "unmatched": [],
        },
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["name"] == "Renamed"
    assert body["unmatched"] == []
    assert [b["work_id"] for b in body["books"]][-1] == books["ready"]
    assert body["book_count"] == 5
    missing = await async_client.patch(
        path, headers=staff, json={"add_work_ids": [2_000_000_000]}
    )
    assert missing.status_code == 422

    settings = f"/v1/libraries/{library}/chat-settings"
    await async_client.put(
        settings,
        headers=staff,
        json={
            "enabled": True,
            "catalogue_policy": "library_only",
            "expected_revision": 1,
        },
    )
    strict = (await async_client.get(path, headers=staff)).json()
    readiness = {b["work_id"]: b["readiness"] for b in strict["books"]}
    assert readiness[books["ready"]] == "not_held"
    assert readiness[held] == "ready"

    assert (await async_client.delete(path, headers=staff)).status_code == 204
    assert (await async_client.get(path, headers=staff)).status_code == 404


async def test_permissions_follow_library_roles(
    async_client,
    library,
    workspace,  # noqa: F811
    session,
    shelf,
    test_schooladmin_account,
    test_schooladmin_account_headers,
    test_wrivetedadmin_account_headers,
):
    staff, person = test_wrivetedadmin_account_headers, test_schooladmin_account_headers
    work, _ = shelf("Permitted")
    base = f"/v1/libraries/{library}"
    assert (
        await async_client.get(f"{base}/booklists", headers=person)
    ).status_code == 404

    await set_role(async_client, library, test_schooladmin_account, staff, "reviewer")
    assert (
        await async_client.get(f"{base}/booklists", headers=person)
    ).status_code == 200
    denied = await async_client.post(
        f"{base}/booklists", headers=person, json={"name": "No"}
    )
    assert denied.status_code == 403

    await set_role(async_client, library, test_schooladmin_account, staff, "cataloguer")
    booklist = await create(async_client, library, person, [work])
    promotion = {"booklist_id": booklist["id"], "mode": "boost"}
    assert (
        await async_client.put(
            f"{base}/booklist-promotion", headers=person, json=promotion
        )
    ).status_code == 403
    assert (
        await async_client.put(
            f"{base}/booklist-promotion", headers=staff, json=promotion
        )
    ).status_code == 200
    # Deleting the promoted list would change the Bookbot, which a cataloguer can't do.
    path = f"{base}/booklists/{booklist['id']}"
    assert (await async_client.delete(path, headers=person)).status_code == 403

    sibling = f"/v1/libraries/{workspace[1][1]}"
    assert (
        await async_client.get(f"{sibling}/booklists/{booklist['id']}", headers=staff)
    ).status_code == 404
    assert (
        await async_client.put(
            f"{sibling}/booklist-promotion", headers=staff, json=promotion
        )
    ).status_code == 404
    huey = BookList(name="Huey's", type=ListType.HUEY)
    session.add(huey)
    session.commit()
    assert (
        await async_client.get(f"{base}/booklists/{huey.id}", headers=staff)
    ).status_code == 404
    session.delete(huey)
    session.commit()


async def test_promotion_replaces_schedules_and_ends(
    async_client, library, session, shelf, test_wrivetedadmin_account_headers
):
    staff = test_wrivetedadmin_account_headers
    path = f"/v1/libraries/{library}/booklist-promotion"
    lists = f"/v1/libraries/{library}/booklists"
    first = await create(async_client, library, staff, [shelf("One")[0]], "First")
    second = await create(async_client, library, staff, [shelf("Two")[0]], "Second")
    unready = await create(
        async_client, library, staff, [shelf("Three", labelled=False)[0]], "Unready"
    )

    async def promote(booklist, **values):
        return await async_client.put(
            path,
            headers=staff,
            json={"booklist_id": booklist["id"], "mode": "filter", **values},
        )

    assert (await promote(unready)).status_code == 422
    now = datetime.now(UTC)
    day = timedelta(days=1)
    backwards = await promote(
        first, active_from=now.isoformat(), active_until=(now - day).isoformat()
    )
    assert backwards.status_code == 422
    assert (await promote(first)).json()["status"] == "active"
    tomorrow = (now + day).astimezone(tz=None).isoformat()
    scheduled = (await promote(second, active_from=tomorrow)).json()
    assert scheduled["status"] == "scheduled"
    assert datetime.fromisoformat(scheduled["active_from"]) == now + day
    ended = await promote(second, active_until=(now - day).isoformat())
    assert ended.json()["status"] == "ended"
    rows = session.scalars(select(Campaign)).all()
    assert [str(row.booklist_id) for row in rows] == [second["id"]]

    listing = (await async_client.get(lists, headers=staff)).json()
    assert {row["name"] for row in listing["data"]} == {"First", "Second", "Unready"}
    assert listing["promotion"]["booklist_id"] == second["id"]
    assert (await async_client.delete(path, headers=staff)).status_code == 204
    assert (await async_client.delete(path, headers=staff)).status_code == 204
    assert (await async_client.get(lists, headers=staff)).json()["promotion"] is None

    await promote(first)
    assert (
        await async_client.delete(f"{lists}/{first['id']}", headers=staff)
    ).status_code == 204
    assert (await async_client.get(lists, headers=staff)).json()["promotion"] is None


@pytest.fixture
def bookbot(session, workspace, cleanup_flow):  # noqa: F811
    """The shipped recommendation steps, standing in for the whole Bookbot."""
    fixture = json.loads(RECOMMENDATION_FLOW.read_text())
    data = fixture["flow_data"]
    flow = _create_flow(
        session,
        name="Bookbot",
        entry_node_id="book_query",
        flow_data=data,
        nodes=[
            {
                "node_id": n["id"],
                "node_type": NodeType(n["type"]),
                "content": n["content"],
            }
            for n in data["nodes"]
        ],
        connections=[
            {**edge, "connection_type": ConnectionType(edge["type"])}
            for edge in data["connections"]
        ],
    )
    flow.info = {"seed_key": "huey-bookbot"}
    session.commit()
    cleanup_flow[0].append(flow.id)
    yield flow
    # Recommendations are recorded against the library, which would block its removal.
    library_ids = select(School.id).where(School.organisation_id == workspace[0])
    session.execute(delete(Event).where(Event.school_id.in_(library_ids)))
    session.commit()


async def books_offered(client, library, age=8):
    response = await client.post(
        "/v1/chat/start",
        json={
            "library_uuid": library,
            "initial_state": {
                "user": {"age_number": age, "reading_ability_keys": [], "hue_keys": []},
                # A reader cannot choose which list steers their chat.
                "context": {"campaign_booklist_id": str(uuid4())},
            },
        },
    )
    assert response.status_code == 201, response.text
    token = response.json()["session_token"]
    state = await client.get(f"/v1/chat/sessions/{token}")
    assert state.status_code == 200, state.text
    temp = state.json()["state"]["temp"]
    return [
        book["work_id"]
        for book in temp.get("book_results") or temp.get("fallback_results") or []
    ]


async def test_promoted_list_steers_the_students_bookbot(
    async_client,
    library,
    workspace,  # noqa: F811
    session,
    shelf,
    bookbot,
    test_wrivetedadmin_account_headers,
):
    staff = test_wrivetedadmin_account_headers
    collection = session.get(Collection, workspace[2][0])
    on_shelf = [shelf(f"Shelf {n}", holder=collection.id)[0] for n in range(6)]
    surname = f"Series{uuid4().hex}"
    chosen = [shelf(f"Book {n}", surname=surname)[0] for n in range(3)]
    too_old = shelf("For teenagers", ages=(15, 18))[0]
    unsuitable = shelf(
        "Unsuitable", ages=(3, 3), status=RecommendStatus.BAD_CONTROVERSIAL
    )[0]
    session.execute(text("REFRESH MATERIALIZED VIEW recommendable_editions"))
    session.commit()

    assert set(await books_offered(async_client, library)) <= set(on_shelf)

    booklist = await create(
        async_client, library, staff, [*chosen, too_old, unsuitable]
    )
    path = f"/v1/libraries/{library}/booklist-promotion"

    async def promote(mode):
        response = await async_client.put(
            path, headers=staff, json={"booklist_id": booklist["id"], "mode": mode}
        )
        assert response.status_code == 200, response.text

    await promote("boost")
    boosted = await books_offered(async_client, library)
    assert len(boosted) == 5
    assert boosted[0] in chosen
    assert set(boosted) & set(on_shelf)

    await promote("filter")
    assert set(await books_offered(async_client, library)) == set(chosen)
    assert await books_offered(async_client, library, age=16) == [too_old]
    assert await books_offered(async_client, library, age=2) == []
    assert await books_offered(async_client, library, age=3) == []

    assert (await async_client.delete(path, headers=staff)).status_code == 204
    assert set(await books_offered(async_client, library)) <= set(on_shelf)


@pytest.mark.parametrize("flag", [{}, {"recommendable_only": None}])
async def test_unsuitable_books_need_an_explicit_opt_in(
    async_client,
    library,
    session,
    shelf,
    test_wrivetedadmin_account_headers,
    flag,
):
    unsuitable = shelf(
        "Unsuitable", ages=(3, 3), status=RecommendStatus.BAD_CONTROVERSIAL
    )[0]
    session.execute(text("REFRESH MATERIALIZED VIEW recommendable_editions"))
    session.commit()

    async def offered(body):
        response = await async_client.post(
            "/v1/recommend",
            headers=test_wrivetedadmin_account_headers,
            json={"age": 3, **body},
        )
        assert response.status_code == 200, response.text
        return [book["work_id"] for book in response.json()["books"]]

    assert unsuitable not in await offered(flag)
    assert unsuitable in await offered({"recommendable_only": False})
