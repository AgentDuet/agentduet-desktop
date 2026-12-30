# Platform integration contracts

This document records the behavior the desktop app depends on at the SDK boundary. Historical
observations are dated; they are not guarantees about a current deployment. Confirm platform
behavior with its owners before designing a new feature around it. Private deployment addresses,
internal implementation details and live account identifiers do not belong in this public guide.

## Business-account chat, not person-to-person chat

`Network.DDUET` carries business-account conversations. A person-to-person message in the mobile
app does not reach a desktop connector. A colleague replying as the business account can arrive
as ordinary inbound traffic, so do not assume every inbound event is from an external customer.

Demo this path by messaging the business account, not an individual's personal account.
This distinction was established with the platform team in August 2026.

## Identity: the account UID is the key, the email is a label

Use the stable account UID supplied by the SDK as the identity for DDUET. Display metadata may
contain a name or email, but either can be absent, and an email can reflect the staff member
replying on behalf of a business account. It must not select a different person's stored profile.

At the time of the August 2026 integration, business-account messaging required sign-in.
Authentication is not identity verification: no stronger verification signal was available to
the desktop connector. Do not infer one from a readable name or an email address.

## The first message can arrive through two event shapes

A `CONVO_CREATED` event can contain the opening message in `dataJson.title`, followed by the
ordinary text event with the same `sessionUid` and a different `msgUid`. One August 2026
observation had only the first event; another had both, about 35 ms apart.

Handle both shapes: briefly hold the opening title, and use it only if no ordinary text event
claims the conversation. Assuming both always arrive loses messages; treating both as independent
messages duplicates them. These observations are the reason for the deduplication logic.

## Offline delivery is bounded; directory and history reads are unavailable

Platform guidance received in August 2026 described queued delivery on reconnect, with a
24-hour retention window. Treat that as a dated integration limit to confirm, not a durable
archive guarantee. A laptop closed over a weekend can miss messages, and the desktop connector
has no supported history query with which to recover them.

The app's people list is therefore based on observed messages and locally written profiles.
Directory discovery and history backfill were deferred by product decision on 2026-09-09;
there is no outstanding request to build them. A concrete use case can reopen that decision,
but do not build a feature that assumes those capabilities will arrive.

## Routing and environments

Business-account binding and connector provisioning are separate responsibilities. A connector
can authenticate and subscribe successfully while receiving no messages because the business
account is not routed to it. This occurred during the September 2026 integration.

A public business-account slug identifies a conversation destination. The business account and
connector must belong to the same environment. A connector may serve more than one business
account, so preserve the appropriate `ba_uid` when sending; an ambiguous destination can be
rejected. These are integration constraints, not a reason to embed any live account identifier.

When diagnosing missing traffic, ask the platform owners to verify the binding. "Connected" is
not proof of end-to-end delivery. Exercise a real inbound message in an authorized test account.

## Outbound DDUET messages

The supported proactive-send shape omits `session_uid` and supplies the target account UID as
`participant`; the platform creates the conversation as needed. The integration established in
August 2026 did not have WhatsApp's customer-service-window or template requirement. Reconfirm
channel policy before extending the product; do not transfer assumptions between networks.

## WhatsApp inbound uses Meta's webhook envelope

The SDK receives the nested envelope, rather than a flat text object:

```
entry[].changes[].value.messages[].text.body        message text
entry[].changes[].value.contacts[].wa_id            participant identifier
entry[].changes[].value.metadata.phone_number_id   platform ID, NOT a telephone number
```

Iterate entries, changes and messages: batching is part of the shape. The first successful
integration in September 2026 established the fixture in `tests/test_rules.py`; its identities
are now synthetic, following [the fixture conventions](test-data.md).

Do not display `phone_number_id` as the subscriber's line. The line is learned from call events.
A 16-digit platform identifier must fail the telephone-number length check, but the length check
alone cannot distinguish every shorter identifier from a telephone number.

Status webhooks may contain no `messages` array; never treat them as message text. The desktop
integration did not receive delivery receipts in September 2026. Sandbox accounts may also
restrict senders, so verify test-account eligibility as well as connector routing.

## OAuth and connector selection

The desktop implementation uses PKCE, token exchange and refresh, and an ephemeral loopback
callback. Public production sign-in was exercised end to end on 2026-09-10. The configured
`AGENTDUET_OAUTH_URL` selects the sign-in environment; never copy a private development address
into public setup instructions or change an owner's environment to troubleshoot a test.

Sign-in can provision a connector without provisioning its message routing. A connector claim
can also remain attached to a refresh-token family after an upstream assignment changes.
Re-signing-in alone may return the same claim. Ask the platform owners to resolve that stale
assignment, and check `connector.environment()` before and after an authorized change.
A signed-in install uses the token's connector claim rather than the manual connector setting.

Use a temporary `AGENTDUET_HOME` for integration experiments. Never repurpose an owner's existing
connector, credentials or recordings as test fixtures.

## SDK version and endpoint configuration

`pyproject.toml` is the dependency authority. A clean install must include the SDK's DDUET
message types, not merely the earlier voice and WhatsApp types. This is why the dependency
asks for at least 1.1; an older SDK once made daemon startup fail at import time. It also stays
below 2, because SDK 2.0 removes `subscriber_id`, which the call and message code reads. The range
names no beta, because pip then installs newer betas too.

Use the supported `AGENTDUET_BASE_URL` / `SessionManagerConfig.base_url` configuration for an
explicit test environment. The SDK supplies the production default. Do not replace these API
contracts or public production configuration with redaction placeholders.
