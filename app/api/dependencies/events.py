from fastapi import Depends, HTTPException, Path
from sqlalchemy.orm import Session
from starlette import status

from app import crud
from app.api.dependencies.security import get_current_active_user
from app.db.session import get_session
from app.models.user import User
from app.permissions import Permission
from app.repositories.event_repository import event_repository
from app.repositories.supporter_repository import get_active_link


def get_event_by_id(
    event_id: str = Path(..., description="UUID string representing a unique event"),
    session: Session = Depends(get_session),
):
    return event_repository.get_or_404(db=session, id=event_id)


def get_and_validate_reading_log_event_by_id(
    event=Permission("read", get_event_by_id),
    supporter: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    if not event.title.startswith("Reader timeline event:"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The event is not a reading log event",
        )

    reader = crud.user.get_or_404(db=session, id=event.user_id)

    if get_active_link(session, supporter_id=supporter.id, reader_id=reader.id) is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Supporter not currently associated with reader",
        )

    # check if feedback for the event has already been submitted by this supporter
    if event_repository.get_all_with_optional_filters(
        session,
        query_string="Supporter encouragement: Reading feedback sent",
        user=supporter,
        info_jsonpath_match=f'($.targeted_event_id == "{event.id}")',
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Feedback already submitted for this reading log event",
        )

    return event
