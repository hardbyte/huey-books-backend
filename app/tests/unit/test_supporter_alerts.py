from types import SimpleNamespace

from app.services.feedback import alertable_supporter_links


def _link(is_active, allow_email, allow_phone):
    return SimpleNamespace(
        is_active=is_active, allow_email=allow_email, allow_phone=allow_phone
    )


def test_only_active_links_with_a_channel_are_alerted():
    email = _link(True, True, False)
    phone = _link(True, False, True)
    silent = _link(True, False, False)
    paused_with_phone = _link(False, False, True)
    paused_with_email = _link(False, True, False)

    assert alertable_supporter_links(
        [email, phone, silent, paused_with_phone, paused_with_email]
    ) == [email, phone]
