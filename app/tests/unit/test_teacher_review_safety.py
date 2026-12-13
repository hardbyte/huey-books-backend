from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.api.works import bulk_work_access_control_list
from app.models.labelset import LabelOrigin
from app.models.user import UserAccountType
from app.repositories.labelset_repository import labelset_repository
from app.repositories.review_repository import AI_ORIGINS
from app.schemas.labelset import LabelSetCreateIn
from app.schemas.review import LabelSetReviewIn
from app.services.reviews import ReviewService


def test_teacher_promotion_preserves_unchecked():
    labelsets = MagicMock()
    labelsets.get_for_review.return_value = (
        SimpleNamespace(id=1, checked=None, min_age=None, max_age=None),
        {"reading_ability_keys": []},
    )
    session = MagicMock()
    ReviewService(labelsets=labelsets, reviews=MagicMock()).submit(
        session,
        MagicMock(),
        SimpleNamespace(
            id=uuid4(), type=UserAccountType.EDUCATOR, is_active=True, school_id=1
        ),
        LabelSetReviewIn(min_age=3, max_age=5),
    )
    assert labelsets.patch.call_args.args[2].checked is None
    session.commit.assert_called_once()


def test_educators_cannot_directly_modify_shared_catalogue():
    assert not any(rule[1] == "role:educator" for rule in bulk_work_access_control_list)


def test_ai_assisted_is_in_review_queue():
    assert LabelOrigin.AI_ASSISTED in AI_ORIGINS


def test_ai_metadata_patch_preserves_existing_evidence_and_checked_flag():
    labelset = SimpleNamespace(info={"legacy": {"evidence": "preserved"}}, checked=True)
    data = LabelSetCreateIn(
        info={
            "ai_assistance": {
                "model": "example-model-v1",
                "sources": ["https://example.org/book"],
            }
        }
    )
    labelset_repository.patch(MagicMock(), labelset, data)
    assert labelset.checked is True
    assert labelset.info["legacy"] == {"evidence": "preserved"}
    assert labelset.info["ai_assistance"]["schema_version"] == 1
    assert labelset.info["ai_assistance"]["model"] == "example-model-v1"


def test_ai_metadata_rejects_unsafe_source_urls():
    with pytest.raises(ValidationError):
        LabelSetCreateIn(info={"ai_assistance": {"sources": ["javascript:alert(1)"]}})


def test_new_research_record_does_not_inherit_an_old_model():
    labelset = SimpleNamespace(
        info={
            "ai_assistance": {
                "model": "old-model",
                "run": "old-run",
                "generated_at": "2020-01-01T00:00:00Z",
            }
        },
        checked=None,
    )
    data = LabelSetCreateIn(info={"ai_assistance": {"run": "new-run", "sources": []}})
    labelset_repository.patch(MagicMock(), labelset, data)
    assert "model" not in labelset.info["ai_assistance"]
    assert "generated_at" not in labelset.info["ai_assistance"]


@pytest.mark.parametrize(
    "values",
    [
        {"min_age": 8, "max_age": 4},
        {"min_age": -1},
        {"max_age": 101},
        {"hue_primary_key": "invented"},
        {"reading_ability_key": "invented"},
    ],
)
def test_invalid_review_labels_rejected(values):
    with pytest.raises(ValidationError):
        LabelSetReviewIn(**values)


def test_review_summary_is_stripped_and_blank_means_not_provided():
    assert (
        LabelSetReviewIn(huey_summary="  A kind bear.  ").huey_summary == "A kind bear."
    )
    assert LabelSetReviewIn(huey_summary="   ").huey_summary is None


def test_review_summary_rejects_over_1000_characters():
    assert LabelSetReviewIn(huey_summary="a" * 1000).huey_summary
    with pytest.raises(ValidationError):
        LabelSetReviewIn(huey_summary="a" * 1001)


def _submit_summary_review(
    account_type: UserAccountType, labelset: SimpleNamespace, **review_fields
):
    labelsets = MagicMock()
    labelsets.get_for_review.return_value = (
        labelset,
        {"reading_ability_keys": []},
    )
    labelsets.patch.side_effect = lambda session, target, data, commit=False: (
        labelset_repository.patch(session, target, data, commit=commit)
    )
    reviews = MagicMock()
    ReviewService(labelsets=labelsets, reviews=reviews).submit(
        MagicMock(),
        MagicMock(),
        SimpleNamespace(id=uuid4(), type=account_type, is_active=True, school_id=1),
        LabelSetReviewIn(**review_fields),
    )
    return reviews


def _labelset(**overrides) -> SimpleNamespace:
    fields = dict(
        id=1,
        checked=None,
        min_age=None,
        max_age=None,
        huey_summary="Old blurb...",
        summary_origin=LabelOrigin.AI_ASSISTED,
        info={},
    )
    return SimpleNamespace(**{**fields, **overrides})


def test_staff_summary_is_promoted_with_human_origin():
    labelset = _labelset()
    reviews = _submit_summary_review(
        UserAccountType.WRIVETED, labelset, huey_summary="A kind bear learns to share."
    )
    assert labelset.huey_summary == "A kind bear learns to share."
    assert labelset.summary_origin == LabelOrigin.HUMAN
    assert reviews.upsert_review.call_args.kwargs["data"].huey_summary


def test_educator_summary_does_not_overwrite_human_summary():
    labelset = _labelset(
        huey_summary="Staff written.", summary_origin=LabelOrigin.HUMAN
    )
    _submit_summary_review(
        UserAccountType.EDUCATOR, labelset, huey_summary="Educator rewrite."
    )
    assert labelset.huey_summary == "Staff written."
    assert labelset.summary_origin == LabelOrigin.HUMAN


def test_educator_summary_overwrites_ai_summary_with_educator_origin():
    labelset = _labelset()
    _submit_summary_review(
        UserAccountType.EDUCATOR, labelset, huey_summary="Educator rewrite."
    )
    assert labelset.huey_summary == "Educator rewrite."
    assert labelset.summary_origin == LabelOrigin.EDUCATOR


def test_omitted_summary_leaves_labelset_summary_untouched():
    labelset = _labelset()
    _submit_summary_review(UserAccountType.WRIVETED, labelset, notes="Checked.")
    assert labelset.huey_summary == "Old blurb..."
    assert labelset.summary_origin == LabelOrigin.AI_ASSISTED
