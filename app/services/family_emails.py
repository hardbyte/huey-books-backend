"""Emails for families and the people who cheer on their children.

Supporters are often grandparents reading on a phone, so these follow one
layout: a light-blue Huey header, one short message, one large action, and a
footer that says why the email came and how to stop it. They use table layout
and inline styles for email clients, and every HTML body has a plain-text
twin.
"""

from dataclasses import dataclass
from html import escape

from app.config import get_settings

_NAVY = "#262F69"
_MUTED = "#5b6483"
_FONT = f"font-family:Nunito,'Segoe UI',Helvetica,Arial,sans-serif;color:{_NAVY};"


@dataclass(frozen=True)
class RenderedEmail:
    subject: str
    preheader: str
    html: str
    text: str

    def __post_init__(self):
        # Names and book titles come from users and catalogue data; a line
        # break in a subject would be rejected as a header injection.
        object.__setattr__(self, "subject", " ".join(self.subject.split()))


def _frame(preheader: str, body: str, footer: str) -> str:
    huey = f"{get_settings().HUEY_BOOKS_APP_URL.rstrip('/')}/huey.png"
    hidden = (
        "display:none;max-height:0;overflow:hidden;mso-hide:all;"
        "font-size:1px;line-height:1px;color:#ffffff;opacity:0"
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light dark">'
        '<meta name="supported-color-schemes" content="light dark"></head>'
        '<body style="margin:0;padding:0;background:#eef1f7">'
        f'<div style="{hidden}">{escape(preheader)}</div>'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="background:#eef1f7"><tr><td align="center" style="padding:16px 8px">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="max-width:600px;background:#ffffff;border-radius:12px;overflow:hidden">'
        '<tr><td style="background:#D6F3F3;padding:18px 22px;'
        f'{_FONT}"><img src="{escape(huey, quote=True)}" width="44" height="35" '
        'alt="Huey" style="vertical-align:middle;border:0"> '
        '<span style="font-weight:800;font-size:17px;vertical-align:middle;'
        'margin-left:6px">Huey Books</span></td></tr>'
        f'<tr><td style="padding:22px 22px 10px;{_FONT}font-size:16px;'
        f'line-height:1.55">{body}</td></tr>'
        f'<tr><td style="padding:16px 22px 22px;{_FONT}font-size:12.5px;'
        f'line-height:1.5;color:{_MUTED};border-top:1px solid #e6e9f2">{footer}'
        "</td></tr></table></td></tr></table></body></html>"
    )


def _button(href: str, label: str) -> str:
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" '
        f'style="margin:22px 0 8px"><tr><td style="background:{_NAVY};'
        f'border-radius:999px"><a href="{escape(href, quote=True)}" '
        f'style="display:inline-block;padding:14px 26px;{_FONT}color:#ffffff;'
        f'font-weight:800;font-size:17px;text-decoration:none">{escape(label)}</a>'
        "</td></tr></table>"
    )


def render_supporter_invitation(
    *,
    supporter_name: str,
    child_name: str,
    inviter_name: str,
    accept_url: str,
) -> RenderedEmail:
    """Asks someone a parent named to cheer on their child's reading."""
    supporter, child, inviter = (
        escape(supporter_name),
        escape(child_name),
        escape(inviter_name),
    )
    subject = f"{inviter_name} invited you to cheer on {child_name}'s reading"
    preheader = (
        f"We'll tell you when {child_name} reads, and you can send a cheer back."
    )
    body = (
        '<h1 style="margin:0 0 12px;font-size:24px;line-height:1.2;'
        f'font-weight:800">{child} would love you to cheer on their reading</h1>'
        f'<p style="margin:0 0 14px">Hi {supporter}, {inviter} has set up Huey '
        f"Books for {child}, and asked us to tell you whenever {child} reads. "
        "You can send an emoji or a short note, and they'll see it next time "
        "they open Huey.</p>"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="background:#FFF6CC;border-radius:12px"><tr><td style="padding:12px '
        f'16px;{_FONT}font-size:15px">As a supporter you get reading updates '
        "and can send cheers. You won't see anything else about "
        f"{child}.</td></tr></table>"
        f"{_button(accept_url, f'Yes, I will cheer {child_name} on')}"
        f'<p style="margin:6px 0 0;font-size:14px;color:{_MUTED}">You won\'t need '
        "a password. We'll email you at most once a day, and you can stop any "
        "time. This link works for 14 days.</p>"
    )
    footer = (
        f"You got this because {inviter} entered your email address on Huey "
        f"Books. If you don't know {inviter}, ignore this email and we won't "
        f"contact you again. Replies to this email go to the Huey Books team, "
        f"not to {inviter}."
    )
    text = (
        f"Hi {supporter_name},\n\n"
        f"{inviter_name} has set up Huey Books for {child_name}, and asked us to "
        f"tell you whenever {child_name} reads. You can send an emoji or a short "
        f"note, and they'll see it next time they open Huey. As a supporter you "
        f"get reading updates and can send cheers. You won't see anything else "
        f"about {child_name}.\n\n"
        f"Yes, I will cheer {child_name} on: {accept_url}\n\n"
        "You won't need a password. We'll email you at most once a day, and you "
        "can stop any time. This link works for 14 days.\n\n"
        f"You got this because {inviter_name} entered your email address on Huey "
        f"Books. If you don't know {inviter_name}, ignore this email and we won't "
        f"contact you again. Replies to this email go to the Huey Books team, "
        f"not to {inviter_name}.\n"
    )
    return RenderedEmail(
        subject=subject,
        preheader=preheader,
        html=_frame(preheader, body, footer),
        text=text,
    )


def render_supporter_joined(
    *,
    inviter_name: str,
    supporter_name: str,
    nickname: str,
    child_name: str,
    family_url: str,
) -> RenderedEmail:
    """Tells the grown-up who invited a supporter that they said yes."""
    inviter, supporter, nick, child = (
        escape(inviter_name),
        escape(supporter_name),
        escape(nickname),
        escape(child_name),
    )
    subject = f"{supporter_name} is now cheering on {child_name}'s reading"
    preheader = f"{supporter_name} accepted your invitation on Huey Books."
    body = (
        '<h1 style="margin:0 0 12px;font-size:24px;line-height:1.2;'
        f'font-weight:800">{supporter} said yes</h1>'
        f'<p style="margin:0 0 14px">Hi {inviter}, {supporter} accepted your '
        f"invitation to cheer on {child}'s reading. They'll hear when {child} "
        f"reads, and {child} will see their cheers as coming from <b>{nick}</b>."
        "</p>"
        f"{_button(family_url, 'Open your family page')}"
        f'<p style="margin:6px 0 0;font-size:14px;color:{_MUTED}">You can change '
        f"what {supporter} sees, or remove them, from your family page.</p>"
    )
    footer = "You got this because you invited someone to Huey Books."
    text = (
        f"Hi {inviter_name},\n\n"
        f"{supporter_name} accepted your invitation to cheer on {child_name}'s "
        f"reading. They'll hear when {child_name} reads, and {child_name} will "
        f"see their cheers as coming from {nickname}.\n\n"
        f"Open your family page: {family_url}\n\n"
        f"You can change what {supporter_name} sees, or remove them, from your "
        "family page.\n"
    )
    return RenderedEmail(
        subject=subject,
        preheader=preheader,
        html=_frame(preheader, body, footer),
        text=text,
    )


def join_names(names: list[str]) -> str:
    """Freddie, Juliet and Leo."""
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def render_guardian_invitation(
    *,
    invitee_name: str,
    inviter_name: str,
    child_names: list[str],
    accept_url: str,
) -> RenderedEmail:
    """Asks another grown-up to help look after children's reading."""
    children = join_names(child_names)
    invitee, inviter, kids = (
        escape(invitee_name),
        escape(inviter_name),
        escape(children),
    )
    subject = f"{inviter_name} invited you to help with {children}'s reading"
    preheader = f"Follow {children}'s reading and cheer them on, with your own login."
    body = (
        '<h1 style="margin:0 0 12px;font-size:24px;line-height:1.2;'
        f"font-weight:800\">Help look after {kids}'s reading</h1>"
        f'<p style="margin:0 0 14px">Hi {invitee}, {inviter} uses Huey Books to '
        f"keep track of {kids}'s reading at home, and would like you to look "
        "after it with them.</p>"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="background:#FFF6CC;border-radius:12px"><tr><td style="padding:12px '
        f"16px;{_FONT}font-size:15px\">You'll see the same reading log, "
        f"supporters and cheers as {inviter}, and you can update the profiles "
        "too.</td></tr></table>"
        f"{_button(accept_url, 'Join on Huey Books')}"
        f'<p style="margin:6px 0 0;font-size:14px;color:{_MUTED}">You\'ll sign in '
        "with this email address, using a link we send you, so there's no "
        "password. This invitation works for 14 days.</p>"
    )
    footer = (
        f"You got this because {inviter} entered your email address on Huey "
        f"Books. If you don't know {inviter}, ignore this email and nothing "
        "will change."
    )
    text = (
        f"Hi {invitee_name},\n\n"
        f"{inviter_name} uses Huey Books to keep track of {children}'s reading at "
        "home, and would like you to look after it with them. You'll see the same "
        f"reading log, supporters and cheers as {inviter_name}, and you can update "
        "the profiles too.\n\n"
        f"Join on Huey Books: {accept_url}\n\n"
        "You'll sign in with this email address, using a link we send you, so "
        "there's no password. This invitation works for 14 days.\n\n"
        f"You got this because {inviter_name} entered your email address on Huey "
        f"Books. If you don't know {inviter_name}, ignore this email and nothing "
        "will change.\n"
    )
    return RenderedEmail(
        subject=subject,
        preheader=preheader,
        html=_frame(preheader, body, footer),
        text=text,
    )


def render_school_guardian_invitation(
    *,
    invitee_name: str,
    school_name: str,
    child_name: str,
    accept_url: str,
) -> RenderedEmail:
    """Asks a family grown-up to follow a student's reading at home."""
    invitee, school, child = (
        escape(invitee_name),
        escape(school_name),
        escape(child_name),
    )
    subject = f"{school_name} invited you to follow {child_name}'s reading"
    preheader = f"Log {child_name}'s reading at home and cheer them on, for free."
    body = (
        '<h1 style="margin:0 0 12px;font-size:24px;line-height:1.2;'
        f"font-weight:800\">Follow {child}'s reading</h1>"
        f'<p style="margin:0 0 14px">Hi {invitee}, {school} uses Huey Books '
        f"with {child}'s class and has invited you to follow {child}'s reading "
        "from home.</p>"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="background:#FFF6CC;border-radius:12px"><tr><td style="padding:12px '
        f'16px;{_FONT}font-size:15px">You can log the books {child} reads at '
        "home, and invite family to cheer them on. It's free.</td></tr></table>"
        f"{_button(accept_url, 'Join on Huey Books')}"
        f'<p style="margin:6px 0 0;font-size:14px;color:{_MUTED}">You\'ll sign in '
        "with this email address, using a link we send you, so there's no "
        "password. This invitation works for 14 days.</p>"
    )
    footer = (
        f"You got this because {school} entered your email address on Huey "
        "Books. If you weren't expecting it, ignore this email and nothing "
        "will change."
    )
    text = (
        f"Hi {invitee_name},\n\n"
        f"{school_name} uses Huey Books with {child_name}'s class and has invited "
        f"you to follow {child_name}'s reading from home. You can log the books "
        f"{child_name} reads at home, and invite family to cheer them on. "
        "It's free.\n\n"
        f"Join on Huey Books: {accept_url}\n\n"
        "You'll sign in with this email address, using a link we send you, so "
        "there's no password. This invitation works for 14 days.\n\n"
        f"If you weren't expecting this from {school_name}, ignore this email "
        "and nothing will change.\n"
    )
    return RenderedEmail(
        subject=subject,
        preheader=preheader,
        html=_frame(preheader, body, footer),
        text=text,
    )


def render_guardian_joined(
    *,
    inviter_name: str,
    joined_name: str,
    child_names: list[str],
    family_url: str,
) -> RenderedEmail:
    """Tells the grown-up who sent an invitation that it was accepted."""
    children = join_names(child_names)
    inviter, joined, kids = (
        escape(inviter_name),
        escape(joined_name),
        escape(children),
    )
    subject = f"{joined_name} can now see {children}'s reading"
    preheader = f"{joined_name} accepted your invitation on Huey Books."
    body = (
        '<h1 style="margin:0 0 12px;font-size:24px;line-height:1.2;'
        f'font-weight:800">{joined} has joined</h1>'
        f'<p style="margin:0 0 14px">Hi {inviter}, {joined} accepted your '
        f"invitation and can now see and update {kids}'s reading on Huey Books."
        "</p>"
        f"{_button(family_url, 'Open your family page')}"
        f'<p style="margin:6px 0 0;font-size:14px;color:{_MUTED}">You can remove '
        f"{joined} from your family page at any time.</p>"
    )
    footer = "You got this because you invited someone to Huey Books."
    text = (
        f"Hi {inviter_name},\n\n"
        f"{joined_name} accepted your invitation and can now see and update "
        f"{children}'s reading on Huey Books.\n\n"
        f"Open your family page: {family_url}\n\n"
        f"You can remove {joined_name} from your family page at any time.\n"
    )
    return RenderedEmail(
        subject=subject,
        preheader=preheader,
        html=_frame(preheader, body, footer),
        text=text,
    )


@dataclass(frozen=True)
class CheerLink:
    emoji: str
    label: str
    url: str


def _footer_links(links: list[tuple[str, str]]) -> str:
    return " · ".join(
        f'<a href="{escape(url, quote=True)}" style="color:{_MUTED}">{escape(text)}</a>'
        for text, url in links
    )


def render_reading_alert(
    *,
    supporter_name: str,
    child_name: str,
    inviter_name: str,
    book_title: str,
    cover_url: str | None,
    emoji: str,
    descriptor: str,
    finished: bool,
    days_read_this_week: int,
    cheers: list[CheerLink],
    note_url: str,
    pause_url: str,
    leave_url: str,
) -> RenderedEmail:
    """Tells a supporter the child read, with one-tap cheers."""
    child, book = escape(child_name), escape(book_title)
    did = "finished" if finished else "read some of"
    said = f" and said it was {descriptor}" if descriptor else ""
    subject = f"{child_name} {'finished' if finished else 'read'} {book_title} {emoji}"
    preheader = (
        f"{child_name} said it was {descriptor}. Tap to send a cheer."
        if descriptor
        else f"Tap to send {child_name} a cheer."
    )
    cover = (
        f'<img src="{escape(cover_url, quote=True)}" width="70" alt="" '
        'style="display:block;border-radius:4px;border:0">'
        if cover_url
        else '<div style="width:70px;height:103px;border-radius:4px;'
        'background:#408E8C"></div>'
    )
    badge = (
        '<br><span style="display:inline-block;margin-top:8px;background:#F7DB50;'
        'border-radius:999px;padding:2px 10px;font-size:13px;font-weight:800">'
        f"Day {days_read_this_week} of reading this week</span>"
        if days_read_this_week > 1
        else ""
    )
    buttons = "".join(
        '<td style="padding:0 8px 0 0"><a href="'
        f'{escape(c.url, quote=True)}" title="{escape(c.label, quote=True)}" '
        'style="display:block;width:52px;height:52px;line-height:52px;'
        "text-align:center;font-size:28px;text-decoration:none;background:#ffffff;"
        f'border:2px solid #D6F3F3;border-radius:14px">{c.emoji}</a></td>'
        for c in cheers
    )
    body = (
        f'<p style="margin:0 0 14px">Hi {escape(supporter_name)},</p>'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="background:#F4F7FB;border-radius:14px"><tr>'
        f'<td width="84" style="padding:14px 0 14px 14px;vertical-align:top">{cover}</td>'
        f'<td style="padding:14px 16px;vertical-align:middle;{_FONT}font-size:17px;'
        f'line-height:1.45"><b>{child}</b> {did} <b>{book}</b> today{escape(said)} '
        f'<span style="font-size:22px">{escape(emoji)}</span>{badge}</td></tr></table>'
        '<p style="margin:20px 0 10px;font-weight:800;font-size:17px">'
        f"Send {child} a cheer</p>"
        f'<table role="presentation" cellpadding="0" cellspacing="0"><tr>{buttons}'
        "</tr></table>"
        f'<p style="margin:14px 0 0;font-size:15px"><a href="{escape(note_url, quote=True)}" '
        f'style="color:#5D2FC1;font-weight:700">Or write {child} a note</a></p>'
    )
    footer = (
        f"You're getting this because {escape(inviter_name)} added you as one "
        f"of {child}'s supporters on Huey Books. We send at most one of these "
        "a day.<br>"
        + _footer_links(
            [
                ("Pause these emails", pause_url),
                (f"Stop cheering for {child_name}", leave_url),
            ]
        )
    )
    text = (
        f"Hi {supporter_name},\n\n"
        f"{child_name} {did} {book_title} today{said} {emoji}\n\n"
        f"Send {child_name} a cheer: {note_url}\n\n"
        f"You're getting this because {inviter_name} added you as one of "
        f"{child_name}'s supporters on Huey Books. We send at most one of these "
        "a day.\n"
        f"Pause these emails: {pause_url}\n"
        f"Stop cheering for {child_name}: {leave_url}\n"
    )
    return RenderedEmail(subject, preheader, _frame(preheader, body, footer), text)


def render_cheer_received(
    *,
    child_name: str,
    nickname: str,
    emoji: str,
    message: str | None,
    book_title: str,
    family_url: str,
) -> RenderedEmail:
    """Tells the parent a supporter cheered, and shows exactly what was sent."""
    child, nick = escape(child_name), escape(nickname)
    subject = f"{nickname} sent {child_name} a cheer {emoji}"
    preheader = (
        f'"{message}" {child_name} will see it next time they open Huey.'
        if message
        else f"{child_name} will see it next time they open Huey."
    )
    note = f"<br>{escape(message)}" if message else ""
    body = (
        '<h1 style="margin:0 0 14px;font-size:22px;line-height:1.25;font-weight:800">'
        f"{nick} cheered on {child}'s reading</h1>"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="background:#D6F3F3;border-radius:18px 18px 18px 4px"><tr>'
        f'<td style="padding:16px 18px;{_FONT}font-size:18px;line-height:1.45">'
        f'<span style="font-size:30px">{escape(emoji)}</span>{note}<br>'
        f'<span style="font-size:14px;color:{_MUTED}">For reading '
        f"{escape(book_title)}</span></td></tr></table>"
        f'<p style="margin:16px 0 0">{child} will see this, with confetti, next '
        "time they open Huey on your device.</p>"
        f"{_button(family_url, f'Open {child_name}’s view')}"
    )
    footer = (
        f"You get these because you manage {child}'s Huey Books account. "
        + _footer_links([(f"Manage {child_name}'s supporters", family_url)])
    )
    text = (
        f"{nickname} cheered on {child_name}'s reading of {book_title}: {emoji}"
        + (f' "{message}"' if message else "")
        + f"\n\n{child_name} will see this next time they open Huey on your device.\n"
        f"Open {child_name}'s view: {family_url}\n"
    )
    return RenderedEmail(subject, preheader, _frame(preheader, body, footer), text)
