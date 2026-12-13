# Families and supporters

A family uses Huey Books without a school. A **parent** account looks after up
to four **children**, each a first-name-only `PublicReader`. A child has no
login or email: they use Huey on a grown-up's device. Any number of grown-ups
can look after the same child, and a grown-up can look after children from
more than one household, so nothing assumes one or two parents per family.
The grown-ups can invite up to six **supporters** per child, such as grandparents, who are
emailed when the child logs reading and can send encouragement back.

## Records

| Table | Holds |
|---|---|
| `parents`, `public_readers` | The grown-ups and children (joined-table user inheritance) |
| `reader_guardians` | Who looks after which child: one row per grown-up and child, with who added them. Every ownership check reads this table |
| `guardian_invitations`, `guardian_invitation_readers` | An emailed invitation for another grown-up, and the children it covers: hashed token, 14-day expiry |
| `supporter_invitations` | Emailed invitations: hashed single-use token, 14-day expiry, the supporter's name and the nickname the child knows them by |
| `supporter_reader_association` | An accepted supporter link: nickname, `is_active` (paused by the parent when false), `allow_free_text`, `allow_email` (paused by the supporter when false), `last_alerted_at` |
| `events` titled `Reader timeline event: Reading logged` | The child's reading log; the outbox turns each into a `CollectionItemActivity` and supporter alerts |
| `supporter_reactions` | A cheer: one per supporter per reading log, an emoji key, an optional note of up to 280 characters, and when the child saw it |

## API

Parent endpoints need a signed-in parent and only ever see the children that
parent looks after; any other child id returns 404. The four-child cap counts
every child the grown-up looks after.

`readers.parent_id` still records the grown-up who created a child. A trigger
(`mirror_reader_parent_to_guardians`) copies it into `reader_guardians`, so code
that creates children by setting `parent_id` keeps working; read ownership from
`reader_guardians` only.

| Endpoint | Does |
|---|---|
| `GET/POST /v1/family/children`, `PATCH/DELETE /v1/family/children/{id}` | List, add, edit and permanently delete children |
| `GET /v1/family/children/{id}/supporters` | Linked supporters and pending invitations |
| `POST /v1/family/children/{id}/supporter-invitations` | Email an invitation; resending to the same address replaces the old link |
| `DELETE /v1/family/children/{id}/supporter-invitations/{invitation_id}` | Withdraw a pending invitation |
| `PATCH/DELETE /v1/family/children/{id}/supporters/{supporter_id}` | Pause, limit to ready-made messages, rename or remove a supporter |
| `POST /v1/supporter-invitations/preview`, `/accept` | No sign-in: the emailed token, sent in the body, is the credential |
| `GET /v1/family/children/{id}/cheers`, `POST .../cheers/seen`, `DELETE .../cheers/{cheer_id}` | The cheers a child received; mark them seen; remove one |
| `POST /v1/cheers/preview`, `POST /v1/cheers` | No sign-in: show the reading a cheer link is for, then send the cheer |
| `POST /v1/cheers/email-preferences` | No sign-in: pause, resume or stop supporting, from the email footer |
| `POST /v1/cheers/unsubscribe?t=` | RFC 8058 one-click unsubscribe from the mail client; pauses the emails |

Accepting links the invited address to the child. A new address becomes a
`Supporter` account; an address that already has an account is linked to it
without changing it or signing anyone in, and the response is the same either
way.

## Grown-ups

Every grown-up on a child has the same rights over it: profile, reading log,
supporters and cheers. A child can have up to four grown-ups.

| Endpoint | Does |
|---|---|
| `GET /v1/family/children/{id}/guardians` | The child's grown-ups, whether you can remove each, and pending invitations |
| `POST /v1/family/guardian-invitations` | Email an invitation covering one or more of your children; inviting the same address again replaces your earlier one |
| `DELETE /v1/family/guardian-invitations/{id}` | Withdraw an invitation you sent |
| `DELETE /v1/family/children/{id}/guardians/{user_id}` | Leave (your own id), or remove a grown-up you invited |
| `GET /v1/family/co-guardians` | Grown-ups who share a child with you; `POST /v1/family/children` takes `share_with` to add a new child for them too |
| `POST /v1/guardian-invitations/preview` | No sign-in: the inviter's first name and a masked address, never the children's names |
| `POST /v1/guardian-invitations/accept` | Signed in with the invited address only |

Accepting grants control of a child, so unlike a supporter invitation the link
alone is not enough: the person signs in with the invited address. A public,
student or supporter account becomes a parent account; staff and school
accounts are refused.

Nobody can be locked out by another adult: anyone can leave, a grown-up can
remove only someone they invited, and nobody can remove the grown-up who
created the child. Deleting a child is allowed only for its last grown-up.

A plan stays with whoever pays. `GET /v1/family/membership` returns
`supported_by` with the payer's name when another grown-up on one of your
children supports Huey and you don't.

## Cheers

When a reading log is processed, each active supporter with emails on gets an
alert, at most one a day (`last_alerted_at`). The alert's emoji buttons and
"write a note" link open the cheer page with a signed token
(`app/services/signed_links.py`) that names one supporter and one reading log
and lasts 14 days; the footer links carry a separate 180-day token that can
only change that supporter's emails for that child. These tokens are not
access tokens: they can't sign anyone in, so a forwarded email exposes nothing
else. The cheer is sent only when the supporter taps Send on the page.

A cheer emails every grown-up who looks after the child with exactly what was sent. A supporter limited to
ready-made messages can only send one of `READY_MESSAGES` in
`app/services/cheers.py`. Emoji travel as keys such as `star_struck`, never as
raw characters.

## Supporting-family plan

Every family feature is free. A parent can optionally pay for a supporting-family plan, which changes nothing in the app.

- `GET /v1/family/membership` returns whether the family is supporting, and the plans on offer. The plans come from `STRIPE_FAMILY_PRICE_IDS`; when that is empty, no plans are listed.
- `POST /v1/family/membership/checkout` with a `price_id` returns a Stripe Checkout URL. The session's `client_reference_id` is the parent's id, so the existing `checkout.session.completed` webhook links the subscription to the parent.
- `POST /v1/family/membership/portal` returns a Stripe billing portal URL, so the parent can change their card or cancel.

## Privacy rules

- Supporters see the child's first name, the book, and the emoji and word the
  child chose. They never see age, reading level, other supporters or a school.
- The parent decides who is a supporter, can pause or remove one at once, and
  sees every message.
- Deleting a child hard-deletes their profile, reading log and timeline events,
  the cheers sent for those logs, their reading activity and their
  supporter links and invitations.

## Emails

`app/services/family_emails.py` renders family emails from one frame: a Huey
header, one message, one large action and a footer saying why the email came.
Each has a plain-text alternative. Links in these emails never change anything
on a plain GET, because mail scanners open links before people do.
