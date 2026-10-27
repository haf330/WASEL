# Invented complete-order checking fixtures

`request.json` contains a complete synthetic WhatsApp order, established synthetic
account context, explicit LB delivery-country context and invented company
definitions. The international phone is invented US example data; phone origin
and delivery country are independent. No real merchant, address or routing rule
is represented.

`resolved.json`, `unresolved.json` and `failed.json` replay predetermined geographic
reports bound to that request. Partial reports intentionally retain the supplied
synthetic branch while lacking a route. They perform no reasoning or live lookup.
See `docs/order-checking.md` for the runnable command and failure profiles.
