"""Every Core pydantic model hides submitted input from its validation errors.

The guard walks every ``unifi_core`` module, so a new model that subclasses
``pydantic.BaseModel`` directly fails here instead of reaching a release.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from typing import Annotated, Literal
from uuid import UUID

import pytest
import unifi_core
from pydantic import BaseModel, Field, ValidationError
from unifi_core.core_model import CoreModel, describe_validation_failure, value_free_errors

SECRET = "Hunter2-credential-7f3a9c"


def _models_defined_in(package) -> list[type[BaseModel]]:
    found: dict[str, type[BaseModel]] = {}
    for info in pkgutil.walk_packages(package.__path__, f"{package.__name__}."):
        module = importlib.import_module(info.name)
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, BaseModel) and obj.__module__ == info.name:
                found[f"{obj.__module__}.{obj.__qualname__}"] = obj
    return list(found.values())


def test_every_core_model_inherits_core_model_and_hides_input():
    models = _models_defined_in(unifi_core)
    assert len(models) > 200  # the walk reached the product packages
    stray = sorted(
        f"{m.__module__}.{m.__qualname__}"
        for m in models
        if m is not CoreModel
        and (not issubclass(m, CoreModel) or m.model_config.get("hide_input_in_errors") is not True)
    )
    assert stray == [], f"Subclass unifi_core.core_model.CoreModel instead of pydantic.BaseModel: {stray}"


class _Probe(CoreModel):
    port: int
    kind: Annotated[_Alpha | _Beta, Field(discriminator="tag")] | None = None
    ident: UUID | None = None


class _Alpha(CoreModel):
    tag: Literal["alpha"]


class _Beta(CoreModel):
    tag: Literal["beta"]


_Probe.model_rebuild()


def _fail(**fields) -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        _Probe(**fields)
    return caught.value


def test_core_model_validation_error_text_omits_the_input():
    error = _fail(port=SECRET)
    assert SECRET not in str(error)
    assert SECRET not in repr(error)
    assert "port" in str(error)


@pytest.mark.parametrize(
    "fields",
    [{"port": SECRET}, {"port": 1, "kind": {"tag": SECRET}}, {"port": 1, "ident": SECRET}],
    ids=["int-parsing", "union-tag", "uuid-parsing"],
)
def test_formatters_name_field_and_problem_never_the_value(fields):
    error = _fail(**fields)
    described = describe_validation_failure(error)
    listed = value_free_errors(error)
    assert SECRET not in described
    assert SECRET not in repr(listed)
    assert all(set(item) == {"type", "loc", "msg"} for item in listed)
    assert listed[0]["loc"][0] in described


def test_uuid_parsing_quotes_no_character_of_the_input():
    assert describe_validation_failure(_fail(port=1, ident=SECRET)) == "ident: Input should be a valid UUID"


def test_union_tag_names_the_expected_tags():
    described = describe_validation_failure(_fail(port=1, kind={"tag": SECRET}))
    assert described.startswith("kind: Input tag does not match any of the expected tags:")
    assert "'alpha'" in described and "'beta'" in described


def test_formatters_accept_an_errors_list_with_input_and_context():
    listed = _fail(port=1, kind={"tag": SECRET}).errors()  # as FastAPI hands them over
    assert SECRET in repr(listed)
    assert SECRET not in repr(value_free_errors(listed))
    assert SECRET not in describe_validation_failure(listed)


def test_value_error_prefix_is_dropped_from_the_description():
    error = ValidationError.from_exception_data(
        "M", [{"type": "value_error", "loc": ("netmask",), "input": SECRET, "ctx": {"error": "not a netmask"}}]
    )
    assert describe_validation_failure(error) == "netmask: not a netmask"
