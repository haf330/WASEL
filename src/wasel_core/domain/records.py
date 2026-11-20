"""Common validation for new foundation records; no I/O or authority checks."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field


def not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("text must not be blank")
    return value


Text = Annotated[str, Field(min_length=1), AfterValidator(not_blank)]
Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Timestamp = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(UTC))]


class FrozenRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class Record(FrozenRecord):
    def fingerprint(self) -> str:
        payload = {
            "version": 1,
            "record": type(self).__name__,
            "input": self.model_dump(mode="json"),
        }
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()


def utc_now() -> datetime:
    return datetime.now(UTC)
