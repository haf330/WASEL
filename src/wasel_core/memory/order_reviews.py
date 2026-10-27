"""Durable synthetic review state, with atomic revisions and metadata audit."""

from wasel_core.domain.memory import AuditEntry
from wasel_core.domain.order_review import OrderReview, ReviewKey
from wasel_core.memory.cases import insert_audit
from wasel_core.memory.database import (
    InvalidMemory,
    MemoryConflict,
    MemoryNotFound,
    SQLiteDatabase,
)
from wasel_core.memory.operations import decode


class SQLiteOrderReviews:
    def __init__(self, database: SQLiteDatabase, *, actor_reference="storage:unattributed"):
        self.database = database
        self.actor_reference = actor_reference

    def _load(self, con, key):
        row = con.execute(
            "SELECT revision,payload FROM order_reviews WHERE draft_id=? AND merchant_id=?",
            (str(key.draft_id), key.merchant_id),
        ).fetchone()
        if row is None:
            raise MemoryNotFound("review absent in supplied merchant scope")
        review = decode(OrderReview, row["payload"])
        if review.key != key or review.revision != row["revision"]:
            raise InvalidMemory("stored review identity/revision mismatch")
        return review

    def load(self, key: ReviewKey) -> OrderReview:
        key = ReviewKey.model_validate_json(key.model_dump_json())
        with self.database.transaction() as con:
            return self._load(con, key)

    def _audit(self, con, review):
        insert_audit(
            con,
            AuditEntry(
                merchant_id=review.key.merchant_id,
                actor_reference=self.actor_reference,
                action="review.saved",
                subject_reference=str(review.key.draft_id),
                outcome="checks_invalid" if review.checks is None else "saved",
            ),
        )

    def create(self, review: OrderReview) -> OrderReview:
        review = OrderReview.model_validate_json(review.model_dump_json())
        if review.revision != 1:
            raise ValueError("new review starts at revision one")
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO order_reviews VALUES (?,?,?,?)",
                (
                    str(review.key.draft_id),
                    review.key.merchant_id,
                    review.revision,
                    review.model_dump_json(),
                ),
            )
            self._audit(con, review)
        return review

    def replace(self, review: OrderReview, *, expected_revision: int) -> OrderReview:
        review = OrderReview.model_validate_json(review.model_dump_json())
        if type(expected_revision) is not int or review.revision != expected_revision + 1:
            raise ValueError("replacement requires the next integer revision")
        with self.database.transaction(write=True) as con:
            current = self._load(con, review.key)
            if current.revision != expected_revision:
                raise MemoryConflict("review changed; reload before another action")
            con.execute(
                "UPDATE order_reviews SET revision=?,payload=? WHERE draft_id=? AND merchant_id=?",
                (
                    review.revision,
                    review.model_dump_json(),
                    str(review.key.draft_id),
                    review.key.merchant_id,
                ),
            )
            self._audit(con, review)
        return review
