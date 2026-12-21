"""Drives the seeded Reading Passport chat through the public chat API."""

import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app.models import Edition, Work
from app.models.booklist import BookList, ListSharingType, ListType
from app.models.booklist_work_association import BookListItem
from app.models.cms import ConnectionType, FlowDefinition, NodeType
from app.models.hue import Hue
from app.models.labelset import LabelSet, RecommendStatus
from app.models.labelset_hue_association import LabelSetHue, Ordinal
from app.models.reading_passport import ReadingPassport, ReadingPassportStamp
from app.models.work import WorkType
from app.tests.integration.test_chat_runtime import _create_flow
from app.tests.integration.test_chat_runtime import (  # noqa: F401
    cleanup_flow as cleanup_flow,
)

FIXTURE = (
    Path(__file__).parents[3] / "scripts/fixtures/year7-reading-passport-flow.json"
)
BOOK_COUNT = 21


class Chat:
    """A reader's browser: starts a session and answers whatever is asked."""

    def __init__(self, client, flow_id, **context):
        self.client = client
        body = {"flow_id": str(flow_id), "initial_state": {"context": context}}
        response = client.post("/v1/chat/start", json=body)
        assert response.status_code == 201, response.text
        start = response.json()
        self.token, self.csrf = start["session_token"], start["csrf_token"]
        node = start["next_node"]
        self.messages = list(node["messages"])
        self.question = node["next_node"]
        self.ended = False
        # The browser asks for the rest when the opening messages run on.
        while self.question and self.question.get("node_type") == "message":
            self.send("", "continue")

    def send(self, value, input_type):
        response = self.client.post(
            f"/v1/chat/sessions/{self.token}/interact",
            json={"input": value, "input_type": input_type},
            headers={"X-CSRF-Token": self.csrf},
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        self.messages = payload["messages"]
        self.question = payload["input_request"]
        self.ended = payload["session_ended"]

    def choose(self, value):
        assert value in self.values, self.question
        self.send(value, "choice")

    def tick(self, work_ids):
        assert self.question["input_type"] == "multiple_choice"
        assert set(map(str, work_ids)) <= set(self.values)
        self.send(",".join(map(str, work_ids)), "multiple_choice")

    @property
    def values(self):
        return [option["value"] for option in self.question["options"]]

    @property
    def said(self):
        return json.dumps(self.messages, ensure_ascii=False)

    @property
    def passport(self):
        return next(
            m["content"]["passport"]
            for m in self.messages
            if m["type"] == "reading_passport"
        )

    @property
    def suggested(self):
        return [
            book["display_title"]
            for m in self.messages
            if m["type"] == "book_list"
            for book in m["content"]["books"]
        ]


@pytest.fixture
def year7(session, cleanup_flow):
    """A published passport flow over its own list; every third book shares a hue."""
    suffix = uuid.uuid4().hex[:8]
    hues = [Hue(key=f"passport_{i}_{suffix}", name=f"P{i} {suffix}") for i in range(3)]
    session.add_all(hues)
    booklist = BookList(
        name="Starting Year 7",
        type=ListType.HUEY,
        sharing=ListSharingType.PRIVATE,
        slug=f"year-7-{suffix}",
    )
    session.add(booklist)
    session.flush()
    works = []
    for i in range(BOOK_COUNT):
        work = Work(type=WorkType.BOOK, title=f"Passport {i:02d}")
        session.add(work)
        session.flush()
        isbn = f"979{uuid.uuid4().int % 10**10:010d}"
        session.add(
            Edition(isbn=isbn, work_id=work.id, cover_url=f"https://covers.test/{i}")
        )
        labelset = LabelSet(
            work_id=work.id,
            min_age=10,
            max_age=13,
            huey_summary=f"Summary {i}",
            recommend_status=RecommendStatus.GOOD
            if i != 3
            else RecommendStatus.BAD_CONTROVERSIAL,
        )
        session.add(labelset)
        session.flush()
        session.add(
            LabelSetHue(
                labelset_id=labelset.id, hue_id=hues[i % 3].id, ordinal=Ordinal.PRIMARY
            )
        )
        session.add(
            BookListItem(booklist_id=booklist.id, work_id=work.id, order_id=i + 1)
        )
        works.append(work.id)
    session.commit()
    session.execute(text("REFRESH MATERIALIZED VIEW recommendable_editions"))
    session.commit()

    raw = FIXTURE.read_text().replace('"starting-year-7"', json.dumps(booklist.slug))
    fixture = json.loads(raw)
    data = fixture["flow_data"]
    flow = _create_flow(
        session,
        name=fixture["name"],
        entry_node_id=fixture["entry_node_id"],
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
    flow.info = fixture["info"]
    session.commit()
    cleanup_flow[0].append(flow.id)
    yield flow.id, works, booklist.id
    session.rollback()
    session.execute(text("DELETE FROM book_lists WHERE id = :id"), {"id": booklist.id})
    session.execute(
        text(
            "DELETE FROM labelset_hue_association WHERE labelset_id IN "
            "(SELECT id FROM labelsets WHERE work_id = ANY(:ids))"
        ),
        {"ids": works},
    )
    for table, key in (
        ("labelsets", "work_id"),
        ("editions", "work_id"),
        ("works", "id"),
    ):
        session.execute(
            text(f"DELETE FROM {table} WHERE {key} = ANY(:ids)"), {"ids": works}
        )
    session.execute(
        text("DELETE FROM hues WHERE id = ANY(:ids)"), {"ids": [h.id for h in hues]}
    )
    session.commit()
    session.execute(text("REFRESH MATERIALIZED VIEW recommendable_editions"))
    session.commit()


def new_passport(client, flow_id, **context):
    chat = Chat(client, flow_id, **context)
    assert "Year 7 Reading Passport" in chat.said
    chat.choose("new")
    return chat, chat.passport["code"]


def test_progress_survives_between_visits(client, year7):
    flow_id, works, _ = year7
    chat, code = new_passport(client, flow_id)
    assert chat.passport["total"] == BOOK_COUNT
    chat.choose("tick")
    chat.tick(works[:2])
    assert chat.passport["read_count"] == 2
    assert chat.passport["milestone"] == 0
    chat.choose("none")
    chat.choose("done")
    assert chat.ended
    assert code in chat.said

    linked = Chat(client, flow_id, passport_code=code)
    assert linked.passport["read_count"] == 2

    typed = Chat(client, flow_id)
    typed.choose("code")
    typed.send(f"  {code.replace('-', ' ').upper()} ", "text")
    assert [book["value"] for book in typed.passport["read"]] == [
        str(w) for w in works[:2]
    ]
    typed.choose("tick")
    assert not {str(w) for w in works[:2]} & set(typed.values)


@pytest.mark.parametrize("context", [{}, {"passport_code": "brave-otter-0000"}])
def test_unknown_code_lets_the_reader_try_again(client, year7, context):
    flow_id, _, _ = year7
    chat = Chat(client, flow_id, **context)
    if not context:
        chat.choose("code")
        chat.send("not a code", "text")
    assert "can't find a passport" in chat.said
    chat.choose("new")
    assert chat.passport["read_count"] == 0


def test_celebrates_each_milestone_once(client, year7):
    flow_id, works, _ = year7
    chat, _ = new_passport(client, flow_id)
    reached = []
    for start, end in ((0, 4), (4, 6), (6, 10), (10, 12), (12, 20), (20, 21)):
        chat.choose("tick")
        chat.tick(works[start:end])
        reached.append((chat.passport["read_count"], chat.passport["milestone"]))
        for count, words in ((5, "FIVE"), (10, "TEN"), (20, "TWENTY")):
            assert (words in chat.said) == (chat.passport["milestone"] == count)
        if "none" in chat.values:
            chat.choose("none")
    assert reached == [(4, 0), (6, 5), (10, 10), (12, 0), (20, 20), (21, 0)]
    chat.choose("tick")
    assert "every single book" in chat.said
    chat.choose("suggest")
    assert "run out of suggestions" in chat.said


def test_suggestions_match_what_the_reader_liked(client, year7):
    flow_id, works, _ = year7
    chat, _ = new_passport(client, flow_id)
    chat.choose("suggest")
    assert "from the list to try next" in chat.said
    assert "Passport 03" not in chat.suggested

    chat.choose("tick")
    chat.tick([works[0], works[1]])
    chat.choose(str(works[0]))
    assert "If you liked Passport 00, try" in chat.said
    # 03 shares the hue but is not suitable to recommend.
    assert chat.suggested == ["Passport 06", "Passport 09", "Passport 12"]

    chat.choose("suggest")
    assert "Going by the books you've read" in chat.said
    assert "Passport 02" not in chat.suggested


def test_a_mistaken_tick_can_be_undone(client, year7, session):
    flow_id, works, _ = year7
    chat, code = new_passport(client, flow_id)
    chat.choose("undo")
    assert "nothing to undo" in chat.said
    chat.choose("tick")
    chat.tick(works[:5])
    chat.choose("none")
    chat.choose("undo")
    chat.tick([works[4]])
    assert chat.passport["read_count"] == 4


def test_books_outside_the_list_are_ignored(client, year7, session):
    flow_id, works, _ = year7
    chat, code = new_passport(client, flow_id)
    chat.choose("tick")
    chat.send(f"{works[0]},2147483648,999999999,abc,-1", "multiple_choice")
    assert chat.passport["read_count"] == 1
    session.rollback()
    stamps = session.scalars(
        select(ReadingPassportStamp.work_id)
        .join(ReadingPassport, ReadingPassport.id == ReadingPassportStamp.passport_id)
        .where(ReadingPassport.code == code)
    ).all()
    assert stamps == [works[0]]


def test_passport_remembers_the_school_it_started_from(
    client, year7, session, test_school
):
    flow_id, _, booklist_id = year7
    school = str(test_school.wriveted_identifier)
    _, code = new_passport(client, flow_id, school_wriveted_id=school)
    session.rollback()
    passport = session.scalars(
        select(ReadingPassport).where(ReadingPassport.code == code)
    ).one()
    assert str(passport.school_id) == school
    assert passport.booklist_id == booklist_id


def test_a_library_link_only_opens_flows_marked_for_it(
    client, year7, session, test_school
):
    flow_id, _, _ = year7
    flow = session.get(FlowDefinition, flow_id)
    flow.info = {}
    session.commit()
    response = client.post(
        "/v1/chat/start",
        json={
            "flow_id": str(flow_id),
            "library_uuid": str(test_school.wriveted_identifier),
        },
    )
    assert response.status_code == 400 or "Reading Passport" not in response.text
