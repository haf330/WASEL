# Bounded intake source grounding

Currency-bearing price proposals such as `20$` are normalized to a decimal
amount before existing source grounding. The parsed proposed currency is checked
against any current/proposed currency and against cited evidence; it does not
establish an ungrounded currency default. Conflicting or unsupported values remain
blocked. Exact decimal precision is preserved.

`intake/grounding.py` validates values inside the existing partial `Intake.apply`
reducer. It does not extract orders, replace `Proposal`/`Change`/`Evidence`, or
replace the semantic reviewer, checker, completion or confirmation gates.

Every quote must be an exact substring of one uniquely identified merchant
message in this intake transcript. Assistant/unknown/duplicate source IDs are
refused. Trusted host conversation/merchant/account/turn binding remains required;
this check does not authenticate senders. Sender references remain opaque IDs.
Source text, quotes and evidence order are preserved. No normalized span matching
or offset reconstruction is supported.

## Parcel service and optional weight — 2026-10-31

Since TM1 (2026-11-18) the service's order chat no longer asks for or requires
`parcel_service`; the grounding below still applies when a value is proposed.

`parcel_service` uses the existing proposal/evidence path. Structured quotes must
contain the exact category field; bounded plain wording includes normal/normal
parcel/not bulky or heavy, bulky/heavy/bulky or heavy, and explicit unknown/not sure/
I don't know, plus the Arabic forms in `grounding.py`. Clipped negation, conflicting
quotes and unsupported wording are held. This finite guard is not general language
understanding. A bare yes/no requires the actual immediately preceding host message
to contain the single question “Is the parcel bulky or heavy?” or its supplied
Arabic equivalent; a price/summary question or multiple questions cannot authorize it.
No inference from 1X, fragility, price, merchant identity or weight thresholds exists.
SV29 (2026-11-17): a full answer may wrap one of those phrases in a leading yes/no and
filler words ("No, it is not bulky or heavy.", "لا، الطرد عادي"). After that question, the
yes/no must agree with the phrase or the answer is held as contradictory; otherwise the
phrase alone decides.

Optional `weight_kg` requires an exact numeric source value, in a structured field
or supported numeric/weight/kg phrase. A category cannot authorize kilograms.
Positive exact-value validation and precision remain; invalid supplied weight
retains the existing hold. An absent weight/category is not a validation error.
Source-supported category changes invalidate checks and summary confirmation.
Live-language acceptance of changed instructions/tool descriptions remains pending.

## Supported price forms

Supported numeric quotes are exact Decimal integers or decimals with `.` or Arabic
`٫` as the decimal separator, using ASCII, Arabic-Indic or Persian digits. Arabic
`٬` thousands groups require one to three initial digits and groups of exactly
three. ASCII commas are ambiguous and held, including `1,000` and `18,45`.
Scientific notation, approximate amounts, unknown words, malformed separators and
multiple candidate amounts within a quote are held. No rounding, exchange rates,
account rules or monetary thresholds are inferred. Explicit evidenced zero is valid.

The complete bounded word vocabulary is:

| Words | Decimal |
| --- | --- |
| صفر | 0 |
| عشرين | 20 |
| ثلاثين, تلاتين, tletin, tleteen | 30 |
| أربعين | 40 |
| خمسين | 50 |
| خمسة وعشرين الف, خمسة وعشرين ألف, khamsa w 3eshreen alf | 25000 |

Interpretation folds case, whitespace and Arabic alef variants on a copy only.
Optional leading labels are `order price`, `price`, `السعر النهائي`, `السعر`, `سعر الطلب` or
`تصحيح السعر`, with an optional colon. A cited price quote may also start with a
collection-amount label: `collect`, `to collect`, `cash to collect`, `collection`, `cod`,
`amount`, `الحساب`, `المبلغ`, or Arabizi `el 7sab`/`7seb`/`se3r`/`si3r` (with or without
`el`/`al`/`l`) (OC10, owner 2026-11-23). Only the quote is read this way: finding price
statements elsewhere in the conversation keeps the strict labels, because "collect" also
starts pickup wording. Supported explicit currency tokens are
`USD`, `$`, `dollar`, `dollars`, `دولار`, `LBP`, `ليرة`, `ل.ل`, and the Arabizi `lira`,
`liras`, `leira`, `lera` (OC9, owner 2026-11-23). `alf`/`الف` alone
does not infer currency. A cited currency must agree with the effective explicit
or trusted default currency. Conflicting quoted/adjacent currencies hold the price;
removing an explicit currency cannot bypass a conflicting trusted default.
Unrelated numbers elsewhere in a message are not automatically treated as prices.

Existing structured input remains supported: an exact complete JSON object quote
must contain the corresponding canonical field; its price is parsed without
floating-point conversion. Duplicate keys are ambiguous. A structured `currency`
must be USD/LBP. This uses the established structured-fixture input path, not a new
extractor schema or conversation pipeline.

Proposed and cited amounts must be numerically equal: `999` citing `18.4500` fails;
`18.45` citing `18.4500` passes and retains `18.4500`. Equivalent multiple references
retain the first cited decimal representation and original evidence order.
Conflicting reference values are ambiguous. Quotes cannot cut a word/numeric token.

## Explicit price context available to intake

`grounded_value` still validates only the supplied citations. Intake additionally
calls `check_price_context` with this order's transcript before accepting a price
and on later turns without a price proposal. A conflicting note cannot be hidden
by omitting its citation or the price change. Only the price receives an invalid
hold; independent valid changes still apply. Existing checking/summary/confirmation
gates prevent use of an older approved price while that hold remains.

The context recognizer splits merchant text at newlines and `;`/`؛`. It compares
whole supported price-labelled clauses or standalone currency amounts using the
same exact Decimal/currency parser. Floors, phone/parcel numbers, weights, fee
prose and arbitrary numbers are not inferred to be prices. Ambiguous labelled
amounts/currencies need clarification. Unsupported surrounding prose is left to
semantic review; this is not a general price or Arabic interpreter.

For a complete structured merchant object, only its existing `original_address`
and `clarified_address` strings add contextual clauses. Canonical price fields
retain the existing cited-change/correction behavior. Assistant messages are
ignored, and duplicate source identifiers cannot authorize a correction.

A supported plain-text `تصحيح السعر 21$` clause supersedes earlier contextual
amounts in transcript order; `السعر النهائي` or a model's `kind="correction"`
alone cannot. The correction must parse as one supported complete price clause.
JSON address text, negated/quoted/unsupported correction wording grants no such
authority. A correction without currency does not erase earlier currency conflicts;
explicit corrected units must also agree with the effective order currency.
An earlier ambiguous labelled clause requires a complete corrected amount and
currency; it must not cause a permanent hold after such a valid correction. Later
conflicting statements reopen the hold. This finite correction vocabulary does
not resolve arbitrary old/new chains or broader conversational meaning.

**Revised 2026-11-16 (PE1, owner).** The label-only rule above made ordinary corrections
impossible: after "price 20 USD", "make it 25" was held for good. Now a price change that the
model proposes with `kind="correction"`, citing a later plain merchant message, supersedes
prices stated in earlier messages (`price_correction`, saved as `Intake.price_correction`).
Unchanged: a different later price without `kind="correction"` is held; two prices inside the
correcting message, digit-adjacent commas and hedged or wordy excerpts are refused; a
correction without a currency does not clear an earlier currency conflict; structured (JSON)
records grant no such authority; a new price stated after the correction reopens the hold.
A comma between words in a cited excerpt is no longer called a number separator; such an
excerpt is refused as unsupported wording so the model is asked for a tighter quote.
The earlier sentences "a model's `kind=\"correction\"` alone cannot" and
"negated/quoted/unsupported correction wording grants no such authority" no longer hold for
a later message: whether its wording really is a correction is now the model's and the
semantic reviewer's judgement, and the merchant must confirm the new summary. Offline tests
only; not yet rerun with a real model.

**Revised 2026-11-24 (PE2, owner).** Several amounts inside one merchant price clause
("السعر صار 35 دولار مش 20", "price 35 dollars, not 20", "price 21 or 35 USD") no longer
hold the price: the model reads which one she meant and asks when unsure. Outside a quote,
only a comma between digits ("1,500") is a number separator. Unchanged: the cited quote must
still be a bare price in her words (a quote with two numbers is refused, so the model quotes
tighter); a currency conflict or a number separator inside a labelled clause still holds;
different amounts in separate price clauses or messages without a cited correction still
conflict (PE1). This supersedes PE1's "two prices inside the correcting message" refusal.
Live check: 8 change chats, [`experiments/price-two-amounts/`](https://github.com/haf330/WASEL-workspace/tree/b0ad89d1673981a2429afcba3bca177e98bdc8e9/experiments/price-two-amounts) in the workspace.

The guard never writes a price, changes raw evidence or clears an invalid hold by
itself. A valid cited price change is still required for repair, followed by fresh
checks, a new summary and later confirmation. For example, citing `25$` while a
delivery note says `السعر النهائي 21$` now blocks intake. The sanitized baseline
labels that case's supplied-context measurement separately from its preserved
historical citation-only observation.

## Phones — 2026-12-02

Before this change a phone quote proved only that the merchant wrote some number: a proposal
could cite `+1 (202) 555-0123` and save `+12025550132`, and with the semantic reviewer
unavailable that summary could be approved (workspace intake review, 2026-12-02). Now
`customer_phone` and `alternative_phone` must equal, after the same normalization the proposal
went through, a number written in one cited quote. Punctuation, slashes, Arabic-Indic digits,
local numbers with the account's phone region and `+`/`00` country prefixes still match
(`03/123456`, `٠٣ ١٢٣ ٤٥٦`, `+961 3 123 456`). Digit groups in the quote may be joined
(`03 123 456 20$` gives `+9613123456`), never split, so a neighbouring number cannot be
borrowed. An excerpt that cuts a run of digits is refused. A mismatch is an ordinary field
hold: the field is missing, no summary is shown, and a correction citing the written number
repairs it. A structured record's phone field is compared the same way. This does not check
that a number belongs to the customer, which of two written numbers is primary, or a number
written in words (held). Offline tests; the 23 phone quotes from earlier live order chats all
still match.

## Fragility and instruction negation

The complete phrase recognizer supports `الطرد قابل للكسر`/`قابل للكسر`/`fragile` as true and
`مش قابل للكسر`/`mish fragile`/`mesh fragile`/`not fragile` as false. Case and
whitespace are interpreted on a copy. Exact JSON boolean/null field values retain
the existing structured path. Other wording is unsupported; this recognizer does
not understand arbitrary Arabic, Arabizi or English. Supported wording that
disagrees with the proposed boolean is invalid evidence.

Each actual raw occurrence is checked against the experiment's bounded prefix:

```text
(?<!\w)(?:ما\s*|مش\s+|(?:ممنوع|عدم)(?!\w)\s+|mish\s+|mesh\s+|bale\s+ma\s+|don't\s+|do\s+not\s+)$
```

Fragility also checks bare `not` because `not fragile` is a supported full phrase.
An omitted prefix invalidates the evidence. Identical excerpts in both negated and
unnegated contexts are ambiguous; no convenient first/last occurrence is selected.
This bounded guard does not cover every negation, punctuation, quotation, scope or
linguistic construction.

The application has no separate `delivery_instructions` field. Instruction text
continues through `original_address`/`clarified_address`. The same guard covers
these carriers and explicit `address_statements`; full supported negated wording
must remain verbatim in the proposed address. It is never rewritten into a positive
instruction. The experiment's flat instruction slot is not added to the schema.

`ممنوع` and `عدم` are whole-word prohibition markers. For example, the full
`ممنوع فتح الطرد` and `الرجاء عدم فتح الكيس قبل الدفع` remain valid instructions;
citing only `فتح الطرد` or `فتح الكيس قبل الدفع` from those sources is rejected.
Fully citing either instruction also cannot justify a proposed address that drops
its prohibition. Embedded marker substrings do not trigger the guard.

## Failure and verification boundaries

Missing input retains the existing `missing`/readiness behavior. Per-field
`rejected` reasons and `issues` distinguish `Invalid evidence: ...` from
`Ambiguity: ...`. Invalid evidence includes non-verbatim or unsupported attribution,
value mismatch, source identity failure and clipped negation. Ambiguity includes
conflicting references, separators/amounts/currencies and conflicting occurrences.

A rejected field retains its existing `invalid` hold, even when an earlier valid
value remains for reference. Valid independent changes still apply. Omission,
completion, semantic resolution/pass and trusted defaults cannot clear this hold.
Only a subsequent valid evidenced change clears it. Shared intent/review/address
judgment evidence retains its atomic prevalidation and failed-turn behavior.
Changed/held state invalidates checking and confirmation through the existing
coordinator; valid corrections require a new summary and subsequent confirmation.

Tests reproduce the tracked c06/r06 messages and exercise exact values, zero,
language bounds, ambiguity, provenance, correction holds and synthetic downstream
checker/review behavior. The unchanged historical alignment probe also runs against
the application source. All verification is offline; the complete repository suite
uses local synthetic HTTP where already required, with external sockets/DNS blocked.
No actual LLM, Google or company call is needed or made for this deterministic slice.
These checks do not establish general semantic correctness, extractor accuracy,
live integration or production readiness. T001/T007 remain unresolved.
