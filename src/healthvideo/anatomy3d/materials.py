"""Netter-style procedural Principled BSDF v2 materials for Blender 5.3 EEVEE.

Design rules:
- Matte-moist hand-illustrated medical atlas look (soft shading, AO contact shadows, subtle Fresnel edge contour)
- Strictly `Metallic = 0.0` for all biological tissues (never plastic or metallic shine)
- Uses `set_input(node, name, val)` loop by `inp.name` (Blender 5.3 Principled BSDF v2 safe)
- Zero neon glow; channel palette matches #F7F4EC off-white backdrop
- TRANSPARENCY_POLICY:
  * Solid opaque tissues (`alpha >= 0.999`): `surface_render_method = "DITHERED"` with exact `alpha = 1.0`
    (zero stochastic dither at 1.0, exact per-pixel Z-depth write).
  * Translucent / animated-fade organs, vessels, bones, diaphragm, skin glass:
    `surface_render_method = "BLENDED"`, `use_backface_culling = True`, `use_transparency_overlap = False`
    for smooth zero-grain EEVEE transparency without stochastic dither speckling.
"""
from __future__ import annotations

from typing import Any

from . import hex_to_linear_rgb, set_input

TRANSPARENCY_POLICY = {
    "opaque": {"surface_render_method": "DITHERED", "use_backface_culling": False, "use_transparency_overlap": True},
    "translucent": {"surface_render_method": "BLENDED", "use_backface_culling": False, "use_transparency_overlap": True},
}

# ---------------------------------------------------------------------------
# Canonical Netter organ & particle palette (documented sRGB hex + tuned linear RGB)
# ---------------------------------------------------------------------------
ORGAN_COLOR_SPECS: dict[str, dict[str, Any]] = {
    "liver": {
        "hex": "#8E4A44",
        "wash_hex": "#66302B",
        "base_linear": (0.175, 0.038, 0.030),
        "wash_linear": (0.100, 0.019, 0.015),
        "roughness": 0.56,
        "noise_macro": 15.0,
        "noise_micro": 70.0,
        "bump_strength": 0.08,
        "ao_dist": 0.05,
        "ao_fac": 0.40,
        "edge_darken": 0.72,
        "sss": 0.02,
        "coat": 0.03,
        "alpha": 1.0,
        "rim_rgb": (0.96, 0.72, 0.26),
        "notes": "Deep muted reddish-brown intact liver",
    },
    "kidney_outer": {
        "hex": "#7A3E46",
        "wash_hex": "#582830",
        "base_linear": (0.175, 0.042, 0.048),
        "wash_linear": (0.110, 0.024, 0.029),
        "roughness": 0.48,
        "noise_macro": 24.0,
        "noise_micro": 80.0,
        "bump_strength": 0.06,
        "ao_dist": 0.04,
        "ao_fac": 0.35,
        "edge_darken": 0.76,
        "sss": 0.03,
        "coat": 0.08,
        "alpha": 1.0,
        "notes": "Purplish reddish-brown renal capsule / exterior",
    },
    "kidney_cortex": {
        "hex": "#DFA384",
        "wash_hex": "#C8896D",
        "base_linear": (0.72, 0.36, 0.23),
        "wash_linear": (0.58, 0.27, 0.17),
        "roughness": 0.56,
        "noise_macro": 32.0,
        "noise_micro": 110.0,
        "bump_strength": 0.07,
        "ao_dist": 0.02,
        "ao_fac": 0.32,
        "edge_darken": 0.80,
        "sss": 0.03,
        "coat": 0.05,
        "alpha": 1.0,
        "rim_rgb": (0.94, 0.56, 0.14),
        "notes": "Lighter warm terracotta renal cortex & columns (cutaway)",
    },
    "kidney_medulla_pyramid": {
        "hex": "#6E232D",
        "wash_hex": "#9E3B42",
        "base_linear": (0.14, 0.022, 0.032),
        "wash_linear": (0.46, 0.12, 0.135),
        "roughness": 0.52,
        "alpha": 1.0,
        "notes": "Deep purplish-red renal pyramids with radial striations converging toward papilla",
    },
    "renal_pelvis": {
        "hex": "#D8C298",
        "wash_hex": "#B59C70",
        "base_linear": (0.74, 0.62, 0.43),
        "wash_linear": (0.56, 0.45, 0.30),
        "roughness": 0.52,
        "noise_macro": 35.0,
        "noise_micro": 90.0,
        "bump_strength": 0.05,
        "ao_dist": 0.025,
        "ao_fac": 0.34,
        "edge_darken": 0.80,
        "sss": 0.02,
        "coat": 0.06,
        "alpha": 1.0,
        "notes": "Warm ivory renal pelvis, calyces, and ureter",
    },
    "gallbladder": {
        "hex": "#6A8442",
        "wash_hex": "#4E662C",
        "base_linear": (0.145, 0.215, 0.058),
        "wash_linear": (0.095, 0.150, 0.035),
        "roughness": 0.44,
        "noise_macro": 28.0,
        "noise_micro": 85.0,
        "bump_strength": 0.06,
        "ao_dist": 0.035,
        "ao_fac": 0.32,
        "edge_darken": 0.76,
        "sss": 0.03,
        "coat": 0.10,
        "alpha": 1.0,
        "notes": "Olive green gallbladder",
    },
    "skeletal_muscle": {
        "hex": "#8C2D2B",
        "wash_hex": "#631B1A",
        "base_linear": (0.245, 0.032, 0.028),
        "wash_linear": (0.130, 0.015, 0.014),
        "roughness": 0.54,
        "alpha": 1.0,
        "rim_rgb": (0.94, 0.68, 0.24),
        "notes": "Striated crimson-brown skeletal muscle belly with longitudinal fascicle grain",
    },
    "tendon": {
        "hex": "#DDD4C2",
        "wash_hex": "#BFB39E",
        "base_linear": (0.71, 0.65, 0.53),
        "wash_linear": (0.52, 0.46, 0.36),
        "roughness": 0.42,
        "noise_macro": 40.0,
        "noise_micro": 140.0,
        "bump_strength": 0.05,
        "ao_dist": 0.03,
        "ao_fac": 0.28,
        "edge_darken": 0.82,
        "sss": 0.02,
        "coat": 0.12,
        "alpha": 1.0,
        "notes": "Pearlescent warm ivory tendon & aponeurosis",
    },
    "fat": {
        "hex": "#EBD38B",
        "wash_hex": "#D4B662",
        "base_linear": (0.78, 0.61, 0.24),
        "wash_linear": (0.64, 0.46, 0.14),
        "roughness": 0.48,
        "noise_macro": 36.0,
        "noise_micro": 95.0,
        "bump_strength": 0.09,
        "ao_dist": 0.03,
        "ao_fac": 0.30,
        "edge_darken": 0.82,
        "sss": 0.05,
        "coat": 0.08,
        "alpha": 1.0,
        "notes": "Pale yellow lobulated adipose tissue",
    },
    "bone": {
        "hex": "#D9CEB8",
        "wash_hex": "#BCAE95",
        "base_linear": (0.68, 0.60, 0.48),
        "wash_linear": (0.56, 0.48, 0.38),
        "roughness": 0.64,
        "noise_macro": 24.0,
        "noise_micro": 75.0,
        "bump_strength": 0.04,
        "ao_dist": 0.04,
        "ao_fac": 0.24,
        "edge_darken": 0.84,
        "sss": 0.0,
        "coat": 0.0,
        "alpha": 0.28,
        "notes": "Warm ivory skeleton (configurable low alpha for ribs/spine)",
    },
    "diaphragm": {
        "hex": "#C4BEB6",
        "wash_hex": "#ACA59C",
        "base_linear": (0.64, 0.60, 0.56),
        "wash_linear": (0.54, 0.50, 0.46),
        "roughness": 0.68,
        "alpha": 0.12,
        "notes": "Very pale neutral gray-beige diaphragm, hidden in close-ups",
    },
    "skin_glass": {
        "hex": "#8BA3B8",
        "edge_hex": "#243A52",
        "notes": "Pale blue-gray translucent body shell with soft Fresnel contour on #F7F4EC",
    },
    "artery": {
        "hex": "#B82929",
        "base_linear": (0.58, 0.045, 0.045),
        "em_linear": (0.40, 0.03, 0.03),
        "center_alpha": 0.26,
        "edge_alpha": 0.90,
        "notes": "Crisp arterial red Fresnel lumen wall",
    },
    "vein": {
        "hex": "#2E5FA3",
        "base_linear": (0.055, 0.16, 0.42),
        "em_linear": (0.04, 0.12, 0.32),
        "center_alpha": 0.26,
        "edge_alpha": 0.90,
        "notes": "Systemic venous blue Fresnel lumen wall",
    },
    "portal_vein": {
        "hex": "#524A9E",
        "base_linear": (0.15, 0.12, 0.44),
        "em_linear": (0.11, 0.09, 0.34),
        "center_alpha": 0.28,
        "edge_alpha": 0.90,
        "notes": "Muted purple-blue hepatic portal venous tree",
    },
    "heart": {
        "hex": "#8E3236",
        "base_linear": (0.28, 0.065, 0.070),
        "em_linear": (0.18, 0.04, 0.04),
        "center_alpha": 0.36,
        "edge_alpha": 0.88,
        "notes": "Translucent cardiac chambers",
    },
    "esophagus": {
        "hex": "#F0A8AA",
        "wash_hex": "#D4888A",
        "base_linear": (0.82, 0.38, 0.40),
        "wash_linear": (0.62, 0.24, 0.26),
        "roughness": 0.52,
        "noise_macro": 24.0,
        "noise_micro": 85.0,
        "bump_strength": 0.06,
        "ao_dist": 0.035,
        "ao_fac": 0.36,
        "edge_darken": 0.70,
        "sss": 0.03,
        "coat": 0.06,
        "alpha": 1.0,
        "rim_rgb": (0.96, 0.72, 0.28),
        "notes": "Pale creamy pink muscular tube",
    },
    "trachea": {
        "hex": "#8BAAC0",
        "wash_hex": "#6687A0",
        "base_linear": (0.26, 0.41, 0.55),
        "wash_linear": (0.14, 0.25, 0.37),
        "roughness": 0.54,
        "noise_macro": 28.0,
        "noise_micro": 90.0,
        "bump_strength": 0.05,
        "ao_dist": 0.03,
        "ao_fac": 0.28,
        "edge_darken": 0.72,
        "sss": 0.02,
        "coat": 0.05,
        "alpha": 0.52,
        "notes": "Pale cool blue-gray hyaline cartilage",
    },
}

PARTICLE_COLOR_SPECS: dict[str, dict[str, Any]] = {
    "glucose_new": {
        "hex": "#F4B942",
        "rim_hex": "#9A6B10",
        "core_linear": (0.905, 0.485, 0.054),
        "rim_linear": (0.323, 0.147, 0.005),
        "emission": 0.12,
        "label_vi": "Glucose mới",
    },
    "glycerol": {
        "hex": "#D96B27",
        "rim_hex": "#8A3D0E",
        "core_linear": (0.694, 0.147, 0.020),
        "rim_linear": (0.254, 0.047, 0.004),
        "emission": 0.08,
        "label_vi": "Glycerol",
    },
    "lactate": {
        "hex": "#18A6A6",
        "rim_hex": "#0D6363",
        "core_linear": (0.009, 0.381, 0.381),
        "rim_linear": (0.003, 0.125, 0.125),
        "emission": 0.08,
        "label_vi": "Lactate",
    },
    "amino_acid": {
        "hex": "#7E4BA8",
        "rim_hex": "#4B266B",
        "core_linear": (0.209, 0.070, 0.392),
        "rim_linear": (0.070, 0.019, 0.147),
        "emission": 0.08,
        "label_vi": "Axit amin",
    },
    "protein_chain": {
        "hex": "#2B7A78",
        "rim_hex": "#164241",
        "core_linear": hex_to_linear_rgb("#2B7A78"),
        "rim_linear": hex_to_linear_rgb("#164241"),
        "emission": 0.08,
        "label_vi": "Protein cơ",
    },
}


# ---------------------------------------------------------------------------
# Shader builders (Blender 5.3 Principled BSDF v2 safe)
# ---------------------------------------------------------------------------
def _apply_transparency_mode(
    mat: Any,
    alpha: float = 1.0,
    render_method: str | None = None,
    backface_culling: bool | None = None,
    transparency_overlap: bool | None = None,
) -> str:
    """Configure EEVEE transparency mode cleanly according to TRANSPARENCY_POLICY."""
    method = render_method or ("BLENDED" if alpha < 0.999 else "DITHERED")
    mat.surface_render_method = method
    if method == "BLENDED":
        mat.use_backface_culling = False if backface_culling is None else backface_culling
        mat.use_transparency_overlap = True if transparency_overlap is None else transparency_overlap
    else:
        mat.use_backface_culling = False if backface_culling is None else backface_culling
        mat.use_transparency_overlap = True if transparency_overlap is None else transparency_overlap
    return method


def make_netter_organ_mat(
    name: str,
    base_rgb: tuple[float, float, float],
    wash_rgb: tuple[float, float, float],
    roughness: float = 0.52,
    noise_macro: float = 16.0,
    noise_micro: float = 70.0,
    bump_strength: float = 0.07,
    ao_dist: float = 0.045,
    ao_fac: float = 0.36,
    edge_darken: float = 0.76,
    sss: float = 0.03,
    coat: float = 0.06,
    alpha: float = 1.0,
    rim_rgb: tuple[float, float, float] | None = None,
    render_method: str | None = None,
    backface_culling: bool | None = None,
    transparency_overlap: bool | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Create a matte-moist Netter organ shader with two-scale painterly noise, AO, and Fresnel edge."""
    import bpy

    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    _apply_transparency_mode(mat, alpha, render_method, backface_culling, transparency_overlap)

    nt = mat.node_tree
    ns = nt.nodes
    ls = nt.links
    bsdf = ns["Principled BSDF"]

    set_input(bsdf, "Metallic", 0.0)
    set_input(bsdf, "IOR", 1.40)
    set_input(bsdf, "Specular IOR Level", 0.22)
    set_input(bsdf, "Coat Weight", coat)
    set_input(bsdf, "Coat Roughness", 0.36)
    set_input(bsdf, "Alpha", alpha)
    if sss > 0.0:
        set_input(bsdf, "Subsurface Weight", sss)
        set_input(bsdf, "Subsurface Radius", (0.45, 0.16, 0.12))
        set_input(bsdf, "Subsurface Scale", 0.008)

    tex = ns.new("ShaderNodeTexCoord")

    n1 = ns.new("ShaderNodeTexNoise")
    set_input(n1, "Scale", noise_macro)
    set_input(n1, "Detail", 3.5)
    set_input(n1, "Roughness", 0.55)
    ls.new(tex.outputs["Object"], n1.inputs["Vector"])

    n2 = ns.new("ShaderNodeTexNoise")
    set_input(n2, "Scale", noise_micro)
    set_input(n2, "Detail", 4.0)
    set_input(n2, "Roughness", 0.65)
    ls.new(tex.outputs["Object"], n2.inputs["Vector"])

    mix_col = ns.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.inputs["A"].default_value = (*wash_rgb, 1.0)
    mix_col.inputs["B"].default_value = (*base_rgb, 1.0)
    ls.new(n1.outputs["Fac"], mix_col.inputs["Factor"])

    ao = ns.new("ShaderNodeAmbientOcclusion")
    ao.samples = 8
    set_input(ao, "Distance", ao_dist)
    ao_ramp = ns.new("ShaderNodeValToRGB")
    ao_ramp.color_ramp.elements[0].position = 0.15
    ao_ramp.color_ramp.elements[0].color = (0.38, 0.30, 0.28, 1.0)
    ao_ramp.color_ramp.elements[1].position = 0.90
    ao_ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
    ls.new(ao.outputs["AO"], ao_ramp.inputs["Fac"])

    mix_ao = ns.new("ShaderNodeMix")
    mix_ao.data_type = "RGBA"
    mix_ao.blend_type = "MULTIPLY"
    mix_ao.inputs["Factor"].default_value = ao_fac
    ls.new(mix_col.outputs["Result"], mix_ao.inputs["A"])
    ls.new(ao_ramp.outputs["Color"], mix_ao.inputs["B"])

    lw_edge = ns.new("ShaderNodeLayerWeight")
    set_input(lw_edge, "Blend", 0.28)
    edge_ramp = ns.new("ShaderNodeValToRGB")
    edge_ramp.color_ramp.elements[0].position = 0.0
    edge_ramp.color_ramp.elements[0].color = (1.0, 1.0, 1.0, 1.0)
    edge_ramp.color_ramp.elements[1].position = 0.88
    edge_ramp.color_ramp.elements[1].color = (edge_darken, edge_darken * 0.94, edge_darken * 0.94, 1.0)
    ls.new(lw_edge.outputs["Facing"], edge_ramp.inputs["Fac"])

    mix_edge = ns.new("ShaderNodeMix")
    mix_edge.data_type = "RGBA"
    mix_edge.blend_type = "MULTIPLY"
    mix_edge.inputs["Factor"].default_value = 1.0
    ls.new(mix_ao.outputs["Result"], mix_edge.inputs["A"])
    ls.new(edge_ramp.outputs["Color"], mix_edge.inputs["B"])
    ls.new(mix_edge.outputs["Result"], bsdf.inputs["Base Color"])

    r_map = ns.new("ShaderNodeMapRange")
    set_input(r_map, "From Min", 0.2)
    set_input(r_map, "From Max", 0.8)
    set_input(r_map, "To Min", max(0.25, roughness - 0.07))
    set_input(r_map, "To Max", min(0.85, roughness + 0.09))
    ls.new(n2.outputs["Fac"], r_map.inputs["Value"])
    ls.new(r_map.outputs["Result"], bsdf.inputs["Roughness"])

    if bump_strength > 0.0:
        bump = ns.new("ShaderNodeBump")
        set_input(bump, "Strength", bump_strength)
        set_input(bump, "Distance", 0.0015)
        ls.new(n2.outputs["Fac"], bump.inputs["Height"])
        ls.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    sockets: dict[str, Any] = {"alpha": bsdf.inputs["Alpha"]}

    if rim_rgb is not None:
        lw_r = ns.new("ShaderNodeLayerWeight")
        set_input(lw_r, "Blend", 0.36)
        r_ramp = ns.new("ShaderNodeValToRGB")
        r_ramp.color_ramp.elements[0].position = 0.32
        r_ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
        r_ramp.color_ramp.elements[1].position = 0.90
        r_ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
        mul = ns.new("ShaderNodeMath")
        mul.operation = "MULTIPLY"
        mul.inputs[1].default_value = 0.0
        ls.new(lw_r.outputs["Facing"], r_ramp.inputs["Fac"])
        ls.new(r_ramp.outputs["Color"], mul.inputs[0])
        set_input(bsdf, "Emission Color", (*rim_rgb, 1.0))
        ls.new(mul.outputs["Value"], bsdf.inputs["Emission Strength"])
        sockets["rim_mul"] = mul.inputs[1]

    return mat, sockets


def make_kidney_pyramid_mat(
    name: str = "MAT-kidney_medulla_pyramid",
    hilum_center: tuple[float, float, float] = (0.0, 0.0, 0.0),
    striation_freq: float = 48.0,
    alpha: float = 1.0,
    render_method: str | None = None,
    backface_culling: bool | None = None,
    transparency_overlap: bool | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Netter renal pyramid material with polar radial striations converging toward the hilum/papilla."""
    import bpy

    spec = ORGAN_COLOR_SPECS["kidney_medulla_pyramid"]
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    _apply_transparency_mode(mat, alpha, render_method, backface_culling, transparency_overlap)

    ns, ls = mat.node_tree.nodes, mat.node_tree.links
    bsdf = ns["Principled BSDF"]
    set_input(bsdf, "Metallic", 0.0)
    set_input(bsdf, "Roughness", spec["roughness"])
    set_input(bsdf, "Specular IOR Level", 0.20)
    set_input(bsdf, "Coat Weight", 0.06)
    set_input(bsdf, "Alpha", alpha)

    tex = ns.new("ShaderNodeTexCoord")
    sub = ns.new("ShaderNodeVectorMath")
    sub.operation = "SUBTRACT"
    sub.inputs[1].default_value = hilum_center
    ls.new(tex.outputs["Object"], sub.inputs[0])

    # Polar angle in coronal XZ plane around hilum_center -> radial collecting-duct striations
    sep = ns.new("ShaderNodeSeparateXYZ")
    ls.new(sub.outputs["Vector"], sep.inputs["Vector"])

    atan = ns.new("ShaderNodeMath")
    atan.operation = "ARCTAN2"
    ls.new(sep.outputs["Z"], atan.inputs[0])
    ls.new(sep.outputs["X"], atan.inputs[1])

    mul_freq = ns.new("ShaderNodeMath")
    mul_freq.operation = "MULTIPLY"
    mul_freq.inputs[1].default_value = striation_freq
    ls.new(atan.outputs["Value"], mul_freq.inputs[0])

    # Gentle organic waviness so striations read hand-illustrated rather than rigid spokes
    noise = ns.new("ShaderNodeTexNoise")
    set_input(noise, "Scale", 18.0)
    set_input(noise, "Detail", 3.0)
    set_input(noise, "Roughness", 0.55)
    ls.new(tex.outputs["Object"], noise.inputs["Vector"])

    noise_amp = ns.new("ShaderNodeMath")
    noise_amp.operation = "MULTIPLY"
    noise_amp.inputs[1].default_value = 1.2
    ls.new(noise.outputs["Fac"], noise_amp.inputs[0])

    phase_add = ns.new("ShaderNodeMath")
    phase_add.operation = "ADD"
    ls.new(mul_freq.outputs["Value"], phase_add.inputs[0])
    ls.new(noise_amp.outputs["Value"], phase_add.inputs[1])

    sine = ns.new("ShaderNodeMath")
    sine.operation = "SINE"
    ls.new(phase_add.outputs["Value"], sine.inputs[0])

    band_ramp = ns.new("ShaderNodeValToRGB")
    band_ramp.color_ramp.elements[0].position = 0.25
    band_ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    band_ramp.color_ramp.elements[1].position = 0.78
    band_ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)

    map_01 = ns.new("ShaderNodeMapRange")
    set_input(map_01, "From Min", -1.0)
    set_input(map_01, "From Max", 1.0)
    set_input(map_01, "To Min", 0.0)
    set_input(map_01, "To Max", 1.0)
    ls.new(sine.outputs["Value"], map_01.inputs["Value"])
    ls.new(map_01.outputs["Result"], band_ramp.inputs["Fac"])

    mix_col = ns.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.inputs["A"].default_value = (*spec["base_linear"], 1.0)
    mix_col.inputs["B"].default_value = (*spec["wash_linear"], 1.0)
    ls.new(band_ramp.outputs["Color"], mix_col.inputs["Factor"])

    ao = ns.new("ShaderNodeAmbientOcclusion")
    ao.samples = 8
    set_input(ao, "Distance", 0.015)
    mix_ao = ns.new("ShaderNodeMix")
    mix_ao.data_type = "RGBA"
    mix_ao.blend_type = "MULTIPLY"
    mix_ao.inputs["Factor"].default_value = 0.32
    ls.new(mix_col.outputs["Result"], mix_ao.inputs["A"])
    ls.new(ao.outputs["AO"], mix_ao.inputs["B"])
    ls.new(mix_ao.outputs["Result"], bsdf.inputs["Base Color"])

    bump = ns.new("ShaderNodeBump")
    set_input(bump, "Strength", 0.16)
    set_input(bump, "Distance", 0.0012)
    ls.new(band_ramp.outputs["Color"], bump.inputs["Height"])
    ls.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    return mat, {"alpha": bsdf.inputs["Alpha"]}


def make_skeletal_muscle_mat(
    name: str = "MAT-skeletal_muscle",
    fiber_axis_scale: tuple[float, float, float] = (14.0, 14.0, 1.8),
    alpha: float = 1.0,
    render_method: str | None = None,
    backface_culling: bool | None = None,
    transparency_overlap: bool | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Netter striated crimson-brown skeletal muscle belly with longitudinal fascicle grain."""
    import bpy

    spec = ORGAN_COLOR_SPECS["skeletal_muscle"]
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    _apply_transparency_mode(mat, alpha, render_method, backface_culling, transparency_overlap)

    ns, ls = mat.node_tree.nodes, mat.node_tree.links
    bsdf = ns["Principled BSDF"]
    set_input(bsdf, "Metallic", 0.0)
    set_input(bsdf, "Roughness", spec["roughness"])
    set_input(bsdf, "Specular IOR Level", 0.24)
    set_input(bsdf, "Coat Weight", 0.05)
    set_input(bsdf, "Subsurface Weight", 0.03)
    set_input(bsdf, "Subsurface Radius", (0.45, 0.15, 0.12))
    set_input(bsdf, "Subsurface Scale", 0.006)
    set_input(bsdf, "Alpha", alpha)

    tex = ns.new("ShaderNodeTexCoord")
    mp = ns.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = fiber_axis_scale
    ls.new(tex.outputs["Object"], mp.inputs["Vector"])

    # Longitudinal fascicle striations
    noise = ns.new("ShaderNodeTexNoise")
    set_input(noise, "Scale", 12.0)
    set_input(noise, "Detail", 5.0)
    set_input(noise, "Roughness", 0.62)
    ls.new(mp.outputs["Vector"], noise.inputs["Vector"])

    # Subtle paler perimysium connective-tissue streaks
    ramp = ns.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.25
    ramp.color_ramp.elements[0].color = (*spec["wash_linear"], 1.0)
    e_mid = ramp.color_ramp.elements.new(0.62)
    e_mid.color = (*spec["base_linear"], 1.0)
    ramp.color_ramp.elements[2].position = 0.86
    ramp.color_ramp.elements[2].color = (0.44, 0.14, 0.12, 1.0)
    ls.new(noise.outputs["Fac"], ramp.inputs["Fac"])

    ao = ns.new("ShaderNodeAmbientOcclusion")
    ao.samples = 8
    set_input(ao, "Distance", 0.035)
    mix_ao = ns.new("ShaderNodeMix")
    mix_ao.data_type = "RGBA"
    mix_ao.blend_type = "MULTIPLY"
    mix_ao.inputs["Factor"].default_value = 0.36
    ls.new(ramp.outputs["Color"], mix_ao.inputs["A"])
    ls.new(ao.outputs["AO"], mix_ao.inputs["B"])
    ls.new(mix_ao.outputs["Result"], bsdf.inputs["Base Color"])

    bump = ns.new("ShaderNodeBump")
    set_input(bump, "Strength", 0.14)
    set_input(bump, "Distance", 0.0014)
    ls.new(noise.outputs["Fac"], bump.inputs["Height"])
    ls.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    # Optional subtle amber highlight rim
    lw_r = ns.new("ShaderNodeLayerWeight")
    set_input(lw_r, "Blend", 0.36)
    r_ramp = ns.new("ShaderNodeValToRGB")
    r_ramp.color_ramp.elements[0].position = 0.32
    r_ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    r_ramp.color_ramp.elements[1].position = 0.90
    r_ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
    mul = ns.new("ShaderNodeMath")
    mul.operation = "MULTIPLY"
    mul.inputs[1].default_value = 0.0
    ls.new(lw_r.outputs["Facing"], r_ramp.inputs["Fac"])
    ls.new(r_ramp.outputs["Color"], mul.inputs[0])
    set_input(bsdf, "Emission Color", (*spec["rim_rgb"], 1.0))
    ls.new(mul.outputs["Value"], bsdf.inputs["Emission Strength"])

    return mat, {"alpha": bsdf.inputs["Alpha"], "rim_mul": mul.inputs[1]}


def make_skin_glass_mat(name: str = "MAT-skin_glass") -> tuple[Any, dict[str, Any]]:
    """Pale blue-gray Fresnel contour body shell tailored for bright #F7F4EC backdrop."""
    import bpy

    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    mat.surface_render_method = "BLENDED"
    mat.use_backface_culling = True
    mat.use_transparency_overlap = True

    ns, ls = mat.node_tree.nodes, mat.node_tree.links
    bsdf = ns["Principled BSDF"]
    set_input(bsdf, "Metallic", 0.0)
    set_input(bsdf, "Roughness", 0.24)
    set_input(bsdf, "IOR", 1.36)
    set_input(bsdf, "Specular IOR Level", 0.35)
    set_input(bsdf, "Coat Weight", 0.08)
    set_input(bsdf, "Emission Strength", 0.0)

    lw = ns.new("ShaderNodeLayerWeight")
    set_input(lw, "Blend", 0.26)

    col_ramp = ns.new("ShaderNodeValToRGB")
    col_ramp.color_ramp.elements[0].position = 0.0
    col_ramp.color_ramp.elements[0].color = (0.36, 0.48, 0.60, 1.0)
    col_ramp.color_ramp.elements[1].position = 0.85
    col_ramp.color_ramp.elements[1].color = (0.09, 0.16, 0.25, 1.0)
    ls.new(lw.outputs["Facing"], col_ramp.inputs["Fac"])
    ls.new(col_ramp.outputs["Color"], bsdf.inputs["Base Color"])

    a_ramp = ns.new("ShaderNodeValToRGB")
    a_ramp.color_ramp.elements[0].position = 0.0
    a_ramp.color_ramp.elements[0].color = (0.032, 0.032, 0.032, 1.0)
    a_ramp.color_ramp.elements[1].position = 0.84
    a_ramp.color_ramp.elements[1].color = (0.58, 0.58, 0.58, 1.0)
    ls.new(lw.outputs["Facing"], a_ramp.inputs["Fac"])

    mul = ns.new("ShaderNodeMath")
    mul.operation = "MULTIPLY"
    mul.inputs[1].default_value = 1.0
    ls.new(a_ramp.outputs["Color"], mul.inputs[0])
    ls.new(mul.outputs["Value"], bsdf.inputs["Alpha"])

    return mat, {"alpha": mul.inputs[1]}


def make_diaphragm_mat(
    name: str = "MAT-diaphragm",
    alpha: float = 0.12,
    render_method: str | None = "BLENDED",
    backface_culling: bool | None = False,
    transparency_overlap: bool | None = True,
) -> tuple[Any, dict[str, Any]]:
    """Very pale neutral diaphragm material designed to stay unobtrusive and fade to 0 in close-ups."""
    import bpy

    spec = ORGAN_COLOR_SPECS["diaphragm"]
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    _apply_transparency_mode(mat, alpha, render_method, backface_culling, transparency_overlap)
    bsdf = mat.node_tree.nodes["Principled BSDF"]
    set_input(bsdf, "Metallic", 0.0)
    set_input(bsdf, "Base Color", (*spec["base_linear"], 1.0))
    set_input(bsdf, "Roughness", spec["roughness"])
    set_input(bsdf, "Specular IOR Level", 0.15)
    set_input(bsdf, "Alpha", alpha)
    return mat, {"alpha": bsdf.inputs["Alpha"]}


def make_fresnel_vessel_mat(
    name: str,
    base_rgb: tuple[float, float, float],
    em_rgb: tuple[float, float, float],
    center_alpha: float = 0.26,
    edge_alpha: float = 0.90,
    render_method: str | None = "BLENDED",
    backface_culling: bool | None = False,
    transparency_overlap: bool | None = True,
) -> tuple[Any, dict[str, Any]]:
    """Translucent Fresnel blood vessel wall so internal metabolic particles remain legible."""
    import bpy

    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    _apply_transparency_mode(mat, center_alpha, render_method, backface_culling, transparency_overlap)
    ns, ls = mat.node_tree.nodes, mat.node_tree.links
    bsdf = ns["Principled BSDF"]
    set_input(bsdf, "Metallic", 0.0)
    set_input(bsdf, "Base Color", (*base_rgb, 1.0))
    set_input(bsdf, "Roughness", 0.38)
    set_input(bsdf, "Specular IOR Level", 0.25)
    set_input(bsdf, "Emission Color", (*em_rgb, 1.0))
    set_input(bsdf, "Emission Strength", 0.05)

    lw = ns.new("ShaderNodeLayerWeight")
    set_input(lw, "Blend", 0.36)
    ramp = ns.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.0
    ramp.color_ramp.elements[0].color = (center_alpha, center_alpha, center_alpha, 1.0)
    ramp.color_ramp.elements[1].position = 0.78
    ramp.color_ramp.elements[1].color = (edge_alpha, edge_alpha, edge_alpha, 1.0)
    mul = ns.new("ShaderNodeMath")
    mul.operation = "MULTIPLY"
    mul.inputs[1].default_value = 1.0
    ls.new(lw.outputs["Facing"], ramp.inputs["Fac"])
    ls.new(ramp.outputs["Color"], mul.inputs[0])
    ls.new(mul.outputs["Value"], bsdf.inputs["Alpha"])
    return mat, {"alpha": mul.inputs[1]}


def make_particle_mat(
    name: str,
    core_rgb: tuple[float, float, float],
    rim_rgb: tuple[float, float, float],
    emission: float = 0.08,
    alpha: float = 1.0,
    render_method: str | None = None,
    backface_culling: bool | None = None,
    transparency_overlap: bool | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Non-neon metabolic bead shader with darker Fresnel rim for crisp contrast on vessels & #F7F4EC."""
    import bpy

    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    _apply_transparency_mode(mat, alpha, render_method, backface_culling, transparency_overlap)
    ns, ls = mat.node_tree.nodes, mat.node_tree.links
    bsdf = ns["Principled BSDF"]
    set_input(bsdf, "Metallic", 0.0)
    set_input(bsdf, "Roughness", 0.38)
    set_input(bsdf, "Specular IOR Level", 0.25)
    set_input(bsdf, "Emission Color", (*core_rgb, 1.0))
    set_input(bsdf, "Emission Strength", emission)
    set_input(bsdf, "Alpha", alpha)

    lw = ns.new("ShaderNodeLayerWeight")
    set_input(lw, "Blend", 0.38)
    ramp = ns.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.42
    ramp.color_ramp.elements[0].color = (*core_rgb, 1.0)
    ramp.color_ramp.elements[1].position = 0.88
    ramp.color_ramp.elements[1].color = (*rim_rgb, 1.0)
    ls.new(lw.outputs["Facing"], ramp.inputs["Fac"])
    ls.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
    return mat, {"alpha": bsdf.inputs["Alpha"]}


def build_floor_shadow(
    col: Any,
    z_floor: float = -0.002,
    radius: float = 0.45,
) -> tuple[Any, Any]:
    """Soft quadratic contact shadow disc under the body silhouette on #F7F4EC."""
    import bmesh
    import bpy

    bm = bmesh.new()
    bmesh.ops.create_circle(bm, cap_ends=True, radius=radius, segments=48)
    me = bpy.data.meshes.new("GEO-floor_shadow")
    bm.to_mesh(me)
    bm.free()

    obj = bpy.data.objects.new("GEO-floor_shadow", me)
    col.objects.link(obj)
    obj.location = (0.0, 0.0, z_floor)

    mat = bpy.data.materials.new("MAT-floor_shadow")
    mat.use_nodes = True
    mat.surface_render_method = "BLENDED"
    mat.use_backface_culling = False
    ns, ls = mat.node_tree.nodes, mat.node_tree.links
    bsdf = ns["Principled BSDF"]
    set_input(bsdf, "Metallic", 0.0)
    set_input(bsdf, "Base Color", (0.06, 0.08, 0.11, 1.0))
    set_input(bsdf, "Roughness", 1.0)
    set_input(bsdf, "Specular IOR Level", 0.0)

    tex = ns.new("ShaderNodeTexCoord")
    mp = ns.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (1.1, 1.4, 1.0)
    grad = ns.new("ShaderNodeTexGradient")
    grad.gradient_type = "QUADRATIC_SPHERE"
    ramp = ns.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.0
    ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    ramp.color_ramp.elements[1].position = 1.0
    ramp.color_ramp.elements[1].color = (0.24, 0.24, 0.24, 1.0)
    mul = ns.new("ShaderNodeMath")
    mul.operation = "MULTIPLY"
    mul.inputs[1].default_value = 1.0

    ls.new(tex.outputs["Object"], mp.inputs["Vector"])
    ls.new(mp.outputs["Vector"], grad.inputs["Vector"])
    ls.new(grad.outputs["Fac"], ramp.inputs["Fac"])
    ls.new(ramp.outputs["Color"], mul.inputs[0])
    ls.new(mul.outputs["Value"], bsdf.inputs["Alpha"])

    obj.data.materials.append(mat)
    return obj, mul.inputs[1]


def get_material(preset: str, name: str | None = None, **overrides: Any) -> tuple[Any, dict[str, Any]]:
    """Build a named Netter preset material and return `(material, control_sockets)`."""
    mat_name = name or f"MAT-{preset}"
    rm = overrides.get("render_method")
    bc = overrides.get("backface_culling")
    to = overrides.get("transparency_overlap")

    if preset == "skin_glass":
        return make_skin_glass_mat(mat_name)
    if preset == "diaphragm":
        return make_diaphragm_mat(
            mat_name,
            alpha=float(overrides.get("alpha", 0.12)),
            render_method=rm if rm is not None else "BLENDED",
            backface_culling=bc if bc is not None else False,
            transparency_overlap=to if to is not None else True,
        )
    if preset == "kidney_medulla_pyramid":
        return make_kidney_pyramid_mat(
            mat_name,
            hilum_center=overrides.get("hilum_center", (0.0, 0.0, 0.0)),
            striation_freq=float(overrides.get("striation_freq", 48.0)),
            alpha=float(overrides.get("alpha", 1.0)),
            render_method=rm,
            backface_culling=bc,
            transparency_overlap=to,
        )
    if preset == "skeletal_muscle":
        return make_skeletal_muscle_mat(
            mat_name,
            fiber_axis_scale=overrides.get("fiber_axis_scale", (14.0, 14.0, 1.8)),
            alpha=float(overrides.get("alpha", 1.0)),
            render_method=rm,
            backface_culling=bc,
            transparency_overlap=to,
        )
    if preset in ("artery", "vein", "portal_vein", "heart"):
        s = ORGAN_COLOR_SPECS[preset]
        return make_fresnel_vessel_mat(
            mat_name,
            base_rgb=overrides.get("base_rgb", s["base_linear"]),
            em_rgb=overrides.get("em_rgb", s["em_linear"]),
            center_alpha=float(overrides.get("center_alpha", s["center_alpha"])),
            edge_alpha=float(overrides.get("edge_alpha", s["edge_alpha"])),
            render_method=rm if rm is not None else "BLENDED",
            backface_culling=bc if bc is not None else False,
            transparency_overlap=to if to is not None else True,
        )
    if preset in PARTICLE_COLOR_SPECS:
        p = PARTICLE_COLOR_SPECS[preset]
        return make_particle_mat(
            mat_name,
            core_rgb=overrides.get("core_rgb", p["core_linear"]),
            rim_rgb=overrides.get("rim_rgb", p["rim_linear"]),
            emission=float(overrides.get("emission", p["emission"])),
            alpha=float(overrides.get("alpha", 1.0)),
            render_method=rm,
            backface_culling=bc,
            transparency_overlap=to,
        )
    if preset in ORGAN_COLOR_SPECS:
        s = ORGAN_COLOR_SPECS[preset]
        return make_netter_organ_mat(
            mat_name,
            base_rgb=overrides.get("base_rgb", s["base_linear"]),
            wash_rgb=overrides.get("wash_rgb", s["wash_linear"]),
            roughness=float(overrides.get("roughness", s.get("roughness", 0.52))),
            noise_macro=float(overrides.get("noise_macro", s.get("noise_macro", 16.0))),
            noise_micro=float(overrides.get("noise_micro", s.get("noise_micro", 70.0))),
            bump_strength=float(overrides.get("bump_strength", s.get("bump_strength", 0.07))),
            ao_dist=float(overrides.get("ao_dist", s.get("ao_dist", 0.045))),
            ao_fac=float(overrides.get("ao_fac", s.get("ao_fac", 0.36))),
            edge_darken=float(overrides.get("edge_darken", s.get("edge_darken", 0.76))),
            sss=float(overrides.get("sss", s.get("sss", 0.03))),
            coat=float(overrides.get("coat", s.get("coat", 0.06))),
            alpha=float(overrides.get("alpha", s.get("alpha", 1.0))),
            rim_rgb=overrides.get("rim_rgb", s.get("rim_rgb")),
            render_method=rm,
            backface_culling=bc,
            transparency_overlap=to,
        )
    raise KeyError(
        f"Unknown material preset {preset!r}. Available: "
        f"{sorted(list(ORGAN_COLOR_SPECS.keys()) + list(PARTICLE_COLOR_SPECS.keys()))}"
    )


def build_standard_palette() -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Build all standard Netter organ, vessel, and particle materials at once."""
    materials: dict[str, Any] = {}
    sockets: dict[str, dict[str, Any]] = {}
    for key in list(ORGAN_COLOR_SPECS.keys()) + list(PARTICLE_COLOR_SPECS.keys()):
        mat, socks = get_material(key)
        materials[key] = mat
        sockets[key] = socks
    return materials, sockets


def make_kidney_papilla_mat(name: str = "MAT-kidney_papilla") -> tuple[Any, dict[str, Any]]:
    """Create the solid opaque Netter renal papilla material."""
    return make_netter_organ_mat(
        name,
        base_rgb=(0.66, 0.36, 0.28),
        wash_rgb=(0.50, 0.24, 0.19),
        roughness=0.50,
        noise_macro=40.0,
        noise_micro=110.0,
        bump_strength=0.05,
        ao_dist=0.012,
        ao_fac=0.28,
        edge_darken=0.80,
        sss=0.03,
        coat=0.08,
        alpha=1.0,
        render_method="DITHERED",
        backface_culling=False,
        transparency_overlap=True,
    )


def make_kidney_cutaway_materials(
    hilum_center: tuple[float, float, float],
    side: str,
) -> dict[str, Any]:
    """Build all Netter materials and control sockets needed by `build_hubmap_kidney_cutaway`."""
    cortex_spec = ORGAN_COLOR_SPECS["kidney_cortex"]
    suffix = side.upper()
    mat_outer, s_outer = get_material(
        "kidney_outer",
        f"MAT-kidney_outer_{suffix}",
        alpha=1.0,
        render_method="DITHERED",
        backface_culling=False,
        transparency_overlap=True,
    )
    mat_cap, s_cap = get_material(
        "kidney_outer",
        f"MAT-kidney_cap_{suffix}",
        alpha=0.98,
        render_method="BLENDED",
        backface_culling=False,
        transparency_overlap=True,
    )
    mat_cortex, s_cortex = get_material(
        "kidney_cortex",
        f"MAT-kidney_cortex_{suffix}",
        alpha=1.0,
        render_method="DITHERED",
        backface_culling=False,
        transparency_overlap=True,
    )
    mat_column, s_column = get_material(
        "kidney_cortex",
        f"MAT-kidney_column_{suffix}",
        base_rgb=cortex_spec["base_linear"],
        wash_rgb=cortex_spec["wash_linear"],
        alpha=1.0,
        render_method="DITHERED",
        backface_culling=False,
        transparency_overlap=True,
    )
    mat_pyramid, s_pyramid = get_material(
        "kidney_medulla_pyramid",
        f"MAT-kidney_pyramid_{suffix}",
        hilum_center=hilum_center,
        striation_freq=48.0,
        alpha=1.0,
        render_method="DITHERED",
    )
    mat_papilla, s_papilla = make_kidney_papilla_mat(f"MAT-kidney_papilla_{suffix}")
    mat_hilum, s_hilum = get_material(
        "fat",
        f"MAT-kidney_hilum_fat_{suffix}",
        alpha=1.0,
        render_method="DITHERED",
        backface_culling=False,
        transparency_overlap=True,
    )
    mat_rp, s_rp = get_material(
        "renal_pelvis",
        f"MAT-renal_pelvis_{suffix}",
        alpha=1.0,
        render_method="DITHERED",
        backface_culling=False,
        transparency_overlap=True,
    )
    return {
        "outer": mat_outer,
        "cap": mat_cap,
        "cortex": mat_cortex,
        "column": mat_column,
        "pyramid": mat_pyramid,
        "papilla": mat_papilla,
        "hilum": mat_hilum,
        "renal_pelvis": mat_rp,
        "sockets": {
            "outer": s_outer,
            "cap": s_cap,
            "cortex": s_cortex,
            "column": s_column,
            "pyramid": s_pyramid,
            "papilla": s_papilla,
            "hilum": s_hilum,
            "renal_pelvis": s_rp,
        },
    }


def make_muscle_cut_face_mat(name: str = "MAT-muscle_cut_face") -> tuple[Any, dict[str, Any]]:
    """Create the solid opaque Netter skeletal muscle cutaway cross-section material."""
    return make_netter_organ_mat(
        name,
        base_rgb=(0.30, 0.055, 0.048),
        wash_rgb=(0.18, 0.028, 0.025),
        roughness=0.58,
        noise_macro=45.0,
        noise_micro=140.0,
        bump_strength=0.10,
        ao_dist=0.015,
        ao_fac=0.38,
        edge_darken=0.78,
        sss=0.03,
        coat=0.05,
        alpha=1.0,
        render_method="DITHERED",
    )


__all__ = [
    "ORGAN_COLOR_SPECS",
    "PARTICLE_COLOR_SPECS",
    "TRANSPARENCY_POLICY",
    "build_floor_shadow",
    "build_standard_palette",
    "get_material",
    "make_diaphragm_mat",
    "make_fresnel_vessel_mat",
    "make_kidney_cutaway_materials",
    "make_kidney_papilla_mat",
    "make_kidney_pyramid_mat",
    "make_muscle_cut_face_mat",
    "make_netter_organ_mat",
    "make_particle_mat",
    "make_skeletal_muscle_mat",
    "make_skin_glass_mat",
]
