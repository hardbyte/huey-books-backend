import enum
import json
from functools import lru_cache
from typing import Annotated, List, Literal, Optional, Union

from pydantic import (
    AnyHttpUrl,
    DirectoryPath,
    Field,
    HttpUrl,
    SecretStr,
    field_validator,
)
from pydantic_core.core_schema import FieldValidationInfo
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy import URL
from sqlalchemy.engine import make_url
from structlog import get_logger

logger = get_logger()


def sync_database_url(value: str) -> URL:
    """Parse a database URL, choosing psycopg2 when no driver is named.

    SQLAlchemy reads a bare `postgresql://` as psycopg 3, which is not
    installed; tracing and error redaction are built around psycopg2.
    """
    url = make_url(value)
    if url.drivername == "postgresql":
        return url.set(drivername="postgresql+psycopg2")
    return url


class Settings(BaseSettings):
    API_V1_STR: str = "/v1"
    MULTIPLE_COLLECTIONS_ENABLED: bool = False

    FIREBASE_PROJECT_ID: str = "wriveted-api"

    # # TODO these should be optional, we could support deployment on AWS (e.g. RDS + Fargate)
    # # GCP specific configuration
    GCP_PROJECT_ID: str = "wriveted-api"
    GCP_CLOUD_SQL_INSTANCE_ID: str = "wriveted"
    GCP_LOCATION: str = "australia-southeast1"

    GCP_IMAGE_BUCKET: str = "wriveted-cover-images"
    GCP_HUEY_MEDIA_BUCKET: str = "wriveted-huey-media"
    GCP_BOOK_DATA_BUCKET: str = "wriveted-book-data"

    GOOGLE_API_KEY: str = ""
    GOOGLE_CSE_ID: str = ""

    GCP_CLOUD_TASKS_NAME: Optional[str] = None  # 'background-tasks'
    GCP_CLOUD_TASKS_SERVICE_ACCOUNT: str = (
        "background-tasks@wriveted-api.iam.gserviceaccount.com"
    )
    WRIVETED_INTERNAL_API: Optional[AnyHttpUrl] = None

    POSTGRESQL_DATABASE_SOCKET_PATH: Optional[DirectoryPath] = None  # e.g. /cloudsql

    POSTGRESQL_SERVER: str = "/"
    POSTGRESQL_DATABASE: str = "postgres"
    POSTGRESQL_USER: str = "postgres"
    POSTGRESQL_PASSWORD: str
    POSTGRESQL_PORT: int = 5432

    DATABASE_POOL_SIZE: int = 10
    DATABASE_MAX_OVERFLOW: int = 10

    # Email delivery. EMAIL_PROVIDER selects the backend ("resend" or
    # "sendgrid"); keys are optional so the app boots without the unused one.
    EMAIL_PROVIDER: Literal["sendgrid", "resend"] = "sendgrid"
    SENDGRID_API_KEY: str = ""
    RESEND_API_KEY: str = ""

    SHOPIFY_HMAC_SECRET: str

    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-5-mini"
    OPENAI_TIMEOUT: float = 60.0

    # "openai" or "gemini"
    LABELLING_PROVIDER: str = "openai"
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3-flash-preview"

    LABEL_AFTER_HYDRATION: bool = True

    GPT_SERVICE_ACCOUNT_ID: str = "2c092595-76e8-4ba9-9340-37b7237d6b59"

    SLACK_BOT_TOKEN: str = ""
    SLACK_NOTIFICATIONS_ENABLED: bool = True
    BROWSER_OBSERVATIONS_ENABLED: bool = True

    HUEY_BOOKS_APP_URL: str = "https://hueybooks.com"

    # Where a school admin manages their school (used for links in emails).
    # Currently the admin UI; set per deployment (target: admin.hueybooks.com).
    SCHOOL_ADMIN_URL: str = "https://api.wriveted.com"

    # Public base URL of this API, used to build absolute links in emails
    # (e.g. the broadcast unsubscribe link). Emails already sent link to
    # api.wriveted.com, so that host has to keep serving this API.
    WRIVETED_API_BASE_URL: str = "https://api.hueybooks.com"

    # Sender + reply-to for staff broadcasts. Replies go to BROADCAST_REPLY_TO
    # (point it at a monitored inbox).
    BROADCAST_FROM_EMAIL: str = "hello@hueybooks.com"
    BROADCAST_REPLY_TO: str = "hello@hueybooks.com"
    BROADCAST_MAX_RECIPIENTS: int = 10_000

    NIELSEN_API_URL: str = (
        "https://ws.nielsenbookdataonline.com/BDOLRest/RESTwebServices/BDOLrequest"
    )
    NIELSEN_CLIENT_ID: str = "WrivetedWebServices"
    NIELSEN_PASSWORD: str = ""
    NIELSEN_ENABLE_CACHE: bool = False
    NIELSEN_CACHE_RESULTS: bool = True

    SQLALCHEMY_DRIVERNAME: str = "postgresql+psycopg2"
    SQLALCHEMY_DATABASE_URI: URL | None = None

    @field_validator("SQLALCHEMY_DATABASE_URI", mode="before")
    @classmethod
    def assemble_sqlalchemy_connection(
        cls, v: Optional[str], info: FieldValidationInfo
    ) -> URL:
        if isinstance(v, str):
            # If a string is provided (e.g. via environment variable) we just use that
            return sync_database_url(v)

        values = info.data
        # Otherwise, assemble a sqlalchemy connection string from the other provided values.
        db_host = values.get("POSTGRESQL_SERVER")
        db_user = values.get("POSTGRESQL_USER")
        db_password = values.get("POSTGRESQL_PASSWORD")
        db_name = values.get("POSTGRESQL_DATABASE")
        db_port = values.get("POSTGRESQL_PORT")

        logger.debug(f"Database host {db_host}. DB name {db_name}")

        query = None
        # Connect to Cloud SQL using unix socket instead of TCP socket
        # https://cloud.google.com/sql/docs/postgres/connect-run?authuser=1#connecting_to
        socket_path = values.get("POSTGRESQL_DATABASE_SOCKET_PATH")

        if socket_path is not None:
            project = values.get("GCP_PROJECT_ID")
            location = values.get("GCP_LOCATION")
            cloud_sql_instance_id = values.get("GCP_CLOUD_SQL_INSTANCE_ID")
            cloud_sql_instance_connection = (
                f"{project}:{location}:{cloud_sql_instance_id}"
            )
            query = {"host": f"{socket_path}/{cloud_sql_instance_connection}"}
            db_host = None
            db_port = None

        # Assemble it all together:
        url_object = URL.create(
            values.get("SQLALCHEMY_DRIVERNAME"),
            username=db_user,
            password=db_password,
            host=db_host,
            port=db_port,
            database=db_name,
            query=query,
        )
        logger.debug(f"sqlalchemy connection URL {url_object}")
        return url_object

    SQLALCHEMY_ASYNC_URI: URL | None = None

    @field_validator("SQLALCHEMY_ASYNC_URI", mode="before")
    @classmethod
    def assemble_async_sqlalchemy_connection(
        cls, v: Optional[str], info: FieldValidationInfo
    ) -> URL:
        if isinstance(v, str):
            # If a string is provided (e.g. via environment variable) we just use that
            return make_url(v)

        values = info.data
        # Otherwise, assemble a sqlalchemy connection string from the other provided values.
        db_host = values.get("POSTGRESQL_SERVER")
        db_user = values.get("POSTGRESQL_USER")
        db_password = values.get("POSTGRESQL_PASSWORD")
        db_name = values.get("POSTGRESQL_DATABASE")
        db_port = values.get("POSTGRESQL_PORT")

        logger.debug(f"Database host {db_host}. DB name {db_name}")

        query = None
        # Connect to Cloud SQL using unix socket instead of TCP socket
        # https://cloud.google.com/sql/docs/postgres/connect-run?authuser=1#connecting_to
        socket_path = values.get("POSTGRESQL_DATABASE_SOCKET_PATH")

        if socket_path is not None:
            project = values.get("GCP_PROJECT_ID")
            location = values.get("GCP_LOCATION")
            cloud_sql_instance_id = values.get("GCP_CLOUD_SQL_INSTANCE_ID")
            cloud_sql_instance_connection = (
                f"{project}:{location}:{cloud_sql_instance_id}"
            )
            query = {"host": f"{socket_path}/{cloud_sql_instance_connection}"}
            db_host = None
            db_port = None

        # Assemble it all together:
        url_object = URL.create(
            "postgresql+asyncpg",
            username=db_user,
            password=db_password,
            host=db_host,
            port=db_port,
            database=db_name,
            query=query,
        )
        logger.debug(f"sqlalchemy async connection URL {url_object}")
        return url_object

    # BACKEND_CORS_ORIGINS is a JSON-formatted list of allowed request origins
    # e.g: '["http://localhost", "http://localhost:4200", "http://localhost:3000", \
    # "http://localhost:8080", "http://actual.domain.com"]'
    BACKEND_CORS_ORIGINS: List[str] = [
        # Local development URLs
        "http://localhost:3000",
        "http://localhost:3001",
        "http://localhost:3005",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        # Production URLs
        "https://api.wriveted.com",
        "https://bookbot.hellohuey.com",
        "https://app.hueythebookbot.com",
        "https://api.hueythebookbot.com",
        "https://www.hueythebookbot.com",
        # Huey Books Production URLs
        "https://hueybooks.com",
        "https://www.hueybooks.com",
        # Admin UI served from these custom domains calls the API cross-origin.
        "https://admin.hueybooks.com",
        "https://api.hueybooks.com",
        # Firebase URLs
        "https://wriveted-library.web.app",
        "https://wriveted-api.web.app",
        "https://huey-books.web.app",
        # Production Cloud Run Deployments - Direct URLs
        "https://wriveted-api-lg5ntws4da-ts.a.run.app",
        "https://wriveted-admin-ui-lg5ntws4da-ts.a.run.app",
        # Non Prod Cloud Run Deployment - Direct URLs
        "https://wriveted-api--nonprod-main-3glz1j0b.web.app",
        # Landbot
        "http://34.77.31.159",
        "http://23.251.142.192",
        "https://chats.landbot.io",
        "https://landbot.site",
        "https://landbot.pro",
        # TypeBot
        "https://typebot.io",
        "http://13.38.101.232",
        "http://15.188.52.37",
    ]

    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: Union[str, List[str]]) -> Union[List[str], str]:
        if isinstance(v, str) and not v.startswith("["):
            return [i.strip() for i in v.split(",")]
        elif isinstance(v, (list, str)):
            return v
        raise ValueError(v)

    # This must be set for JWT token to persist and be valid between multiple
    # API processes create with `secrets.token_urlsafe(32)`
    SECRET_KEY: str

    # 60 minutes * 24 hours * 8 days = 8 days
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 8

    # 2 years
    SERVICE_ACCOUNT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 365 * 2

    # --- OAuth 2.1 authorization server (remote MCP auth) ---
    # Access tokens issued to the MCP server are RS256-signed so a resource
    # server can verify them via JWKS without holding a shared secret.
    OAUTH_ISSUER: str = "https://api.hueybooks.com"
    OAUTH_API_AUDIENCE: str = "https://api.hueybooks.com"
    # PKCS8 PEM. Empty => an ephemeral key is generated at startup (fine for
    # local/tests; MUST be set in prod so tokens survive restarts and scale-out).
    OAUTH_PRIVATE_KEY_PEM: str = ""
    # Set False in prod/staging so an empty private key fails fast at startup
    # instead of silently issuing per-instance keys that fail cross-instance.
    OAUTH_ALLOW_EPHEMERAL_KEY: bool = True
    # Retired public keys (PEM) still published in JWKS and accepted for
    # verification during a key rotation, then removed once old tokens expire.
    OAUTH_PREVIOUS_PUBLIC_KEYS_PEM: list[str] = []
    OAUTH_ACCESS_TOKEN_TTL_SECONDS: int = 30 * 60
    OAUTH_REFRESH_TOKEN_TTL_SECONDS: int = 60 * 60 * 24 * 30
    # Absolute lifetime of a login, regardless of rotation (refresh cannot slide
    # a session past this).
    OAUTH_REFRESH_ABSOLUTE_TTL_SECONDS: int = 60 * 60 * 24 * 180
    # Grace window in which presenting an already-rotated refresh token is a
    # benign cross-instance race (issue a fresh pair) rather than theft. Outside
    # it, reuse revokes the whole family.
    OAUTH_REFRESH_REUSE_GRACE_SECONDS: int = 30
    # The single confidential client permitted at the token endpoint — the MCP
    # OAuth proxy. Its secret MUST be set in prod (empty disables the flow).
    OAUTH_MCP_CLIENT_ID: str = "mcp-proxy"
    OAUTH_MCP_CLIENT_SECRET: str = ""
    # Exact redirect URIs the authorize endpoint will issue a code to (the MCP
    # proxy's callback; localhost is allowed for local development).
    OAUTH_ALLOWED_REDIRECT_URIS: list[str] = []

    # MCP server (app/mcp). When disabled it is not served.
    MCP_ENABLED: bool = False
    # Host the MCP is served at (its own origin root, so RFC 9728/8414 metadata is
    # native). Requests to this Host are routed to the MCP; all others to the API.
    MCP_HOST: str = "mcp.hueybooks.com"
    # Public origin of the MCP host; FastMCP appends /mcp and the well-known paths.
    MCP_BASE_URL: str = "https://mcp.hueybooks.com"
    # Browser-facing consent + school-picker page (the admin app) the proxy sends
    # the librarian to; it POSTs the backend /oauth/authorize and returns a code.
    MCP_AUTHORIZE_URL: str = "https://admin.hueybooks.com/oauth/authorize"

    class LoggingLevel(str, enum.Enum):
        DEBUG = "DEBUG"
        INFO = "INFO"
        WARNING = "WARNING"

    LOGGING_LEVEL: LoggingLevel = LoggingLevel.INFO
    SQLALCHEMY_LOGGING_LEVEL: LoggingLevel = LoggingLevel.WARNING
    AUTH_LOGGING_LEVEL: LoggingLevel = LoggingLevel.INFO

    METABASE_SITE_URL: HttpUrl = "https://metabase-lg5ntws4da-ts.a.run.app"
    METABASE_SECRET_KEY: str = ""

    LOG_UVICORN_ACCESS: bool = False
    LOG_AS_JSON: bool = False
    DEBUG: bool = False

    STRIPE_SECRET_KEY: str = ""
    STRIPE_WEBHOOK_SECRET: str = ""
    # Stripe price ids offerable for a school subscription (first is the default).
    STRIPE_SCHOOL_PRICE_IDS: Annotated[List[str], NoDecode] = []
    # Per-country school price overrides, e.g. {"IND": "price_..."}. A school
    # whose country_code has an entry here uses that price; otherwise the default
    # (STRIPE_SCHOOL_PRICE_IDS[0]). Set as JSON in the env var.
    STRIPE_SCHOOL_PRICE_IDS_BY_COUNTRY: dict[str, str] = {}
    # One-off Stripe price ids for a "contribute a month" payment toward a
    # school's subscription (first is the default).
    STRIPE_SCHOOL_CONTRIBUTION_PRICE_IDS: Annotated[List[str], NoDecode] = []
    # Recurring prices for the optional supporting-family plan (e.g. monthly
    # and yearly). Empty hides the offer; families stay free either way.
    STRIPE_FAMILY_PRICE_IDS: Annotated[List[str], NoDecode] = []
    # Notional monthly rate (in minor units, e.g. cents) used to convert a
    # pay-what-you-want contribution into a proportional access grant for a school
    # with no auto-renewing Stripe subscription: grant_days = round(amount /
    # this * 30). Contributions stack (extend the expiry).
    SCHOOL_CONTRIBUTION_MONTHLY_CENTS: int = 2500

    # Country codes (ISO-3, matching School.country_code) where an automated
    # net-terms invoice is the preferred school payment path over recurring
    # cards — e.g. India, where RBI e-mandate rules make recurring cards
    # unreliable. Surfaced via GET /schools/billing-config so the frontend can
    # order the pay-by-card vs pay-by-invoice buttons accordingly.
    INVOICE_FIRST_COUNTRY_CODES: Annotated[set[str], NoDecode] = {"IND"}
    # Net terms for an automated school invoice subscription: the invoice is due
    # this many days after issue (Stripe ``days_until_due``).
    INVOICE_DAYS_UNTIL_DUE: int = 30
    # Grace added to the due date before the invoice_pending grant lapses, giving
    # Stripe's dunning/reminder schedule room to collect before access drops.
    INVOICE_PENDING_GRACE_DAYS: int = 14

    # School invitations (referral → free trial). A paying school can refer
    # another; the invited school gets INVITE_GRANT_DAYS free access on accept.
    INVITE_GRANT_DAYS: int = 90
    INVITE_MAX_PER_SCHOOL: int = 3  # base allowance per inviter school per year
    INVITE_ALLOWANCE_WINDOW_DAYS: int = 365  # rolling window the allowance resets over
    INVITE_EXPIRY_DAYS: int = 30  # unredeemed invite link lifetime
    INVITE_REQUIRE_PAYING_INVITER: bool = True
    # Bonus invites earned by meaningful contribution to the platform. A school
    # earns one extra invite per this many book reviews / books added, capped.
    INVITE_EARN_REVIEWS_PER_BONUS: int = 200
    INVITE_EARN_BOOKS_ADDED_PER_BONUS: int = 100
    INVITE_EARN_MAX_BONUS: int = 5
    # Recipients for internal signup alerts (set per deployment). Empty disables.
    STAFF_ALERT_EMAILS: Annotated[List[str], NoDecode] = []

    @field_validator(
        "STRIPE_SCHOOL_PRICE_IDS",
        "STRIPE_SCHOOL_CONTRIBUTION_PRICE_IDS",
        "STRIPE_FAMILY_PRICE_IDS",
        "STAFF_ALERT_EMAILS",
        "INVOICE_FIRST_COUNTRY_CODES",
        mode="before",
    )
    @classmethod
    def _split_csv_list(cls, v: Union[str, List[str]]) -> Union[str, List[str]]:
        # These fields are annotated NoDecode so pydantic-settings does not
        # JSON-decode the raw env value before this validator (that decode raises
        # on a plain "a,b" string). We therefore accept both a JSON array and a
        # comma-separated string here.
        if isinstance(v, str):
            v = v.strip()
            if v.startswith("["):
                return json.loads(v)
            return [item.strip() for item in v.split(",") if item.strip()]
        return v

    ENABLE_OTEL_GOOGLE_EXPORTER: bool = False
    CHAT_TRACE_SAMPLE_RATE: float = Field(default=1.0, ge=0.0, le=1.0)
    READ_TRACE_SAMPLE_RATE: float = Field(default=1.0, ge=0.0, le=1.0)

    # Shared with the student chat that runs outside this service. Without it the
    # /edge endpoints don't exist.
    EDGE_CHAT_TOKEN: Optional[SecretStr] = None

    # E2E Test configuration - when set, enables test auth endpoints
    # This should NEVER be set in production
    E2E_TEST_AUTH_SECRET: Optional[str] = None

    # Disable event listener for tests to prevent connection pool exhaustion
    # Set to True in test environment to skip PostgreSQL LISTEN/NOTIFY
    DISABLE_EVENT_LISTENER: bool = False

    # Disable CSRF cookie validation for cross-origin development
    # When True, only validates the X-CSRF-Token header, not the cookie
    # This should only be enabled in development/debug mode
    CSRF_SKIP_COOKIE_VALIDATION: bool = False

    model_config = SettingsConfigDict(case_sensitive=True, use_enum_values=True)


@lru_cache()
def get_settings() -> Settings:
    return Settings()
