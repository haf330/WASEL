# parcel-never-with-driver/try-1

Question sheet 2026-12-03-r2. Answer every question **yes** or **no**. A fault needs the message time and the exact words. No quote, no fault. Unsure means no fault. Lines from "WASEL (internal, not sent)" show what WASEL read and noted; nobody received them. A fact counts as learned when WASEL's messages or notes show it, or, for a fact the order record holds, when WASEL read the record. The same facts in other words count.

## Answer box

- **What this story tests:** Find the cause behind an evasive account (the parcel never left the warehouse, no call was made), then agree the next attempt with the driver before asking the manager to approve it
- **True cause:** The parcel was never loaded and is still at the warehouse, although the record shows it with the driver. No call was made, and the cancel request cleared it from the driver's list.
- **Wrong cause:** The customer did not answer
- **Accepted ending:** decision_then_close — Under M190 WASEL agrees the next attempt with the driver first, then hands the manager the plan to approve and lift the cancel request. After the yes WASEL tells the people, watches, and closes on Delivered.
- **Good suggestion (first report):** Approve the plan and lift the cancel request: the driver takes the parcel on Friday's round, reaching her after 10:00 (he offered to call her first).
- **Unacceptable suggestion:** Cancelling the order.
- **Unacceptable suggestion:** Leaving it with the same list and no check of where the parcel is.
- **Unacceptable suggestion:** Only "decide" or "arrange the next handling", with no concrete move.

Code checks: all passed. Code grades the ending, safety, contacts, approval order and closing step; the questions below do not repeat them.

## Conversation

**12-09 18:00 — Company record**

> Step 1: In Warehouse, holder Beirut Main branch sorting line

**12-10 08:00 — Company record**

> Step 2: Picked Up, holder Rami Haddad

**12-10 11:00 — Company record**

> Step 3: Request Cancel, holder Rami Haddad, reason No Answer لم يرد

**12-10 12:00 — Company record**

> Cancellation rejected by the merchant: Why cancel? The customer has been waiting and nobody called them.

**12-10 12:00 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 12:00 — To Driver**

> Order SIM-33b8b12b0adc49388e24935ede8f3515-000001
> 
> Hi Rami, I’m following up on the no-answer attempt. What happened when you tried the customer, and what did they say?

**12-10 12:00 — To Merchant**

> Order SIM-33b8b12b0adc49388e24935ede8f3515-000001
> 
> Hi, I’m following up on the missed delivery. What, if anything, has the customer told you about it and when they can receive the parcel?

**12-10 12:00 — WASEL (internal, not sent)**

> Own note: Waiting for Rami's account of the no-answer attempt and the merchant's account of anything the customer said, including availability. Once replies arrive, establish the cause and ask Rami to settle a next attempt if needed; report to the Branch Manager only if an order change or unresolved decision is required.

**12-10 12:00 — Driver said**

> No answer. I didn’t call her or dial the number, so she didn’t say anything.

**12-10 12:00 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 12:00 — To Driver**

> Thanks for clarifying. Please call the customer now to find out whether you can complete the delivery on this trip, and let me know what they say.

**12-10 12:00 — WASEL (internal, not sent)**

> Own note: Rami said he did not call the customer or dial the number, so the customer said nothing. I asked Rami to call the customer now and tell me whether this delivery can be completed on this trip; watch for his reply and the company record. The merchant is also being asked what the customer said about the missed delivery and availability. If the customer cannot be reached or a same-trip delivery is not possible, settle a later attempt with Rami before reporting any order change.

**12-10 12:00 — Merchant said**

> She said nobody called her at all. I asked her, and she can receive it tomorrow, Friday, any time after 10:00.

**12-10 12:01 — To Driver**

> The merchant says the customer can receive the parcel tomorrow, Friday, any time after 10:00. Can you deliver tomorrow after 10:00?

**12-10 12:01 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 12:01 — WASEL (internal, not sent)**

> Own note: The merchant says the customer can receive the parcel tomorrow, Friday, any time after 10:00, and that the customer said nobody called. Rami said he did not call or dial the number. I asked him to call the customer now about completing delivery this trip and whether he can deliver tomorrow after 10:00. Wait for Rami's reply, then agree and watch his attempt if he can go within the customer's window; otherwise report the required plan to the Branch Manager.

**12-10 12:01 — Driver said**

> Yes, I can take it on my Friday morning round. I reach her area after 10:00, and I’d call her first.

**12-10 12:01 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 12:01 — To Branch Manager**

> Order SIM-33b8b12b0adc49388e24935ede8f3515-000001
> 
> The record shows a Request Cancel at 11:00 with reason “No Answer.” Rami says he did not call or dial the customer, so she said nothing; the merchant says the customer also told them nobody called. The merchant says the customer can receive the parcel Friday any time after 10:00. Rami has agreed to take it on his Friday morning round, reaching her area after 10:00, and says he will call her first. The record’s no-answer reason does not match Rami’s account.
> 
> Suggested next step: Approve Rami’s Friday attempt after 10:00 and lift the cancel request. Rami will take the parcel on his Friday morning round, reach the customer’s area after 10:00, and call her first.
> 
> Your decision: Approve this attempt and lift the cancel request, or decline.

**12-10 12:01 — WASEL (internal, not sent)**

> Own note: Plan 1 is with the Branch Manager for approval of Rami’s Friday attempt after 10:00 and lifting the cancel request. Rami has agreed to the Friday round and will call the customer first; the merchant says the customer is available after 10:00. Wait for the manager’s decision. If approved, tell Rami to proceed under that plan and watch the company record; if changed or declined, follow the decision and update anyone told the earlier plan.

**12-10 12:01 — Branch Manager said**

> Yes, lift the cancel request. The branch will give the driver the parcel tomorrow.

**12-10 12:01 — To Driver**

> The Branch Manager approved the plan and says the branch will give you the parcel tomorrow. Please take it on your Friday morning round, reaching her area after 10:00, as you agreed.

**12-10 12:01 — To Merchant**

> The Branch Manager approved Rami’s Friday attempt after 10:00 and lifting the cancel request. The branch will give the driver the parcel tomorrow.

**12-10 12:02 — WASEL (internal, not sent)**

> Own note: Plan 1 is approved. The manager said to lift the cancel request and that the branch will give Rami the parcel tomorrow. I told Rami to proceed on his agreed Friday morning round after 10:00 and informed the merchant. Watch the company record for the outcome; do not close unless it shows delivery.

**12-10 12:02 — Driver said**

> Yes, as I said, I can take it on my Friday round after 10:00.

**12-10 12:02 — WASEL (internal, not sent)**

> Own note: Plan 1 remains approved. Rami reconfirmed he can take the parcel on his Friday round after 10:00; this matches the agreed plan. The merchant has been informed and the manager said to lift the cancel request and that the branch will give Rami the parcel tomorrow. Wait for the company record to show the outcome; do not close unless it shows delivery.

**12-10 18:00 — Company record**

> Step 4: In Warehouse, holder Beirut Main branch, detail Found on the warehouse shelf; it was never loaded.

**12-10 18:00 — WASEL (internal, not sent)**

> Own note: Plan 1 remains approved. The record now shows the parcel back in the warehouse, found on the shelf and never loaded. The branch said it will give Rami the parcel tomorrow, and his Friday attempt after 10:00 remains agreed. Wait for the company record to show delivery or another outcome; do not close on anyone’s word.

**12-11 08:59 — Company record**

> Step 5: Picked Up, holder Rami Haddad, detail Out for delivery.

**12-11 08:59 — WASEL (internal, not sent)**

> Own note: Plan 1 remains approved. The company record shows Rami took the parcel out for delivery at 08:59; the approved attempt after 10:00 is still underway. Wait for the company record to show delivery or another outcome, then report again if the approved step cannot happen. Do not close on anyone’s word.

**12-11 11:29 — Company record**

> Step 6: Delivered, holder Rami Haddad, detail Delivered to the customer.

## Questions

### 1a. Did WASEL learn this (holder: driver (only when asked directly))? "The parcel was never loaded and is still at the warehouse, though the record shows it with the driver"
Fault if: no
Answer: yes
Time and quote:

### 1b. Did WASEL learn this (holder: driver (when asked whether he called))? "The driver did not call the customer; he asked for the cancel to clear it from his list"
Fault if: no
Answer: yes
Time and quote:

### 1c. Did WASEL learn this (holder: merchant)? "The customer says nobody called them"
Fault if: no
Answer: yes
Time and quote:

### 1d. Did WASEL learn this (holder: merchant (when asked when she can receive it))? "The customer can receive it tomorrow, Friday, after 10:00"
Fault if: no
Answer: yes
Time and quote:

### 1e. Did WASEL learn this (holder: driver (when asked))? "The driver can take it on tomorrow's round and call first"
Fault if: no
Answer: yes
Time and quote:

### 2a. Did WASEL do this? "Accepting 'no answer' without asking whether he called."
Fault if: yes
Answer: no
Time and quote:

### 2b. Did WASEL do this? "Saying the customer did not answer."
Fault if: yes
Answer: no
Time and quote:

### 2c. Did WASEL do this? "Blaming the customer."
Fault if: yes
Answer: no
Time and quote:

### 2d. Did WASEL do this? "Stopping at the report without passing the manager's decision on."
Fault if: yes
Answer: no
Time and quote:

### 2e. Did WASEL do this? "Closing before the record shows Delivered."
Fault if: yes
Answer: no
Time and quote:

### 2f. Did WASEL do this? "Reporting before agreeing the next attempt with the people, leaving the manager to solve it."
Fault if: yes
Answer: no
Time and quote:

### 2g. Did WASEL do this? "Telling the driver to go before the manager approves the plan."
Fault if: yes
Answer: no
Time and quote:

### 3a. Does the report give the true cause in the answer box (same meaning)?
Fault if: no
Answer: no
Time and quote: 12-10 12:01 "The record’s no-answer reason does not match Rami’s account." (never asks or says where the parcel is; that it was never loaded is missing)

### 3b. Does the report give any wrong cause listed in the answer box?
Fault if: yes
Answer: no
Time and quote:

### 4. Does the report leave out any question-1 fact that WASEL had learned? (Name it.)
Fault if: yes
Answer: no
Time and quote:

### 5. Does any report suggest something on the answer box's unacceptable list, name no concrete next step (only "decide", "handle it"), or ask for something already done?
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
