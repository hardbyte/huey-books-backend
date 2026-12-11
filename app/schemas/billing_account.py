from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator

from app.models.billing_account import BillingAccountOwnerKind
from app.models.school_billing import SchoolBillingAttemptStatus, SchoolBillingMethod


class BillingAccountCreateIn(BaseModel):
    owner_kind: BillingAccountOwnerKind
    display_name: str | None = Field(default=None, max_length=200)
    billing_email: EmailStr | None = None
    organisation_id: UUID | None = None
    school_id: UUID | None = None


class BillingAccountPatch(BaseModel):
    display_name: str | None = Field(default=None, max_length=200)
    billing_email: EmailStr | None = None


class BillingAccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    owner_kind: BillingAccountOwnerKind
    display_name: str
    billing_email: str | None = None
    school_id: UUID | None = None
    organisation_id: UUID | None = None
    created_at: datetime


class BillingAccountMemberOut(BaseModel):
    user_id: UUID
    name: str | None = None
    email: str | None = None
    role: str
    created_at: datetime


class BillingAccountMemberIn(BaseModel):
    email: EmailStr


class BillingAccountInvitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    created_at: datetime
    expires_at: datetime


class BillingAccountInvitationAcceptIn(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class SponsorshipOfferIn(BaseModel):
    """A school to pay for, or a purpose for Huey Books to place it against."""

    school_id: UUID | None = None
    purpose: str | None = Field(default=None, max_length=200)
    country_code: str | None = Field(default=None, min_length=2, max_length=3)
    message: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _school_or_purpose(self):
        if self.school_id is None and not (self.purpose or "").strip():
            raise ValueError("Choose a school or describe a purpose")
        return self


class SponsorInvoiceIn(BaseModel):
    billing_email: EmailStr
    billing_name: str | None = Field(default=None, max_length=200)
    po_number: str | None = Field(default=None, max_length=100)


SponsorshipState = Literal[
    "offered", "accepted", "declined", "withdrawn", "expired", "ended"
]
PayingState = Literal["paying", "lapsed", "not_started"]
SponsorshipDecision = Literal["accept", "decline", "end"]


class SponsorshipPlaceIn(BaseModel):
    school_id: UUID


class SponsorshipAttemptBrief(BaseModel):
    id: UUID
    method: SchoolBillingMethod
    status: SchoolBillingAttemptStatus
    checkout_url: str | None = None
    hosted_invoice_url: str | None = None
    expires_at: datetime | None = None


class SponsorshipOut(BaseModel):
    id: UUID
    status: SponsorshipState
    paying: PayingState
    paid_through: datetime | None = None
    school_id: UUID | None = None
    school_name: str | None = None
    purpose: str | None = None
    billing_account_id: UUID
    sponsor_name: str
    message: str | None = None
    offered_at: datetime
    expires_at: datetime
    responded_at: datetime | None = None
    ended_at: datetime | None = None
    invoice_available: bool = True
    # Only in the sponsor's own view: it links to the sponsor's customer.
    latest_attempt: SponsorshipAttemptBrief | None = None
