"""Coordination's side of the front door (CR-1): whether a person has open cases, whether a
reply points at one of coordination's messages, and handing the message to `receive`."""

from wasel_core.domain.coordination import OutboundMessage
from wasel_core.domain.messaging import MessageRecipient


class CoordinationFrontEntry:
    def __init__(self, coordinator, *, submit_wakes=None) -> None:
        self.coordinator = coordinator
        self.submit_wakes = submit_wakes

    def has_open_cases(self, person: MessageRecipient) -> bool:
        thread = self.coordinator.store.find_thread(person)
        return bool(thread and self.coordinator.store.open_cases_for_thread(thread.thread_id))

    def owns_message(self, person: MessageRecipient, provider_reference: str) -> bool:
        thread = self.coordinator.store.find_thread(person)
        if thread is None:
            return False
        return any(
            isinstance(m, OutboundMessage)
            and m.send_result is not None
            and m.send_result.provider_reference == provider_reference
            for m in self.coordinator.store.thread_messages(thread.thread_id)
        )

    def count_open_cases(self, person: MessageRecipient) -> int:
        thread = self.coordinator.store.find_thread(person)
        return len(self.coordinator.store.open_cases_for_thread(thread.thread_id)) if thread else 0

    def restart_silence(self, person: MessageRecipient) -> int:
        return self.coordinator.restart_silence(person)

    async def receive(
        self, person, text, *, dedupe_key, reply_to, choice, released_references=()
    ) -> str:
        result = await self.coordinator.receive(
            person,
            text,
            dedupe_key=dedupe_key,
            reply_to=reply_to,
            choice=choice,
            released_references=released_references,
        )
        return result.status

    async def receive_attributed(
        self, person, text, *, dedupe_key, reply_to, choice, released_references=()
    ) -> tuple[str, tuple]:
        result, wakes = await self.coordinator.receive_attributed(
            person,
            text,
            dedupe_key=dedupe_key,
            reply_to=reply_to,
            choice=choice,
            released_references=released_references,
        )
        return result.status, wakes

    async def run_wakes(self, wakes: tuple) -> None:
        if self.submit_wakes is not None and self.submit_wakes(wakes):
            return
        await self.coordinator.run_wakes(wakes)
