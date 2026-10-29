# Address assessment during collection

`AddressAssessor.assess_address` assesses a partial address before the order is
complete. It is separate from complete-order geographic routing. The configured
`IntakeGeography.assess_address` uses Luna/Azure and Google evidence with the
original geographic ledger, provider settings and evaluation ceilings.

The immutable request contains only original/clarified address, chronological
merchant address observations, supplied map link and trusted nullable country
context and current dialogue kind. Observations retain uncertainty and the grounded
place options to which a merchant answers. They are conversation context, not
asserted delivery facts. `address_evidence` alone never edits the address;
`address_statements` explicitly identifies source-evidenced locating statements
that can retain an omitted clarification change. Questions and an inability to
identify a candidate must not be labelled as statements. This distinction is
interpreted by the intake model and still needs broader language acceptance.
The request contains no fabricated complete order, customer identity,
phone, price, weight, company assignments or routing authority. Structured source
objects are reduced to address fields before observations enter the request.
Plain-text excerpts still depend on the intake model selecting relevant evidence.

The result includes code-owned `place_information`: descriptions and map links
copied from selected known provider findings (up to five, 4000 characters each).
This field is absent from the reasoning model's output schema. Models can select
known finding IDs but cannot write the displayed description. This describes a
candidate, not a merchant-confirmed destination. Current-input binding includes
the dialogue kind.

The result is sufficient, needs_detail, ambiguous or unavailable. It binds the
entire partial input and records evaluation time. Successful conclusions require
an actual country-scoped lookup. Sufficient results cite returned findings;
confirmation/choice questions use known finding IDs and labels quoted from those
findings. A plausible hotel is not silently accepted as a differently described
building. Evidence failure is unavailable, not proof of an invalid destination.
These consistency guards do not prove the model's geographic judgment is true.

`SingleOrderConversation(..., address_assessor=...)` runs this optional port after
applying the evidenced proposal. It can run while phone, weight or completion is
missing. Unchanged non-unavailable results are reused; changed address, map,
country or observations invalidate them. Stale returned results are refused.
Unavailable assessments may retry on a later turn and do not downgrade an existing
intake adequacy judgment. The accepted explicit-no-more-detail fallback remains.

A sufficient result permits attempted checking; it does not complete the order.
Explicit merchant completion and all other required details still gate semantic
review, complete-order checking, full summary and later confirmation. Semantic
review receives the current bound assessment to avoid mechanically demanding a
street after a usable landmark was identified. Route selection still uses the
separate complete-order operation and configured service policy.

The workspace host shares its six model-start ceiling with this operation and
retains the existing 48 KB host context limit. Collection/update replies are
constructed from actual stored changes, missing fields and current assessment.
A source-evidenced `place_question` receives the current provider description and
map link, or an explicit unavailable-information reply. `cannot_identify` asks for
a map pin, another landmark, nearby street or directions instead of repeating the
same candidate confirmation. Neither kind grants sufficiency or the accepted
no-more-detail fallback. An explicit completion answer is still needed. The
configured collection lookup requests locating information from Google; only
unchanged grounded output with verified source/country binding reaches the model.
Ordinary Places validation data remains internal. This query refinement is scoped
to collection assessment; complete-order routing uses the existing query behavior.
Pure review replies retain the existing model path. No completion, approval, company submission
or successful operations delivery is inferred from an acknowledgement.

The adapter validates a single action, or identical repeated JSON actions returned
by the provider, before dispatching once. Conflicting copies, wrappers and unknown
fields fail within the existing single output-correction limit. Safe diagnostics
record counts/status/codes, not address text or raw outputs. Google source links
remain ephemeral for inspection; explicit browser exports can include them.

Offline regressions and a bounded real-model/Google replay establish this wiring.
They do not establish broad language/geographic accuracy, production mappings,
real customer retention, live channels or company integration.
