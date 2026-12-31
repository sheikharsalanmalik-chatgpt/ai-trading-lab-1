import pytest
from atl_core.registry import (
    AccessMode, CostStatus, PermissionStatus, SourceLifecycle, SourceRecord, SourceType,
)

def source(**overrides):
    values = dict(source_id="src-1", source_name="Example Exchange", operator="Example",
        source_type=SourceType.EXCHANGE, canonical_url="https://example.com/api",
        coverage=("spot",), data_classes=("ohlcv", "order_book"), access_mode=AccessMode.PUBLIC,
        permission_status=PermissionStatus.PERMITTED, cost_status=CostStatus.FREE,
        lifecycle_status=SourceLifecycle.ACTIVE, permitted_uses=("research",),
        adapter_id="example-adapter", adapter_version="1.0.0")
    values.update(overrides)
    return SourceRecord(**values)

def test_active_source_requires_permission_and_adapter_identity():
    with pytest.raises(ValueError, match="PERMITTED"):
        source(permission_status=PermissionStatus.NOT_REVIEWED)
    with pytest.raises(ValueError, match="adapter"):
        source(adapter_version=None)

def test_source_must_be_approved_for_specific_data_class_and_use():
    record = source()
    assert record.permits(data_class="ohlcv", intended_use="research")
    assert not record.permits(data_class="fundamentals", intended_use="research")
    assert not record.permits(data_class="ohlcv", intended_use="execution")

def test_unreviewed_or_suspended_source_never_passes_use_gate():
    record = source(lifecycle_status=SourceLifecycle.SUSPENDED)
    assert not record.permits(data_class="ohlcv", intended_use="research")

def test_invalid_source_url_is_rejected():
    with pytest.raises(ValueError, match="HTTP"):
        source(canonical_url="file:///tmp/data")

def test_paid_source_requires_separate_cost_approval():
    record = source(cost_status=CostStatus.PAID)
    assert not record.permits(data_class="ohlcv", intended_use="research")
    approved = source(cost_status=CostStatus.PAID, cost_approved=True)
    assert approved.permits(data_class="ohlcv", intended_use="research")

def test_registry_rejects_untyped_enum_values():
    with pytest.raises(ValueError, match="source_type"):
        source(source_type="EXCHANGE")
