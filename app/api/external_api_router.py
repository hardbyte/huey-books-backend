from fastapi import APIRouter

from app.api.analytics import router as analytics_router
from app.api.auth import router as auth_router
from app.api.authors import router as author_router
from app.api.billing_accounts import router as billing_accounts_router
from app.api.booklists import public_router as booklist_router_public
from app.api.booklists import router as booklist_router
from app.api.broadcast import public_router as broadcast_router_public
from app.api.broadcast import router as broadcast_router
from app.api.browser_observations import router as browser_observation_router
from app.api.campaigns import router as campaign_router
from app.api.chat import router as chat_router
from app.api.chatbot_integrations import router as chatbot_integrations_router
from app.api.cheers import router as cheers_router
from app.api.classes import router as class_group_router
from app.api.cms import router as cms_content_router
from app.api.cms import user_router as cms_user_router
from app.api.collections import router as collections_router
from app.api.commerce import router as commerce_router
from app.api.dashboards import router as dashboard_router
from app.api.editions import router as edition_router
from app.api.events import router as events_router
from app.api.family import router as family_router
from app.api.hydration import router as hydration_router
from app.api.illustrators import router as illustrator_router
from app.api.invitations import router as invitations_router
from app.api.kpis import router as kpis_router
from app.api.labelset import router as labelset_router
from app.api.library_booklists import router as library_booklists_router
from app.api.library_reading import router as library_reading_router
from app.api.oauth import authorize_router as oauth_authorize_router
from app.api.oauth import token_router as oauth_token_router
from app.api.onboarding import router as onboarding_router
from app.api.organisations import router as organisations_router
from app.api.people import router as people_router
from app.api.recommendations import router as recommendations_router
from app.api.reviews import router as reviews_router
from app.api.school_insights import router as school_insights_router
from app.api.schools import public_router as school_router_public
from app.api.schools import router as school_router
from app.api.search import router as search_router
from app.api.service_accounts import router as service_account_router
from app.api.users import router as user_router
from app.api.version import router as version_router
from app.api.view_as import router as view_as_router
from app.api.works import router as work_router


def include_api_routes(target: APIRouter, prefix: str) -> None:
    """Include routers directly: each include_router level rebuilds every route."""
    target.include_router(browser_observation_router, prefix=prefix)
    target.include_router(analytics_router, prefix=f"{prefix}/cms", tags=["analytics"])
    target.include_router(auth_router, prefix=prefix)
    target.include_router(view_as_router, prefix=prefix)
    target.include_router(user_router, prefix=prefix)
    target.include_router(author_router, prefix=prefix)
    target.include_router(booklist_router, prefix=prefix)
    target.include_router(booklist_router_public, prefix=prefix)
    target.include_router(campaign_router, prefix=prefix)
    target.include_router(chat_router, prefix=f"{prefix}/chat")
    target.include_router(chatbot_integrations_router, prefix=prefix)
    target.include_router(class_group_router, prefix=prefix)
    target.include_router(
        cms_user_router, prefix=f"{prefix}/cms"
    )  # User-accessible CMS endpoints first
    target.include_router(
        cms_content_router, prefix=f"{prefix}/cms"
    )  # Admin-only CMS endpoints
    target.include_router(collections_router, prefix=prefix)
    target.include_router(commerce_router, prefix=prefix)
    target.include_router(oauth_token_router, prefix=prefix)
    target.include_router(oauth_authorize_router, prefix=prefix)
    target.include_router(dashboard_router, prefix=prefix)
    target.include_router(broadcast_router, prefix=prefix)
    target.include_router(broadcast_router_public, prefix=prefix)
    target.include_router(edition_router, prefix=prefix)
    target.include_router(events_router, prefix=prefix)
    target.include_router(billing_accounts_router, prefix=prefix)
    target.include_router(hydration_router, prefix=prefix)
    target.include_router(illustrator_router, prefix=prefix)
    target.include_router(kpis_router, prefix=prefix)
    target.include_router(library_reading_router, prefix=prefix)
    target.include_router(library_booklists_router, prefix=prefix)
    target.include_router(school_insights_router, prefix=prefix)
    target.include_router(labelset_router, prefix=prefix)
    target.include_router(invitations_router, prefix=prefix)
    target.include_router(onboarding_router, prefix=prefix)
    target.include_router(organisations_router, prefix=prefix)
    target.include_router(people_router, prefix=prefix)
    target.include_router(school_router, prefix=prefix)
    target.include_router(school_router_public, prefix=prefix)
    target.include_router(service_account_router, prefix=prefix)
    target.include_router(cheers_router, prefix=prefix)
    target.include_router(family_router, prefix=prefix)
    target.include_router(version_router, prefix=prefix)
    target.include_router(work_router, prefix=prefix)
    target.include_router(recommendations_router, prefix=prefix)
    target.include_router(reviews_router, prefix=prefix)
    target.include_router(search_router, prefix=prefix)
