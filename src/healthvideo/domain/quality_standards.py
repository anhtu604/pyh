"""Versioned R5 data contract. Resolution, measurement and review runtime live elsewhere.

Frame intervals are half-open and scene-relative on resolved shots/actions/windows;
report source intervals are composition-relative. No clinical values live here.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)

from healthvideo.storage.files import sha256_file

if TYPE_CHECKING:
    from healthvideo.domain.asset_manifest import AssetManifest
    from healthvideo.domain.script import Script
    from healthvideo.domain.storyboard import Scene, Storyboard
    from healthvideo.render.input import RenderInput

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
R5_MAX_ILLUSTRATION_SCENES = 1
R5_MAX_STORYSHOT_SHARE = 0.5
R5_STORYSHOT_SHARE_RULE = "visual.storyshot_share"
_VISUAL_SOURCE_REPAIR = "Dùng StoryShot để hiện ảnh trong visual_assets của cảnh hoặc để hiện mascot"

_PLACEHOLDER_ACTOR_RE = re.compile(r"^khung_hinh_[a-z0-9_]+$", re.IGNORECASE)
_PLACEHOLDER_COMPARTMENT_RE = re.compile(r"^canh_s\d+(?:_\d+)*$", re.IGNORECASE)
_PLACEHOLDER_CHANGE_RE = re.compile(r"^(?:chuyen_nhip(?:_y)?_\d+|hien_the_chot_(?:\d+|ngan))$", re.IGNORECASE)
_PLACEHOLDER_OUTCOME_RE = re.compile(r"^lam_ro_(?:y_chinh|cau_chot|thong_diep_chinh|noi_dung)(?:_\d+)?$", re.IGNORECASE)
_INTERNAL_CODE_RE = re.compile(r"(?<![A-Za-zÀ-ỹ0-9])(?:SH|Q|C|S|N)\d+(?![A-Za-zÀ-ỹ0-9])")
_SNAKE_CASE_RE = re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b")
_SLUG_OR_FILENAME_RE = re.compile(
    r"(?:\b(?:servier|reactome|niaid|dbcls|hubmap|z-anatomy|bodyparts3d|pr\d+)-[A-Za-z0-9_-]+\b"
    r"|\b[A-Za-z0-9_-]+\.(?:png|svg|jpe?g|mp4|yaml|yml|json|tsx?|py|wav)\b"
    r"|\b(?=[a-z0-9-]*[a-z])[a-z0-9]+(?:-[a-z0-9]+){2,}\b)",
    re.IGNORECASE,
)
_INTERNAL_TIER_TOKENS = frozenset({
    "organ", "tissue", "cell", "cellular", "molecule", "molecular", "body", "whole_body",
    "pathology", "pathophysiology", "physiology", "clinical", "mechanism", "mechanism_chain",
    "overview", "detail", "deficit_risk", "energy_protein", "micro", "macro", "system",
    "histology", "anatomy", "outro", "hook", "recap", "intro", "summary", "credit",
    "update", "story", "label", "card", "chart", "stage", "layer", "section", "chapter",
    "scene", "shot", "slide", "panel", "widget", "banner", "footer", "header", "sidebar",
    "background", "foreground", "overlay", "placeholder", "default", "generic", "unknown",
    "none", "null", "debug", "temp", "hepatic", "renal", "muscle", "liver",
    "kidney", "tumor", "cancer", "vessel", "artery", "vein", "blood", "bone", "skin",
    "gut", "heart", "lung", "brain", "nerve", "joint", "cartilage", "esophagus", "trachea",
    "nutrition", "evidence", "trial", "meta", "study", "biochemical", "metabolic",
    "energy", "deficit", "risk",
})
_TIER_ONLY_TOKENS = frozenset({"test"})
_APPROVED_HYPHEN_TERMS = frozenset({
    "cc-by-sa", "cc-by-sa-4", "cc-by-4", "covid-19", "omega-3", "ace-step-1", "anti-hcv", "il-1-beta",
})

_DISTRIBUTION_MARKER_RE = re.compile(
    r"\b(?:phân\s+bố|phân\s+phối|khoảng\s+tham\s+chiếu|khoảng\s+bình\s+thường"
    r"|bách\s+phân\s+vị|percentile|đường\s+cong|95%|1/20|giới\s+hạn\s+trên"
    r"|uln|giá\s+trị\s+tham\s+chiếu|reference_band|upper_tail)\b",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"(?:\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b(?:ngày|tháng)\s+\d{1,2}\b|\b(?:19|20)\d{2}\b)",
    re.IGNORECASE,
)
_EFFECT_CI_RE = re.compile(
    r"(?:\b(?:rr|or|hr|ktc|ci)\b|\bdải\s+sai\s+số\b|\bvạch\s+cân\s+bằng\b"
    r"|\b2\s+phía\b|\bchưa\s+phân\s+định\b)",
    re.IGNORECASE,
)
_OVERLAP_REVIEW_RE = re.compile(
    r"\b(?:tổng\s+quan|trùng\s+nghiên\s+cứu|dùng\s+chung|cộng\s+dồn|2\s+thứ|1\s+bên)\b",
    re.IGNORECASE,
)
_NON_DIST_COUNT_RE = re.compile(
    r"(?:\b\d+\s*(?:nghiên\s+cứu|tổng\s+quan|thử\s+nghiệm|rct"
    r"|người(?!\s+khỏe)|bệnh\s+nhân|ca|nhóm|bên|thứ|phía|tuần|tháng|năm|chu\s+kỳ)\b"
    r"|\bđộ\s*\d+\b)",
    re.IGNORECASE,
)
_SINGLE_DOSE_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:g/kg|mg/kg|gam|mg|mcg|viên|kcal|calo)\b",
    re.IGNORECASE,
)

# Mirrors video/src/components/r5/ReferenceDistribution.tsx (selectReferenceDistributionMode).
ReferenceDistributionMode = Literal["forest_plot", "venn_overlap", "key_point_card", "distribution"]
_RD_FOREST_RR_RE = re.compile(r"\bRR\s*\d+(?:[,.]\d+)?", re.IGNORECASE)
_RD_FOREST_CI_RE = re.compile(
    r"(?:KTC|CI)\s*95%[^0-9]*\d+(?:[,.]\d+)?\s*[–-]\s*\d+(?:[,.]\d+)?",
    re.IGNORECASE,
)
_RD_VENN_OVERLAP_RE = re.compile(
    r"trùng\s+nghiên\s+cứu|không\s+cộng\s+dồn|dùng\s+chung.*nghiên\s+cứu",
    re.IGNORECASE,
)
_RD_EXPLICIT_DIST_RE = re.compile(
    r"(khoảng\s+tham\s+chiếu|phân\s+bố\s+quần\s+thể|phân\s+bố\s+mẫu)",
    re.IGNORECASE,
)
_RD_EXPLICIT_DIST_EXCLUDE_RE = re.compile(
    r"\d{1,2}/\d{4}|\b\d+\s*(?:nghiên\s*cứu|người|RCT|tuần|chu\s*kỳ)\b",
    re.IGNORECASE,
)
_RD_KEY_POINT_DATE_RE = re.compile(r"\d{1,2}/\d{4}|\bngày\s+\d", re.IGNORECASE)
_RD_KEY_POINT_COUNT_RE = re.compile(
    r"\b\d+(?:[,.]\d+)?\s*(?:nghiên\s*cứu|người|nhóm|tổng\s*quan|bên|thứ|phía|RCT|tuần|chu\s*kỳ|gam|g\b|kg)\b",
    re.IGNORECASE,
)
_RD_KEY_POINT_GRADE_RE = re.compile(r"\bđộ\s*\d", re.IGNORECASE)

REFERENCE_DISTRIBUTION_SELECTOR_PATTERNS: Mapping[str, tuple[str, bool]] = MappingProxyType({
    "forest_rr": (_RD_FOREST_RR_RE.pattern, bool(_RD_FOREST_RR_RE.flags & re.IGNORECASE)),
    "forest_ci": (_RD_FOREST_CI_RE.pattern, bool(_RD_FOREST_CI_RE.flags & re.IGNORECASE)),
    "venn_overlap": (_RD_VENN_OVERLAP_RE.pattern, bool(_RD_VENN_OVERLAP_RE.flags & re.IGNORECASE)),
    "explicit_dist": (_RD_EXPLICIT_DIST_RE.pattern, bool(_RD_EXPLICIT_DIST_RE.flags & re.IGNORECASE)),
    "explicit_dist_exclude": (
        _RD_EXPLICIT_DIST_EXCLUDE_RE.pattern,
        bool(_RD_EXPLICIT_DIST_EXCLUDE_RE.flags & re.IGNORECASE),
    ),
    "key_point_date": (_RD_KEY_POINT_DATE_RE.pattern, bool(_RD_KEY_POINT_DATE_RE.flags & re.IGNORECASE)),
    "key_point_count": (_RD_KEY_POINT_COUNT_RE.pattern, bool(_RD_KEY_POINT_COUNT_RE.flags & re.IGNORECASE)),
    "key_point_grade": (_RD_KEY_POINT_GRADE_RE.pattern, bool(_RD_KEY_POINT_GRADE_RE.flags & re.IGNORECASE)),
})

# Mirrors video/src/components/r5/tierLabels.ts (R5_TIER_LABELS_VI and helpers).
R5_TIER_LABELS_VI: Mapping[str, str] = MappingProxyType({
    "body": "Toàn thân",
    "system": "Hệ cơ quan",
    "organ": "Cơ quan",
    "anatomy": "Giải phẫu",
    "physiology": "Sinh lý",
    "tissue": "Mô",
    "lobule": "Tiểu thùy",
    "tubule": "Ống thận",
    "vessel": "Mạch máu",
    "wall": "Thành mạch",
    "endothelium": "Nội mô",
    "cell": "Tế bào",
    "cellular": "Tế bào",
    "subcellular": "Dưới tế bào",
    "pathway": "Con đường chuyển hóa",
    "mechanism": "Cơ chế",
    "molecule": "Phân tử",
    "molecular": "Phân tử",
    "crystal": "Tinh thể",
    "clinical": "Lâm sàng",
    "evidence": "Bằng chứng",
    "population": "Quần thể",
})
_TIER_NON_ASCII_RE = re.compile(r"[^\x00-\x7F]")
_TIER_ASSET_EXT_RE = re.compile(r"\.(png|jpe?g|svg|webp|mp4|json|ya?ml)$", re.IGNORECASE)
_TIER_SLUG_RE = re.compile(r"^[a-z0-9]+([_-][a-z0-9]+)+$", re.IGNORECASE)
_TIER_LOWER_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_TIER_NORMALIZE_RE = re.compile(r"[\s-]+")

TIER_LABEL_PATTERNS: Mapping[str, tuple[str, bool]] = MappingProxyType({
    "non_ascii": (_TIER_NON_ASCII_RE.pattern, bool(_TIER_NON_ASCII_RE.flags & re.IGNORECASE)),
    "asset_ext": (_TIER_ASSET_EXT_RE.pattern, bool(_TIER_ASSET_EXT_RE.flags & re.IGNORECASE)),
    "slug": (_TIER_SLUG_RE.pattern, bool(_TIER_SLUG_RE.flags & re.IGNORECASE)),
    "lower_key": (_TIER_LOWER_KEY_RE.pattern, bool(_TIER_LOWER_KEY_RE.flags & re.IGNORECASE)),
    "normalize": (_TIER_NORMALIZE_RE.pattern, bool(_TIER_NORMALIZE_RE.flags & re.IGNORECASE)),
})

# Mirrors video/src/components/r5/CreditCard.tsx (KNOWN_ASSET_DISPLAY_NAMES_VI & formatCreditAssetName).
KNOWN_ASSET_DISPLAY_NAMES_VI: Mapping[str, str] = MappingProxyType({
    "servier-liver-gallbladder": "Hình giải phẫu gan và túi mật — Servier Medical Art",
    "servier-kidney-section": "Hình mặt cắt dọc thận — Servier Medical Art",
    "reactome-muscle-r-ico-014108": "Hình sợi cơ vân — Reactome Icon Library",
})
_CREDIT_ASSET_EXT_RE = re.compile(r"\.(png|svg|jpg|jpeg|webp)$", re.IGNORECASE)
CREDIT_DISPLAY_NAME_PATTERNS: Mapping[str, tuple[str, bool]] = MappingProxyType({
    "asset_ext": (_CREDIT_ASSET_EXT_RE.pattern, bool(_CREDIT_ASSET_EXT_RE.flags & re.IGNORECASE)),
})

_ILLUSTRATION_CONCEPT_DOMAINS: dict[str, dict[str, tuple[str, ...]]] = {
    "meal_food": {
        "vi": (
            "bữa ăn", "bữa cơm", "cơm", "cháo", "súp", "khẩu phần", "thực đơn", "món ăn",
            "bát cơm", "thức ăn", "gạo lứt", "muối mè", "ăn kiêng", "ăn kém", "ăn uống",
            "ăn thêm", "mâm cơm", "muốn ăn", "ép ăn", "bỏ đói", "nhịn ăn", "đạm",
            "dinh dưỡng", "suy dinh dưỡng", "năng lượng", "cắt cơm", "khó ăn",
        ),
        "en": (
            "rice", "porridge", "soup", "steamed fish", "tofu", "boiled egg",
            "food portions", "meal portions", "dining table", "chopsticks", "ceramic bowl",
            "food", "meal",
        ),
    },
    "consult_clinic": {
        "vi": (
            "bác sĩ", "đội chăm sóc", "đội điều trị", "tư vấn", "đi khám", "tái khám",
            "buổi khám", "phòng khám", "chuyên khoa", "chuyên gia dinh dưỡng", "cuộc hẹn",
            "hỏi thẳng", "báo đội", "vào viện", "nhập viện", "bệnh viện", "cấp cứu",
            "khẩn cấp", "hồ sơ", "phiếu xét nghiệm", "phiếu", "đơn thuốc", "thuốc kê đơn",
            "liên hệ bác sĩ", "đánh giá", "cơ sở y tế", "khám",
        ),
        "en": (
            "oncologist", "dietitian", "clinician", "doctor", "clinic", "hospital",
            "consultation", "counseling", "medical consultation", "care team",
            "medical document", "prescription", "laboratory sheet", "document pouch",
            "assessment sheet",
        ),
    },
    "study_literature": {
        "vi": (
            "nghiên cứu", "tổng quan", "tài liệu", "bằng chứng", "thử nghiệm",
            "phân tích gộp", "rct", "y văn", "cập nhật", "bài báo", "tóm tắt", "đồng thuận",
        ),
        "en": (
            "literature", "clinical study", "index folders", "bound folders",
            "manuscript", "journal", "research paper", "printed reference",
        ),
    },
    "timeline_calendar": {
        "vi": (
            "ngày tìm", "ngày", "tháng", "tuần", "chu kỳ", "lịch",
            "thời gian", "kéo dài", "ngắn hạn", "theo dõi", "mốc", "giờ",
        ),
        "en": (
            "desk calendar", "wall calendar", "calendar", "hourglass", "stopwatch", "timeline",
        ),
    },
    "scale_weight": {
        "vi": (
            "cân nặng", "sụt cân", "giảm cân", "thừa cân", "béo phì",
            "cái cân", "kim cân", "vòng đo", "suy mòn", "khối cơ", "mất cơ",
        ),
        "en": ("bathroom weighing scale", "weighing scale", "tape measure"),
    },
    "muscle_body": {
        "vi": ("khối cơ", "mất cơ", "sức cơ", "teo cơ", "bắp tay", "bắp chân", "cơ bắp", "suy mòn"),
        "en": ("muscle", "bicep", "body composition"),
    },
}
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
    # PYH-007 2026-12-12: an airway scene ("đường khí ... hít vào ... phổi") drawing the
    # trachea was rejected as the esophagus topic; the airway keys belong to both.
    "airway": {
        "keys_3d": frozenset({"trachea", "left_main_bronchus"}),
        "subjects_2d": frozenset(),
        "keywords": (
            "khí quản", "phế quản", "tiểu phế quản", "phế nang", "phổi", "đường thở",
            "đường khí", "hít vào", "thở ra", "hô hấp",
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
        "subjects_2d": frozenset({
            "intestinal_vitamin_c_absorption",
            "activated_charcoal_adsorption",
            "small_intestinal_epithelium_and_capillaries",
        }),
        "keywords": (
            "ruột", "ruột non", "hấp thu", "tiêu hóa", "vitamin c", "lòng ruột",
            "biểu mô ruột", "tế bào ruột", "vi nhung mao", "nhung mao",
            "mao mạch ruột", "than hoạt tính", "hấp phụ",
        ),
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
    "mucosa": {
        "keys_3d": frozenset(),
        "subjects_2d": frozenset({"mucosa_exposure"}),
        "keywords": (
            "niêm mạc", "biểu mô", "lớp đệm",
        ),
    },
    "cd4_hiv": {
        "keys_3d": frozenset(),
        "subjects_2d": frozenset({
            "cd4_helper_cell",
            "hiv_replication_steps",
            "pep_block_steps",
            "hiv_exposure_timeline",
        }),
        "keywords": (
            "t cd4", "tế bào cd4", "tế bào t", "cd4", "hiv", "pep", "arv",
            "tích hợp dna", "sao chép ngược", "vi rút",
        ),
    },
}

_SUBJECT_TO_DOMAIN: dict[str, str] = {
    subject: domain
    for domain, cfg in _ANATOMY_DOMAINS.items()
    for subject in cfg["subjects_2d"]
}

_KEY_3D_TO_DOMAINS: dict[str, tuple[str, ...]] = {}
for _domain, _cfg in _ANATOMY_DOMAINS.items():
    for _key in _cfg["keys_3d"]:
        _KEY_3D_TO_DOMAINS[_key] = (*_KEY_3D_TO_DOMAINS.get(_key, ()), _domain)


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


def _normalize_space(text: str | None) -> str:
    return " ".join((text or "").split())


def is_internal_tier_key_or_slug(value: str) -> bool:
    """Mirror video/src/components/r5/tierLabels.ts:isInternalTierKeyOrSlug."""
    trimmed = value.strip()
    if not trimmed:
        return True
    if _TIER_NON_ASCII_RE.search(trimmed):
        return False
    if _TIER_ASSET_EXT_RE.search(trimmed):
        return True
    if _TIER_SLUG_RE.search(trimmed):
        return True
    return bool(_TIER_LOWER_KEY_RE.search(trimmed))


def resolve_approved_tier_label(value: str) -> str | None:
    """Mirror video/src/components/r5/tierLabels.ts:resolveApprovedTierLabel."""
    trimmed = value.strip()
    if not trimmed:
        return None
    normalized = _TIER_NORMALIZE_RE.sub("_", trimmed.lower())
    if normalized in R5_TIER_LABELS_VI:
        return R5_TIER_LABELS_VI[normalized]
    if is_internal_tier_key_or_slug(trimmed):
        return None
    return trimmed


def localize_tier_label(value: str) -> str:
    """Mirror video/src/components/r5/tierLabels.ts:localizeTierLabel."""
    return resolve_approved_tier_label(value) or ""


def format_credit_asset_name(title: str, asset_id: str, asset_path: str) -> str:
    """Mirror video/src/components/r5/CreditCard.tsx:formatCreditAssetName."""
    raw_name = (title or "").strip()
    source = (asset_id or "").strip() or raw_name or (asset_path or "").strip()
    slug_key = _CREDIT_ASSET_EXT_RE.sub("", source.rsplit("/", 1)[-1]).lower() if source else ""
    if (
        slug_key
        and slug_key in KNOWN_ASSET_DISPLAY_NAMES_VI
        and (not raw_name or raw_name.lower() == slug_key)
    ):
        return KNOWN_ASSET_DISPLAY_NAMES_VI[slug_key]
    return raw_name or (asset_id or "") or (asset_path or "")


def select_reference_distribution_mode(
    on_screen_text: str | None,
    window_texts: Iterable[str],
    narration: str | None = None,
) -> ReferenceDistributionMode:
    """Mirror video/src/components/r5/ReferenceDistribution.tsx:selectReferenceDistributionMode."""
    on_screen = _normalize_space(on_screen_text)
    window_text = " ".join(_normalize_space(w) for w in window_texts)
    combined = f"{on_screen} {window_text}".strip()
    full_text = f"{combined} {_normalize_space(narration)}".strip()

    # 1. Forest plot when approved text reports Relative Risk + 95% CI.
    if _RD_FOREST_RR_RE.search(combined) and _RD_FOREST_CI_RE.search(combined):
        return "forest_plot"

    # 2. Venn overlap when approved text explains overlapping primary studies across reviews.
    if _RD_VENN_OVERLAP_RE.search(full_text):
        return "venn_overlap"

    # 3. Explicit continuous reference-range / distribution labels stay on distribution curve.
    if _RD_EXPLICIT_DIST_RE.search(combined) and not _RD_EXPLICIT_DIST_EXCLUDE_RE.search(combined):
        return "distribution"

    # 4. Dates, counts, study arms, grades, protein thresholds, or qualitative points -> KeyPointCard.
    if (
        _RD_KEY_POINT_DATE_RE.search(combined)
        or _RD_KEY_POINT_COUNT_RE.search(combined)
        or _RD_KEY_POINT_GRADE_RE.search(combined)
        or len(on_screen) > 0
    ):
        return "key_point_card"

    return "distribution"


def _internal_label_issues(text: str, *, is_tier: bool = False, check_tier_tokens: bool = False) -> list[str]:
    """Detect internal snake_case identifiers, slugs/filenames, or internal English/tier tokens."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    hits = list(_SNAKE_CASE_RE.findall(cleaned))
    for match in _SLUG_OR_FILENAME_RE.findall(cleaned):
        if match.casefold() not in _APPROVED_HYPHEN_TERMS:
            hits.append(match)
    if is_tier or check_tier_tokens:
        tokens = _INTERNAL_TIER_TOKENS | _TIER_ONLY_TOKENS if is_tier else _INTERNAL_TIER_TOKENS
        for raw_tok in re.findall(r"[A-Za-zÀ-ỹ][A-Za-zÀ-ỹ0-9_-]*", cleaned):
            if raw_tok.casefold() in tokens:
                hits.append(raw_tok)
    return list(dict.fromkeys(hits))


def _reference_distribution_non_dist_message(
    window_texts: Iterable[str],
    narration: str,
) -> str | None:
    """Return a clear Vietnamese fix message when ReferenceDistribution holds non-distribution data."""
    win_text = " | ".join(t.strip() for t in window_texts if t and t.strip())
    if not win_text:
        return None
    has_dist_marker = bool(_DISTRIBUTION_MARKER_RE.search(win_text) or _DISTRIBUTION_MARKER_RE.search(narration or ""))
    if _DATE_RE.search(win_text):
        return (
            f"ReferenceDistribution không dùng cho ngày/mốc thời gian ({win_text}); "
            "đổi sang TakeawayCard (thẻ chữ mốc cập nhật) hoặc StoryShot"
        )
    if _EFFECT_CI_RE.search(win_text):
        return (
            f"ReferenceDistribution không dùng cho chỉ số hiệu quả/khoảng tin cậy ({win_text}); "
            "dùng biểu đồ forest plot cho RR/KTC quanh vạch cân bằng 1 hoặc thẻ chữ TakeawayCard"
        )
    if _OVERLAP_REVIEW_RE.search(win_text):
        return (
            f"ReferenceDistribution không dùng cho so sánh/trùng nghiên cứu ({win_text}); "
            "dùng sơ đồ hai vòng tròn giao nhau cho trùng nghiên cứu hoặc thẻ chữ TakeawayCard"
        )
    if _NON_DIST_COUNT_RE.search(win_text):
        return (
            f"ReferenceDistribution không dùng cho số lượng nghiên cứu/người/nhóm/độ ({win_text}); "
            "đổi sang TakeawayCard (thẻ chữ), StoryShot hoặc thanh trục thời gian"
        )
    if _SINGLE_DOSE_RE.search(win_text) and not has_dist_marker:
        return (
            f"ReferenceDistribution không dùng cho ngưỡng đơn lẻ ({win_text}); "
            "chỉ dùng cho phân bố/khoảng tham chiếu thật (ví dụ khoảng 95%), còn ngưỡng đơn lẻ đổi sang TakeawayCard hoặc StoryShot"
        )
    return None


def _is_slug_like_title(title: str, asset_id: str, asset_path: str) -> bool:
    clean = (title or "").strip()
    if not clean:
        return True
    if _SLUG_OR_FILENAME_RE.search(clean) or _SNAKE_CASE_RE.search(clean):
        return True
    stem = Path(asset_path).stem if asset_path else ""
    return bool(
        clean in {asset_id, stem}
        and re.fullmatch(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+", clean)
    )


def _anatomy_credit_findings(scene_id: str, anatomy3d: Any) -> list[dict[str, Any]]:
    if anatomy3d is None:
        return []
    findings: list[dict[str, Any]] = []
    if isinstance(anatomy3d, Mapping):
        credit = anatomy3d.get("credit")
        zoom_chain = anatomy3d.get("zoom_chain") or anatomy3d.get("zoomChain") or ()
        labels = anatomy3d.get("labels") or ()
    else:
        credit = getattr(anatomy3d, "credit", None)
        zoom_chain = getattr(anatomy3d, "zoom_chain", None) or getattr(anatomy3d, "zoomChain", None) or ()
        labels = getattr(anatomy3d, "labels", None) or ()
    if isinstance(credit, str) and credit.strip():
        findings.append({
            "scenes": [scene_id],
            "shot": None,
            "rule": "r5.in_scene_credit",
            "message": (
                f"cảnh {scene_id} dán credit lên cảnh 3D ({credit.strip()}); "
                "credit chỉ được đặt ở thẻ cuối CreditCard, không đè lên cảnh"
            ),
        })
    for tier in zoom_chain:
        tier_str = str(tier)
        resolved_tier = resolve_approved_tier_label(tier_str)
        if resolved_tier is None:
            findings.append({
                "scenes": [scene_id],
                "shot": None,
                "rule": "r5.internal_tier_label",
                "message": (
                    f"breadcrumb anatomy3d.zoom_chain chứa tên tầng nội bộ chưa có nhãn tiếng Việt ({tier_str}); "
                    "đổi sang nhãn tiếng Việt tự nhiên cho người xem"
                ),
            })
            continue
        bad = _internal_label_issues(resolved_tier, is_tier=True)
        if bad:
            findings.append({
                "scenes": [scene_id],
                "shot": None,
                "rule": "r5.internal_tier_label",
                "message": (
                    f"breadcrumb anatomy3d.zoom_chain chứa tên tầng nội bộ/tiếng Anh ({', '.join(bad)}); "
                    "đổi sang nhãn tiếng Việt tự nhiên cho người xem"
                ),
            })
    for label in labels:
        text = label.get("text", "") if isinstance(label, Mapping) else getattr(label, "text", "")
        bad = _internal_label_issues(str(text), check_tier_tokens=True)
        if bad:
            findings.append({
                "scenes": [scene_id],
                "shot": None,
                "rule": "r5.internal_label_text",
                "message": (
                    f"nhãn anatomy3d '{text}' lộ tên nội bộ/slug ({', '.join(bad)}); "
                    "viết nhãn tiếng Việt tự nhiên"
                ),
            })
    return findings


def scene_r5_shot_findings(scene: Scene | Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return R5 shot-level findings for placeholder actions, internal codes/labels, credits, and ReferenceDistribution.

    Accepts either a validated ``Scene`` or a raw render-input scene dict (checking ``shots`` or ``resolved_shots``).
    """
    if isinstance(scene, Mapping):
        scene_id = str(scene.get("id") or "")
        visual = scene.get("visual")
        narration = str(scene.get("narration") or "")
        on_screen_text = scene.get("on_screen_text")
        anatomy3d = scene.get("anatomy3d")
        shots = scene.get("shots") or scene.get("resolved_shots") or ()
    else:
        scene_id = scene.id
        visual = scene.visual
        narration = scene.narration
        on_screen_text = scene.on_screen_text
        anatomy3d = scene.anatomy3d
        shots = scene.shots or scene.resolved_shots

    findings: list[dict[str, Any]] = []
    findings.extend(_anatomy_credit_findings(scene_id, anatomy3d))
    if isinstance(on_screen_text, str) and on_screen_text.strip():
        bad_ost = _internal_label_issues(on_screen_text)
        if bad_ost:
            findings.append({
                "scenes": [scene_id],
                "shot": None,
                "rule": "r5.internal_label_text",
                "message": (
                    f"on_screen_text '{on_screen_text}' lộ mã/slug/tên file ({', '.join(bad_ost)}); "
                    "dùng tiếng Việt tự nhiên cho người xem"
                ),
            })
    if visual == "anatomy_3d" or not shots:
        return findings

    narration_nums = _extract_numeric_tokens(narration)
    for shot in shots:
        if isinstance(shot, Mapping):
            shot_id = str(shot.get("id") or "")
            component = str(shot.get("component") or "")
            tier = shot.get("tier")
            actions = shot.get("actions") or ()
            text_windows = shot.get("text_windows") or ()
        else:
            shot_id = shot.id
            component = shot.component
            tier = shot.tier
            actions = shot.actions
            text_windows = shot.text_windows

        placeholder_hits: list[str] = []
        for action in actions:
            if isinstance(action, Mapping):
                a_obj = R5Action.model_construct(
                    actor=str(action.get("actor") or ""),
                    compartment=str(action.get("compartment") or ""),
                    change=str(action.get("change") or ""),
                    outcome=str(action.get("outcome") or ""),
                )
            else:
                a_obj = action
            placeholder_hits.extend(_placeholder_action_fields(a_obj))
        if placeholder_hits:
            bad = ", ".join(dict.fromkeys(placeholder_hits))
            findings.append({
                "scenes": [scene_id],
                "shot": shot_id,
                "rule": "r5.placeholder_action",
                "message": (
                    f"action giữ chỗ máy sinh ({bad}); thay bằng chủ thể, vùng/bộ phận, "
                    f"biến đổi và kết quả hình ảnh cụ thể bám sát lời đọc cảnh {scene_id}"
                ),
            })
        if isinstance(tier, str) and tier.strip():
            rendered_tier = resolve_approved_tier_label(tier)
            if rendered_tier:
                bad_tier = _internal_label_issues(rendered_tier, is_tier=True)
                if bad_tier:
                    findings.append({
                        "scenes": [scene_id],
                        "shot": shot_id,
                        "rule": "r5.internal_tier_label",
                        "message": (
                            f"shot.tier '{tier}' sẽ hiện nguyên tên tầng nội bộ/tiếng Anh '{rendered_tier}' ({', '.join(bad_tier)}); "
                            "đổi sang tên tầng tiếng Việt dễ hiểu (ví dụ 'Cơ thể', 'Gan', 'Vỏ thận')"
                        ),
                    })

        window_texts: list[str] = []
        for window in text_windows:
            w_kind = str(window.get("kind") if isinstance(window, Mapping) else window.kind)
            w_text = str(window.get("text") if isinstance(window, Mapping) else window.text)
            window_texts.append(w_text)
            if w_kind == "credit" and component != "CreditCard":
                findings.append({
                    "scenes": [scene_id],
                    "shot": shot_id,
                    "rule": "r5.in_scene_credit",
                    "message": (
                        f"text_window loại credit ('{w_text}') xuất hiện trong cảnh {scene_id} ({component}); "
                        "credit chỉ được đặt ở thẻ cuối CreditCard"
                    ),
                })
            if w_kind == "credit" and component == "CreditCard":
                continue
            codes = list(dict.fromkeys(_INTERNAL_CODE_RE.findall(w_text)))
            if codes:
                code_str = ", ".join(codes)
                findings.append({
                    "scenes": [scene_id],
                    "shot": shot_id,
                    "rule": "r5.internal_code_text",
                    "message": (
                        f"text_window '{w_text}' lộ mã nội bộ ({code_str}); "
                        "bỏ mã nội bộ khỏi chữ trên màn hình và viết nhãn tiếng Việt tự nhiên "
                        "cho người xem (không ghi Q/C/S/N/SH)"
                    ),
                })
            bad_lbl = _internal_label_issues(
                w_text,
                is_tier=(w_kind == "scale_bar"),
                check_tier_tokens=(w_kind in {"label", "scale_bar"}),
            )
            if bad_lbl:
                findings.append({
                    "scenes": [scene_id],
                    "shot": shot_id,
                    "rule": "r5.internal_label_text",
                    "message": (
                        f"text_window '{w_text}' ({w_kind}) lộ tên tầng nội bộ/slug/tên file ({', '.join(bad_lbl)}); "
                        "đổi sang chữ tiếng Việt tự nhiên cho người xem"
                    ),
                })

        if component == "ReferenceDistribution":
            window_nums: set[str] = set()
            for w_text in window_texts:
                window_nums.update(_extract_numeric_tokens(w_text))
            if not (narration_nums & window_nums):
                findings.append({
                    "scenes": [scene_id],
                    "shot": shot_id,
                    "rule": "component.ReferenceDistribution.reference_data",
                    "message": (
                        "ReferenceDistribution requires số liệu phân bố/ngưỡng tham chiếu trong "
                        "lời đọc cảnh khớp với nhãn số trong text_windows (chữ số hoặc số đọc thành chữ); "
                        "nếu cảnh chỉ đổi chữ/kể chuyện, đổi sang TakeawayCard (câu chốt/câu hỏi), "
                        "StoryShot (kể chuyện có hình minh họa) hoặc ScaleChain (chuỗi cơ chế)"
                    ),
                })
            else:
                rd_mode = select_reference_distribution_mode(
                    on_screen_text if isinstance(on_screen_text, str) else None,
                    window_texts,
                    narration,
                )
                if rd_mode == "distribution":
                    non_dist_msg = _reference_distribution_non_dist_message(window_texts, narration)
                    if non_dist_msg:
                        findings.append({
                            "scenes": [scene_id],
                            "shot": shot_id,
                            "rule": "component.ReferenceDistribution.non_distribution_data",
                            "message": non_dist_msg,
                        })
    return findings


def _illustration_domains(text: str, lang: str) -> set[str]:
    norm = f" {_norm_text(text)} "
    if not norm.strip():
        return set()
    return {
        domain
        for domain, cfg in _ILLUSTRATION_CONCEPT_DOMAINS.items()
        if any(f" {kw} " in norm for kw in cfg[lang])
    }


def _is_illustration_path(path: str, manifest_ill_paths: set[str]) -> bool:
    return path in manifest_ill_paths or path.startswith("assets/illustrations/")


def illustration_integrity_findings(
    board: Storyboard,
    manifest: AssetManifest | None = None,
    *,
    revision_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Check illustration reuse (>1 scene), duplicate bytes/prompts, and prompt-intent mismatch."""
    from healthvideo.domain.long_form import long_form_storyboard

    long_ids = {
        s.id
        for s in long_form_storyboard(board).scenes
        if s.clip_only is None and s.visual != "brand_outro"
    }
    manifest_assets = manifest.assets if manifest is not None else ()
    ill_records = {
        a.path: a
        for a in manifest_assets
        if str(getattr(a.kind, "value", a.kind)) == "illustration"
    }
    manifest_ill_paths = set(ill_records)

    # Track illustration usage in scene order (both shot.asset_paths and scene.visual_assets).
    ill_scenes: dict[str, list[tuple[str, str | None, int, int]]] = {}
    all_asset_scenes: dict[str, list[str]] = {}
    findings: list[dict[str, Any]] = []

    for scene in board.scenes:
        if scene.visual == "anatomy_3d":
            continue
        scene_end = scene.start_frame + scene.duration_frames
        scene_ill_first_shot: dict[str, str | None] = {}
        for ref in scene.visual_assets:
            all_asset_scenes.setdefault(ref.path, [])
            if scene.id not in all_asset_scenes[ref.path]:
                all_asset_scenes[ref.path].append(scene.id)
            if _is_illustration_path(ref.path, manifest_ill_paths):
                scene_ill_first_shot.setdefault(ref.path, None)
        for shot in scene.shots:
            for ap in shot.asset_paths:
                all_asset_scenes.setdefault(ap, [])
                if scene.id not in all_asset_scenes[ap]:
                    all_asset_scenes[ap].append(scene.id)
                if _is_illustration_path(ap, manifest_ill_paths) and scene_ill_first_shot.get(ap) is None:
                    scene_ill_first_shot[ap] = shot.id
        if scene.id in long_ids:
            for ap, first_shot in scene_ill_first_shot.items():
                ill_scenes.setdefault(ap, []).append((scene.id, first_shot, scene.start_frame, scene_end))

    for asset_path, entries in ill_scenes.items():
        if len(entries) > R5_MAX_ILLUSTRATION_SCENES:
            kept = entries[0][0]
            for scene_id, shot_id, _s_start, _s_end in entries[R5_MAX_ILLUSTRATION_SCENES:]:
                findings.append({
                    "scenes": [scene_id],
                    "shot": shot_id,
                    "rule": "visual.illustration_reuse",
                    "message": (
                        f"tạo ảnh minh họa mới cho cảnh {scene_id} với prompt khác biệt theo profiles/illustration.yaml; "
                        f"ảnh '{asset_path}' đã dùng ở {kept} (mỗi ảnh minh họa chỉ dùng 1 cảnh chính)"
                    ),
                })

    # Duplicate bytes (manifest sha256 or files on disk) and duplicate normalized prompts.
    by_sha: dict[str, list[str]] = {}
    by_prompt: dict[str, list[str]] = {}
    for asset in manifest_assets:
        if not _is_illustration_path(asset.path, manifest_ill_paths):
            continue
        if asset.sha256:
            by_sha.setdefault(asset.sha256, []).append(asset.path)
        if asset.path in ill_records and asset.prompt:
            norm_prompt = " ".join(asset.prompt.casefold().split())
            if norm_prompt:
                by_prompt.setdefault(norm_prompt, []).append(asset.path)
    if revision_root is not None:
        disk_paths: set[str] = {
            a.path for a in manifest_assets if _is_illustration_path(a.path, manifest_ill_paths)
        }
        ill_dir = revision_root / "assets/illustrations"
        if ill_dir.is_dir():
            for file_path in sorted(ill_dir.rglob("*.png")):
                if file_path.is_file() and not file_path.name.endswith((".hd.png", ".cutout.png")):
                    disk_paths.add(file_path.relative_to(revision_root).as_posix())
        for rel in sorted(disk_paths):
            full = revision_root / rel
            if full.is_file():
                digest = sha256_file(full)
                paths_for_digest = by_sha.setdefault(digest, [])
                if rel not in paths_for_digest:
                    paths_for_digest.append(rel)

    dup_bytes_reported: set[str] = set()
    for paths in by_sha.values():
        unique_paths = list(dict.fromkeys(paths))
        if len(unique_paths) <= 1:
            continue
        origin = unique_paths[0]
        for dup_path in unique_paths[1:]:
            if dup_path in dup_bytes_reported:
                continue
            dup_bytes_reported.add(dup_path)
            refs = all_asset_scenes.get(dup_path) or ["*"]
            findings.append({
                "scenes": refs,
                "shot": None,
                "rule": "visual.duplicate_bytes",
                "severity": "error",
                "message": (
                    f"ảnh '{dup_path}' trùng nội dung/byte với '{origin}'; "
                    "tạo ảnh mới với prompt khác biệt rõ cho cảnh này theo profiles/illustration.yaml"
                ),
            })

    shared_prompt_reported: set[str] = set()
    for paths in by_prompt.values():
        unique_paths = list(dict.fromkeys(paths))
        if len(unique_paths) <= 1:
            continue
        origin = unique_paths[0]
        for dup_path in unique_paths[1:]:
            if dup_path in dup_bytes_reported or dup_path in shared_prompt_reported:
                continue
            shared_prompt_reported.add(dup_path)
            refs = all_asset_scenes.get(dup_path) or ["*"]
            findings.append({
                "scenes": refs,
                "shot": None,
                "rule": "visual.shared_prompt",
                "severity": "warning",
                "message": (
                    f"hai ảnh dùng chung prompt trong asset-manifest.yaml: '{dup_path}' và '{origin}' "
                    "(ảnh trên đĩa khác byte nên không chặn dựng); "
                    "tạo ảnh mới với prompt riêng cho từng cảnh theo profiles/illustration.yaml"
                ),
            })

    # Prompt-intent mismatch for FLUX illustrations.
    if ill_records:
        for scene in board.scenes:
            if scene.visual == "anatomy_3d":
                continue
            scene_text = f"{scene.narration} {scene.on_screen_text or ''}".strip()
            scene_domains = _illustration_domains(scene_text, "vi")
            if scene.shots:
                for shot in scene.shots:
                    win_text = " ".join(w.text for w in shot.text_windows)
                    intent_domains = scene_domains | _illustration_domains(win_text, "vi")
                    for ap in shot.asset_paths:
                        record = ill_records.get(ap)
                        if record is None:
                            continue
                        prompt = (record.prompt or "").strip()
                        if len(prompt.split()) < 5:
                            findings.append({
                                "scenes": [scene.id],
                                "shot": shot.id,
                                "rule": "visual.illustration_prompt_mismatch",
                                "message": (
                                    f"ảnh minh họa '{ap}' thiếu mô tả nội dung cụ thể trong prompt; "
                                    f"tạo ảnh mới với prompt riêng mô tả rõ hình ảnh khớp ý shot {shot.id} "
                                    "theo profiles/illustration.yaml"
                                ),
                            })
                            continue
                        prompt_domains = _illustration_domains(prompt, "en")
                        if prompt_domains and intent_domains and prompt_domains.isdisjoint(intent_domains):
                            findings.append({
                                "scenes": [scene.id],
                                "shot": shot.id,
                                "rule": "visual.illustration_prompt_mismatch",
                                "message": (
                                    f"mô tả ảnh '{ap}' ({', '.join(sorted(prompt_domains))}) không khớp ý "
                                    f"shot {shot.id} ({', '.join(sorted(intent_domains))}); "
                                    "tạo ảnh mới với prompt riêng khớp lời đọc theo profiles/illustration.yaml"
                                ),
                            })
            else:
                for ref in scene.visual_assets:
                    record = ill_records.get(ref.path)
                    if record is None:
                        continue
                    prompt = (record.prompt or "").strip()
                    prompt_domains = _illustration_domains(prompt, "en")
                    if len(prompt.split()) < 5 or (prompt_domains and scene_domains and prompt_domains.isdisjoint(scene_domains)):
                        findings.append({
                            "scenes": [scene.id],
                            "shot": None,
                            "rule": "visual.illustration_prompt_mismatch",
                            "message": (
                                f"mô tả ảnh '{ref.path}' không khớp nội dung cảnh {scene.id}; "
                                "tạo ảnh mới với prompt riêng khớp lời đọc cảnh theo profiles/illustration.yaml"
                            ),
                        })

    return findings


def render_input_presentation_findings(render_input: RenderInput | Mapping[str, Any]) -> list[dict[str, Any]]:
    """Validate render-input scenes and end-card r5_assets against 3D.42 presentation rules."""
    if isinstance(render_input, Mapping):
        scenes = render_input.get("scenes") or ()
        r5_assets = render_input.get("r5_assets") or ()
    else:
        scenes = render_input.scenes
        r5_assets = render_input.r5_assets

    findings: list[dict[str, Any]] = []
    for scene in scenes:
        findings.extend(scene_r5_shot_findings(scene))

    for asset in r5_assets:
        if isinstance(asset, Mapping):
            aid = str(asset.get("id") or "")
            path = str(asset.get("path") or "")
            title = str(asset.get("title") or "")
            author = str(asset.get("author") or "")
            repository = str(asset.get("repository") or "")
            lic = str(asset.get("license") or "")
            license_url = str(asset.get("license_url") or "")
            source_page = str(asset.get("source_page") or "")
        else:
            aid = asset.id
            path = asset.path
            title = asset.title
            author = asset.author
            repository = asset.repository
            lic = asset.license
            license_url = asset.license_url or ""
            source_page = asset.source_page
        if (
            not author.strip()
            or not repository.strip()
            or not lic.strip()
            or not source_page.startswith("https://")
            or (lic.startswith("CC BY") and not license_url.startswith("https://"))
        ):
            findings.append({
                "scenes": ["OUTRO"],
                "shot": None,
                "rule": "r5.credit_metadata_incomplete",
                "message": (
                    f"r5_assets '{aid or path}' thiếu nguồn/giấy phép/link HTTPS đầy đủ cho thẻ credit cuối video"
                ),
            })
        displayed_title = format_credit_asset_name(title, aid, path)
        if _is_slug_like_title(displayed_title, aid, path):
            findings.append({
                "scenes": ["OUTRO"],
                "shot": None,
                "rule": "r5.credit_slug_title",
                "message": (
                    f"r5_assets '{aid or path}' hiển thị slug/tên file '{displayed_title}' trên credit cuối video; "
                    "bổ sung attribution tên tiếng Việt/tên dễ đọc thay cho slug"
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
        doms = _KEY_3D_TO_DOMAINS.get(key, ())
        # A key shared by several topics (trachea: esophagus and airway) fits any of them.
        if doms and not narration_domains.intersection(doms):
            domain_keys.setdefault("/".join(doms), []).append(key)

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
    topic_domains: set[str] | None = None,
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
    if not (narration_domains - {dom}) and (not topic_domains or dom in topic_domains):
        # A scene naming no domain may reuse the video's own anatomy, never another topic's
        # (PYH-006 2026-12-12: needle-in-leg S18 passed with esophagus_wall_penetration).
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
    topic_domains: set[str] | None = None,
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
            _anatomy2d_topic_findings(scene, narration_norm, narration_domains, preset_entries,
                                      topic_domains)
        )
    return findings


def board_topic_domains(scenes) -> set[str]:
    """Anatomy domains named anywhere in the video's narration."""
    return {dom for scene in scenes for dom in _narration_domains(_norm_text(scene.narration))}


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
    topic = board_topic_domains(board.scenes)
    for scene in board.scenes:
        findings.extend(scene_anatomy_topic_findings(scene, repo=repo, include_2d=include_2d,
                                                     topic_domains=topic))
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
    "MythOpener",
]
R5_COMPONENT_IDS = (
    "ScaleChain", "ZoomChain", "TakeawayCard", "VnLabSheet",
    "ReferenceDistribution", "CreditCard", "R5LiverLeakSignature", "StoryShot",
    "MythOpener",
)
PB_STAMP_MAX_SECONDS = 4
PB_STAMP_MAX_FRAME = PB_STAMP_MAX_SECONDS * 30
_MYTH_STAMP_ACTION_TOKENS = ("sai", "stamp", "dong_dau", "gach", "bac_bo", "cross", "reject")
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


def _has_scene_visual_asset(scene: Scene, role: str) -> bool:
    # VisualAssetRef checks relative POSIX paths. Remotion also rejects colons anywhere
    # and whitespace in older scene asset references.
    return any(asset.role == role and not re.search(r"[\s:]", asset.path) for asset in scene.visual_assets)


def storyshot_share_findings(board: Storyboard) -> list[dict[str, Any]]:
    """Video-gate warnings for mascot-only StoryShots in the main timeline."""
    from healthvideo.domain.long_form import long_form_scenes

    non_card_count = 0
    mascot_only_count = 0
    affected: list[tuple[str, str]] = []
    for scene in long_form_scenes(board):
        if scene.clip_only is not None or scene.visual == "brand_outro":
            continue
        if scene.visual == "anatomy_3d":
            non_card_count += 1
            continue
        shots = [shot for shot in (scene.shots or scene.resolved_shots)
                 if shot.component not in {"TakeawayCard", "CreditCard", "MythOpener"}]
        non_card_count += len(shots)
        if _has_scene_visual_asset(scene, "whiteboard") or not _has_scene_visual_asset(scene, "mascot"):
            continue
        mascot_shots = [shot for shot in shots if shot.component == "StoryShot" and not shot.asset_paths]
        if mascot_shots:
            mascot_only_count += len(mascot_shots)
            affected.append((scene.id, mascot_shots[0].id))

    if not non_card_count or mascot_only_count / non_card_count <= R5_MAX_STORYSHOT_SHARE:
        return []
    message = (
        f"Tỷ lệ StoryShot {mascot_only_count}/{non_card_count} "
        f"({mascot_only_count / non_card_count:.1%}) vượt ngưỡng {R5_MAX_STORYSHOT_SHARE:.0%} cho shot chỉ có mascot"
    )
    return [
        {"scenes": [scene_id], "shot": shot_id, "rule": R5_STORYSHOT_SHARE_RULE,
         "severity": "warning", "blocking": False, "message": message}
        for scene_id, shot_id in affected
    ]


def extract_myth_opener_bubble_text(shot: R5Shot | ResolvedR5Shot) -> str | None:
    """Return the first non-credit/non-scale_bar text_window quote on a MythOpener shot."""
    from healthvideo.domain.script import normalize_myth_quote

    for window in shot.text_windows:
        if window.kind in {"credit", "scale_bar"}:
            continue
        cleaned = normalize_myth_quote(window.text)
        if cleaned:
            return cleaned
    return None


def resolve_myth_stamp_frame(shot: ResolvedR5Shot) -> int:
    """Resolve scene-local SAI stamp onset frame (mirrors MythOpener.tsx:resolveMythStampFrame)."""
    shot_start = shot.start_frame
    shot_end = shot.end_frame
    duration = max(1, shot_end - shot_start)
    mid_actions = [
        action for action in shot.actions
        if shot_start < action.start_frame < shot_end
    ]
    if mid_actions:
        preferred = [
            action for action in mid_actions
            if any(
                token in f"{action.actor} {action.change} {action.outcome}".casefold()
                for token in _MYTH_STAMP_ACTION_TOKENS
            )
        ]
        chosen = min(preferred or mid_actions, key=lambda item: item.start_frame)
        return chosen.start_frame
    default_offset = (duration * 62 + 50) // 100
    min_offset = 18 if duration >= 24 else max(1, duration // 3)
    max_offset = duration - 24 if duration >= 36 else max(min_offset, duration - 1)
    return shot_start + max(min_offset, min(max_offset, default_offset))


def _resolve_scene_myth_stamp_frame(scene: Scene, shot: R5Shot | ResolvedR5Shot) -> int:
    """Resolve global frame where the SAI stamp hits for a MythOpener scene."""
    if isinstance(shot, ResolvedR5Shot):
        return scene.start_frame + resolve_myth_stamp_frame(shot)
    from healthvideo.domain.storyboard import CaptionWord
    from healthvideo.render.quality import _anchor

    words = scene.words
    if not words:
        tokens = scene.narration.split()
        total = max(1, scene.duration_frames)
        words = tuple(
            CaptionWord(
                text=token,
                start_frame=round(idx * total / max(1, len(tokens))),
                end_frame=round((idx + 1) * total / max(1, len(tokens))),
            )
            for idx, token in enumerate(tokens)
        )

    def _safe_frame(anchor: R5Anchor, fallback: int) -> int:
        try:
            return _anchor(anchor, scene, words)
        except ValueError:
            return fallback

    s_start = _safe_frame(shot.start, 0)
    s_end = _safe_frame(shot.end, scene.duration_frames)
    if s_end <= s_start:
        s_start, s_end = 0, max(1, scene.duration_frames)
    resolved_actions: list[ResolvedR5Action] = []
    for action in shot.actions:
        a_start = _safe_frame(action.start, s_start)
        a_end = _safe_frame(action.end, s_end)
        a_start = max(s_start, min(s_end - 1, a_start))
        a_end = max(a_start + 1, min(s_end, a_end))
        resolved_actions.append(
            ResolvedR5Action(
                actor=action.actor,
                compartment=action.compartment,
                change=action.change,
                outcome=action.outcome,
                start_frame=a_start,
                end_frame=a_end,
            )
        )
    pseudo = ResolvedR5Shot(
        id=shot.id,
        kind=shot.kind,
        tier=shot.tier,
        component=shot.component,
        asset_paths=shot.asset_paths,
        question_ids=shot.question_ids,
        start_frame=s_start,
        end_frame=s_end,
        actions=tuple(resolved_actions),
        text_windows=(),
        long_shot_reason=shot.long_shot_reason,
    )
    return scene.start_frame + resolve_myth_stamp_frame(pseudo)


def pb_storyboard_findings(board: Storyboard, script: Script) -> list[dict[str, Any]]:
    """Validate PB myth-rebuttal opening scene rules before the medical gate."""
    from healthvideo.domain.long_form import long_form_lines, long_form_scenes
    from healthvideo.domain.script import extract_myth_quote, normalize_myth_quote

    long_lines = long_form_lines(script)
    long_scenes = long_form_scenes(board)
    myth_line = next((line for line in long_lines if line.purpose == "myth_quote"), None)
    if myth_line is None:
        return [{
            "scenes": [long_scenes[0].id] if long_scenes else ["*"],
            "shot": None,
            "rule": "pb.storyboard.missing_myth_quote_line",
            "message": "Dự án series PB chưa có dòng purpose: myth_quote ở đầu bản dài trong script.yaml.",
        }]
    if not long_scenes:
        return [{
            "scenes": ["*"],
            "shot": None,
            "rule": "pb.storyboard.empty",
            "message": "Storyboard dự án series PB chưa có cảnh bản dài nào cho dòng myth_quote.",
        }]

    findings: list[dict[str, Any]] = []
    first_scene = long_scenes[0]
    if first_scene.script_line_id != myth_line.id:
        findings.append({
            "scenes": [first_scene.id],
            "shot": None,
            "rule": "pb.storyboard.myth_not_first_scene",
            "message": (
                f"Cảnh đầu tiên ({first_scene.id}) của dự án PB phải gắn với dòng myth_quote "
                f"'{myth_line.id}' (hiện đang gắn '{first_scene.script_line_id or '(trống)'}')."
            ),
        })
        return findings
    if first_scene.start_frame != 0:
        findings.append({
            "scenes": [first_scene.id],
            "shot": None,
            "rule": "pb.storyboard.myth_start_nonzero",
            "message": (
                f"Cảnh mở đầu PB ({first_scene.id}) phải bắt đầu tại frame 0 "
                f"(hiện bắt đầu ở frame {first_scene.start_frame})."
            ),
        })
    extra_myth_scenes = [scene for scene in long_scenes[1:] if scene.script_line_id == myth_line.id]
    for extra in extra_myth_scenes:
        findings.append({
            "scenes": [extra.id],
            "shot": None,
            "rule": "pb.storyboard.myth_split_scenes",
            "message": (
                f"Dòng myth_quote '{myth_line.id}' chỉ được nằm gọn trong 1 cảnh mở đầu duy nhất "
                f"({first_scene.id}), không tách sang {extra.id}."
            ),
        })

    shots = first_scene.resolved_shots or first_scene.shots
    if len(shots) != 1 or shots[0].component != "MythOpener":
        actual = ", ".join(s.component for s in shots) if shots else "trống"
        findings.append({
            "scenes": [first_scene.id],
            "shot": shots[0].id if shots else None,
            "rule": "pb.storyboard.requires_myth_opener",
            "message": (
                f"Cảnh đầu ({first_scene.id}) của dòng myth_quote trong dự án PB phải dùng đúng 1 shot "
                f"component 'MythOpener' (hiện có {len(shots)} shot: {actual})."
            ),
        })
        return findings

    shot = shots[0]
    expected_quote = extract_myth_quote(myth_line.text)
    bubble_quote = extract_myth_opener_bubble_text(shot)
    if not bubble_quote:
        findings.append({
            "scenes": [first_scene.id],
            "shot": shot.id,
            "rule": "pb.storyboard.missing_bubble_quote",
            "message": (
                f"Shot MythOpener ({first_scene.id}/{shot.id}) thiếu text_window chứa câu mẹo sai "
                "trong bong bóng."
            ),
        })
    elif expected_quote is not None and normalize_myth_quote(bubble_quote) != normalize_myth_quote(expected_quote):
        findings.append({
            "scenes": [first_scene.id],
            "shot": shot.id,
            "rule": "pb.storyboard.bubble_quote_mismatch",
            "message": (
                f"Câu trong bong bóng MythOpener ('{bubble_quote}') không khớp đúng câu trong ngoặc "
                f"của kịch bản ('{expected_quote}')."
            ),
        })

    stamp_frame = _resolve_scene_myth_stamp_frame(first_scene, shot)
    if stamp_frame > PB_STAMP_MAX_FRAME:
        findings.append({
            "scenes": [first_scene.id],
            "shot": shot.id,
            "rule": "pb.storyboard.stamp_too_late",
            "message": (
                f"Dấu SAI ở cảnh mở đầu PB ({first_scene.id}/{shot.id}) hiện ở giây {stamp_frame / 30:.2f} "
                f"(> {PB_STAMP_MAX_SECONDS},0 giây tính từ đầu video); đẩy mốc đóng dấu SAI hoặc rút ngắn "
                f"cảnh mở đầu về ≤ {PB_STAMP_MAX_SECONDS},0 giây."
            ),
        })
    return findings


def validate_pb_storyboard(board: Storyboard, script: Script) -> None:
    """Raise a storyboard_director validation incident when a PB storyboard violates myth-opener rules."""
    findings = pb_storyboard_findings(board, script)
    if not findings:
        return
    from healthvideo.workflows import incidents

    first = findings[0]
    lines = [
        f"Scene {row['scenes'][0] if row['scenes'] else '*'} shot {row['shot'] or '*'}: "
        f"{row['message']}; owner=storyboard_director"
        for row in findings
    ]
    raise incidents.validation_error(
        "storyboard_design",
        "pb.myth_opener",
        incidents.Target(
            file="storyboard/storyboard.yaml",
            scene=first["scenes"][0] if first["scenes"] and first["scenes"][0] != "*" else None,
            shot=first["shot"],
        ),
        "PB storyboard myth-opener check failed:\n" + "\n".join(lines),
        details={"findings": findings},
    )


def validate_r5_contract(
    board: Storyboard,
    script: Script,
    *,
    check_visual_variety: bool = False,
    asset_manifest: AssetManifest | None = None,
    revision_root: Path | None = None,
    is_pb: bool = False,
) -> None:
    """Validate ID/phrase mapping, never judge medical meaning or mutate the script.

    Manifest membership and aligned anchor resolution belong to later integration.
    """
    from healthvideo.domain.long_form import long_form_script, long_form_storyboard
    from healthvideo.domain.storyboard import supported_anatomy_subjects

    if board.quality_profile is not None:
        # Clip-only scenes are filtered below, yet Remotion renders them too (TakeawayCard.tsx).
        # Report every affected shot so one rework round can address them all.
        too_long = []
        component_issues = []
        component_findings = []
        repo = Path(__file__).resolve().parents[3]
        anatomy_subjects = frozenset(supported_anatomy_subjects(repo))
        long_form_ids = {
            s.id
            for s in long_form_storyboard(board).scenes
            if s.clip_only is None and s.visual != "brand_outro"
        }
        subject_cues: dict[str, tuple[str, ...]] = {}
        # Map asset_path -> [(scene_id, first_shot_id, scene_start, scene_end)] in scene order.
        asset_scenes: dict[str, list[tuple[str, str, int, int]]] = {}
        for scene in board.scenes:
            is_main_content_scene = scene.id in long_form_ids
            for finding in scene_anatomy_topic_findings(
                    scene, repo=repo, topic_domains=board_topic_domains(board.scenes)):
                component_findings.append(finding)
                component_issues.append(
                    f"Scene {scene.id} shot * frame [{scene.start_frame},{scene.start_frame + scene.duration_frames}): "
                    f"{finding['message']}; owner=storyboard_director"
                )
            if scene.visual == "anatomy_3d":
                for finding in scene_r5_shot_findings(scene):
                    component_findings.append(finding)
                    component_issues.append(
                        f"Scene {scene.id} shot * frame [{scene.start_frame},{scene.start_frame + scene.duration_frames}): "
                        f"{finding['message']}; owner=storyboard_director"
                    )
                continue
            has_mascot = _has_scene_visual_asset(scene, "mascot")
            has_scene_illustration = _has_scene_visual_asset(scene, "whiteboard")
            shots = scene.shots or scene.resolved_shots
            # ScaleChain falls back to tiers from all resolved shots in this scene.
            has_tier = any(shot.tier for shot in shots)
            scene_end = scene.start_frame + scene.duration_frames
            for finding in scene_r5_shot_findings(scene):
                component_findings.append(finding)
                component_issues.append(
                    f"Scene {scene.id} shot {finding['shot']} frame [{scene.start_frame},{scene_end}): "
                    f"{finding['message']}; owner=storyboard_director"
                )
            for shot in shots:
                if is_main_content_scene:
                    for asset_path in shot.asset_paths:
                        entries = asset_scenes.setdefault(asset_path, [])
                        if not any(entry[0] == scene.id for entry in entries):
                            entries.append((scene.id, shot.id, scene.start_frame, scene_end))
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
                        requirements.append(("asset_path", f"at least one licensed asset_path. {_VISUAL_SOURCE_REPAIR}"))
                    if "label" not in kinds and not shot.actions:
                        requirements.append(("landmark", "at least one label text_window or action positioning landmark"))
                if shot.component == "ScaleChain":
                    # The renderer draws the anatomy stage or its tier bar. It never draws asset_paths.
                    if scene.anatomy is None or scene.anatomy.subject not in anatomy_subjects:
                        requirements.append(("visual_source", f"supported scene.anatomy. {_VISUAL_SOURCE_REPAIR}"))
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
                if shot.component == "StoryShot" and not (shot.asset_paths or has_mascot or has_scene_illustration):
                    requirements.append((
                        "visual_source",
                        f"asset_paths or a scene mascot or illustration in visual_assets. {_VISUAL_SOURCE_REPAIR}",
                    ))
                if shot.component == "MythOpener" and extract_myth_opener_bubble_text(shot) is None:
                    requirements.append((
                        "missing_quote",
                        "a non-empty text_window containing the quoted folk myth",
                    ))
                for rule, requirement in requirements:
                    component_findings.append({'scenes': [scene.id], 'shot': shot.id,
                                               'rule': f'component.{shot.component}.{rule}',
                                               'message': f'{shot.component} requires {requirement}'})
                    # Shot anchors are unresolved here, so report the containing scene's frame span.
                    component_issues.append(
                        f"Scene {scene.id} shot {shot.id} frame [{scene.start_frame},{scene_end}): "
                        f"{shot.component} requires {requirement}; owner=storyboard_director"
                    )
                if shot.component != "TakeawayCard":
                    continue
                for window in shot.text_windows:
                    words = len(window.text.split())
                    if window.kind in {"takeaway", "question"} and not 1 <= words <= R5_MAX_TAKEAWAY_WORDS:
                        too_long.append(f"Scene {scene.id} shot {shot.id}: TakeawayCard {window.kind} needs "
                                        f"1..{R5_MAX_TAKEAWAY_WORDS} words, got {words}")
        if check_visual_variety or asset_manifest is not None:
            for finding in illustration_integrity_findings(
                board, asset_manifest, revision_root=revision_root,
            ):
                if finding.get("severity") == "warning":
                    continue
                component_findings.append(finding)
                sid = finding["scenes"][0] if finding["scenes"] else "*"
                shot_ref = finding["shot"] or "*"
                component_issues.append(
                    f"Scene {sid} shot {shot_ref} frame [0,0): {finding['message']}; owner=storyboard_director"
                )
        if check_visual_variety:
            for asset_path, entries in asset_scenes.items():
                if asset_path.startswith("assets/illustrations/"):
                    continue
                if len(entries) > R5_MAX_ASSET_SCENES:
                    kept = ",".join(sid for sid, _, _, _ in entries[:R5_MAX_ASSET_SCENES])
                    for scene_id, shot_id, s_start, s_end in entries[R5_MAX_ASSET_SCENES:]:
                        message = (
                            f"dùng hình khác, hình '{asset_path}' đã dùng ở {kept} "
                            f"(tối đa {R5_MAX_ASSET_SCENES} cảnh). Nếu cần ảnh minh họa, tạo ảnh mới "
                            "với prompt riêng theo profiles/illustration.yaml"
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
        if is_pb:
            for finding in pb_storyboard_findings(board, script):
                component_findings.append(finding)
                sid = finding["scenes"][0] if finding["scenes"] else "*"
                shot_ref = finding["shot"] or "*"
                component_issues.append(
                    f"Scene {sid} shot {shot_ref} frame [0,0): {finding['message']}; owner=storyboard_director"
                )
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
