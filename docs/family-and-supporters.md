# Families and supporters

A family uses Huey Books without a school. A **parent** account holds up to
four **children**, each a first-name-only `PublicReader` with `parent_id` set.
A child has no login or email: they use Huey on the parent's device. The parent
can invite up to six **supporters** per child, such as grandparents, who are
emailed when the child logs reading and can send encouragement back.

## Records

| Table | Holds |
|---|---|
| `parents`, `public_readers` | The parent and children (joined-table user inheritance) |
| `supporter_invitations` | Emailed invitations: hashed single-use token, 14-day expiry, the supporter's name and the nickname the child knows them by |
| `supporter_reader_association` | An accepted supporter link: nickname, `is_active` (paused when false), `allow_free_text`, alert channels |
| `events` titled `Reader timeline event: Reading logged` | The child's reading log; the outbox turns each into a `CollectionItemActivity` and supporter alerts |

## API

Parent endpoints need a signed-in parent and only ever see that parent's
children; another account's child id returns 404.

| Endpoint | Does |
|---|---|
| `GET/POST /v1/family/children`, `PATCH/DELETE /v1/family/children/{id}` | List, add, edit and permanently delete children |
| `GET /v1/family/children/{id}/supporters` | Linked supporters and pending invitations |
| `POST /v1/family/children/{id}/supporter-invitations` | Email an invitation; resending to the same address replaces the old link |
| `DELETE /v1/family/children/{id}/supporter-invitations/{invitation_id}` | Withdraw a pending invitation |
| `PATCH/DELETE /v1/family/children/{id}/supporters/{supporter_id}` | Pause, limit to ready-made messages, rename or remove a supporter |
| `POST /v1/supporter-invitations/preview`, `/accept` | No sign-in: the emailed token, sent in the body, is the credential |

Accepting links the invited address to the child. A new address becomes a
`Supporter` account; an address that already has an account is linked to it
without changing it or signing anyone in, and the response is the same either
way.

## Privacy rules

- Supporters see the child's first name, the book, and the emoji and word the
  child chose. They never see age, reading level, other supporters or a school.
- The parent decides who is a supporter, can pause or remove one at once, and
  sees every message.
- Deleting a child hard-deletes their profile, reading log and timeline events,
  the encouragement sent for those logs, their reading activity and their
  supporter links and invitations.

## Emails

`app/services/family_emails.py` renders family emails from one frame: a Huey
header, one message, one large action and a footer saying why the email came.
Each has a plain-text alternative. Links in these emails never change anything
on a plain GET, because mail scanners open links before people do.
