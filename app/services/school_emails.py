"""HTML for school lifecycle emails (signup alert, registration, activation).

Rendered inline (Resend has no server-side templates) from plain data, so these
functions stay pure and unit-testable. Call sites pull the values out of
``school.info["onboarding"]`` and send via the email-notification service.
"""

from html import escape
from typing import Optional

_FONT = "font-family: Arial, Helvetica, sans-serif; font-size: 15px; line-height: 1.5; color: #1f1f1f;"


def _shell(body_html: str) -> str:
    return (
        f'<div style="{_FONT} max-width: 600px; margin: 0 auto;">'
        f"{body_html}"
        '<hr style="border:none;border-top:1px solid #eee;margin:24px 0 12px;">'
        '<p style="font-size:12px;color:#888;">Huey Books</p>'
        "</div>"
    )


def _button(url: str, label: str) -> str:
    """A prominent call-to-action button (inline-styled for email clients)."""
    return (
        '<p style="margin:24px 0;">'
        f'<a href="{escape(url, quote=True)}" '
        'style="display:inline-block;background:#F22555;color:#ffffff;'
        "text-decoration:none;padding:12px 28px;border-radius:9999px;"
        f'font-weight:bold;">{escape(label)}</a></p>'
    )


def render_school_registered_html(
    school_name: str,
    contact_name: Optional[str],
    activate_url: Optional[str] = None,
) -> str:
    """Sent to the school contact once onboarding is submitted (pre-payment)."""
    greeting = f"Hi {escape(contact_name)}," if contact_name else "Hi there,"
    cta = _button(activate_url, "Activate your school") if activate_url else ""
    return _shell(
        f"<h2>{escape(school_name)} is registered</h2>"
        f"<p>{greeting}</p>"
        "<p>Thanks for signing your school up to Huey Books. To activate your "
        "school's account, the last step is to start your subscription.</p>"
        f"{cta}"
        "<p>Once payment is complete your school is live and your students can "
        "start reading.</p>"
        "<p>Happy reading,<br>The Huey Books team</p>"
    )


def render_school_activated_html(
    school_name: str, contact_name: Optional[str], admin_url: Optional[str] = None
) -> str:
    """Sent to the school contact once payment activates the school."""
    greeting = f"Hi {escape(contact_name)}," if contact_name else "Hi there,"
    manage = (
        f"<p>Manage your school, invite your teachers, and set up classes here: "
        f'<a href="{escape(admin_url, quote=True)}">{escape(admin_url)}</a></p>'
        if admin_url
        else ""
    )
    return _shell(
        f"<h2>{escape(school_name)} is live! \U0001f389</h2>"
        f"<p>{greeting}</p>"
        "<p>Your subscription is active and your Huey Books school account is "
        "ready to use. You can now add classes and students and get them "
        "reading.</p>"
        f"{manage}"
        "<p>This is a receipt that your school subscription has started. "
        "If you have any questions just reply to this email.</p>"
        "<p>Happy reading,<br>The Huey Books team</p>"
    )


def render_school_staff_invite_html(
    school_name: str, invitee_name: Optional[str], admin_url: Optional[str]
) -> str:
    """Sent to a teacher/staff member added to a school."""
    greeting = f"Hi {escape(invitee_name)}," if invitee_name else "Hi there,"
    cta = (
        f"<p>Sign in with this email address to get started: "
        f'<a href="{escape(admin_url, quote=True)}">{escape(admin_url)}</a></p>'
        if admin_url
        else "<p>Sign in with this email address to get started.</p>"
    )
    return _shell(
        f"<h2>You've been added to {escape(school_name)} on Huey Books</h2>"
        f"<p>{greeting}</p>"
        f"<p>{escape(school_name)} has added you to their Huey Books account, so "
        "you can help your students find books they'll love.</p>"
        f"{cta}"
        "<p>Happy reading,<br>The Huey Books team</p>"
    )


def _grant_period_label(grant_days: int) -> str:
    """A friendly duration label, e.g. 90 -> '3 months', 45 -> '45 days'."""
    if grant_days % 30 == 0:
        months = grant_days // 30
        return f"{months} month{'s' if months != 1 else ''}"
    return f"{grant_days} days"


def render_school_invite_html(
    inviter_school_name: str,
    invited_school_name: Optional[str],
    accept_url: str,
    grant_days: int,
    message: Optional[str] = None,
) -> str:
    """Sent to a school's contact when a peer school refers them to a free trial."""
    period = _grant_period_label(grant_days)
    intro_school = (
        f"{escape(invited_school_name)}" if invited_school_name else "your school"
    )
    personal_note = (
        f'<p style="border-left:3px solid #ddd;padding-left:12px;color:#444;'
        f'font-style:italic;">“{escape(message)}”</p>'
        if message and message.strip()
        else ""
    )
    return _shell(
        f"<h2>{escape(inviter_school_name)} invited {intro_school} to Huey Books</h2>"
        "<p>Hi there,</p>"
        f"<p><strong>{escape(inviter_school_name)}</strong> uses Huey Books to help "
        f"their students find books they love, and thinks {intro_school} would too — "
        f"so they've invited you to try it <strong>free for {period}</strong>.</p>"
        f"{personal_note}"
        f"{_button(accept_url, 'Activate your free trial')}"
        "<p>Set up takes a couple of minutes: sign in, confirm your school, and your "
        "students can start reading right away. No card required.</p>"
        "<p>Happy reading,<br>The Huey Books team</p>"
    )


def render_school_renewal_reminder_html(
    school_name: str,
    contact_name: Optional[str],
    amount: Optional[str],
    renewal_date: Optional[str],
) -> str:
    """Sent ahead of a school subscription renewal charge."""
    greeting = f"Hi {escape(contact_name)}," if contact_name else "Hi there,"
    when = f" on {escape(renewal_date)}" if renewal_date else " soon"
    cost = f" for {escape(amount)}" if amount else ""
    return _shell(
        f"<h2>Your Huey Books subscription renews{when}</h2>"
        f"<p>{greeting}</p>"
        f"<p>This is a heads-up that {escape(school_name)}'s Huey Books "
        f"subscription will renew{when}{cost}, so your school keeps its access "
        "without interruption.</p>"
        "<p>No action is needed to continue. If you'd like to make any changes, "
        "just reply to this email.</p>"
        "<p>Happy reading,<br>The Huey Books team</p>"
    )


def _contribution_outcome_sentence(
    outcome: str, school_name: str, access_until: Optional[str], *, third_person: bool
) -> str:
    """Accurate outcome copy shared by the payer and school contribution emails.

    ``outcome`` is one of ``credited``, ``activated``, ``extended``,
    ``supported`` (the school already has open access, which is unchanged),
    ``sponsored`` (a sponsor pays the school's subscription), or
    ``received`` (a fallback when the contribution could not be applied
    automatically and needs manual handling).
    """
    school = escape(school_name)
    when = f" through {escape(access_until)}" if access_until else ""
    subject = "your school" if third_person else school
    if outcome == "credited":
        return (
            f"<p>Your contribution has been credited toward {school}'s next Huey "
            "Books invoice.</p>"
            if not third_person
            else "<p>Their contribution has been credited toward your school's "
            "next Huey Books invoice.</p>"
        )
    if outcome == "activated":
        return (
            f"<p>Their contribution has activated {subject}{when}.</p>"
            if third_person
            else (
                f"<p>Thanks to you, {school} is now live on Huey Books{when} and its "
                "students can start reading.</p>"
            )
        )
    if outcome == "supported":
        return (
            "<p>Your school's access to Huey Books is unchanged. Their contribution "
            "helps keep Huey running for every school.</p>"
            if third_person
            else f"<p>{school} keeps its access to Huey Books as it is, and your "
            "contribution helps keep Huey running for every school.</p>"
        )
    if outcome == "sponsored":
        return (
            "<p>Your school's subscription is already paid for by a sponsor, so "
            "this contribution doesn't change your billing. It helps keep Huey "
            "running for every school.</p>"
            if third_person
            else f"<p>{school}'s subscription is already paid for by a sponsor, so "
            "your contribution doesn't change its billing. It helps keep Huey "
            "running for every school.</p>"
        )
    if outcome == "extended":
        return (
            f"<p>Their contribution has extended {subject}'s access{when}.</p>"
            if third_person
            else f"<p>Your contribution has extended {school}'s access{when}.</p>"
        )
    # received: paid but not yet applied automatically
    return (
        "<p>Their contribution has been received; our team will apply it to your "
        "school shortly.</p>"
        if third_person
        else f"<p>Your contribution toward {school} has been received; our team "
        "will apply it shortly.</p>"
    )


def render_contribution_thankyou_html(
    school_name: str,
    amount: Optional[str],
    outcome: str,
    access_until: Optional[str] = None,
) -> str:
    """Sent to a supporter who paid a one-off contribution toward a school."""
    gift = f" of {escape(amount)}" if amount else ""
    outcome_html = _contribution_outcome_sentence(
        outcome, school_name, access_until, third_person=False
    )
    return _shell(
        "<h2>Thank you for contributing \U0001f49b</h2>"
        "<p>Hi there,</p>"
        f"<p>Thank you for your contribution{gift} toward "
        f"{escape(school_name)}'s Huey Books subscription.</p>"
        f"{outcome_html}"
        "<p>This email is your receipt. If you have any questions just reply to "
        "it.</p>"
        "<p>Happy reading,<br>The Huey Books team</p>"
    )


def render_school_contribution_notice_html(
    school_name: str,
    contact_name: Optional[str],
    amount: Optional[str],
    outcome: str,
    access_until: Optional[str] = None,
) -> str:
    """Sent to a school's contact when a supporter contributes toward them."""
    greeting = f"Hi {escape(contact_name)}," if contact_name else "Hi there,"
    gift = f" of {escape(amount)}" if amount else ""
    outcome_html = _contribution_outcome_sentence(
        outcome, school_name, access_until, third_person=True
    )
    return _shell(
        "<h2>Someone contributed to your Huey Books subscription</h2>"
        f"<p>{greeting}</p>"
        f"<p>A supporter has contributed{gift} toward {escape(school_name)}'s "
        "Huey Books subscription.</p>"
        f"{outcome_html}"
        "<p>Happy reading,<br>The Huey Books team</p>"
    )


def render_sponsor_renewal_reminder_html(
    school_name: str,
    sponsor_name: Optional[str],
    amount: Optional[str],
    renewal_date: Optional[str],
) -> str:
    """Sent to a sponsor ahead of renewing a school they pay for."""
    greeting = f"Hi {escape(sponsor_name)}," if sponsor_name else "Hi there,"
    when = f" on {escape(renewal_date)}" if renewal_date else " soon"
    cost = f" for {escape(amount)}" if amount else ""
    return _shell(
        f"<h2>Your sponsorship of {escape(school_name)} renews{when}</h2>"
        f"<p>{greeting}</p>"
        f"<p>Thank you for paying for {escape(school_name)}'s Huey Books "
        f"subscription. It will renew{when}{cost}, so the school keeps its "
        "access without interruption.</p>"
        "<p>No action is needed to continue. To change your card or stop "
        "renewing, open the billing portal from your billing account.</p>"
        "<p>Happy reading,<br>The Huey Books team</p>"
    )


def render_sponsored_school_paid_html(
    school_name: str, sponsor_name: str, paid_until: Optional[str]
) -> str:
    """Sent to a school once a sponsor's payment covers its subscription."""
    until = f" until {escape(paid_until)}" if paid_until else ""
    return _shell(
        f"<h2>{escape(sponsor_name)} is paying for {escape(school_name)}</h2>"
        "<p>Hi there,</p>"
        f"<p>{escape(sponsor_name)} has paid for {escape(school_name)}'s Huey "
        f"Books subscription, so your school has access{until}. It renews "
        "automatically while they keep sponsoring you. If your school would "
        "rather not be sponsored, a school administrator can say no thanks from "
        "the school's billing page.</p>"
        "<p>Happy reading,<br>The Huey Books team</p>"
    )


def render_sponsorship_declined_after_payment_html(
    school_name: str, sponsor_name: str, paid_until: Optional[str]
) -> str:
    """Sent to a sponsor, and to staff, when a school declines after payment."""
    until = (
        f" The school keeps access until {escape(paid_until)}." if paid_until else ""
    )
    return _shell(
        f"<h2>{escape(school_name)} said no thanks</h2>"
        "<p>Hi there,</p>"
        f"<p>{escape(school_name)} has declined {escape(sponsor_name)}'s "
        f"sponsorship, so it will not renew.{until} Reply to this email and the "
        "Huey Books team will move the rest of your payment to another school or "
        "refund it.</p>"
        "<p>Thank you,<br>The Huey Books team</p>"
    )


def render_billing_admin_invitation_html(
    account_name: str, inviter_name: Optional[str], accept_url: str
) -> str:
    """Invites someone to help manage a billing account."""
    who = escape(inviter_name) if inviter_name else "Someone"
    return _shell(
        f"<h2>Help manage {escape(account_name)}</h2>"
        "<p>Hi there,</p>"
        f"<p>{who} has invited you to help manage {escape(account_name)}'s "
        "billing on Huey Books: paying for schools, invoices and the card on "
        "file. It gives no access to any school's students or catalogue.</p>"
        f"{_button(accept_url, 'Accept the invitation')}"
        "<p>The link works once and expires in 14 days. If you weren't "
        "expecting this, ignore this email.</p>"
        "<p>Happy reading,<br>The Huey Books team</p>"
    )


def render_sponsor_purpose_funded_html(sponsor_name: str, purpose: str) -> str:
    """Sent to a sponsor, and to staff, when a sponsorship for a purpose is paid."""
    return _shell(
        f"<h2>Thank you, {escape(sponsor_name)}</h2>"
        "<p>Hi there,</p>"
        "<p>Your Huey Books sponsorship is paid. You asked for it to go to "
        f"<em>{escape(purpose)}</em>. The Huey Books team will choose a school "
        "and email you when it starts.</p>"
        "<p>Thank you,<br>The Huey Books team</p>"
    )


def render_sponsor_purpose_placed_html(
    school_name: str, purpose: str, paid_until: Optional[str]
) -> str:
    """Sent to a sponsor when staff place their sponsorship with a school."""
    until = f" until {escape(paid_until)}" if paid_until else ""
    return _shell(
        f"<h2>Your sponsorship now supports {escape(school_name)}</h2>"
        "<p>Hi there,</p>"
        f"<p>We have placed your sponsorship for <em>{escape(purpose)}</em> with "
        f"{escape(school_name)}, which now has Huey Books{until}. It renews "
        "automatically while you keep sponsoring.</p>"
        "<p>Thank you,<br>The Huey Books team</p>"
    )


def render_sponsorship_response_html(
    school_name: str, accepted: bool, account_url: str
) -> str:
    """Sent to a sponsor when a school accepts or declines their offer."""
    if accepted:
        body = (
            f"<h2>{escape(school_name)} accepted your offer</h2>"
            "<p>Hi there,</p>"
            f"<p>{escape(school_name)} has accepted your offer to pay for its Huey "
            "Books subscription. Set up payment to start it.</p>"
            f"{_button(account_url, 'Set up payment')}"
        )
    else:
        body = (
            f"<h2>{escape(school_name)} declined your offer</h2>"
            "<p>Hi there,</p>"
            f"<p>{escape(school_name)} has declined your offer to pay for its "
            "Huey Books subscription. Nothing has been charged.</p>"
        )
    return _shell(body + "<p>Thank you,<br>The Huey Books team</p>")


def render_sponsorship_withdrawn_html(school_name: str, sponsor_name: str) -> str:
    """Sent to a school when its sponsor withdraws before paying."""
    return _shell(
        f"<h2>{escape(sponsor_name)} withdrew their sponsorship</h2>"
        "<p>Hi there,</p>"
        f"<p>{escape(sponsor_name)} is no longer offering to pay for "
        f"{escape(school_name)}'s Huey Books subscription. Nothing was charged. "
        "Your school can still pay for itself from its billing page.</p>"
        "<p>Happy reading,<br>The Huey Books team</p>"
    )


def render_staff_new_school_alert_html(
    *,
    school_name: str,
    wriveted_id: str,
    contact_name: Optional[str],
    contact_email: Optional[str],
    contact_role: Optional[str],
    country_code: Optional[str],
    student_count_estimate: Optional[int],
    message: Optional[str],
) -> str:
    """Internal alert (to staff) that a new school has signed up."""

    def row(label: str, value) -> str:
        return (
            f'<tr><td style="padding:3px 12px 3px 0;color:#888;">{escape(label)}</td>'
            f'<td style="padding:3px 0;">{escape(str(value)) if value not in (None, "") else "&mdash;"}</td></tr>'
        )

    table = (
        '<table style="border-collapse:collapse;font-size:14px;">'
        + row("School", school_name)
        + row("Wriveted id", wriveted_id)
        + row("Contact", contact_name)
        + row("Email", contact_email)
        + row("Role", contact_role)
        + row("Country", country_code)
        + row("Est. students", student_count_estimate)
        + row("Message", message)
        + "</table>"
    )
    return _shell(
        "<h2>New school signup</h2>"
        "<p>A school just self-registered on Huey Books and is pending payment.</p>"
        f"{table}"
    )
