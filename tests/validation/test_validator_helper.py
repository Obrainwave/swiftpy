from __future__ import annotations

from types import MappingProxyType
from typing import Any

import pytest

from swiftpy import ValidationResult, Validator, helpers, validator
from swiftpy.helpers import helper as helper_module
from swiftpy.http.request import Request
from swiftpy.validation import ValidationException
from swiftpy.validation import validator as validator_fn
from swiftpy.validation.rules.registry import RuleRegistry


def test_validator_helper_exports_identity() -> None:
    assert validator is validator_fn
    assert helpers.validator is validator_fn
    assert helper_module.validator is validator_fn


@pytest.mark.asyncio
async def test_validator_helper_builds_validator_with_messages_and_options() -> None:
    data = {"email": "invalid", "name": "Jo"}
    rules = {"email": "required|email", "name": "required|str|min:3"}
    messages = {
        "email.email": "Custom email error.",
        "name.min": "Name is too short.",
    }

    inst = validator(data, rules, messages)
    assert isinstance(inst, Validator)

    result = await inst.validate()
    assert isinstance(result, ValidationResult)
    assert result.fails() is True
    assert result.passes() is False
    assert result.errors == {
        "email": ["Custom email error."],
        "name": ["Name is too short."],
    }

    # stop_on_first_error=True stops at the first error
    fast_inst = validator(data, rules, messages, stop_on_first_error=True)
    fast_result = await fast_inst.validate()
    assert fast_result.fails() is True
    assert len(fast_result.errors) == 1
    with pytest.raises(ValidationException):
        fast_result.raise_if_failed()


@pytest.mark.asyncio
async def test_validator_helper_accepts_non_dict_mapping_and_custom_registry() -> None:
    class _EvenRule:
        rule_name = "even"
        message = "Must be even."

        def passes(self, _field: str, value: Any) -> bool:
            return isinstance(value, int) and not isinstance(value, bool) and value % 2 == 0

    registry = RuleRegistry()
    registry.register("even", _EvenRule)

    proxy_data = MappingProxyType({"count": 4})
    res_ok = await validator(proxy_data, {"count": "required|even"}, registry=registry).validate()
    assert res_ok.passes() is True
    assert res_ok.validated().count == 4

    res_bad = await validator({"count": 3}, {"count": "required|even"}, registry=registry).validate()
    assert res_bad.fails() is True
    assert res_bad.errors == {"count": ["Must be even."]}


@pytest.mark.asyncio
async def test_validator_helper_rejects_request_and_non_mapping_rules() -> None:
    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    req = Request({"type": "http", "method": "POST", "path": "/", "headers": []}, receive)

    with pytest.raises(TypeError, match="validate\\(request"):
        validator(req, {"name": "required"})

    bad_rules: Any = ["required"]
    with pytest.raises(TypeError, match="Mapping"):
        validator({"name": "Ada"}, bad_rules)

    # Non-mapping scalar payload flows cleanly to Validator's structured invalid-body result
    scalar_res = await validator("not-a-dict", {"name": "required"}).validate()
    assert scalar_res.fails() is True
    assert "body" in scalar_res.errors


@pytest.mark.asyncio
async def test_validator_helper_empty_inputs_isolation_and_factory_validation() -> None:
    # Empty data and empty rules behavior
    empty_fail = await validator({}, {"name": "required"}).validate()
    assert empty_fail.fails() is True
    empty_pass = await validator({}, {"name": "nullable|str"}).validate()
    assert empty_pass.passes() is True
    empty_rules = await validator({"extra": "ignored"}, {}).validate()
    assert empty_rules.passes() is True
    assert dict(empty_rules.validated()) == {}

    # validated() excludes unvalidated fields
    mixed = {"email": "ada@example.com", "is_admin": True}
    mixed_res = await validator(mixed, {"email": "required|email"}).validate()
    assert mixed_res.passes() is True
    assert dict(mixed_res.validated()) == {"email": "ada@example.com"}

    # Repeated calls return independent Validator instances without sharing mutated top-level dicts
    source_data = {"name": "Ada"}
    v1 = validator(source_data, {"name": "required"})
    source_data["name"] = "Grace"
    v2 = validator(source_data, {"name": "required"})
    assert v1 is not v2
    r1 = await v1.validate()
    r2 = await v2.validate()
    assert r1.validated().name == "Ada"
    assert r2.validated().name == "Grace"

    # Custom RuleRegistry stays isolated from default registry
    class _PositiveOnlyRule:
        rule_name = "positive_only_iso"
        message = "Must be positive."

        def passes(self, _field: str, value: Any) -> bool:
            return isinstance(value, int) and value > 0

    isolated_reg = RuleRegistry()
    isolated_reg.register("positive_only_iso", _PositiveOnlyRule)
    ok_custom = await validator(
        {"n": 5}, {"n": "required|positive_only_iso"}, registry=isolated_reg
    ).validate()
    assert ok_custom.passes() is True
    with pytest.raises(ValueError, match="Unknown validation rule 'positive_only_iso'"):
        await validator({"n": 5}, {"n": "required|positive_only_iso"}).validate()

    # Invalid messages, registry, and stop_on_first_error types fail fast with TypeError
    bad_msgs: Any = ["email.email"]
    with pytest.raises(TypeError, match="messages"):
        validator({"email": "a@b.com"}, {"email": "required"}, bad_msgs)
    bad_reg: Any = "not-a-registry"
    with pytest.raises(TypeError, match="RuleRegistry"):
        validator({"email": "a@b.com"}, {"email": "required"}, registry=bad_reg)
    bad_flag: Any = 1
    with pytest.raises(TypeError, match="bool"):
        validator({"email": "a@b.com"}, {"email": "required"}, stop_on_first_error=bad_flag)
