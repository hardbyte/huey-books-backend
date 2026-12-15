from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, Field

from app.models.user import UserAccountType
from app.schemas.subscription import SubscriptionBrief, SubscriptionDetail
from app.schemas.users.reader import ReaderIdentity
from app.schemas.users.user import UserDetail
from app.schemas.users.user_identity import UserBrief


class ParentBrief(UserBrief):
    type: Literal[UserAccountType.PARENT]
    # Every child the grown-up looks after; the ORM's own ``children`` holds
    # only those they created.
    children: list[ReaderIdentity] = Field(
        validation_alias=AliasChoices("looked_after", "children")
    )
    subscription: SubscriptionBrief | None = None


class ParentDetail(UserDetail, ParentBrief):
    type: Literal[UserAccountType.PARENT]
    parent_info: dict | None = None
    subscription: SubscriptionDetail | None = None
