# Public examples and test data

Use fictional people and synthetic account identifiers in fixtures, comments and documentation.
When a real incident motivates a regression test, preserve the structure and explain the failure;
do not copy the participants' contact details or live platform identifiers.

## Telephone numbers

The sanitized examples use `+1 202 555 0101` through `+1 202 555 0107`. The `555-0100` through
`555-0199` range is reserved for fictional, non-working numbers by
[NANPA](https://www.nanpa.com/numbering/555-line-numbers). Do not assume that an arbitrary
plausible number is unassigned just because it looks like a placeholder.

Keep each identity distinct, and keep all its representations consistent: `+12025550101`,
`12025550101`, `2025550101`, and `+1 202 555 0101` represent the same example. These replacements
exercise country-code-independent matching; existing regional-format tests remain in place.
The eight- and seven-digit suffixes in the owner-matching test are boundary-test fragments,
not additional telephone numbers to dial.

## Names and platform identifiers

Alex Morgan, Mira Shah and Tan Wei Ming are fictional fixture identities. Preserve case variants,
partial-name matches, duplicate-name ambiguity and vCard name ordering when changing a fixture.
Contributor credits and author bylines are not fixture data.

Use synthetic UUIDs such as `00000000-0000-4000-8000-000000000001`. Numeric platform identifiers
are synthetic too: the WhatsApp phone-ID regression intentionally uses the **16-digit** value
`1000000000000001`, which must be rejected as a telephone number. Preserve that length and keep
the webhook's field types and nested arrays intact.

Example Mobile is a fictional label used only to exercise transcription-hint filtering.
Describe partner-driven requirements generically; do not name commercial partners in examples.

Never use these fixtures to contact a live service. Keep test app data in a temporary
`AGENTDUET_HOME`; no cleanup of fixtures requires changing an installed app's settings or data.
