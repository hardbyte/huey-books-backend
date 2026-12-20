from app.services import family_emails
from app.services.family_emails import (
    CheerLink,
    render_cheer_received,
    render_reading_alert,
    render_supporter_invitation,
)


def _render(**overrides):
    values = {
        "supporter_name": "Jo",
        "child_name": "Ava",
        "inviter_name": "Pat",
        "accept_url": "https://hueybooks.com/cheer/accept/?token=abc",
    }
    return render_supporter_invitation(**(values | overrides))


def test_invitation_says_who_and_what_up_front():
    email = _render()
    assert email.subject == "Pat invited you to cheer on Ava's reading"
    assert email.preheader.startswith("We'll tell you when Ava reads")
    assert "Ava would love you to cheer on their reading" in email.html
    assert 'href="https://hueybooks.com/cheer/accept/?token=abc"' in email.html
    # The nickname is only how cheers are signed, never a role offered here.
    assert "As a supporter you get reading updates" in email.html


def test_invitation_has_a_plain_text_twin_with_the_link():
    email = _render()
    assert "https://hueybooks.com/cheer/accept/?token=abc" in email.text
    assert "<" not in email.text


def test_names_are_escaped_in_html():
    email = _render(child_name="<script>", inviter_name='Pat "& co"')
    assert "<script>" not in email.html
    assert "&lt;script&gt;" in email.html
    assert "Pat &quot;&amp; co&quot;" in email.html


def _alert(**overrides):
    values = {
        "supporter_name": "Jo",
        "child_name": "Ava",
        "inviter_name": "Pat",
        "book_title": "The Twits",
        "cover_url": None,
        "emoji": "😂",
        "descriptor": "funny",
        "finished": False,
        "days_read_this_week": 3,
        "cheers": [
            CheerLink("👏", "clap", "https://hueybooks.com/cheer/?t=x&emoji=clap")
        ],
        "note_url": "https://hueybooks.com/cheer/?t=x",
        "pause_url": "https://hueybooks.com/cheer/emails/?t=p&action=pause",
        "leave_url": "https://hueybooks.com/cheer/emails/?t=p&action=leave",
    }
    return render_reading_alert(**(values | overrides))


def test_reading_alert_leads_with_the_child_and_book():
    email = _alert()
    assert email.subject == "Ava read The Twits 😂"
    assert "Day 3 of reading this week" in email.html
    assert 'href="https://hueybooks.com/cheer/?t=x&amp;emoji=clap"' in email.html
    assert "Pause these emails" in email.html
    assert "https://hueybooks.com/cheer/?t=x" in email.text


def test_reading_alert_skips_the_streak_on_the_first_day():
    assert "of reading this week" not in _alert(days_read_this_week=1).html


def test_subject_stays_on_one_line():
    email = _alert(book_title="Line one\r\nBcc: someone@example.com")
    assert "\n" not in email.subject and "\r" not in email.subject


def test_cheer_received_shows_the_parent_what_was_sent():
    email = render_cheer_received(
        child_name="Ava",
        nickname="Nana",
        emoji="🤩",
        message="<b>So proud</b>",
        book_title="The Twits",
        family_url="https://hueybooks.com/dashboard/?child=1",
    )
    assert email.subject == "Nana sent Ava a cheer 🤩"
    assert "&lt;b&gt;So proud&lt;/b&gt;" in email.html
    assert "<b>So proud</b>" in email.text


def test_guardian_invitation_names_every_child_and_escapes_html():
    rendered = family_emails.render_guardian_invitation(
        invitee_name="Sam",
        inviter_name="<Pat>",
        child_names=["Ava", "Leo", "Mia"],
        accept_url="https://hueybooks.com/family/join/?token=abc",
    )
    assert (
        rendered.subject == "<Pat> invited you to help with Ava, Leo and Mia's reading"
    )
    assert "&lt;Pat&gt;" in rendered.html and "<Pat>" not in rendered.html
    assert "https://hueybooks.com/family/join/?token=abc" in rendered.text
    for word in ("mum", "dad", "partner", "co-parent"):
        assert word not in rendered.text.lower()


def test_guardian_joined_tells_the_inviter():
    rendered = family_emails.render_guardian_joined(
        inviter_name="Pat",
        joined_name="Sam",
        child_names=["Ava"],
        family_url="https://hueybooks.com/family/",
    )
    assert rendered.subject == "Sam can now see Ava's reading"
    assert "remove Sam" in rendered.text
