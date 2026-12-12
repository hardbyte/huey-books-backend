from app.services.family_emails import render_supporter_invitation


def _render(**overrides):
    values = {
        "supporter_name": "Jo",
        "child_name": "Ava",
        "nickname": "Nana",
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
    assert "<b>Nana</b>" in email.html


def test_invitation_has_a_plain_text_twin_with_the_link():
    email = _render()
    assert "https://hueybooks.com/cheer/accept/?token=abc" in email.text
    assert "<" not in email.text


def test_names_are_escaped_in_html():
    email = _render(child_name="<script>", inviter_name='Pat "& co"')
    assert "<script>" not in email.html
    assert "&lt;script&gt;" in email.html
    assert "Pat &quot;&amp; co&quot;" in email.html
