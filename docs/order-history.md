# Confirmed-order change history

The synthetic single-order conversation can retain business evidence after its task closes.
This is a local synthetic storage and inspection capability. It does not authenticate actors
or change company orders. Real customer-data retention still requires approval.

Pass `history_store=SQLiteOrderHistory(database)` to `SingleOrderConversation`. The workspace
playground supplies it when synthetic submission is enabled. A conversation with a submitter
or background confirmation handler refuses handoff without a history store. Review-only
conversations can remain transient.

Before invoking the background handler or initial submitter, confirmation saves an archive:

- Accepted field values before and after each change, revision and application time.
- The supporting merchant messages, their receipt times and exact quoted excerpts.
- Each recorded business summary, its order snapshot and send evidence.
- The approving merchant message and its exact summary correlation, supplied actor and time.

The archive contains business evidence, not model reasoning or provider payloads. Actor identity
comes from trusted host context; this is not proof of real authentication or message delivery.
Receipt time and application time have different meanings. Rejected proposals are not recorded
as accepted business changes. Company routing catalogs and semantic-review diagnostics are
not copied into the archive.

Draft checkpoints carry summary history alongside the existing intake trace. Existing draft
cleanup removes these draft copies. Confirmed archives survive task closure and draft cleanup.
Older checkpoints without the history metadata are marked `complete=False`; missing summaries
or change times are not invented. Previously closed orders cannot be backfilled from this feature.

## Storage and reading

SQLite schema 17 adds an append-only confirmation archive. Existing synthetic databases require
`SQLiteDatabase.upgrade(path, dataset="synthetic")` before use. The migration preserves prior
records; it does not reconstruct history. Repeated saves of identical confirmation evidence
are idempotent. A conflicting archive is refused. Each later confirmation gets a separate
archive, leaving earlier evidence intact.

`SQLiteOrderHistory(database).load(review_key)` returns the retained confirmations, scoped to
merchant and draft. `timeline(review_key)` returns those records and the existing submission
execution, with `submission_history_reference` linking its approval to the matching archive.
No matching archive is represented by `None`; absent legacy history has `history_available=False`.
Submission requests, parameters, attempts and outcomes remain in their existing journal.
The timeline is a trusted local read after a serialized turn. Its two reads are not an atomic
snapshot during concurrent processing. The independent viewer below uses one read transaction
instead and also reads saved reconciliation evidence. There is no public production endpoint.

A history storage error stops confirmation handoff and invalidates usable review checks.
The host reports the failed turn; it must not treat that failure as a saved or submitted order.
As with existing storage, an uncertain commit is not permission to resend a company request.
Offline tests cover correction/restart/closure, draft deletion, storage failure, immutable and
idempotent writes, later confirmations, merchant isolation, malformed evidence and upgrades.
No language-model behavior changed, and no live calls are required for this record increment.

## Read-only local viewer (CH2)

For the owner/developers inspecting invented records, run this from the application root:

```sh
python -m wasel_runtime.order_history_viewer \
  --database PATH_TO_SYNTHETIC_APPLICATION.sqlite3 \
  --merchant fixture-merchant --dataset synthetic --port 8770
```

Open the printed localhost address. Choose an existing schema-17 application database from
the synthetic playground or simulator workflows. The viewer never creates or upgrades it.
An empty database shows no confirmed orders; the viewer does not seed sample records.
The dataset argument is the operator's assertion that the data is invented, not content
detection. Use no real customer data. No model keys, company server or live intake process
are needed. Stop the viewer with Ctrl-C.

The process fixes one merchant scope at startup. The order list includes confirmed orders
with accepted, rejected, failed, unknown or absent submission evidence. Unconfirmed drafts
are excluded. Search locally by customer, UTC confirmation date, draft ID or recorded company
number. Company numbers can be unavailable before acceptance or a saved successful lookup.
The timeline shows accepted field values before/after, supporting messages and excerpts,
summary preparation, exact summaries and approval. Expand technical details for identifiers,
summary/send correlation, creation requests, translated parameters and attempt records.
Repeated confirmation snapshots do not duplicate the same change or summary event.

The original submission outcome and a later saved reconciliation appear separately. A found
lookup can supply a company number while the original creation result remains unknown.
The view also states whether that lookup was applied to the local case. It performs no new
lookup. A dispatch-start record is not proof of network delivery. Missing submission evidence
does not mean success, failure or that no submission happened.

Legacy confirmed reviews/cases remain selectable without an archive. Their missing history
is labelled unavailable; no old summary or approving message is reconstructed. Incomplete
archives carry a warning. Unknown timestamps form the final timeline group and are not
assigned a made-up chronological position. Times are UTC; receipt, preparation, application
and approval times keep their separate meanings. Selected merchant messages are not a full
chat or parcel lifecycle. Actor and send records do not establish real identity or delivery.

Each page reads list and detail in one SQLite snapshot, using `mode=ro` and `query_only`.
Reload to see later saved evidence. The server binds only to `127.0.0.1`, checks local Host
and browser origin/fetch context, serves GET pages only and rejects mutation methods. Stored
text/JSON is escaped; no scripts, remote resources or CORS access are enabled. Responses use
`no-store`, and searches/references are not logged. There is no editing, reconfirmation,
retry, company action or model call. These are local boundaries, not production authentication
or protection against other users/processes that can access this computer.

Unreadable or malformed evidence shows an error, not an empty history or inferred outcome.
Check the database offline and reload. The viewer currently scans the selected merchant's
saved records per request; it is intended for local synthetic inspection, not a large
production order search. Broader lifecycle history, production retention/authentication,
observability, batch intake and existing-order amendments remain deferred.
