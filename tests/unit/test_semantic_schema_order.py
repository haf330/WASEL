"""SV43: the review writes each entry's explanation before its verdict, so the verdict follows
the reasoning. Structured output is generated in the schema's property order."""

from wasel_core.intake.semantic import audit_schema


def entry_properties(node):
    if isinstance(node, dict):
        properties = node.get("properties", {})
        if "verdict" in properties:
            return list(properties)
        for value in node.values():
            found = entry_properties(value)
            if found:
                return found
    if isinstance(node, list):
        for value in node:
            found = entry_properties(value)
            if found:
                return found
    return None


def test_the_explanation_comes_before_the_verdict():
    for strict in (False, True):
        names = entry_properties(audit_schema(strict_objects=strict))
        assert names.index("explanation") < names.index("verdict") == len(names) - 1
