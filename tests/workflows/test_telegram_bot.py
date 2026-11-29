"""Tests for server-side gate feedback location validation across all entry points."""

from pathlib import Path

from typer.testing import CliRunner

from healthvideo import cli
from healthvideo.approver_pin import set_pin
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.storage.files import read_yaml
from healthvideo.workflows import dashboard, decision_card, telegram_bot
from tests.helpers import create_v2_project_fixture


def _setup_telegram(monkeypatch, tmp_path: Path, chat_id: str = "555001") -> tuple[list[dict], callable, Path]:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", chat_id)
    pin_file = tmp_path / "config/approver-pin.json"
    set_pin("918273", path=pin_file)
    monkeypatch.setattr(dashboard, "pin_path", lambda: pin_file)
    monkeypatch.setattr(dashboard, "reviewer_name", lambda: "BS An")
    monkeypatch.setattr(telegram_bot.factory, "start_background", lambda _root: None)
    monkeypatch.setattr(telegram_bot._PIN_LIMITER, "failures", 0)
    monkeypatch.setattr(telegram_bot._PIN_LIMITER, "locked_until", 0.0)
    sent: list[dict] = []

    def send_fn(text: str, *, reply_markup=None, chat_id=None, **_kwargs):
        sent.append({"text": text, "reply_markup": reply_markup, "chat_id": chat_id})
        return {"ok": True}

    return sent, send_fn, pin_file


def test_reject_without_location_refused_all_entry_points(tmp_path: Path, monkeypatch) -> None:
    sent, send_fn, _ = _setup_telegram(monkeypatch, tmp_path)
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    rev = project / "revisions/001"
    before_manifest = (project / "project.yaml").read_bytes()
    reviews_dir = rev / "reviews/medical"

    # 1. Dashboard app decide (reject + card other)
    for body in (
        {"action": "reject", "revision": "001", "reviewer": "BS An", "reason": "Thiếu nguồn.", "resume": 1, "pin": "918273"},
        {"action": "card", "revision": "001", "reviewer": "BS An", "choices": {}, "other": "Thiếu nguồn.", "pin": "918273"},
        {"action": "reject", "revision": "001", "reviewer": "BS An", "reason": "Sửa lại.", "line_ids": [], "scene_ids": [], "resume": 1, "pin": "918273"},
    ):
        try:
            dashboard.decide(tmp_path, project, body, limiter=dashboard.PinLimiter())
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected ValueError for body={body}")
    assert not list(reviews_dir.glob("*-rejected*.yaml"))
    assert (project / "project.yaml").read_bytes() == before_manifest

    # 2. Decision card compose
    card = decision_card.card(project)
    assert card is not None
    try:
        decision_card.compose(card, {}, "Thiếu nguồn.")
    except ValueError:
        pass
    else:
        raise AssertionError("Expected ValueError in decision_card.compose without location")

    # 3. Telegram bot reject reason step
    state = telegram_bot.load_state(tmp_path)
    telegram_bot.handle_update(
        tmp_path,
        state,
        {"update_id": 1, "message": {"message_id": 1, "chat": {"id": 555001}, "text": f"/duyet {project.name}"}},
        req=lambda *a, **k: {"ok": True},
        send_fn=send_fn,
        typing=False,
    )
    buttons = [btn for row in sent[-1]["reply_markup"]["inline_keyboard"] for btn in row]
    reject_cb = next(btn["callback_data"] for btn in buttons if "Sửa kịch bản" in btn["text"])
    telegram_bot.handle_update(
        tmp_path,
        state,
        {"update_id": 2, "callback_query": {"id": "cb1", "data": reject_cb, "message": {"message_id": 2, "chat": {"id": 555001}}}},
        req=lambda *a, **k: {"ok": True},
        send_fn=send_fn,
        typing=False,
    )
    assert state["pending_gate_input"]["step"] == "await_reason"
    telegram_bot.handle_update(
        tmp_path,
        state,
        {"update_id": 3, "message": {"message_id": 3, "chat": {"id": 555001}, "text": "Thiếu nguồn."}},
        req=lambda *a, **k: {"ok": True},
        send_fn=send_fn,
        typing=False,
    )
    assert state["pending_gate_input"]["step"] == "await_reason"
    assert "ID" in sent[-1]["text"] or "vị trí" in sent[-1]["text"]
    assert not list(reviews_dir.glob("*-rejected*.yaml"))
    assert (project / "project.yaml").read_bytes() == before_manifest

    # 4. CLI reject
    monkeypatch.setattr(cli, "_require_approval_pin", lambda: "918273")
    res = CliRunner().invoke(
        cli.app,
        [
            "review", "reject", str(project),
            "--gate", "medical", "--reviewer", "BS An",
            "--reason", "Thiếu nguồn.", "--resume-to", "draft_ready", "--yes",
        ],
    )
    assert res.exit_code != 0
    assert not list(reviews_dir.glob("*-rejected*.yaml"))
    assert (project / "project.yaml").read_bytes() == before_manifest


def test_reject_with_unknown_id_refused(tmp_path: Path, monkeypatch) -> None:
    sent, send_fn, _ = _setup_telegram(monkeypatch, tmp_path)
    project = create_v2_project_fixture(tmp_path / "projects", state=WorkflowState.AWAITING_MEDICAL_REVIEW)
    rev = project / "revisions/001"
    before_manifest = (project / "project.yaml").read_bytes()
    reviews_dir = rev / "reviews/medical"

    # Dashboard app: unknown line_ids, unknown scene_ids, unknown ID in text, unknown ID in card other
    for body in (
        {"action": "reject", "revision": "001", "reviewer": "BS An", "reason": "Sửa lại", "line_ids": ["L99"], "resume": 1, "pin": "918273"},
        {"action": "reject", "revision": "001", "reviewer": "BS An", "reason": "Sửa lại", "scene_ids": ["S99"], "resume": 1, "pin": "918273"},
        {"action": "reject", "revision": "001", "reviewer": "BS An", "reason": "N99: sai số liệu", "resume": 1, "pin": "918273"},
        {"action": "card", "revision": "001", "reviewer": "BS An", "choices": {}, "other": "S99: sai cảnh", "pin": "918273"},
    ):
        try:
            dashboard.decide(tmp_path, project, body, limiter=dashboard.PinLimiter())
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected ValueError for unknown ID in body={body}")
    assert not list(reviews_dir.glob("*-rejected*.yaml"))
    assert (project / "project.yaml").read_bytes() == before_manifest

    # Telegram: unknown ID N99 refused immediately at await_reason
    state = telegram_bot.load_state(tmp_path)
    telegram_bot.handle_update(
        tmp_path,
        state,
        {"update_id": 10, "message": {"message_id": 10, "chat": {"id": 555001}, "text": f"/duyet {project.name}"}},
        req=lambda *a, **k: {"ok": True},
        send_fn=send_fn,
        typing=False,
    )
    buttons = [btn for row in sent[-1]["reply_markup"]["inline_keyboard"] for btn in row]
    reject_cb = next(btn["callback_data"] for btn in buttons if "Sửa kịch bản" in btn["text"])
    telegram_bot.handle_update(
        tmp_path,
        state,
        {"update_id": 11, "callback_query": {"id": "cb2", "data": reject_cb, "message": {"message_id": 11, "chat": {"id": 555001}}}},
        req=lambda *a, **k: {"ok": True},
        send_fn=send_fn,
        typing=False,
    )
    telegram_bot.handle_update(
        tmp_path,
        state,
        {"update_id": 12, "message": {"message_id": 12, "chat": {"id": 555001}, "text": "N99: sai số"}},
        req=lambda *a, **k: {"ok": True},
        send_fn=send_fn,
        typing=False,
    )
    assert state["pending_gate_input"]["step"] == "await_reason"
    assert "N99" in sent[-1]["text"]
    assert not list(reviews_dir.glob("*-rejected*.yaml"))
    assert (project / "project.yaml").read_bytes() == before_manifest

    # Telegram valid ID L01 succeeds and writes rejection after PIN
    telegram_bot.handle_update(
        tmp_path,
        state,
        {"update_id": 13, "message": {"message_id": 13, "chat": {"id": 555001}, "text": "L01: bổ sung số liệu"}},
        req=lambda *a, **k: {"ok": True},
        send_fn=send_fn,
        typing=False,
    )
    assert state["pending_gate_input"]["step"] == "await_pin"
    telegram_bot.handle_update(
        tmp_path,
        state,
        {"update_id": 14, "message": {"message_id": 14, "chat": {"id": 555001}, "text": "918273"}},
        req=lambda *a, **k: {"ok": True},
        send_fn=send_fn,
        delete_fn=lambda *_a, **_k: True,
        typing=False,
    )
    assert read_yaml(project / "project.yaml")["state"] == "needs_medical_revision"
    assert list(reviews_dir.glob("*-rejected*.yaml"))
