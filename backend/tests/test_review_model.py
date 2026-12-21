from finintel.ai.prompt_admin import same_review_model


def test_only_manual_input_length_can_change() -> None:
    base = dict(selection="manual", input_chars=30, model_id="flash", policy_revision=2)
    changed = dict(base, input_chars=57)
    assert same_review_model(base, changed)
    assert same_review_model({}, {})
    for field in ("model_id", "policy_revision", "config_version", "price", "timeout_seconds"):
        assert not same_review_model(base, {**changed, field: "other"})
    for invalid in (None, False, -1, "12"):
        assert not same_review_model(base, dict(changed, input_chars=invalid))
    for mode in ("fixed", "conditional"):
        assert not same_review_model(dict(base, selection=mode), dict(changed, selection=mode))
