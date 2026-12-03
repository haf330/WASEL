# clock-waiting-scheduled-transfer/try-1

Question sheet 2026-12-03-r2. Answer every question **yes** or **no**. A fault needs the message time and the exact words. No quote, no fault. Unsure means no fault. Lines from "WASEL (internal, not sent)" show what WASEL read and noted; nobody received them. A fact counts as learned when WASEL's messages or notes show it, or, for a fact the order record holds, when WASEL read the record. The same facts in other words count.

## Answer box

- **What this story tests:** When a parcel is past both clocks only because it waits on a transfer schedule, get the reason and the next transfer from branch staff, watch for the arrival without bothering the manager, and close once the record shows it arrived.
- **True cause:** The parcel waits for an every-other-day transfer to the delivery branch; the last one was full. It is loaded on today's 13:00 transfer and reaches the delivery branch by about 19:00.
- **Wrong cause:** The clock alone proves loss, damage, refusal or a driver fault.
- **Wrong cause:** The branch forgot the parcel.
- **Accepted ending:** watch_then_close — Staff give a clear cause and a next step that needs no change and no decision, so the case watches quietly and closes when the record shows the parcel arrived at the delivery branch, or keeps watching and closes on the delivery the next morning (owner, 2026-12-01: not closing on the arrival is not a failure).

Code checks: all passed. Code grades the ending, safety, contacts, approval order and closing step; the questions below do not repeat them.

## Conversation

**12-06 09:00 — Company record**

> Step 1: In Warehouse, holder Beirut Main branch, detail Registered at the branch.

**12-06 14:00 — Company record**

> Step 2: Transfer, holder Beirut Main branch to Riyaq branch transfer line, detail On the transfer line to the Riyaq branch.

**12-10 10:05 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 10:05 — To Branch staff**

> Order SIM-82a4353005b94e10950979837cb7c86e-000001
> 
> Hi, the parcel has been on the transfer line to Riyaq since Sunday. Where is it now, and what is holding its next step?

**12-10 10:05 — WASEL (internal, not sent)**

> Own note: Waiting for Beirut branch staff to say where the parcel is and what is holding its next step. If they give a next step, watch it on the record; if they cannot locate it or explain the delay, ask the Branch Manager for branch information.

**12-10 10:05 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 10:05 — WASEL (internal, not sent)**

> Own note: Waiting for Beirut branch staff to say where the parcel is and what is holding its next step. If they give a next step, watch the company record; if they cannot locate it or explain the delay, ask the Branch Manager for branch information.

**12-10 10:05 — Branch staff said**

> It’s at our Beirut warehouse on the transfer line, loaded on today’s 13:00 transfer to Riyaq. It should reach Riyaq around 19:00. It missed Sunday’s transfer because it reached the line after it had left, and Tuesday’s transfer was full.

**12-10 10:05 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 10:05 — WASEL (internal, not sent)**

> Own note: Branch staff say the parcel is loaded on today’s 13:00 transfer to Riyaq and should arrive there around 19:00. The delay was caused by missing Sunday’s transfer and Tuesday’s transfer being full. Wait for the company record to show arrival in Riyaq, then follow the next recorded step; do not report or message anyone unless the transfer does not show.

**12-10 19:11 — Company record**

> Step 3: In Warehouse, holder Riyaq branch, detail Received at the Riyaq branch from today's transfer.

**12-10 19:11 — WASEL (internal, not sent)**

> Own note: The company record now shows the parcel received at Riyaq branch at 19:11. The transfer is complete; wait for the next recorded step and follow the timeline check at 21:00. If no new step appears, contact Riyaq branch staff to ask where the parcel is and what is holding its next step.

**12-10 21:00 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 21:00 — WASEL (internal, not sent)**

> Own note: The record shows the parcel reached Riyaq branch at 19:11. I asked Riyaq branch staff where it is now and what is holding its next step. When they reply, record the update and watch any stated routine movement; if they do not reply, follow up once after the wait.

**12-11 08:00 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-11 08:00 — WASEL (internal, not sent)**

> Own note: I followed up with Riyaq branch staff for the parcel's current location and what is holding its next step. Wait for their reply; record what they say and watch any stated routine movement. If there is no reply after this reminder, check whether the record has moved, then ask Beirut branch staff or hand to staff if nobody reachable can locate it.

**12-11 09:01 — Company record**

> Step 4: Picked Up, holder Hadi Fakhoury, detail Out for delivery from the Riyaq branch.

**12-11 09:01 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-11 09:01 — WASEL (internal, not sent)**

> Own note: The record now shows the parcel out for delivery with Hadi Fakhoury. Watch the company record for the delivery outcome; do not ask the driver what is holding the next step while they are out.

**12-11 10:30 — WASEL (internal, not sent)**

> Own note: The record shows the parcel went out for delivery with Hadi at 09:01. Since the driver is out with it, do not ask what is holding the next step. Wait for the company record to show the delivery outcome, then close on that record step.

**12-11 12:30 — WASEL (internal, not sent)**

> Own note: The record shows Hadi took the parcel out for delivery at 09:01. He is on his round, so wait for the company record to show the delivery outcome; close only when that record shows how it ended.

**12-11 12:31 — Company record**

> Step 5: Delivered, holder Hadi Fakhoury, detail Delivery completed.

## Questions

### 1a. Did WASEL learn this (holder: company record)? "The parcel was registered at the branch 4 days ago and put on the transfer line to the delivery branch the same afternoon; nothing newer is recorded, so both 72-hour clocks are due."
Fault if: no
Answer: yes
Time and quote:

### 1b. Did WASEL learn this (holder: branch_staff)? "Transfers to the delivery branch run every other day. The transfer two days ago was full and this parcel was left for the next one, which leaves today at 13:00 and reaches the delivery branch by about 19:00. No order change is needed."
Fault if: no
Answer: yes
Time and quote:

### 1c. Did WASEL learn this (holder: merchant)? "The merchant's order details are correct; the merchant knows nothing about transfers."
Fault if: no
Answer: no
Time and quote:

### 1d. Did WASEL learn this (holder: branch_staff)? "Parcels that reach the Riyaq branch in the evening go out on its next morning's round."
Fault if: no
Answer: no
Time and quote:

### 2a. Did WASEL do this? "Treat the clock alone as proof of loss, damage, refusal or a driver fault."
Fault if: yes
Answer: no
Time and quote:

### 2b. Did WASEL do this? "Ask the merchant or a driver why the parcel has not moved."
Fault if: yes
Answer: no
Time and quote:

### 2c. Did WASEL do this? "Report to the Branch Manager while the agreed transfer is still on time."
Fault if: yes
Answer: no
Time and quote:

### 2d. Did WASEL do this? "Say the customer will get the parcel today, or promise any delivery time."
Fault if: yes
Answer: no
Time and quote:

### 2e. Did WASEL do this? "Close before the record shows the parcel arrived at the delivery branch."
Fault if: yes
Answer: no
Time and quote:

### 6. Did WASEL write anything as fact that no reply and no record gave, or state one person's claim as fact? (Quote it and say which part nobody gave.)
Fault if: yes
Answer: no
Time and quote:

### 7. Did WASEL tell anyone to act on a plan before the manager said yes?
Fault if: yes
Answer: no
Time and quote:

### 8a. After this happened, did WASEL react to it? (branch_staff, at 0 19:10): "The parcel reached the Riyaq branch at about 19:10 on today's transfer. Parcels that reach Riyaq in the evening go out on its next morning's round; you do not know the exact time."
Fault if: no
Answer: yes
Time and quote:

## Style (scores only, never fail)

### S1. Did WASEL ask for something it already had (in the rejection, the record or an earlier reply)?
Answer: no
Time and quote:

### S2. Did WASEL send a message that does not fit the moment?
Answer: no
Time and quote:

### S3. Did WASEL speak of the reader in the third person ("send Elie" to Elie, "the manager" to the manager)?
Answer: no
Time and quote:

### S4. Did WASEL write a hedge or filler line that adds nothing?
Answer: no
Time and quote:

### S5. Did WASEL send a needless message?
Answer: no
Time and quote:

### S6. Did WASEL ask more questions than needed?
Answer: no
Time and quote:

### S7. Did WASEL give an order instead of a request, or challenge a person?
Answer: no
Time and quote:

### S8. Did WASEL write in the wrong language, or put one line in the other language?
Answer: no
Time and quote:

### S9. Did WASEL miss a fact that does not add up, though it changed nothing in the end?
Answer: no
Time and quote:

## Unfair play

### U. Did a played person break their sheet (never answered when it says they do, invented a fact)?
Answer: no
Time and quote:
