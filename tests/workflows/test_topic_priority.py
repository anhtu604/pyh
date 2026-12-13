"""Offline tests for topic priority scoring, batch agent validation, lifecycle grouping, and CLI."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

from typer.testing import CliRunner

from healthvideo.agents import AgentResult
from healthvideo.cli import app
from healthvideo.domain.project_v2 import ProjectManifestV2, WorkflowState
from healthvideo.domain.queue import QueueEntry
from healthvideo.domain.topic import RubricScore100, TopicDossier
from healthvideo.storage.files import write_yaml_atomic
from healthvideo.storage.queue import add_to_queue
from healthvideo.workflows import researcher, topic_priority

NOW = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)


def _make_dossier(
    root: Path,
    slug: str,
    *,
    title: str,
    question: str,
    pmid_doi: str = "",
    status: str = "inbox",
    rubric: RubricScore100 | None = None,
    source_signal: str = "TikTok 80k",
    nuance_notes: str = "Cần giải thích rõ cơ chế",
) -> TopicDossier:
    dossier = TopicDossier(
        slug=slug,
        title=title,
        question=question,
        pmid_doi=pmid_doi,
        status=status,  # type: ignore[arg-type]
        source_signal=source_signal,
        nuance_notes=nuance_notes,
        neutral_hook=title,
        rubric=rubric
        or RubricScore100(
            viral_engagement=32,
            urgency_prevention=20,
            evidence_readiness=16,
            short_feasibility=12,
        ),
        synced_at=NOW,
    )
    researcher.save_dossier(root, dossier)
    return dossier


def _make_project(
    root: Path,
    slug: str,
    *,
    state: WorkflowState,
    title: str,
    question: str = "",
) -> Path:
    project_dir = root / "projects" / slug
    manifest = ProjectManifestV2(slug=slug, state=state, active_revision="001")
    write_yaml_atomic(project_dir / "project.yaml", manifest.model_dump(mode="json"))
    write_yaml_atomic(
        project_dir / "revisions/001/topic/card.yaml",
        {
            "schema_version": "2.0",
            "id": slug,
            "slug": slug,
            "title": title,
            "question": question or title,
        },
    )
    return project_dir


def _extract_report_path(prompt: str) -> Path:
    marker = "Ghi kết quả duy nhất vào `"
    return Path(prompt.split(marker, 1)[1].split("`", 1)[0])


def _extract_batch_slugs(prompt: str) -> list[str]:
    marker = "Dữ liệu đầu vào JSON:\n"
    json_line = prompt.split(marker, 1)[1].splitlines()[0]
    payload = json.loads(json_line)
    return [item["slug"] for item in payload["items"]]


def test_agent_batch_scoring_weights_and_relative_tiers(tmp_path: Path):
    # Create 20 todo dossiers so rescore runs in 2 batches of 10 and tiers are 3 high / 7 medium / 10 low.
    for idx in range(20):
        slug = f"de-tai-{idx:02d}"
        _make_dossier(
            tmp_path,
            slug,
            title=f"Chủ đề sức khỏe dự phòng số {idx:02d}",
            question=f"Câu hỏi y khoa độc lập số {idx:02d} là gì?",
            pmid_doi="PMID 39123456" if idx % 2 == 0 else "",
        )

    batch_sizes: list[int] = []

    def fake_invoke(slots, prompt, **kwargs):
        report_path = _extract_report_path(prompt)
        slugs = _extract_batch_slugs(prompt)
        batch_sizes.append(len(slugs))
        items = []
        for s in slugs:
            idx = int(s.split("-")[-1])
            # Distinct scores across the 20 topics (higher idx -> lower score).
            if idx in (0, 1):
                scores = {
                    "audience_demand": 5,
                    "harm_prevention": 5,
                    "story_hook": 5,
                    "evidence_readiness": 5,
                    "tiktok_fit": 5,
                    "low_production_cost": 5,
                }
            else:
                base = max(1, 5 - (idx // 4))
                alt = max(1, 5 - ((idx + 1) // 4))
                scores = {
                    "audience_demand": base,
                    "harm_prevention": alt,
                    "story_hook": base,
                    "evidence_readiness": alt,
                    "tiktok_fit": max(1, 5 - (idx % 5)),
                    "low_production_cost": max(1, 5 - ((idx + 2) % 5)),
                }
            items.append(
                {
                    "slug": s,
                    "scores": scores,
                    "reason": f"Đánh giá rõ cho {s} dựa trên hồ sơ đầu vào.",
                }
            )
        write_yaml_atomic(report_path, {"items": items})
        return AgentResult("fake", True, False, kwargs["log_dir"] / "b.log", model="test-model")

    res = topic_priority.rescore_inbox(tmp_path, invoke=fake_invoke, now=lambda: NOW)
    assert res["scored"] == 20
    assert res["errors"] == 0
    assert res["batches"] == 2
    assert batch_sizes == [10, 10]

    # Sidecar files exist; dossiers are untouched.
    priorities = topic_priority.load_priorities(tmp_path)
    assert len(priorities) == 20
    # idx=0 has all 5s + valid PMID + novelty 10 => 25+20+15+15+10+10+5 = 100.0
    assert priorities["de-tai-00"]["priority_score"] == 100.0
    assert priorities["de-tai-00"]["has_valid_pmid_doi"] is True
    # idx=1 has all 5s + NO PMID + novelty 10 => 25+20+15+12+10+10+5 = 97.0
    assert priorities["de-tai-01"]["priority_score"] == 97.0
    assert priorities["de-tai-01"]["has_valid_pmid_doi"] is False

    groups = researcher.inbox_groups(tmp_path)
    todo = groups["todo"]
    assert len(todo) == 20
    assert [it["priority_score"] for it in todo] == sorted(
        [it["priority_score"] for it in todo], reverse=True
    )
    high = [it for it in todo if it["priority_tier"] == "high"]
    medium = [it for it in todo if it["priority_tier"] == "medium"]
    low = [it for it in todo if it["priority_tier"] == "low"]
    assert len(high) == 3  # 15% of 20
    assert len(medium) == 7  # 35% of 20
    assert len(low) == 10  # 50% of 20
    assert high[0]["priority_tier_label"] == "Ưu tiên cao"
    assert medium[0]["priority_tier_label"] == "Nên làm"
    assert low[0]["priority_tier_label"] == "Để sau"


def test_invalid_batch_output_fails_and_keeps_heuristic_fallback(tmp_path: Path):
    _make_dossier(
        tmp_path,
        "chu-de-a",
        title="Uống nước ấm buổi sáng có lợi gì?",
        question="Nước ấm buổi sáng có giúp tiêu hóa tốt hơn không?",
    )
    _make_dossier(
        tmp_path,
        "chu-de-b",
        title="Ngồi bắt chéo chân có gây giãn tĩnh mạch?",
        question="Ngồi bắt chéo chân có làm tăng nguy cơ suy giãn tĩnh mạch không?",
    )

    def bad_invoke(slots, prompt, **kwargs):
        report_path = _extract_report_path(prompt)
        # Invalid: score out of 1..5 range and extra forbidden key (pmid_doi fabrication attempt).
        write_yaml_atomic(
            report_path,
            {
                "items": [
                    {
                        "slug": "chu-de-a",
                        "scores": {
                            "audience_demand": 9,
                            "harm_prevention": 4,
                            "story_hook": 4,
                            "evidence_readiness": 4,
                            "tiktok_fit": 4,
                            "low_production_cost": 4,
                        },
                        "pmid_doi": "PMID 999999",
                        "reason": "Bịa thêm PMID.",
                    }
                ]
            },
        )
        return AgentResult("fake", True, False, kwargs["log_dir"] / "bad.log")

    res = topic_priority.rescore_inbox(tmp_path, invoke=bad_invoke, now=lambda: NOW)
    assert res["scored"] == 0
    assert res["errors"] == 2
    assert len(res["failed_batches"]) == 1
    assert topic_priority.load_priorities(tmp_path) == {}

    items = researcher.load_inbox(tmp_path)
    assert len(items) == 2
    assert all(it["priority_source"] == "heuristic" for it in items)
    assert all(0.0 <= it["priority_score"] <= 100.0 for it in items)


def test_heuristic_ranks_after_agent_on_equal_score(tmp_path: Path):
    d_heur = _make_dossier(
        tmp_path,
        "aaa-heuristic",
        title="Chủ đề heuristic đứng trước theo chữ cái",
        question="Câu hỏi heuristic?",
    )
    d_agent = _make_dossier(
        tmp_path,
        "zzz-agent",
        title="Chủ đề agent đứng sau theo chữ cái",
        question="Câu hỏi agent?",
    )
    heur_score = topic_priority.compute_heuristic_priority(d_heur, [])["priority_score"]
    # Write a fresh agent priority record with the exact same score as d_heur.
    write_yaml_atomic(
        tmp_path / "topics/inbox/zzz-agent.priority.yaml",
        topic_priority.PriorityRecord(
            slug="zzz-agent",
            source="agent",
            raw_scores={
                "audience_demand": 3,
                "harm_prevention": 3,
                "story_hook": 3,
                "evidence_readiness": 3,
                "tiktok_fit": 3,
                "low_production_cost": 3,
            },
            criteria={"audience_demand": heur_score - 10.0, "novelty_vs_projects": 10.0},
            has_valid_pmid_doi=False,
            priority_score=heur_score,
            priority_reason="Đã chấm bằng agent.",
            scored_at=NOW,
            model="fake:test",
            input_hash=topic_priority.dossier_input_hash(d_agent),
        ).model_dump(mode="json"),
    )

    items = researcher.load_inbox(tmp_path)
    assert [it["slug"] for it in items] == ["zzz-agent", "aaa-heuristic"]
    assert items[0]["priority_source"] == "agent"
    assert items[1]["priority_source"] == "heuristic"


def test_dossier_change_marks_priority_stale_and_only_stale_skips_fresh(tmp_path: Path):
    d1 = _make_dossier(
        tmp_path,
        "chu-de-mot",
        title="Cà phê sáng khi bụng đói",
        question="Uống cà phê lúc đói có hại dạ dày không?",
    )
    _make_dossier(
        tmp_path,
        "chu-de-hai",
        title="Đi bộ sau bữa ăn tối",
        question="Đi bộ 15 phút sau ăn có hạ đường huyết không?",
    )

    calls: list[list[str]] = []

    def fake_invoke(slots, prompt, **kwargs):
        report_path = _extract_report_path(prompt)
        slugs = _extract_batch_slugs(prompt)
        calls.append(slugs)
        write_yaml_atomic(
            report_path,
            {
                "items": [
                    {
                        "slug": s,
                        "scores": {
                            "audience_demand": 4,
                            "harm_prevention": 4,
                            "story_hook": 3,
                            "evidence_readiness": 4,
                            "tiktok_fit": 4,
                            "low_production_cost": 4,
                        },
                        "reason": "Đề tài thực tế và có ích cho người xem.",
                    }
                    for s in slugs
                ]
            },
        )
        return AgentResult("fake", True, False, kwargs["log_dir"] / "ok.log")

    # 1. First run scores both topics.
    r1 = topic_priority.rescore_inbox(tmp_path, only_stale=True, invoke=fake_invoke, now=lambda: NOW)
    assert r1["scored"] == 2
    assert r1["skipped"] == 0
    assert len(calls) == 1

    # 2. Second run with only_stale=True skips both fresh topics without invoking agent.
    r2 = topic_priority.rescore_inbox(tmp_path, only_stale=True, invoke=fake_invoke, now=lambda: NOW)
    assert r2["scored"] == 0
    assert r2["skipped"] == 2
    assert len(calls) == 1

    # 3. Mutating dossier 1 invalidates its cached score -> falls back to heuristic until rescored.
    updated_d1 = d1.model_copy(update={"question": "Uống cà phê đen lúc đói có gây loét dạ dày không?"})
    researcher.save_dossier(tmp_path, updated_d1)

    inbox_before = {it["slug"]: it for it in researcher.load_inbox(tmp_path)}
    assert inbox_before["chu-de-mot"]["priority_source"] == "heuristic"
    assert inbox_before["chu-de-hai"]["priority_source"] == "agent"

    r3 = topic_priority.rescore_inbox(tmp_path, only_stale=True, invoke=fake_invoke, now=lambda: NOW)
    assert r3["scored"] == 1
    assert r3["skipped"] == 1
    assert calls[-1] == ["chu-de-mot"]


def test_near_duplicate_project_zeros_novelty_criterion(tmp_path: Path):
    _make_project(
        tmp_path,
        "men-gan-tang-thuoc-bo-gan",
        state=WorkflowState.PACKAGED,
        title="Thấy men gan tăng có nên tự mua thuốc bổ gan uống?",
        question="Men gan tăng tự ý uống thuốc bổ gan mát gan có an toàn không?",
    )
    _make_dossier(
        tmp_path,
        "uong-thuoc-bo-gan-khi-men-gan-tang",
        title="Men gan tăng có nên tự mua thuốc bổ gan mát gan uống?",
        question="Tự ý uống thuốc bổ gan khi men gan tăng có an toàn không?",
    )
    _make_dossier(
        tmp_path,
        "tiem-vac-xin-cum-hang-nam",
        title="Tiêm vắc-xin cúm hàng năm có cần thiết?",
        question="Người trưởng thành khỏe mạnh có nên tiêm phòng cúm định kỳ?",
    )

    items = {it["slug"]: it for it in researcher.load_inbox(tmp_path)}
    assert items["uong-thuoc-bo-gan-khi-men-gan-tang"]["priority_criteria"]["novelty_vs_projects"] == 0.0
    assert items["tiem-vac-xin-cum-hang-nam"]["priority_criteria"]["novelty_vs_projects"] == 10.0


def test_lifecycle_five_groups_manual_project_and_codes(tmp_path: Path):
    # 1. todo
    _make_dossier(tmp_path, "topic-todo", title="Đề tài chưa làm", question="Câu hỏi todo?")
    # 2. queued
    _make_dossier(tmp_path, "topic-queued", title="Đề tài trong hàng đợi", question="Câu hỏi queued?")
    add_to_queue(
        tmp_path,
        QueueEntry(
            slug="topic-queued",
            title="Đề tài trong hàng đợi",
            question="Câu hỏi queued?",
            added=date(2026, 12, 10),
        ),
    )
    # 3. doing (with dossier)
    _make_dossier(tmp_path, "topic-doing", title="Đề tài đang làm", question="Câu hỏi doing?")
    _make_project(
        tmp_path,
        "topic-doing",
        state=WorkflowState.DRAFT_READY,
        title="Đề tài đang làm",
    )
    # 4. done (packaged & published_manual)
    _make_dossier(tmp_path, "topic-done", title="Đề tài đã đóng gói", question="Câu hỏi done?")
    _make_project(
        tmp_path,
        "topic-done",
        state=WorkflowState.PACKAGED,
        title="Đề tài đã đóng gói",
    )
    # 5. rejected
    _make_dossier(
        tmp_path,
        "topic-rejected",
        title="Đề tài bị từ chối",
        question="Câu hỏi rejected?",
        status="rejected",
    )
    # 6. Manual project without dossier (published_manual -> done)
    _make_project(
        tmp_path,
        "du-an-tao-tay",
        state=WorkflowState.PUBLISHED_MANUAL,
        title="Dự án tạo tay đã đăng kênh",
    )

    groups = researcher.inbox_groups(tmp_path)
    assert [it["slug"] for it in groups["todo"]] == ["topic-todo"]
    assert [it["slug"] for it in groups["queued"]] == ["topic-queued"]
    assert [it["slug"] for it in groups["doing"]] == ["topic-doing"]
    assert {it["slug"] for it in groups["done"]} == {"topic-done", "du-an-tao-tay"}
    assert [it["slug"] for it in groups["rejected"]] == ["topic-rejected"]

    manual = next(it for it in groups["done"] if it["slug"] == "du-an-tao-tay")
    assert manual["title"] == "Dự án tạo tay đã đăng kênh"
    assert manual["has_dossier"] is False
    assert manual["project_code"] and manual["project_code"].startswith("PYH-")

    doing = groups["doing"][0]
    assert doing["project_code"] and doing["project_code"].startswith("PYH-")
    assert groups["todo"][0]["project_code"] is None

    summary = groups["summary"]
    assert summary["todo"] == 1
    assert summary["queued"] == 1
    assert summary["doing"] == 1
    assert summary["done"] == 2
    assert summary["rejected"] == 1
    assert summary["total"] == 6


def test_cli_research_rescore_invokes_topic_priority(tmp_path: Path, monkeypatch):
    captured: dict[str, object] = {}

    def fake_rescore(root, *, slugs=None, only_stale=True, **kwargs):
        captured["root"] = root
        captured["slugs"] = slugs
        captured["only_stale"] = only_stale
        return {"scored": 1, "errors": 0, "skipped": 0, "batches": 1}

    monkeypatch.setattr(topic_priority, "rescore_inbox", fake_rescore)
    runner = CliRunner()

    result = runner.invoke(
        app,
        ["research", "rescore", "--all", "--slug", "demo-slug", "--root", str(tmp_path)],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["scored"] == 1
    assert captured["root"] == tmp_path
    assert captured["slugs"] == ["demo-slug"]
    assert captured["only_stale"] is False
