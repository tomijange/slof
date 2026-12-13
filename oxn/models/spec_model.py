"""
The base of every section of the experiment spec, and the validator that turns `- key: {...}` list entries into models
"""

from typing import Any, Callable

from pydantic import BaseModel, ConfigDict


def flatten_entry(key_field: str) -> Callable[[Any], Any]:
    """Build a validator that turns a `- key: {...}` list entry of the spec into `{key_field: key, ...}`"""

    def flatten(entry: Any) -> Any:
        if not isinstance(entry, dict):
            return entry
        if len(entry) != 1:
            raise ValueError(f"Expected a single key, got {list(entry)}")
        key, description = next(iter(entry.items()))
        if not isinstance(description, dict) or key_field in description:
            raise ValueError(f"Expected a mapping without the key {key_field} below {key}")
        return {key_field: key, **description}

    return flatten


class SpecModel(BaseModel):
    """Base class of all spec sections. Unknown keys are errors, so typos don't get silently ignored."""

    # the docstrings of fields become their descriptions in the JSON schema
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)
