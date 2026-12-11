# Billing accounts and school sponsorship

Status: proposed ([ADR 0004](adr/0004-billing-accounts-and-school-sponsorship.md)).
[School billing and access](school-billing.md) remains the authority for how
access is resolved; this document adds who pays.

## Goals

- One school pays for another, for example a school that invited it.
- An organisation, or a person (a parent, a parents' association treasurer, a
  local business), pays for one or more schools from one account.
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
                  ├─< school_sponsorships >── schools (beneficiary)
                  ├─< school_billing_attempts         (payer of each attempt)
                  └─< subscriptions                   (payer of each subscription)
```

| Table | Columns and constraints |
| --- | --- |
| `billing_accounts` | `id` uuidv7; `owner_kind` in `school`, `organisation`, `person`; exactly one of `school_id`, `organisation_id`, `owner_user_id`, matching `owner_kind` (CHECK), each partially unique, so an owner has at most one account; `display_name` shown to sponsored schools; `billing_email`; `stripe_customer_id` nullable, unique; `created_by`; timestamps |
| `billing_account_members` | `(billing_account_id, user_id)` PK; `role = 'admin'`; `granted_by`; timestamp. Only for organisation and person accounts |
| `school_sponsorships` | `id` uuidv7; `billing_account_id`; `school_id` beneficiary; `status` in `offered`, `accepted`, `declined`, `withdrawn`, `expired`, `ended`; `message`; `offered_by`, `responded_by`; `offered_at`, `responded_at`, `expires_at` (offer only), `ended_at`. Partial unique: one `accepted` sponsorship per school; one open (`offered` or `accepted`) sponsorship per account and school |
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
`expired` when either side next acts, so no sweep is needed.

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
| Add or remove billing admins | Billing admins. The last admin cannot be removed |
| Accept, decline or view sponsorships of a school | Anyone with `billing` permission on the beneficiary |

Organisation management never implies billing administration, and billing
administration grants no catalogue, staff or student access.

## Sponsorship lifecycle

```
offered ──accept──> accepted ──(pays: subscription funded, renews, may lapse)
   │                   │
   ├─decline──> declined
   ├─withdraw─> withdrawn ◄── sponsor withdraws while not currently paying
   └─30 days──> expired        accepted ──end──> ended ◄── school ends while
                                                           not currently paying
```

1. **Offer.** A payer picks a school and offers. The school must have at least
   one administrator who can accept; otherwise the offer is refused and the
   payer is pointed at invitations. The offer is refused when the school's
   offer is priced in a different currency from the payer's existing
   subscriptions, because a Stripe customer cannot hold both. The school's
   administrators and contact are emailed. An account may hold at most 20 open
   offers and a school at most 10 pending offers.
2. **Accept or decline.** A school administrator responds from the school's
   billing page. Accepting, withdrawing, ending and starting payment all lock
   the school row, as billing attempts already do. Accepting fails if another
   sponsorship is already accepted. The payer is emailed either way.
3. **Pay.** The payer starts a card checkout or a net-terms invoice for the
   accepted sponsorship. This reuses the school billing attempt on the
   beneficiary school, so price selection (the beneficiary's country offer),
   the free-grant trial and every webhook transition apply unchanged. Three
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
4. **Funded.** On `checkout.session.completed` or `invoice.paid`, the
   subscription is upserted for the beneficiary as today, carrying the payer
   and sponsorship from the attempt. The school is emailed that its access is
   paid by the sponsor until the paid-through date.
5. **Renewal and lapse.** Stripe renews on the payer's customer. The renewal
   reminder goes to the payer's billing email, not the school. The payer
   cancels from their own billing portal; existing handling retires the
   subscription and recomputes access, and the school falls back to any live
   grant or becomes inactive. A lapsed sponsorship can be paid again.

The school is never locked out of paying for itself. A sponsor's open card
checkout blocks the school's own checkout for at most 23 hours, as any open
attempt does. Whoever pays first becomes the paid subscription and the other is
refused by the existing "already paid" check.

While a sponsorship is not currently paying, the sponsor can withdraw it and
the school can end it. Stopping a paying sponsorship is done by cancelling in
Stripe, so renewal has one off switch; a school that wants to stop a paying
sponsor asks staff.

## What each side sees

- **School** (`GET /school/{id}/billing-status`): adds `payer` with
  `kind` (`school` or `sponsor`), the sponsor's `display_name` and the
  sponsorship ID, plus a count of pending offers. `capabilities.manage` is true
  only when the paid subscription is on the school's own Stripe customer
  (compared by customer ID, not by whether the school has an account), so a
  sponsored school never opens a portal that cannot show its subscription.
  A conflict caused by a sponsor's open attempt reports
  `blocking_reason = "sponsor_attempt_in_progress"`.
- **Payer** (`GET /billing-accounts/{id}/sponsorships`): each school's name,
  sponsorship status, latest attempt and paid-through date. Nothing else about
  the school.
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
| `GET, POST /billing-accounts/{id}/members`, `DELETE .../members/{user_id}` | Billing admins (by an existing user's email) |
| `POST /billing-accounts/{id}/billing-portal` | Stripe portal for the payer's customer |
| `GET, POST /billing-accounts/{id}/sponsorships` | List; offer to a school |
| `POST /billing-accounts/{id}/sponsorships/{sid}/withdraw` | Withdraw an offered or unfunded sponsorship |
| `POST /billing-accounts/{id}/sponsorships/{sid}/checkout` | Card checkout for the beneficiary |
| `POST /billing-accounts/{id}/sponsorships/{sid}/invoice-subscription` | Net-terms invoice to the payer |
| `GET /school/{id}/sponsorships` | Offers and sponsorships for a school |
| `POST /school/{id}/sponsorships/{sid}/accept`, `.../decline` | School's response |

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

- **Invitations.** An inviting school attaches a sponsorship offer from its own
  account; accepting the invitation accepts the offer, and the inviter is
  emailed a link to set up payment. Its checkout uses the free-grant trial, so
  nothing is charged until the invitation's free months end.
- **Organisations.** A subscription an organisation account paid for a school
  in that organisation is verified ownership, so it can be offered for the
  reviewed `organisation_subscriptions` association. It is not associated
  automatically.
- Region-wide sponsorship with one invoice, staff approval and a funder
  dashboard: [sponsorship programmes](sponsorship-programmes.md).
- A "your sponsor cancelled" email to the school.
- Adding a billing administrator by email reveals whether that email has a Huey
  Books account. Replace it with an emailed invitation.
- Sponsorship lists return full history and load attempts per row. Paginate
  them once an account sponsors many schools.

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
- A sponsorship cannot be withdrawn or ended while any subscription it paid
  for is still live in Stripe, including through an unpaid renewal. Stop it
  in Stripe first.
- A school that sponsors a school priced in another currency shares one Stripe
  customer between both, so its own later payment in its currency is refused
  by Stripe.
- A person account's owner cannot be removed from it, and cannot be deleted
  while the account exists. Delete or reassign the account first, after its
  subscriptions end.

## Tests

`app/tests/integration/test_school_sponsorship.py` covers:

- a parent's offer accepted, paid by card checkout and funded by the webhook,
  with the payer recorded once and kept by later events;
- the school's view while a sponsor pays: no sponsor URLs, no reuse of the
  sponsor's idempotency key, no second payment, no access to the sponsor's
  portal;
- a school sponsoring another by invoice, the sponsor invoice named for the
  beneficiary, and only one unpaid sponsor invoice at a time;
- events resolving the beneficiary, never the paying school;
- self-offers, strangers (404), duplicate offers, the wrong school answering,
  unaccepted and expired offers;
- explicit billing admins and the last-admin guard;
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
3. Admin UI: school billing page offers and payer; billing account pages for
   sponsors.
4. Follow-ups above.
