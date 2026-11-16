# Confirmed-order change history

The synthetic single-order conversation can retain business evidence after its task closes.
This is a local storage capability. It does not authenticate actors, change company orders,
or provide a history screen. Real customer-data retention still requires approval.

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
snapshot during concurrent processing. There is no public endpoint or user-facing viewer.

A history storage error stops confirmation handoff and invalidates usable review checks.
The host reports the failed turn; it must not treat that failure as a saved or submitted order.
As with existing storage, an uncertain commit is not permission to resend a company request.
Offline tests cover correction/restart/closure, draft deletion, storage failure, immutable and
idempotent writes, later confirmations, merchant isolation, malformed evidence and upgrades.
No language-model behavior changed, and no live calls are required for this record increment.
