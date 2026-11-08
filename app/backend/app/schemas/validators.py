"""Shared validation for partial-update (PATCH) schemas."""
from pydantic import BaseModel


def reject_explicit_nulls(model: BaseModel, fields: tuple[str, ...]) -> BaseModel:
    """In a PATCH body every field is optional, but sending `null` for a column
    that cannot be empty must be a 422, not a database error (500). Call from a
    model_validator(mode="after"); omitted fields are not in model_fields_set."""
    for name in fields:
        if name in model.model_fields_set and getattr(model, name) is None:
            raise ValueError(f"'{name}' boş bırakılamaz.")
    return model
