"""A school invites a family grown-up to follow a student's reading at home."""

import pytest
from sqlalchemy import select

from app.models.reader_guardian import ReaderGuardian
from app.services import family, guardians
from app.tests.integration.test_guardian_invitations import (
    _email_of,
    _guardian_ids,
    _token,
)
from app.tests.integration.test_reader_guardians import (
    two_households as two_households,  # noqa: F401
)


@pytest.fixture()
def outbox(monkeypatch):
    sent = []

    async def capture(db, email_data, **kwargs):
        sent.append(email_data)

    monkeypatch.setattr(guardians, "send_email_reliable", capture)
    monkeypatch.setattr(family, "send_email_reliable", capture)
    return sent


def _invite(client, headers, student_id, email, name="Pat"):
    return client.post(
        f"/v1/students/{student_id}/guardian-invitations",
        headers=headers,
        json={"name": name, "email": email},
    )


@pytest.fixture()
def linked(
    client,
    session,
    two_households,
    outbox,
    test_school,
    test_student_user_account,
    admin_of_test_school_headers,
):
    """The school invites Pat to follow its student, and Pat accepts."""
    (pat_id, pat_headers, ava_id), sam = two_households
    student_id = test_student_user_account.id
    invited = _invite(
        client, admin_of_test_school_headers, student_id, _email_of(session, pat_id)
    )
    assert invited.status_code == 201, invited.text
    accepted = client.post(
        "/v1/guardian-invitations/accept",
        headers=pat_headers,
        json={"token": _token(outbox[0])},
    )
    assert accepted.status_code == 200, accepted.text
    return (pat_id, pat_headers, ava_id), sam, student_id


def test_a_school_invites_a_grown_up_who_accepts(
    client,
    session,
    two_households,
    outbox,
    test_school,
    test_student_user_account,
    admin_of_test_school_headers,
):
    (pat_id, pat_headers, ava_id), _ = two_households
    student_id = test_student_user_account.id
    pat_email = _email_of(session, pat_id)

    invited = _invite(client, admin_of_test_school_headers, student_id, pat_email)
    assert invited.status_code == 201, invited.text
    [mail] = outbox
    assert mail["to_emails"] == [pat_email]
    assert mail["subject"] == (
        f"{test_school.name} invited you to follow Test's reading"
    )
    token = _token(mail)

    preview = client.post("/v1/guardian-invitations/preview", json={"token": token})
    assert preview.status_code == 200, preview.text
    assert preview.json()["school_name"] == test_school.name
    assert "Test" not in preview.json()["invitee_name"]

    listed = client.get(
        f"/v1/students/{student_id}/guardians", headers=admin_of_test_school_headers
    )
    assert listed.status_code == 200, listed.text
    assert [i["email"] for i in listed.json()["invitations"]] == [pat_email]

    accepted = client.post(
        "/v1/guardian-invitations/accept", headers=pat_headers, json={"token": token}
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["children"] == [
        {
            "id": str(student_id),
            "name": "Test",
            "age": None,
            "reading_ability": None,
            "school_name": test_school.name,
        }
    ]
    # Staff see who joined on the student's page rather than by email.
    assert len(outbox) == 1
    assert _guardian_ids(session, student_id) == {pat_id}

    children = client.get("/v1/family/children", headers=pat_headers).json()
    assert {c["name"]: c["school_name"] for c in children} == {
        "Ava": None,
        "Test": test_school.name,
    }
    listed = client.get(
        f"/v1/students/{student_id}/guardians", headers=admin_of_test_school_headers
    ).json()
    assert [g["user_id"] for g in listed["guardians"]] == [str(pat_id)]
    assert listed["invitations"] == []


def test_the_school_manages_the_students_profile(client, session, linked, outbox):
    (pat_id, pat_headers, _), (sam_id, _, _), student_id = linked
    child_url = f"/v1/family/children/{student_id}"

    assert (
        client.patch(child_url, headers=pat_headers, json={"name": "X"}).status_code
        == 403
    )
    assert client.delete(child_url, headers=pat_headers).status_code == 403
    another = client.post(
        "/v1/family/guardian-invitations",
        headers=pat_headers,
        json={
            "name": "Sam",
            "email": _email_of(session, sam_id),
            "child_ids": [str(student_id)],
        },
    )
    assert another.status_code == 403, another.text

    supporter = client.post(
        f"{child_url}/supporter-invitations",
        headers=pat_headers,
        json={"name": "Nana", "email": "nana@example.com", "nickname": "Nana"},
    )
    assert supporter.status_code == 201, supporter.text

    assert client.get(f"/v1/user/{student_id}", headers=pat_headers).status_code == 200
    edit = client.patch(
        f"/v1/user/{student_id}", headers=pat_headers, json={"name": "Renamed"}
    )
    assert edit.status_code == 403, edit.text
    token = client.post(f"/v1/user/{student_id}/auth-token", headers=pat_headers)
    assert token.status_code == 403, token.text


def test_a_students_only_grown_up_can_leave(client, session, linked):
    (pat_id, pat_headers, _), _, student_id = linked
    left = client.delete(
        f"/v1/family/children/{student_id}/guardians/{pat_id}", headers=pat_headers
    )
    assert left.status_code == 204, left.text
    assert _guardian_ids(session, student_id) == set()


def test_staff_remove_a_grown_up_and_withdraw_invitations(
    client, session, linked, outbox, admin_of_test_school_headers
):
    (pat_id, _, _), (sam_id, _, _), student_id = linked
    invited = _invite(
        client,
        admin_of_test_school_headers,
        student_id,
        _email_of(session, sam_id),
        name="Sam",
    )
    revoked = client.delete(
        f"/v1/students/{student_id}/guardian-invitations/{invited.json()['id']}",
        headers=admin_of_test_school_headers,
    )
    assert revoked.status_code == 204, revoked.text
    listed = client.get(
        f"/v1/students/{student_id}/guardians", headers=admin_of_test_school_headers
    )
    assert listed.json()["invitations"] == []

    removed = client.delete(
        f"/v1/students/{student_id}/guardians/{pat_id}",
        headers=admin_of_test_school_headers,
    )
    assert removed.status_code == 204, removed.text
    assert _guardian_ids(session, student_id) == set()


def test_only_the_students_school_can_invite(
    client, session, two_households, outbox, test_student_user_account
):
    (pat_id, pat_headers, _), (sam_id, _, _) = two_households
    student_id = test_student_user_account.id
    invited = _invite(client, pat_headers, student_id, _email_of(session, sam_id))
    assert invited.status_code == 404
    listed = client.get(f"/v1/students/{student_id}/guardians", headers=pat_headers)
    assert listed.status_code == 404
    assert outbox == []


def test_an_invitation_stops_working_once_the_student_is_inactive(
    client,
    session,
    two_households,
    outbox,
    test_student_user_account,
    admin_of_test_school_headers,
):
    (pat_id, pat_headers, _), _ = two_households
    student = test_student_user_account
    _invite(
        client, admin_of_test_school_headers, student.id, _email_of(session, pat_id)
    )
    student.is_active = False
    session.add(student)
    session.commit()

    accepted = client.post(
        "/v1/guardian-invitations/accept",
        headers=pat_headers,
        json={"token": _token(outbox[0])},
    )
    assert accepted.status_code == 404, accepted.text
    assert (
        session.scalar(
            select(ReaderGuardian).where(ReaderGuardian.reader_id == student.id)
        )
        is None
    )


def test_the_profile_picker_lists_every_child_looked_after(client, linked):
    (pat_id, pat_headers, ava_id), _, student_id = linked
    me = client.get("/v1/auth/me", headers=pat_headers)
    assert me.status_code == 200, me.text
    children = me.json()["user"]["children"]
    assert [(c["id"], c["type"]) for c in children] == [
        (str(ava_id), "public"),
        (str(student_id), "student"),
    ]
