# Billing accounts and school sponsorship

Status: proposed ([ADR 0004](adr/0004-billing-accounts-and-school-sponsorship.md)).
[School billing and access](school-billing.md) remains the authority for how
access is resolved; this document adds who pays.

## Goals

- One school pays for another, for example a school that invited it.
- An organisation, or a person (a parent, a parents' association treasurer, a
  local business), pays for one or more schools from one account.
- A sponsor with no school in mind pays for "a school that needs it", and
  staff place it with one.
- Nobody who wants to pay is made to wait: a sponsor pays straight away, and
  the school can say no thanks afterwards.
- Payers manage their own card, invoices and cancellations without seeing the
  school's billing, and schools never see the payer's card.

Out of scope here: one invoice covering several schools and discounts for
sponsoring several schools, which [sponsorship programmes](sponsorship-programmes.md)
cover, sponsoring a school that is not yet on Huey
(use an invitation, see [Invitations](#invitations)), and moving existing
subscriptions between payers.

## Model

```
billing_accounts ─┬─< billing_account_members        (person and organisation accounts)
                  ├─< billing_account_invitations    (pending emailed invitations)
                  ├─< school_sponsorships >── schools (beneficiary)
                  ├─< school_billing_attempts         (payer of each attempt)
                  └─< subscriptions                   (payer of each subscription)
```

| Table | Columns and constraints |
| --- | --- |
| `billing_accounts` | `id` uuidv7; `owner_kind` in `school`, `organisation`, `person`; exactly one of `school_id`, `organisation_id`, `owner_user_id`, matching `owner_kind` (CHECK), each partially unique, so an owner has at most one account; `display_name` shown to sponsored schools; `billing_email`; `stripe_customer_id` nullable, unique; `created_by`; timestamps |
| `billing_account_members` | `(billing_account_id, user_id)` PK; `role = 'admin'`; `granted_by`; timestamp. Only for organisation and person accounts |
| `billing_account_invitations` | `id`; `billing_account_id`; lower-cased `email`; `token_hash` (SHA-256 of the emailed token, unique); `invited_by`, `accepted_by`; `created_at`, `expires_at` (14 days), `accepted_at`, `revoked_at`. Partial unique: one pending invitation per account and email |
| `school_sponsorships` | `id` uuidv7; `billing_account_id`; `school_id` beneficiary; `status` in `offered`, `accepted`, `declined`, `withdrawn`, `expired`, `ended`; `message`; `offered_by`, `responded_by`; `offered_at`, `responded_at`, `expires_at` (offer only), `ended_at`; for a sponsorship earmarked for a purpose, `purpose`, `country_code` (prices it), and until staff place it `stripe_subscription_id` and `paid_through`. `school_id` is null until a purpose sponsorship is placed (CHECK: a school or a purpose). Partial unique: one `accepted` sponsorship per school; one open (`offered` or `accepted`) sponsorship per account and school |
| `school_billing_attempts.billing_account_id`, `.school_sponsorship_id` | Payer of the attempt and, for a sponsor, the sponsorship it funds. Backfilled to the school's own account where one exists |
| `subscriptions.billing_account_id`, `.school_sponsorship_id` | Payer of the subscription, set once from the attempt on the webhook and never cleared by later events. Backfilled only where the subscription's school owns the account whose Stripe customer it is on |

`school_billing_accounts` is backfilled into `billing_accounts` with
`owner_kind = 'school'` and the same Stripe customer. Until a later contract
migration drops it, new school accounts are written to both tables, so a
rollback to the previous release keeps finding each school's customer. A
school account's authority is the school's existing `billing` permission, so it
has no member rows.

Whether a sponsorship is currently paying is not stored: it is the state of the
latest subscription funded by it (paid and unexpired, lapsed, or none yet), so
the lapse sweep, cancellations and webhooks need no extra transition. An
offer past `expires_at` (30 days) is shown as expired when read and is marked
`expired` when either side next acts, so no sweep is needed. Payment wins: an
`invoice.paid` for a sponsorship that expired or was withdrawn while its
checkout or invoice was still open makes it `accepted`, so the school can still
say no thanks and a purpose still reaches staff. If the school declined or
already has another paid sponsor, staff are emailed to move or refund it.

Person accounts serve the "family payer" in
[ADR 0003](adr/0003-separate-education-library-and-billing-ownership.md). Legacy
family subscriptions keep `parent_id` and are not migrated.

### Who can act

| Action | Who |
| --- | --- |
| Create a person account | Any signed-in, active user, for themselves (one each) |
| Offer from a school account | Anyone with `billing` permission on the paying school |
| Create an organisation account | A manager of that organisation, once; platform staff |
| Use a school account | Anyone with `billing` permission on the owning school |
| Manage an organisation or person account | Its billing admins; platform staff |
| Invite or remove billing admins | Billing admins. The last admin, and a person account's owner, cannot be removed |
| Accept an invitation | The invited address, signed in, active and not a student |
| View, decline or say no thanks to sponsorships of a school | Anyone with `billing` permission on the beneficiary |
| See unplaced sponsorships and place them; filter schools by sponsor | Platform staff |

Organisation management never implies billing administration, and billing
administration grants no catalogue, staff or student access.

## Sponsorship lifecycle

```
offered ──pays──> accepted ──(subscription renews, may lapse)
   │   (unpaid)      │
   ├─decline──> declined          accepted ──no thanks──> ended
   ├─withdraw─> withdrawn             (renewal stops; the paid period stands)
   └─30 days──> expired
```

`offered` means started but not paid. Payment accepts it; the school is not
asked first.

1. **Start.** A payer picks a school, or describes a purpose. A school is
   refused when it already has an accepted sponsor or a paid subscription of
   its own; the payer is pointed at the purpose option so the money still
   lands. A school whose offer is priced in another currency from the payer's
   live subscriptions is refused, because a Stripe customer cannot hold both.
   Nobody is emailed yet. An account may hold at most 20 unpaid sponsorships;
   paid ones are unlimited.
2. **Pay.** The payer starts a card checkout or a net-terms invoice straight
   away. For a school this reuses the school billing attempt on the
   beneficiary, so price selection (the beneficiary's country offer), the
   free-access trial and every webhook transition apply unchanged. Three
   things are payer-scoped:
   - The Stripe customer is the payer's, and the invoice path updates the
     customer's name and email from the account, never from the school.
   - Idempotent replay matches only the same payer's attempt. A key reused by
     another payer is a conflict.
   - The school still admits one open attempt at a time, so two payers cannot
     both be charged. A request that meets another payer's open attempt gets a
     conflict naming whose payment is in progress, never that attempt's
     checkout or invoice URL.
   A net-terms invoice gives the school access while it is unpaid, as it does
   for a school paying itself. A sponsorship may open one invoice that is never
   paid: once a sponsor's invoice is voided or uncollectible, that sponsorship
   can only pay by card.
3. **Funded.** On `checkout.session.completed` or `invoice.paid`, the
   subscription is upserted for the beneficiary as today, carrying the payer
   and sponsorship from the attempt, and the sponsorship becomes `accepted`.
   The school is emailed who is paying, until when, and that it can say no
   thanks. If another sponsor's payment landed first, both paid periods stand
   and the conflict is logged for staff to move or refund one.
4. **No thanks.** A school administrator can end an accepted sponsorship at
   any time. If it is paying, its Stripe subscriptions are set to cancel at
   period end: the school keeps what was paid, renewal stops, and the sponsor
   and staff are emailed so the rest can be moved to another school or
   refunded. An unpaid sponsorship can be declined while no payment is in
   progress.
5. **Renewal and lapse.** Stripe renews on the payer's customer. The renewal
   reminder goes to the payer's billing email, not the school. The payer
   cancels from their own billing portal; existing handling retires the
   subscription and recomputes access, and the school falls back to any live
   grant or becomes inactive. A lapsed sponsorship can be paid again.

The school is never locked out of paying for itself. A sponsor's open card
checkout blocks the school's own checkout for at most 23 hours, as any open
attempt does. Whoever pays first becomes the paid subscription and the other is
refused by the existing "already paid" check.

### Sponsoring a purpose

A sponsorship with no school carries a short purpose ("a school that needs
it", "schools in Tamil Nadu") and a country for its price. It is paid by card
only: a checkout on the payer's customer with `metadata.kind =
"sponsor_purpose"`, whose Stripe idempotency key is the sponsorship, so repeat
clicks reuse one checkout session. Until it is placed the Stripe subscription
belongs to no school. Its events are applied before the school billing path:
`invoice.paid` records the subscription and paid-through date, accepts the
sponsorship and emails the payer and staff; `customer.subscription.deleted`
ends it. The sponsor cannot withdraw a paid one; they cancel in their portal.

Staff place it with a school that is not already covered. Placing sets the
sponsorship's school, writes the school's `subscriptions` row (paid, with the
payer and sponsorship), stamps `wriveted_school_id` and the school's name on
the Stripe subscription, recomputes access and emails the school and payer.
After that its renewals and cancellation take the ordinary sponsored path.

### Billing administrators

Adding an administrator emails a single-use link to the address given and
returns the same response whether or not that email has an account, so the
form cannot reveal who uses Huey Books. Resending replaces the earlier link.
The invitee becomes an administrator by opening the link within 14 days while
signed in with the invited address, so a forwarded link is no use to anyone
else. Billing admins can list and revoke pending invitations.

## What each side sees

- **School** (`GET /school/{id}/billing-status`): adds `payer` with
  `kind` (`school` or `sponsor`), the sponsor's `display_name` and the
  sponsorship ID, plus a count of unpaid sponsorships started for it. `capabilities.manage` is true
  only when the paid subscription is on the school's own Stripe customer
  (compared by customer ID, not by whether the school has an account), so a
  sponsored school never opens a portal that cannot show its subscription.
  A conflict caused by a sponsor's open attempt reports
  `blocking_reason = "sponsor_attempt_in_progress"`.
- **Payer** (`GET /billing-accounts/{id}/sponsorships`, paged with `limit`,
  `offset` and an optional `status`): each school's name or the purpose,
  sponsorship status, latest attempt and paid-through date. Nothing else about
  the school.
- **Staff** (`GET /schools?sponsored=true`): schools with an accepted sponsor,
  each with `sponsor_name`. Other callers, including library and LMS
  integrations, get neither the filter nor the field. Sponsors find schools with the same public school search everyone
  uses; it returns name, location and whether the school has an administrator.
- **Stripe**: the payer's customer has no `wriveted_school_id` metadata unless
  it is a school's own account. Sponsored subscriptions carry
  `wriveted_school_id`, `billing_account_id`, `school_sponsorship_id` and
  `school_billing_attempt_id` metadata and the description
  "Huey Books for ‹school›", so invoices and the portal name the school.

## API

All write endpoints that start payment take an `Idempotency-Key` header and
return the existing `SchoolBillingStartResult`.

| Method and path | Purpose |
| --- | --- |
| `POST /billing-accounts` | Create a person or organisation account, or return the caller's school account |
| `GET /billing-accounts` | Accounts the caller can use |
| `GET /billing-accounts/{id}` | Account detail |
| `PATCH /billing-accounts/{id}` | Display name and billing email |
| `GET /billing-accounts/{id}/members`, `DELETE .../members/{user_id}` | Billing admins |
| `POST /billing-accounts/{id}/members` | Email an invitation (202, same response for any address) |
| `GET /billing-accounts/{id}/invitations`, `DELETE .../invitations/{iid}` | Pending invitations |
| `POST /billing-account-invitations/accept` | Accept with the emailed token |
| `POST /billing-accounts/{id}/billing-portal` | Stripe portal for the payer's customer |
| `GET, POST /billing-accounts/{id}/sponsorships` | List (paged); start one for a school or a purpose |
| `POST /billing-accounts/{id}/sponsorships/{sid}/withdraw` | Withdraw an unpaid sponsorship |
| `POST /billing-accounts/{id}/sponsorships/{sid}/checkout` | Card checkout for the school or purpose |
| `POST /billing-accounts/{id}/sponsorships/{sid}/invoice-subscription` | Net-terms invoice to the payer (schools only) |
| `GET /school/{id}/sponsorships` | Sponsorships of a school |
| `POST /school/{id}/sponsorships/{sid}/accept`, `.../decline`, `.../end` | Acknowledge or decline an unpaid one; say no thanks to an accepted one |
| `GET /sponsorships/unplaced`, `POST /sponsorships/{sid}/place` | Staff: paid purpose sponsorships and placing them |

Services raise domain errors (not found, forbidden, conflict, invalid) and the
routes map them to 404, 403, 409 and 422, as the organisation workspace does.

## Changes to existing behaviour

- **School checkout and invoice** resolve the Stripe customer from the
  attempt's billing account instead of `school_billing_accounts`. No visible
  change for a school paying for itself.
- **Contributions to a sponsored school** are recorded as support and change
  no billing. Crediting the payer's customer balance would reduce whichever of
  the payer's invoices comes next, possibly another school's, and a negative
  invoice item larger than the renewal spills into that same balance. The
  thank-you email says the school's subscription is already paid by a sponsor.
  The same applies to a school that pays for itself and sponsors another
  school from the same customer.
- **Changing an account's name or billing email** updates its Stripe customer
  first, because Stripe sends invoices and reminders from the customer.
- **School resolution on legacy Stripe event paths** looks up the local
  subscription by Stripe subscription ID before any metadata. Customer metadata
  names the payer's own school, so for a sponsored subscription it would
  attribute events to the payer; in particular a voided sponsored invoice must
  never deactivate the sponsoring school. Customer metadata is stamped only on
  a school's own customer.
- **Renewal reminders** go to the payer: the school contact for a school's own
  subscription, the account's billing email and admins for a sponsor.
- **Sponsored subscriptions count as paying** in KPIs and the invitation
  eligibility gate, because money was received for that school.
- **The existing shareable checkout link** keeps working for one-off payers
  without an account. Its payer's card stays on the school's customer, as
  today.

## Follow-ups

- **Invitations.** An inviting school attaches a sponsorship from its own
  account and pays when the invited school joins. Its checkout uses the
  free-access trial, so nothing is charged until the invitation's free months
  end.
- **Organisations.** A subscription an organisation account paid for a school
  in that organisation is verified ownership, so it can be offered for the
  reviewed `organisation_subscriptions` association. It is not associated
  automatically.
- Region-wide sponsorship with one invoice, staff approval and a funder
  dashboard: [sponsorship programmes](sponsorship-programmes.md).
- A "your sponsor cancelled" email to the school.
- Moving a paid sponsorship to another school after a school says no thanks is
  done by staff in Stripe and the database; a staff action for it would make
  that safer.

## Constraints and risks

- A Stripe customer cannot hold active subscriptions in two currencies. A payer
  sponsoring schools whose offers are priced in different currencies is refused
  by Stripe at checkout; the attempt fails cleanly and the payer sees the
  error. Current offers share one currency.
- A sponsor can stop paying at any renewal. The school is warned through the
  existing lapse path; a dedicated "your sponsor cancelled" email is a
  follow-up.
- Rolling back keeps school payments working through the dual-written
  `school_billing_accounts`. Sponsored subscriptions created after the
  migration would be mishandled by the previous release's legacy event paths,
  so roll back only before the first sponsorship is funded.
- During a rolling deploy the previous release writes a school's new customer
  only to `school_billing_accounts`; the new release adopts it from there
  instead of creating a second customer.
- A sponsor cannot withdraw a sponsorship while any subscription it paid for
  is still live in Stripe, including through an unpaid renewal; they cancel in
  their portal. A school's "no thanks" stops renewal in Stripe directly.
- Two sponsors paying for one school within the same minutes both succeed;
  the second is logged and staff move or refund it. The first-payer checks
  make this rare.
- Unplaced purpose sponsorships renew on their own schedule even before staff
  place them, so staff should place them promptly. The payment email to staff
  is the prompt.
- A school that sponsors a school priced in another currency shares one Stripe
  customer between both, so its own later payment in its currency is refused
  by Stripe.
- A person account's owner cannot be removed from it, and cannot be deleted
  while the account exists. Delete or reassign the account first, after its
  subscriptions end.

## Tests

`app/tests/integration/test_school_sponsorship.py` covers:

- a parent paying for a school straight away by card, the payment accepting
  the sponsorship, a second sponsor refused, the payer recorded once and kept
  by later events, and the school saying no thanks (renewal stopped, sponsor
  emailed);
- the school's view while a sponsor pays: no sponsor URLs, no reuse of the
  sponsor's idempotency key, no second payment, no access to the sponsor's
  portal;
- a school sponsoring another by invoice, the sponsor invoice named for the
  beneficiary, and only one unpaid sponsor invoice at a time;
- events resolving the beneficiary, never the paying school;
- self-offers, strangers (404), duplicate offers, the wrong school answering,
  and expired offers;
- a purpose sponsorship paid by card, unplaced until staff place it, placing
  creating the school's paid subscription, staff-only listing and the
  sponsored-school filter;
- invitations: the same response for unknown emails, resending replacing the
  link, single use, revoking, and the owner and last-admin guards;
- a school ending an unpaid sponsorship;
- billing detail changes reaching the Stripe customer, and failing whole;
- a contribution to a sponsored school, or to a school sponsoring another from
  the same customer, recorded as support, leaving the
  sponsor's billing alone;
- the renewal reminder going to the sponsor.

The existing durable-billing and invoice suites cover the school's own payer
path through the new account. Concurrent accepts and races between two payers
rely on the partial unique indexes and the school row lock; they have no
dedicated concurrency test yet.

## Delivery

1. Billing accounts: tables, backfill and dual write, members, payer-aware
   customer resolution and attempts, `manage` and event-resolution fixes.
2. Sponsorships: offers, responses, payer checkout and invoice, webhook
   payer recording, renewal reminder and contribution handling, emails,
   billing-status `payer`.
3. Admin UI: school billing page sponsorships and payer; billing account pages
   for sponsors with school search and purpose; staff sponsored filter and
   placing; invitation acceptance.
4. Follow-ups above.
