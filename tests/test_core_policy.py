from atl_core.policy import ActionClass, AuthorizationPolicy

def test_research_and_simulation_are_allowed_by_default():
    policy = AuthorizationPolicy()
    assert policy.authorize(ActionClass.RESEARCH).allowed
    assert policy.authorize(ActionClass.SIMULATION).allowed

def test_external_read_requires_explicit_source_approval_and_policy_enablement():
    policy = AuthorizationPolicy()
    assert not policy.authorize(ActionClass.EXTERNAL_READ, source_approved_for_use=True).allowed
    enabled = AuthorizationPolicy(allow_external_read=True)
    assert not enabled.authorize(ActionClass.EXTERNAL_READ).allowed
    assert enabled.authorize(ActionClass.EXTERNAL_READ, source_approved_for_use=True).allowed

def test_external_writes_and_execution_are_hard_disabled():
    policy = AuthorizationPolicy()
    assert not policy.authorize(ActionClass.EXTERNAL_WRITE, human_approval=True).allowed
    assert not policy.authorize(ActionClass.EXECUTION, human_approval=True).allowed
