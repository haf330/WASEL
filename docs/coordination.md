# Delivery coordination (Stage 4)

Local synthetic records, not production. This is increment 1 of the coordination agent:
the simulated company data and the durable records it will use. **No agent exists yet.**
Nothing here calls a model, opens cases by itself, wakes on deadlines or proposes anything.
No WhatsApp, CRM or company connection, and WASEL changes no company records.

## Company reads

`CompanyCoordinationPort` (`wasel_core/ports/coordination.py`) has two reads, implemented
only by the simulator. No real Talabetak operation for either is known.

- `read_order_history` takes a `CompanyOrderReadRequest` and returns the order's steps. Each
  `OrderStep` keeps status, detail, holder, assigner, time, reason and branch as recorded.
  Status words are not interpreted. `CompanyOrderHistory` also has the delivery branch and
  the company's delay and cancel-request counts.
- `list_cancellation_rejections` returns a merchant's rejection events after a given
  sequence, oldest first. Each event holds the merchant's reply and contact.

Results are `found`, `no_information`, `access_denied`, `temporarily_unavailable` or
`invalid_company_data`. Another merchant's order reads exactly like a missing one.

`ParcelHolder` can now be `virtual`: a warehouse, transfer line or cancel transfer. A holder
is what the company lists, not proof of where the parcel is.

### Simulator behaviour (our assumptions, not company rules)

```bash
python -m wasel_runtime --settings examples/simulator.toml sim-order-step --number NUMBER --status "Request Cancel" --holder-kind person --holder-reference driver-1 --reason "Wrong Number" --branch BRANCH
python -m wasel_runtime --settings examples/simulator.toml sim-delivery-branch --number NUMBER --branch BRANCH
python -m wasel_runtime --settings examples/simulator.toml sim-cancel-reject --number NUMBER --reply "Keep it, the customer is home" --contact synthetic:merchant
```

- Steps use a fixed invented status list, and counts are worked out from the steps.
- A rejection needs the order's latest step to be `Request Cancel`, and each cancel request
  can be rejected once.
- A rejection adds no step. The order changes only when staff add one.
- The event feed is read per merchant. Whether real events are pushed or polled is open.

The company questions are T009 in the workspace planning record.

## Branch limits

`coordination_limits` in the settings file sets each branch's `late_limit_hours` and
`no_action_limit_hours`. `CompanyPolicy.coordination_limits_for(branch)` returns them, using
72 hours for anything left out. 72 is a starting value to tune, not a confirmed company rule.
Nothing reads these limits yet; the clocks are a later increment.

## Durable records

`SQLiteCoordinationStore` (`wasel_core/memory/coordination.py`, application schema 7; run
`db-upgrade` on an older database) saves:

| Record | Rule the store enforces |
|---|---|
| `CoordinationCase` | The same trigger reference opens one case. Closes once, with actor, time and reason, and cancels its pending deadlines. |
| `PersonThread` | One thread per channel and recipient, however many cases that person is in. |
| `CaseParticipant` | Merchant, driver or branch manager, one role per case. Customers have no role. |
| `OutboundMessage` | Saved as claimed before sending. Case must be open, include the person, and the text must name its order number. |
| `InboundMessage` | Saved in arrival order; a repeated delivery is saved once. It joins a case only by `attach_inbound`, which needs an open case and that person taking part. A refused late reply stays on the thread. |
| `CaseClaim` | Append-only; conflicting claims all stay. A claim citing a message must cite an inbound message attached to that case, with the sender's identity and role. |
| `CaseDeadline` | One pending per case, kind and person. Fires once, only when due. |

Every case read and write needs the merchant ID, and a wrong merchant reads as not found. A
thread can span merchants, for example a branch manager's, so `case_messages` returns only
the messages linked to that case. `thread_messages` returns the whole thread and must not be
shown to anyone but that person. Audit entries hold codes and references, never message text.

## Sending at most once

`CaseMessenger.send` claims the message, calls the messaging port once, then records `sent`,
`failed` or `unknown`.

- A repeated `dedupe_key` returns the saved message without sending. The same key with other
  text or cases is a conflict.
- A crash after the claim leaves it `claimed`, listed by `unresolved_outbound`. It is never
  sent again automatically, so a person may receive nothing rather than two copies.
- A raised error or a mismatched result is recorded as `unknown`.

Only recording messaging is used. A provider reporting acceptance is not proof of delivery.

## Not implemented

The agent loop and tools, proposals and manager decisions, silence handling, waking and
re-reading, reply splitting across cases, delay and limit triggers, the playground, and every
real adapter.
