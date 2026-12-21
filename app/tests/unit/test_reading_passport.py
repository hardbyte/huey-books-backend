import pytest

from app.services.reading_passport import generate_code, normalize_code


def test_generated_codes_survive_retyping():
    for _ in range(200):
        code = generate_code()
        assert normalize_code(code) == code
        assert normalize_code(code.replace("-", " ").title()) == code


@pytest.mark.parametrize(
    "typed,expected",
    [
        ("Brave Otter 4827", "brave-otter-4827"),
        ("brave_otter4827!", "brave-otter-4827"),
        ("  ", None),
        ("", None),
        (None, None),
        (4827, None),
    ],
)
def test_codes_are_read_however_they_are_typed(typed, expected):
    assert normalize_code(typed) == expected
