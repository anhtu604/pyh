# PB-N01 2026-12-16: lỗi component dùng chung video/src/anatomy/IntestinalVitaminCAbsorption.tsx
# mở phiếu dev code_defect nhưng không báo vào hộp thư topics/inbox/factory-errors/.
from __future__ import annotations

from pathlib import Path

from healthvideo.storage.files import write_yaml_atomic
from healthvideo.workflows import incidents

PB_N01_SLUG = "dung-than-de-giai-doc-chua-benh-khi-nao-than-hoat-tinh-moi-co-ich"
PB_N01_COMPONENT = "video/src/anatomy/IntestinalVitaminCAbsorption.tsx"
PB_N01_CAUSE = (
    "Bước chấm sản phẩm phát hiện lỗi hiển thị trong component dùng chung "
    "video/src/anatomy/IntestinalVitaminCAbsorption.tsx."
)


def _pb_n01_incident(*, klass: incidents.Klass = "code_defect", code: str = "product_review.component_defect") -> incidents.Incident:
    return incidents.Incident(
        revision="002",
        station="product_review",
        code=code,
        target=incidents.Target(file=PB_N01_COMPONENT, scene="S04"),
        input_hash="pb-n01-20261216-1127",
        klass=klass,
        message=PB_N01_CAUSE,
    )


def _inbox_files(root: Path) -> list[Path]:
    inbox = root / "topics/inbox/factory-errors"
    if not inbox.is_dir():
        return []
    return sorted(p for p in inbox.iterdir() if p.is_file())


def test_open_code_defect_ticket_writes_one_inbox_note_with_project_code_and_diag(tmp_path: Path) -> None:
    write_yaml_atomic(
        tmp_path / "topics/project-codes.yaml",
        {"version": 1, "codes": {PB_N01_SLUG: "PB-N01"}},
    )
    inc = _pb_n01_incident()
    diag_rel = f"topics/logs/{PB_N01_SLUG}/diag-{inc.key()[:24]}.yaml"
    write_yaml_atomic(
        tmp_path / diag_rel,
        {"action": "repair", "files": [PB_N01_COMPONENT], "delegate_role": None},
    )

    ticket_path = incidents.open_ticket(
        tmp_path, PB_N01_SLUG, inc, cause=PB_N01_CAUSE, files=[PB_N01_COMPONENT],
    )
    ticket_id = ticket_path.stem

    notes = _inbox_files(tmp_path)
    assert len(notes) == 1
    note = notes[0]
    assert note.name.endswith(f"-PB-N01-{ticket_id[-12:]}.md")

    text = note.read_text(encoding="utf-8")
    assert ticket_id in text
    assert PB_N01_COMPONENT in text
    assert diag_rel in text
    assert f"Kiểm `topics/dev-tickets/{ticket_id}.yaml`; nếu đã `fixed`/`obsolete` thì chuyển file này vào `done/`." in text


def test_open_ticket_twice_same_incident_does_not_duplicate_inbox_note(tmp_path: Path) -> None:
    inc = _pb_n01_incident()

    incidents.open_ticket(tmp_path, PB_N01_SLUG, inc, cause=PB_N01_CAUSE, files=[PB_N01_COMPONENT])
    incidents.open_ticket(tmp_path, PB_N01_SLUG, inc, cause=PB_N01_CAUSE, files=[PB_N01_COMPONENT])

    notes = _inbox_files(tmp_path)
    assert len(notes) == 1
    assert f"-{PB_N01_SLUG}-" in notes[0].name


def test_reopen_ticket_after_note_moved_to_done_does_not_rewrite_inbox_note(tmp_path: Path) -> None:
    inc = _pb_n01_incident()
    ticket_path = incidents.open_ticket(
        tmp_path, PB_N01_SLUG, inc, cause=PB_N01_CAUSE, files=[PB_N01_COMPONENT],
    )
    notes = _inbox_files(tmp_path)
    assert len(notes) == 1

    done_dir = tmp_path / "topics/inbox/factory-errors/done"
    done_dir.mkdir(parents=True, exist_ok=True)
    notes[0].rename(done_dir / notes[0].name)
    assert _inbox_files(tmp_path) == []

    # Đóng phiếu rồi mở lại cùng incident -> phải idempotent theo ticket id vì đã có trong done/.
    incidents.close_ticket(tmp_path, ticket_path.stem, commit="abc1234")
    incidents.open_ticket(tmp_path, PB_N01_SLUG, inc, cause=PB_N01_CAUSE, files=[PB_N01_COMPONENT])

    assert _inbox_files(tmp_path) == []


def test_content_quality_ticket_does_not_write_inbox_note(tmp_path: Path) -> None:
    inc = _pb_n01_incident(klass="content_quality", code="product_review.editorial_stop")

    incidents.open_ticket(tmp_path, PB_N01_SLUG, inc, cause="Cần biên tập lại nội dung.", files=[])

    assert _inbox_files(tmp_path) == []


def test_doctor_decision_ticket_does_not_write_inbox_note(tmp_path: Path) -> None:
    inc = _pb_n01_incident(klass="code_defect", code="review_budget.exhausted.product")

    incidents.open_ticket(tmp_path, PB_N01_SLUG, inc, cause="Hết ngân sách chấm sản phẩm.", files=[])

    assert _inbox_files(tmp_path) == []


def test_unwritable_inbox_does_not_break_open_ticket(tmp_path: Path) -> None:
    inbox_path = tmp_path / "topics/inbox/factory-errors"
    inbox_path.parent.mkdir(parents=True, exist_ok=True)
    inbox_path.write_text("blocking file", encoding="utf-8")

    inc = _pb_n01_incident()
    ticket_path = incidents.open_ticket(
        tmp_path, PB_N01_SLUG, inc, cause=PB_N01_CAUSE, files=[PB_N01_COMPONENT],
    )

    assert ticket_path.is_file()
    assert inbox_path.is_file()
