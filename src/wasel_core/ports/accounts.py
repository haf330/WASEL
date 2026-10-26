"""The account-context slice of the company integration, without an adapter."""

from typing import Protocol

from wasel_core.domain.accounts import AccountContextRequest, AccountContextResult


class AccountContextPort(Protocol):
    async def resolve_account_context(self, request: AccountContextRequest) -> AccountContextResult:
        """Establish operation-start context through this deployment's integration.

        Call from trusted integration/workflow code, not as an LLM identity tool.
        Website identity, permissions, and merchant selection are company-owned;
        consume the verified backend handoff without another login or selection.
        The integration keeps credentials and login/session renewal private.

        For WhatsApp, establish company-backed identity. With no requested
        merchant: automatically resolve exactly one authorized merchant, return
        choices for several, or access_denied for none. For an explicit merchant:
        check that exact choice using current company access, including after a
        menu selection. Do not silently substitute another merchant or disclose
        unauthorized merchants. Return ready only for the requested merchant.

        Unrecognized sender means lookup succeeded but no account was found.
        Access denied includes a disabled account or denied merchant selection.
        Distinguish temporary lookup failure from invalid/incomplete company
        data. Do not return ready if required settings could not be retrieved.
        Prefer merchant defaults to company configuration only when genuinely
        present; invalid values must not trigger a fallback. Defaults belong to
        the selected merchant, not the staff actor.

        Adapters own brief, bounded retries of temporary account-lookup failures,
        then return temporarily_unavailable. Limits/timing depend on the future
        company contract; this interface performs no retries. Do not map every
        programming exception to an expected integration failure or suppress
        cancellation. One call may require several company requests.

        Reuse ready context during an operation, not indefinitely. Actual company
        actions must enforce current authorization through the supported company
        mechanism. No profile persistence, menu delivery, order creation, or
        merchant-policy database is part of this method.
        """
        ...
