---
status: proposed
---

# Pay for a school through a billing account that sponsors it

A school can already be paid for by whoever opens its checkout link, but the
payer then has no account of its own: their card sits on the school's Stripe
customer, the school's administrators can manage or cancel it, and a payer who
supports several schools has nothing tying those payments together. One school
cannot pay for another at all, because starting a checkout needs billing
permission on the school being paid for.

Introduce `billing_accounts` as the payer: owned by exactly one school,
organisation or person, holding one Stripe customer and explicit billing
administrators. A school's own payments use the account its school owns. Any
other account pays for a school through a `school_sponsorships` agreement that
the school's administrators accept before any payment can start. A sponsored
subscription stays the beneficiary school's subscription for access, so the
billing aggregate needs no new precedence rule; the payer is recorded beside it.

This implements the billing-account half of
[ADR 0003](0003-separate-education-library-and-billing-ownership.md) for the
current `schools` storage without waiting for the library and education-unit
cutover. "Family" payers in that ADR are person-owned accounts. It does not
revive nominating a billing library: an organisation's entitlement still comes
only from subscriptions it verifiably paid for, and attaching or inviting a
school transfers nothing.

We reject letting anyone pay any school without acceptance (it would let a
stranger block a school's own checkout and tie a school to a payer it never
chose) and one Stripe subscription covering many schools (it couples renewals,
refunds and lapses across unrelated schools before there is demand for
consolidated invoicing). See [billing accounts and sponsorship](../billing-accounts-and-sponsorship.md).
