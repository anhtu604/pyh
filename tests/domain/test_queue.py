from datetime import date

import pytest
from pydantic import ValidationError

from healthvideo.domain.queue import (
    DEFAULT_DISTRIBUTION,
    SERIES_DISTRIBUTION,
    TIKTOK_FULL_DISTRIBUTION,
    QueueEntry,
)


@pytest.mark.parametrize("bad_slug", ["AB", "co dau", "x" * 81])
def test_bad_slug_rejected(bad_slug: str) -> None:
    with pytest.raises(ValidationError):
        QueueEntry(
            slug=bad_slug,
            title="Ăn mặn và huyết áp",
            question="Ăn mặn ảnh hưởng thế nào đến huyết áp?",
            added=date(2026, 10, 22),
        )


def test_distribution_is_serialized_only_for_series():
    raw = {"slug": "topic-thu", "title": "Tiêu đề", "question": "Câu hỏi", "added": "2026-12-13"}
    legacy = QueueEntry.model_validate(raw)
    assert legacy.distribution == "youtube_clips"
    assert legacy.model_dump(mode="json") == {**raw, "doctor_note": None}
    series = QueueEntry.model_validate({**raw, "distribution": "youtube_tiktok_series"})
    assert series.model_dump(mode="json")["distribution"] == SERIES_DISTRIBUTION
    tiktok = QueueEntry.model_validate({**raw, "distribution": TIKTOK_FULL_DISTRIBUTION})
    assert tiktok.distribution == "tiktok_full"
    assert tiktok.model_dump(mode="json")["distribution"] == "tiktok_full"
    assert DEFAULT_DISTRIBUTION == "youtube_clips"
