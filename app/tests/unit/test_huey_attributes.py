from app.schemas.users.huey_attributes import HueyAttributes


def test_a_single_reading_level_string_reads_as_a_list():
    assert HueyAttributes(reading_ability="TREEHOUSE").reading_ability == ["TREEHOUSE"]


def test_an_empty_reading_level_reads_as_none():
    assert HueyAttributes(reading_ability="").reading_ability is None


def test_a_list_of_levels_is_unchanged():
    attrs = HueyAttributes(reading_ability=["SPOT", "CAT_HAT"])
    assert attrs.reading_ability == ["SPOT", "CAT_HAT"]
