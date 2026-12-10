from unittest.mock import patch
from uuid import uuid4

import pytest


async def test_image_upload_requires_staff(
    async_client, test_schooladmin_account_headers
):
    with patch("app.api.cms.upload_cms_image") as upload:
        response = await async_client.post(
            "/v1/cms/images", json={"data_url": "invalid"}
        )
        assert response.status_code == 401
        response = await async_client.post(
            "/v1/cms/images",
            headers=test_schooladmin_account_headers,
            json={"data_url": "invalid"},
        )
        assert response.status_code == 403
        upload.assert_not_called()


async def test_staff_can_upload_image(async_client, test_wrivetedadmin_account_headers):
    with patch(
        "app.api.cms.upload_cms_image", return_value="https://example.com/image.webp"
    ) as upload:
        response = await async_client.post(
            "/v1/cms/images",
            headers=test_wrivetedadmin_account_headers,
            json={"data_url": "image data"},
        )
        assert response.status_code == 201
        assert response.json() == {"url": "https://example.com/image.webp"}
        upload.assert_called_once_with("image data")


async def test_invalid_image_is_validation_error(
    async_client, test_wrivetedadmin_account_headers
):
    response = await async_client.post(
        "/v1/cms/images",
        headers=test_wrivetedadmin_account_headers,
        json={"data_url": "invalid"},
    )
    assert response.status_code == 422


async def test_view_as_cannot_upload(async_client, test_wrivetedadmin_account_headers):
    with patch("app.api.cms.upload_cms_image") as upload:
        response = await async_client.post(
            "/v1/cms/images",
            headers={**test_wrivetedadmin_account_headers, "X-View-As": "invalid"},
            json={"data_url": "image data"},
        )
        assert response.status_code == 403
        upload.assert_not_called()


@pytest.mark.parametrize("content_type", ["joke", "fact", "question"])
async def test_native_drafts_round_trip(
    async_client, test_wrivetedadmin_account_headers, content_type
):
    for index in range(2):
        content = {"text": f"QA {content_type} {uuid4()}"}
        if content_type != "fact":
            content = {
                "question_text": f"QA {content_type} {uuid4()}",
                "min_age": 0,
                "max_age": 99,
                "answers": [
                    {
                        "text": "Garden",
                        "value": "garden",
                        "punchline": "A garden!",
                        "hue_map": {},
                    },
                    {
                        "text": "Room",
                        "value": "room",
                        "punchline": "A room!",
                        "hue_map": {},
                    },
                ],
            }
        response = await async_client.post(
            "/v1/cms/content",
            headers=test_wrivetedadmin_account_headers,
            json={
                "type": content_type,
                "content": content,
                "status": "draft",
                "is_active": False,
            },
        )
        assert response.status_code == 201, response.text
        saved = response.json()
        response = await async_client.get(
            f"/v1/cms/content/{saved['id']}", headers=test_wrivetedadmin_account_headers
        )
        assert response.status_code == 200
        assert response.json()["status"] == "draft"
        assert response.json()["content"] == content
