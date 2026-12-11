# KumoMTA: meaning and completeness of evidence

English · [Русский](kumomta-evidence-completeness-ru.md)

This study reviewed official documentation and source code. No KumoMTA installation, integration run, SMTP requests, or real email sends were performed. The platform keeps its local `fake_email`. A real pilot was deferred at the user's direction.

The review covered official repository [`KumoCorp/kumomta`](https://github.com/KumoCorp/kumomta) at commit [`b6034bb762e9f6343d8e0f5bca50178148e3086e`](https://github.com/KumoCorp/kumomta/commit/b6034bb762e9f6343d8e0f5bca50178148e3086e). The findings apply to this SHA and the specific settings cited in the sources. Other builds and configurations need separate verification.

## Distinguishable events

The official [log record reference](https://github.com/KumoCorp/kumomta/blob/b6034bb762e9f6343d8e0f5bca50178148e3086e/docs/reference/log_record.md) distinguishes event types and protocols:

| Event or field | What it reports | What it cannot establish on its own |
| --- | --- | --- |
| `Reception` | An observation while processing an inbound SMTP or HTTP message | Final success response to the client, subsequent delivery, or reading |
| `Delivery` | Successful completion of an attempt under the active transport and policy | Placement in the recipient's Inbox or reading by a person |
| `Bounce` | A permanent failure and the end of delivery attempts for the message | Whether the MTA ever accepted the original intent |
| `TransientFailure` | A temporary problem during a delivery attempt | Authorization for the application to create another copy of the email |
| `Expiration` / `AdminBounce` | Queue expiration or administrative termination | That no other acceptance of the same intent exists |
| `Feedback` | A parsed ARF feedback report | Whether the email was opened or read |
| `Rejection` | A negative response to a particular inbound SMTP command | A complete search across all attempts for the logical intent |
| `delivery_protocol` | The transport, such as `ESMTP`, `Maildir`, or `Lua` | A universal interpretation of the `Delivery` label |

Retain the association between the platform intent, specific attempt, recipient, MTA node, protocol, and response. A `RCPT TO` rejection or final DATA response applies to its own attempt and scope. Losing a connection does not extend that result to other requests.

## Reception and the final SMTP response

In the reviewed [SMTP server](https://github.com/KumoCorp/kumomta/blob/b6034bb762e9f6343d8e0f5bca50178148e3086e/crates/kumod/src/smtp_server.rs#L3400), the call that logs `Reception` with code 250 occurs before `QueueManager::insert_or_unwind`. Queue insertion can still fail at that point. The handler allows a temporary negative response or a connection close. The final positive SMTP response is written to the client later in the same function.

A `Reception` record therefore needs further correlation before it can support a claim that the client received final acceptance. An adapter must define the exact acceptance point and verify the spool and queue results, the final DATA response, routing configuration, and partial-result handling. The record provides a positive observation within those limits.

Delivery also depends on policy. The [`smtp_client_rewrite_delivery_status` event](https://github.com/KumoCorp/kumomta/blob/b6034bb762e9f6343d8e0f5bca50178148e3086e/docs/reference/events/smtp_client_rewrite_delivery_status.md) can change the code used in subsequent processing. The [SMTP dispatcher](https://github.com/KumoCorp/kumomta/blob/b6034bb762e9f6343d8e0f5bca50178148e3086e/crates/kumod/src/smtp_dispatcher.rs#L1511) implements this behavior. A future pilot must capture the actual peer response, applied policy, and protocol alongside the final log record label.

## Why a missing record remains UNKNOWN

The reviewed version documents several ways a search can miss a record:

- Logging may be unconfigured. Selected event types and filter callbacks can exclude events, and a filter or configuration error can also suppress a record. [`logging/disposition.rs`](https://github.com/KumoCorp/kumomta/blob/b6034bb762e9f6343d8e0f5bca50178148e3086e/crates/kumod/src/logging/disposition.rs#L52)
- Shipping to a collector can be filtered, and log hooks use a queue and retries. An external collector can lag behind the MTA. [Log shipping reference](https://github.com/KumoCorp/kumomta/blob/b6034bb762e9f6343d8e0f5bca50178148e3086e/docs/faq/shipping_logs.md)
- Local logs are segmented and compressed. The active segment and its completed portion need separate consideration when reading. [Log operations](https://github.com/KumoCorp/kumomta/blob/b6034bb762e9f6343d8e0f5bca50178148e3086e/docs/userguide/operation/logs.md)
- A record larger than `max_record_size` is dropped, with the separate counter `log_record_dropped_too_large`. [Size limit reference](https://github.com/KumoCorp/kumomta/blob/b6034bb762e9f6343d8e0f5bca50178148e3086e/docs/reference/kumo/configure_local_logs/max_record_size.md), [source path](https://github.com/KumoCorp/kumomta/blob/b6034bb762e9f6343d8e0f5bca50178148e3086e/crates/kumod/src/logging/files.rs#L313)

Enabled logging and a working HTTP collector cannot establish completeness for the time interval in question on their own. `NOT_ACCEPTED_PROVEN` would require a separately verified completeness contract covering the set of nodes, accounts, and recipients, the time interval, the absence of dropped records, confirmed completion of log delivery, and exact correlation with all attempts for the intent. This review did not establish such a contract. An empty search result remains `UNKNOWN`.

## Identity, event replay, and durability

The log record's `id` identifies the message in the spool. It does not identify each log entry. `session_id` correlates a connection and can be shared by several messages. `nodeid` identifies the node. As a result, `(nodeid, id)` cannot distinguish `Reception`, delivery attempts, and feedback for one message.

A future integration must preserve stable event identity across redelivery. One possible contract uses the original position in an immutable segment or a UUID assigned once by the producer or shipper and preserved during replay. Generating a new UUID on every receipt would break that contract. A content hash helps verify integrity. It cannot prove that two identical records describe the same event.

The [`deferred_spool` option](https://github.com/KumoCorp/kumomta/blob/b6034bb762e9f6343d8e0f5bca50178148e3086e/docs/reference/http/kumod/schemas/InjectV1Request.md#L91) separately documents the risk of losing accountability if a failure occurs before the spool write. A future experiment must explicitly keep this option off and separately verify spool durability, queue behavior, fsync and storage, and process recovery. Setting it to `false` alone cannot demonstrate the durability of the entire installation.

The reviewed materials did not establish an atomic dispatch deduplication contract keyed by the platform's logical `intent_key`. The finding is limited to the material reviewed. Other versions or extensions of KumoMTA may have different capabilities. This review provides no basis for enabling `supports_idempotent_dispatch`.

## Requirements for a future pilot

1. Pin the build, configuration hash, and node, tenant, account, and region scope. Correlate one intent with the specific SMTP or HTTP attempts.
2. Define the acceptance point and verify response loss, queue or spool errors, partial results, and retries using a controlled receiving mailbox.
3. Confirm the source of a stable event ID and verify that the log shipper recovers with redelivery.
4. Test delayed, filtered, and dropped events and document the conditions that establish completeness.
5. Retain independent requests, receipts, received messages, and a negative control. A PostgreSQL status or log label alone does not prove that no duplicate exists.

Until that pilot, the platform keeps a strict `UNKNOWN` hold on an empty KumoMTA result. This source review is complete within the limits above. A real MTA adapter, operational run, and external verification remain separate work.
