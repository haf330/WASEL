"""Composition of fake capabilities behind the company ports, including pickup and steps."""

import asyncio

from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.domain.coordination import CancellationRejectionsRequest
from wasel_core.domain.coordination_reads import (
    ActiveCoordinationOrdersRequest,
    DelayEventsRequest,
)
from wasel_core.domain.creation import CompanyOrderCreationRequest
from wasel_core.domain.logistics import CompanyOrderReadRequest
from wasel_core.domain.lookup import CompanyOrderLookupRequest
from wasel_core.domain.order_change import (
    CompanyOrderChangeLookupRequest,
    CompanyOrderChangeRequest,
    OpenOrdersRequest,
)
from wasel_core.domain.pickup import PickupReadRequest
from wasel_core.domain.records import utc_now
from wasel_core.domain.validation import CompanyOrderValidationRequest
from wasel_core.memory.errors import MemoryFailure
from wasel_runtime.simulator.accounts import SimulatedAccounts
from wasel_runtime.simulator.change import SimulatedOrderChange
from wasel_runtime.simulator.coordination import SimulatedCoordination
from wasel_runtime.simulator.creation import SimulatedCreation
from wasel_runtime.simulator.fixtures import load_catalogs
from wasel_runtime.simulator.lookup import SimulatedLookup
from wasel_runtime.simulator.pickup import SimulatedPickup
from wasel_runtime.simulator.state import SimulatorState
from wasel_runtime.simulator.validation import SimulatedValidation


class SimulatedCompany:
    def __init__(self, settings, *, scenario=None, catalogs=None):
        settings.require_simulator()
        self.settings = settings
        self.catalogs = catalogs or load_catalogs(settings)
        accounts, self.scenarios = self.catalogs
        self.scenario = self.scenarios.get(scenario)
        self.state = SimulatorState(settings.simulator_database)
        self.accounts = SimulatedAccounts(accounts, self.state, settings.defaults)
        self.validation = SimulatedValidation(self.accounts, self.state)
        self.creation = SimulatedCreation(self.accounts, self.state)
        self.lookup = SimulatedLookup(self.accounts, self.state)
        self.pickup = SimulatedPickup(self.accounts, self.state)
        self.coordination = SimulatedCoordination(self.accounts, self.state)
        self.changes = SimulatedOrderChange(self.accounts, self.state)

    def for_scenario(self, name=None):
        return SimulatedCompany(self.settings, scenario=name, catalogs=self.catalogs)

    async def resolve_account_context(self, request):
        request = AccountContextRequest.model_validate_json(request.model_dump_json())
        return await asyncio.to_thread(self.accounts.resolve, request, self.scenario)

    async def validate_order(self, request):
        request = CompanyOrderValidationRequest.model_validate_json(request.model_dump_json())
        return await asyncio.to_thread(self.validation.validate, request, self.scenario)

    async def create_order(self, request):
        request = CompanyOrderCreationRequest.model_validate_json(request.model_dump_json())
        try:
            return await asyncio.to_thread(self.creation.create, request, self.scenario)
        except MemoryFailure:
            return self.creation.report(
                request, "unknown", reason="Synthetic state commitment uncertain"
            )

    async def lookup_order(self, request):
        request = CompanyOrderLookupRequest.model_validate_json(request.model_dump_json())
        return await asyncio.to_thread(self.lookup.lookup, request, self.scenario)

    async def read_pickup_profile(self, request):
        request = PickupReadRequest.model_validate_json(request.model_dump_json())
        return await asyncio.to_thread(self.pickup.profile, request, self.scenario)

    async def list_orders_awaiting_pickup(self, request):
        request = PickupReadRequest.model_validate_json(request.model_dump_json())
        return await asyncio.to_thread(self.pickup.awaiting, request, self.scenario)

    async def read_order_history(self, request):
        request = CompanyOrderReadRequest.model_validate_json(request.model_dump_json())
        return await asyncio.to_thread(self.coordination.history, request, self.scenario)

    async def read_order_details(self, request):
        request = CompanyOrderReadRequest.model_validate_json(request.model_dump_json())
        return await asyncio.to_thread(self.coordination.details, request, self.scenario)

    async def list_cancellation_rejections(self, request):
        request = CancellationRejectionsRequest.model_validate_json(request.model_dump_json())
        return await asyncio.to_thread(self.coordination.rejections, request, self.scenario)

    async def list_delay_events(self, request):
        request = DelayEventsRequest.model_validate_json(request.model_dump_json())
        return await asyncio.to_thread(self.coordination.delays, request, self.scenario)

    async def list_active_coordination_orders(self, request):
        request = ActiveCoordinationOrdersRequest.model_validate_json(request.model_dump_json())
        return await asyncio.to_thread(self.coordination.active_orders, request, self.scenario)

    async def list_open_orders(self, request):
        request = OpenOrdersRequest.model_validate_json(request.model_dump_json())
        return await asyncio.to_thread(self.changes.open_orders, request, self.scenario)

    async def change_order(self, request):
        request = CompanyOrderChangeRequest.model_validate_json(request.model_dump_json())
        try:
            return await asyncio.to_thread(self.changes.change, request, self.scenario)
        except MemoryFailure:
            return self.changes.report(
                request, "unknown", utc_now(), reason="Synthetic state commitment uncertain"
            )

    async def lookup_change(self, request):
        request = CompanyOrderChangeLookupRequest.model_validate_json(request.model_dump_json())
        return await asyncio.to_thread(self.changes.lookup, request, self.scenario)
