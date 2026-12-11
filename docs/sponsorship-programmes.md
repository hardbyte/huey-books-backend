# Sponsorship programmes

Status: proposed, not built ([ADR 0005](adr/0005-sponsorship-programmes.md)).
It extends [billing accounts and school sponsorship](billing-accounts-and-sponsorship.md);
[school billing and access](school-billing.md) remains the authority for how
access is resolved.

## Goals

- A state or national library, education department or foundation pays for
  every school in a region, or a list of schools, with one invoice per term.
- Each school still chooses whether to accept.
- The funder sees which schools took up the offer and, where a school agreed,
  how much it is used, without any student data.
- Platform staff vet a programme before it messages any school.
- Huey Books' own complimentary campaigns use the same mechanism at no charge.

Out of scope: per-school pricing tiers inside one programme, programmes that
span currencies, and funders editing school settings.

## Model

```
billing_accounts ─┬─< sponsorship_programmes ─< school_sponsorships >── schools
                  └─< billing_account_members (role admin | viewer)
```

| Table | Columns and constraints |
| --- | --- |
| `sponsorship_programmes` | `id` uuidv7; `billing_account_id`; `name` and `message` shown to schools; `status` in `draft`, `submitted`, `approved`, `rejected`, `active`, `paused`, `closed`; `eligibility` JSONB (`country_code` plus optional `states`, or `school_ids`); `max_schools`; `price_per_school` and `currency` (0 for a complimentary programme); `term_starts_at`, `term_ends_at`; `share_usage` in `required`, `optional`, `none`; `submitted_by`, `reviewed_by`, `reviewed_at`, `review_note`; timestamps |
| `sponsorship_programme_terms` | `id`; `programme_id`; `starts_at`, `ends_at`; `quantity`; `stripe_invoice_id` unique, nullable for complimentary terms; `paid_at`; `status` in `draft`, `invoiced`, `paid`, `void`. One row per term, so a renewal is a new term rather than a new programme |
| `school_sponsorships.programme_id` | Nullable. Partial unique on `(programme_id, school_id)`, so re-running offers never duplicates one |
| `school_sponsorships.share_usage` | Set by the school when it accepts; read by the dashboard |
| `billing_account_members.role` | Adds `viewer`: sees the account's programmes and dashboard, cannot pay, offer, withdraw or manage members |

## Lifecycle

1. **Draft.** A billing admin of an organisation or person account sets the
   eligibility rule, cap, price, term and message. The draft shows the matching
   schools: active schools of kind `school` with at least one administrator.
   Branch libraries (`kind = 'library'`) are excluded because their
   organisation's subscription covers them. Schools without an administrator
   are listed separately; they can join through the programme link (below).
2. **Submit and review.** Platform staff check that the funder is who it says,
   for example by its billing email domain or a call, and approve or reject
   with a note. Only an approved programme sends anything. Staff can pause a
   programme, which stops new offers and acceptances but keeps existing
   coverage to the end of its term.
3. **Invoice.** For a priced programme, approval creates the first term and
   one Stripe invoice to the account's customer for `max_schools ×
   price_per_school`, with `collection_method = send_invoice`. Offers go out
   once the invoice is finalised, so a funder on net terms is not held up by
   its payment run. If the invoice is voided or marked uncollectible, the
   programme pauses and its grants end at the next sweep, with the existing
   lapse warning.
4. **Offers.** Offers are created in batches through the email outbox, one
   email per school's administrators, with one reminder after 14 days. A
   school that already has an accepted sponsorship or its own live paid
   subscription is listed as "already covered" and is not offered.
5. **Acceptance.** (Open for review: single sponsorships now cover a school
   as soon as they are paid and let it opt out; a programme could do the same,
   asking only for usage sharing.) Accepting creates a `comp_programme_<programme>_<school>`
   grant (source `programme`) that ends at the term end. When `share_usage` is
   `required`, the offer says so before the school accepts; when `optional`,
   the school chooses. Acceptances beyond `max_schools` are refused with "this
   programme is full", and the funder is told it can raise the cap, which adds
   an invoice for the extra schools.
6. **Renewal.** Thirty days before the term ends, billing admins are asked to
   renew. A renewal is a new term and invoice for the current number of
   accepted schools, up to the cap; accepted schools continue without
   accepting again. A school whose programme ends gets the existing lapse
   warning and can pay for itself.
7. **Close.** Closing withdraws open offers. Coverage runs to the term end.

### Programme link

Each approved programme has a link a school can use to sign up or, if it
already exists, to open its offer. Self-serve signup through the link creates
the school, then the offer, so the new school's administrator accepts in one
step. The link checks eligibility, so sharing it outside the region does
nothing.

## Access and billing

Coverage is a bounded grant at access priority 3, the same machinery as
invite and contribution grants, so the aggregate resolver, lapse sweep and
cached `School.state` need no new precedence rule. Grants from a term with
`paid_at` count as paid for the `multiple_libraries` entitlement; grants from
an unpaid or complimentary term do not. Billing status reports the payer as
the programme's account with `source = "programme"`, so the school's billing
page shows "Covered by {name} until {date}" and hides its own checkout while
covered.

A school that later wants to pay for itself can do so; its paid subscription
takes precedence and the programme grant is retired at the next recompute,
freeing a place under the cap.

## Oversight

The programme dashboard is for the account's admins and viewers:

- totals for eligible, offered, accepted, declined, expired and covered schools,
  and places left under the cap;
- per school: name, region, offer status and dates;
- for schools that agreed to share usage: monthly chat sessions and
  recommendation rate from [School Insights](school-insights.md), with its
  suppression rules (counts below five are withheld).

No session, student or conversation data reaches a funder. A school can stop
sharing usage at any time from its billing page; the dashboard then shows only
its offer status.

Platform staff see every programme, its review history, invoices and offer
counts, and can pause or close one.

## Emails

- To school administrators: the offer (with the funder's name, term and any
  usage-sharing condition), one reminder, and the end of coverage.
- To the funder's billing admins: approval or rejection, the invoice, a
  weekly digest of acceptances while offers are open, the cap being reached,
  and the renewal reminder.

## Constraints and risks

- One currency per programme, matching ADR 0004's constraint on a Stripe
  customer.
- A term is invoiced for the cap. Places nobody accepted are not refunded
  automatically; staff can credit them against the renewal.
- A complimentary programme is a cost to Huey Books with no payment; staff
  approval is the control on its size.
- Offer emails to thousands of schools go through the outbox's existing rate
  limit; a large programme takes hours to send, by design.
- Eligibility uses `schools.country_code` and the school's recorded state.
  Schools with no recorded state fall outside a state rule; the draft lists how
  many, and the funder can add them by list.
- A funder that does not renew ends coverage for every school on the same day.
  The 30-day renewal reminder and the schools' lapse warning are the
  mitigation.

## Delivery

1. Programmes, review, offers and programme grants for complimentary
   programmes: replaces the planned bulk comp campaign.
2. Priced programmes: terms, the Stripe invoice and its webhook handling.
3. The dashboard, `viewer` role and usage sharing.
4. The programme link and signup.
5. Follow-up: programmes and single sponsorships whose beneficiary is an
   organisation. When the organisation's manager accepts, its coverage is
   recorded as the organisation's verified subscription, so all of its
   libraries are covered without the reviewed association step.
