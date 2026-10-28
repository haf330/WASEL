"""Process-memory review store for invented-data development; never durable."""

from threading import RLock

from wasel_core.domain.order_review import OrderReview
from wasel_core.memory.database import MemoryConflict, MemoryNotFound


class TransientOrderReviews:
    def __init__(self):
        self._rows = {}
        self._lock = RLock()

    @staticmethod
    def _copy(review):
        return OrderReview.model_validate_json(review.model_dump_json())

    def create(self, review):
        review = self._copy(review)
        key = (review.key.merchant_id, review.key.draft_id)
        with self._lock:
            if any(existing[1] == key[1] for existing in self._rows) or review.revision != 1:
                raise MemoryConflict("Review already exists or initial revision is invalid")
            self._rows[key] = review
            return self._copy(review)

    def load(self, key):
        with self._lock:
            row = self._rows.get((key.merchant_id, key.draft_id))
            if row is None:
                raise MemoryNotFound("Review not found")
            return self._copy(row)

    def replace(self, review, *, expected_revision):
        review = self._copy(review)
        with self._lock:
            current = self.load(review.key)
            if current.revision != expected_revision or review.revision != expected_revision + 1:
                raise MemoryConflict("Review revision changed")
            if (
                review.recipient != current.recipient
                or review.conversation_id != current.conversation_id
            ):
                raise MemoryConflict("Review identity changed")
            self._rows[(review.key.merchant_id, review.key.draft_id)] = review
            return self._copy(review)
