"""Latest complete-case storage contracts; no database or recovery execution."""

import hashlib
import json
from typing import Annotated, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from wasel_core.domain.cases import OrderCaseFile
from wasel_core.domain.enums import OrderCaseLoadStatus, OrderCaseWriteStatus


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("text must not be blank")
    return value


_Text = Annotated[str, Field(min_length=1), AfterValidator(_not_blank)]
_Revision = Annotated[int, Field(strict=True, gt=0)]
_Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def _fingerprint(operation: str, request: dict[str, object]) -> str:
    payload = {"version": 1, "operation": operation, "request": request}
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class OrderCaseKey(_Record):
    """Draft identity within a supplied merchant scope, not proof of authority."""

    draft_id: UUID
    merchant_id: _Text

    @classmethod
    def for_case(cls, case: OrderCaseFile) -> Self:
        return cls(draft_id=case.draft_id, merchant_id=case.order.merchant_id)


class StoredOrderCase(_Record):
    """Latest existing case plus storage metadata, without changing its schema.

    Revisions begin at one and increase by one for each successful replacement.
    They detect stale writes, not business approval, dispatch or company truth.
    There is no historical read, new case ID, persisted batch or audit record.
    """

    case: OrderCaseFile
    revision: _Revision

    @property
    def key(self) -> OrderCaseKey:
        return OrderCaseKey.for_case(self.case)


class OrderCaseReplacement(_Record):
    """Validated replacement and revision read by the caller; no blind upsert."""

    case: OrderCaseFile
    expected_revision: _Revision

    @property
    def key(self) -> OrderCaseKey:
        return OrderCaseKey.for_case(self.case)

    def fingerprint(self) -> str:
        """Bind exact replacement inputs and revision, not authorization."""
        return _fingerprint("replace", self.model_dump(mode="json"))


class OrderCaseLoadResult(_Record):
    """Scoped latest-case read; only found exposes a case and its revision.

    Not-found means absent within the supplied scope, never proof that no
    company order exists. Failures disclose no stored case or current revision.
    Reasons must be safe; validation cannot establish that arbitrary text is safe.
    """

    key: OrderCaseKey
    status: OrderCaseLoadStatus
    stored: StoredOrderCase | None = None
    reason: _Text | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.status == OrderCaseLoadStatus.FOUND:
            if self.stored is None or self.reason is not None:
                raise ValueError("found requires stored only, without a reason")
            if self.stored.key != self.key:
                raise ValueError("stored case must match the result key and merchant scope")
        elif self.stored is not None or self.reason is None:
            raise ValueError("non-found outcome requires a reason and no stored case")
        return self

    def matches_key(self, key: OrderCaseKey) -> bool:
        return self.key == key


class OrderCaseWriteResult(_Record):
    """One create/replace acknowledgment, separate from company submission.

    Saved includes the exact case and new revision; all other outcomes include
    only the requested key, input fingerprint and safe reason. Unknown means a
    write may have committed: do not report definite failure or blindly repeat it. A later
    read can inform handling, but is not by itself proof of which write ran.
    Supplied consistency checks do not establish actual storage atomicity.
    """

    key: OrderCaseKey
    input_fingerprint: _Fingerprint
    status: OrderCaseWriteStatus
    stored: StoredOrderCase | None = None
    reason: _Text | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.status == OrderCaseWriteStatus.SAVED:
            if self.stored is None or self.reason is not None:
                raise ValueError("saved requires stored only, without a reason")
            if self.stored.key != self.key:
                raise ValueError("stored case must match the result key and merchant scope")
        elif self.stored is not None or self.reason is None:
            raise ValueError("non-saved outcome requires a reason and no stored case")
        return self

    @staticmethod
    def fingerprint_for_create(case: OrderCaseFile) -> str:
        """Bind all exact case inputs and operation kind, not external truth."""
        return _fingerprint("create", case.model_dump(mode="json"))

    def matches_create(self, case: OrderCaseFile) -> bool:
        """Check operation, identity and exact saved content, not storage truth."""
        return (
            self.key == OrderCaseKey.for_case(case)
            and self.input_fingerprint == self.fingerprint_for_create(case)
            and self.status
            not in (OrderCaseWriteStatus.NOT_FOUND, OrderCaseWriteStatus.REVISION_CONFLICT)
            and (
                self.stored is None
                or (
                    self.stored.revision == 1
                    and self.stored.case.model_dump_json() == case.model_dump_json()
                )
            )
        )

    def matches_replacement(self, request: OrderCaseReplacement) -> bool:
        """Check scope, exact content and next revision; no transition approval."""
        return (
            self.key == request.key
            and self.input_fingerprint == request.fingerprint()
            and self.status != OrderCaseWriteStatus.ALREADY_EXISTS
            and (
                self.stored is None
                or (
                    self.stored.revision == request.expected_revision + 1
                    and self.stored.case.model_dump_json() == request.case.model_dump_json()
                )
            )
        )
