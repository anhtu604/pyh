import json
import os
from base64 import urlsafe_b64encode
from pathlib import Path, PureWindowsPath
from subprocess import CompletedProcess

import pytest

from healthvideo.anatomy3d.qa import AnatomyQAError
from healthvideo.domain import storyboard
from healthvideo.domain.gate_review import GateKind
from healthvideo.domain.project_v2 import WorkflowState
from healthvideo.domain.script import Script
from healthvideo.domain.storyboard import Scene, Storyboard
from healthvideo.render import timing
from healthvideo.render.input import RenderInput, build_render_input
from healthvideo.render.remotion import sync_bundle_public
from healthvideo.render.timing import retime_storyboard
from healthvideo.storage.files import read_yaml, write_yaml_atomic
from healthvideo.tts.silent import WORDS_PER_SECOND, SilentTTS
from healthvideo.workflows import (
    decision,
    holds,
    incidents,
    produce,
    product_review,
    production_retry,
    repair_service,
    runner,
)
from healthvideo.workflows.draft import submit_medical_review
from healthvideo.workflows.gate_review import approve_gate
from tests.helpers import (
    align_fixture_script,
    create_v2_project_fixture,
    reviewed_r5_lexicon_fixture,
    submit_medical_review_fixture,
)
from tests.workflows.test_produce import (
    V2_REVIEWED_AT,
    _r5_alignment,
    _r5_project,
    _write_synthetic_output,
)
from tests.workflows.test_repair_service import _make_v2_project_in_state


@pytest.fixture(autouse=True)
def storyboard_catalog(monkeypatch):
    """Use the 3D.4 catalog interface while testing on the 3D.2 base."""
    catalog = storyboard.load_catalog(storyboard.ANATOMY3D_CATALOG_PATH)

    class Catalog:
        require = catalog.require

        def require_anchor(self, key):
            if key != "kidney_cortex_l":
                catalog.require(key)

        def require_histology(self, key):
            if key != "hepatic_lobule":
                raise ValueError(f"Unknown histology: {key}")

        def require_particle(self, key):
            if key != "lactate":
                raise ValueError(f"Unknown particle: {key}")

    monkeypatch.setattr(storyboard, "load_catalog", lambda _: Catalog())


def scene_data():
    return {
        "id": "S03", "start_frame": 120, "duration_frames": 150,
        "narration": "Đây là lá gan.\nNhìn vào mạch máu.",
        "script_line_id": "L03", "visual": "anatomy_3d",
        "anatomy3d": {
            "template": "organ_zoom", "organs": ["liver"],
            "zoom_chain": ["Cơ thể", "Gan"],
            "beats": [{"line": 2, "tier": "Gan"}],
            "labels": [{"line": 2, "text": "Gan", "anchor": "liver"}],
        },
    }


@pytest.mark.parametrize(("field", "index", "key", "bad", "message"), [
    ("template", None, None, "zoom_everything", "template"),
    ("organs", None, None, ["no_such_organ"], "no_such_organ"),
    ("beats", 0, "line", 3, r"beats.*line"),
    ("beats", 0, "tier", "Thận", "zoom_chain"),
    ("beats", 0, "histology", "no_such_tissue", "no_such_tissue"),
    ("labels", 0, "line", 3, r"labels.*line"),
    ("labels", 0, "anchor", "no_such_anchor", "no_such_anchor"),
    ("flows", None, None, [{"vessel": "portal_vein", "particles": ["lactate"], "line": 3}], r"flows.*line"),
    ("flows", None, None, [{"vessel": "no_such_vessel", "particles": ["lactate"], "line": 2}], "no_such_vessel"),
    ("flows", None, None, [{"vessel": "portal_vein", "particles": ["no_such_particle"], "line": 2}], "no_such_particle"),
])
def test_anatomy_spec_rejects_invalid_fields(field, index, key, bad, message):
    data = scene_data()
    if index is None:
        data["anatomy3d"][field] = bad
    else:
        data["anatomy3d"][field][index][key] = bad
    with pytest.raises(ValueError, match=message):
        Scene.model_validate(data)


@pytest.mark.parametrize(("failure", "message"), [
    ("share", "vượt 35%"),
    ("terminology", "dùng cùng một thuật ngữ"),
    ("short_zoom", "ít nhất 2 s"),
    ("labels", "tối đa 2 nhãn"),
])
def test_estimated_layout_blocks_anatomy_before_medical_gate(tmp_path, monkeypatch, failure, message):
    first = scene_data()
    first["start_frame"] = 0
    scenes = [first]
    if failure == "terminology":
        second = scene_data()
        second.update(id="S04", script_line_id="L04", start_frame=150)
        second["anatomy3d"]["labels"][0]["text"] = "Lá gan"
        scenes.append(second)
    if failure == "labels":
        first["anatomy3d"]["labels"] *= 3
    durations = {scene["script_line_id"]: 5000 for scene in scenes}
    if failure == "short_zoom":
        durations["L03"] = 3000
    if failure != "share":
        scenes.append({
            "id": "S99", "script_line_id": "L99", "start_frame": len(scenes) * 150,
            "duration_frames": 900, "narration": "Lời đọc của cảnh kế bên.",
            "visual": "whiteboard", "on_screen_text": "Cảnh tiếp theo",
        })
        durations["L99"] = 30000
    board = Storyboard.model_validate({"title": "Demo", "scenes": scenes})
    script = Script(title="Demo", lines=[
        {"id": scene["script_line_id"], "text": scene["narration"]} for scene in scenes
    ])
    project = create_v2_project_fixture(tmp_path)
    revision = project / "revisions/001"
    write_yaml_atomic(revision / "script/script.yaml", script.model_dump(mode="json"))
    write_yaml_atomic(revision / "storyboard/storyboard.yaml", board.model_dump(mode="json"))
    monkeypatch.setattr(timing, "estimate_line_ms", lambda *_: durations)
    with pytest.raises(ValueError, match=message):
        submit_medical_review_fixture(project)
    assert read_yaml(project / "project.yaml")["state"] == WorkflowState.DRAFT_READY


@pytest.fixture
def anatomy_jobs(monkeypatch):
    jobs = []
    options = {"qa_passed": True, "drop_png": False}
    original_run = produce.subprocess.run
    original_which = produce.shutil.which

    def run(argv, *args, **kwargs):
        if argv[0] not in {"blender", "ffmpeg"}:
            return original_run(argv, *args, **kwargs)
        assert kwargs["stderr"] == produce.subprocess.STDOUT
        assert kwargs["stdout"].name.endswith(".log")
        if argv[0] == "blender":
            request = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
            jobs.append(request)
            if options.get("layout_failure"):
                kwargs["stdout"].write(b"Traceback (most recent call last):\n"
                                       b"healthvideo.anatomy3d.qa.AnatomyQAError: Anchor safe-margin check failed\n")
                return CompletedProcess(argv, 0)
            out = Path(request["out_dir"])
            out.mkdir(exist_ok=True)
            frames = range(1, request["frames"] + 1)
            for frame in frames:
                if not (options["drop_png"] and frame == request["frames"]):
                    (out / f"{frame:04d}.png").write_bytes(b"png")
            (out / "qa.json").write_text(json.dumps({
                "passed": options["qa_passed"], "rendered_frames": list(frames),
                "sources_used": ["hubmap"],
            }))
            (out / "projected_anchors.json").write_text(json.dumps({
                "fps": 30, "width": 1920, "height": 1080,
                "frames": {str(f): {a: [960, 540] for a in request["params"]["anchors"]} for f in frames},
            }))
        else:
            assert argv[0] == "ffmpeg"
            Path(argv[-1]).write_bytes(b"mp4")
        return CompletedProcess(argv, 0)

    monkeypatch.setattr(produce.subprocess, "run", run)
    monkeypatch.setattr(produce.shutil, "which", lambda name: name if name in {"blender", "ffmpeg"} else original_which(name))
    return jobs, options


def test_anatomy_cache_and_remotion_contract(tmp_path, anatomy_jobs):
    revision = tmp_path / "project/revisions/001"
    public = tmp_path / "public"
    identity = {"code": "code", "catalog": "catalog", "blender": "version"}
    jobs, _ = anatomy_jobs

    def render(data, line_frame, *, reuse_public=False):
        board = Storyboard.model_validate({"title": "Demo", "scenes": [data]})
        script = Script(title="Demo", lines=[{"id": "L03", "text": data["narration"]}])
        timed, record = retime_storyboard(board, {"L03": 4700})
        first, second = data["narration"].splitlines()
        alignment = {"L03": [
            *({"word": word, "start": 0} for word in first.split()),
            *({"word": word, "start": line_frame / 30} for word in second.split()),
        ]}
        rendered = produce._prepare_anatomy3d(
            timed, script, record, alignment,
            revision=revision, public_dir=public, cache_dir=tmp_path / "shared",
            blender=Path("blender"), identity=identity, reuse_public=reuse_public,
        )
        payload = build_render_input(rendered, "audio/narration.wav").model_dump(mode="json")
        RenderInput.model_validate(payload)
        return payload["scenes"][0]["anatomy3d"]

    data = scene_data()
    first = render(data, 75)
    assert (public / first["clipSrc"]).read_bytes() == b"mp4"
    slug = "s" * 64
    revision_path = PureWindowsPath("E:/Protect Your Health/projects") / slug / "revisions/001"
    staging = revision_path / f".{slug}.produce-12345678"
    clip_path = PureWindowsPath(first["clipSrc"])
    assert max(
        len(str(staging / clip_path.with_name(path.name)))
        for path in (public / clip_path.parent.as_posix()).iterdir()
    ) <= 240

    first_cache_bundle, = (tmp_path / "shared").iterdir()
    assert len(first_cache_bundle.name) == 64
    assert render(data, 75, reuse_public=True) == first
    assert len(jobs) == 1
    legacy_key = urlsafe_b64encode(bytes.fromhex(first_cache_bundle.name)).decode("ascii").rstrip("=")
    short_bundle = public / clip_path.parent.as_posix()
    legacy_bundle = short_bundle.with_name(legacy_key)
    short_bundle.rename(legacy_bundle)
    assert render(data, 75, reuse_public=True) == {
        **first, "clipSrc": f"anatomy3d/{legacy_key}/clip.mp4",
    }
    legacy_bundle.rename(short_bundle)
    (public / "video.mp4").write_bytes(b"final output")
    bundle = tmp_path / "bundle"
    sync_bundle_public(public, bundle)
    assert (bundle / "public" / first["clipSrc"]).read_bytes() == b"mp4"
    assert not (bundle / "public/video.mp4").exists()
    assert (revision / "render/anatomy3d/S03.mp4").read_bytes() == b"mp4"
    assert "view" not in jobs[0]["params"]
    assert jobs[0]["params"]["beats"] == [{"frame": 1, "tier": "Cơ thể"}, {"frame": 76, "tier": "Gan"}]
    assert first["zoomSteps"] == [{"fromFrame": 0, "tier": "Cơ thể"}, {"fromFrame": 75, "tier": "Gan"}]
    assert first["labels"] == [{"anchor": "liver", "text": "Gan", "fromFrame": 75, "toFrame": 149}]
    assert first["anchors"]["frames"]["150"] == {"liver": [960, 540]}
    assert "BodyParts3D © DBCLS (CC BY 4.0)" in first["credit"]
    assert "HuBMAP HRA (CC BY 4.0)" in first["credit"]
    data["anatomy3d"]["labels"][0]["text"] = "Lá gan"
    revision = tmp_path / "another-project/revisions/002"
    public = tmp_path / "another-public"
    second = render(data, 75)
    assert len(jobs) == 1
    assert second["labels"][0]["text"] == "Lá gan"
    assert second["clipSrc"] == first["clipSrc"]
    data["narration"] = "Đây là lá gan.\nHãy nhìn vào mạch máu."
    render(data, 75)
    assert len(jobs) == 2
    data["anatomy3d"]["labels"][0]["anchor"] = "portal_vein"
    render(data, 75)
    assert len(jobs) == 3
    render(data, 92)
    assert len(jobs) == 4
    data["anatomy3d"]["view"] = {"azimuth_deg": 30, "elevation_deg": 0}
    lao30 = render(data, 92)
    assert len(jobs) == 5
    assert jobs[-1]["params"]["view"] == {"azimuth_deg": 30.0, "elevation_deg": 0.0}
    assert lao30["clipSrc"] != first["clipSrc"]
    # Same view hits cache; changing elevation invalidates cache
    lao30_cached = render(data, 92)
    assert len(jobs) == 5
    assert lao30_cached["clipSrc"] == lao30["clipSrc"]
    data["anatomy3d"]["view"] = {"azimuth_deg": 30, "elevation_deg": 10}
    lao30_el10 = render(data, 92)
    assert len(jobs) == 6
    assert jobs[-1]["params"]["view"] == {"azimuth_deg": 30.0, "elevation_deg": 10.0}
    assert lao30_el10["clipSrc"] != lao30["clipSrc"]


@pytest.mark.skipif(os.name != "nt", reason="Windows path limit")
def test_anatomy_public_path_over_budget_fails_before_render(tmp_path, anatomy_jobs):
    scene = Scene.model_validate(scene_data())
    public = tmp_path / ("p" * 160)
    with pytest.raises(ValueError, match=r"path too long \(\d+ characters, limit 240\)") as error:
        produce._render_anatomy_scene(
            scene, (0, 75), spoken_text=scene.narration, audio_ms=4700,
            revision=tmp_path / "revision", public_dir=public,
            cache_dir=tmp_path / "cache", blender=Path("blender"), identity={},
        )
    assert str(public) in str(error.value)
    assert str(error.value).endswith("projected_anchors.json")
    assert not anatomy_jobs[0]


@pytest.mark.usefixtures("fake_factory_wake")
@pytest.mark.parametrize("repair_layout", [False, True])
def test_r5_anatomy_passes_medical_precheck_and_produces_without_shots(
    tmp_path, monkeypatch, anatomy_jobs, repair_layout,
):
    project = _r5_project(tmp_path / "projects", state=WorkflowState.DRAFT_READY)
    revision = project / "revisions/001"
    board_path = revision / "storyboard/storyboard.yaml"
    board = read_yaml(board_path)
    anatomy = scene_data()
    anatomy.update(id="S99", script_line_id="L3D", narration="Đây là hình minh họa lá gan.")
    anatomy["anatomy3d"].update(zoom_chain=["Gan"], beats=[{"line": 1, "tier": "Gan"}])
    anatomy["anatomy3d"]["labels"][0]["line"] = 1
    board["scenes"].insert(-1, anatomy)
    align_fixture_script(revision, board)
    board["r5_contract"]["blocks"][0]["line_ids"].insert(-1, anatomy["script_line_id"])
    write_yaml_atomic(board_path, board)
    reviewed_r5_lexicon_fixture(project, monkeypatch)
    monkeypatch.setattr(timing, "estimate_line_ms", lambda script, _: {
        line.id: max(1000, round(len(line.text.split()) / WORDS_PER_SECOND * 1000))
        for line in script.lines
    })
    monkeypatch.setattr(produce.anatomy3d_run, "find_blender", lambda: Path("blender"))
    monkeypatch.setattr(produce.anatomy3d_run, "blender_version", lambda _: "Blender fixture")
    _r5_alignment(monkeypatch)

    assert submit_medical_review(project).state == WorkflowState.AWAITING_MEDICAL_REVIEW
    approve_gate(project, GateKind.MEDICAL, reviewer="doctor", now=V2_REVIEWED_AT)
    calls = []

    def render(argv):
        calls.append(argv)
        _write_synthetic_output(argv)
        return 0

    jobs, options = anatomy_jobs
    if repair_layout:
        part = revision / "storyboard/parts/S99.yaml"
        write_yaml_atomic(part, anatomy | {"status": "ok"})
        options["layout_failure"] = True
        with pytest.raises(ValueError, match="Scene S99 anatomy_3d:.*safe-margin") as caught:
            produce.produce_project(project, SilentTTS(), render, music=False)
        production_retry.record_failure(tmp_path, project, WorkflowState.MEDICALLY_APPROVED, caught.value)
        assert repair_service.repair_once(tmp_path, project.name) == "retry_requested"
        assert read_yaml(part)["status"] == "invalid"
        assert decision.next_action(tmp_path, project.name).step == "revise_product"
        before = product_review.repair_files(project)
        guide = holds.path_for(tmp_path, project.name).with_name("leader-guidance.yaml")
        brief = read_yaml(guide)["brief"]
        anatomy["anatomy3d"]["view"] = {"azimuth_deg": 15}
        write_yaml_atomic(board_path, board)
        product_review.check_repair(project, before, guidance_brief=brief)
        product_review.finalize_product_repair(project, before, guidance_brief=brief)
        options["layout_failure"] = False

    output = produce.produce_project(project, SilentTTS(), render, music=False)
    assert output.is_file()
    assert len(jobs) == (2 if repair_layout else 1)
    assert calls
    render_input = json.loads((revision / "renders/render-input.json").read_text(encoding="utf-8"))
    assert render_input["quality_profile"] == "r5_v1"
    scene = next(scene for scene in render_input["scenes"] if scene["id"] == "S99")
    assert not scene.get("resolved_shots")
    assert scene["words"]
    assert (revision / "renders" / scene["anatomy3d"]["clipSrc"]).is_file()


@pytest.mark.parametrize(("failure", "message"), [
    ("qa", "QA failed"),
    ("png", "150 consecutive PNG frames"),
])
def test_anatomy_failure_does_not_publish_a_clip(tmp_path, anatomy_jobs, failure, message):
    jobs, options = anatomy_jobs
    options.update(qa_passed=failure != "qa", drop_png=failure == "png")
    scene = Scene.model_validate(scene_data())
    with pytest.raises(ValueError, match=message):
        produce._render_anatomy_scene(
            scene, (0, 75), spoken_text=scene.narration, audio_ms=4700,
            revision=tmp_path / "revision", public_dir=tmp_path / "public",
            cache_dir=tmp_path / "cache", blender=Path("blender"), identity={},
        )
    assert len(jobs) == 1
    assert not list(tmp_path.rglob("*.mp4"))
    assert (tmp_path / "revision/render/anatomy3d/S03.log").exists()


@pytest.mark.usefixtures("fake_factory_wake")
@pytest.mark.parametrize("failure", ["raised", "traceback", "asset", "crash"])
def test_anatomy_cache_miss_reports_scene_failure(tmp_path, monkeypatch, anatomy_jobs, failure):
    state = WorkflowState.MEDICALLY_APPROVED
    project = _make_v2_project_in_state(tmp_path / "projects", state)
    revision = project / "revisions/001"
    approval = revision / "reviews/medical-approval.yaml"
    approved = approval.read_bytes()
    scene = Scene.model_validate(scene_data())
    part = revision / "storyboard/parts/S03.yaml"
    neighbor = part.with_name("S02.yaml")
    write_yaml_atomic(part, scene_data() | {"status": "ok"})
    write_yaml_atomic(neighbor, {"status": "ok"})
    log = revision / "render/anatomy3d/S03.log"
    cache = tmp_path / "cache"
    orphan = cache / ".S03-interrupted"
    orphan.mkdir(parents=True)
    qa_message = "Anchor safe-margin check failed (38 violations)"
    technical_errors = {"asset": "FileNotFoundError: missing liver.obj", "crash": "Error: EXCEPTION_ACCESS_VIOLATION"}

    if failure == "raised":
        def fail_build(*args, **kwargs):
            kwargs["log"].write_text(f"AnatomyQAError: {qa_message}\n", encoding="utf-8")
            raise AnatomyQAError({}, qa_message)

        monkeypatch.setattr(produce, "_build_anatomy3d_clip", fail_build)
    else:
        def fail_blender(argv, *args, **kwargs):
            assert argv[0] == "blender"
            line = technical_errors.get(failure, f"healthvideo.anatomy3d.qa.AnatomyQAError: {qa_message}")
            traceback = "" if failure == "crash" else "Traceback (most recent call last):\n"
            kwargs["stdout"].write(f"{traceback}{line}\nBlender quit\n".encode())
            return CompletedProcess(argv, 1)

        monkeypatch.setattr(produce.subprocess, "run", fail_blender)

    with pytest.raises(ValueError, match="Scene S03 anatomy_3d:") as caught:
        produce._render_anatomy_scene(
            scene, (0, 75), spoken_text=scene.narration, audio_ms=4700,
            revision=revision, public_dir=tmp_path / "public",
            cache_dir=cache, blender=Path("blender"), identity={},
        )
    assert list(cache.iterdir()) == [orphan]
    production_retry.record_failure(tmp_path, project, state, caught.value)
    incident = production_retry.production_incident(tmp_path, project.name)
    assert str(log) in incident.message and "hashes.json" not in incident.message
    if failure in technical_errors:
        assert technical_errors[failure] in incident.message
        assert incident.klass == "code_defect"
        assert incidents.open_tickets(tmp_path)
        return

    assert qa_message in incident.message and incident.klass == "deterministic_data"
    assert incident.target.scene == "S03" and incident.target.field == "anatomy3d"
    hold = holds.path_for(tmp_path, project.name)
    incidents.write_blocked(hold, incident.message, incident)
    assert repair_service.repair_once(
        tmp_path, project.name, invoke=lambda *a, **kw: pytest.fail("Unexpected agent call"),
    ) == "retry_requested"
    handoff = read_yaml(hold.with_name("leader-guidance.yaml"))
    assert (handoff["role"], handoff["scenes"]) == ("storyboard_director", ["S03"])
    assert "anatomy3d" in handoff["brief"]
    assert decision.next_action(tmp_path, project.name).step == "revise_product"
    assert runner._allowed_revise_product_scope(tmp_path, project) == ({"S03"}, False)
    assert read_yaml(part)["status"] == "invalid"
    assert qa_message in read_yaml(part)["validation_error"]
    assert read_yaml(neighbor)["status"] == "ok"
    assert approval.read_bytes() == approved
    assert not incidents.open_tickets(tmp_path)


def test_anatomy3d_render_props_syncs_organ_zoom_dissolve_and_return() -> None:
    scene = Scene(
        id="S03",
        start_frame=822,
        duration_frames=366,
        narration="Đoạn một.\nĐoạn hai.\nĐoạn ba.",
        script_line_id="N03",
        visual="anatomy_3d",
        anatomy3d=storyboard.Anatomy3DSpec(
            template="organ_zoom",
            organs=("liver", "kidney_left", "kidney_right"),
            zoom_chain=("Cơ thể", "Gan", "Tiểu thùy gan"),
            beats=(
                storyboard.Anatomy3DBeat(line=1, tier="Cơ thể"),
                storyboard.Anatomy3DBeat(line=2, tier="Gan"),
                storyboard.Anatomy3DBeat(line=3, tier="Tiểu thùy gan", histology="hepatic_lobule", glycogen="deplete"),
            ),
            labels=(storyboard.Anatomy3DLabel(line=2, anchor="liver", text="Gan"),),
        ),
    )
    anchors = storyboard.Anatomy3DProjectedAnchors(fps=30, width=1920, height=1080, frames={"1": {"liver": [960.0, 540.0]}})
    props = storyboard.anatomy3d_render_props(scene, (0, 110, 250), "anatomy3d/test/clip.mp4", anchors)
    assert [(s.fromFrame, s.tier) for s in props.zoomSteps] == [
        (0, "Cơ thể"),
        (110, "Gan"),
        (149, "Tiểu thùy gan"),
        (298, "Gan"),
    ]
