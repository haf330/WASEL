# Address collection and assessment

The order chat collects the merchant's original address, clarifications and supplied map
link through `propose_order_changes`. The proposal cites the merchant's messages. Code
validates the evidence before applying changes and can ask the model for one correction.
The collection form omits address-quality judgments and place selection.

After the merchant confirms the summary, the confirmed-order worker runs the configured
order checker. When geography is enabled, the resolver checks the complete order against
the company reference. See [confirmed background orders](confirmed-background-orders.md).

The optional `AddressAssessor.assess_address` interface remains available for callers
that need to assess a partial address. It can request geographic evidence through its own
provider. The service order chat collects the address directly.
