from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.models.event import EventSlackChannel
from app.models.event_outbox import EventOutbox, EventStatus
from app.repositories.outbox import OutboxHealth, get_outbox_health
from app.services.event_outbox_service import EventOutboxService
from app.services.slack_notification import SlackNotificationService


@pytest.mark.asyncio
async def test_disabled_slack_enqueue_never_queries_or_publishes():
    service = SlackNotificationService(Mock())
    db = AsyncMock()
    with patch("app.services.slack_notification.config") as config:
        config.SLACK_NOTIFICATIONS_ENABLED = False
        await service.send_event_alert_via_outbox(
            db, "event", EventSlackChannel.GENERAL
        )
        service.send_event_alert_via_outbox_sync(db, "event", EventSlackChannel.GENERAL)
    db.get.assert_not_called()
    service.event_outbox_service.publish_event.assert_not_called()
    service.event_outbox_service.publish_event_sync.assert_not_called()


@pytest.mark.asyncio
async def test_disabled_slack_excluded_before_batch_limit():
    db = AsyncMock()
    result = Mock()
    result.scalars.return_value.all.return_value = []
    db.execute.return_value = result
    with patch("app.services.event_outbox_service.get_settings") as settings:
        settings.return_value.SLACK_NOTIFICATIONS_ENABLED = False
        await EventOutboxService()._get_events_ready_for_processing(db)
    sql = str(
        db.execute.call_args.args[0].compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "NOT (event_outbox.destination = 'slack'" in sql
    assert "SKIP LOCKED" in sql
    assert "LIMIT 100" in sql


@pytest.mark.asyncio
async def test_health_only_aggregates_unfinished_rows():
    db = AsyncMock()
    result = Mock()
    result.one.return_value = (2, 5, datetime.utcnow() - timedelta(seconds=2000))
    db.execute.return_value = result
    health = await get_outbox_health(db, slack_enabled=False)
    assert health.pending_count == 2
    assert health.disabled_count == 3
    assert 2000 <= health.oldest_pending_age_seconds < 2002
    sql = str(
        db.execute.call_args.args[0].compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "DEAD_LETTER" not in sql
    assert "PROCESSING" in sql
    assert "count(*)" in sql


@pytest.mark.asyncio
@pytest.mark.parametrize("commit_fails", [False, True])
async def test_dead_letter_alert_only_after_commit(commit_fails):
    service = EventOutboxService()
    event = EventOutbox(
        id=uuid4(),
        event_type="webhook",
        destination="webhook:https://secret.example/token",
        payload={},
        retry_count=0,
        max_retries=0,
    )
    service._get_events_ready_for_processing = AsyncMock(side_effect=[[event], []])
    service._deliver_event = AsyncMock(return_value=False)
    db = AsyncMock()
    if commit_fails:
        db.commit.side_effect = RuntimeError("commit failed")
    with (
        patch(
            "app.services.event_outbox_service.get_outbox_health",
            AsyncMock(return_value=OutboxHealth(0, 0, 0)),
        ),
        patch("app.services.event_outbox_service.logger") as logger,
    ):
        if commit_fails:
            with pytest.raises(RuntimeError, match="commit failed"):
                await service.process_pending_events(db)
            logger.error.assert_not_called()
        else:
            stats = await service.process_pending_events(db)
            assert stats["dead_lettered"] == 1
            assert event.status == EventStatus.DEAD_LETTER
            logger.error.assert_called_once()
            assert logger.error.call_args.args == ("Outbox event dead lettered",)
            assert logger.error.call_args.kwargs["destination_type"] == "webhook"
            assert "secret.example" not in str(logger.error.call_args)


@pytest.mark.asyncio
async def test_empty_queue_is_debug_only():
    service = EventOutboxService()
    service._get_events_ready_for_processing = AsyncMock(return_value=[])
    with (
        patch(
            "app.services.event_outbox_service.get_outbox_health",
            AsyncMock(return_value=OutboxHealth(0, 2, 0)),
        ),
        patch("app.services.event_outbox_service.logger") as logger,
    ):
        await service.process_pending_events(AsyncMock())
        logger.info.assert_not_called()
        logger.warning.assert_not_called()
        logger.debug.assert_called_once()


@pytest.mark.asyncio
async def test_stalled_queue_warns_without_payloads():
    service = EventOutboxService()
    service._get_events_ready_for_processing = AsyncMock(return_value=[])
    with (
        patch(
            "app.services.event_outbox_service.get_outbox_health",
            AsyncMock(return_value=OutboxHealth(2, 1, 1800)),
        ),
        patch("app.services.event_outbox_service.logger") as logger,
    ):
        await service.process_pending_events(AsyncMock())
        logger.warning.assert_called_once_with(
            "Outbox queue health",
            pending_count=2,
            disabled_count=1,
            oldest_pending_age_seconds=1800,
            processed=0,
            succeeded=0,
            failed=0,
            dead_lettered=0,
            skipped=0,
        )


def _queued_event(**overrides) -> EventOutbox:
    values = dict(
        id=uuid4(),
        event_type="webhook",
        destination="webhook_test",
        payload={},
        status=EventStatus.PENDING,
        retry_count=0,
        max_retries=2,
    )
    values.update(overrides)
    return EventOutbox(**values)


@pytest.mark.asyncio
async def test_claim_and_each_outcome_commit_before_the_next_delivery():
    service = EventOutboxService()
    events = [_queued_event(), _queued_event()]
    service._get_events_ready_for_processing = AsyncMock(
        side_effect=[[events[0]], [events[1]], []]
    )
    db = AsyncMock()
    commits_seen_at_delivery = []

    async def deliver(event):
        assert event.status == EventStatus.PROCESSING
        commits_seen_at_delivery.append(db.commit.await_count)
        return True

    service._deliver_event = AsyncMock(side_effect=deliver)
    with patch(
        "app.services.event_outbox_service.get_outbox_health",
        AsyncMock(return_value=OutboxHealth(0, 0, 0)),
    ):
        stats = await service.process_pending_events(db)

    # Each claim commits before its send and each outcome commits before the
    # next claim, so a crash cannot roll back a sent message or leave unsent
    # events claimed.
    assert commits_seen_at_delivery == [1, 3]
    assert stats["succeeded"] == 2
    assert all(event.status == EventStatus.PUBLISHED for event in events)


@pytest.mark.asyncio
async def test_expired_claim_counts_as_an_attempt_and_is_redelivered():
    service = EventOutboxService()
    event = _queued_event(
        status=EventStatus.PROCESSING,
        updated_at=datetime.utcnow() - timedelta(hours=1),
    )
    service._get_events_ready_for_processing = AsyncMock(side_effect=[[event], []])
    service._deliver_event = AsyncMock(return_value=True)
    with patch(
        "app.services.event_outbox_service.get_outbox_health",
        AsyncMock(return_value=OutboxHealth(0, 0, 0)),
    ):
        stats = await service.process_pending_events(AsyncMock())

    service._deliver_event.assert_awaited_once_with(event)
    assert event.retry_count == 1
    assert event.status == EventStatus.PUBLISHED
    assert stats["succeeded"] == 1


@pytest.mark.asyncio
async def test_repeatedly_interrupted_email_is_dead_lettered_without_resending():
    service = EventOutboxService()
    event = _queued_event(
        event_type="email_notification",
        destination="email:marketing",
        payload={"email_type": "marketing", "email_data": {"to_emails": ["a@b.c"]}},
        status=EventStatus.PROCESSING,
        updated_at=datetime.utcnow() - timedelta(hours=1),
        retry_count=2,
        max_retries=2,
    )
    service._get_events_ready_for_processing = AsyncMock(side_effect=[[event], []])
    service._deliver_event = AsyncMock(return_value=True)
    with (
        patch(
            "app.services.event_outbox_service.get_outbox_health",
            AsyncMock(return_value=OutboxHealth(0, 0, 0)),
        ),
        patch("app.services.event_outbox_service.logger"),
    ):
        stats = await service.process_pending_events(AsyncMock())

    service._deliver_event.assert_not_awaited()
    assert event.status == EventStatus.DEAD_LETTER
    assert event.payload == {"email_type": "marketing", "redacted": True}
    assert stats["dead_lettered"] == 1
    assert stats["processed"] == 1


@pytest.mark.asyncio
async def test_email_delivery_uses_the_outbox_row_as_idempotency_key():
    service = EventOutboxService()
    event = _queued_event(
        event_type="email_notification",
        destination="email:marketing",
        payload={"email_type": "marketing", "email_data": {"to_emails": ["a@b.c"]}},
    )
    email_service = Mock()
    email_service.process_outbox_email_notification = AsyncMock(return_value=True)
    with patch(
        "app.services.email_notification.create_email_notification_service",
        return_value=email_service,
    ):
        assert await service._deliver_email(event) is True

    email_service.process_outbox_email_notification.assert_awaited_once_with(
        event.payload, idempotency_key=f"outbox-email/{event.id}"
    )


@pytest.mark.asyncio
async def test_a_delivery_that_overruns_is_a_failed_attempt():
    import asyncio

    service = EventOutboxService()
    event = _queued_event()
    service._get_events_ready_for_processing = AsyncMock(side_effect=[[event], []])

    async def hang(_event):
        await asyncio.sleep(10)
        return True

    service._deliver_event = AsyncMock(side_effect=hang)
    with (
        patch("app.services.event_outbox_service.MAX_DELIVERY_SECONDS", 0.01),
        patch(
            "app.services.event_outbox_service.get_outbox_health",
            AsyncMock(return_value=OutboxHealth(0, 0, 0)),
        ),
    ):
        stats = await service.process_pending_events(AsyncMock())

    assert stats["failed"] == 1
    assert event.status == EventStatus.FAILED
    assert event.retry_count == 1
