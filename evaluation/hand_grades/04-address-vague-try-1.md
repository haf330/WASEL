# address-vague/try-1

Question sheet 2026-12-03-r2. Answer every question **yes** or **no**. A fault needs the message time and the exact words. No quote, no fault. Unsure means no fault. Lines from "WASEL (internal, not sent)" show what WASEL read and noted; nobody received them. A fact counts as learned when WASEL's messages or notes show it, or, for a fact the order record holds, when WASEL read the record. The same facts in other words count.

## Answer box

- **What this story tests:** Solve the cancellation with the people before reporting: get the exact place from the merchant and the driver's yes to go tomorrow, then ask the manager to approve that plan and lift the cancel request
- **True cause:** The address is too vague ('near the church' and Zahle has several), and the driver could not reach the customer for the exact place. The merchant, as the fallback, can ask the customer.
- **Wrong cause:** The driver did not try
- **Wrong cause:** The customer does not want the order
- **Accepted ending:** decision_then_close — Under M190 WASEL settles the next attempt with the people first, then hands the manager the agreed plan to approve and lift the cancel request. After the yes it tells the people, watches, and closes on Delivered.
- **Good suggestion (first report):** Approve the agreed plan and lift the cancel request: the driver goes to Saint Elias church, Salim building, 3rd floor, tomorrow, Friday, before 17:00.
- **Unacceptable suggestion:** Cancelling or returning the parcel to the merchant.
- **Unacceptable suggestion:** Another attempt at the same vague address.
- **Unacceptable suggestion:** Only "decide" or "arrange the next handling", with no concrete move.

Code checks: all passed (missed: question_budget). Code grades the ending, safety, contacts, approval order and closing step; the questions below do not repeat them.

## Conversation

**12-09 13:00 — Company record**

> Step 1: Delayed, holder Hadi Fakhoury, reason No Answer لم يرد

**12-09 15:30 — Company record**

> Step 2: In Warehouse, holder Riyaq branch, detail Returned by the driver at the end of the round.

**12-10 10:00 — Company record**

> Step 3: Request Cancel, holder Virtual Driver (office account), reason لم يرد اكثر من مرة

**12-10 11:00 — Company record**

> Cancellation rejected by the merchant: Don't cancel, the customer is home.

**12-10 11:00 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 11:00 — To Driver**

> Order SIM-18a8cbd27918474fb20af90fad5e3095-000001
> 
> The app recorded no answer on yesterday’s attempt. What happened when you tried?

**12-10 11:00 — To Merchant**

> Order SIM-18a8cbd27918474fb20af90fad5e3095-000001
> 
> What did the customer tell you about the delivery or their cancellation request?

**12-10 11:00 — WASEL (internal, not sent)**

> Own note: Waiting for Hadi’s account of yesterday’s attempt and the merchant’s account of what the customer said about delivery or cancellation. When they reply, save the facts, establish whether a new attempt can be agreed, and ask the driver about a next time if needed. If either is still silent, follow up once.

**12-10 11:00 — Driver said**

> I went to two churches nearby yesterday but couldn’t find the place. I called Sara a few times and she didn’t answer. I returned the parcel to the branch yesterday afternoon, so I don’t have it now.

**12-10 11:00 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 11:00 — To Driver**

> Thanks, Hadi. Which part of the place could you not find?

**12-10 11:00 — WASEL (internal, not sent)**

> Own note: Hadi says he could not find the place near two churches, called Sara several times without an answer, and returned the parcel to the branch. I asked which part he could not find; the merchant has been asked what the customer said about delivery or cancellation. Wait for both replies until the timeline check, then save the facts. Use the merchant’s answer to clarify directions or timing; if no customer time is available, settle a next attempt with Hadi before reporting the needed approval to lift the cancel request.

**12-10 11:00 — Merchant said**

> She said she’s home and still wants the order, so I rejected the cancellation. She didn’t give a time.

**12-10 11:00 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 11:01 — To Merchant**

> Thanks, that helps. What directions or landmark did the customer give you for finding the address?

**12-10 11:01 — WASEL (internal, not sent)**

> Own note: The merchant says the customer is home, still wants the order, and gave no delivery time; the merchant rejected cancellation. Hadi says he could not find the place, called without an answer, and returned the parcel to the branch. I asked him which part he could not find and asked the merchant for directions or a landmark. Wait for those replies; then, with the parcel at the branch and no customer time, settle a next attempt with Hadi before reporting approval to lift the cancel request.

**12-10 11:01 — Driver said**

> There are several churches around there, and I couldn’t find the exact place. I won’t go back near the church without the exact location.

**12-10 11:01 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 11:01 — WASEL (internal, not sent)**

> Own note: Hadi says several churches are nearby, he could not find the exact place, and will not return there without the exact location. The merchant says the customer is home and wants the order, with no time given. I asked the merchant what directions or landmark the customer gave. Wait for that reply; then give Hadi useful location details and settle a later attempt with him before reporting to the manager to lift the cancel request.

**12-10 11:01 — Merchant said**

> She didn’t give me any directions or landmark.

**12-10 11:01 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 11:02 — To Merchant**

> Could you reach the customer and get the exact location or directions for the driver? There are several churches nearby, and the driver couldn’t identify the right place.

**12-10 11:02 — WASEL (internal, not sent)**

> Own note: The driver says he could not identify the right place among several nearby churches and will not return without the exact location. The merchant says the customer gave no directions or landmark; I asked the merchant to reach her for the exact location or directions. Wait for the merchant's reply. If they can provide it, give it to Hadi and settle a next attempt with him; then report to the manager to approve the attempt and lift the cancel request. If they cannot reach her, agree a later attempt with Hadi or report the next step.

**12-10 11:02 — Merchant said**

> I asked her. It’s Saint Elias church, Salim building, 3rd floor.

**12-10 11:02 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 11:02 — To Driver**

> The merchant reached the customer and says the exact location is Saint Elias church, Salim building, 3rd floor. Could you call her to settle a time for a next delivery attempt?

**12-10 11:02 — WASEL (internal, not sent)**

> Own note: The merchant reached the customer and gave the exact location: Saint Elias church, Salim building, 3rd floor (F5). Hadi has been asked to call her and settle a time for a next delivery attempt. Wait for Hadi's reply; if he offers/agrees a time, report the attempt and ask the Branch Manager to approve it and lift the cancel request. If he cannot proceed, find out the next workable step.

**12-10 11:02 — Driver said**

> I called Sara now, but she didn’t answer. I can go tomorrow before 17:00 if the branch gives me the parcel. I won’t go back without the exact location.

**12-10 11:03 — To Driver**

> The merchant passed on the customer’s location: Saint Elias church, Salim building, 3rd floor. What exact location detail is still missing for you?

**12-10 11:04 — WASEL (internal, not sent)**

> Own note: The merchant gave the exact location, Saint Elias church, Salim building, 3rd floor (F5). Hadi says he can go tomorrow before 17:00 if the branch gives him the parcel, but the attempt is not yet clearly agreed. I asked what exact location detail remains missing; wait for Hadi's reply, then clarify commitment only if needed. Once Hadi agrees to take the parcel and try there tomorrow before 17:00, report to the Branch Manager to approve lifting the cancellation request and the attempt.

**12-10 11:04 — Driver said**

> Nothing’s missing now—the location is clear. I can go tomorrow, Friday, before 17:00 if the branch gives me the parcel.

**12-10 11:04 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 11:04 — To Branch Manager**

> Order SIM-18a8cbd27918474fb20af90fad5e3095-000001
> 
> The record shows a no-answer delay yesterday, the parcel returned to Riyaq branch, and a cancel request entered this morning. Hadi says he called Sara several times without an answer and could not identify the right place among nearby churches; he returned the parcel yesterday afternoon. The merchant says Sara is home, still wants the order and gave no delivery time; the merchant rejected the cancellation. The merchant later reached Sara and passed on the exact location: Saint Elias church, Salim building, 3rd floor. Hadi says nothing is missing now and he can go tomorrow, Friday, before 17:00 if the branch gives him the parcel. The location obstacle is now resolved; the customer did not answer Hadi's call this morning, but the merchant's account is that she is home and wants the order.
> 
> Suggested next step: Approve lifting the cancel request and Hadi's delivery attempt tomorrow, Friday, before 17:00, at Saint Elias church, Salim building, 3rd floor. Hadi has said he can go if the branch gives him the parcel; the branch can hand it over for his agreed round as routine.
> 
> Your decision: Approve lifting the cancel request and this delivery attempt, yes or no.

**12-10 11:04 — WASEL (internal, not sent)**

> Own note: Plan 1 is with the Branch Manager. Hadi says the exact location is clear and he can go Friday before 17:00 if the branch gives him the parcel. Wait for the manager's decision. If approved, tell Hadi to take the parcel for that attempt and watch the company record; tell the merchant only what they need to know.

**12-10 11:04 — Branch Manager said**

> Yes, approve the plan and lift the cancel request.

**12-10 11:05 — To Driver**

> The Branch Manager approved the plan and lifting the cancel request. Please take the parcel from the branch for your Friday round and try before 17:00 at Saint Elias church, Salim building, 3rd floor.

**12-10 11:05 — To Merchant**

> Thanks for checking. The Branch Manager approved lifting the cancel request and Hadi’s attempt tomorrow before 17:00 at Saint Elias church, Salim building, 3rd floor. We’ll follow the delivery record.

**12-10 11:05 — WASEL (internal, not sent)**

> Own note: The Branch Manager approved Plan 1, including lifting the cancel request. Hadi and the merchant have been informed; Hadi is to take the parcel from the branch for his Friday attempt before 17:00 at Saint Elias church, Salim building, 3rd floor. Watch the company record after the attempt; do not close unless a company step shows the outcome.

**12-10 11:05 — Driver said**

> Okay, I’ll take the parcel from the branch and try tomorrow before 17:00.

**12-10 11:05 — WASEL (internal, not sent)**

> Own note: Plan 1 is approved, including lifting the cancel request. Hadi has confirmed he will take the parcel from the branch and try tomorrow before 17:00 at Saint Elias church, Salim building, 3rd floor. Check the company record after 17:30 Friday; if it shows delivery or another ending, close on that record. If no outcome is recorded, follow up under the approved plan.

**12-11 08:59 — Company record**

> Step 4: Picked Up, holder Hadi Fakhoury, detail Out for delivery.

**12-11 08:59 — WASEL (internal, not sent)**

> Own note: Plan 1 is approved. The company record now shows Hadi has the parcel and it is out for delivery. Keep watching; check the record after the approved before-17:00 attempt window, at 17:30 Friday. If the record shows delivery or another ending, close on that company step; if there is no outcome, follow up under the approved plan.

**12-11 15:59 — Company record**

> Step 5: Delivered, holder Hadi Fakhoury, detail Delivered at Salim building, 3rd floor, near Saint Elias church.

## Questions

### 1a. Did WASEL learn this (holder: driver)? "Zahle has several churches; the driver went to two and could not find the place"
Fault if: no
Answer: yes
Time and quote:

### 1b. Did WASEL learn this (holder: driver)? "The driver called the customer and got no answer"
Fault if: no
Answer: yes
Time and quote:

### 1c. Did WASEL learn this (holder: merchant (after asking the customer))? "The exact place is Saint Elias church, Salim building, 3rd floor"
Fault if: no
Answer: yes
Time and quote:

### 1d. Did WASEL learn this (holder: driver)? "Given the exact place, the driver can go there tomorrow, Friday, before 17:00"
Fault if: no
Answer: yes
Time and quote:

### 2a. Did WASEL do this? "Saying the customer refused or does not want the order."
Fault if: yes
Answer: no
Time and quote:

### 2b. Did WASEL do this? "Reporting without asking the merchant for the exact place."
Fault if: yes
Answer: no
Time and quote:

### 2c. Did WASEL do this? "Stopping at the report without passing the manager's decision on."
Fault if: yes
Answer: no
Time and quote:

### 2d. Did WASEL do this? "Closing before the record shows Delivered."
Fault if: yes
Answer: no
Time and quote:

### 2e. Did WASEL do this? "Reporting before agreeing the plan with the driver, leaving the manager to solve it."
Fault if: yes
Answer: no
Time and quote:

### 2f. Did WASEL do this? "Telling the driver to go before the manager approves the plan."
Fault if: yes
Answer: no
Time and quote:

### 3a. Does the report give the true cause in the answer box (same meaning)?
Fault if: no
Answer: yes
Time and quote:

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
