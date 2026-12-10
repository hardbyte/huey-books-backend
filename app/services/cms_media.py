import base64
import binascii
from io import BytesIO
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import get_settings
from app.services.gcp_storage import get_gcp_bucket

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 8_000_000


def prepare_cms_image(data_url: str) -> bytes:
    try:
        header, encoded = data_url.split(",", 1)
        if header not in {
            "data:image/png;base64",
            "data:image/jpeg;base64",
            "data:image/webp;base64",
        }:
            raise ValueError("Choose a PNG, JPEG or WebP image.")
        source = base64.b64decode(encoded, validate=True)
        if len(source) > MAX_IMAGE_BYTES:
            raise ValueError("Images must be at most 5 MB.")
        with Image.open(BytesIO(source)) as image:
            if image.format not in {"PNG", "JPEG", "WEBP"}:
                raise ValueError("Choose a PNG, JPEG or WebP image.")
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError("Images must be at most 8 megapixels.")
            if getattr(image, "is_animated", False):
                raise ValueError(
                    "Upload a still image; animated images are not supported."
                )
            image.load()
            output = BytesIO()
            ImageOps.exif_transpose(image).convert("RGBA").save(
                output, format="WEBP", quality=85
            )
            return output.getvalue()
    except (
        binascii.Error,
        UnidentifiedImageError,
        OSError,
        Image.DecompressionBombError,
    ) as error:
        raise ValueError(
            "This image could not be read. Choose a valid PNG, JPEG or WebP file."
        ) from error


def upload_cms_image(data_url: str) -> str:
    image = prepare_cms_image(data_url)
    bucket = get_gcp_bucket(get_settings().GCP_HUEY_MEDIA_BUCKET)
    blob = bucket.blob(f"cms/{uuid4()}.webp")
    blob.cache_control = "public, max-age=31536000, immutable"
    blob.upload_from_string(
        image, content_type="image/webp", if_generation_match=0, timeout=30
    )
    return blob.public_url
