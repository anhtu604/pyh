"""Project dispatch policy. Observers read decisions, workers prepare and execute them."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml

from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.storage.files import canonical_json_hash
from healthvideo.workflows import holds, incidents, production_retry

Kind = Literal["run", "wait_model", "ask_doctor", "await_dev", "await_gate", "done", "paused"]
Owner = Literal["fixer", "doctor", "dev", "factory"]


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
            "ask_doctor": ("doctor", self.question_id),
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


def _no_exit(revision: str, step: str, reason: str, *, key: str = "") -> Action:
    failure = incidents.Incident(
        revision, step, "decision.no_exit", incidents.Target(), key or canonical_json_hash(reason),
        "code_defect", reason,
    )
    return Action("run", "factory", reason, "open_ticket", "factory", incident=failure)


def _timestamp(raw) -> datetime | None:
    if raw is None:
        return None
    value = datetime.fromisoformat(raw)
    if value.tzinfo is None:
        raise ValueError("Missing timezone on hold deadline")
    return value


def _brief(root: Path, slug: str) -> str:
    import json

    from healthvideo.storage.queue import load_queue

    for entry in load_queue(root):
        if entry.slug == slug:
            return json.dumps({"title": entry.title, "question": entry.question,
                               "doctor_note": entry.doctor_note}, sort_keys=True)
    return ""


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
        if state in {WorkflowState.PACKAGED, WorkflowState.PUBLISHED_MANUAL, WorkflowState.TOPIC_REJECTED}:
            return Action("done", "factory", "Project complete.")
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
        for ticket in incidents.open_tickets(root):
            if ticket.get("slug") != slug or ticket.get("revision") not in {"", None, revision}:
                continue
            if answer and answer.obsolete_ticket(ticket):
                continue
            if (ticket["code"] == "conference.unresolved"
                    and ticket.get("input_hash") in (holds.read(path, "conferences") or {})):
                # Older tickets used the conference ID alone and did not require a completed doctor assignment.
                continue
            if (repair_service._is_review_budget_ticket(ticket)
                    or repair_service.is_visual_exhausted_no_exit_ticket(ticket)
                    or runner._ticket_released_by_config_change(
                        root, slug, ticket, project_dir=project, brief_context=brief,
                    )):
                continue
            if gate and ticket["code"] != "decision.no_exit":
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

        if layout and state == layout.manifest.state and resume is None:
            failure = (repair_service._blocked_incident(root, slug, layout, block["reason"])
                       if block else prod)
            allow_new = not (repair.get("revision") == revision and repair.get("phase") == "retry_requested")
            if failure is not None and not incidents.review_stage(failure):
                allow_new &= incidents.routing_code(failure).startswith("needs_new_visual.")
            if allow_new and change_request.pending(project):
                allow_new = False
            conference = conference_run.pending(
                root, layout, _company(), has_hold=bool(block or prod), allow_new=allow_new,
            )
            if conference:
                if conference.step == "conference_question_error":
                    return _no_exit(revision, conference.step, "Không mở được câu hỏi hội chẩn.",
                                    key=conference.request.conference_id)
                if conference.step == "conference_unresolved":
                    assignment = conference.saved.get("decision") or {}
                    direction = (conference.saved.get("dev_direction")
                                 or f"{assignment.get('owner_role')}: {assignment.get('action')}")
                    failure = incidents.Incident(
                        revision, conference.step, "conference.unresolved", incidents.Target(),
                        canonical_json_hash([conference.request.conference_id, conference.saved["doctor_assignment"]]),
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
        agent = production_retry.outstanding_agent_retry(root, project, brief, now=now)
        if agent and not agent[1]["allowed"]:
            agent_step, status = agent
            if loop := agent_loop_action(root, slug, revision, agent_step):
                return loop
            if (agent_step in {"visual_review", "produce"} and status["kind"] == "validation"
                    and step == "produce" and invalid_shorts()):
                return _run_step(root, "shorts_plan", "Repair the failed production prerequisite.", forced=True)
            failure = incidents.incident_from_data(status["incident"]) if "incident" in status else None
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
    outputs = {
        path.relative_to(revision).as_posix(): sha256_file(path)
        for pattern in _SUBMISSION_OUTPUTS.get(step, ()) for path in revision.glob(pattern)
        if path.is_file()
    }
    if step == "produce":
        outputs["video_exists"] = (revision / "renders/video.mp4").is_file()
    return canonical_json_hash([state, production_retry.agent_fingerprint(root, project, step, brief), outputs])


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


def _invalid_shorts(project: Path, revision: Path) -> bool:
    from healthvideo.workflows import shorts_plan

    path = revision / "posts/shorts-plan.yaml"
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
                    and not incidents.routing_code(failure).startswith("needs_asset."))):
            fixed = record.get("dev_ticket")
            if not fixed or incidents.read_ticket(root, Path(fixed).stem)["status"] != "fixed":
                return _no_exit(failure.revision, failure.station, reason, key=failure.key())
    return Action("run", "fixer", reason, "repair", "repair_engineer", incident=failure)


def agent_loop_action(root: Path, slug: str, revision: str, station: str) -> Action | None:
    failure = incidents.repeated_agent_fault(root, slug, revision, station)
    if failure is None:
        return None
    step = "open_ticket" if failure.klass == "code_defect" else "ask_about_agent_loop"
    return Action("run", "factory", failure.message, step, "factory", incident=failure)


def prepare_action(root: Path, slug: str, **context) -> Action:
    """Migrate at a worker boundary and materialize an ownerless-stop ticket."""
    from healthvideo.workflows import (
        conference_run,
        doctor_questions,
        repair_service,
        runner,
    )

    holds.migrate(root, slug)
    if not runner.is_project_paused(root, slug):
        repair_service.retire_script_dispatch(root, slug)
        question = doctor_questions.open_question(root, slug)
        if question and question.get("kind") == "case_conference":
            project = root / "projects" / slug
            if (project / "project.yaml").is_file():
                try:
                    conference_run.recover_dead_end(root, project, _company())
                except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
                    # next_action will give an invalid legacy question a dev exit.
                    pass
    action = next_action(root, slug, **context)
    prepared = prepare_exit(root, slug, action)
    if action.step == "open_ticket" and action.incident and action.incident.code == "decision.no_exit":
        invalid = doctor_questions.open_question(root, slug)
        if invalid and invalid.get("id") == action.incident.input_hash:
            doctor_questions.supersede(root, slug, expected_id=invalid["id"],
                                       reason=f"Chuyển câu hỏi cũ sang phiếu {prepared.ticket_id}.")
    return prepared


def _safe_yaml_dict(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = read_or_empty(path)
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _agent_loop_question_spec(
    root: Path, slug: str, failure: incidents.Incident,
) -> tuple[str, list[dict[str, str]]]:
    details = failure.details or {}
    loop_kind = details.get("loop_kind")
    needs_scope_expansion = bool(details.get("needs_scope_expansion"))
    default_options = [
        {
            "id": "retry_repair_cycle",
            "label": "Thử lại sau khi sửa đầu vào (đề xuất)",
            "detail": "Sửa đầu vào liên quan trước khi chọn để cấp một chu kỳ xử lý mới.",
        },
        {"id": "pause_project", "label": "Tạm dừng dự án", "detail": "Giữ nguyên bản hiện tại."},
    ]
    if loop_kind != "no_change" and not needs_scope_expansion:
        return f"{failure.message}. Bác sĩ muốn xử lý đầu vào thế nào?", default_options

    guidance_data = _safe_yaml_dict(holds.path_for(root, slug).with_name("leader-guidance.yaml"))
    guidance_missing = [
        str(item).strip()
        for item in (guidance_data.get("missing_assets") or ())
        if isinstance(item, str) and item.strip()
    ]
    guidance_asset_source = guidance_data.get("source") in {"repair-needs-asset", "doctor-escalation"}

    project = root / "projects" / slug
    active_rev = failure.revision
    if not active_rev:
        manifest_data = _safe_yaml_dict(project / "project.yaml")
        raw_rev = manifest_data.get("active_revision")
        active_rev = str(raw_rev).strip() if raw_rev else ""
    cand_missing: list[str] = []
    if active_rev:
        cand_data = _safe_yaml_dict(project / "revisions" / active_rev / "reviews/visual/candidates.yaml")
        cand_missing = [
            str(asset.get("path")).strip()
            for asset in (cand_data.get("assets") or ())
            if isinstance(asset, dict)
            and asset.get("needs_asset")
            and isinstance(asset.get("path"), str)
            and asset.get("path").strip()
        ]

    missing = list(dict.fromkeys([*guidance_missing, *cand_missing]))
    msg_lower = (failure.message or "").casefold()
    is_needs_asset = bool(
        details.get("needs_asset")
        or guidance_missing
        or guidance_asset_source
        or cand_missing
        or any(token in msg_lower for token in ("asset-manifest", "needs_asset", "mất tham chiếu"))
    )
    if is_needs_asset:
        detail = (
            f"Mở phiếu kỹ thuật dựng asset/component mới: {', '.join(missing)}."
            if missing
            else "Mở phiếu kỹ thuật dựng asset/component mới."
        )
        options = [
            {
                "id": "open_asset_ticket",
                "label": "Mở phiếu dựng hình mới cho dev lead (đề xuất)",
                "detail": detail,
                **({"direction": ", ".join(missing)} if missing else {}),
            },
            {"id": "pause_project", "label": "Tạm dừng dự án", "detail": "Giữ nguyên bản hiện tại."},
            {
                "id": "retry_repair_cycle",
                "label": "Thử lại sau khi điều chỉnh đầu vào hoặc chỉ đạo",
                "detail": "Cấp chu kỳ xử lý mới sau khi sửa đầu vào.",
            },
        ]
        return f"{failure.message}. Bác sĩ muốn xử lý thế nào?", options
    if needs_scope_expansion:
        options = [
            {
                "id": "retry_repair_cycle",
                "label": "Điều chỉnh phạm vi/đầu vào rồi thử lại (đề xuất)",
                "detail": "Sửa đầu vào hoặc chỉ đạo rồi chọn để cấp chu kỳ xử lý mới.",
            },
            {"id": "pause_project", "label": "Tạm dừng dự án", "detail": "Giữ nguyên bản hiện tại."},
        ]
        return f"{failure.message}. Bác sĩ muốn xử lý thế nào?", options
    return f"{failure.message}. Bác sĩ muốn xử lý đầu vào thế nào?", default_options


def prepare_exit(root: Path, slug: str, action: Action) -> Action:
    if action.superseded_asset_guidance:
        from healthvideo.workflows import repair_service

        repair_service.retire_existing_asset_guidance_for_project(root, slug)
    if action.step == "ask_about_agent_loop":
        from healthvideo.workflows import doctor_questions

        failure = action.incident
        assert failure is not None
        details = failure.details or {}
        question_text, options = _agent_loop_question_spec(root, slug, failure)
        fp = f"{incidents.AGENT_LOOP_CODE}:{failure.key()}"
        existing = doctor_questions.open_question(root, slug)
        if existing is not None and (
            existing.get("fingerprint") != fp
            or existing.get("incident_key") != failure.key()
            or existing.get("kind") != "escalation"
            or existing.get("station") != failure.station
        ):
            doctor_questions.supersede(
                root,
                slug,
                reason="Cập nhật câu hỏi bác sĩ về vòng lặp xử lý.",
                expected_id=str(existing.get("id") or ""),
            )
        question = doctor_questions.ask(
            root, slug, station=failure.station, kind="escalation", incident=failure,
            fingerprint=fp,
            question=question_text,
            options=options,
            allow_free_text=False,
        )
        if question.get("status") != "open" and (
            details.get("loop_kind") == "no_change" or details.get("needs_scope_expansion")
        ):
            failure = replace(
                failure,
                input_hash=canonical_json_hash([failure.input_hash, len(doctor_questions.history(root, slug))]),
            )
            fp = f"{incidents.AGENT_LOOP_CODE}:{failure.key()}"
            question = doctor_questions.ask(
                root, slug, station=failure.station, kind="escalation", incident=failure,
                fingerprint=fp,
                question=question_text,
                options=options,
                allow_free_text=False,
            )
        if question.get("status") == "open" and question.get("id"):
            action = Action("ask_doctor", "doctor", action.reason, step=failure.station,
                            question_id=question["id"], incident=failure)
        else:
            action = _no_exit(failure.revision, failure.station, action.reason, key=failure.key())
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
