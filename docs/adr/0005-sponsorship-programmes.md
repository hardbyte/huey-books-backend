---
status: proposed
---

# Sponsor many schools through one approved programme

State and national libraries, education departments and foundations want to
pay for every school in a region at once, and to see how the schools they pay
for use Huey Books. Single sponsorships ([ADR 0004](0004-billing-accounts-and-school-sponsorship.md))
need one offer, one checkout and one subscription per school: hundreds of
invoices for an accounts-payable team that wants one, and nothing that shows a
funder what its money did. Huey Books' own bulk complimentary campaign has the
same shape with no payment.

Introduce `sponsorship_programmes`: owned by a billing account, with an
eligibility rule (country and states, or an explicit school list), a term, a
cap on schools and a per-school price. Platform staff approve a programme
before any offer is sent. Each eligible school receives an ordinary
`school_sponsorships` offer linked to the programme and still accepts or
declines it. The payer is invoiced once per term for the cap. An accepted
school is covered by a bounded `programme` grant that ends with the term, so
access precedence and the lapse sweep stay as they are. A sponsor sees a
programme dashboard of offer status and the School Insights aggregates of
schools that agreed to share them, through a new read-only `viewer` member
role. A programme sponsored by Huey Books' own account at no charge is the bulk
complimentary campaign.

We reject one Stripe subscription per school for programmes (one invoice per
school, and renewals that drift apart within one funding term), a single
subscription whose quantity tracks acceptances (prorated invoices each month,
which do not match a purchase order), and sharing a school's usage with a
funder without the school's agreement. Single sponsorships no longer wait for
the school to accept; whether a programme covers schools until they opt out,
rather than waiting for each to accept, is open for review. Unvetted self-serve programmes are
rejected because they would let anyone message every school in a region under
an official-sounding name.

This keeps ADR 0004's rule that renewals, refunds and lapses are not coupled
across unrelated schools: a programme's schools share one funder's term by
design, and each school's coverage is still its own grant.

See [sponsorship programmes](../sponsorship-programmes.md).
