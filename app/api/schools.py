import copy
from typing import Any, List, Optional, Union
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Security
from fastapi_permissions import Allow, Authenticated, Deny, has_permission
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette import status
from structlog import get_logger

from app import crud
from app.api.common.pagination import PaginatedQueryParams
from app.api.dependencies.async_db_dep import DBSessionDep
from app.api.dependencies.school import (
    aget_school_from_wriveted_id,
    get_school_from_wriveted_id,
)
from app.api.dependencies.security import (
    get_active_principals,
    get_current_active_superuser,
    get_current_active_user_or_service_account,
    get_current_user,
)
from app.config import get_settings
from app.db.session import get_session
from app.models import Educator, School, SchoolAdmin, ServiceAccount
from app.models.user import User
from app.permissions import Permission
from app.repositories.billing_account_repository import school_sponsorship_repository
from app.repositories.event_repository import event_repository
from app.repositories.school_repository import school_repository
from app.schemas.school import (
    CompGrantRequest,
    CompGrantResponse,
    SchoolAdministratorPresence,
    SchoolBookbotInfo,
    SchoolCreateIn,
    SchoolDetail,
    SchoolPatchOptions,
    SchoolSelectorOption,
)
from app.schemas.school_billing import SchoolBillingStartResult, SchoolBillingStatus
from app.services.email_notification import (
    EmailType,
    send_email_reliable_sync,
    trigger_email_delivery,
)
from app.services.experiments import get_experiments
from app.services.school_access import (
    ActivePaidSubscriptionError,
    SchoolNotFoundError,
    grant_staff_comp,
)
from app.services.school_billing import (
    SchoolBillingConflictError,
    SchoolBillingError,
    create_school_billing_portal_session,
    create_school_checkout_session,
    create_school_contribution_checkout_session,
    create_school_invoice_subscription,
)
from app.services.school_billing_status import (
    resolve_school_billing_status,
    select_school_price_id,
)
from app.services.school_emails import render_school_staff_invite_html
from app.utils.dict_utils import deep_merge_dicts

logger = get_logger()

router = APIRouter(
    tags=["Schools"],
    dependencies=[Security(get_current_active_user_or_service_account)],
)

public_router = APIRouter(tags=["Public", "Schools"])

bulk_school_access_control_list = [
    (Allow, Authenticated, "read"),
    # if a user finds their school in the list,
    # proceeding with onboarding will "bind" their account
    # to the selected school, and mark its status as pending
    (Allow, Authenticated, "bind"),
    (Allow, Authenticated, "update"),
    # if a user can't find their school in the list,
    # we need to create a school with their provided details
    (Allow, Authenticated, "create"),
    (Allow, "role:admin", "create"),
    (Allow, "role:admin", "read-collection"),
    (Allow, "role:admin", "batch"),
    (Allow, "role:admin", "details"),
    (Allow, "role:library", "details"),
    (Allow, "role:lms", "details"),
    (Allow, "role:lms", "read"),
    (Allow, "role:lms", "read-collection"),
    # The following explicitly blocks LMS accounts from creating new schools
    (Deny, "role:lms", "create"),
    (Deny, "role:lms", "batch"),
]


def _get_huey_terms_acceptance(info: Any) -> Optional[dict]:
    if not isinstance(info, dict):
        return None
    terms_acceptance = info.get("terms_acceptance")
    if not isinstance(terms_acceptance, dict):
        return None
    huey_terms = terms_acceptance.get("huey_books")
    return huey_terms if isinstance(huey_terms, dict) else None


def _is_terms_only_info_patch(patch_info: Any) -> bool:
    if not isinstance(patch_info, dict):
        return False
    if set(patch_info.keys()) != {"terms_acceptance"}:
        return False
    terms_acceptance = patch_info.get("terms_acceptance")
    if not isinstance(terms_acceptance, dict):
        return False
    if set(terms_acceptance.keys()) != {"huey_books"}:
        return False
    return isinstance(terms_acceptance.get("huey_books"), dict)


def _is_terms_only_patch(patch: SchoolPatchOptions, patch_info: Any) -> bool:
    if any(
        [
            patch.status,
            patch.bookbot_type,
            patch.lms_type,
            patch.name,
            patch.student_domain,
            patch.teacher_domain,
        ]
    ):
        return False
    return _is_terms_only_info_patch(patch_info)


@router.get(
    "/schools",
    response_model=List[SchoolSelectorOption],
    dependencies=[
        # allow batch schools operations for any Authenticated user
        # that has the "read" permission - added in the school ACL.
        # Note we also filter the schools given the principals' permission
        # to ensure only schools that the account is allowed to see are
        # returned. Ref: https://github.com/holgi/fastapi-permissions/issues/3
        Permission("read", bulk_school_access_control_list)
    ],
)
async def get_schools(
    session: DBSessionDep,
    country_code: Optional[str] = Query(None, description="Filter schools by country"),
    state: Optional[str] = Query(None, description="Filter schools by state"),
    postcode: Optional[str] = Query(None, description="Filter schools by postcode"),
    q: Optional[str] = Query(None, description="Filter schools by name"),
    is_active: Optional[bool] = Query(
        None, description="Return active or inactive schools. Default is all."
    ),
    has_active_subscription: Optional[bool] = Query(
        None, description="Return schools with active subscription. Default is all."
    ),
    connected_collection: Optional[bool] = Query(
        None,
        description="Return schools that have connected their collection. Default is all.",
    ),
    official_identifier: Optional[str] = Query(
        None,
        description="Official identifier for the school - Country specific and usually government issued",
    ),
    sponsored: Optional[bool] = Query(
        None,
        description="Admins only: schools that do or don't have an accepted sponsor.",
    ),
    pagination: PaginatedQueryParams = Depends(),
    principals: List = Depends(get_active_principals),
):
    """
    List of schools showing only publicly available information.
    Available to any valid user, primarily for selection upon signup.

    Provide any of country code, state/region, postcode, and/or school name query to further filter the schools.

    Admins can also optionally filter by:
    - active/inactive schools using the `is_active`
    - collection uploaded using `connected_collection`
    """
    has_details_permission = has_permission(
        principals, "details", bulk_school_access_control_list
    )
    has_collection_permission = has_permission(
        principals, "read-collection", bulk_school_access_control_list
    )
    # Library and LMS integrations also hold "details"; who sponsors a school
    # is for Huey Books staff only.
    is_staff = "role:admin" in principals

    schools = await school_repository.get_all_with_optional_filters(
        session,
        country_code=country_code,
        state=state,
        postcode=postcode,
        query_string=q,
        is_active=is_active if has_details_permission else None,
        is_collection_connected=(
            connected_collection if has_details_permission else None
        ),
        has_active_subscription=(
            has_active_subscription if has_details_permission else None
        ),
        official_identifier=official_identifier,
        sponsored=sponsored if is_staff else None,
        skip=pagination.skip,
        limit=pagination.limit,
    )

    logger.debug(f"Returning {len(schools)} schools")

    results = [SchoolSelectorOption.model_validate(school) for school in schools]
    if is_staff and results:
        sponsors = await school_sponsorship_repository.accepted_sponsor_names(
            session, [school.wriveted_identifier for school in results]
        )
        for school in results:
            school.sponsor_name = sponsors.get(school.wriveted_identifier)
    if not has_details_permission:
        for school in results:
            school.state = None
            school.subscription = None
            school.admins = [SchoolAdministratorPresence()] if school.admins else []
            school.info.terms_acceptance = None
            school.info.experiments = None

    if not has_collection_permission:
        for school in results:
            school.collection = None

    return results


@router.get("/school/{wriveted_identifier}", response_model=SchoolDetail)
async def get_school(
    school: School = Permission("read", get_school_from_wriveted_id),
):
    """
    Detail on a particular school

    🔒 Requires "read" permission on the school.
    """
    return school


@public_router.get("/schools/billing-config")
def get_school_billing_config():
    """Public billing configuration for the frontend.

    ``invoice_first_country_codes`` are the ISO-3 country codes where an
    automated net-terms invoice is the preferred payment path (e.g. India), so
    the frontend can order the pay-by-card vs pay-by-invoice buttons.
    """
    settings = get_settings()
    return {
        "invoice_first_country_codes": sorted(settings.INVOICE_FIRST_COUNTRY_CODES),
    }


@public_router.get(
    "/school/{wriveted_identifier}/exists",
    dependencies=[Depends(get_school_from_wriveted_id)],
)
async def school_exists():
    """
    Whether a school exists. Used for the publicly-accessible Bookbot chat links.
    """
    # dependency will automatically 404 if school doesn't exist
    return True


@public_router.get("/school/{wriveted_identifier}/bot")
async def get_school_bookbot_type(
    school: School = Depends(get_school_from_wriveted_id),
):
    """
    Returns the Huey-relevant information for a school, i.e. whether they've opted for Huey's Collection,
    or their own, and which "experiments" the school has activated, if any.
    Used for the publicly-accessible Bookbot chat links.
    """
    result = {
        "name": school.name,
        "type": school.bookbot_type,
        "experiments": (school.info or {}).get("experiments", {}),
        "supporter": school.subscription is not None and school.subscription.is_active,
    }

    if school.collection:
        result["collection_updated_at"] = school.collection.updated_at.isoformat()
        result["collection_book_count"] = school.collection.book_count
    else:
        result["collection_updated_at"] = None
        result["collection_book_count"] = 0

    return result


@router.get("/school/{wriveted_identifier}/bookbot", response_model=SchoolBookbotInfo)
async def get_school_bookbot_info(
    school: School = Permission("read", get_school_from_wriveted_id),
):
    """
    Retrieve bookbot related info on a particular school.
    """
    return school


@router.patch("/school/{wriveted_identifier}/admin")
async def bind_school(
    school: School = Permission("bind", get_school_from_wriveted_id),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """
    Binds the current user to a school as its administrator.
    Will fail if target school already has an admin.
    """
    if not isinstance(user, SchoolAdmin):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "User not a school administrator."
        )

    if school.admin is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "School already bound to an admin user."
        )

    school.admin_id = user.id
    user.school_id = school.id
    session.commit()

    return school.admin_id


class SchoolContributionCheckoutResponse(BaseModel):
    checkout_url: str


@router.post(
    "/school/{wriveted_identifier}/checkout", response_model=SchoolBillingStartResult
)
async def create_school_checkout(
    session: DBSessionDep,
    price_id: str | None = Query(
        default=None,
        description="Deprecated; the school's configured country offer is used.",
    ),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    school: School = Permission("billing", aget_school_from_wriveted_id),
    account: Union[User, ServiceAccount] = Depends(
        get_current_active_user_or_service_account
    ),
):
    """Start a Stripe Checkout for the school's subscription.

    Returns a Stripe-hosted checkout URL. The school admin can pay it or forward
    it to a sponsor (parent, library) — the subscription attaches to the school
    regardless of who pays. The school is activated when payment completes, via
    the Stripe webhook.
    """
    try:
        configured_price_id = select_school_price_id(school)
    except ValueError as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error)) from error
    if price_id is not None and price_id != configured_price_id:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "The requested price is no longer available for this school. Refresh billing status and try again.",
        )
    try:
        result = await create_school_checkout_session(
            school,
            session=session,
            client_idempotency_key=idempotency_key,
        )
    except SchoolBillingConflictError:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This school already has a paid or in-progress billing obligation.",
        ) from None
    except SchoolBillingError as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e))
    return result


@router.get(
    "/school/{wriveted_identifier}/billing-status",
    response_model=SchoolBillingStatus,
)
async def get_school_billing_status(
    session: DBSessionDep,
    school: School = Permission("billing", aget_school_from_wriveted_id),
):
    return await resolve_school_billing_status(session, school)


class SchoolBillingPortalResponse(BaseModel):
    portal_url: str


@router.post(
    "/school/{wriveted_identifier}/billing-portal",
    response_model=SchoolBillingPortalResponse,
)
async def create_school_billing_portal(
    session: DBSessionDep,
    school: School = Permission("billing", aget_school_from_wriveted_id),
    account: Union[User, ServiceAccount] = Depends(
        get_current_active_user_or_service_account
    ),
):
    """Return a Stripe Billing Portal URL for the school's real subscription.

    Lets an admin update the card, download invoices, or cancel. 404 if the
    school has no active Stripe subscription (a comped/invite grant is not one).
    """
    try:
        portal_url = await create_school_billing_portal_session(session, school)
    except SchoolBillingError as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e))
    if portal_url is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "No active Stripe subscription for this school.",
        )
    return SchoolBillingPortalResponse(portal_url=portal_url)


class SchoolInvoiceSubscriptionIn(BaseModel):
    billing_email: EmailStr
    billing_name: Optional[str] = Field(default=None, max_length=200)
    po_number: Optional[str] = Field(default=None, max_length=100)


@router.post(
    "/school/{wriveted_identifier}/invoice-subscription",
    response_model=SchoolBillingStartResult,
)
async def create_school_invoice_subscription_endpoint(
    body: SchoolInvoiceSubscriptionIn,
    session: DBSessionDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    school: School = Permission("billing", aget_school_from_wriveted_id),
    account: Union[User, ServiceAccount] = Depends(
        get_current_active_user_or_service_account
    ),
):
    """Create a fully-automated net-terms invoice subscription for the school.

    Stripe finalises, emails, reminds, collects, and renews the invoice with no
    manual staff steps. The school gets immediate net-terms access; paying the
    invoice makes the Stripe subscription its access source, and a never-paid
    invoice lapses the school when the grant expires.
    """
    try:
        result = await create_school_invoice_subscription(
            session,
            school,
            billing_email=body.billing_email,
            billing_name=body.billing_name,
            po_number=body.po_number,
            client_idempotency_key=idempotency_key,
        )
    except SchoolBillingConflictError:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This school already has a paid or in-progress billing obligation.",
        ) from None
    except SchoolNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "School not found.") from None
    except SchoolBillingError as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e))
    return result


@router.post(
    "/school/{wriveted_identifier}/contribute",
    response_model=SchoolContributionCheckoutResponse,
)
async def create_school_contribution(
    price_id: Optional[str] = Query(
        None,
        description="One of the configured contribution price ids; defaults to the first.",
    ),
    school: School = Depends(aget_school_from_wriveted_id),
    account: Union[User, ServiceAccount] = Depends(
        get_current_active_user_or_service_account
    ),
):
    """Start a one-off Stripe Checkout to contribute toward a school.

    Payer-agnostic: any authenticated active user (or service account) may
    contribute — a parent, public supporter, or library — not just the school
    admin, so the returned URL can be shared. The contribution is scoped to the
    school; when payment completes the Stripe webhook either credits the school's
    existing subscription or, if the school has none, activates it as a paid
    grant.
    """
    try:
        checkout_url = await create_school_contribution_checkout_session(
            school, price_id=price_id
        )
    except SchoolBillingError as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e))
    return SchoolContributionCheckoutResponse(checkout_url=checkout_url)


class SchoolStaffAddIn(BaseModel):
    name: str = Field(max_length=200)
    email: EmailStr
    as_admin: bool = False


class SchoolStaffMember(BaseModel):
    id: UUID
    name: Optional[str] = None
    email: Optional[str] = None
    type: str


def _staff_member(user: User) -> SchoolStaffMember:
    return SchoolStaffMember(
        id=user.id, name=user.name, email=user.email, type=user.type.value
    )


@router.get(
    "/school/{wriveted_identifier}/staff", response_model=List[SchoolStaffMember]
)
def list_school_staff(
    school: School = Permission("read", get_school_from_wriveted_id),
    session: Session = Depends(get_session),
):
    """List the educators and admins attached to a school."""
    educators = session.query(Educator).filter(Educator.school_id == school.id).all()
    return [_staff_member(e) for e in educators]


@router.post(
    "/school/{wriveted_identifier}/staff",
    response_model=SchoolStaffMember,
    status_code=status.HTTP_201_CREATED,
)
def add_school_staff(
    data: SchoolStaffAddIn,
    school: School = Permission("update", get_school_from_wriveted_id),
    account: Union[User, ServiceAccount] = Depends(
        get_current_active_user_or_service_account
    ),
    session: Session = Depends(get_session),
):
    """Add a teacher (or admin) to a school and email them an invite.

    The colleague is created as an educator bound to the school and is linked to
    their account by email on first sign-in. An email that already has an
    account is rejected — ask them to sign in instead.
    """
    if crud.user.get_by_account_email(session, data.email) is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "A user with that email already exists; ask them to sign in.",
        )

    if data.as_admin:
        member: Educator = SchoolAdmin(
            name=data.name,
            email=data.email,
            school_id=school.id,
            is_active=True,
            school_admin_info={},
        )
    else:
        member = Educator(
            name=data.name, email=data.email, school_id=school.id, is_active=True
        )
    session.add(member)
    # get_session does not commit on teardown; persist the new educator.
    session.commit()

    settings = get_settings()
    try:
        send_email_reliable_sync(
            db=session,
            email_data={
                "from_email": settings.BROADCAST_FROM_EMAIL,
                "from_name": "Huey Books",
                "to_emails": [data.email],
                "subject": f"You've been added to {school.name} on Huey Books",
                "html_content": render_school_staff_invite_html(
                    school.name, data.name, settings.SCHOOL_ADMIN_URL
                ),
            },
            email_type=EmailType.ONBOARDING,
        )
        session.commit()
        trigger_email_delivery()
    except Exception as e:
        logger.warning("Failed to queue staff invite email", error=str(e))

    logger.info(
        "Added school staff",
        school=school.name,
        email=data.email,
        as_admin=data.as_admin,
    )
    return _staff_member(member)


@router.patch("/school/{wriveted_identifier}", response_model=SchoolDetail)
async def update_school(
    session: DBSessionDep,
    patch: SchoolPatchOptions,
    school: School = Permission("update", aget_school_from_wriveted_id),
    account: Union[User, ServiceAccount] = Depends(
        get_current_active_user_or_service_account
    ),
):
    """
    Update a school.

    Only available to users with the "update" permission for the
    selected school; i.e. superusers, and school administrators.
    """
    patch_info = patch.info
    if patch.status is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "School status is managed by billing and complimentary access. Use the staff comp action to grant access.",
        )
    original_info = copy.deepcopy(school.info or {})
    merged_info = None
    patch_data = patch.model_copy(deep=True)

    if patch_info is not None:
        if isinstance(patch_info, dict):
            merged_info = copy.deepcopy(original_info)
            deep_merge_dicts(merged_info, patch_info)
        else:
            merged_info = patch_info
        patch_data.info = merged_info

    terms_changed = False
    terms_payload = None
    if merged_info is not None:
        terms_payload = _get_huey_terms_acceptance(merged_info)
        terms_changed = terms_payload != _get_huey_terms_acceptance(original_info)

    terms_only = _is_terms_only_patch(patch_data, patch_info)

    if patch_data.status:
        if patch_data.status != school.state:
            await event_repository.acreate(
                session=session,
                title=f"School account made {patch_data.status.upper()}",
                description=(
                    f"School '{school.name}' status updated to "
                    f"{patch_data.status.upper()}"
                ),
                school=school,
                account=account,
            )
        school.state = patch_data.status

    if terms_changed and terms_payload:
        accepted_by_user_id = terms_payload.get("accepted_by_user_id")
        if accepted_by_user_id is None and isinstance(account, User):
            accepted_by_user_id = str(account.id)
        await event_repository.acreate(
            session=session,
            title="Huey Books terms accepted",
            description=(
                f"School '{school.name}' accepted Huey Books terms "
                f"v{terms_payload.get('version')}"
            ),
            info={
                "terms_version": terms_payload.get("version"),
                "accepted_at": terms_payload.get("accepted_at"),
                "accepted_by_user_id": accepted_by_user_id,
            },
            school=school,
            account=account,
            commit=False,
        )

    if not terms_only:
        await event_repository.acreate(
            session=session,
            title="School Updated",
            description=f"School '{school.name}' in {school.country.name} updated.",
            school=school,
            account=account,
            commit=False,
        )
    updated_orm_object = await school_repository.aupdate(
        db=session, db_obj=school, obj_in=patch_data
    )

    return updated_orm_object


@router.post(
    "/schools",
    dependencies=[
        Permission("batch", bulk_school_access_control_list),
    ],
)
async def bulk_add_schools(
    schools: List[SchoolCreateIn],
    account: Union[User, ServiceAccount] = Depends(
        get_current_active_user_or_service_account
    ),
    session: Session = Depends(get_session),
):
    """Bulk API to add schools"""

    new_schools = [
        school_repository.create(db=session, obj_in=school_data, commit=False)
        for school_data in schools
    ]

    for school in new_schools:
        school.info["experiments"] = get_experiments(school=school)

    event_repository.create(
        session=session,
        title="Bulk created schools",
        description=f"Added {len(new_schools)} schools to database.",
        info={"identifiers": [s.wriveted_identifier for s in new_schools]},
        account=account,
        commit=False,
    )
    try:
        session.commit()
        return {"msg": f"Added {len(new_schools)} new schools"}
    except IntegrityError:
        logger.warning("there was an issue importing bulk school data")
        raise HTTPException(500, "Error bulk importing schools")


@router.post(
    "/admin/schools/{wriveted_identifier}/comp",
    response_model=CompGrantResponse,
)
async def grant_school_comp(
    wriveted_identifier: UUID,
    payload: CompGrantRequest,
    session: DBSessionDep,
    account=Depends(get_current_active_superuser),
):
    """Grant or renew staff-authorised complimentary school access."""
    try:
        result = await grant_staff_comp(
            session,
            wriveted_identifier,
            days=payload.days,
            account=account,
            idempotency_key=payload.idempotency_key,
            reason=payload.reason,
            campaign_id=payload.campaign_id,
        )
    except SchoolNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "School not found.") from None
    except ActivePaidSubscriptionError:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This school already has an active paid subscription.",
        ) from None

    logger.info(
        "Staff comp granted",
        school_id=str(wriveted_identifier),
        days=payload.days,
        outcome=result.outcome,
        access_until=str(result.access_until),
        idempotent_replay=result.idempotent_replay,
    )
    return CompGrantResponse(
        outcome=result.outcome,
        state=result.state,
        access_until=result.access_until,
        idempotent_replay=result.idempotent_replay,
    )


@router.post(
    "/school",
    dependencies=[
        Permission("create", bulk_school_access_control_list),
    ],
    response_model=SchoolDetail,
)
def add_school(
    school: SchoolCreateIn,
    account: Union[User, ServiceAccount] = Depends(
        get_current_active_user_or_service_account
    ),
    session: Session = Depends(get_session),
):
    try:
        school_orm = school_repository.create(db=session, obj_in=school, commit=False)
        school_orm.info["experiments"] = get_experiments(school=school_orm)
        session.commit()
        event_repository.create(
            session=session,
            title="New school created",
            description=f"{account.name} created school '{school.name}'",
            school=school_orm,
            account=account,
        )
        return school_orm
    except IntegrityError as e:
        logger.warning("Database integrity error while adding school", exc_info=e)
        raise HTTPException(
            status_code=422,
            detail="Couldn't add school to database. It might already exist? Check the country code.",
        )


@router.delete("/school/{wriveted_identifier}")
def delete_school(
    school: School = Permission("delete", get_school_from_wriveted_id),
    account=Depends(get_current_active_user_or_service_account),
    session: Session = Depends(get_session),
):
    logger.info("Deleting a school", account=account, school=school)
    event_repository.create(
        session=session,
        title="School Deleted",
        description=f"School {school.name} in {school.country.name} deleted.",
        account=account,
        commit=False,
    )
    school_repository.remove(db=session, obj_in=school)
    return {"msg": "School deleted"}
