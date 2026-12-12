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
    nickname: str,
    inviter_name: str,
    accept_url: str,
) -> RenderedEmail:
    """Asks someone a parent named to cheer on their child's reading."""
    supporter, child, nick, inviter = (
        escape(supporter_name),
        escape(child_name),
        escape(nickname),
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
        f'16px;{_FONT}font-size:15px">{child} will see your cheers as coming from '
        f"<b>{nick}</b>.</td></tr></table>"
        f"{_button(accept_url, f'Yes, I will cheer {child_name} on')}"
        f'<p style="margin:6px 0 0;font-size:14px;color:{_MUTED}">You won\'t need '
        "a password. We'll email you at most once a day, and you can stop any "
        "time. This link works for 14 days.</p>"
    )
    footer = (
        f"You got this because {inviter} entered your email address on Huey "
        f"Books. If you don't know {inviter}, ignore this email and we won't "
        "contact you again."
    )
    text = (
        f"Hi {supporter_name},\n\n"
        f"{inviter_name} has set up Huey Books for {child_name}, and asked us to "
        f"tell you whenever {child_name} reads. You can send an emoji or a short "
        f"note, and they'll see it next time they open Huey. {child_name} will "
        f"see your cheers as coming from {nickname}.\n\n"
        f"Yes, I will cheer {child_name} on: {accept_url}\n\n"
        "You won't need a password. We'll email you at most once a day, and you "
        "can stop any time. This link works for 14 days.\n\n"
        f"You got this because {inviter_name} entered your email address on Huey "
        f"Books. If you don't know {inviter_name}, ignore this email and we won't "
        "contact you again.\n"
    )
    return RenderedEmail(
        subject=subject,
        preheader=preheader,
        html=_frame(preheader, body, footer),
        text=text,
    )
