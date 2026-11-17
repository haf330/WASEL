# Company connection for coordination (SV50, step 1)

Read-only plumbing between the coordination agent and a company's records, built before any
Talabetak access exists. It follows WASEL's own proposed contract (C1–C5): active orders,
order history, order details, contacts, and company updates read from a saved position. No
Talabetak interface is verified; when their real access route is known, only the
translation in `wasel_runtime.company_api.client` should change.

## What exists

- **Company updates from a saved position.** `CaseCoordinator.poll_events(merchant)` reads
  pages of updates (`cancellation.rejected`, `order.delayed`, `order.changed`; any other kind
  is recorded and left alone) from the position saved for that merchant
  (`company_feed_positions`, schema 25). The position moves only after a whole page is
  handled, so a stop mid-page reads that page again, and an update already handled
  (`company_feed_events`) does nothing. A delay re-reads the order's history to get its
  step; a later change wakes the open case. A failed read, or a lookup that fails, leaves the
  position where it was: the next pass catches up, including after a restart.
- **How far back (SV51).** The first connection asks the company for its current position
  (`after=LATEST`) and starts there: nothing from before WASEL connected opens a case; the
  active orders are read to see what is late or stuck now. While catching up, a missed delay
  or rejection older than 24 hours (`catch_up_hours`) opens no case; it is recorded as too
  old, with one warning per pass. A change on an order with an open case still wakes it.
- **Expired position.** If the company no longer keeps updates from the saved position, a gap
  is recorded (`company_feed_gaps`), reading continues from the oldest update still kept
  (only the last 24 hours can open cases, repeats are ignored) and the active orders are read
  again. Nothing pretends no update was missed.
- **`ContractCompany`** reads over HTTP with a bearer credential. Short failures (429, 5xx,
  timeouts, dropped connections) are retried twice, waiting as long as the company asks, up
  to 30 seconds. Every read ends as found, no information, access denied, temporarily
  unavailable or invalid company data. Long lists are paged; a list that changes while being
  paged is read again once. A record that cannot be translated (for example a rejection whose
  merchant contact is unknown) fails the whole read rather than being skipped. Unknown values
  stay unknown: an active order's current holder is unknown, and an unknown history count
  fails the history read.
- **`PretendTalabetak`** (`wasel_runtime.company_api.fake`) serves the same contract with
  invented data and deliberate faults: small pages, repeated updates, failures with a retry
  delay, dropped connections, lists that change while paged and expired positions.
  `PretendTransport` calls it in process for tests.

## Not yet

- Service wiring: the 60-second check, the operations-page warning and the WhatsApp alert to
  operations contacts after five minutes of failures (decisions CC4, CC5; step 2).
- Safe message sending through Frinzo (next step).
- Talabetak's real access route, translation, credentials and rules (their reply).

Checks: `tests/integration/test_company_connection.py` (scripted models, no network).
