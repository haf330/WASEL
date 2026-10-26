"""Fake account lookup and current access checks, separate from order operations."""

from wasel_core.domain.accounts import (
    AccountContext,
    AccountContextRequest,
    AccountContextResult,
    AccountOrderDefaults,
    MerchantChoice,
)


class SimulatedAccounts:
    def __init__(self, catalog, state, deployment_defaults):
        self.catalog = catalog
        self.state = state
        self.deployment_defaults = deployment_defaults

    def permitted(self, account, con=None):
        override = self.state.permissions(account.actor_id, con)
        enabled = override["enabled"] if override is not None else account.enabled
        return (
            tuple(override["merchant_ids"] if override else account.merchant_ids) if enabled else ()
        )

    def allows(self, context, con=None):
        for account in self.catalog.accounts:
            if account.actor_id == context.actor_id and account.entry_mode == context.entry_mode:
                return context.merchant_id in self.permitted(account, con)
        return False

    def set_permissions(self, actor, merchant_ids, enabled):
        if actor not in {a.actor_id for a in self.catalog.accounts}:
            raise ValueError("unknown synthetic actor")
        if len(merchant_ids) != len(set(merchant_ids)) or not set(merchant_ids).issubset(
            {m.merchant_id for m in self.catalog.merchants}
        ):
            raise ValueError("invalid synthetic merchant permission")
        if type(enabled) is not bool:
            raise ValueError("enabled must be a Boolean")
        self.state.set_permissions(actor, tuple(merchant_ids), enabled)

    def resolve(self, request: AccountContextRequest, scenario) -> AccountContextResult:
        if scenario.availability != "available":
            status = (
                "temporarily_unavailable"
                if scenario.availability == "unavailable"
                else "invalid_company_data"
            )
            return AccountContextResult(
                status=status, reason="Synthetic account dependency failure"
            )
        account = next(
            (a for a in self.catalog.accounts if a.actor_reference == request.actor_reference), None
        )
        if account is None:
            return AccountContextResult(
                status="unrecognized_sender", reason="Synthetic sender not found"
            )
        permitted = self.permitted(account)
        merchants = [m for m in self.catalog.merchants if m.merchant_id in permitted]
        if request.merchant_id is not None:
            merchants = [m for m in merchants if m.merchant_id == request.merchant_id]
        if not merchants:
            return AccountContextResult(
                status="access_denied", reason="Synthetic account has no selected access"
            )
        if len(merchants) > 1:
            return AccountContextResult(
                status="merchant_selection_required",
                merchants=tuple(
                    MerchantChoice(merchant_id=m.merchant_id, display_name=m.display_name)
                    for m in merchants
                ),
            )
        merchant = merchants[0]
        values = {}
        for name in ("currency", "phone_region", "delivery_country"):
            supplied = getattr(merchant.defaults, name)
            values[name] = (
                supplied if supplied is not None else getattr(self.deployment_defaults, name)
            )
            values[f"{name}_source"] = (
                "merchant"
                if supplied is not None
                else getattr(self.deployment_defaults, f"{name}_source")
            )
        return AccountContextResult(
            status="ready",
            context=AccountContext(
                actor_id=account.actor_id,
                merchant_id=merchant.merchant_id,
                merchant_name=merchant.display_name,
                entry_mode=account.entry_mode,
                defaults=AccountOrderDefaults(**values),
                checked_at=self.state.now(),
            ),
        )
