"""Runs the seeded family signup chat end to end against the internal handler."""

import json
from pathlib import Path

from sqlalchemy import select

from app.models.cms import ConnectionType, NodeType
from app.models.public_reader import PublicReader
from app.models.user import User, UserAccountType
from app.services.security import get_payload_from_access_token
from app.tests.integration.test_chat_runtime import _create_flow
from app.tests.integration.test_chat_runtime import (  # noqa: F401
    cleanup_flow as cleanup_flow,
)

FIXTURE = Path(__file__).parents[3] / "scripts/fixtures/family-onboarding-flow.json"


def _seed_family_flow(session, cleanup_flow):
    fixture = json.loads(FIXTURE.read_text())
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
    cleanup_flow[0].append(flow.id)
    return flow


def _texts(payload):
    return [json.dumps(m) for m in payload.get("messages", [])]


def _run(client, flow, token, answers):
    headers = {"Authorization": f"Bearer {token}"}
    response = client.post(
        "/v1/chat/start", json={"flow_id": str(flow.id)}, headers=headers
    )
    assert response.status_code == 201, response.text
    start = response.json()
    said = _texts(start["next_node"])
    for value, input_type in answers:
        response = client.post(
            f"/v1/chat/sessions/{start['session_token']}/interact",
            json={"input": value, "input_type": input_type},
            headers={**headers, "X-CSRF-Token": start["csrf_token"]},
        )
        assert response.status_code == 200, response.text
        said += _texts(response.json())
    return response.json(), said


def _child(name, age, level):
    return [(name, "text"), (age, "choice"), (level, "choice")]


def test_family_signup_adds_two_children(
    client, session, session_factory, cleanup_flow, test_user_account_token
):
    flow = _seed_family_flow(session, cleanup_flow)
    answers = (
        [("Jo", "text")]
        + _child("Ada", "7", "CAT_HAT")
        + [("yes", "choice")]
        + _child("Ben", "10", "TREEHOUSE")
        + [("no", "choice")]
    )

    final, said = _run(client, flow, test_user_account_token, answers)

    assert final["session_ended"] is True
    assert any("all set, Jo" in text for text in said), said
    assert any("ready for Ada and Ben" in text for text in said), said
    user_id = get_payload_from_access_token(test_user_account_token).sub.split(":")[-1]
    with session_factory() as fresh:
        assert fresh.get(User, user_id).type == UserAccountType.PARENT
        children = fresh.scalars(
            select(PublicReader)
            .where(PublicReader.parent_id == user_id)
            .order_by(PublicReader.name)
        ).all()
        assert [c.name for c in children] == ["Ada", "Ben"]
        assert children[0].huey_attributes["age"] == 7
        assert children[0].huey_attributes["reading_ability"] == ["CAT_HAT"]


def test_family_signup_explains_a_staff_account(
    client, session, cleanup_flow, test_wrivetedadmin_account_token
):
    flow = _seed_family_flow(session, cleanup_flow)
    answers = [("Jo", "text")] + _child("Ada", "7", "SPOT") + [("no", "choice")]

    final, said = _run(client, flow, test_wrivetedadmin_account_token, answers)

    assert final["session_ended"] is True
    assert not any("all set" in text for text in said), said
    assert any("school or staff account" in text for text in said), said


def test_family_signup_says_which_children_did_not_fit(
    client, session, cleanup_flow, test_user_account_token
):
    flow = _seed_family_flow(session, cleanup_flow)
    answers = [("Jo", "text")]
    for i, name in enumerate(["Ada", "Ben", "Cy", "Di"]):
        answers += _child(name, "7", "SPOT")
        answers.append(("yes" if i < 3 else "no", "choice"))

    final, said = _run(client, flow, test_user_account_token, answers)
    assert any("ready for Ada, Ben, Cy and Di" in text for text in said), said

    final, said = _run(
        client,
        flow,
        test_user_account_token,
        [("Jo", "text")] + _child("Eve", "7", "SPOT") + [("no", "choice")],
    )
    assert not any("all set" in text for text in said), said
    assert any("up to 4 children" in text for text in said), said
