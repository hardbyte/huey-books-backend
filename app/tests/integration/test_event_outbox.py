"""
Integration tests for the Event Outbox Service.

These tests verify the Event Outbox Pattern implementation for reliable event delivery.
"""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from app.db.session import get_async_session_maker
from app.models.event_outbox import EventOutbox, EventPriority, EventStatus
from app.repositories.outbox import get_outbox_health
from app.services.event_outbox_service import EventOutboxService


@pytest.fixture(autouse=True)
async def cleanup_event_outbox(async_session):
    """Clean up event outbox table before each test."""
    # Clean up before test runs
    await async_session.execute(
        text("TRUNCATE TABLE event_outbox RESTART IDENTITY CASCADE")
    )
    await async_session.commit()

    yield

    # Clean up after test runs
    await async_session.execute(
        text("TRUNCATE TABLE event_outbox RESTART IDENTITY CASCADE")
    )
    await async_session.commit()


class TestEventOutboxService:
    """Test the Event Outbox Service for reliable event delivery."""

    async def test_disabled_slack_retained_without_blocking_other_delivery(
        self, async_session
    ):
        service = EventOutboxService()
        old_time = datetime.utcnow() - timedelta(days=1)
        disabled = EventOutbox(
            event_type="slack_notification",
            destination="slack:#memberships",
            payload={},
            created_at=old_time,
        )
        historic = EventOutbox(
            event_type="old_failure",
            destination="internal:old",
            payload={},
            status=EventStatus.DEAD_LETTER,
            created_at=old_time,
        )
        deliverable = EventOutbox(
            event_type="test_success",
            destination="webhook_test",
            payload={"simulate_success": True},
        )
        async_session.add_all([disabled, historic, deliverable])
        await async_session.commit()
        with (
            patch("app.services.event_outbox_service.get_settings") as settings,
            patch("app.services.event_outbox_service.logger") as logger,
        ):
            settings.return_value.SLACK_NOTIFICATIONS_ENABLED = False
            stats = await service.process_pending_events(async_session)
        assert stats["processed"] == 1
        assert stats["succeeded"] == 1
        await async_session.refresh(disabled)
        await async_session.refresh(historic)
        await async_session.refresh(deliverable)
        assert disabled.status == EventStatus.PENDING
        assert disabled.retry_count == 0
        assert historic.status == EventStatus.DEAD_LETTER
        assert deliverable.status == EventStatus.PUBLISHED
        summaries = [
            call.kwargs
            for call in logger.info.call_args_list
            if call.args == ("Outbox queue health",)
        ]
        assert summaries[0]["pending_count"] == 0
        assert summaries[0]["disabled_count"] == 1
        assert summaries[0]["oldest_pending_age_seconds"] == 0
        health = await get_outbox_health(async_session, slack_enabled=True)
        assert health.pending_count == 1
        assert health.disabled_count == 0
        assert health.oldest_pending_age_seconds >= 86400

    async def test_publish_event_basic(self, async_session):
        """Test basic event publishing to outbox."""
        service = EventOutboxService()

        event = await service.publish_event(
            async_session,
            event_type="test_event",
            destination="webhook_test",
            payload={"message": "Hello World"},
            correlation_id="test-123",
        )

        await async_session.commit()

        assert event.id is not None
        assert event.event_type == "test_event"
        assert event.destination == "webhook_test"
        assert event.payload == {"message": "Hello World"}
        assert event.status == EventStatus.PENDING
        assert event.priority == EventPriority.NORMAL
        assert event.correlation_id == "test-123"
        assert event.retry_count == 0

    async def test_publish_critical_event(self, async_session):
        """Test publishing critical events with higher priority."""
        service = EventOutboxService()

        event = await service.publish_critical_event(
            async_session,
            event_type="critical_alert",
            destination="slack",
            payload={"alert": "System failure"},
        )

        await async_session.commit()

        assert event.priority == EventPriority.CRITICAL
        assert event.max_retries == 5  # Critical events get more retries

    async def test_process_pending_events_success(self, async_session):
        """Test processing events that succeed."""
        service = EventOutboxService()

        # Create a test event
        event = await service.publish_event(
            async_session,
            event_type="test_success",
            destination="webhook_test",
            payload={"simulate_success": True},
        )

        await async_session.commit()

        # Process events
        stats = await service.process_pending_events(async_session)

        # Verify processing statistics
        assert stats["processed"] == 1
        assert stats["succeeded"] == 1
        assert stats["failed"] == 0

        # Verify event was marked as published
        await async_session.refresh(event)
        assert event.status == EventStatus.PUBLISHED
        assert event.processed_at is not None

    async def test_published_email_payload_is_redacted(self, async_session):
        service = EventOutboxService()
        service._deliver_event = AsyncMock(return_value=True)
        event = await service.publish_event(
            async_session,
            event_type="email_notification",
            destination="email:marketing",
            payload={
                "email_type": "marketing",
                "email_data": {
                    "to_emails": ["recipient@example.com"],
                    "subject": "Sensitive subject",
                    "html_content": "<p>Sensitive body</p>",
                },
            },
        )
        await async_session.commit()

        await service.process_pending_events(async_session)

        await async_session.refresh(event)
        assert event.status == EventStatus.PUBLISHED
        assert event.payload == {"email_type": "marketing", "redacted": True}

    async def test_process_pending_events_failure_with_retry(self, async_session):
        """Test processing events that fail and get retried."""
        service = EventOutboxService()

        # Create a test event that will fail
        event = await service.publish_event(
            async_session,
            event_type="test_failure",
            destination="webhook_test",
            payload={"simulate_success": False},
            max_retries=2,
        )

        await async_session.commit()

        # Process events (first failure)
        stats = await service.process_pending_events(async_session)

        assert stats["processed"] == 1
        assert stats["succeeded"] == 0
        assert stats["failed"] == 1

        # Verify event was marked for retry
        await async_session.refresh(event)
        assert event.status == EventStatus.FAILED
        assert event.retry_count == 1
        assert event.next_retry_at is not None
        assert event.next_retry_at > datetime.utcnow()
        assert event.last_error is not None

    async def test_dead_lettered_email_payload_is_redacted(self, async_session):
        service = EventOutboxService()
        service._deliver_event = AsyncMock(return_value=False)
        event = await service.publish_event(
            async_session,
            event_type="email_notification",
            destination="email:marketing",
            payload={
                "email_type": "marketing",
                "email_data": {
                    "to_emails": ["recipient@example.com"],
                    "subject": "Sensitive subject",
                    "html_content": "<p>Sensitive body</p>",
                },
            },
            max_retries=0,
        )
        await async_session.commit()

        stats = await service.process_pending_events(async_session)

        await async_session.refresh(event)
        assert stats["dead_lettered"] == 1
        assert event.status == EventStatus.DEAD_LETTER
        assert event.payload == {"email_type": "marketing", "redacted": True}
        assert await service.retry_event(async_session, event.id) is False

    async def test_event_dead_letter_queue(self, async_session):
        """Test that events move to dead letter queue after max retries."""
        service = EventOutboxService()

        # Create event with max retries = 1 for faster testing
        event = await service.publish_event(
            async_session,
            event_type="test_dead_letter",
            destination="webhook_test",
            payload={"simulate_success": False},
            max_retries=1,
        )

        await async_session.commit()

        # First failure
        await service.process_pending_events(async_session)
        await async_session.refresh(event)
        assert event.status == EventStatus.FAILED
        assert event.retry_count == 1

        # Set retry time to now so it gets processed again
        event.next_retry_at = datetime.utcnow() - timedelta(minutes=1)
        await async_session.commit()

        # Second failure - should move to dead letter
        stats = await service.process_pending_events(async_session)
        await async_session.refresh(event)

        assert event.status == EventStatus.DEAD_LETTER
        assert event.retry_count == 2
        assert stats["dead_lettered"] == 1

    async def test_get_failed_events(self, async_session):
        """Test retrieving failed events for investigation."""
        service = EventOutboxService()

        # Create a failed event
        failed_event = EventOutbox(
            event_type="test_failed",
            destination="webhook_test",
            payload={"test": "data"},
            status=EventStatus.FAILED,
            retry_count=2,
            last_error="Connection timeout",
        )

        async_session.add(failed_event)
        await async_session.commit()

        # Get failed events
        failed_events = await service.get_failed_events(async_session)

        assert len(failed_events) >= 1
        found_event = next((e for e in failed_events if e.id == failed_event.id), None)
        assert found_event is not None
        assert found_event.status == EventStatus.FAILED
        assert found_event.last_error == "Connection timeout"

    async def test_retry_event_manually(self, async_session):
        """Test manually retrying a failed event."""
        service = EventOutboxService()

        # Create a failed event
        failed_event = EventOutbox(
            event_type="test_retry",
            destination="webhook_test",
            payload={"test": "data"},
            status=EventStatus.FAILED,
            retry_count=2,
            last_error="Network error",
        )

        async_session.add(failed_event)
        await async_session.commit()

        # Manually retry the event
        success = await service.retry_event(async_session, failed_event.id)

        assert success is True

        await async_session.refresh(failed_event)
        assert failed_event.status == EventStatus.PENDING
        assert failed_event.retry_count == 0
        assert failed_event.last_error is None

    async def test_retry_waits_for_processing_lock_and_revalidates(self, async_session):
        event = EventOutbox(
            event_type="email_notification",
            destination="email:notification",
            payload={"email_type": "notification", "email_data": {"to_emails": []}},
            status=EventStatus.FAILED,
            retry_count=1,
            last_error="Provider unavailable",
        )
        async_session.add(event)
        await async_session.commit()

        session_factory = get_async_session_maker()
        service = EventOutboxService()
        async with session_factory() as retry_session:
            retry_backend_pid = await retry_session.scalar(
                text("SELECT pg_backend_pid()")
            )
            result = await retry_session.execute(
                select(EventOutbox).where(EventOutbox.id == event.id)
            )
            stale_retry_event = result.scalar_one()
            assert stale_retry_event.status == EventStatus.FAILED

            async with session_factory() as processing_session:
                result = await processing_session.execute(
                    select(EventOutbox)
                    .where(EventOutbox.id == event.id)
                    .with_for_update()
                )
                processing_event = result.scalar_one()
                processing_event.status = EventStatus.PUBLISHED
                processing_event.payload = {
                    "email_type": "notification",
                    "redacted": True,
                }
                await processing_session.flush()

                retry_task = asyncio.create_task(
                    service.retry_event(retry_session, event.id)
                )

                for _ in range(100):
                    retry_is_waiting = await processing_session.scalar(
                        text(
                            "SELECT wait_event_type = 'Lock' "
                            "FROM pg_stat_activity WHERE pid = :pid"
                        ),
                        {"pid": retry_backend_pid},
                    )
                    if retry_is_waiting:
                        break
                    await asyncio.sleep(0.01)
                else:
                    pytest.fail("retry query did not wait for the processing lock")

                assert not retry_task.done()

                await processing_session.commit()
                assert await asyncio.wait_for(retry_task, timeout=1) is False

            async with session_factory() as verification_session:
                result = await verification_session.execute(
                    select(EventOutbox)
                    .where(EventOutbox.id == event.id)
                    .with_for_update(nowait=True)
                )
                verified_event = result.scalar_one()
                assert verified_event.status == EventStatus.PUBLISHED
                assert verified_event.payload == {
                    "email_type": "notification",
                    "redacted": True,
                }
                await verification_session.rollback()

        await async_session.refresh(event)
        assert event.status == EventStatus.PUBLISHED
        assert event.payload == {"email_type": "notification", "redacted": True}

    async def test_event_priority_ordering(self, async_session):
        """Test that events are processed in priority order."""
        service = EventOutboxService()

        # Create events with different priorities
        low_event = await service.publish_event(
            async_session,
            event_type="low_priority",
            destination="webhook_test",
            payload={"priority": "low"},
            priority=EventPriority.LOW,
        )

        high_event = await service.publish_event(
            async_session,
            event_type="high_priority",
            destination="webhook_test",
            payload={"priority": "high"},
            priority=EventPriority.HIGH,
        )

        await async_session.commit()

        # Get events ready for processing
        events = await service._get_events_ready_for_processing(async_session)

        # High priority event should come first
        assert len(events) == 2
        assert events[0].id == high_event.id
        assert events[1].id == low_event.id

    async def test_event_to_dict(self, async_session):
        """Test event serialization to dictionary."""
        user_id = uuid4()
        session_id = uuid4()
        flow_id = uuid4()

        event = EventOutbox(
            event_type="test_serialize",
            destination="webhook_test",
            payload={"data": "test"},
            correlation_id="test-123",
            user_id=user_id,
            session_id=session_id,
            flow_id=flow_id,
        )

        event_dict = event.to_dict()

        assert event_dict["event_type"] == "test_serialize"
        assert event_dict["destination"] == "webhook_test"
        assert event_dict["payload"] == {"data": "test"}
        assert event_dict["correlation_id"] == "test-123"
        assert event_dict["user_id"] == str(user_id)
        assert event_dict["session_id"] == str(session_id)
        assert event_dict["flow_id"] == str(flow_id)


class TestInterruptedDelivery:
    async def test_only_expired_processing_claims_are_redelivered(self, async_session):
        service = EventOutboxService()
        service._deliver_event = AsyncMock(return_value=True)
        expired = await service.publish_event(
            async_session,
            event_type="claim_expired",
            destination="webhook_test",
            payload={},
        )
        current = await service.publish_event(
            async_session,
            event_type="claim_current",
            destination="webhook_test",
            payload={},
        )
        expired.status = EventStatus.PROCESSING
        expired.updated_at = datetime.utcnow() - service.claim_timeout * 2
        current.status = EventStatus.PROCESSING
        current.updated_at = datetime.utcnow()
        await async_session.commit()

        stats = await service.process_pending_events(async_session)

        await async_session.refresh(expired)
        await async_session.refresh(current)
        assert stats["succeeded"] == 1
        service._deliver_event.assert_awaited_once()
        assert expired.status == EventStatus.PUBLISHED
        assert expired.retry_count == 1
        assert current.status == EventStatus.PROCESSING

    async def test_legacy_processing_row_without_timestamp_is_reclaimed(
        self, async_session
    ):
        service = EventOutboxService()
        service._deliver_event = AsyncMock(return_value=True)
        event = await service.publish_event(
            async_session, event_type="legacy", destination="webhook_test", payload={}
        )
        event.status = EventStatus.PROCESSING
        event.updated_at = None
        await async_session.commit()

        await service.process_pending_events(async_session)

        await async_session.refresh(event)
        assert event.status == EventStatus.PUBLISHED

    async def test_a_stopped_worker_leaves_only_its_inflight_event_claimed(
        self, async_session
    ):
        service = EventOutboxService()
        delivered, crashed, untouched = [
            await service.publish_event(
                async_session,
                event_type=name,
                destination="webhook_test",
                payload={},
                priority=priority,
            )
            for name, priority in [
                ("sent_before_crash", EventPriority.CRITICAL),
                ("crashes_worker", EventPriority.HIGH),
                ("never_attempted", EventPriority.LOW),
            ]
        ]
        await async_session.commit()

        delivery_started = asyncio.Event()

        async def deliver(event):
            if event.id == crashed.id:
                delivery_started.set()
                await asyncio.Event().wait()
            return True

        service._deliver_event = AsyncMock(side_effect=deliver)
        worker = asyncio.create_task(service.process_pending_events(async_session))
        await delivery_started.wait()
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker
        await async_session.rollback()

        async with get_async_session_maker()() as fresh:
            stored = {
                row.id: row
                for row in (
                    await fresh.execute(
                        select(EventOutbox).where(
                            EventOutbox.id.in_([delivered.id, crashed.id, untouched.id])
                        )
                    )
                ).scalars()
            }
        assert stored[delivered.id].status == EventStatus.PUBLISHED
        # Left for reclaim after the claim timeout, not resent now.
        assert stored[crashed.id].status == EventStatus.PROCESSING
        assert stored[untouched.id].status == EventStatus.PENDING
        assert stored[untouched.id].retry_count == 0

    async def test_concurrent_workers_never_claim_the_same_event(self, async_session):
        service = EventOutboxService()
        for i in range(6):
            await service.publish_event(
                async_session,
                event_type=f"concurrent_{i}",
                destination="webhook_test",
                payload={},
            )
        await async_session.commit()

        delivered = []
        release = asyncio.Event()

        async def deliver(event):
            delivered.append(event.id)
            await release.wait()
            return True

        maker = get_async_session_maker()
        async with maker() as first, maker() as second:
            workers = [
                asyncio.create_task(self._run_worker(deliver, first)),
                asyncio.create_task(self._run_worker(deliver, second)),
            ]
            await asyncio.sleep(0.5)
            release.set()
            await asyncio.gather(*workers)

        assert len(delivered) == 6
        assert len(set(delivered)) == 6

    @staticmethod
    async def _run_worker(deliver, session):
        service = EventOutboxService()
        service._deliver_event = AsyncMock(side_effect=deliver)
        return await service.process_pending_events(session)
