from uuid import uuid4

import pytest

from app.config import Settings
from app.services import broadcast, cheers, school_campaign


@pytest.fixture
def default_api_url(monkeypatch):
    default = Settings.model_fields["WRIVETED_API_BASE_URL"].default
    for module_settings in (broadcast.settings, school_campaign.get_settings()):
        monkeypatch.setattr(module_settings, "WRIVETED_API_BASE_URL", default)


def test_email_links_use_the_huey_books_host(default_api_url):
    user_id = uuid4()
    host = "https://api.hueybooks.com/v1/"
    response = school_campaign.CampaignResponse(
        "test-campaign", user_id, "interest", "yes"
    )

    assert broadcast.unsubscribe_url(user_id).startswith(host)
    assert f"<{host}" in broadcast.unsubscribe_headers(user_id)["List-Unsubscribe"]
    assert school_campaign.response_url(response).startswith(host)
    assert f"<{host}" in cheers.email_preference_headers("token")["List-Unsubscribe"]
