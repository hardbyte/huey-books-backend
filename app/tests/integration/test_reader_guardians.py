"""Any number of grown-ups can look after the same child."""

import pytest
from sqlalchemy import delete, select

from app.models.public_reader import PublicReader
from app.models.reader_guardian import ReaderGuardian
from app.models.user import User


def _onboard(client, headers, parent_name, child_name):
    response = client.post(
        "/v1/onboarding/family",
        headers=headers,
        json={"parent_name": parent_name, "children": [{"name": child_name}]},
    )
    assert response.status_code == 200, response.text


def _children_of(session, user_id):
    return list(
        session.scalars(
            select(PublicReader)
            .join(ReaderGuardian, ReaderGuardian.reader_id == PublicReader.id)
            .where(ReaderGuardian.user_id == user_id)
        )
    )


@pytest.fixture()
def two_households(
    client,
    session,
    test_user_account,
    test_user_account_headers,
    test_public_user_hacker,
    test_public_user_hacker_headers,
):
    """Pat with Ava, and Sam with Leo, as two separate grown-ups."""
    pat_id, sam_id = test_user_account.id, test_public_user_hacker.id
    _onboard(client, test_user_account_headers, "Pat", "Ava")
    _onboard(client, test_public_user_hacker_headers, "Sam", "Leo")
    session.expunge_all()
    [ava] = _children_of(session, pat_id)
    [leo] = _children_of(session, sam_id)
    ava_id, leo_id = ava.id, leo.id
    yield (
        (pat_id, test_user_account_headers, ava_id),
        (sam_id, test_public_user_hacker_headers, leo_id),
    )

    session.rollback()
    session.execute(delete(User).where(User.id.in_([ava_id, leo_id])))
    session.commit()


def _share(session, child_id, user_id, added_by):
    session.add(ReaderGuardian(reader_id=child_id, user_id=user_id, added_by=added_by))
    session.commit()


def test_signup_records_the_parent_as_a_grown_up(session, two_households):
    (pat_id, _, ava_id), _ = two_households
    link = session.get(ReaderGuardian, (ava_id, pat_id))
    assert link is not None
    assert link.added_by == pat_id


def test_a_shared_child_is_managed_by_every_grown_up(client, session, two_households):
    (pat_id, _, ava_id), (sam_id, sam_headers, leo_id) = two_households
    child_url = f"/v1/family/children/{ava_id}"

    assert (
        client.patch(child_url, headers=sam_headers, json={"age": 9}).status_code == 404
    )
    assert client.get(f"/v1/user/{ava_id}", headers=sam_headers).status_code == 403

    _share(session, ava_id, sam_id, added_by=pat_id)

    listed = client.get("/v1/family/children", headers=sam_headers)
    assert listed.status_code == 200, listed.text
    assert {c["id"] for c in listed.json()} == {str(ava_id), str(leo_id)}
    assert client.get(f"/v1/user/{ava_id}", headers=sam_headers).status_code == 200
    updated = client.patch(child_url, headers=sam_headers, json={"age": 9})
    assert updated.status_code == 200, updated.text
    assert updated.json()["age"] == 9
    supporters = client.get(f"{child_url}/supporters", headers=sam_headers)
    assert supporters.status_code == 200, supporters.text


def test_sharing_one_child_does_not_share_the_others(client, session, two_households):
    (pat_id, pat_headers, ava_id), (sam_id, _, leo_id) = two_households
    _share(session, ava_id, sam_id, added_by=pat_id)

    listed = client.get("/v1/family/children", headers=pat_headers)
    assert [c["id"] for c in listed.json()] == [str(ava_id)]
    leo_url = f"/v1/family/children/{leo_id}"
    assert (
        client.patch(leo_url, headers=pat_headers, json={"age": 5}).status_code == 404
    )


def test_three_grown_ups_can_share_a_child(session, two_households, test_user_account):
    (pat_id, _, ava_id), (sam_id, _, leo_id) = two_households
    _share(session, ava_id, sam_id, added_by=pat_id)
    # Leo's other grown-up joins Ava too: three adults, two homes.
    _share(session, leo_id, pat_id, added_by=sam_id)
    guardians = session.scalars(
        select(ReaderGuardian.user_id).where(ReaderGuardian.reader_id == ava_id)
    ).all()
    assert set(guardians) == {pat_id, sam_id}
    assert {c.id for c in _children_of(session, pat_id)} == {ava_id, leo_id}


def test_moving_parent_id_moves_the_mirrored_grown_up(session, two_households):
    (pat_id, _, ava_id), (sam_id, _, _) = two_households
    ava = session.get(PublicReader, ava_id)
    ava.parent_id = sam_id
    session.commit()
    guardians = session.scalars(
        select(ReaderGuardian.user_id).where(ReaderGuardian.reader_id == ava_id)
    ).all()
    assert guardians == [sam_id]


def test_deleting_a_child_removes_their_grown_up_links(client, session, two_households):
    (pat_id, pat_headers, ava_id), _ = two_households
    deleted = client.delete(f"/v1/family/children/{ava_id}", headers=pat_headers)
    assert deleted.status_code == 204, deleted.text
    session.expire_all()
    assert (
        session.scalars(
            select(ReaderGuardian).where(ReaderGuardian.reader_id == ava_id)
        ).all()
        == []
    )
