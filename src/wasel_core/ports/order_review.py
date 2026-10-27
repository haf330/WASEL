"""Atomic latest-review persistence; workflow owns effects and check freshness."""

from typing import Protocol

from wasel_core.domain.order_review import OrderReview, ReviewKey


class OrderReviewStore(Protocol):
    def create(self, review: OrderReview) -> OrderReview: ...
    def load(self, key: ReviewKey) -> OrderReview: ...
    def replace(self, review: OrderReview, *, expected_revision: int) -> OrderReview: ...
