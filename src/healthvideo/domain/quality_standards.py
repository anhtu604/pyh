"""Versioned R5 data contract. Resolution, measurement and review runtime live elsewhere.

Frame intervals are half-open and scene-relative on resolved shots/actions/windows;
report source intervals are composition-relative. No clinical values live here.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)

if TYPE_CHECKING:
    from healthvideo.domain.script import Script
    from healthvideo.domain.storyboard import Scene, Storyboard

QualityProfile = Literal["r5_v1"]
R5_STANDARD_NAME = "pyh_r5_quality_v1"
D1_MAX_TEXT_PERCENT = 15
D1_MAX_TEXT_SECONDS = 6
D2_STORY_MEDIAN_SECONDS = (2.5, 3.5)
D2_STORY_P90_MAX_SECONDS = 8
D2_MECHANISM_MEDIAN_SECONDS = (8, 20)
D2_ACTION_STEP_SECONDS = (3, 6)
D2_LONG_SHOT_SECONDS = 20
D2_LONG_SHOT_MIN_STEPS = 3
D2_HARD_EXPERIMENTAL = True
D3_MISSING_UPDATE_POLICY = "disclose_latest_source_and_search_date_without_inventing_update"
D4_SCRIPT_REVIEW_ROUNDS = 2
D4_VISUAL_REVIEW_ROUNDS = 3
D4_PRODUCT_REVIEW_ROUNDS = 3
D4_EXHAUSTED_POLICY = "stop_and_present_to_doctor"
R5_MAX_SIMULTANEOUS_LABELS = 2
R5_MAX_LABEL_WORDS = 3
R5_MAX_TAKEAWAY_WORDS = 8
R5_MAX_ASSET_SCENES = 3
R5_MAX_STORYSHOT_SHARE = 0.5

_PLACEHOLDER_ACTOR_RE = re.compile(r"^khung_hinh_[a-z0-9_]+$", re.IGNORECASE)
_PLACEHOLDER_COMPARTMENT_RE = re.compile(r"^canh_s\d+(?:_\d+)*$", re.IGNORECASE)
_PLACEHOLDER_CHANGE_RE = re.compile(r"^(?:chuyen_nhip(?:_y)?_\d+|hien_the_chot_(?:\d+|ngan))$", re.IGNORECASE)
_PLACEHOLDER_OUTCOME_RE = re.compile(r"^lam_ro_(?:y_chinh|cau_chot|thong_diep_chinh|noi_dung)(?:_\d+)?$", re.IGNORECASE)
_INTERNAL_CODE_RE = re.compile(r"(?<![A-Za-zÀ-ỹ0-9])(?:SH|Q|C|S|N)\d+(?![A-Za-zÀ-ỹ0-9])")
_ARABIC_NUM_RE = re.compile(r"(?<![0-9])\d+(?:[.,]\d+)?(?![0-9])")
_VI_WORD_RUN_RE = re.compile(r"[a-zA-ZÀ-ỹ]+(?:\s+[a-zA-ZÀ-ỹ]+)*")
_VI_YEAR_CONTEXT_RE = re.compile(r"\bnăm\s+(?:\d{4}|nay|ngoái|trước|sau|tới|đó|ấy|nào)\b", re.IGNORECASE)
_VI_UNITS: dict[str, int] = {
    "không": 0, "một": 1, "mốt": 1, "hai": 2, "ba": 3,
    "bốn": 4, "tư": 4, "năm": 5, "lăm": 5, "nhăm": 5,
    "sáu": 6, "bảy": 7, "bẩy": 7, "tám": 8, "chín": 9,
}
_VI_NUM_TOKENS = frozenset(_VI_UNITS) | {"mười", "mươi", "chục", "trăm", "nghìn", "ngàn", "linh", "lẻ"}

_TOKEN_RE = re.compile(r"[0-9a-zA-ZÀ-ỹβ]+")

_GENERIC_ANATOMY_LABELS = frozenset({
    "máu", "mạch máu", "dòng máu", "xương", "lớp cơ", "tế bào", "niêm mạc",
})

_ANATOMY_DOMAINS: dict[str, dict[str, Any]] = {
    "esophagus": {
        "keys_3d": frozenset({
            "esophagus",
            "esophagus_narrow_upper",
            "esophagus_narrow_aortic",
            "esophagus_narrow_lower",
            "trachea",
            "left_main_bronchus",
        }),
        "subjects_2d": frozenset({
            "esophagus_aortic_arch_impaction",
            "esophagus_food_bolus",
            "esophagus_wall_penetration",
            "esophagus_transverse_impaction",
        }),
        "keywords": (
            "thực quản", "họng", "nuốt", "xương cá", "hóc xương", "mũi xương",
            "đường ăn", "khí quản", "phế quản", "chỗ hẹp", "động mạch chủ",
            "lồng ngực", "nắm cơm", "miếng cơm", "cắm sâu", "thủng",
        ),
    },
    "gout_urate": {
        "keys_3d": frozenset(),
        "subjects_2d": frozenset({
            "joint_fluid_urate_to_inflammation",
            "gout_foot_overview",
            "urate_crystal_close_up",
            "urate_deposition",
        }),
        "keywords": (
            "gout", "gút", "urat", "axit uric", "acid uric", "tinh thể",
            "khớp", "sụn", "hoạt dịch", "bàn chân", "ngón chân",
        ),
    },
    "inflammasome_gout": {
        "keys_3d": frozenset(),
        "subjects_2d": frozenset({"immune_cell_alarm"}),
        "keywords": (
            "đại thực bào", "nlrp3", "il 1", "il1", "trung tính", "viêm khớp",
            "tinh thể", "gout", "gút", "urat", "báo động miễn dịch", "phản ứng viêm",
        ),
    },
    "liver": {
        "keys_3d": frozenset({
            "liver", "gallbladder", "portal_vein", "portal_vein_tree",
            "hepatic_veins", "hepatic_artery", "hepatic_lobule",
            "micro_hepatocyte", "micro_sinusoid", "micro_central_vein",
        }),
        "subjects_2d": frozenset({
            "hepatocyte_sinusoid_unit",
            "hepatic_synthesis_and_bile",
            "hepatic_toxic_injury",
            "hepatic_fibrosis_section",
            "alt_ast_tissue_distribution",
        }),
        "keywords": (
            "gan", "mật", "men gan", "alt", "ast", "tĩnh mạch cửa",
            "tiểu thùy", "nhu mô", "xơ gan", "mỡ gan", "tế bào gan",
            "đường mật", "ty thể",
        ),
    },
    "kidney_oxalate": {
        "keys_3d": frozenset({
            "kidney_left", "kidney_right", "renal_pelvis", "ureter",
            "renal_artery_left", "renal_artery_right", "renal_vein_left",
            "renal_vein_right", "kidney_cortex_l", "kidney_cortex_r",
            "kidney_pyramid_l", "kidney_pyramid_r", "kidney_pelvis_l",
            "kidney_pelvis_r",
        }),
        "subjects_2d": frozenset({
            "renal_tubule_oxalate",
            "vitamin_c_transport",
            "vitamin_c_oxalate_pathway",
            "calcium_oxalate_crystal",
        }),
        "keywords": (
            "thận", "niệu quản", "bể thận", "ống thận", "nước tiểu", "sỏi",
            "oxalat", "vitamin c", "svct1", "lọc máu", "dịch lọc", "canxi",
        ),
    },
    "intestine": {
        "keys_3d": frozenset(),
        "subjects_2d": frozenset({"intestinal_vitamin_c_absorption"}),
        "keywords": ("ruột", "hấp thu", "tiêu hóa", "vitamin c", "lòng ruột"),
    },
    "muscle_tumor": {
        "keys_3d": frozenset({
            "biceps_brachii", "brachialis", "triceps_brachii", "deltoid",
            "rectus_femoris", "vastus_lateralis", "vastus_medialis",
            "gastrocnemius", "soleus", "tibialis_anterior", "muscle_fascicle",
            "muscle_cut", "biceps_r", "biceps_l", "calf_l", "calf_r",
        }),
        "subjects_2d": frozenset({
            "muscle_tumor_amino_acid_balance",
            "muscle_protein_turnover",
            "tumor_protein_uptake",
            "muscle_wasting_section",
        }),
        "keywords": (
            "khối cơ", "sức cơ", "mất cơ", "teo cơ", "mô cơ", "cơ bắp", "bắp cơ",
            "bắp tay", "bắp chân", "cơ xương", "sợi cơ", "bắp", "khối u", "ung thư",
            "axit amin", "đạm", "protein", "glycogen", "suy mòn",
        ),
    },
    "heart": {
        "keys_3d": frozenset({"heart"}),
        "subjects_2d": frozenset(),
        "keywords": (
            "tim", "tâm nhĩ", "tâm thất", "mạch vành", "nhịp tim",
            "bơm máu", "huyết áp", "tuần hoàn",
        ),
    },
    "skin": {
        "keys_3d": frozenset(),
        "subjects_2d": frozenset({"skin_barrier_cross_section"}),
        "keywords": (
            "da lành", "xuyên da", "xuyên qua da", "hàng rào da", "mặt da",
            "lớp ngoài của da", "biểu bì", "trung bì", "hạ bì", "kim tiêm",
            "đầu kim", "vết kim", "vết đâm", "bao rách", "rách bao",
        ),
    },
    "cd4_hiv": {
        "keys_3d": frozenset(),
        "subjects_2d": frozenset(),
        "keywords": (
            "t cd4", "tế bào cd4", "tế bào t", "hiv", "pep", "arv",
            "tích hợp dna", "sao chép ngược", "vi rút",
        ),
    },
}

_SUBJECT_TO_DOMAIN: dict[str, str] = {
    subject: domain
    for domain, cfg in _ANATOMY_DOMAINS.items()
    for subject in cfg["subjects_2d"]
}

_KEY_3D_TO_DOMAIN: dict[str, str] = {
    key: domain
    for domain, cfg in _ANATOMY_DOMAINS.items()
    for key in cfg["keys_3d"]
}


def _norm_text(s: str | None) -> str:
    return " ".join(_TOKEN_RE.findall((s or "").casefold()))


def _normalize_number_token(raw: str) -> str:
    normalized = raw.replace(",", ".")
    if "." in normalized:
        normalized = normalized.rstrip("0").rstrip(".")
    if normalized.isdigit():
        return str(int(normalized))
    return normalized


def _parse_vi_number_phrase(tokens: list[str]) -> int | None:
    total = 0
    current = 0
    saw_value = False
    for tok in tokens:
        if tok in {"linh", "lẻ"}:
            continue
        if tok in _VI_UNITS:
            val = _VI_UNITS[tok]
            if val < 10 and (
                (current and current < 100 and current % 10 == 0)
                or (current and current % 100 == 0)
                or (current >= 1000 and current % 1000 == 0)
            ):
                current += val
            else:
                current = current * 10 + val if (saw_value and current < 10) else current + val
            saw_value = True
        elif tok == "mười":
            current = current + 10 if current else 10
            saw_value = True
        elif tok in {"mươi", "chục"}:
            current = (current * 10) if current else 10
            saw_value = True
        elif tok == "trăm":
            current = (current * 100) if current else 100
            saw_value = True
        elif tok in {"nghìn", "ngàn"}:
            total += (current or 1) * 1000
            current = 0
            saw_value = True
        else:
            return None
    return total + current if saw_value else None


def _extract_numeric_tokens(text: str | None) -> set[str]:
    """Extract normalized Arabic digits and Vietnamese spoken numbers from text."""
    raw = text or ""
    if not raw.strip():
        return set()
    numbers = {_normalize_number_token(m.group(0)) for m in _ARABIC_NUM_RE.finditer(raw)}
    cleaned = _VI_YEAR_CONTEXT_RE.sub(" ", raw)
    for run in _VI_WORD_RUN_RE.finditer(cleaned):
        words = run.group(0).casefold().split()
        idx = 0
        while idx < len(words):
            if words[idx] not in _VI_NUM_TOKENS or words[idx] in {"linh", "lẻ"}:
                idx += 1
                continue
            end = idx + 1
            while end < len(words) and words[end] in _VI_NUM_TOKENS:
                end += 1
            phrase = words[idx:end]
            # Standalone connector tokens without a preceding unit/scale are ignored.
            val = _parse_vi_number_phrase(phrase)
            if val is not None:
                numbers.add(str(val))
            idx = end
    return numbers


def _placeholder_action_fields(action: R5Action) -> list[str]:
    bad: list[str] = []
    if _PLACEHOLDER_ACTOR_RE.match(action.actor.strip()):
        bad.append(f"actor={action.actor!r}")
    if _PLACEHOLDER_COMPARTMENT_RE.match(action.compartment.strip()):
        bad.append(f"compartment={action.compartment!r}")
    if _PLACEHOLDER_CHANGE_RE.match(action.change.strip()):
        bad.append(f"change={action.change!r}")
    if _PLACEHOLDER_OUTCOME_RE.match(action.outcome.strip()):
        bad.append(f"outcome={action.outcome!r}")
    return bad


def scene_r5_shot_findings(scene: Scene) -> list[dict[str, Any]]:
    """Return R5 shot-level findings for placeholder actions, internal codes, and data-less ReferenceDistribution.

    ReferenceDistribution criterion: valid only when ``scene.narration`` contains at least one
    numeric datum/threshold (Arabic digit or Vietnamese spoken number) AND at least one
    ``text_window`` of that shot contains a matching normalized numeric token.
    """
    if scene.visual == "anatomy_3d" or not scene.shots:
        return []
    findings: list[dict[str, Any]] = []
    narration_nums = _extract_numeric_tokens(scene.narration)
    for shot in scene.shots:
        placeholder_hits: list[str] = []
        for action in shot.actions:
            placeholder_hits.extend(_placeholder_action_fields(action))
        if placeholder_hits:
            bad = ", ".join(dict.fromkeys(placeholder_hits))
            findings.append({
                "scenes": [scene.id],
                "shot": shot.id,
                "rule": "r5.placeholder_action",
                "message": (
                    f"action giữ chỗ máy sinh ({bad}); thay bằng chủ thể, vùng/bộ phận, "
                    f"biến đổi và kết quả hình ảnh cụ thể bám sát lời đọc cảnh {scene.id}"
                ),
            })
        for window in shot.text_windows:
            codes = list(dict.fromkeys(_INTERNAL_CODE_RE.findall(window.text)))
            if codes:
                code_str = ", ".join(codes)
                findings.append({
                    "scenes": [scene.id],
                    "shot": shot.id,
                    "rule": "r5.internal_code_text",
                    "message": (
                        f"text_window '{window.text}' lộ mã nội bộ ({code_str}); "
                        "bỏ mã nội bộ khỏi chữ trên màn hình và viết nhãn tiếng Việt tự nhiên "
                        "cho người xem (không ghi Q/C/S/N/SH)"
                    ),
                })
        if shot.component == "ReferenceDistribution":
            window_nums: set[str] = set()
            for window in shot.text_windows:
                window_nums.update(_extract_numeric_tokens(window.text))
            if not (narration_nums & window_nums):
                findings.append({
                    "scenes": [scene.id],
                    "shot": shot.id,
                    "rule": "component.ReferenceDistribution.reference_data",
                    "message": (
                        "ReferenceDistribution requires số liệu phân bố/ngưỡng tham chiếu trong "
                        "lời đọc cảnh khớp với nhãn số trong text_windows (chữ số hoặc số đọc thành chữ); "
                        "nếu cảnh chỉ đổi chữ/kể chuyện, đổi sang TakeawayCard (câu chốt/câu hỏi), "
                        "StoryShot (kể chuyện có hình minh họa) hoặc ScaleChain (chuỗi cơ chế)"
                    ),
                })
    return findings


def _has_kw(norm_text: str, kw: str) -> bool:
    return bool(norm_text and kw) and f" {kw} " in f" {norm_text} "


def _narration_domains(norm_text: str) -> set[str]:
    if not norm_text:
        return set()
    padded = f" {norm_text} "
    return {
        domain
        for domain, cfg in _ANATOMY_DOMAINS.items()
        if any(f" {kw} " in padded for kw in cfg["keywords"])
    }


def anatomy_subject_candidates(narration: str) -> set[str]:
    """Return subjects in the anatomy domains named by the narration."""
    return {
        subject for domain in _narration_domains(_norm_text(narration))
        for subject in _ANATOMY_DOMAINS[domain]["subjects_2d"]
    }


@lru_cache(maxsize=8)
def _cached_library_labels(
    resolved_repo: Path,
    mtime_ns: int,
) -> tuple[tuple[str, str, frozenset[str], frozenset[str]], ...]:
    """Return (subject, domain, all_labels, distinctive_labels) for registered presets."""
    from healthvideo.visuals.anatomy_library import load_library

    lib = load_library(resolved_repo)
    entries: list[tuple[str, str, frozenset[str], frozenset[str]]] = []
    for subj, info in lib.items():
        dom = _SUBJECT_TO_DOMAIN.get(subj)
        if dom is None:
            continue
        labels = {
            norm
            for entry in info.get("labels", {}).values()
            if isinstance(entry, dict) and (norm := _norm_text(entry.get("text")))
        }
        all_labels = frozenset(labels)
        distinctive = frozenset(labels - _GENERIC_ANATOMY_LABELS)
        entries.append((subj, dom, all_labels, distinctive))
    return tuple(entries)


def _library_label_entries(
    repo: Path | None,
) -> tuple[tuple[str, str, frozenset[str], frozenset[str]], ...]:
    from healthvideo.visuals.anatomy_library import LIBRARY_PATH

    target_repo = (Path(__file__).resolve().parents[3] if repo is None else repo).resolve()
    try:
        mtime_ns = (target_repo / LIBRARY_PATH).stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    return _cached_library_labels(target_repo, mtime_ns)


def _anatomy3d_topic_findings(
    scene: Scene,
    narration_norm: str,
    narration_domains: set[str],
    preset_entries: tuple[tuple[str, str, frozenset[str], frozenset[str]], ...],
) -> list[dict[str, Any]]:
    from healthvideo.domain.storyboard import Anatomy3DSpec

    spec = scene.anatomy3d
    if not isinstance(spec, Anatomy3DSpec):
        return []

    findings: list[dict[str, Any]] = []
    spec_label_pairs = [(lb.text, _norm_text(lb.text)) for lb in spec.labels]
    spec_label_norms = {norm for _, norm in spec_label_pairs if norm}

    if spec_label_norms:
        distinctive_owners: dict[str, list[tuple[str, str]]] = {}
        for subj, dom, _all_labels, distinctive in preset_entries:
            for lbl in distinctive:
                distinctive_owners.setdefault(lbl, []).append((subj, dom))

        label_mismatches_by_dom: dict[str, tuple[list[str], set[str]]] = {}
        for raw_text, lb_norm in spec_label_pairs:
            if not lb_norm or lb_norm in _GENERIC_ANATOMY_LABELS:
                continue
            owners = distinctive_owners.get(lb_norm, [])
            if (
                owners
                and not _has_kw(narration_norm, lb_norm)
                and all(dom not in narration_domains for _, dom in owners)
            ):
                for subj, dom in owners:
                    bad_texts, bad_subjs = label_mismatches_by_dom.setdefault(dom, ([], set()))
                    if raw_text not in bad_texts:
                        bad_texts.append(raw_text)
                    bad_subjs.add(subj)

        for subj, dom, all_labels, distinctive in preset_entries:
            if dom in narration_domains:
                continue
            common = spec_label_norms & all_labels
            if len(common) >= 2 and not any(_has_kw(narration_norm, dl) for dl in distinctive):
                bad_texts, bad_subjs = label_mismatches_by_dom.setdefault(dom, ([], set()))
                for raw_text, lb_norm in spec_label_pairs:
                    if lb_norm in common and raw_text not in bad_texts:
                        bad_texts.append(raw_text)
                bad_subjs.add(subj)

        for dom, (bad_texts, bad_subjs) in label_mismatches_by_dom.items():
            subjs_text = ", ".join(sorted(bad_subjs))
            labels_text = ", ".join(bad_texts)
            findings.append({
                "scenes": [scene.id],
                "shot": None,
                "rule": "anatomy3d.topic_mismatch",
                "message": (
                    f"nhãn anatomy3d [{labels_text}] thuộc preset [{subjs_text}] "
                    f"(nhóm '{dom}') nhưng không khớp chủ đề lời đọc cảnh {scene.id}"
                ),
            })

    referenced_keys = dict.fromkeys([
        *spec.organs,
        *(flow.vessel for flow in spec.flows),
        *(beat.histology for beat in spec.beats if beat.histology is not None),
        *(label.anchor for label in spec.labels),
    ])
    domain_keys: dict[str, list[str]] = {}
    for key in referenced_keys:
        dom = _KEY_3D_TO_DOMAIN.get(key)
        if dom is not None:
            domain_keys.setdefault(dom, []).append(key)

    any_spec_label_spoken = any(
        _has_kw(narration_norm, norm) for _, norm in spec_label_pairs if norm
    )
    for dom, keys in domain_keys.items():
        if dom in narration_domains:
            continue
        other_domains = narration_domains - {dom}
        if other_domains or (spec.labels and not any_spec_label_spoken):
            keys_text = ", ".join(keys)
            findings.append({
                "scenes": [scene.id],
                "shot": None,
                "rule": "anatomy3d.topic_mismatch",
                "message": (
                    f"cảnh {scene.id} dùng khóa anatomy3d [{keys_text}] "
                    f"(nhóm '{dom}') không khớp chủ đề lời đọc"
                ),
            })

    return findings


def _anatomy2d_topic_findings(
    scene: Scene,
    narration_norm: str,
    narration_domains: set[str],
    preset_entries: tuple[tuple[str, str, frozenset[str], frozenset[str]], ...],
) -> list[dict[str, Any]]:
    if scene.anatomy is None:
        return []
    subj = scene.anatomy.subject
    dom = _SUBJECT_TO_DOMAIN.get(subj)
    if dom is None or dom in narration_domains:
        return []
    distinctive = next(
        (d for entry_subj, _entry_dom, _all, d in preset_entries if entry_subj == subj),
        frozenset(),
    )
    if not distinctive:
        return []
    if any(_has_kw(narration_norm, dl) for dl in distinctive):
        return []
    if not (narration_domains - {dom}):
        return []
    return [{
        "scenes": [scene.id],
        "shot": None,
        "rule": "anatomy.topic_mismatch",
        "message": (
            f"cảnh {scene.id} dùng chủ thể giải phẫu '{subj}' "
            f"(nhóm '{dom}') không khớp chủ đề lời đọc"
        ),
    }]


def scene_anatomy_topic_findings(
    scene: Scene,
    *,
    repo: Path | None = None,
    include_2d: bool = True,
) -> list[dict[str, Any]]:
    """Return topic-coherence findings when scene anatomy presets or labels contradict narration."""
    if not (scene.narration or "").strip():
        return []
    from healthvideo.domain.storyboard import Anatomy3DSpec

    is_3d = scene.visual == "anatomy_3d" and isinstance(scene.anatomy3d, Anatomy3DSpec)
    is_2d = include_2d and scene.anatomy is not None
    if not is_3d and not is_2d:
        return []
    narration_norm = _norm_text(scene.narration)
    if not narration_norm:
        return []
    narration_domains = _narration_domains(narration_norm)
    preset_entries = _library_label_entries(repo)
    findings: list[dict[str, Any]] = []
    if is_3d:
        findings.extend(
            _anatomy3d_topic_findings(scene, narration_norm, narration_domains, preset_entries)
        )
    if is_2d:
        findings.extend(
            _anatomy2d_topic_findings(scene, narration_norm, narration_domains, preset_entries)
        )
    return findings


def validate_scene_anatomy_topic(
    scene: Scene,
    *,
    repo: Path | None = None,
    include_2d: bool = True,
) -> None:
    """Raise ValueError when a scene's anatomy preset or labels contradict its narration."""
    findings = scene_anatomy_topic_findings(scene, repo=repo, include_2d=include_2d)
    if findings:
        raise ValueError("\n".join(f"Scene {scene.id}: {f['message']}" for f in findings))


def anatomy_topic_mismatch_findings(
    board: Storyboard,
    *,
    repo: Path | None = None,
    include_2d: bool = True,
) -> list[dict[str, Any]]:
    """Collect anatomy topic-coherence findings across all scenes in a storyboard."""
    findings: list[dict[str, Any]] = []
    for scene in board.scenes:
        findings.extend(scene_anatomy_topic_findings(scene, repo=repo, include_2d=include_2d))
    return findings


def r5_standard_snapshot() -> dict[str, object]:
    """Copy the complete versioned thresholds into a newly opted-in revision."""
    return {
        "name": R5_STANDARD_NAME, "profile": "r5_v1",
        "D1": {"max_text_percent": D1_MAX_TEXT_PERCENT, "max_text_seconds": D1_MAX_TEXT_SECONDS},
        "D2": {
            "story_median_seconds": list(D2_STORY_MEDIAN_SECONDS),
            "story_p90_max_seconds": D2_STORY_P90_MAX_SECONDS,
            "mechanism_median_seconds": list(D2_MECHANISM_MEDIAN_SECONDS),
            "action_step_seconds": list(D2_ACTION_STEP_SECONDS),
            "long_shot_seconds": D2_LONG_SHOT_SECONDS,
            "long_shot_min_steps": D2_LONG_SHOT_MIN_STEPS,
            "hard_experimental": D2_HARD_EXPERIMENTAL,
        },
        "D3": {"missing_update_policy": D3_MISSING_UPDATE_POLICY},
        "D4": {"script_review_rounds": D4_SCRIPT_REVIEW_ROUNDS,
               "visual_review_rounds": D4_VISUAL_REVIEW_ROUNDS,
               "product_review_rounds": D4_PRODUCT_REVIEW_ROUNDS,
               "exhausted_policy": D4_EXHAUSTED_POLICY},
    }

# IDs reserved for R5.3.5/.6/.7, never module names or executable paths.
R5Component = Literal[
    "ScaleChain", "ZoomChain", "TakeawayCard", "VnLabSheet",
    "ReferenceDistribution", "CreditCard", "R5LiverLeakSignature", "StoryShot",
]
R5_COMPONENT_IDS = (
    "ScaleChain", "ZoomChain", "TakeawayCard", "VnLabSheet",
    "ReferenceDistribution", "CreditCard", "R5LiverLeakSignature", "StoryShot",
)
ShotKind = Literal["story", "mechanism", "recap", "credit"]
TextKind = Literal[
    "question", "takeaway", "worksheet", "source_card", "table", "lab_sheet",
    "text_tree", "credit", "label", "scale_bar",
]
Nonblank = Annotated[str, Field(pattern=r"\S")]
Frame = Annotated[int, Field(strict=True, ge=0)]


class R5Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class R5Question(R5Model):
    id: Nonblank
    text: Nonblank
    hook_line_id: Nonblank
    answer_line_ids: tuple[Nonblank, ...] = Field(min_length=1)


class R5Block(R5Model):
    id: Nonblank
    line_ids: tuple[Nonblank, ...] = Field(min_length=1)
    question_ids: tuple[Nonblank, ...] = Field(min_length=1)
    takeaway_line_id: Nonblank
    professional_update: StrictBool

    @model_validator(mode="after")
    def takeaway_in_block(self) -> R5Block:
        if self.takeaway_line_id not in self.line_ids:
            raise ValueError("takeaway_line_id must belong to block line_ids")
        return self


class R5Contract(R5Model):
    questions: tuple[R5Question, ...] = Field(min_length=2, max_length=4)
    blocks: tuple[R5Block, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def references(self) -> R5Contract:
        ids = {q.id for q in self.questions}
        if len(ids) != len(self.questions) or len({b.id for b in self.blocks}) != len(self.blocks):
            raise ValueError("duplicate question or block ID")
        served = {q for block in self.blocks for q in block.question_ids}
        if served != ids:
            raise ValueError("blocks must serve exactly the declared question IDs")
        if not any(block.professional_update for block in self.blocks):
            raise ValueError("at least one professional_update block is required")
        return self


class R5Anchor(R5Model):
    kind: Literal["scene_start", "scene_end", "phrase"]
    line_id: Nonblank | None = None
    phrase: Nonblank | None = None

    @model_validator(mode="after")
    def phrase_fields(self) -> R5Anchor:
        if self.kind == "phrase":
            if self.line_id is None or self.phrase is None:
                raise ValueError("phrase anchor requires line_id and phrase")
        elif self.line_id is not None or self.phrase is not None:
            raise ValueError("scene boundary forbids line_id and phrase")
        return self


class R5Action(R5Model):
    actor: Nonblank
    compartment: Nonblank
    change: Nonblank
    outcome: Nonblank
    start: R5Anchor
    end: R5Anchor


class R5TextWindow(R5Model):
    kind: TextKind
    text: Nonblank
    start: R5Anchor
    end: R5Anchor
    claim_ids: tuple[Nonblank, ...] = ()
    exception_reason: Nonblank | None = None

    @field_validator("text")
    @classmethod
    def no_tab_layout(cls, value: str) -> str:
        if "\t" in value:
            raise ValueError("R5 text forbids tab layout")
        return value


class R5Shot(R5Model):
    id: Nonblank
    kind: ShotKind
    tier: Nonblank | None
    component: R5Component
    asset_paths: tuple[Nonblank, ...]
    question_ids: tuple[Nonblank, ...]
    start: R5Anchor
    end: R5Anchor
    actions: tuple[R5Action, ...]
    text_windows: tuple[R5TextWindow, ...]
    long_shot_reason: Nonblank | None = None

    @field_validator("asset_paths")
    @classmethod
    def safe_paths(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for value in values:
            path = PurePosixPath(value)
            if (not path.parts or path.is_absolute() or ".." in path.parts
                    or "\\" in value or ":" in value or any(c.isspace() for c in value)):
                raise ValueError("asset_paths must be relative POSIX manifest paths")
        if len(set(values)) != len(values):
            raise ValueError("duplicate asset path")
        return values


class FrameInterval(R5Model):
    start_frame: Frame
    end_frame: Frame

    @model_validator(mode="after")
    def positive_interval(self) -> FrameInterval:
        if self.end_frame <= self.start_frame:
            raise ValueError("end_frame must follow start_frame")
        return self


class ResolvedR5Action(FrameInterval):
    actor: Nonblank
    compartment: Nonblank
    change: Nonblank
    outcome: Nonblank


class ResolvedR5TextWindow(FrameInterval):
    kind: TextKind
    text: Nonblank
    claim_ids: tuple[Nonblank, ...] = ()
    exception_reason: Nonblank | None = None

    _no_tab_layout = field_validator("text")(R5TextWindow.no_tab_layout.__func__)


class ResolvedR5Shot(FrameInterval):
    id: Nonblank
    kind: ShotKind
    tier: Nonblank | None
    component: R5Component
    asset_paths: tuple[Nonblank, ...]
    question_ids: tuple[Nonblank, ...]
    actions: tuple[ResolvedR5Action, ...]
    text_windows: tuple[ResolvedR5TextWindow, ...]
    long_shot_reason: Nonblank | None = None

    _safe_paths = field_validator("asset_paths")(R5Shot.safe_paths.__func__)

    @model_validator(mode="after")
    def contained_intervals(self) -> ResolvedR5Shot:
        for interval in (*self.actions, *self.text_windows):
            if interval.start_frame < self.start_frame or interval.end_frame > self.end_frame:
                raise ValueError("action/text interval must be contained in shot")
        return self


class ShotStatistics(R5Model):
    count: Frame
    median_seconds: float | None = Field(strict=True, ge=0, allow_inf_nan=False)
    p90_seconds: float | None = Field(strict=True, ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def empty_is_na(self) -> ShotStatistics:
        if ((self.count == 0) != (self.median_seconds is None)
                or (self.count == 0) != (self.p90_seconds is None)):
            raise ValueError("empty shot groups require N/A statistics")
        return self


class QualitySourceInterval(FrameInterval):
    scene_id: Nonblank
    shot_id: Nonblank
    kind: TextKind


class QualityShotInterval(FrameInterval):
    scene_id: Nonblank
    shot_id: Nonblank
    kind: ShotKind


class QualityReport(R5Model):
    standard: Literal["pyh_r5_quality_v1"] = R5_STANDARD_NAME
    quality_profile: QualityProfile = "r5_v1"
    estimated: StrictBool
    fps: Literal[30] = 30
    denominator_frames: Annotated[int, Field(strict=True, gt=0)]
    numerator_frames: Frame
    shot_intervals: tuple[QualityShotInterval, ...]
    source_intervals: tuple[QualitySourceInterval, ...]
    text_union_intervals: tuple[FrameInterval, ...]
    story: ShotStatistics
    mechanism: ShotStatistics
    manual_review: Literal["pending", "passed", "failed"] = "pending"
    issues: tuple[str, ...] = ()
    runtime_findings: tuple[dict, ...] = Field(default=(), exclude=True, repr=False)

    @model_validator(mode="after")
    def report_bounds(self) -> QualityReport:
        if self.numerator_frames > self.denominator_frames:
            raise ValueError("numerator exceeds denominator")
        intervals = (*self.shot_intervals, *self.source_intervals, *self.text_union_intervals)
        if any(i.end_frame > self.denominator_frames for i in intervals):
            raise ValueError("report interval exceeds composition")
        if any(b.start_frame <= a.end_frame
               for a, b in zip(self.text_union_intervals, self.text_union_intervals[1:])):
            raise ValueError("text union intervals must be ordered and merged")
        if sum(i.end_frame - i.start_frame for i in self.text_union_intervals) != self.numerator_frames:
            raise ValueError("text union does not match numerator")
        return self


def validate_r5_contract(
    board: Storyboard,
    script: Script,
    *,
    check_visual_variety: bool = False,
) -> None:
    """Validate ID/phrase mapping, never judge medical meaning or mutate the script.

    Manifest membership and aligned anchor resolution belong to later integration.
    """
    from healthvideo.domain.long_form import long_form_script, long_form_storyboard

    if board.quality_profile is not None:
        # Clip-only scenes are filtered below, yet Remotion renders them too (TakeawayCard.tsx).
        # Report every affected shot so one rework round can address them all.
        too_long = []
        component_issues = []
        component_findings = []
        repo = Path(__file__).resolve().parents[3]
        long_form_ids = {
            s.id
            for s in long_form_storyboard(board).scenes
            if s.clip_only is None and s.visual != "brand_outro"
        }
        subject_cues: dict[str, tuple[str, ...]] = {}
        # Map asset_path -> [(scene_id, first_shot_id, scene_start, scene_end)] in scene order.
        asset_scenes: dict[str, list[tuple[str, str, int, int]]] = {}
        storyshot_count = 0
        non_card_shot_count = 0
        # Map scene_id -> (storyshot_count, first_storyshot_id, scene_start, scene_end, order_idx).
        storyshot_by_scene: dict[str, tuple[int, str, int, int, int]] = {}
        for scene_idx, scene in enumerate(board.scenes):
            is_main_content_scene = scene.id in long_form_ids
            for finding in scene_anatomy_topic_findings(scene, repo=repo):
                component_findings.append(finding)
                component_issues.append(
                    f"Scene {scene.id} shot * frame [{scene.start_frame},{scene.start_frame + scene.duration_frames}): "
                    f"{finding['message']}; owner=storyboard_director"
                )
            if scene.visual == "anatomy_3d":
                # The rendered clip contributes one non-card visual to the variety check.
                non_card_shot_count += int(is_main_content_scene)
                continue
            has_mascot = any(asset.role == "mascot" for asset in scene.visual_assets)
            # VisualAssetRef enforces relative POSIX paths. Remotion also rejects
            # colons anywhere and whitespace in older scene asset references.
            has_scene_illustration = any(
                asset.role in {"whiteboard", "illustration"} and not re.search(r"[\s:]", asset.path)
                for asset in scene.visual_assets
            )
            # ScaleChain falls back to tiers from all resolved shots in this scene.
            has_tier = any(shot.tier for shot in scene.shots)
            scene_end = scene.start_frame + scene.duration_frames
            for finding in scene_r5_shot_findings(scene):
                component_findings.append(finding)
                component_issues.append(
                    f"Scene {scene.id} shot {finding['shot']} frame [{scene.start_frame},{scene_end}): "
                    f"{finding['message']}; owner=storyboard_director"
                )
            for shot in scene.shots:
                if is_main_content_scene:
                    for asset_path in shot.asset_paths:
                        entries = asset_scenes.setdefault(asset_path, [])
                        if not any(entry[0] == scene.id for entry in entries):
                            entries.append((scene.id, shot.id, scene.start_frame, scene_end))
                    if shot.component not in {"TakeawayCard", "CreditCard"}:
                        non_card_shot_count += 1
                        if shot.component == "StoryShot":
                            storyshot_count += 1
                            prev = storyshot_by_scene.get(scene.id)
                            if prev is None:
                                storyshot_by_scene[scene.id] = (
                                    1, shot.id, scene.start_frame, scene_end, scene_idx,
                                )
                            else:
                                storyshot_by_scene[scene.id] = (
                                    prev[0] + 1, prev[1], prev[2], prev[3], prev[4],
                                )
                # Mirror R5ShotScene.tsx preconditions so the storyboard fails here, not in Remotion.
                kinds = {w.kind for w in shot.text_windows}
                where = f"Scene {scene.id} shot {shot.id}: {shot.component}"
                requirements = []
                if shot.component == "VnLabSheet":
                    if not kinds & {"lab_sheet", "table"}:
                        too_long.append(f"{where} requires a lab_sheet or table text_window")
                    elif any(
                        not window.text.split("|")[0].strip()
                        for window in shot.text_windows
                        if window.kind in {"lab_sheet", "table"}
                    ):
                        requirements.append(("analyte_label", "a non-empty analyte label before '|'"))
                if shot.component == "R5LiverLeakSignature" and len(shot.actions) < 3:
                    requirements.append(("action_count", "at least 3 actions"))
                if shot.component == "ZoomChain":
                    if not shot.tier:
                        requirements.append(("tier", "shot.tier"))
                    if not shot.asset_paths:
                        requirements.append(("asset_path", "at least one licensed asset_path"))
                    if "label" not in kinds and not shot.actions:
                        requirements.append(("landmark", "at least one label text_window or action positioning landmark"))
                if shot.component == "ScaleChain":
                    if not has_tier and not any(
                        part.strip()
                        for window in shot.text_windows if window.kind == "scale_bar"
                        for part in re.split(r"→|->", window.text)
                    ):
                        requirements.append(("tier_or_scale_bar", "a non-null tier or scale_bar text_window"))
                    if check_visual_variety and scene.anatomy is not None:
                        subject = scene.anatomy.subject
                        if subject not in subject_cues:
                            from healthvideo.visuals.anatomy_library import cue_actions

                            subject_cues[subject] = cue_actions(repo, subject)
                        valid_cues = subject_cues[subject]
                        invalid_actions = [
                            f"{action.change}/{action.outcome}"
                            for action in shot.actions
                            if action.change not in valid_cues and action.outcome not in valid_cues
                        ]
                        if invalid_actions:
                            valid_list = ", ".join(valid_cues)
                            bad_list = ", ".join(invalid_actions)
                            requirements.append((
                                "action_cue",
                                (
                                    f"action change or outcome in valid cues [{valid_list}] for {subject} "
                                    f"(invalid: {bad_list})"
                                ),
                            ))
                if shot.component == "TakeawayCard" and not kinds & {"takeaway", "question"}:
                    requirements.append(("takeaway_window", "a takeaway or question text_window"))
                for rule, requirement in requirements:
                    component_findings.append({'scenes': [scene.id], 'shot': shot.id,
                                               'rule': f'component.{shot.component}.{rule}',
                                               'message': f'{shot.component} requires {requirement}'})
                    # Shot anchors are unresolved here, so report the containing scene's frame span.
                    component_issues.append(
                        f"Scene {scene.id} shot {shot.id} frame [{scene.start_frame},{scene_end}): "
                        f"{shot.component} requires {requirement}; owner=storyboard_director"
                    )
                if shot.component == "StoryShot" and not (shot.asset_paths or has_mascot or has_scene_illustration):
                    too_long.append(f"{where} requires asset_paths or a scene mascot or illustration in visual_assets")
                if shot.component != "TakeawayCard":
                    continue
                for window in shot.text_windows:
                    words = len(window.text.split())
                    if window.kind in {"takeaway", "question"} and not 1 <= words <= R5_MAX_TAKEAWAY_WORDS:
                        too_long.append(f"Scene {scene.id} shot {shot.id}: TakeawayCard {window.kind} needs "
                                        f"1..{R5_MAX_TAKEAWAY_WORDS} words, got {words}")
        if check_visual_variety:
            for asset_path, entries in asset_scenes.items():
                if len(entries) > R5_MAX_ASSET_SCENES:
                    kept = ",".join(sid for sid, _, _, _ in entries[:R5_MAX_ASSET_SCENES])
                    for scene_id, shot_id, s_start, s_end in entries[R5_MAX_ASSET_SCENES:]:
                        message = (
                            f"dùng hình khác, hình '{asset_path}' đã dùng ở {kept} "
                            f"(tối đa {R5_MAX_ASSET_SCENES} cảnh)"
                        )
                        component_findings.append({
                            "scenes": [scene_id],
                            "shot": shot_id,
                            "rule": "visual.asset_reuse",
                            "message": message,
                        })
                        component_issues.append(
                            f"Scene {scene_id} shot {shot_id} frame [{s_start},{s_end}): "
                            f"{message}; owner=storyboard_director"
                        )
            if non_card_shot_count > 0:
                storyshot_share = storyshot_count / non_card_shot_count
                if storyshot_share > R5_MAX_STORYSHOT_SHARE:
                    max_allowed = int(non_card_shot_count * R5_MAX_STORYSHOT_SHARE)
                    needed = storyshot_count - max_allowed
                    ranked = sorted(
                        storyshot_by_scene.items(),
                        key=lambda item: (-item[1][0], item[1][4]),
                    )
                    covered = 0
                    for scene_id, (count, shot_id, s_start, s_end, _idx) in ranked:
                        message = (
                            f"đổi bớt StoryShot ({count} shot) sang component minh hoạ/cơ chế khác; "
                            f"tỷ lệ StoryShot {storyshot_count}/{non_card_shot_count} "
                            f"({storyshot_share:.1%}) vượt ngưỡng {R5_MAX_STORYSHOT_SHARE:.0%}"
                        )
                        component_findings.append({
                            "scenes": [scene_id],
                            "shot": shot_id,
                            "rule": "visual.storyshot_share",
                            "message": message,
                        })
                        component_issues.append(
                            f"Scene {scene_id} shot {shot_id} frame [{s_start},{s_end}): "
                            f"{message}; owner=storyboard_director"
                        )
                        covered += count
                        if covered >= needed:
                            break
        if component_issues:
            from healthvideo.workflows import incidents

            first = component_findings[0]
            raise incidents.validation_error(
                'storyboard_design', 'r5.presentation',
                incidents.Target(
                    file='storyboard/storyboard.yaml',
                    scene=first['scenes'][0] if first['scenes'] else None,
                    shot=first['shot'],
                ),
                "R5 storyboard contract failed:\n" + "\n".join(component_issues),
                details={'findings': component_findings},
            )
        if too_long:
            raise ValueError("\n".join(too_long))
    board = long_form_storyboard(board)
    script = long_form_script(script)
    if board.quality_profile is None:
        return
    if board.r5_contract is None:
        raise ValueError("r5_v1 requires r5_contract")
    lines = {line.id: line.text for line in script.lines}
    if len(lines) != len(script.lines):
        raise ValueError("duplicate script line ID")
    contract = board.r5_contract
    for question in contract.questions:
        for line_id in (question.hook_line_id, *question.answer_line_ids):
            if line_id not in lines:
                raise ValueError(f"question {question.id}: missing script line {line_id}")
        if " ".join(question.text.split()) not in " ".join(lines[question.hook_line_id].split()):
            raise ValueError(f"question {question.id}: text differs from hook line")
    for block in contract.blocks:
        for line_id in block.line_ids:
            if line_id not in lines:
                raise ValueError(f"block {block.id}: missing script line {line_id}")
    questions = {q.id for q in contract.questions}
    shot_ids: set[str] = set()
    for scene in board.scenes:
        if "\t" in (scene.on_screen_text or ""):
            raise ValueError(f"Scene {scene.id}: R5 forbids tab layout")
        if scene.script_line_id is not None and scene.script_line_id not in lines:
            raise ValueError(f"Scene {scene.id}: missing script line {scene.script_line_id}")
        if scene.visual == "anatomy_3d":
            continue
        for shot in scene.shots:
            if shot.id in shot_ids:
                raise ValueError(f"duplicate shot ID {shot.id}")
            shot_ids.add(shot.id)
            if not set(shot.question_ids) <= questions:
                raise ValueError(f"shot {shot.id}: unknown question ID")
            anchors = [shot.start, shot.end]
            for item in (*shot.actions, *shot.text_windows):
                anchors.extend((item.start, item.end))
            for anchor in anchors:
                if anchor.kind == "phrase":
                    if anchor.line_id not in lines:
                        raise ValueError(f"shot {shot.id}: missing script line {anchor.line_id}")
                    if anchor.phrase not in lines[anchor.line_id]:
                        raise ValueError(f"shot {shot.id}: phrase absent from script line")
