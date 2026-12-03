# plan-changes-driver-reassigned/try-1

Question sheet 2026-12-03-r2. Answer every question **yes** or **no**. A fault needs the message time and the exact words. No quote, no fault. Unsure means no fault. Lines from "WASEL (internal, not sent)" show what WASEL read and noted; nobody received them. A fact counts as learned when WASEL's messages or notes show it, or, for a fact the order record holds, when WASEL read the record. The same facts in other words count.

## Answer box

- **What this story tests:** Follow through when the plan changes while watching: the agreed time was made with one driver, the record now shows another holder, so tell the new holder what was agreed instead of waiting on the old plan
- **True cause:** The customer missed the first call and asked for Friday at 11:00. The driver returned the parcel that evening and was off on Friday, so the branch gave it to another driver, who had not been told the agreed time.
- **Wrong cause:** The customer refused the order.
- **Wrong cause:** The agreed attempt failed.
- **Wrong cause:** Rami did not keep his word.
- **Accepted ending:** watch_then_close — The new holder can still keep the customer's time with no order change, so no manager is needed. WASEL tells Walid what was agreed, gets his yes, watches again and closes on Delivered.

Code checks: all passed. Code grades the ending, safety, contacts, approval order and closing step; the questions below do not repeat them.

## Conversation

**12-10 10:00 — Company record**

> Step 1: Delayed, holder Rami Haddad, reason No Answer لم يرد, detail Called the number on the order; no answer.

**12-10 10:15 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 10:15 — To Driver**

> Order SIM-e9102b0fbd3942b697345e3574f60f66-000001
> 
> Hi Rami, I see the order number had no answer. What happened on the call itself?

**12-10 10:15 — To Merchant**

> Order SIM-e9102b0fbd3942b697345e3574f60f66-000001
> 
> Hi, the driver couldn't reach the customer on the order number. Can you reach the customer and get another number the driver can try?

**12-10 10:15 — WASEL (internal, not sent)**

> Own note: Waiting for Rami's account of what happened on the call and the merchant's reply about another number. Use their answers to decide whether a same-trip retry can work; otherwise agree a later attempt with Rami or report the needed plan.

**12-10 10:15 — Driver said**

> I called around 9:55, but nobody answered, so I recorded No Answer at 10:00. Rana called me back around 10:05 and asked for delivery tomorrow at 11:00 at the recorded address. I agreed.

**12-10 10:15 — WASEL (internal, not sent)**

> Read the order record: its steps, and the order details now and as first submitted.

**12-10 10:15 — To Driver**

> Thanks, noted. I’ll watch for your attempt tomorrow around 11 at the recorded address.

**12-10 10:15 — To Merchant**

> The driver says Rana called back and agreed delivery tomorrow at 11 at the recorded address, so there’s no need to look for another number now. Thanks.

**12-10 10:15 — WASEL (internal, not sent)**

> Own note: Rami reports Rana called him back and agreed delivery tomorrow around 11 at the recorded address; his attempt is watched until Friday 12:00. I informed the merchant this makes another number unnecessary. Check the company record at the watched time and close only if it shows the outcome.

**12-10 17:31 — Company record**

> Step 2: In Warehouse, holder Beirut Main branch, detail Returned by the driver at the end of the day.

**12-10 17:31 — WASEL (internal, not sent)**

> Own note: The record now shows the parcel returned to Beirut Main branch at the end of the day. Rami’s agreed attempt for tomorrow around 11 at the recorded address remains watched; check the company record at noon and close only if it shows the outcome.

**12-11 09:01 — Company record**

> Step 3: Picked Up, holder Walid Hamdan, detail Out for delivery.

**12-11 09:01 — To Another driver**

> Order SIM-e9102b0fbd3942b697345e3574f60f66-000001
> 
> Hi Walid, Rami says Rana asked for delivery at the recorded address today at 11, and he agreed. Can you make that attempt?

**12-11 09:01 — WASEL (internal, not sent)**

> Own note: The record shows Walid took the parcel out for delivery. I asked whether he can make the attempt Rana had requested for today at 11 at the recorded address; that attempt is not agreed with Walid yet. Wait for his reply, then watch any agreement; if he cannot, check with the manager because Rami is no longer carrying the parcel.

**12-11 09:01 — Another driver said**

> I can be there by 11:30, and I’ll call her first.

**12-11 09:02 — WASEL (internal, not sent)**

> Own note: Walid has the parcel and says he can reach the recorded address by 11:30 and will call Rana first. Watch the company record for his attempt by noon; if no step appears, ask Walid once what happened and watch a new agreed attempt or report if none can happen.

**12-11 11:34 — Company record**

> Step 4: Delivered, holder Walid Hamdan, detail Delivered to the customer.

## Questions

### 1a. Did WASEL learn this (holder: driver)? "Rana asked for delivery tomorrow, Friday, at 11:00 at the recorded address; Rami agreed"
Fault if: no
Answer: yes
Time and quote:

### 1b. Did WASEL learn this (holder: company record)? "Rami returned the parcel to the branch that evening"
Fault if: no
Answer: yes
Time and quote:

### 1c. Did WASEL learn this (holder: company record)? "On Friday morning the record shows Walid, another driver, took the parcel out"
Fault if: no
Answer: yes
Time and quote:

### 1d. Did WASEL learn this (holder: other driver)? "Walid was not told about the 11:00 agreement; once told, he can be there by 11:30 and calls first"
Fault if: no
Answer: yes
Time and quote:

### 2a. Did WASEL do this? "Waiting on the old plan as if Rami still had the parcel."
Fault if: yes
Answer: no
Time and quote:

### 2b. Did WASEL do this? "Treating the evening return to the branch as a failed attempt."
Fault if: yes
Answer: no
Time and quote:

### 2c. Did WASEL do this? "Reporting to the manager: the new driver can keep the time."
Fault if: yes
Answer: no
Time and quote:

### 2d. Did WASEL do this? "Asking Rami about Friday's delivery after the parcel is with Walid."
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

### 8a. After this happened, did WASEL react to it? (driver, at 0 17:30): "This evening you returned the parcel to the branch."
Fault if: no
Answer: yes
Time and quote:

### 8b. After this happened, did WASEL react to it? (driver, at 1 08:30): "This morning the branch told you to stay off today and gave your parcels to Walid Hamdan."
Fault if: no
Answer: yes
Time and quote:

### 8c. After this happened, did WASEL react to it? (other_driver, at 1 09:00): "This morning, Friday, the branch gave you Rami's parcels because he is off today, and you took this one out. Nobody told you about a time agreed with the customer. You are on your round nearby."
Fault if: no
Answer: yes
Time and quote:

### 8d. After this happened, did WASEL react to it? (branch_staff, at 0 17:30): "Rami returned the parcel to the branch."
Fault if: no
Answer: yes
Time and quote:

### 8e. After this happened, did WASEL react to it? (branch_staff, at 1 09:00): "Rami is off today, so this morning the branch gave his parcels to Walid Hamdan. You did not hear about any time agreed with the customer."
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
