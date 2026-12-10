import base64
from io import BytesIO
from unittest.mock import Mock, patch

import pytest
from PIL import Image

from app.services.cms_media import prepare_cms_image, upload_cms_image


def image_data(format="PNG"):
    buffer = BytesIO()
    Image.new("RGB", (16, 16), "red").save(buffer, format=format)
    return (
        f"data:image/{format.lower()};base64,"
        + base64.b64encode(buffer.getvalue()).decode()
    )


@pytest.mark.parametrize("format", ["PNG", "JPEG", "WEBP"])
def test_images_are_reencoded(format):
    result = Image.open(BytesIO(prepare_cms_image(image_data(format))))
    assert result.format == "WEBP"
    assert result.size == (16, 16)


@pytest.mark.parametrize(
    "data",
    [
        "",
        "data:image/svg+xml;base64,AAAA",
        "data:image/png;base64,!!",
        "data:image/png;base64," + base64.b64encode(b"not an image").decode(),
    ],
)
def test_rejects_invalid_image(data):
    with pytest.raises(ValueError):
        prepare_cms_image(data)


def test_rejects_oversize_pixels():
    with patch("app.services.cms_media.MAX_IMAGE_PIXELS", 100):
        with pytest.raises(ValueError, match="megapixels"):
            prepare_cms_image(image_data())


def test_rejects_oversize_bytes():
    with patch("app.services.cms_media.MAX_IMAGE_BYTES", 1):
        with pytest.raises(ValueError, match="5 MB"):
            prepare_cms_image(image_data())


def test_upload_uses_unique_immutable_path():
    bucket = Mock()
    bucket.blob.return_value.public_url = "https://example.com/image.webp"
    with patch("app.services.cms_media.get_gcp_bucket", return_value=bucket):
        assert upload_cms_image(image_data()) == "https://example.com/image.webp"
    assert bucket.blob.call_args.args[0].startswith("cms/")
    assert bucket.blob.return_value.upload_from_string.call_args.kwargs == {
        "content_type": "image/webp",
        "if_generation_match": 0,
        "timeout": 30,
    }
