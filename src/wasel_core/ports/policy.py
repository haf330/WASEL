"""An immutable startup policy snapshot, separate from company-owned merchant restrictions."""

from typing import Protocol

from wasel_core.domain.policy import CompanyPolicy


class PolicyPort(Protocol):
    def get_policy(self) -> CompanyPolicy: ...
