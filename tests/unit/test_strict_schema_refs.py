"""Owner, 2026-11-26: OpenAI's strict schemas allow nothing beside a `$ref`. A field holding a
nested model with a description (`ConfirmedPin.source`) made OpenAI and Azure refuse every
delay decision ("$ref cannot have keywords {'description'}"). Every coordination schema, as
sent, must keep each reference bare."""

import inspect

from pydantic import BaseModel

from wasel_core.coordination.investigation import actions, agent, base
from wasel_runtime.geography.openrouter import strict_schema


def _bad_refs(value, path="$"):
    if isinstance(value, list):
        return [p for n, v in enumerate(value) for p in _bad_refs(v, f"{path}[{n}]")]
    if not isinstance(value, dict):
        return []
    found = [path] if "$ref" in value and len(value) > 1 else []
    return found + [p for k, v in value.items() for p in _bad_refs(v, f"{path}.{k}")]


def _models():
    for module in (actions, agent, base):
        for _, item in inspect.getmembers(module, inspect.isclass):
            if issubclass(item, BaseModel) and item.__module__ == module.__name__:
                yield item


def test_strict_schema_keeps_a_reference_bare():
    schema = {"properties": {"source": {"$ref": "#/$defs/Quote", "description": "why"}}}
    assert strict_schema(schema)["properties"]["source"] == {"$ref": "#/$defs/Quote"}


def test_no_coordination_schema_sends_words_beside_a_reference():
    checked = 0
    for model in _models():
        for raw in (model.model_json_schema(), actions.json_schema(model)):
            assert _bad_refs(strict_schema(raw)) == [], model.__name__
        checked += 1
    assert checked > 10
    assert _bad_refs(actions.json_schema(actions.ConfirmedPin)) != []  # the case it guards
