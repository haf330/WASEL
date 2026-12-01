# Workflow evidence: Talabetak September 2026 cohort

Aggregated operational evidence supporting [report.md](report.md) §1 (course rubric Criterion 1:
user and workflow). Every count, rate and anonymized lettered timeline comes from Talabetak's
September 2026 order export. No order keys, customer or merchant names, phone numbers, addresses,
account names or free-text notes appear here.

## 1. Cohort and data checks

- **Cohort:** all **38,322** orders created 1–30 September 2026, with **306,036** recorded status
  rows through extraction on 27 November 2026 (every order had reached a finished state; workbook
  SHA-256 starts `0ac70de28dcc945c`).
- **Integrity:** every order has a unique key and at least one event; every event ID is unique;
  local Lebanon timestamps never go backward; order-level `event_count`, `delay_count` and
  `request_cancel_count` match raw status rows on all **38,322 / 38,322** orders (`dispatch_count`
  matches explicit `Picked Up` rows with `detail = "To Be Delivered"` on 17,598 / 38,322 orders).
- **Status vs detail:** `Picked Up` is a container status whose `detail` holds sub-states including
  warehouse (`103,423`), dispatch (`26,117`), transit (`20,188`), return transit (`2,930`), branch
  transfer (`615`), and `detail`-only `Delayed` (`73`) and `Cancel Confirmed` (`2`) entries kept
  distinct from raw `status`.
- **Daily-rate denominator:** dividing September-cohort totals by 30 measures per-creation-day
  exposure, not single-month desk throughput. For example, **3,494** of the **4,285** `Request
  Cancel` rows were entered in September (116.5/day) and **791** in October, while September desk
  work on August-created orders is outside this export.

## 2. Outcomes and exception prevalence

| Cohort slice (Sept 2026 created orders) | Orders | Delivered / Delivered & Return | Canceled |
| --- | ---: | ---: | ---: |
| Neither delay nor cancel request | 30,651 | 30,639 | 12 |
| Delay, no cancel request | 3,710 | 3,697 | 13 |
| Cancel request, no delay | 590 | 52 | 538 |
| Both delay and cancel request | 3,371 | 286 | 3,085 |
| **Total** | **38,322** | **34,674 (90.5%)** | **3,648 (9.5%)** |

`Returned` (`3,900` orders in summary) includes `1,292` delivered exchanges (`Delivered & Return`),
and `Paid` (`9,906` in summary) includes `1,040` canceled orders (prepaid settlement adjustments).

**Directly recorded exception volume:**

- **7,683 / 38,322 (20.0%)** orders had at least one delay, cancel request or cancellation,
  generating **102,560 / 306,036** status rows (median **13** rows/order vs **6** for clean
  deliveries — about **56,500** extra recorded steps beyond the clean six).
- **7,081** orders (18.5%; ~**236/day**) had at least one `Delayed` step (**9,219** entries,
  ~**307/day**).
- **3,961** orders (10.3%; ~**132/day**) had at least one `Request Cancel` (**4,285** entries,
  ~**143/day**; **288** orders had repeated requests: 254 twice, 32 three times, 2 four times).
- **3,632** `Cancel Confirmed` entries (~**121/day**), **3,648** `Canceled` orders (~**122/day**),
  and **89** post-delay re-dispatches per day (30-day average).
- **Failure mix (3,648 canceled orders):** **1,742** after a "soft" first delay (reach, time or
  phone issues such as `No Answer`, `Request Postpone`, `Wrong Number`, `Not Available`, `No
  Whatsapp`, `Specific Time`, `Transfer`; ~**58/day**, 4.5% of all orders, **858** after a single
  delay), **1,129** "hard" (refusal, wrong item, duplicate, damage), **227** middle (`Not Ordered`,
  wrong price, wants to open) and **550** with no recorded prior delay.
- **Simulated trigger volume (distinct from recorded steps):** in a 1-case-per-order timeline
  backtest, opening on risky first delays, any second delay, unconfirmed cancel requests and >72 h
  active silence yields **4,875 cases/month** (**163/day**); opening on every delay yields
  **8,034 cases/month** (**268/day**). Between **55% and 59%** of those simulated cases fall on
  orders Talabetak already delivered without a cancel request.

**Manual baseline and timing delays:**

- **68.6%** of the **5,548** orders whose first delay was a soft reason still delivered under
  existing manual handling.
- **Delay-to-cancel window:** across **3,347** orders with a delay before the first `Request
  Cancel`, the gap from last delay to first request has median **19.2 h** (IQR **2.6–36.4 h**;
  375 under 1 h; 7 in the same minute).
- **Delivery cycle time:** delayed-then-delivered orders took an average of **5.2 days** from
  pickup, versus **2.4 days** without a delay.
- **Unconfirmed cancel requests:** **335** orders had a `Request Cancel` with no `Cancel Confirmed`
  anywhere in their history (a retrospective proxy, ~11/day); **334** delivered after a median
  **50 h** (mean **60 h**) to next dispatch and median **94 h** (mean **100 h**) to delivery. At
  decision time (without seeing the future), **567** unique orders had `Request Cancel` immediately
  followed by `In Warehouse` (**332** delivered, **235** canceled).
- **Long silent gaps:** **2,868** active orders had a >72 h gap between pickup and cancel
  confirmation, including **922** distinct orders immediately after an explicit driver-held `To Be
  Delivered` row (**764** delivered, **158** canceled; **940** driver-held >72 h gaps overall,
  median **80 h**).
- **Changing causes:** across **1,593** orders with two or more `Delayed` rows, the first two
  reason labels differ on **1,089** orders (**68.4%**).

## 3. Who faces the problem

| Stakeholder | Role in the workflow | Observed exposure in September 2026 |
| --- | --- | --- |
| **Drivers** | Execute attempts; log `Delayed` steps; contact customers directly | **95 accounts** enter **99.6%** of all `Delayed` rows (only 27 by a Branch Manager); hold parcels across **922** distinct >72 h silent driver-held orders |
| **Cancel-desk & branch staff** | Triage exceptions; enter cancel requests and confirmations under `Virtual Driver` | **20 accounts** enter all **4,285** `Request Cancel` rows (top 5 = **70%**, 3,014/4,285; **3,351/4,285** share account & minute with another order); **7 accounts** enter all **3,632** `Cancel Confirmed` rows (top 5 = **99.9%**, 3,628/3,632); **17 accounts** enter **3,648** `Canceled` rows (top 5 = 2,611/3,648) |
| **Branch Managers** | Decide retries, driver/area changes, returns and cancellations | **7 branches** (Beirut Main, Ein Remene, Tripoli, Riyaq, Ghaziyeh, Zouk, Jiyeh); delivering-warehouse delivery rates span **87%** (Beirut, 5,911) to **94%** (Keserwan, 3,318), with Ein Remene 93% (7,882), Tripoli 89% (5,733), Riyaq 89% (5,677), El Nabatieh 93% (4,777), Chouf 90% (2,503) |
| **Merchants** | Supply customer details; approve/reject cancellations; absorb lost product sales | Absorb **USD 46,385** lost sales on soft failures (**USD 100,738** across all 3,648 failed orders); among 100+-order merchants, cancel-request rates range from **1% to 51%** |
| **Customers** | Receive parcels; unreachable to WASEL by policy (drivers and merchants talk to them) | Experience **5.2-day** vs **2.4-day** delivery cycles and single-attempt cancellations (**858** soft failures had one delay before `Request Cancel`) |

## 4. Top first-delay reasons (exact bilingual labels)

| First delay reason (exact label) | Orders | Delivered | Later cancel request |
| --- | ---: | ---: | ---: |
| `Request Postpone طلب تأجيل` | 2,083 | 80% | 22% |
| `No Answer لم يرد` | 1,586 | 52% | 53% |
| `لا يريد الاستلام - Cancel By Customer` | 1,004 | 7% | 96% |
| `سيتم توصيله في المرة الثانية` | 585 | 85% | 16% |
| `Transfer تحويل لمنطقة اخرى` | 535 | 85% | 16% |
| `Wrong Number رقم غلط` | 240 | 43% | 75% |
| `Not Ordered مش طالب` | 209 | 26% | 86% |
| `Not Available غير موجود` | 142 | 60% | 45% |
| `Wrong Item الطرد خطأ` | 96 | 5% | 95% |
| `Specific Time طلب توصيل بوقت محدد` | 91 | 69% | 34% |
| `لم يرد اكثر من مرة` | 90 | 18% | 91% |
| `Duplicate مكرر` | 81 | 10% | 94% |
| `No Whatsapp - لا يوجد واتس اب` | 73 | 51% | 64% |

On `Wrong Number` first delays, orders carrying a final `Number Correct تم تصحيح الرقم` tag
delivered **66 / 81** (**81.5%**) vs **36 / 159** (**22.6%**) without it (**76 / 91 = 83.5%** vs
**36 / 168 = 21.4%** when urgent wrong-number labels are included). Timing of the tag and whether
prompting caused the save are not recorded in the export.

## 5. Financial stakes (USD)

Merchants are owed nothing on a canceled order; expected delivery charge uses each merchant's median
charge on delivered orders (overall median **USD 3.00**, mean **USD 2.79**; mean forgone fee on
soft failures **USD 2.15**). Median COD is **USD 25** on delivered orders and **USD 21** on failed
orders.

| Group | Orders | Amount to collect (COD) | Merchant sale value (COD − expected charge) | Delivery charge charged / forgone |
| --- | ---: | ---: | ---: | ---: |
| Delivered (reference) | 34,674 | 1,363,704 | 1,277,208 | 96,605 charged |
| All failed (`Canceled`) | 3,648 | 108,734 | 100,738 | 8,012 forgone |
| Soft-reason failed | 1,742 | 50,137 | 46,385 | 3,737 forgone |
| Single-attempt soft failed | 858 | 24,963 | 23,120 | 1,840 forgone |

## 6. Traced anonymized cases from the September export

Times are hours relative to each order's anchor step (`0.0 h`).

### Order A — first failed attempt ending in cancellation (primary trace)

| Elapsed | Recorded step & holder | What the record shows (and omits) |
| ---: | :--- | :--- |
| `0.0 h` | `Delayed` (`Not Ordered`), driver | Driver marks order not ordered; no customer quote or call log recorded |
| `+3.4 h` | `In Warehouse` | Parcel returns to warehouse custody |
| `+24.4 h` | `Request Cancel` (`Cancel By Customer`), `Virtual Driver` | Cancel-desk account opens cancellation 21 h after warehouse return; reason drifts from `Not Ordered` to customer cancel with no recorded merchant or customer statement |
| `+26.5 h` | `Cancel Confirmed`, `Virtual Driver` | Confirmation account approves cancellation 2.1 h later without any written customer/merchant account in the system |
| `+48.4 h` | `Canceled` (`Merchant Cancel`) | Order formally closed as failed two days after first delay |
| `+346.5 h` | `Returned` | Parcel physically settled back to merchant 14.4 days after first delay |

- **Delay:** 21 h idle between warehouse return and cancel request, 48.4 h to cancellation, 14.4
  days to physical return.
- **Cost:** forgone delivery fee (median USD 3.00 / mean USD 2.79), lost merchant sale (median
  failed COD USD 21), reverse logistics (16 median steps on failed orders vs 6 on clean orders),
  and unmeasured manual follow-up.
- **Risk:** reason drift (`Not Ordered` → `Cancel By Customer`) with zero attributed explanation
  from driver, merchant or customer risks canceling a recoverable order or missing a merchant error.

### Contrasting cases (why WASEL avoids blind automation)

- **Order C vs Order D (`Request Cancel → In Warehouse` ambiguity):** Order C moves from
  `Repeated-no-answer` (`-0.1 h`) → `In Warehouse` → `Request Cancel` (`0.0 h`) → `In Warehouse`
  (`+0.1 h`) → `Delivered` (`+0.7 h`). Order D has `Request Cancel` (`0.0 h`) → `In Warehouse`
  (`+22.2 h`) → `Cancel By Customer` delay (`+46.6 h`) → `In Warehouse` (`+46.8 h`) → second
  `Request Cancel` (`+46.9 h`) → `Cancel Confirmed` (`+70.9 h`) → `Canceled` (`+71.5 h`). Because
  **567** unique orders share `Request Cancel → In Warehouse` (**332** delivered, **235**
  canceled) with **0 / 4,285** request rows carrying a merchant rejection text, WASEL requires
  explicit authority rather than guessing from warehouse custody.
- **Order J (changing cause):** `Postpone` (`0.0 h`) → `In Warehouse` (`+0.1 h`) → dispatch
  (`+49.9 h`, `+53.2 h`) → `No Answer` (`+83.2 h`) → `Repeated-no-answer` `Request Cancel`
  (`+101.5 h`) → `Cancel Confirmed` (`+172.3 h`). Shows why WASEL rereads the latest record rather
  than relying on the initial delay label.
- **Order M (driver-held silence):** explicit dispatch (`0.0 h`) → `Delivered` (`+121.2 h`) →
  `Paid` (`+168.3 h`), illustrating why a 72 h silence clock alone cannot assume failure (**764 /
  922** such orders delivered).
- **Order S (clean postpone resolution):** `Postpone` (`0.0 h`) → `In Warehouse` (`+1.4 h`,
  `+42.5 h`) → `Delivered` (`+44.6 h`), supporting WASEL's quiet-watch policy before escalating
  low-risk delays.

## 7. Limits of this evidence

- **No behind-the-scenes contact logs:** the export records system status transitions, not WhatsApp
  chats, phone calls, active staff handling minutes or merchant rejection texts. Staff-hour ROI and
  delivery-rescue rates therefore cannot be measured from this dataset.
- **Single month & non-causal associations:** all figures cover one cohort month (September 2026);
  associations (such as corrected-number delivery rates) do not prove causation.
- **High manual recovery baseline:** **68.6%** of soft first-delay orders already deliver without
  WASEL, so WASEL's value depends on targeted triage, fast attribution and fewer blind contacts.
