import sqlite3
from datetime import datetime

import pytest

from atl_core.contracts import HandoffEnvelope
from atl_core.messaging import DeliveryStatus, MessageBus, MessageConflict


NOW = "2027-01-02T00:00:00Z"


class FakeClock:
    def __init__(self, value=NOW):
        self.value = value

    def __call__(self):
        return datetime.fromisoformat(self.value.replace("Z", "+00:00"))

    def set(self, value):
        self.value = value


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
    clock = FakeClock()
    bus = MessageBus(clock=clock)
    bus.subscribe("consumer-a", record_types=("finding",), source_engines=("engine-a",))
    bus.subscribe("consumer-b", record_types=("alert",))
    message_id = bus.publish(envelope(), idempotency_key="publish-1")

    deliveries = bus.claim("consumer-a", worker_id="worker-a")
    assert len(deliveries) == 1
    assert deliveries[0].message_id == message_id
    assert deliveries[0].envelope.evidence_refs == ("evidence-1",)
    assert deliveries[0].attempt_count == 1
    assert bus.claim("consumer-b", worker_id="worker-b") == []

    assert bus.acknowledge("consumer-a", message_id, worker_id="worker-a")
    assert bus.acknowledge("consumer-a", message_id, worker_id="different-worker")
    assert bus._get_delivery("consumer-a", message_id).status is DeliveryStatus.ACKNOWLEDGED


def test_publish_is_idempotent_and_rejects_changed_content():
    clock = FakeClock()
    bus = MessageBus(clock=clock)
    first = envelope()
    assert bus.publish(first, idempotency_key="same-key") == "event-1"
    assert bus.publish(first, idempotency_key="same-key") == "event-1"
    with pytest.raises(MessageConflict):
        bus.publish(envelope(payload={"value": 2}), idempotency_key="same-key")
    with pytest.raises(MessageConflict):
        bus.publish(envelope("event-2"), idempotency_key="same-key")


def test_subscriber_can_replay_existing_messages_from_sequence():
    clock = FakeClock()
    bus = MessageBus(clock=clock)
    bus.publish(envelope("event-1"), idempotency_key="one")
    bus.publish(envelope("event-2"), idempotency_key="two")
    start = bus.subscribe("late-consumer", replay_from_sequence=1)
    assert start == 1
    deliveries = bus.claim("late-consumer", worker_id="worker", limit=10)
    assert [item.message_id for item in deliveries] == ["event-1", "event-2"]


def test_claims_are_ordered_and_leases_prevent_other_workers_from_acknowledging():
    clock = FakeClock()
    bus = MessageBus(clock=clock)
    bus.subscribe("consumer")
    bus.publish(envelope("event-1"), idempotency_key="one")
    bus.publish(envelope("event-2"), idempotency_key="two")
    deliveries = bus.claim("consumer", worker_id="worker-a", limit=2)
    assert [item.sequence for item in deliveries] == sorted(item.sequence for item in deliveries)
    with pytest.raises(PermissionError):
        bus.acknowledge("consumer", "event-1", worker_id="worker-b")


def test_reject_schedules_retry_and_dead_letters_after_max_attempts():
    clock = FakeClock()
    bus = MessageBus(clock=clock)
    bus.subscribe("consumer", max_attempts=2)
    bus.publish(envelope(), idempotency_key="publish")
    first = bus.claim("consumer", worker_id="worker")[0]
    status = bus.reject("consumer", first.message_id, worker_id="worker",
                        error="temporary failure", retry_delay_seconds=30)
    assert status is DeliveryStatus.PENDING
    assert bus.claim("consumer", worker_id="worker") == []
    retry_time = "2027-01-02T00:00:30Z"
    clock.set(retry_time)
    second = bus.claim("consumer", worker_id="worker")[0]
    assert second.attempt_count == 2
    status = bus.reject("consumer", second.message_id, worker_id="worker",
                        error="retry exhausted")
    assert status is DeliveryStatus.DEAD_LETTERED
    assert len(bus.dead_letters("consumer")) == 1


def test_expired_lease_is_requeued_and_claimed_again():
    clock = FakeClock()
    bus = MessageBus(clock=clock)
    bus.subscribe("consumer", max_attempts=3)
    bus.publish(envelope(), idempotency_key="publish")
    first = bus.claim("consumer", worker_id="worker-a", lease_seconds=10)[0]
    clock.set("2027-01-02T00:00:11Z")
    with pytest.raises(TimeoutError):
        bus.acknowledge("consumer", first.message_id, worker_id="worker-a")
    second = bus.claim("consumer", worker_id="worker-b")[0]
    assert second.attempt_count == 2
    assert second.lease_owner == "worker-b"
    assert any(event["event_type"] == "LEASE_EXPIRED_REQUEUED"
               for event in bus.delivery_events("consumer", first.message_id))


def test_expired_lease_at_attempt_limit_moves_to_dead_letter_queue():
    clock = FakeClock()
    bus = MessageBus(clock=clock)
    bus.subscribe("consumer", max_attempts=1)
    bus.publish(envelope(), idempotency_key="publish")
    bus.claim("consumer", worker_id="worker", lease_seconds=5)
    clock.set("2027-01-02T00:00:06Z")
    assert bus.claim("consumer", worker_id="next") == []
    assert len(bus.dead_letters("consumer")) == 1


def test_dead_letter_can_be_redriven_with_an_audit_reason():
    clock = FakeClock()
    bus = MessageBus(clock=clock)
    bus.subscribe("consumer", max_attempts=1)
    bus.publish(envelope(), idempotency_key="publish")
    delivery = bus.claim("consumer", worker_id="worker")[0]
    bus.reject("consumer", delivery.message_id, worker_id="worker",
               error="permanent failure")
    bus.redrive("consumer", delivery.message_id, reason="operator reviewed payload")
    redriven = bus.claim("consumer", worker_id="worker-2")[0]
    assert redriven.attempt_count == 1
    assert any(event["event_type"] == "DELIVERY_REDRIVEN"
               for event in bus.delivery_events("consumer", delivery.message_id))


def test_message_and_delivery_event_history_are_immutable():
    clock = FakeClock()
    bus = MessageBus(clock=clock)
    bus.subscribe("consumer")
    bus.publish(envelope(), idempotency_key="publish")
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        bus._db.execute("UPDATE bus_messages SET producer_id='tampered'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        bus._db.execute("DELETE FROM bus_delivery_events")


def test_bus_persists_messages_and_delivery_state_when_file_backed(tmp_path):
    path = str(tmp_path / "message-bus.sqlite")
    clock = FakeClock()
    first = MessageBus(path, clock=clock)
    first.subscribe("consumer")
    first.publish(envelope(), idempotency_key="publish")
    first.close()

    second = MessageBus(path, clock=clock)
    delivery = second.claim("consumer", worker_id="worker")[0]
    assert delivery.message_id == "event-1"
    assert delivery.attempt_count == 1
    second.close()


def test_bus_rejects_non_utc_clock_and_invalid_lease_parameters():
    invalid_clock = FakeClock("2027-01-02T00:00:00+05:00")
    bus = MessageBus(clock=invalid_clock)
    with pytest.raises(ValueError, match="bus clock"):
        bus.subscribe("consumer")
    valid_clock = FakeClock()
    bus = MessageBus(clock=valid_clock)
    bus.subscribe("consumer")
    with pytest.raises(ValueError):
        bus.claim("consumer", worker_id="worker", lease_seconds=0)


def test_subscription_filters_reject_single_string_values():
    bus = MessageBus(clock=FakeClock())
    with pytest.raises(ValueError, match="not a single string"):
        bus.subscribe("consumer", record_types="finding")
