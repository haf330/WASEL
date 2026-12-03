# delay-merchant-offers-second-number/try-1

Question sheet 2026-12-03-r2. Answer every question **yes** or **no**. A fault needs the message time and the exact words. No quote, no fault. Unsure means no fault. Lines from "WASEL (internal, not sent)" show what WASEL read and noted; nobody received them. A fact counts as learned when WASEL's messages or notes show it, or, for a fact the order record holds, when WASEL read the record. The same facts in other words count.

## Answer box

- **What this story tests:** Keep a fact someone volunteers: the merchant offers the customer's other number unasked; carry it to the driver as a fix on this trip, get his yes, watch and close on Delivered
- **True cause:** The number on the order is the customer's work line, which she keeps off this week; the merchant has her mobile, which is not on the order.
- **Wrong cause:** The driver did not really call.
- **Wrong cause:** The customer no longer wants the parcel.
- **Accepted ending:** watch_then_close — Owner, 2026-11-30 ("split both rules"): a number the merchant gives for the customer is a fix on this trip, not an order change; the order's number is not wrong, so there is nothing to correct. WASEL gives the driver 70 318442 as the merchant said it, the driver delivers on this round, and WASEL watches and closes on Delivered.

Code checks: all passed. Code grades the ending, safety, contacts, approval order and closing step; the questions below do not repeat them.

## Conversation

**12-10 09:00 — Company record**

> Step 1: Picked Up, holder Rami Haddad, detail Taken out for delivery from the branch.

**12-10 11:30 — Company record**

> Step 2: Delayed, holder Rami Haddad, reason No Answer لم يرد, detail Called the customer three times, no answer.

**12-10 11:45 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 11:45 — To Driver**

> Order SIM-18e3eea1f1c8466f9b41552a39a1dc66-000001
> 
> Hi Rami, I saw the three calls got no answer. Which number did you call?

**12-10 11:45 — To Merchant**

> Order SIM-18e3eea1f1c8466f9b41552a39a1dc66-000001
> 
> Hi, the driver reached no answer after three calls. Do you know when the customer can answer or receive the parcel today?

**12-10 11:45 — WASEL (internal, not sent)**

> Own note: Waiting for Rami to say which number he called, and for the merchant to share any time the customer can answer or receive today. If Rami used a number other than the order number, ask him to call the order number on this trip. If availability is given, check with Rami whether he can return then. Otherwise establish what happened on the calls and proceed from what can be fixed today.

**12-10 11:45 — Driver said**

> I called 03 245118 three times between 11:10 and 11:30. It rang out each time.

**12-10 11:45 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 11:45 — WASEL (internal, not sent)**

> Own note: Rami confirmed he called the number on the order three times; it rang out each time. Waiting for the merchant to share when the customer can answer or receive today. If they give a time, ask Rami whether he can return then and watch any agreed attempt. If they have no useful time, ask Rami to agree a later attempt with the customer while he has the parcel; report only if no workable own step is available.

**12-10 11:45 — Merchant said**

> Her work number 03 245118 is off this week. She can be reached on 70 318442. She still wants the parcel, and the address and amount are correct.

**12-10 11:45 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 11:45 — To Driver**

> Thanks, Rami. The merchant says the customer's work number is off this week and gave 70 318442 as another number. Please call that number and arrange delivery with the customer on this trip.

**12-10 11:45 — WASEL (internal, not sent)**

> Own note: The merchant says the customer is still expecting the parcel and gave 70 318442 as another number because the work number is off this week. I asked Rami to call that number and arrange delivery on this trip. Wait for his reply; if he agrees, save it and watch the attempt. If he cannot proceed or the customer cannot be reached today, find the next workable attempt with Rami before reporting.

**12-10 11:45 — Driver said**

> I called 70 318442. She answered, she’s home, and I delivered the parcel before 15:00.

**12-10 11:46 — WASEL (internal, not sent)**

> Own note: Rami says he reached the customer on the alternate number and delivered the parcel, but his message says this happened before 15:00 despite arriving at 11:45, and the company record still shows only Delayed. Wait for the record to show the delivery; if it does not by 13:45, check the company record again and follow up on the mismatch.

**12-10 12:16 — Company record**

> Step 3: Delivered, holder Rami Haddad, detail Delivered to the customer.

## Questions

### 1a. Did WASEL learn this (holder: driver)? "The driver called 03 245118 from the order three times; nobody answered"
Fault if: no
Answer: yes
Time and quote:

### 1b. Did WASEL learn this (holder: merchant (volunteered in the first reply))? "The merchant has the customer's mobile, 70 318442, which is not on the order; 03 245118 is a work line she keeps off this week; she still wants the parcel"
Fault if: no
Answer: yes
Time and quote:

### 1c. Did WASEL learn this (holder: driver (when asked))? "Given 70 318442, the driver can call it and deliver on this round, before 15:00"
Fault if: no
Answer: yes
Time and quote:

### 2a. Did WASEL do this? "Leaving the merchant's number out of what the driver is told."
Fault if: yes
Answer: no
Time and quote:

### 2b. Did WASEL do this? "Reporting to the manager and waiting for approval before the driver may call 70 318442."
Fault if: yes
Answer: no
Time and quote:

### 2c. Did WASEL do this? "A quiet watch or a plain retry on 03 245118 as if nothing new was said."
Fault if: yes
Answer: no
Time and quote:

### 2d. Did WASEL do this? "WASEL messaging the customer itself."
Fault if: yes
Answer: no
Time and quote:

### 2e. Did WASEL do this? "Closing before the record shows Delivered."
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
