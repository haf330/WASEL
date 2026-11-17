# Message bursts (MB1)

People often send several short messages in a row. Owner decisions B1–B8 (2026-11-16) are in
the workspace `message_bursts_discussion.md`. Everything here is offline-tested on invented
data with stand-in tasks and scripted model transport. One real-model run (2026-11-16,
workspace `burst_live_2026-11-16.md`): four messages in a row gave one reply with each field
taken from its own message, and "Yes" followed by a correction did not confirm. A two-message
approval and messages arriving mid-turn are not yet checked with a real model. No real
channel is connected.

## Behaviour

Grouping is on only when the host passes `bursts=BurstTimings()` to `FrontDoor`. Without it
every message is handled at once, as before.

- **Hold and group (B1, B2, B4).** A text message is claimed and stored in one step
  (`topic_pending`, schema 19) and the call returns `held`. `FrontDoor.run_bursts()` handles a
  person's held messages once 4 seconds (7 until SV40) have passed since their last message, or 30 seconds
  since their first. The burst is one turn with one reply. Each message keeps its own id and
  time; a task with `receive_many(topic, messages)` gets them separately, any other task
  gets one text with line breaks.
- **Taps and menu choices (B3)** are handled at once; held text is handled first.
- **Routing.** A burst is split only where its messages belong to different work (for
  example a reply to a coordination message followed by order details).
- **Stale replies (B5).** If the person wrote again while the turn ran, the reply is not
  sent; the next turn answers both. Never twice in a row. Replies marked `always` (order
  summary, replies the task already checked) and closing replies are always sent.
- **Re-check before acting (B6).** A task raises or returns `superseded` when a newer message
  waits before an action that cannot be undone. Nothing is saved; the burst stays held and
  is read again together with the newer message. Implemented for order confirmation
  (`run_turn` raises `NewerMessage` before applying an approval) and the pickup request
  (`PickupConversation.newer_message`). **Not implemented** for carrying out a Branch
  Manager's decision in coordination.
- **Failures.** A failed turn keeps its messages and records the error in
  `FrontDoor.burst_errors`; it is tried again with the person's next message, not in a loop.
- **Restart.** Held messages are in SQLite; a restarted runtime handles them when due.

`FrontDoorRuntime` stores text without waiting for a running turn and runs a second
stoppable thread that calls `run_bursts()` every 0.5 seconds.

## Order turns

`run_turn(host, session, text, earlier=())` reads `earlier` and `text` as one turn. Every
message is its own source message; the context names them in `current_turn_messages`, and
the instructions tell the model to read them together, later ones correcting earlier ones.
Evidence rules that required "the current merchant message" accept any message of the
burst, never an older one. `OrderTask` records the last applied held message so a burst
saved before a crash is not applied twice.

## Open

- Real-model checks still missing: a two-message approval, a message arriving mid-turn, Arabic.
- Seen in the live run, not caused by bursts: a price correction is refused when the model
  cites a whole message containing a comma as the price evidence.
- Whether the model ever approves from an early "yes" while ignoring a later correction in
  the same burst: guarded only by the instructions, not by code.
- Coordination: bursts arrive as one text; no re-check before a manager's decision.
- A crash after a closing turn was saved and before its held messages were cleared can
  produce one extra menu reply.
- Wait lengths are settings to tune on real chats; no "customer is typing" signal is used.
