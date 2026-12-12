from pydantic import BaseModel

from app.schemas.sendgrid import SendGridEmailData


class SendEmailPayload(BaseModel):
    email_data: SendGridEmailData
    user_id: str | None = None
    service_account_id: str | None = None
