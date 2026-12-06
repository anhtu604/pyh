import json
import subprocess
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.telemetry import ACTIVITY_FILE
from healthvideo.workflows import incidents
from tests.helpers import read_hold_yaml, write_hold_yaml


def sample(**changes):
    return replace(
        incidents.Incident("002", "produce", "zod.too_small", incidents.Target(),
                           "hash", "deterministic_data"), **changes
    )


def test_key_ignores_message_and_evidence():
    assert sample().key() == sample(message="error", evidence=("render.log",)).key()


def test_key_changes_with_input_hash():
    assert sample().key() != sample(input_hash="changed").key()


def test_successful_produce_dispatch_is_only_bookkeeping(tmp_path):
    from healthvideo.workflows.runner import _matching_failed_incident

    dispatch = sample(code="dispatch", klass="transient")
    with incidents.claim_incident(tmp_path, "sample", dispatch.key()) as claimed:
        assert claimed
        assert incidents.decide(tmp_path, "sample", dispatch).action == "run"
        incidents.record_attempt(tmp_path, "sample", dispatch, "submitted")
    assert [row["outcome"] for row in incidents.attempts_for(tmp_path, "sample", dispatch.key())] == [
        "submitted",
    ]
    assert _matching_failed_incident(tmp_path, "sample", "002", "produce", "hash") is None
    assert not incidents.open_tickets(tmp_path)
    assert not _activity_decisions(tmp_path)

    failure = sample()
    incidents.record_attempt(tmp_path, "sample", failure, "failed")
    assert incidents.decide(tmp_path, "sample", failure).action == "skip_no_change"
    assert _matching_failed_incident(tmp_path, "sample", "002", "produce", "hash") == failure
    assert _activity_decisions(tmp_path)


def test_normalize_legacy_reason():
    normalize = incidents.normalize_legacy_reason
    assert normalize("Scene S19 shot S19_SH01 frame [211,399): visual gap exceeds 6s") == normalize(
        "Scene S04 shot S04_SH01 frame [215,298): visual gap exceeds 6s"
    )


def classify(error):
    return incidents.classify_exception(error, revision="002", station="produce")


def test_classify_preserves_the_structured_error():
    error = RuntimeError("Chunk CH01 render failed")
    error.__cause__ = incidents.IncidentError(sample())
    assert classify(error) == sample()
    error.__cause__ = incidents.IncidentError(sample(klass="transient"))
    assert classify(error).klass == "transient"


def test_unknown_exception_is_code_defect():
    assert classify(KeyError("S36")).klass == "code_defect"
    assert classify(OSError("unrecognized failure")).klass == "code_defect"


def test_unreported_timeout_is_unclassified():
    failure = classify(subprocess.TimeoutExpired("command", 120))
    assert failure.klass == "code_defect"
    assert failure.code == "unclassified.TimeoutExpired"


@pytest.mark.parametrize('error', [
    ValueError("M6.4 final scene must be nonmedical brand_outro"),
    ValueError("FFmpeg timed out: invalid storyboard data"),
    RuntimeError("FFmpeg timed out"),
    PermissionError("sharing violation"),
    ValueError("sharing violation"),
])
def test_free_text_does_not_classify_exception(error):
    wrapped = RuntimeError("render failed")
    wrapped.__cause__ = error
    failure = classify(wrapped)
    assert failure.klass == "code_defect"
    assert failure.code == f"unclassified.{type(error).__name__}"


def decide(root, incident=None, **kwargs):
    return incidents.decide(root, "topic", incident or sample(), **kwargs)


def fail(root, incident=None):
    incidents.record_attempt(root, "topic", incident or sample(), "failed")


def test_same_key_after_failure_skips(tmp_path):
    fail(tmp_path)
    assert decide(tmp_path).action == "skip_no_change"


@pytest.mark.parametrize("why", ["input_changed", "ticket_fixed", "doctor_decision", "new_evidence"])
def test_release_reasons_grant_one_run(tmp_path, why):
    fail(tmp_path)
    incidents.record_release(tmp_path, "topic", sample().key(), why)
    if why == "ticket_fixed":
        assert decide(tmp_path).action == "run"
        assert incidents.dispatch_decide(tmp_path, "topic", sample()).action == "run"
        assert incidents.dispatch_decide(tmp_path, "topic", sample()).action == "skip_no_change"
    else:
        assert decide(tmp_path).action == "run"
        assert decide(tmp_path).action == "skip_no_change"


def test_answer_grants_exactly_one_run(tmp_path):
    incident = sample(klass="doctor_decision")
    key = incident.key()
    assert decide(tmp_path, incident).action == "ask_doctor"
    incidents.record_release(tmp_path, "topic", key, "doctor_decision")
    assert decide(tmp_path, incident).action == "run"
    fail(tmp_path, incident)
    assert decide(tmp_path, replace(incident, evidence=("new.log",))).action == "skip_no_change"
    assert incident.key() == key


def test_deterministic_never_retry_after(tmp_path):
    assert decide(tmp_path).action == "run"
    fail(tmp_path)
    assert decide(tmp_path).action == "skip_no_change"


def test_transient_backoff(tmp_path, monkeypatch):
    now = datetime(2026, 11, 28, tzinfo=UTC)
    monkeypatch.setattr(incidents, "_now", lambda: now)
    incident = sample(klass="transient")
    for delay in (120, 600, 1800):
        fail(tmp_path, incident)
        result = decide(tmp_path, incident)
        assert result.action == "retry_after"
        assert result.retry_at == now + timedelta(seconds=delay)
        now = result.retry_at
        assert decide(tmp_path, incident).action == "run"
    fail(tmp_path, incident)
    assert decide(tmp_path, incident).action == "ticket"


def test_scope_route(tmp_path):
    def route(file):
        return decide(tmp_path, sample(target=incidents.Target(file=file)), writable=lambda _: False)

    result = route("storyboard/storyboard.yaml")
    assert (result.action, result.owner_role) == ("route_to_owner", "storyboard_director")
    assert route("video/src/test.ts").action == "ticket"
    approval = tmp_path / "projects/topic/revisions/002/reviews/medical-approval.yaml"
    approval.parent.mkdir(parents=True)
    approval.touch()
    assert route("script/script.yaml").action == "ask_doctor"
    assert decide(tmp_path, sample(target=incidents.Target(file="script/script.yaml")),
                  writable=lambda _: True).action == "ask_doctor"


def test_missing_inputs_wait(tmp_path):
    fail(tmp_path)
    incidents.record_release(tmp_path, "topic", sample().key(), "doctor_decision")
    result = decide(tmp_path, missing_inputs=("assets/r5/catalog.yaml",))
    assert result.action == "wait_dependency"
    assert result.missing == ("assets/r5/catalog.yaml",)
    assert decide(tmp_path).action == "run"


@pytest.mark.parametrize(("station", "exists", "owner"), [
    ("shorts_plan", False, "shorts_producer"),
    ("shorts_plan", True, "shorts_producer"),
    ("product_review", False, "shorts_producer"),
    ("product_review", True, "editor"),
    ("revise_product", True, "editor"),
    ("produce", True, "shorts_producer"),
])
def test_shorts_plan_incident_routes_to_owner(tmp_path, station, exists, owner):
    target = "posts/shorts-plan.yaml"
    if exists:
        path = tmp_path / "projects/topic/revisions/002" / target
        path.parent.mkdir(parents=True)
        path.touch()
    failure = sample(station=station, target=incidents.Target(file=target))
    result = decide(tmp_path, failure, writable=lambda _: False)
    assert (result.action, result.owner_role) == ("route_to_owner", owner)


def test_technical_budget_two_then_ticket(tmp_path):
    fail(tmp_path, sample(input_hash="one"))
    fail(tmp_path, sample(input_hash="two"))
    assert decide(tmp_path, sample(input_hash="three")).action == "ticket"


@pytest.mark.parametrize("code", ["pronunciation", "tts_qa", "stuck_issue", "medical_gate", "video_gate"])
def test_doctor_decision_classes_still_ask(tmp_path, code):
    assert decide(tmp_path, sample(code=code, klass="doctor_decision")).action == "ask_doctor"
    assert decide(tmp_path, sample(klass="content_quality")).action == "run"


def test_unclassified_defaults_to_ticket(tmp_path):
    assert decide(tmp_path, sample(klass="code_defect")).action == "ticket"


def test_open_ticket_dedups_by_key(tmp_path):
    first = incidents.open_ticket(tmp_path, "topic", sample(evidence=("one.log",)), cause="cause")
    second = incidents.open_ticket(tmp_path, "topic", sample(evidence=("two.log",)), cause="cause")
    assert first == second
    assert read_yaml(first)["evidence"] == ["one.log", "two.log"]
    assert len(incidents.open_tickets(tmp_path)) == 1


def test_close_ticket_releases_once(tmp_path):
    incident = sample(klass="code_defect", target=incidents.Target(file="src/file.py"))
    path = incidents.open_ticket(tmp_path, "topic", incident, cause="cause")
    incidents.close_ticket(tmp_path, path.stem, commit="abc1234")
    assert (read_yaml(path)["status"], read_yaml(path)["fixed_by"]) == ("fixed", "abc1234")
    assert decide(tmp_path, incident).action == "run"
    incidents.close_ticket(tmp_path, path.stem, commit="abc1234")
    fail(tmp_path, incident)
    assert decide(tmp_path, incident).action != "run"
    assert incidents.open_ticket(tmp_path, "topic", incident, cause="recurrence") == path
    with pytest.raises(ValueError, match="đã cấp"):
        incidents.close_ticket(tmp_path, path.stem, commit="abc1234")


def test_close_ticket_with_env_releases_produce_once(tmp_path, monkeypatch):
    from healthvideo.domain.project_v2 import WorkflowState
    from healthvideo.workflows import app_update, decision, production_retry
    from tests.helpers import create_v2_project_fixture

    monkeypatch.setattr(app_update, "startup_version", lambda: {"hash": "abc1234"})
    project = create_v2_project_fixture(tmp_path / "projects")
    state = WorkflowState.PRODUCTION_IN_PROGRESS
    manifest = project / "project.yaml"
    write_yaml_atomic(manifest, {**read_yaml(manifest), "state": state.value})
    incident = sample(revision="001", klass="code_defect")
    production_retry.record_failure(tmp_path, project, state, incidents.IncidentError(incident))
    ticket, = incidents.open_tickets(tmp_path)
    assert ticket["status"] == "open"
    assert decision.next_action(tmp_path, project.name).kind == "await_dev"
    with pytest.raises(ValueError, match="Cần commit mới"):
        incidents.close_ticket(tmp_path, ticket["id"], commit=ticket["code_version"])

    incidents.close_ticket(tmp_path, ticket["id"], env=True)
    fixed = incidents.read_ticket(tmp_path, ticket["id"])
    assert fixed["status"] == "fixed"
    assert fixed["fixed_by"] == f"env:{fixed['fixed_at']}"
    incidents.close_ticket(tmp_path, ticket["id"], env=True)
    assert incidents.read_ticket(tmp_path, ticket["id"]) == fixed

    path = tmp_path / "topics" / "logs" / project.name / "holds.yaml"
    assert path.is_file()
    journal = read_hold_yaml(path.with_name("incidents.yaml"))
    release, = [item for row in journal["incidents"] for item in row["releases"]]
    assert release["why"] == "ticket_fixed" and release["commit"] == fixed["fixed_by"]
    action = decision.next_action(tmp_path, project.name)
    assert action.kind == "run" and action.step == "produce" and action.retry


@pytest.mark.parametrize("options", [{}, {"env": True, "commit": "abc1234"}, {"env": True, "assets": True}])
def test_close_ticket_requires_one_option(tmp_path, options):
    path = incidents.open_ticket(tmp_path, "topic", sample(), cause="cause")
    with pytest.raises(ValueError, match="Chọn đúng một"):
        incidents.close_ticket(tmp_path, path.stem, **options)
    assert read_yaml(path)["status"] == "open"


def test_close_asset_ticket_rejects_env(tmp_path):
    incident = sample(code="needs_asset.visual_exhausted")
    path = incidents.open_ticket(tmp_path, "topic", incident, cause="cause")
    write_yaml_atomic(path, {**read_yaml(path), "files": ["assets/scene.png"]})
    with pytest.raises(ValueError, match="Dùng --assets"):
        incidents.close_ticket(tmp_path, path.stem, env=True)


def test_legacy_records_load(tmp_path):
    from healthvideo.workflows.playbook import normalize_auto_counts

    path = tmp_path / "topics/dev-tickets/20261128T112404-topic.yaml"
    write_yaml_atomic(path, {"slug": "topic", "revision": "002", "cause": "CH01", "status": "open"})
    legacy = incidents.open_tickets(tmp_path)[0]
    assert legacy["id"] == path.stem
    assert legacy["code"].startswith("legacy:")
    equivalent = sample(code=legacy["code"], station="repair", input_hash="", klass="code_defect")
    assert incidents.open_ticket(tmp_path, "topic", equivalent, cause="same fault") == path
    for counts in (2, {"presentation": {"by_fault": {"old fault": 2}}}, {"old fault": 2}, "2"):
        leader = tmp_path / "topics/logs/topic/leader-repair.yaml"
        write_hold_yaml(leader, {"playbook_auto_counts": counts})
        assert normalize_auto_counts(read_hold_yaml(leader)["playbook_auto_counts"])


def test_incident_claim_is_exclusive(tmp_path):
    key = sample().key()
    with (incidents.claim_incident(tmp_path, "topic", key) as first,
          incidents.claim_incident(tmp_path, "topic", key) as second):
        assert first and not second
    with incidents.claim_incident(tmp_path, "topic", key) as later:
        assert later


def _activity_decisions(root):
    path = root / ACTIVITY_FILE
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_decide_dedups_repeated_idle_activity_events(tmp_path):
    # 1. ask_doctor dedups until a release occurs
    doctor_incident = sample(code="stuck_issue", klass="doctor_decision")
    for _ in range(3):
        assert decide(tmp_path, doctor_incident).action == "ask_doctor"
    events = _activity_decisions(tmp_path)
    assert [e["action"] for e in events] == ["ask_doctor"]

    # Release logs a fresh run decision
    incidents.record_release(tmp_path, "topic", doctor_incident.key(), "doctor_decision")
    assert decide(tmp_path, doctor_incident).action == "run"
    assert [e["action"] for e in _activity_decisions(tmp_path)] == ["ask_doctor", "run"]

    # 2. skip_no_change dedups until a new attempt occurs
    fail(tmp_path, doctor_incident)
    for _ in range(3):
        assert decide(tmp_path, doctor_incident).action == "skip_no_change"
    assert [e["action"] for e in _activity_decisions(tmp_path)] == [
        "ask_doctor", "run", "skip_no_change",
    ]
    fail(tmp_path, doctor_incident)
    assert decide(tmp_path, doctor_incident).action == "skip_no_change"
    assert decide(tmp_path, doctor_incident).action == "skip_no_change"
    assert [e["action"] for e in _activity_decisions(tmp_path)] == [
        "ask_doctor", "run", "skip_no_change", "skip_no_change",
    ]

    # 3. ticket dedups across repeated polls
    ticket_incident = sample(code="bug", klass="code_defect")
    for _ in range(3):
        assert decide(tmp_path, ticket_incident).action == "ticket"
    ticket_events = [e for e in _activity_decisions(tmp_path) if e["incident_key"] == ticket_incident.key()]
    assert [e["action"] for e in ticket_events] == ["ticket"]

    # 4. wait_dependency dedups until a release occurs
    dep_incident = sample(code="dep_missing", klass="deterministic_data")
    for _ in range(3):
        assert decide(tmp_path, dep_incident, missing_inputs=("assets/r5/catalog.yaml",)).action == "wait_dependency"
    dep_events = [e for e in _activity_decisions(tmp_path) if e["incident_key"] == dep_incident.key()]
    assert [e["action"] for e in dep_events] == ["wait_dependency"]

    incidents.record_release(tmp_path, "topic", dep_incident.key(), "new_evidence")
    assert decide(tmp_path, dep_incident, missing_inputs=("assets/r5/catalog.yaml",)).action == "wait_dependency"
    assert decide(tmp_path, dep_incident, missing_inputs=("assets/r5/catalog.yaml",)).action == "wait_dependency"
    dep_events = [e for e in _activity_decisions(tmp_path) if e["incident_key"] == dep_incident.key()]
    assert [e["action"] for e in dep_events] == ["wait_dependency", "wait_dependency"]


def test_open_ticket_records_code_version_and_updates_on_reopen(tmp_path, monkeypatch):
    from healthvideo.workflows import app_update

    monkeypatch.setattr(app_update, "startup_version", lambda: {"hash": "aaaaaaa", "date": "2026-12-01T10:00:00+00:00"})
    incident = sample(klass="code_defect", target=incidents.Target(file="src/file.py"))
    path = incidents.open_ticket(tmp_path, "topic", incident, cause="bug 1")
    assert read_yaml(path)["code_version"] == "aaaaaaa"

    # Dedup on open ticket keeps original code_version.
    monkeypatch.setattr(app_update, "startup_version", lambda: {"hash": "bbbbbbb", "date": "2026-12-01T11:00:00+00:00"})
    incidents.open_ticket(tmp_path, "topic", incident, cause="bug 1 again")
    assert read_yaml(path)["code_version"] == "aaaaaaa"

    # Reopening a fixed ticket updates code_version to the running commit.
    incidents.close_ticket(tmp_path, path.stem, commit="bbbbbbb")
    incidents.open_ticket(tmp_path, "topic", incident, cause="recurrence")
    assert read_yaml(path)["status"] == "open"
    assert read_yaml(path)["code_version"] == "bbbbbbb"


def test_open_ticket_handles_missing_startup_hash(tmp_path, monkeypatch):
    from healthvideo.workflows import app_update

    monkeypatch.setattr(app_update, "startup_version", lambda: {"hash": None, "date": None})
    incident = sample(klass="code_defect", target=incidents.Target(file="src/file.py"))
    path = incidents.open_ticket(tmp_path, "topic", incident, cause="no hash")
    assert read_yaml(path)["code_version"] is None


@pytest.mark.parametrize("options", [{"commit": "abc1234"}, {"env": True}])
def test_mark_ticket_obsolete_and_reject_close_ticket(tmp_path, options):
    incident = sample(klass="code_defect", target=incidents.Target(file="src/file.py"))
    path = incidents.open_ticket(tmp_path, "topic", incident, cause="stale")
    updated = incidents.mark_ticket_obsolete(tmp_path, path.stem, reason="obsolete budget")
    assert updated["status"] == "obsolete"
    assert updated.get("obsolete_at")
    assert not incidents.open_tickets(tmp_path)
    with pytest.raises(ValueError, match="obsolete"):
        incidents.close_ticket(tmp_path, path.stem, **options)


def test_classify_exception_review_budget_is_doctor_decision(tmp_path):
    from healthvideo.workflows.review_budget import ReviewBudgetExhausted

    err = ReviewBudgetExhausted(
        tmp_path,
        {"stage": "visual", "used": 3, "limit": 3, "repeated_issues": [], "events": []},
    )
    inc = incidents.classify_exception(err, revision="001", station="visual_review")
    assert inc.klass == "content_quality"


def test_old_failed_attempts_before_ticket_release_not_counted_toward_budget(tmp_path, monkeypatch):
    clock = [datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)]

    def tick() -> datetime:
        clock[0] += timedelta(seconds=1)
        return clock[0]

    monkeypatch.setattr(incidents, "_now", tick)

    fail(tmp_path, sample(input_hash="H1"))
    fail(tmp_path, sample(input_hash="H2"))
    assert incidents.preview_decision(tmp_path, "topic", sample(input_hash="H3"), now=tick()).action == "ticket"

    incidents.record_release(tmp_path, "topic", sample(input_hash="H1").key(), "ticket_fixed")
    assert incidents.dispatch_decide(tmp_path, "topic", sample(input_hash="H3"), now=tick()).action == "run"

    fail(tmp_path, sample(input_hash="H3"))
    assert incidents.preview_decision(tmp_path, "topic", sample(input_hash="H4"), now=tick()).action == "run"
    assert incidents.preview_decision(tmp_path, "topic", sample(input_hash="H3"), now=tick()).action == "skip_no_change"

    fail(tmp_path, sample(input_hash="H4"))
    assert incidents.preview_decision(tmp_path, "topic", sample(input_hash="H5"), now=tick()).action == "ticket"


def test_open_ticket_updates_generic_cause_and_klass_on_existing_open_ticket(tmp_path):
    generic = "Đã hết ngân sách xử lý kỹ thuật cho đích này."
    inc_det = sample(klass="deterministic_data", target=incidents.Target(file="posts/shorts-plan.yaml"))
    path = incidents.open_ticket(tmp_path, "topic", inc_det, cause=generic)
    initial = read_yaml(path)
    assert initial["status"] == "open"
    assert initial["cause"] == generic
    assert initial["klass"] == "deterministic_data"

    inc_code = replace(inc_det, klass="code_defect")
    specific = "ValueError: shorts-plan.yaml thiếu safe_zone_checked ở CL01."
    path2 = incidents.open_ticket(tmp_path, "topic", inc_code, cause=specific)
    assert path2 == path
    updated = read_yaml(path)
    assert updated["status"] == "open"
    assert updated["cause"] == specific
    assert updated["klass"] == "code_defect"

    # A subsequent generic or less specific call must not overwrite the specific cause.
    incidents.open_ticket(tmp_path, "topic", inc_det, cause="Other generic details")
    kept = read_yaml(path)
    assert kept["cause"] == specific
    assert kept["klass"] == "code_defect"

