"""Complete transient intake inputs, without parsing or a persisted batch entity."""

from typing import Annotated, Self

from pydantic import Field, model_validator

from wasel_core.domain.models import CanonicalOrderDraft
from wasel_core.domain.records import Record


class SingleOrderInput(Record):
    order: CanonicalOrderDraft


class BatchOrderInput(Record):
    orders: Annotated[tuple[CanonicalOrderDraft, ...], Field(min_length=1, max_length=10)]

    @model_validator(mode="after")
    def check_scope(self) -> Self:
        if len({order.draft_id for order in self.orders}) != len(self.orders):
            raise ValueError("duplicate draft IDs are not allowed")
        scopes = {
            (order.merchant_id, order.created_by, order.source_channel, order.entry_mode)
            for order in self.orders
        }
        if len(scopes) != 1:
            raise ValueError("batch requires one merchant, actor, channel and entry mode")
        return self
