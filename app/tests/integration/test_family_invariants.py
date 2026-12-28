"""Random walks over the family sharing API, checking its invariants after each step.

Two households (Pat with Ava, Sam with Leo) invite, accept, withdraw and remove
grown-ups and supporters in seeded random orders. Whatever the order, no request
may fail with a server error, and after every step:

- every child still has at least one grown-up, and at most the cap;
- nobody is both a grown-up and a supporter of the same child;
- supporters plus open supporter invitations stay within the cap;
- a grown-up can open the child, and anyone else gets a 404.
"""

import random
import re
from datetime import datetime, timezone

import pytest
from sqlalchemy import delete, func, select

from app.api.dependencies.security import create_user_access_token
from app.models.guardian_invitation import GuardianInvitation
from app.models.reader_guardian import ReaderGuardian
from app.models.supporter_invitation import SupporterInvitation
from app.models.supporter_reader_association import SupporterReaderAssociation
from app.models.user import User
from app.services import family, guardians
from app.services.family import MAX_SUPPORTERS_PER_CHILD
from app.services.guardians import MAX_GUARDIANS_PER_CHILD
from app.tests.integration.test_reader_guardians import (
    two_households as two_households,  # noqa: F401
)
from app.tests.util.random_strings import random_lower_string

STEPS = 40
SEEDS = range(12)


@pytest.fixture()
def mailbox(monkeypatch):
    sent = []

    async def capture(db, email_data, **kwargs):
        sent.append(email_data)

    monkeypatch.setattr(family, "send_email_reliable", capture)
    monkeypatch.setattr(guardians, "send_email_reliable", capture)
    return sent


def _headers(user_id) -> dict:
    return {"Authorization": f"bearer {create_user_access_token(User(id=user_id))}"}


def _token(mail) -> str:
    return re.search(r"token=([\w-]+)", mail["text_content"]).group(1)


class FamilyWalk:
    def __init__(self, client, session, households, mailbox, seed):
        (pat_id, _, ava_id), (sam_id, _, leo_id) = households
        self.client, self.session, self.mailbox = client, session, mailbox
        self.rng = random.Random(seed)
        self.grown_ups = [pat_id, sam_id]
        self.children = [ava_id, leo_id]
        self.emails = {
            uid: session.scalar(select(User.email).where(User.id == uid))
            for uid in self.grown_ups
        }
        self.outsiders = [f"{random_lower_string(10)}@example.com" for _ in range(3)]
        self.supporter_tokens: list[str] = []
        self.guardian_tokens: list[tuple[str, object]] = []
        self.log: list[str] = []

    def _ok(self, response, step):
        assert response.status_code < 500, (
            f"{step} -> {response.status_code}: {response.text}\n" + "\n".join(self.log)
        )
        self.log.append(f"{step} -> {response.status_code}")
        return response

    def _guardian_ids(self, child_id):
        return set(
            self.session.scalars(
                select(ReaderGuardian.user_id).where(
                    ReaderGuardian.reader_id == child_id
                )
            )
        )

    def _new_mail(self, before):
        return self.mailbox[before:]

    def invite_grown_up(self):
        actor = self.rng.choice(self.grown_ups)
        invitee = self.rng.choice([g for g in self.grown_ups if g != actor])
        kids = self.rng.sample(self.children, self.rng.randint(1, 2))
        before = len(self.mailbox)
        self._ok(
            self.client.post(
                "/v1/family/guardian-invitations",
                headers=_headers(actor),
                json={
                    "name": "Grown-up",
                    "email": self.emails[invitee],
                    "child_ids": [str(k) for k in kids],
                },
            ),
            f"invite_grown_up {actor}->{invitee} {kids}",
        )
        for mail in self._new_mail(before):
            if mail["to_emails"] == [self.emails[invitee]]:
                self.guardian_tokens.append((_token(mail), invitee))

    def accept_grown_up(self):
        if not self.guardian_tokens:
            return
        token, invitee = self.rng.choice(self.guardian_tokens)
        self._ok(
            self.client.post(
                "/v1/guardian-invitations/accept",
                headers=_headers(invitee),
                json={"token": token},
            ),
            f"accept_grown_up {invitee}",
        )

    def invite_supporter(self):
        actor = self.rng.choice(self.grown_ups)
        child = self.rng.choice(self.children)
        email = self.rng.choice(self.outsiders + list(self.emails.values()))
        before = len(self.mailbox)
        self._ok(
            self.client.post(
                f"/v1/family/children/{child}/supporter-invitations",
                headers=_headers(actor),
                json={"name": "Jo", "email": email, "nickname": "Nana"},
            ),
            f"invite_supporter {actor} {child} {email}",
        )
        self.supporter_tokens += [
            _token(m)
            for m in self._new_mail(before)
            if "/cheer/accept/" in m["text_content"]
        ]

    def accept_supporter(self):
        if not self.supporter_tokens:
            return
        self._ok(
            self.client.post(
                "/v1/supporter-invitations/accept",
                json={"token": self.rng.choice(self.supporter_tokens)},
            ),
            "accept_supporter",
        )

    def remove_grown_up(self):
        actor = self.rng.choice(self.grown_ups)
        child = self.rng.choice(self.children)
        target = self.rng.choice(self.grown_ups)
        self._ok(
            self.client.delete(
                f"/v1/family/children/{child}/guardians/{target}",
                headers=_headers(actor),
            ),
            f"remove_grown_up {actor} removes {target} from {child}",
        )

    def remove_supporter(self):
        actor = self.rng.choice(self.grown_ups)
        child = self.rng.choice(self.children)
        supporter = self.session.scalar(
            select(SupporterReaderAssociation.supporter_id).where(
                SupporterReaderAssociation.reader_id == child
            )
        )
        if supporter is None:
            return
        self._ok(
            self.client.delete(
                f"/v1/family/children/{child}/supporters/{supporter}",
                headers=_headers(actor),
            ),
            f"remove_supporter {actor} {child}",
        )

    def check(self):
        self.session.expire_all()
        now = datetime.now(timezone.utc)
        history = "\n".join(self.log)
        for child in self.children:
            grown_ups = self._guardian_ids(child)
            assert 1 <= len(grown_ups) <= MAX_GUARDIANS_PER_CHILD, history
            supporters = set(
                self.session.scalars(
                    select(SupporterReaderAssociation.supporter_id).where(
                        SupporterReaderAssociation.reader_id == child
                    )
                )
            )
            assert not grown_ups & supporters, history
            pending = self.session.scalar(
                select(func.count()).where(
                    SupporterInvitation.reader_id == child,
                    SupporterInvitation.accepted_at.is_(None),
                    SupporterInvitation.revoked_at.is_(None),
                    SupporterInvitation.expires_at > now,
                )
            )
            assert len(supporters) + pending <= MAX_SUPPORTERS_PER_CHILD, history
            for user in self.grown_ups:
                seen = self.client.get(
                    f"/v1/family/children/{child}/supporters", headers=_headers(user)
                ).status_code
                assert seen == (200 if user in grown_ups else 404), (
                    f"{user} on {child}: {seen}\n{history}"
                )

    def step(self):
        getattr(
            self,
            self.rng.choice(
                [
                    "invite_grown_up",
                    "accept_grown_up",
                    "invite_supporter",
                    "accept_supporter",
                    "remove_grown_up",
                    "remove_supporter",
                ]
            ),
        )()
        self.check()

    def cleanup(self):
        self.session.rollback()
        for model in (SupporterReaderAssociation, SupporterInvitation):
            self.session.execute(
                delete(model).where(model.reader_id.in_(self.children))
            )
        self.session.execute(
            delete(User).where(func.lower(User.email).in_(self.outsiders))
        )
        self.session.execute(
            delete(GuardianInvitation).where(
                GuardianInvitation.email.in_(list(self.emails.values()))
            )
        )
        self.session.commit()


@pytest.mark.parametrize("seed", SEEDS)
def test_family_sharing_invariants_hold_in_any_order(
    client, session, two_households, mailbox, seed
):
    walk = FamilyWalk(client, session, two_households, mailbox, seed)
    try:
        walk.check()
        for _ in range(STEPS):
            walk.step()
    finally:
        walk.cleanup()
