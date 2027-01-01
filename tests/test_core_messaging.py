import sqlite3

import pytest

from atl_core.contracts import HandoffEnvelope
from atl_core.messaging import DeliveryStatus, MessageBus, MessageConflict


NOW = "2027-01-02T00:00:00Z"


def envelope(event_id="event-1", *, source="engine-a", record_type="finding", payload=None):
    return HandoffEnvelope(
        event_id=event_id,
        run_id="run-1",
        source_engine=source,
        record_type=record_type,
        created_at_utc=NOW,
        schema_version="1.0",
        status="READY",
        payload=payload or {"value": 1},
        evidence_refs=("evidence-1",),
        lineage_refs=("parent-1",),
    )


def test_publish_fans_out_only_to_matching_subscribers_and_acknowledges():
    bus = MessageBus()
    bus.subscribe("consumer-a", record_types=("finding",), source_engines=("engine-a",), now_utc=NOW)
    bus.subscribe("consumer-b", record_types=("alert",), now_utc=NOW)
    message_id = bus.publish(envelope(), idempotency_key="publish-1", published_at_utc=NOW)

    deliveries = bus.claim("consumer-a", worker_id="worker-a", now_utc=NOW)
    assert len(deliveries) == 1
    assert deliveries[0].message_id == message_id
    assert deliveries[0].envelope.evidence_refs == ("evidence-1",)
    assert deliveries[0].attempt_count == 1
    assert bus.claim("consumer-b", worker_id="worker-b", now_utc=NOW) == []

    assert bus.acknowledge("consumer-a", message_id, worker_id="worker-a", now_utc=NOW)
    assert bus.acknowledge("consumer-a", message_id, worker_id="different-worker", now_utc=NOW)
    assert bus._get_delivery("consumer-a", message_id).status is DeliveryStatus.ACKNOWLEDGED


def test_publish_is_idempotent_and_rejects_changed_content():
    bus = MessageBus()
    first = envelope()
    assert bus.publish(first, idempotency_key="same-key", published_at_utc=NOW) == "event-1"
    assert bus.publish(first, idempotency_key="same-key", published_at_utc=NOW) == "event-1"
    with pytest.raises(MessageConflict):
        bus.publish(envelope(payload={"value": 2}), idempotency_key="same-key", published_at_utc=NOW)
    with pytest.raises(MessageConflict):
        bus.publish(envelope("event-2"), idempotency_key="same-key", published_at_utc=NOW)


def test_subscriber_can_replay_existing_messages_from_sequence():
    bus = MessageBus()
    bus.publish(envelope("event-1"), idempotency_key="one", published_at_utc=NOW)
    bus.publish(envelope("event-2"), idempotency_key="two", published_at_utc=NOW)
    start = bus.subscribe("late-consumer", replay_from_sequence=1, now_utc=NOW)
    assert start == 1
    deliveries = bus.claim("late-consumer", worker_id="worker", now_utc=NOW, limit=10)
    assert [item.message_id for item in deliveries] == ["event-1", "event-2"]


def test_claims_are_ordered_and_leases_prevent_other_workers_from_acknowledging():
    bus = MessageBus()
    bus.subscribe("consumer", now_utc=NOW)
    bus.publish(envelope("event-1"), idempotency_key="one", published_at_utc=NOW)
    bus.publish(envelope("event-2"), idempotency_key="two", published_at_utc=NOW)
    deliveries = bus.claim("consumer", worker_id="worker-a", now_utc=NOW, limit=2)
    assert [item.sequence for item in deliveries] == sorted(item.sequence for item in deliveries)
    with pytest.raises(PermissionError):
        bus.acknowledge("consumer", "event-1", worker_id="worker-b", now_utc=NOW)


def test_reject_schedules_retry_and_dead_letters_after_max_attempts():
    bus = MessageBus()
    bus.subscribe("consumer", max_attempts=2, now_utc=NOW)
    bus.publish(envelope(), idempotency_key="publish", published_at_utc=NOW)
    first = bus.claim("consumer", worker_id="worker", now_utc=NOW)[0]
    status = bus.reject("consumer", first.message_id, worker_id="worker", now_utc=NOW,
                        error="temporary failure", retry_delay_seconds=30)
    assert status is DeliveryStatus.PENDING
    assert bus.claim("consumer", worker_id="worker", now_utc=NOW) == []
    retry_time = "2027-01-02T00:00:30Z"
    second = bus.claim("consumer", worker_id="worker", now_utc=retry_time)[0]
    assert second.attempt_count == 2
    status = bus.reject("consumer", second.message_id, worker_id="worker", now_utc=retry_time,
                        error="retry exhausted")
    assert status is DeliveryStatus.DEAD_LETTERED
    assert len(bus.dead_letters("consumer")) == 1


def test_expired_lease_is_requeued_and_claimed_again():
    bus = MessageBus()
    bus.subscribe("consumer", max_attempts=3, now_utc=NOW)
    bus.publish(envelope(), idempotency_key="publish", published_at_utc=NOW)
    first = bus.claim("consumer", worker_id="worker-a", now_utc=NOW, lease_seconds=10)[0]
    with pytest.raises(TimeoutError):
        bus.acknowledge("consumer", first.message_id, worker_id="worker-a",
                        now_utc="2027-01-02T00:00:11Z")
    second = bus.claim("consumer", worker_id="worker-b",
                       now_utc="2027-01-02T00:00:11Z")[0]
    assert second.attempt_count == 2
    assert second.lease_owner == "worker-b"
    assert any(event["event_type"] == "LEASE_EXPIRED_REQUEUED"
               for event in bus.delivery_events("consumer", first.message_id))


def test_expired_lease_at_attempt_limit_moves_to_dead_letter_queue():
    bus = MessageBus()
    bus.subscribe("consumer", max_attempts=1, now_utc=NOW)
    bus.publish(envelope(), idempotency_key="publish", published_at_utc=NOW)
    bus.claim("consumer", worker_id="worker", now_utc=NOW, lease_seconds=5)
    assert bus.claim("consumer", worker_id="next", now_utc="2027-01-02T00:00:06Z") == []
    assert len(bus.dead_letters("consumer")) == 1


def test_dead_letter_can_be_redriven_with_an_audit_reason():
    bus = MessageBus()
    bus.subscribe("consumer", max_attempts=1, now_utc=NOW)
    bus.publish(envelope(), idempotency_key="publish", published_at_utc=NOW)
    delivery = bus.claim("consumer", worker_id="worker", now_utc=NOW)[0]
    bus.reject("consumer", delivery.message_id, worker_id="worker", now_utc=NOW,
               error="permanent failure")
    bus.redrive("consumer", delivery.message_id, now_utc=NOW, reason="operator reviewed payload")
    redriven = bus.claim("consumer", worker_id="worker-2", now_utc=NOW)[0]
    assert redriven.attempt_count == 1
    assert any(event["event_type"] == "DELIVERY_REDRIVEN"
               for event in bus.delivery_events("consumer", delivery.message_id))


def test_message_and_delivery_event_history_are_immutable():
    bus = MessageBus()
    bus.subscribe("consumer", now_utc=NOW)
    bus.publish(envelope(), idempotency_key="publish", published_at_utc=NOW)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        bus._db.execute("UPDATE bus_messages SET producer_id='tampered'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        bus._db.execute("DELETE FROM bus_delivery_events")


def test_bus_persists_messages_and_delivery_state_when_file_backed(tmp_path):
    path = str(tmp_path / "message-bus.sqlite")
    first = MessageBus(path)
    first.subscribe("consumer", now_utc=NOW)
    first.publish(envelope(), idempotency_key="publish", published_at_utc=NOW)
    first.close()

    second = MessageBus(path)
    delivery = second.claim("consumer", worker_id="worker", now_utc=NOW)[0]
    assert delivery.message_id == "event-1"
    assert delivery.attempt_count == 1
    second.close()


def test_invalid_timestamps_and_lease_parameters_fail_closed():
    bus = MessageBus()
    bus.subscribe("consumer", now_utc=NOW)
    with pytest.raises(ValueError):
        bus.claim("consumer", worker_id="worker", now_utc="2027-01-02T00:00:00+05:00")
    with pytest.raises(ValueError):
        bus.claim("consumer", worker_id="worker", now_utc=NOW, lease_seconds=0)
