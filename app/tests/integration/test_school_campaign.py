"""School campaign: per-recipient rendering, eligibility and idempotent queuing."""

import re
import uuid

import pytest
from sqlalchemy import select

from app.models.educator import Educator
from app.models.event import Event
from app.models.event_outbox import EventOutbox
from app.services import school_campaign as campaign
from app.services.broadcast import make_unsubscribe_token

SUBJECT = "$school_name's year with Huey"
HTML = (
    "<p>Hi $first_name, $school_name had $chats chats.</p>"
    '<a href="$unsubscribe_url">Unsubscribe</a>'
)


@pytest.fixture(autouse=True)
def no_delivery_nudge(monkeypatch):
    monkeypatch.setattr(campaign, "trigger_email_delivery", lambda: None)


def _educator(session, school_id: int, **overrides) -> Educator:
    values = dict(
        name="Teacher",
        email=f"teacher-{uuid.uuid4().hex[:10]}@example.com",
        is_active=True,
        school_id=school_id,
        marketing_opt_out=False,
    )
    values.update(overrides)
    educator = Educator(**values)
    session.add(educator)
    session.commit()
    return educator


def _recipient(user, **fields) -> campaign.CampaignRecipient:
    merge = {"first_name": "Sam", "school_name": "Test School", "chats": "12"}
    merge.update(fields)
    return campaign.CampaignRecipient(user_id=user.id, merge_fields=merge)


def _campaign_rows(session, name: str) -> list[EventOutbox]:
    session.rollback()
    return session.scalars(
        select(EventOutbox).where(EventOutbox.correlation_id.like(f"campaign:{name}:%"))
    ).all()


def test_prepare_renders_escaped_fields_and_unsubscribe_link(session, test_school):
    user = _educator(session, test_school.id)
    result = campaign.prepare(
        session,
        campaign=f"c-{uuid.uuid4().hex[:8]}",
        subject_template=SUBJECT,
        html_template=HTML,
        recipients=[_recipient(user, school_name="Tom & Jerry <PS>")],
    )

    [email] = result.queued
    assert email.to_email == user.email
    assert email.subject == "Tom & Jerry <PS>'s year with Huey"
    assert "Tom &amp; Jerry &lt;PS&gt;" in email.html
    assert "/v1/email/unsubscribe?token=" in email.html
    assert result.skipped == {}


def test_prepare_refuses_a_template_with_an_unfilled_field(session, test_school):
    user = _educator(session, test_school.id)
    with pytest.raises(KeyError):
        campaign.prepare(
            session,
            campaign=f"c-{uuid.uuid4().hex[:8]}",
            subject_template=SUBJECT,
            html_template=HTML + "$top_book",
            recipients=[_recipient(user)],
        )


def test_prepare_skips_ineligible_users_at_send_time(session, test_school):
    opted_out = _educator(session, test_school.id, marketing_opt_out=True)
    inactive = _educator(session, test_school.id, is_active=False)
    ok = _educator(session, test_school.id)
    missing = uuid.uuid4()

    result = campaign.prepare(
        session,
        campaign=f"c-{uuid.uuid4().hex[:8]}",
        subject_template=SUBJECT,
        html_template=HTML,
        recipients=[
            _recipient(opted_out),
            _recipient(inactive),
            _recipient(ok),
            campaign.CampaignRecipient(user_id=missing, merge_fields={}),
        ],
    )

    assert [email.user_id for email in result.queued] == [ok.id]
    assert result.skipped == {
        opted_out.id: "opted_out",
        inactive.id: "inactive",
        missing: "missing_user",
    }


def test_prepare_rejects_duplicate_users(session, test_school):
    user = _educator(session, test_school.id)
    with pytest.raises(ValueError):
        campaign.prepare(
            session,
            campaign="dup",
            subject_template=SUBJECT,
            html_template=HTML,
            recipients=[_recipient(user), _recipient(user)],
        )


def test_queue_commits_marketing_mail_and_a_rerun_sends_nothing(session, test_school):
    name = f"c-{uuid.uuid4().hex[:8]}"
    first = _educator(session, test_school.id)
    second = _educator(session, test_school.id)

    def run(recipients):
        result = campaign.prepare(
            session,
            campaign=name,
            subject_template=SUBJECT,
            html_template=HTML,
            recipients=recipients,
        )
        return result, campaign.queue(session, campaign=name, emails=result.queued)

    _, queued = run([_recipient(first)])
    assert queued == 1

    result, queued = run([_recipient(first), _recipient(second)])
    assert queued == 1
    assert result.skipped == {first.id: "already_queued"}

    rows = _campaign_rows(session, name)
    assert sorted(row.correlation_id for row in rows) == sorted(
        [
            campaign.correlation_id(name, first.id),
            campaign.correlation_id(name, second.id),
        ]
    )
    for row in rows:
        assert row.destination == "email:marketing"
        headers = row.payload["email_data"]["headers"]
        assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_overlapping_runs_queue_each_user_once(session, test_school):
    name = f"c-{uuid.uuid4().hex[:8]}"
    user = _educator(session, test_school.id)

    def prepared():
        return campaign.prepare(
            session,
            campaign=name,
            subject_template=SUBJECT,
            html_template=HTML,
            recipients=[_recipient(user)],
        )

    # Both runs read the outbox before either queues.
    first, second = prepared(), prepared()
    assert campaign.queue(session, campaign=name, emails=first.queued) == 1
    assert campaign.queue(session, campaign=name, emails=second.queued) == 0

    assert len(_campaign_rows(session, name)) == 1


def test_campaign_names_cannot_collide_through_separators():
    with pytest.raises(ValueError):
        campaign.correlation_id("xmas:2026", uuid.uuid4())


def test_test_send_goes_only_to_the_reviewer_and_does_not_count(session, test_school):
    name = f"c-{uuid.uuid4().hex[:8]}"
    user = _educator(session, test_school.id)
    school_name = f"School {name}"
    result = campaign.prepare(
        session,
        campaign=name,
        subject_template=SUBJECT,
        html_template=HTML,
        recipients=[_recipient(user, school_name=school_name)],
    )
    campaign.queue_test(session, email=result.queued[0], to_email="me@example.com")
    session.commit()

    assert _campaign_rows(session, name) == []
    rows = session.scalars(
        select(EventOutbox).where(EventOutbox.event_type == "email_notification")
    ).all()
    sent = [
        row.payload["email_data"]
        for row in rows
        if isinstance(row.payload, dict)
        and row.payload.get("email_data", {}).get("subject")
        == f"[Test] {school_name}'s year with Huey"
    ]
    assert [data["to_emails"] for data in sent] == [["me@example.com"]]

    again = campaign.prepare(
        session,
        campaign=name,
        subject_template=SUBJECT,
        html_template=HTML,
        recipients=[_recipient(user, school_name=school_name)],
    )
    assert [email.user_id for email in again.queued] == [user.id]


QUESTION_HTML = HTML + (
    '<a href="$interest_yes_url">Yes</a><a href="$interest_no_url">No</a>'
)


def _answer_links(session, user, *, test: bool = False) -> dict[str, str]:
    result = campaign.prepare(
        session,
        campaign=f"c-{uuid.uuid4().hex[:8]}",
        subject_template=SUBJECT,
        html_template=QUESTION_HTML,
        recipients=[_recipient(user)],
        test=test,
    )
    [email] = result.queued
    hrefs = re.findall(r'href="([^"]+/v1/email/respond\?token=[^"]+)"', email.html)
    yes, no = hrefs
    return {"yes": yes.split("/v1", 1)[1], "no": no.split("/v1", 1)[1]}


def _answers(session, user) -> list[str]:
    session.rollback()
    return session.scalars(
        select(Event.info["answer"].astext)
        .where(Event.title == campaign.RESPONSE_EVENT_TITLE, Event.user_id == user.id)
        .order_by(Event.timestamp)
    ).all()


def test_prepare_fills_answer_links_for_each_recipient(session, test_school):
    user = _educator(session, test_school.id)
    links = _answer_links(session, user)

    yes = campaign.verify_response_token(links["yes"].split("token=")[1])
    no = campaign.verify_response_token(links["no"].split("token=")[1])
    assert (yes.user_id, yes.question, yes.answer, yes.test) == (
        user.id,
        "interest",
        "yes",
        False,
    )
    assert (no.question, no.answer) == ("interest", "no")


def test_answer_page_records_nothing_until_posted(client, session, test_school):
    user = _educator(session, test_school.id)
    links = _answer_links(session, user)

    page = client.get(f"/v1{links['yes']}")
    assert page.status_code == 200
    assert "<button type='submit'" in page.text
    assert "<script" not in page.text
    assert "Change to no" in page.text
    assert _answers(session, user) == []

    posted = client.post(f"/v1{links['yes']}", headers={"user-agent": "Mail/1.0"})
    assert posted.status_code == 200
    assert "Change my answer to no" in posted.text
    assert _answers(session, user) == ["yes"]
    event = session.scalars(
        select(Event).where(
            Event.title == campaign.RESPONSE_EVENT_TITLE, Event.user_id == user.id
        )
    ).one()
    assert event.school_id is None
    assert event.info["user_agent"] == "Mail/1.0"


def test_repeating_an_answer_is_ignored_and_changing_it_counts(
    client, session, test_school
):
    user = _educator(session, test_school.id)
    links = _answer_links(session, user)

    client.post(f"/v1{links['yes']}")
    client.post(f"/v1{links['yes']}")
    client.post(f"/v1{links['no']}")

    assert _answers(session, user) == ["yes", "no"]


def test_answers_from_test_emails_are_not_recorded(client, session, test_school):
    user = _educator(session, test_school.id)
    links = _answer_links(session, user, test=True)

    assert client.post(f"/v1{links['yes']}").status_code == 200
    assert _answers(session, user) == []


def test_answer_with_bad_or_unsubscribe_token_is_rejected(client, session, test_school):
    user = _educator(session, test_school.id)
    unsubscribe_token = make_unsubscribe_token(user.id)
    for token in ("garbage", unsubscribe_token):
        assert client.get(f"/v1/email/respond?token={token}").status_code == 400
        assert client.post(f"/v1/email/respond?token={token}").status_code == 400
