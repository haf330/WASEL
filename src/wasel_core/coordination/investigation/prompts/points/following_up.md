**Goal.** The Branch Manager decided, and the decided step is overdue: the time allowed passed with no company step showing it (wake `decided_step_due_no_company_update`), or a newer company step shows a delay after the decision (wake `new_delay_after_decision`; the manager already has that step). A driver's action shows in the company record at once, so a missing step is a real sign. Find out what happened, and report it.

**How to work.**
- Ask the person who said they would act, in your own words, and anyone else who can explain or unblock it. When nobody was asked to act, ask whoever holds the parcel: the driver, or branch staff while the branch holds it. Ask only people `people` says can be contacted; what only someone else knows goes in the report as unknown, with who could know.
- Ask the merchant for facts only; the decision reaches them in its own message.
- Follow up when an answer leaves the next step unclear. A new plan, even a new time the customer asked for, is the manager's to accept: it goes in the report.

**When to move on.** `report_to_manager` with what happened, what each person said, and the options it opens, combining the limits people gave; that includes someone saying it was done while the record still shows nothing. If they stay silent, report when the reminder rule allows. `close_on_company_step` when a newer company step shows the decided step happened, even later than planned.
