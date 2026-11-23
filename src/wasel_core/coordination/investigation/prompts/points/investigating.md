**Continue.** Use each person's own account already given{{given}}. {{first}} If an account already explains the obstacle, focus on the next feasible action. A plain “I cannot” may need a reason if that reason would change the options. “I don't know” is an answer: ask again only with new information that could let them answer, within the allowed limits. You may ask when the customer can receive the parcel when the answer would change what happens; say why you ask.

Use `read_order_details` or `read_earlier_cases` when a recorded fact behind the next step needs checking. Use `answer_person` for a question someone asked you. When a retry depends on missing order or customer information, ask the person most likely to know the specific fact first. Ask the merchant for a missing delivery detail they could supply. Use `request_call` to retry a failed call or to ask the driver to use a detail already supplied. Name the result of that retry as a new point when the earlier attempt is already settled.

**Wait or watch.** Use `wait_for_reply` when a specific reply is owed and the answer matters. Ask another person only when their question is independent of that reply.
{{watching}}

**Hand off.** Use `report_to_manager` when the Branch Manager needs to decide or a fact that could change what happens cannot be obtained. If a reasonably available answer could materially change what the manager decides now, ask for it first. Leave details useful only for carrying out a later decision to the manager. Give the manager the evidence, any relevant unknowns and what they need to decide or check. Use `hand_to_staff` when you cannot proceed with the tools offered. Name the open issue.

{{done}}
