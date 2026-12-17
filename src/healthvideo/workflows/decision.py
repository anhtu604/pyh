"""Project dispatch policy. Observers read decisions, workers prepare and execute them."""

from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml

from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.storage.files import canonical_json_hash, write_yaml_atomic
from healthvideo.storage.project_layout import resolve_project_layout
from healthvideo.workflows import holds, incidents, production_retry

Kind = Literal["run", "wait", "wait_model", "ask_doctor", "await_dev", "await_gate", "done", "paused"]
Owner = Literal["fixer", "doctor", "dev", "factory"]
COMPLETED_STATES = frozenset({WorkflowState.PACKAGED, WorkflowState.PUBLISHED_MANUAL, WorkflowState.TOPIC_REJECTED})


@dataclass(frozen=True)
class Action:
    kind: Kind
    owner: Owner
    reason: str
    step: str | None = None
    role: str | None = None
    until: datetime | None = None
    question_id: str | None = None
    ticket_id: str | None = None
    gate: str | None = None
    incident: incidents.Incident | None = None
    retry: bool = False
    forced: bool = False
    conference_id: str | None = None
    superseded_asset_guidance: bool = False

    def __post_init__(self) -> None:
        requirements = {
            "wait_model": ("factory", self.until),
            "ask_doctor": ("doctor", self.question_id or self.ticket_id),
            "await_dev": ("dev", self.ticket_id),
            "await_gate": ("doctor", self.gate),
        }
        exits = (self.until, self.question_id, self.ticket_id, self.gate)
        if self.kind in requirements:
            owner, target = requirements[self.kind]
            if self.owner != owner or not target or sum(bool(item) for item in exits) != 1:
                raise ValueError("Waiting action requires exactly one concrete exit and its owner")
            if self.until is not None and self.until.tzinfo is None:
                raise ValueError("Waiting deadline must include timezone")
        elif any(exits):
            raise ValueError("Only waiting actions carry exits")
        if self.kind == "run" and (not self.step or not self.role):
            raise ValueError("Run action requires a step and role")

    @property
    def scenes(self) -> tuple[str, ...]:
        return tuple(sorted(incidents.r5_presentation_scope(self.incident))) if self.incident else ()

    @property
    def shots(self) -> tuple[str, ...]:
        scope = incidents.r5_presentation_scope(self.incident) if self.incident else {}
        return tuple(sorted({shot for shots in scope.values() for shot in shots}))


def _no_exit(revision: str, step: str, reason: str, *, key: str = "") -> Action:
    failure = incidents.Incident(
        revision, step, "decision.no_exit", incidents.Target(), key or canonical_json_hash(reason),
        "code_defect", reason,
    )
    return Action("run", "factory", reason, "open_ticket", "factory", incident=failure)


def _completion_action(state: WorkflowState | None) -> Action | None:
    if state == WorkflowState.VIDEO_APPROVED:
        return Action("wait", "factory", "Đang đóng gói sau duyệt video.", step="package")
    if state in COMPLETED_STATES:
        return Action("done", "factory", "Project complete.")
    return None


def _timestamp(raw) -> datetime | None:
    if raw is None:
        return None
    value = datetime.fromisoformat(raw)
    if value.tzinfo is None:
        raise ValueError("Missing timezone on hold deadline")
    return value


_SCRIPT_ROUTE = frozenset({
    "research", "draft", "script_review", "07", "storyboard_design", "voice_prep", "submit_medical",
})
_VIDEO_ROUTE = frozenset({
    "produce", "shorts_plan", "posts", "visual_review", "product_review", "revise_product", "12", "submit_video",
})
_PRODUCT_REPAIR_STATES = frozenset({
    WorkflowState.MEDICALLY_APPROVED, WorkflowState.PRODUCTION_IN_PROGRESS,
})
_POST_MEDICAL_STATES = _PRODUCT_REPAIR_STATES | {
    WorkflowState.NEEDS_PRODUCTION_REVISION, WorkflowState.AWAITING_VIDEO_REVIEW,
}


def _owned_data_action(root: Path, slug: str, layout, failure: incidents.Incident,
                       *, assigned: bool = False) -> Action | None:
    from healthvideo.workflows import repair_service
    from healthvideo.workflows.gate_review import (
        MEDICAL_APPROVAL_ARTIFACT,
        presentation_warning_only,
    )

    if (failure.klass != "deterministic_data" or failure.revision != layout.manifest.active_revision
            or presentation_warning_only(failure)):
        return None
    owner = incidents.deterministic_owner(failure)
    if owner is None:
        owner = incidents.recorded_owner(root, slug, failure.key())
        if owner is None:
            return None
        failure = replace(failure, details={**(failure.details or {}), "owner_role": owner})
    if (incidents.r5_presentation_scope(failure)
            and layout.manifest.state in _PRODUCT_REPAIR_STATES
            and (layout.artifact_root / MEDICAL_APPROVAL_ARTIFACT).is_file()
            and (assigned or not repair_service._local_r5_budget_exhausted(root, slug, failure))):
        return Action("run", "factory", "Sửa trình bày R5 tại các shot/cảnh được chỉ định.",
                      "revise_product", owner, forced=True, incident=failure)
    return Action("run", "factory", f"{failure.code}: cần định tuyến cho {owner}.",
                  "resolve_owned_data", "factory", incident=failure)


def _legacy_r5_failure(path: Path, layout) -> incidents.Incident | None:
    """Recover an old post-gate R5 stop preserved only in the incident journal."""
    from healthvideo.workflows.gate_review import MEDICAL_APPROVAL_ARTIFACT

    candidates = []
    for row in (holds.read(path, "journal") or {}).get("incidents", ()):
        failure = row.get("incident") or {}
        attempts = row.get("attempts") or ()
        if (failure.get("revision") == layout.manifest.active_revision
                and failure.get("station") == "storyboard_design" and failure.get("code") == "r5.presentation"
                and attempts and attempts[-1]["outcome"] == "failed"
                and not any(attempt["outcome"] == "dispatched" for attempt in attempts)):
            candidates.append((attempts[-1]["at"], failure))
    if not candidates:
        return None
    stamp, raw = max(candidates, key=lambda row: row[0])
    reviewed = read_or_empty(layout.artifact_root / MEDICAL_APPROVAL_ARTIFACT).get("reviewed_at")
    reviewed_at = reviewed if isinstance(reviewed, datetime) else _timestamp(reviewed)
    failed_at = _timestamp(stamp)
    failure = incidents.incident_from_data(raw)
    if (reviewed_at and failed_at and failed_at >= reviewed_at and incidents.r5_presentation_scope(failure)
            and not incidents.submitted_after(layout.project_dir.parent.parent, layout.project_dir.name,
                                              failure.revision, "produce", failed_at)
            and failure.input_hash == production_retry._target_hash(layout.project_dir, failure)):
        return failure
    return None


def _route_ticket_reason(project: Path, manifest: ProjectManifestV2, ticket: dict,
                         changed_at: datetime | None = None) -> str | None:
    """A station from a previous route cannot block the next doctor gate."""
    state = manifest.state
    side = manifest.side_state
    station = ticket["station"]
    if state in {WorkflowState.TOPIC_SELECTED, WorkflowState.RESEARCH_IN_PROGRESS,
                 WorkflowState.EVIDENCE_READY, WorkflowState.DRAFT_READY, WorkflowState.NEEDS_MEDICAL_REVISION,
                 WorkflowState.AWAITING_MEDICAL_REVIEW}:
        off_route = (_VIDEO_ROUTE - {"shorts_plan"}) | {"revise_production", "package"}
        if state != WorkflowState.NEEDS_MEDICAL_REVISION:
            off_route |= {"revise_medical"}
    elif state in {WorkflowState.MEDICALLY_APPROVED, WorkflowState.PRODUCTION_IN_PROGRESS,
                   WorkflowState.NEEDS_PRODUCTION_REVISION, WorkflowState.AWAITING_VIDEO_REVIEW}:
        off_route = _SCRIPT_ROUTE | {"revise_medical", "package"}
        if state != WorkflowState.NEEDS_PRODUCTION_REVISION:
            off_route |= {"revise_production"}
    else:
        return None
    if station not in off_route:
        return None
    try:
        opened_at = _timestamp(ticket.get("opened_at"))
    except ValueError:
        return None  # Legacy timestamps without a timezone cannot order a transition.
    if changed_at is None:
        changed_at = (side.entered_at if state in {
            WorkflowState.NEEDS_MEDICAL_REVISION, WorkflowState.NEEDS_PRODUCTION_REVISION,
        } and side else datetime.fromtimestamp((project / "project.yaml").stat().st_mtime, UTC))
    if opened_at is not None and opened_at < changed_at:
        return f"Trạm {station} thuộc luồng cũ trước khi dự án chuyển sang {state.value}."
    return None


def retire_route_tickets(root: Path, project: Path, manifest: ProjectManifestV2,
                         *, changed_at: datetime | None = None) -> None:
    for ticket in incidents.open_tickets(root):
        if (ticket.get("slug") == project.name
                and ticket.get("revision") in {"", None, manifest.active_revision}
                and (reason := _route_ticket_reason(project, manifest, ticket, changed_at))):
            incidents.mark_ticket_obsolete(root, ticket["id"], reason=reason)


def _brief(root: Path, slug: str) -> str:
    import json

    from healthvideo.storage.queue import load_queue

    for entry in load_queue(root):
        if entry.slug == slug:
            return json.dumps({"title": entry.title, "question": entry.question,
                               "doctor_note": entry.doctor_note}, sort_keys=True)
    return ""


def _ticket_input_changed(root: Path, project: Path, ticket: dict, brief: str) -> list[str]:
    from healthvideo.workflows import runner

    station = ticket["station"]
    prior = str(ticket.get("input_hash") or "")
    if len(prior) != 64 or incidents.ticket_asset_paths(ticket):
        return []
    if station in {"submit_medical", "submit_video"}:
        # Only compare runner fingerprints. A repair worker may use its own key.
        if not incidents.attempts_for(root, project.name, ticket["incident_key"]):
            return []
        current = runner.agent_fingerprint(root, project, station, "")
    elif station in runner.AGENT_STEPS:
        record = production_retry.agent_records(root, project.name).get(station) or {}
        failure = record.get("incident") or {}
        if failure.get("input_hash") != prior or failure.get("revision") != ticket.get("revision"):
            return []
        if incidents.incident_from_data(failure).key() != ticket["incident_key"]:
            return []
        current = runner.agent_fingerprint(root, project, station, brief)
        if runner._agent_retry_status(root, project, station, brief, current)["kind"] is not None:
            return []
        prior = production_retry._effective_fingerprint(record)
    else:
        return []
    return [f"{station}: input_hash {prior[:12]} -> {current[:12]}"] if current != prior else []


def next_action(root: Path, slug: str, *, now: datetime | None = None,
                state: WorkflowState | None = None, brief: str | None = None, model_now: datetime | None = None,
                invalid_shorts: Callable[[], bool] | None = None,
                visual_review_pending: Callable[[], bool] | None = None) -> Action:
    """Read a project snapshot without migrating data, consuming releases or invoking agents."""
    from healthvideo.workflows import (
        change_request,
        conference_run,
        doctor_questions,
        factory,
        guidance,
        repair_service,
        runner,
    )

    path = holds.path_for(root, slug)
    project = root / "projects" / slug
    revision = ""
    step = "create"
    injected_state = state is not None
    now = now or production_retry._now()
    try:
        if runner.is_project_paused(root, slug):
            return Action("paused", "doctor", "Doctor paused automation.")
        if (action := _completion_action(state)) is not None:
            return action
        layout = None
        if (project / "project.yaml").is_file():
            try:
                layout = runner.resolve_project_layout(project)
            except FileNotFoundError:
                # An existing question, ticket or model deadline is still an exit
                # when the active revision directory is unavailable.
                manifest = ProjectManifestV2.model_validate(read_or_empty(project / "project.yaml"))
                state = state or manifest.state
                revision = manifest.active_revision
            except (OSError, ValueError, TypeError, yaml.YAMLError):
                if state is None:
                    raise
        if layout:
            state = state or layout.manifest.state
            revision = layout.manifest.active_revision
        elif state is not None and not revision:
            revision = runner._active_revision_id(project)
        if (action := _completion_action(state)) is not None:
            return action
        step = runner.next_step(state) or "repair"
        brief = _brief(root, slug) if brief is None else brief
        gate = None
        if state in factory.GATES:
            if layout and state == layout.manifest.state:
                gate = factory.gate_for_project(project, layout.manifest, recover=False)
            elif injected_state:
                # A state provider can report a transition before it is projected.
                gate = factory.GATES[state]
        from healthvideo.workflows import external_revision, visual_review

        is_external_rev = bool(layout and external_revision.is_external(layout.artifact_root))
        if visual_review_pending is None:
            visual_review_pending = lambda: bool(layout and not is_external_rev and runner.review_pending(project))
        else:
            raw_visual_pending = visual_review_pending
            visual_review_pending = lambda: (not is_external_rev and bool(raw_visual_pending()))
        answer = None
        if (layout and state == layout.manifest.state == WorkflowState.DRAFT_READY and not is_external_rev
                and not (layout.artifact_root / "reviews/medical-approval.yaml").is_file()):
            answer = doctor_questions.pending_script_answer(root, project, revision)
        owned_ticket_failure = None
        for ticket in incidents.open_tickets(root):
            if ticket.get("slug") != slug or ticket.get("revision") not in {"", None, revision}:
                continue
            if layout and state == layout.manifest.state and _route_ticket_reason(project, layout.manifest, ticket):
                continue
            if answer and answer.obsolete_ticket(ticket):
                continue
            if (ticket["code"] == "conference.unresolved"
                    and ticket.get("input_hash") in (holds.read(path, "conferences") or {})):
                # Older tickets used the conference ID alone and did not require a completed doctor assignment.
                continue
            if (repair_service._is_review_budget_ticket(ticket)
                    or repair_service._is_presentation_budget_ticket(ticket)
                    or ticket.get("klass") == "doctor_decision"
                    or repair_service.ticket_reclassified_to_delegate(root, slug, ticket) is not None
                    or repair_service.is_visual_exhausted_no_exit_ticket(ticket)
                    or (layout and _ticket_input_changed(root, project, ticket, brief))
                    or runner._ticket_released_by_config_change(
                        root, slug, ticket, project_dir=project, brief_context=brief,
                    )
                    or repair_service.ticket_superseded_evidence(
                        root, slug, ticket, project_dir=project, brief_context=brief,
                    ) is not None):
                continue
            if gate and ticket["code"] != "decision.no_exit":
                continue
            if (layout and not is_external_rev and not gate and state in _POST_MEDICAL_STATES
                    and (fault := incidents.incident_by_key(root, slug, ticket["incident_key"]))
                    and _owned_data_action(root, slug, layout, fault)):
                owned_ticket_failure = owned_ticket_failure or fault
                continue
            return Action("await_dev", "dev", ticket.get("cause") or ticket["code"],
                          step=ticket["station"], ticket_id=ticket["id"])

        question = doctor_questions.open_question(root, slug)
        guidance_path = path.with_name("leader-guidance.yaml")
        if step == "produce" and layout:
            saved_guide = guidance.read(guidance_path, project, revision, verify_input=False) or {}
            if (saved_guide.get("step") == "revise_product"
                    and (question is None or repair_service.asset_handoff_question(saved_guide, question))
                    and repair_service.superseded_asset_guidance(root, slug, saved_guide)):
                target_step = "visual_review" if visual_review_pending() else "produce"
                return _run_step(root, target_step, "Phiếu đã cung cấp hình thay thế.",
                                 forced=True, superseded_asset_guidance=True)

        if question is not None:
            options = question.get("options")
            if (question.get("id") and isinstance(options, list)
                    and len({item["id"] for item in options if isinstance(item, dict)
                             and isinstance(item.get("id"), str) and item["id"].strip()
                             and item.get("label")}) >= 2):
                fingerprint = str(question.get("fingerprint") or "")
                owned_exit = (incidents.incident_by_key(root, slug, question.get("incident_key", ""))
                              if (question.get("revision") == revision and fingerprint.startswith(
                                  (f"{incidents.AGENT_LOOP_CODE}:", "asset-handoff:")
                              )) else None)
                return Action("ask_doctor", "doctor", "Awaiting the doctor's choice.",
                              step=question.get("station") or step, question_id=question["id"],
                              conference_id=(question.get("fingerprint")
                                             if question.get("kind") == "case_conference" else None),
                              incident=owned_exit)
            return _no_exit(revision, step, "Câu hỏi cũ thiếu hai phương án có thể chọn.",
                            key=str(question.get("id") or ""))

        if layout and not gate and (stop := repair_service.doctor_ticket_stop(root, slug, revision)):
            ticket, failure = stop
            reason = (ticket["cause"] if ticket["code"] == "owned_data.needs_decision"
                      else failure.message or ticket["cause"])
            return Action("ask_doctor", "doctor", reason,
                          ticket_id=ticket["id"], incident=failure)

        guide = (guidance.read(guidance_path, project, revision) or {}) if layout else {}
        raw_until = holds.read(path, "model_until")
        until = _timestamp(raw_until) if raw_until else None
        try:
            resume = runner.model_resume_step(root, project, brief)
        except ValueError as error:
            try:
                saved_step = (holds.read(path, "model_resume") or {}).get("step")
            except (ValueError, TypeError, AttributeError, yaml.YAMLError):
                saved_step = None
            station = saved_step if isinstance(saved_step, str) and saved_step in runner.AGENT_STEPS else step
            return _no_exit(revision, station, production_retry._sanitize_reason(error))
        block = holds.block(root, slug)
        if block and layout and repair_service.block_superseded_evidence(layout, block) is not None:
            block = None
        lane_station = None
        blocked_incident = (block or {}).get("incident") or {}
        if (layout and state == WorkflowState.DRAFT_READY
                and blocked_incident.get("station") in {"storyboard_design", "voice_prep"}
                and blocked_incident.get("code") in {"missing_inputs", "agent.validation.preflight"}):
            from healthvideo.workflows import script_review

            try:
                script_review.require_passed_review(project, recover=False)
            except ValueError:
                lane_station = blocked_incident["station"]
                block = None
        repair = holds.read_repair(path) if layout else {}
        blocked_station = ((block or {}).get("incident") or {}).get("station")
        delegated = (repair.get("delegation") or {}).get("step") if repair.get("phase") == "retry_requested" else None
        if not gate and state is not None:
            guided_station = guide.get("step")
            if not isinstance(guided_station, str) or not runner.guidance_step_allowed(state, guided_station):
                guided_station = None
            for station in dict.fromkeys((resume, guided_station, delegated, blocked_station, step)):
                if answer and answer.visual and answer.step != "draft" and station == "draft":
                    continue
                if station in runner.AGENT_STEPS:
                    loop = agent_loop_action(root, slug, revision, station)
                    if loop:
                        return loop
        if until and (model_now or now) < until:
            pending = resume
            if (pending is None and step == "produce" and layout
                    and not (layout.artifact_root / "posts/posts.yaml").is_file()):
                pending = "posts"
            return Action("wait_model", "factory", "Awaiting model availability.",
                          step=pending or step, until=until)
        if raw_until is not None and until is None:
            return _no_exit(revision, resume or step, "Model hold has no deadline.")

        if answer:
            reason = ("Chấm lại Trạm 07 sau khi Đạo diễn phân cảnh đã sửa."
                      if answer.step == "script_review" else "Xử lý issue theo câu trả lời của bác sĩ ở Trạm 07.")
            return _run_step(root, answer.step, reason, forced=True, incident=answer.incident)

        if state is None:
            if block and block.get("incident"):
                return _no_exit(revision, step, block["reason"])
            return Action("run", "factory", "Create the queued project.", "create", "factory")

        if state in factory.GATES and resume is None:
            if gate:
                return Action("await_gate", "doctor", "Current artifacts await review.",
                              step=f"submit_{gate}", gate=gate)
            from healthvideo.workflows import external_revision, script_review

            if (state == WorkflowState.AWAITING_MEDICAL_REVIEW
                    and layout and external_revision.is_external(layout.artifact_root)
                    and script_review.external_review_needed(project)):
                return _run_step(root, "script_review", "Review the imported script.", forced=True)

        prod = production_retry.production_incident(root, slug, project_dir=project)
        if (prod and prod.revision == revision
                and prod.code in {"needs_asset.visual_exhausted", "needs_new_visual.exhausted"}
                and layout and (layout.artifact_root / visual_review.CANDIDATES).is_file()
                and not visual_review.has_exhausted_assets(layout.artifact_root)):
            prod = None
        if (step == "produce" and prod and prod.revision == revision
                and incidents.production_ticket_retry_pending(root, slug, prod.key())):
            if (prod.code in {"needs_asset.visual_exhausted", "needs_new_visual.exhausted"}
                    and visual_review_pending()):
                return _run_step(root, "visual_review", "A fixed ticket grants visual review.",
                                 forced=True, incident=prod)
            return _run_step(root, "produce", "A fixed ticket grants one retry.", retry=True, forced=True, incident=prod)

        auto_guide = (not gate and (guide.get("source") == "auto-resolution" or guide.get("auto_resolution") is True)
                      and runner.guidance_step_allowed(state, guide.get("step")))
        reconciled = (holds.read(path, 'rule_reconciliation') or {}).get(f'{revision}/illustration_source', {})
        source_retry = (
            layout and not is_external_rev and step == "produce" and not (block or prod or resume or guide)
            and reconciled.get('assets')
            and reconciled['assets'] == visual_review.pending_source_retries(root, layout.artifact_root)
        )
        if layout and state == layout.manifest.state and resume is None and not auto_guide:
            failure = (repair_service._blocked_incident(root, slug, layout, block["reason"])
                       if block else prod)
            allow_new = not (repair.get("revision") == revision and repair.get("phase") == "retry_requested")
            if failure is not None and not incidents.review_stage(failure):
                allow_new &= incidents.routing_code(failure).startswith("needs_new_visual.")
            if allow_new and change_request.pending(project):
                allow_new = False
            if source_retry:
                allow_new = False
            conference = conference_run.pending(
                root, layout, _company(), has_hold=bool(block or prod), allow_new=allow_new,
            )
            if conference:
                if conference.step == "conference_question_error":
                    return Action("run", "factory", "Chuyển hội chẩn cũ sang luồng tự xử lý.",
                                  "resolve_conference", "factory",
                                  conference_id=conference.request.conference_id)
                if conference.step == "conference_unresolved":
                    assignment = conference.saved.get("decision") or {}
                    direction = (conference.saved.get("dev_direction")
                                 or f"{assignment.get('owner_role')}: {assignment.get('action')}")
                    failure = incidents.Incident(
                        revision, conference.step, "conference.unresolved", incidents.Target(),
                        canonical_json_hash([conference.request.conference_id, conference.saved.get("doctor_assignment") or conference.saved["ticket_id"]]),
                        "deterministic_data",
                        f"Issue {conference.request.issue.issue_id} vẫn mở. "
                        f"Đã xử lý theo hướng bác sĩ: {direction} "
                        f"(đích sửa: {', '.join(assignment.get('targets', ()))})",
                    )
                    ticket_path = incidents._ticket_directory(root) / f"{slug}-{failure.key()[:12]}.yaml"
                    if not ticket_path.is_file():
                        return Action("run", "factory", failure.message, "open_ticket", "factory", incident=failure)
                    # Once the developer closes the handoff, resume the ordinary review route.
                else:
                    return Action("run", "factory", "Xử lý issue qua hội chẩn.",
                                  conference.step, conference.role, forced=True,
                                  conference_id=conference.request.conference_id,
                                  incident=conference_run.dev_incident(root, conference))

        if layout and block and repair_service.waiting_idle_for_topic(root, slug, state):
            failure = repair_service._blocked_incident(root, slug, layout, block["reason"])
            return _repair_action(root, slug, layout, failure, now)

        guided = guide.get("step")
        if (guide.get("revision") != revision or not isinstance(guided, str)
                or not runner.guidance_step_allowed(state, guided)):
            guided = None

        if invalid_shorts is None:
            invalid_shorts = lambda: bool(layout and _invalid_shorts(project, layout.artifact_root))
        agent = next(((station, status) for station in production_retry.agent_records(root, slug)
                      if (status := runner._agent_retry_status(
                          root, project, station, brief,
                          runner.agent_fingerprint(root, project, station, brief), now=now,
                      ))["kind"] is not None), None)
        if agent and agent[0] == lane_station:
            agent = None
        if layout and not is_external_rev and not gate and state in _POST_MEDICAL_STATES:
            failure = (repair_service._blocked_incident(root, slug, layout, block["reason"])
                       if block else None)
            assignment = runner.product_review.r5_guidance_incident(project, guide)
            legacy = _legacy_r5_failure(path, layout) if not (failure or prod or assignment) else None
            owned_prod = prod
            if prod and incidents.r5_presentation_scope(prod):
                stored = production_retry.production_incident(root, slug)
                if stored and prod.key() != stored.key():
                    owned_prod = None  # The validator must measure again after the target changes.
                    if failure and failure.key() in {stored.key(), prod.key()}:
                        failure = None
            for fault in (failure, owned_prod, owned_ticket_failure, legacy):
                if (fault and (not assignment or fault.key() != assignment.key())
                        and (action := _owned_data_action(root, slug, layout, fault))):
                    return action
            if (assignment and (not agent or agent[1]["allowed"]) and resume in {None, "revise_product"}
                    and (action := _owned_data_action(root, slug, layout, assignment, assigned=True))):
                return action
        if agent and not agent[1]["allowed"]:
            agent_step, status = agent
            if loop := agent_loop_action(root, slug, revision, agent_step):
                return loop
            if (agent_step in {"visual_review", "produce"} and status["kind"] == "validation"
                    and step == "produce" and invalid_shorts()):
                return _run_step(root, "shorts_plan", "Repair the failed production prerequisite.", forced=True)
            failure = incidents.incident_from_data(status["incident"]) if "incident" in status else None
            if (failure and layout and not is_external_rev and not gate and state in _POST_MEDICAL_STATES
                    and (action := _owned_data_action(root, slug, layout, failure))):
                return action
            return _held(root, slug, layout, revision, agent_step, status["reason"],
                         status["retry_after"], block, now, failure=failure)

        if step == "produce" and not (agent or resume or guided):
            status = production_retry._production_status(root, project, state, now=now)
            if status["kind"] and not status["allowed"]:
                if status["kind"] == "validation" and invalid_shorts():
                    return _run_step(root, "shorts_plan", "Repair the failed production prerequisite.", forced=True)
                return _held(root, slug, layout, revision, "produce", status["reason"],
                             status["retry_after"], block, now, failure=prod)
            if status["kind"] and status["attempts"]:
                return _run_step(root, "produce", "Production retry is eligible.", retry=True, incident=prod)

        if source_retry and not agent and not invalid_shorts():
            return _run_step(root, "produce", "Tạo lại ảnh đã hết lượt ở nguồn cũ.", forced=True)
        selected = agent[0] if agent else resume or guided or step
        if block and layout:
            failure = repair_service._blocked_incident(root, slug, layout, block["reason"])
            if not incidents.ticket_retry_pending(root, slug, failure):
                stale_visual_exhausted = (
                    incidents.routing_code(failure) in {"needs_asset.visual_exhausted", "needs_new_visual.exhausted"}
                    and (layout.artifact_root / visual_review.CANDIDATES).is_file()
                    and not visual_review.has_exhausted_assets(layout.artifact_root)
                )
                if (not stale_visual_exhausted and guided is None
                        and incidents.routing_code(failure).startswith("needs_asset.")
                        and not production_retry.agent_records(root, slug)):
                    return _repair_action(root, slug, layout, failure, now)
                stage = incidents.review_stage(failure, exhausted=True)
                if (guided is None and not resume and not agent
                        and not production_retry.agent_records(root, slug)
                        and repair.get("revision") == revision
                        and repair.get("phase") == "needs_attention"
                        and not (stage and not review_status(layout.artifact_root, stage)["exhausted"])):
                    return _repair_action(root, slug, layout, failure, now)
                if stage and review_status(layout.artifact_root, stage)["exhausted"]:
                    return _repair_action(root, slug, layout, failure, now)
        if (selected == "produce" and not (agent or resume or guided)
                and visual_review_pending() and not invalid_shorts()):
            selected = "visual_review"
        if selected == "repair":
            if block and layout:
                return _repair_action(root, slug, layout, failure, now)
            if state in factory.GATES:
                return _no_exit(revision, f"submit_{factory.GATES[state]}", "Current gate lacks a valid critic result.")
            return _no_exit(revision, step, "Project state has no runnable step or exit.")
        stalled = None if agent or resume or (prod and selected == "produce") else stalled_submission(
            root, project, state, selected, brief,
        )
        if stalled and not (selected == "produce" and not (agent or resume or guided)
                            and (runner.review_pending(project) or runner.product_review.pending(project))):
            return stalled
        if auto_guide and selected == guided and not (agent or resume):
            return Action("run", "factory", "Xử lý issue theo phân công tự động.",
                          guided, guide["role"], forced=True)
        return _run_step(root, selected, "Step eligible for dispatch.",
                         fixer=runner._is_fixer_turn(root, project, selected, guidance=guide if guided else None),
                         forced=bool(agent or resume or guided))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as error:
        if isinstance(error, OSError) and production_retry._retryable_os_error(error):
            raise
        return _no_exit(revision, step, production_retry._sanitize_reason(error))


def read_or_empty(path: Path) -> dict:
    from healthvideo.storage.files import read_yaml

    try:
        return read_yaml(path)
    except FileNotFoundError:
        return {}


_SUBMISSION_OUTPUTS = {
    "research": ("evidence/*.yaml", "explainer/*.yaml", "script/questions.yaml"),
    "draft": ("script/*.yaml",),
    "revise_medical": ("script/*.yaml", "storyboard/*.yaml"),
    "storyboard_design": ("storyboard/*.yaml", "storyboard/parts/*.yaml", "assets/*.yaml"),
    "voice_prep": ("script/voice-prep.yaml",),
    "shorts_plan": ("posts/shorts-plan.yaml",),
    "posts": ("posts/posts.yaml",),
    "produce": ("reviews/visual/candidates.yaml", "renders/render-manifest.json", "renders/scene-timing.json",
                "reviews/product/*.yaml", "reviews/product-review-log.yaml"),
    "script_review": ("reviews/script-review*.yaml",),
    "visual_review": ("reviews/visual-review.yaml", "reviews/visual/candidates.yaml",
                      "renders/render-manifest.json"),
    "product_review": ("reviews/product-review*.yaml", "reviews/product/*.yaml"),
    "revise_product": ("storyboard/*.yaml", "assets/*.yaml", "posts/*.yaml", "reviews/product/*.yaml",
                       "reviews/product-review-log.yaml"),
    "revise_production": ("storyboard/*.yaml", "assets/*.yaml", "posts/*.yaml"),
}


def submission_fingerprint(root: Path, project: Path, state: WorkflowState, step: str, brief: str) -> str:
    from healthvideo.storage.files import sha256_file
    from healthvideo.workflows import runner

    revision = project / "revisions" / runner._active_revision_id(project)
    patterns = _SUBMISSION_OUTPUTS.get(step, ())
    if step == "shorts_plan":
        artifact = _shorts_plan_artifact(revision)
        patterns = (artifact,) if artifact else ()
    outputs = {
        path.relative_to(revision).as_posix(): sha256_file(path)
        for pattern in patterns for path in revision.glob(pattern)
        if path.is_file()
    }
    if step == "produce":
        outputs["video_exists"] = (revision / "renders/video.mp4").is_file()
    return canonical_json_hash([state, runner.agent_fingerprint(root, project, step, brief), outputs])


def record_submission(root: Path, project: Path, step: str, before: str, after: str) -> None:
    path = holds.path_for(root, project.name)
    if before != after and step not in (holds.read(path, "stalled_submissions") or {}):
        return
    with holds.edit(path) as ledger:
        rows = ledger.setdefault("stalled_submissions", {})
        if before == after:
            rows[step] = before
        else:
            rows.pop(step, None)


def stalled_submission(root: Path, project: Path, state: WorkflowState, step: str, brief: str) -> Action | None:
    from healthvideo.workflows import runner

    saved = (holds.read(holds.path_for(root, project.name), "stalled_submissions") or {}).get(step)
    if saved and saved == submission_fingerprint(root, project, state, step, brief):
        return _no_exit(runner._active_revision_id(project), step,
                        "Step reported a submission without changing state, inputs or outputs.", key=saved)
    return None


def review_status(revision: Path, stage: str) -> dict:
    from healthvideo.workflows import review_budget

    return review_budget.review_budget_status(revision, stage)


def _shorts_plan_artifact(revision: Path) -> str | None:
    from healthvideo.domain.queue import SERIES_DISTRIBUTION, TIKTOK_FULL_DISTRIBUTION
    from healthvideo.workflows.create_project_v2 import revision_distribution
    from healthvideo.workflows.shorts_plan import (
        SERIES_PLAN_ARTIFACT,
        SHORTS_PLAN_ARTIFACT,
    )

    dist = revision_distribution(revision)
    if dist == TIKTOK_FULL_DISTRIBUTION:
        return None
    return SERIES_PLAN_ARTIFACT if dist == SERIES_DISTRIBUTION else SHORTS_PLAN_ARTIFACT


def _invalid_shorts(project: Path, revision: Path) -> bool:
    from healthvideo.workflows import shorts_plan

    artifact = _shorts_plan_artifact(revision)
    if not artifact:
        return False
    path = revision / artifact
    if not path.is_file():
        return False
    try:
        return not shorts_plan.shorts_plan_ready(project)
    except (ValueError, TypeError, yaml.YAMLError):
        return True


@lru_cache(maxsize=1)
def _company():
    from healthvideo.company import load_company

    return load_company()


def _run_step(root: Path, step: str, reason: str, *, fixer: bool = False, **kwargs) -> Action:
    from healthvideo.company import FIXER_ROLE
    from healthvideo.workflows.runner import AGENT_STEPS

    role = "factory"
    if step in AGENT_STEPS:
        role = FIXER_ROLE if fixer else _company().scope_role_for_step(step).id
    return Action("run", "fixer" if fixer else "factory", reason, step, role, **kwargs)


def _held(root, slug, layout, revision, step, reason, raw_until, block, now, *, failure=None) -> Action:
    from healthvideo.workflows import repair_service

    deadline = _timestamp(raw_until)
    if deadline and deadline > now:
        return Action("wait_model", "factory", reason, step=step, until=deadline, retry=True, incident=failure)
    if layout is None:
        return Action("run", "fixer", reason, "repair", "repair_engineer")
    if failure is None:
        failure = repair_service._blocked_incident(root, slug, layout, (block or {}).get("reason") or reason)
    return _repair_action(root, slug, layout, failure, now)


def _repair_action(root, slug, layout, failure, now) -> Action:
    from healthvideo.workflows import repair_service

    if (incidents.routing_code(failure).startswith("needs_asset.")
            and (repair_service.asset_answer_for_hold(root, slug, layout, failure)
                 or repair_service.pending_asset_answer(root, slug, layout, failure))):
        return Action("run", "fixer", failure.message or failure.code, "repair", "repair_engineer", incident=failure)
    record = holds.read_repair(holds.path_for(root, slug))
    reason = failure.message or failure.code
    if record.get("revision") == layout.manifest.active_revision:
        if record.get("phase") in {"cooldown", "repair_failed"}:
            deadline = _timestamp(record.get("retry_after"))
            if deadline and deadline > now:
                return Action("wait_model", "factory", reason, step=failure.station, until=deadline, retry=True)
        if (record.get("phase") == "awaiting_dev" and not record.get("dev_ticket")
                or (record.get("phase") == "needs_attention"
                    and not incidents.review_stage(failure)
                    and not incidents.routing_code(failure).startswith("needs_asset.")
                    and record.get("attention_reason") != repair_service._PRESENTATION_LIMIT_REASON
                    and not record.get("doctor_decision_ticket"))):
            fixed = record.get("dev_ticket")
            if (not fixed
                    or incidents.read_ticket(root, Path(fixed).stem)["status"] not in {
                        "fixed", "superseded", "obsolete",
                    }):
                return _no_exit(failure.revision, failure.station, reason, key=failure.key())
    return Action("run", "fixer", reason, "repair", "repair_engineer", incident=failure)


def agent_loop_action(root: Path, slug: str, revision: str, station: str) -> Action | None:
    failure = incidents.repeated_agent_fault(root, slug, revision, station)
    if failure is None:
        return None
    step = "open_ticket" if failure.klass == "code_defect" else "ask_about_agent_loop"
    project = root / "projects" / slug
    if step == "open_ticket" and (project / "project.yaml").is_file():
        from healthvideo.workflows import auto_resolution, repair_service

        try:
            layout = resolve_project_layout(project)
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            pass
        else:
            if (auto_resolution.component_need(layout, failure)
                    or auto_resolution.illustration_need(layout, failure)
                    or incidents.is_visual_content_incident(failure)
                    or repair_service._is_post_medical_presentation_warning(layout, failure)):
                step = "ask_about_agent_loop"
    return Action("run", "factory", failure.message, step, "factory", incident=failure)


def prepare_action(root: Path, slug: str, *, at_step_boundary: bool = False, **context) -> Action:
    """Migrate at a worker boundary and materialize an ownerless-stop ticket."""
    from healthvideo.workflows import (
        change_request,
        conference_run,
        doctor_questions,
        repair_service,
        runner,
    )

    project = root / "projects" / slug
    layout = None
    manifest = None
    if (project / "project.yaml").is_file():
        try:
            layout = resolve_project_layout(project)
            manifest = layout.manifest
        except FileNotFoundError:
            try:
                manifest = ProjectManifestV2.model_validate(read_or_empty(project / "project.yaml"))
            except (OSError, ValueError, TypeError, yaml.YAMLError):
                pass
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            pass  # The ordinary decision handles incomplete project layouts.
    completion = _completion_action(manifest.state if manifest else None) or _completion_action(context.get("state"))
    if completion:
        if layout and layout.manifest.state in COMPLETED_STATES and not repair_service._active(root, slug):
            repair_service.reconcile_changed_production_rules(root, slug, layout)
        if runner.is_project_paused(root, slug):
            return Action("paused", "doctor", "Doctor paused automation.")
        return completion

    holds.migrate(root, slug)
    if layout:
        repair_service.reconcile_doctor_decision_ticket(root, slug, layout)
    from healthvideo.workflows import auto_resolution

    question = doctor_questions.open_question(root, slug)
    if question and question.get("kind") not in doctor_questions.ALLOWED_KINDS:
        migrated = False
        if question.get("kind") == "case_conference" and (project / "project.yaml").is_file():
            try:
                migrated = conference_run.recover_dead_end(root, project, _company())
            except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
                pass  # Malformed saved conference data goes through the ordinary legacy exit.
        if not migrated:
            auto_resolution.migrate_question(root, slug, question)
    if not runner.is_project_paused(root, slug):
        if at_step_boundary or not repair_service._active(root, slug):
            repair_service.retire_script_dispatch(root, slug)
        if layout and (at_step_boundary or not repair_service._active(root, slug)):
            change_request.ensure_pending_script_review_credit(project)
            retire_route_tickets(root, project, layout.manifest)
            repair_service.reconcile_delegated_dev_tickets(root, slug=slug)
            if not repair_service.recover_auto_resolution_tickets(root, slug, layout):
                for ticket in incidents.open_tickets(root):
                    if (ticket.get("slug") == slug and ticket.get("revision") == layout.manifest.active_revision
                            and (evidence := _ticket_input_changed(root, project, ticket,
                                                                  context.get("brief") or _brief(root, slug)))):
                        incidents.mark_ticket_superseded(root, ticket["id"], reason="station_input_changed",
                                                        evidence=evidence)
                repair_service.reconcile_superseded_tickets(root, slug, layout=layout)
                if not repair_service.doctor_ticket_stop(root, slug, layout.manifest.active_revision):
                    repair_service.reconcile_stale_repair_incident(root, slug, layout=layout)
    action = next_action(root, slug, **context)
    prepared = prepare_exit(root, slug, action)
    if action.step == "open_ticket" and action.incident and action.incident.code == "decision.no_exit":
        invalid = doctor_questions.open_question(root, slug)
        if invalid and invalid.get("id") == action.incident.input_hash:
            doctor_questions.supersede(root, slug, expected_id=invalid["id"],
                                       reason=f"Chuyển câu hỏi lỗi sang phiếu {prepared.ticket_id}.")
    return prepared


def prepare_exit(root: Path, slug: str, action: Action) -> Action:
    if (action.incident and action.role == "storyboard_director" and action.step == "revise_product"
            and incidents.r5_presentation_scope(action.incident)
            and not _prepare_r5_assignment(root, slug, action)):
        return Action("wait", "factory", "Phân công R5 đang được xử lý.", step=action.step)
    if action.step == "resolve_owned_data":
        action = _resolve_owned_data(root, slug, action)
    if action.step == "resolve_conference":
        from healthvideo.workflows import conference_run

        layout = resolve_project_layout(root / "projects" / slug)
        conference_run.retry_process_stop(root, layout, action.conference_id)
        action = next_action(root, slug)
    if action.superseded_asset_guidance:
        from healthvideo.workflows import repair_service

        repair_service.retire_existing_asset_guidance_for_project(root, slug)
    if action.step == "ask_about_agent_loop":
        from healthvideo.workflows import auto_resolution

        failure = action.incident
        assert failure is not None
        result = auto_resolution.auto_resolve(root, slug, failure)
        if result.ticket_id and result.doctor_decision:
            action = Action("ask_doctor", "doctor", action.reason, step=failure.station,
                            ticket_id=result.ticket_id, incident=failure)
        elif result.ticket_id:
            action = Action("await_dev", "dev", action.reason, step=failure.station,
                            ticket_id=result.ticket_id, incident=failure)
        elif result.question_id:
            action = Action("ask_doctor", "doctor", action.reason, step=failure.station,
                            question_id=result.question_id, incident=failure)
        else:
            action = next_action(root, slug)
    if action.kind == "run" and action.step == "open_ticket":
        failure = action.incident
        assert failure is not None
        if failure.code == incidents.AGENT_LOOP_CODE:
            incidents.record_evidence(root, slug, failure)
        path = incidents.open_ticket(root, slug, failure, cause=action.reason)
        action = Action("await_dev", "dev", action.reason, step=failure.station, ticket_id=path.stem,
                        incident=failure)
    _save_exit(root, slug, action)
    return action


def _prepare_r5_assignment(root: Path, slug: str, action: Action) -> bool:
    from healthvideo.workflows import guidance, product_review

    project = root / "projects" / slug
    failure = action.incident
    assert failure is not None
    path = holds.path_for(root, slug)
    guide_path = path.with_name("leader-guidance.yaml")
    with incidents.claim_incident(root, slug, failure.key()) as claimed:
        if not claimed:
            return False
        current = guidance.read(guide_path, project, failure.revision) or {}
        if not (assigned := product_review.r5_guidance_incident(project, current)) or assigned.key() != failure.key():
            target = incidents.Target(file="storyboard/storyboard.yaml")
            origin = guidance.binding(project, replace(failure, target=target))
            origin["incident_key"] = failure.key()
            incidents.record_evidence(root, slug, failure)
            write_yaml_atomic(guide_path, {
                "guidance_version": guidance.VERSION, "origin": origin, "revision": failure.revision,
                "role": action.role, "step": action.step, "source": "r5-production",
                "brief": product_review.r5_scope_brief(failure),
                "target": asdict(target), "scenes": list(action.scenes),
                "at": datetime.now(UTC).isoformat(),
            })
        incidents.record_owner_exit(root, slug, failure, incidents.Decision(
            "route_to_owner", action.reason, action.role,
        ))
        if (prod := production_retry.production_incident(root, slug)) and prod.key() == failure.key():
            production_retry.clear_retry(root, slug)
        block = holds.block(root, slug)
        if block and (raw := block.get("incident")) and incidents.incident_from_data(raw).key() == failure.key():
            holds.clear_block(root, slug)
        _retire_owned_data_tickets(root, slug, failure)
    return True


def _resolve_owned_data(root: Path, slug: str, action: Action) -> Action:
    from healthvideo.workflows import auto_resolution, repair_service

    failure = action.incident
    assert failure is not None
    owner = incidents.deterministic_owner(failure)
    project = root / "projects" / slug
    layout = resolve_project_layout(project)
    r5 = incidents.routing_code(failure) == "r5.presentation"
    if not r5:
        resolution = auto_resolution.auto_resolve(root, slug, failure, retry_existing=True)
        if resolution.role:
            selected = next_action(root, slug)
            if selected.step != "resolve_owned_data":
                incidents.record_owner_exit(root, slug, failure, incidents.Decision(
                    "route_to_owner", action.reason, resolution.role,
                ))
                _retire_owned_data_tickets(root, slug, failure)
                return selected
    location = failure.target.shot or failure.target.scene or failure.target.file or failure.station
    reason = (f"{failure.code} tại {location} ({owner}). "
              "Bác sĩ muốn bổ sung phạm vi sửa để giữ duyệt y khoa, hay mở lại cổng nếu cần đổi nội dung đã duyệt?")
    ticket = replace(failure, code="owned_data.needs_decision", klass="doctor_decision", message=reason,
                     details={**(failure.details or {}), "previous_code": incidents.routing_code(failure)})
    path = incidents.open_ticket(root, slug, ticket, cause=reason)
    incidents.record_owner_exit(root, slug, failure, incidents.Decision("ask_doctor", reason, owner))
    repair_service._save_doctor_attention(root, slug, path.stem, failure, state=layout.manifest.state.value)
    _retire_owned_data_tickets(root, slug, failure)
    return Action("ask_doctor", "doctor", reason, step=failure.station, ticket_id=path.stem, incident=failure)


def _retire_owned_data_tickets(root: Path, slug: str, failure: incidents.Incident) -> None:
    for ticket in incidents.open_tickets(root):
        if ticket.get("slug") == slug and ticket.get("incident_key") == failure.key():
            incidents.mark_ticket_obsolete(root, ticket["id"], reason="owned_data_routed", clear_block=False)


def _save_exit(root: Path, slug: str, action: Action) -> None:
    """Keep the selected owner and exit alongside the journal and retry budgets."""
    path = holds.path_for(root, slug)
    if not path.is_file() and action.kind in {"run", "done", "paused"}:
        return
    exit = {key: value for key, value in (
        ("ticket", action.ticket_id), ("question", action.question_id), ("gate", action.gate),
        ("deadline", action.until.isoformat() if action.until else None),
    ) if value is not None}
    entry = None
    if exit or action.step == "repair":
        fault = action.incident
        ticket = incidents.read_ticket(root, action.ticket_id) if action.ticket_id else {}
        station = fault.station if fault else action.step
        fingerprint = (fault.input_hash if fault else ticket.get("input_hash")) or canonical_json_hash(
            [slug, station, exit, action.reason]
        )
        key = (fault.key() if fault else ticket.get("incident_key")) or canonical_json_hash(
            [slug, station, action.kind, fingerprint]
        )
        entry = {
            "incident_key": key, "station": station,
            "fingerprint": fingerprint, "owner": action.owner, "kind": action.kind,
            "exit": exit, "reason": action.reason,
        }
    try:
        if holds.read(path, "dispatch") != entry:
            holds.set_section(path, "dispatch", entry)
    except (ValueError, TypeError, yaml.YAMLError):
        # A damaged ledger is itself a dev incident. The ticket is already durable.
        if action.kind != "await_dev":
            raise
