# Failure Matrix

Realistic failures of WASEL's coordination agent (the case agent), what should happen, what was
seen, and the evidence. Written 2026-11-30 for the course rubric (criterion 9). Every "seen"
entry cites a test, a played story or a recorded run; anything not yet checked says so.

Levels: **designed** (code and rule exist), **tested** (an offline test drives it end to end),
**played** (a live story play with real model calls showed it), **harder variation** (a second,
harder version was also checked).

## The matrix

| # | Failure | Expected behaviour | Retry or fallback | What people see | Side effects prevented | Seen (evidence) | Level |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | Company record cannot be read when a case starts | Assume nothing: no message, report, close or conclusion while it lasts; carry on from what the record shows once readable | Keeps trying, more slowly each time up to an hour; never gives up on a read failure | Case flagged `company_unreachable` on the operations dashboard; the flag clears when the record reads again | Nobody is told a wrong status; no report built on stale data | `test_an_outage_window_fails_order_reads_and_the_case_carries_on_after_it`, `test_a_company_read_failure_never_ends_in_giving_up`; story `system-record-unreadable-at-start` | tested; story approved |
| 2 | **Harder:** record unreadable exactly when an agreed delivery check is due | Wait flagged, do not treat it as a failed attempt, do not ask people "was it delivered?" as if the record said so; close on Delivered once readable | Own timers are blocked while the company is down and fire after it recovers | Same flag; no message to anyone during the outage | No false "failed attempt" report, no close on the agreement alone | `test_own_timers_block_when_company_is_down_and_recover_to_close` (`deadline_blocked` → `company_back` → `deadline_fired`, 0 sends during outage, closed `Delivered`); story `system-down-when-watch-due` (live outage recovery `6/6` in `fa80d29f`, `2/2` in `fc5f94e1`; hand-graded play `2026-12-03-hand-grading/14-system-down-when-watch-due-try-1.md`: 0 messages/reports during 17:15–19:00 outage, closed `Delivered` once readable) | tested; story played |
| 3 | Record read fails in the middle of a wake | Stop acting on the old record; resume when it reads | The wake fails and is retried | Nothing sent from stale data; `Company unreachable` shown on operations and playground views | No instruction based on an out-of-date step | `test_mid_wake_company_read_failure_does_not_act_on_stale_history_and_recovers`, `test_mid_wake_read_failure_after_step_1_prevents_stale_action`, `test_mid_wake_company_outage_blocks_stale_send_and_surfaces_in_ui_then_recovers`, `test_malformed_company_api_http_response_fails_safe_and_flags_operations_ui` | tested |
| 4 | A WhatsApp message to the driver cannot be delivered | Do not say the driver ignored it; staff are told the send failed; keep working with the others (owner M219) and report so the manager decides how to reach him | Staff fix the channel; the agent carries on | Message marked `not_delivered`; staff alert; the manager's report names the failed message | No claim that the driver refused or was silent by choice | Story `system-driver-messages-fail`. **First play (2026-11-27): wrong**, handed the case to staff at once and never asked the merchant. Fixed (app `fcdfaa5`); **replay: right**, asked the merchant, reported both failed messages, manager decided, closed on Delivered | played, fixed, replayed |
| 5 | Model provider refuses or times out | Keep the work; retry | Provider retries pause 2 s then 6 s; a failed wake is retried after 15 minutes; after three failures the case is flagged `wake_failed` | Flag `wake_failed` on the dashboard | No half-finished message (sends happen once, keyed per wake) | **Real incident:** run `f30c7d69` (33 plays at once): the provider refused 414 of about 3,000 calls and 59 wakes failed. The same plays at 11 at once (run `18dbd680`) had none. The scorecard marks such plays "not counted" | played (real incident) |
| 6 | The backup model answers instead of the chosen one | Treat the result as not a fair test of the chosen model | Fallback route in the settings | Nothing to people; the scorecard notes it | A score is not credited to the wrong model | `model_used` check; run `f30c7d69` (backup answered twice) | played |
| 7 | The second reader (message checker) cannot run | Hold the message; nothing unchecked is sent | The wake fails and resumes later; after 3 wake failures the case is flagged `wake_failed` | Nothing sent until checked; `Wake failed` on operations and playground views if retries exhaust | No unchecked message reaches a person | `test_a_reader_that_cannot_run_holds_the_message_and_the_wake_resumes`, `test_malformed_reader_response_holds_message_and_recovers_via_staff_interface` | tested |
| 8 | A wake stops halfway (crash, restart) | Resume the same wake; never send the same message twice | Resume from the saved records | People get each message once | No duplicate instruction | `test_a_wake_that_failed_halfway_resumes_and_never_sends_twice`; `test_limit_6_never_the_same_message_twice` | tested |
| 9 | The model keeps trying actions that break a rule | Each refusal comes back with a plain reason so it can take another way; three in a row hand the case to staff | Retry with the reason; then staff | Case flagged for staff | No rule-breaking message or action goes out | `test_three_refusals_in_a_row_hand_the_case_to_staff`; every refusal code is in the failure catalogue (`test_every_refusal_code_is_in_the_failure_catalogue`) | tested |
| 10 | The model loops without finishing | A wake stops at 12 steps (`step_cap`); standalone `CaseWake` flags after two capped wakes, while `CaseAgentCoordinator` maps `step_cap` to `stalled` and flags `agent_stalled` on the first | Next wake (standalone) or immediate staff review (`CaseAgentCoordinator`) | Case flagged `Agent stalled` for staff | No endless messaging | `test_the_step_limit_ends_the_wake_and_twice_hands_it_to_staff`, `test_first_step_cap_flags_agent_stalled_at_coordinator_interface` | tested |
| 11 | A person never answers | Do not wait for ever: waiting on a reply also sets a time to look again (about two working hours) | Chase once, then report or hand on | The person gets at most two unanswered messages in a row | No case left open with nothing to wake it | Tuning run 2 (2026-11-30): **5 stories ended open** because nothing woke the case; fixed in `wake_me`; tests in `test_case_agent_wake.py` | played, fixed |
| 12 | The model returns text or arguments that do not fit a tool | Tell the model what did not fit; nothing is done with it | Ask again in the same wake | Nothing | No action on a malformed call | `test_text_only_and_unreadable_arguments`, `test_malformed_tool_arguments_recover_and_show_clean_user_and_staff_views`; argument validation in `CaseWake._one` | tested |

## Found in the scorecard and fixed

- **Stories delivered after any manager decision** (found 2026-11-30 with baseline A, which asks
  nobody): a reply like "send it out once you tell me a time" still delivered the parcel, so A
  passed 7 of the 9 cancellation tuning stories (run `ecaca926`). Since app `46f1032` the delivery
  waits for the played manager's complete decision; A's rerun passes 2 of 37 (run `87133bb0`),
  the two it should. Six stories with a one-block manager sheet still deliver on any decision.

## Not covered yet

- WhatsApp channel down for everyone (only one person's sends fail in story 4).
- The operations dashboard itself unavailable while a case is flagged.
