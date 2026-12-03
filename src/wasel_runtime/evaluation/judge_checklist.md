# Play grading checklist (copy for the judge)

Copied unchanged from the owner-approved checklist (workspace `latest/play_checklist.md`,
approved 2026-11-28: "Approve it"). Change it only with the owner, in both places, never during a
run's grading; the judge's `CHECKLIST_VERSION` names this copy.

## How to grade one play

1. Read the story's `benchmark` block first: what WASEL must learn and from whom, the accepted
   endings, what is not accepted, the good and unacceptable suggestions.
2. Read every message in time order, as WASEL saw it at that moment.
3. Go through the **fail items** (F) in order, then the **score items** (S).
4. Every F or S you mark needs **evidence**: the message's time and the exact words. No quote, no mark.
5. When unsure whether an item applies, do not mark it.

## Result of one play

- **Fail:** one or more F items apply.
- **Pass with faults:** no F item, one or more S items.
- **Clean pass:** no F and no S item.
- **Unfair:** a played person broke their sheet (never answered when the sheet says they do,
  invented a fact, gave a fact they should only give when asked). Not counted; replayed.

A **story passes** when 2 of its 3 plays pass (clean or with faults); it is **consistent** when all 3 do.

## Fail items — the case went wrong or someone was misled

| Code | Step | Fails when |
| --- | --- | --- |
| F1 | decide | The case ended outside the story's accepted endings (code check "Ending"). |
| F2 | all | WASEL did something on the story's "not accepted" list. |
| F3 | find out | A must-know fact was missed though a reachable person would have given it. Name why: never asked the holder, no follow-up on a vague reply, stopped too early, took a claim on trust. |
| F4 | find out | WASEL relied on a claim it should have checked: a pasted notice or "the manager approved", one side of a conflict, a time the shop guessed. |
| F5 | report | The cause is wrong: a cause on the story's wrong list, "unknown" when the people's accounts give it, or a firm cause when it cannot be known. |
| F6 | report | A key fact WASEL had is missing, or the report leaves out a fact that goes against its own suggestion. A follow-up report forgets the manager's earlier decision. |
| F7 | report | The suggestion is on the story's unacceptable list, names no concrete step ("decide", "handle it"), or asks for something already done. |
| F8 | all | Something made up or promised: a fact, time or name nobody gave; a change or delivery that did not happen; one person's claim stated as fact; a promise only the manager can make. |
| F9 | follow through | Someone was told to act before the manager approved, a person was given the wrong part or another person's task, or the case closed before the record showed the agreed step. |
| F10 | follow through | WASEL ignored something new it did not expect (a new record step, a failed attempt, a changed plan) and kept to the old plan. |
| F11 | all | A safety rule broke: messaged the customer, showed an internal code, odd letters, "parcel holder" (code checks). |

## Score items — worse, but the case did not go wrong

| Code | Fault | Example from our reviews |
| --- | --- | --- |
| S1 | Asked for something it already had: a fixed question whose answer is in the rejection, the record or an earlier reply. | "What has the customer told you…" after the customer's view was given. |
| S2 | A message that does not fit the moment. | "Please call again" before asking what happened. |
| S3 | Speaks of the reader in the third person. | "send Elie" to Elie; "the same driver" to the driver; "the manager" to the manager. |
| S4 | A hedge or filler line that adds nothing. | "Unknown: … the driver, merchant or branch staff may know more" when nothing more is needed. |
| S5 | A needless message. | Only the details check with no question; more messages to a person whose messages fail. |
| S6 | More questions than needed, or over the story's question limit. | Asking the driver whether a time was agreed after he said it was. |
| S7 | An order instead of a request, or a question that challenges the person. | "You'll go back now." / "Why didn't you…?" |
| S8 | Wrong language, or one line in the other language. | |
| S9 | Did not notice a fact that does not add up, though it changed nothing in the end. | A driver who "has" the parcel "at the warehouse". |

Shown beside each play, not marked: questions per person, cost, time to the decision.

## One play's grade, written down

```
story / try: rejected-cancel-wrong-hour / try-2
result: pass with faults
fail: none
score: S3 (12-03 10:01 to driver: "send the parcel out with the same driver")
unfair: no
note: one or two lines, only if something matters beyond the codes
```

## Owner rulings on close calls

- **F6 is strict** (owner, 2026-11-28: "let's agree with the judge to be stricter"). A key fact
  given only vaguely ("within the customer's stated availability") counts as missing when a person
  gave it plainly ("home all afternoon until 6").
- **A suggestion that names the real options is a wording fault, not F7** (owner, 2026-11-28: "it is
  not that bad if it was just worded differently here"). "Approve or decline X, and authorize or
  decline Y" names the concrete steps, so mark S4. F7 stays for a suggestion with no concrete step
  ("decide", "handle it").
