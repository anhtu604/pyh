import React from 'react';
import type {OrganProps} from './ArterySection';
import {DiagramAnnotations, ProcessArrow, resolveCuesForLabels, type DiagramLabels} from './annotations';
import {ENTITY_COLORS} from './entityColors';
import {brand} from './palette';
import {fourTones, mixHex, smoothstep} from './shade';
import {hexToRgba} from '../style/pyhStyle';

/**
 * Qualitative 2D anatomy & mechanism diagram: small intestinal epithelium and capillaries.
 * Evidence basis (PB-N01 revision 001):
 * - M01 (E11: DOI 10.1016/j.apsb.2016.09.005): polarized enterocyte barrier separating
 *   intestinal lumen from underlying tissue and capillary network.
 * - M02 (E11; E04: DOI 10.1016/j.ejps.2021.105812): small-molecule oral drugs dissolve
 *   in the lumen and cross the intestinal epithelium into capillaries.
 * - M03 (E12: DOI 10.1186/s13613-020-00762-9; E07: DOI 10.1081/clt-200051867): porous
 *   activated charcoal stays inside the lumen, adsorbing toxins without entering blood.
 * - M05 (E01: DOI 10.1080/15563650.2025.2609807): remaining luminal drug can continue
 *   crossing the epithelium into capillaries.
 * Qualitative only: no numerical scales, percentages, or specific drug/toxin names.
 */

export const CONTENT_BOX = {left: 28, top: 28, width: 504, height: 504};

/**
 * Reveal each cue within the first 40% of its cue window (<= 18 frames = 0.60 s on a
 * 45-frame / 1.5 s cue at 30 fps), then hold completely still (FX2, 2026-12-12).
 */
export const REVEAL_WINDOW_RATIO = 0.4;

export const CUE_ACTIONS = ['lumen', 'epithelium', 'capillary', 'absorb', 'charcoal_bind'] as const;

export const FOCUS_REGIONS = {
  overview: {left: 0, top: 0, width: 560, height: 560},
  lumen: {left: 32, top: 32, width: 496, height: 210},
  epithelium: {left: 36, top: 196, width: 488, height: 194},
  capillary: {left: 36, top: 356, width: 488, height: 176},
  absorption: {left: 36, top: 84, width: 276, height: 444},
  charcoal: {left: 276, top: 36, width: 256, height: 344},
};

export const LABELS: DiagramLabels = {
  lumen: {
    text: 'Lòng ruột non',
    region: 'lumen',
    x: 36,
    y: 36,
    width: 170,
    height: 36,
    anchor: [104, 120],
    target: 'lumen',
    requires: 'lumen',
    targetBox: {left: 32, top: 32, width: 496, height: 222},
  },
  charcoal: {
    text: 'Than bám, không qua',
    region: 'charcoal',
    x: 294,
    y: 36,
    width: 230,
    height: 36,
    anchor: [434, 118],
    target: 'charcoal',
    requires: 'charcoal_bind',
    targetBox: {left: 380, top: 96, width: 128, height: 100},
  },
  microvilli: {
    text: 'Vi nhung mao',
    region: 'epithelium',
    x: 184,
    y: 168,
    width: 150,
    height: 36,
    anchor: [262, 232],
    target: 'microvilli',
    requires: 'epithelium',
    targetBox: {left: 251, top: 222, width: 56, height: 26},
  },
  epithelium: {
    text: 'Tế bào biểu mô',
    region: 'epithelium',
    x: 214,
    y: 374,
    width: 172,
    height: 36,
    anchor: [279, 286],
    target: 'epithelium',
    requires: 'epithelium',
    targetBox: {left: 248, top: 246, width: 62, height: 108},
  },
  absorption: {
    text: 'Hấp thu vào máu',
    region: 'absorption',
    x: 36,
    y: 488,
    width: 188,
    height: 36,
    anchor: [212, 454],
    target: 'absorption',
    requires: 'absorb',
    targetBox: {left: 147, top: 180, width: 266, height: 282},
  },
  capillary: {
    text: 'Mao mạch',
    region: 'capillary',
    x: 374,
    y: 488,
    width: 150,
    height: 36,
    anchor: [442, 454],
    target: 'capillary',
    requires: 'capillary',
    targetBox: {left: 40, top: 375, width: 480, height: 95},
  },
};

const clamp01 = (v: number): number => Math.max(0, Math.min(1, v));
const lerp = (a: number, b: number, t: number): number => a + (b - a) * t;
export const revealEase = (raw: number): number =>
  smoothstep(clamp01(raw / REVEAL_WINDOW_RATIO));

const charcoalTones = fourTones(brand.charcoal);
const tealTones = fourTones(brand.teal);
const yellowTones = fourTones(brand.yellow);
const navyTones = fourTones(brand.navy);

const lumenBg = mixHex(brand.off_white, brand.teal, 0.06);
const lumenBand = mixHex(brand.off_white, brand.teal, 0.14);
const laminaBg = mixHex(brand.off_white, brand.teal, 0.2);
const laminaDeep = mixHex(brand.off_white, brand.teal, 0.3);
const microvilliFill = mixHex(brand.off_white, ENTITY_COLORS.tissue_normal.hex, 0.24);
const cellFill = mixHex(brand.off_white, ENTITY_COLORS.tissue_normal.hex, 0.36);
const cellShade = mixHex(brand.off_white, ENTITY_COLORS.tissue_normal.hex, 0.48);
const cellBasalShade = mixHex(brand.off_white, ENTITY_COLORS.tissue_normal.hex, 0.58);
/** Bright hollow pore cavity tones inside dark charcoal granules (consistent with FX.6). */
const poreCavityFill = mixHex(brand.charcoal, brand.off_white, 0.8);
const poreInnerFill = mixHex(brand.charcoal, brand.off_white, 0.66);

/** Seven polarized columnar enterocytes forming a continuous mucosal barrier across the lumen. */
const ENTEROCYTE_XS = [50, 116, 182, 248, 314, 380, 446] as const;

const BASEMENT_MEMBRANE_PATH =
  'M32 356 Q104 362 178 355 T326 357 T474 355 Q504 354 528 357';

/** Free dissolved drug/toxin particles suspended in the intestinal lumen (clear of label boxes). */
const LUMEN_FREE_PARTICLES = [
  [76, 108],
  [124, 96],
  [168, 126],
  [84, 162],
  [148, 152],
  [232, 114],
  [284, 134],
] as const;

/** Additional luminal particles shown qualitatively when state === 'diseased' (overdose load). */
const LUMEN_EXCESS_PARTICLES = [
  [64, 136],
  [112, 184],
  [202, 98],
  [262, 102],
  [316, 116],
] as const;

/** Sub-epithelial capillary arches reaching toward the basolateral enterocyte surface. */
const CAPILLARY_ARCH_PATHS = [
  'M114 454 C114 408 128 386 152 386 C176 386 190 408 190 454',
  'M404 454 C404 410 418 388 442 388 C466 388 480 410 480 454',
] as const;

/** Static flat-shaded blood flow cells along the main capillary lumen (no drift). */
const CAPILLARY_BLOOD_CELLS = [
  [84, 454, -4],
  [136, 455, 3],
  [262, 453, -3],
  [352, 455, 4],
  [468, 453, -2],
  [496, 455, 3],
] as const;

/** Endothelial wall nuclei lining the capillary wall. */
const ENDOTHELIAL_NUCLEI = [
  [92, 442, 0],
  [152, 386, 0],
  [248, 442, 0],
  [336, 466, 0],
  [442, 388, 0],
  [468, 442, 0],
] as const;

/**
 * Drug/toxin particles crossing the epithelial barrier into the capillary bloodstream (absorption).
 * Includes particles already downstream inside the capillary where charcoal cannot reach.
 */
const ABSORB_PARTICLES = [
  {from: [156, 180], to: [156, 212], compartment: 'lumen-entry'},
  {from: [156, 240], to: [156, 272], compartment: 'epithelium'},
  {from: [156, 302], to: [156, 334], compartment: 'epithelium'},
  {from: [156, 362], to: [156, 386], compartment: 'capillary-entry'},
  {from: [182, 412], to: [188, 434], compartment: 'capillary'},
  {from: [204, 454], to: [232, 454], compartment: 'capillary'},
  {from: [300, 454], to: [332, 454], compartment: 'capillary'},
  {from: [374, 454], to: [406, 454], compartment: 'capillary'},
] as const;

/** Branching bright hollow pore cavities carved into the primary and secondary charcoal granules. */
const PRIMARY_PORE_PATHS = [
  // Left open pore mouth at (390,136)..(390,154) branching inward
  'M390 136 C410 136 424 134 434 126 C440 121 446 126 441 134 C436 140 434 144 442 146 C452 148 462 146 468 148 C472 150 470 158 462 158 C448 158 434 156 422 154 C410 152 400 154 390 154',
  // Upper-right pore mouth at (464,104)..(482,114)
  'M464 104 C456 118 450 130 446 140 C444 146 453 150 458 144 C464 136 470 126 482 114',
  // Lower-right pore mouth at (498,158)..(486,176)
  'M498 158 C482 156 468 158 456 164 C448 168 452 178 460 175 C470 172 478 172 486 176',
] as const;

const SECONDARY_PORE_PATH =
  'M347 166 C358 164 368 162 376 160 C382 159 384 168 377 171 C368 174 358 175 348 178';

/** Drug/toxin particles bound onto charcoal outer rim and inside bright pore mouths (strictly in lumen, y < 200). */
const CHARCOAL_BOUND_PARTICLES = [
  {from: [370, 114], to: [396, 122], location: 'outer'},
  {from: [386, 144], to: [416, 145], location: 'inner-pore'},
  {from: [436, 149], to: [454, 152], location: 'inner-pore'},
  {from: [484, 102], to: [466, 122], location: 'inner-pore'},
  {from: [506, 134], to: [492, 138], location: 'outer'},
  {from: [486, 184], to: [466, 170], location: 'inner-pore'},
  {from: [344, 154], to: [364, 166], location: 'inner-pore'},
  {from: [338, 184], to: [358, 184], location: 'outer'},
] as const;

/** Faint dashed ghost circles showing depleted free drug particles near charcoal in the lumen. */
const DEPLETED_LUMINAL_GHOSTS = [
  [346, 108],
  [364, 128],
  [504, 114],
] as const;

const buildMicrovilliPath = (cellX: number): string => {
  // 6 rounded finger-like microvilli across the apical membrane of each 62px-wide enterocyte (y=224..247).
  const pitches = [4, 13, 22, 31, 40, 49];
  const segments = pitches.map(
    (dx) =>
      `L${cellX + dx} 246 L${cellX + dx} 230 Q${cellX + dx + 4.5} 222 ${cellX + dx + 9} 230 L${cellX + dx + 9} 246`,
  );
  return `M${cellX + 3} 248 ${segments.join(' ')} L${cellX + 59} 248 Z`;
};

export const SmallIntestinalEpitheliumAndCapillaries: React.FC<OrganProps> = ({
  state,
  severity,
  cueProgress,
  visibleLabels = [],
}) => {
  // FX2 (bác sĩ 2026-12-12, 1a): mỗi phần lộ ngắn (<= 0,6 s) đúng cue rồi ĐỨNG YÊN.
  // Không trôi, không loop, không pulse lặp; không dùng useCurrentFrame.
  const loadLevel = state === 'diseased' ? clamp01(severity) : 0;

  const {
    lumen,
    epithelium,
    capillary,
    absorb,
    charcoal_bind: charcoalBind,
  } = resolveCuesForLabels(CUE_ACTIONS, cueProgress, LABELS, visibleLabels, 1);

  const lumenEase = revealEase(lumen);
  const epitheliumEase = revealEase(epithelium);
  const capillaryEase = revealEase(capillary);
  const absorbEase = revealEase(absorb);
  const charcoalEase = revealEase(charcoalBind);

  const particleRadius = 6.5 + loadLevel * 0.8;

  return (
    <svg
      viewBox="0 0 560 560"
      width="100%"
      height="100%"
      role="img"
      aria-label="Biểu mô ruột non, vi nhung mao, mao mạch và cơ chế hấp thu so với than hoạt tính giữ chất trong lòng ruột"
      data-state={state}
      data-severity={loadLevel}
    >
      {/* 1. Outer anatomical cutaway window */}
      <g data-layer="stage-frame">
        <rect
          x="32"
          y="32"
          width="504"
          height="504"
          rx="30"
          fill={hexToRgba(brand.navy, 0.14)}
        />
        <rect
          x="28"
          y="28"
          width="504"
          height="504"
          rx="30"
          fill={brand.off_white}
          stroke={brand.navy}
          strokeWidth="2.6"
        />
        <rect
          x="34"
          y="34"
          width="492"
          height="492"
          rx="24"
          fill="none"
          stroke={hexToRgba(brand.navy, 0.14)}
          strokeWidth="1.2"
        />
      </g>

      {/* 2. Small intestinal lumen & dissolved drug/toxin particles — cue: lumen */}
      <g data-layer="intestinal-lumen">
        {lumen > 0 && (
          <g data-cue="lumen" data-label-target="lumen" opacity={lumenEase}>
            <path
              d="M32 58 Q32 32 58 32 H502 Q528 32 528 58 V254 H32 Z"
              fill={lumenBg}
            />
            <path
              d="M34 156 Q162 142 280 156 T526 152 V254 H34 Z"
              fill={lumenBand}
              opacity="0.65"
            />
            {/* Calm static luminal fluid streamlines */}
            <path
              d="M50 108 Q168 94 290 108 T506 102"
              fill="none"
              stroke={hexToRgba(brand.teal, 0.28)}
              strokeWidth="2"
              strokeLinecap="round"
            />
            <path
              d="M52 150 Q152 138 256 150 T498 146"
              fill="none"
              stroke={hexToRgba(brand.teal, 0.24)}
              strokeWidth="1.8"
              strokeLinecap="round"
            />
            <path
              d="M52 198 Q144 188 232 198"
              fill="none"
              stroke={hexToRgba(brand.teal, 0.2)}
              strokeWidth="1.6"
              strokeLinecap="round"
            />
            {/* Dissolved free particles in the intestinal lumen */}
            <g transform={`translate(0 ${Number(((1 - lumenEase) * -6).toFixed(2))})`}>
              {LUMEN_FREE_PARTICLES.map(([cx, cy], idx) => (
                <g key={`lumen-p-${idx}`} data-particle-zone="lumen">
                  <circle
                    cx={cx}
                    cy={cy}
                    r={particleRadius}
                    fill={brand.yellow}
                    stroke={brand.navy}
                    strokeWidth="1.8"
                  />
                  <circle
                    cx={cx - 1.8}
                    cy={cy - 1.8}
                    r="2"
                    fill={yellowTones[0]}
                  />
                </g>
              ))}
              {loadLevel > 0.2 &&
                LUMEN_EXCESS_PARTICLES.map(([cx, cy], idx) => (
                  <g key={`lumen-excess-${idx}`} data-particle-zone="lumen-excess">
                    <circle
                      cx={cx}
                      cy={cy}
                      r={particleRadius - 0.5}
                      fill={brand.yellow}
                      stroke={brand.navy}
                      strokeWidth="1.7"
                    />
                    <circle
                      cx={cx - 1.6}
                      cy={cy - 1.6}
                      r="1.8"
                      fill={yellowTones[0]}
                    />
                  </g>
                ))}
            </g>
          </g>
        )}
      </g>

      {/* 3. Mucosal epithelium (polarized enterocytes + microvilli brush border + lamina propria) — cue: epithelium */}
      <g data-layer="intestinal-epithelium">
        {epithelium > 0 && (
          <g
            data-cue="epithelium"
            opacity={epitheliumEase}
            transform={`translate(0 ${Number(((1 - epitheliumEase) * 6).toFixed(2))})`}
          >
            {/* Lamina propria sub-epithelial tissue compartment */}
            <path
              d={`${BASEMENT_MEMBRANE_PATH} V502 Q528 528 502 528 H58 Q32 528 32 502 Z`}
              fill={laminaBg}
            />
            <path
              d="M32 426 Q160 416 280 428 T528 424 V502 Q528 528 502 528 H58 Q32 528 32 502 Z"
              fill={laminaDeep}
              opacity="0.65"
            />
            {/* Delicate connective-tissue fibers in lamina propria */}
            <path
              d="M48 378 Q128 368 214 380 M312 374 Q404 366 508 378 M52 486 Q196 478 332 488 T506 484"
              fill="none"
              stroke={hexToRgba(brand.navy, 0.18)}
              strokeWidth="1.4"
              strokeLinecap="round"
            />

            {/* Single continuous layer of 7 polarized columnar enterocytes */}
            {ENTEROCYTE_XS.map((x, idx) => {
              // Offset nucleus slightly in Enterocyte 1 so the trans-epithelial absorption path stays unobstructed.
              const nucleusCx = idx === 1 ? x + 21 : x + 31;
              return (
                <g key={x} data-enterocyte={idx}>
                  {/* Apical microvilli brush border (vi nhung mao) facing the lumen */}
                  <path
                    data-microvilli="true"
                    data-label-target={idx === 3 ? 'microvilli' : undefined}
                    d={buildMicrovilliPath(x)}
                    fill={microvilliFill}
                    stroke={brand.navy}
                    strokeWidth="1.4"
                    strokeLinejoin="round"
                  />
                  {/* Columnar enterocyte body */}
                  <rect
                    data-label-target={idx === 3 ? 'epithelium' : undefined}
                    x={x}
                    y="246"
                    width="62"
                    height="108"
                    rx="7"
                    fill={idx % 2 === 0 ? cellFill : cellShade}
                    stroke={brand.navy}
                    strokeWidth="1.9"
                  />
                  {/* Left lit facet for crisp 4-tone flat craft */}
                  <rect
                    x={x + 4}
                    y="251"
                    width="14"
                    height="98"
                    rx="4"
                    fill={hexToRgba(brand.off_white, 0.44)}
                  />
                  {/* Basal cytoplasm tone band */}
                  <rect
                    x={x + 2}
                    y="334"
                    width="58"
                    height="18"
                    rx="4"
                    fill={cellBasalShade}
                    opacity="0.45"
                  />
                  {/* Basally-positioned oval enterocyte nucleus */}
                  <ellipse
                    cx={nucleusCx}
                    cy="322"
                    rx="11"
                    ry="15"
                    fill={tealTones[2]}
                    stroke={brand.navy}
                    strokeWidth="1.3"
                  />
                  <ellipse
                    cx={nucleusCx - 3}
                    cy="317"
                    rx="4"
                    ry="5.5"
                    fill={tealTones[0]}
                    opacity="0.72"
                  />
                  {/* Apical tight-junction cap sealing adjacent enterocytes */}
                  {idx < ENTEROCYTE_XS.length - 1 && (
                    <rect
                      data-tight-junction="true"
                      x={x + 61}
                      y="249"
                      width="6"
                      height="15"
                      rx="2"
                      fill={navyTones[1]}
                    />
                  )}
                </g>
              );
            })}

            {/* Continuous basement membrane separating epithelium from underlying tissue */}
            <path
              data-basement-membrane="true"
              d={BASEMENT_MEMBRANE_PATH}
              fill="none"
              stroke={brand.navy}
              strokeWidth="2.6"
              strokeLinecap="round"
            />
          </g>
        )}
      </g>

      {/* 4. Sub-epithelial capillary plexus inside lamina propria — cue: capillary */}
      <g data-layer="submucosal-capillaries">
        {capillary > 0 && (
          <g data-cue="capillary" data-label-target="capillary" opacity={capillaryEase}>
            {/* Pass 1: Soft shadow & outer navy vessel outlines (arches + main trunk seamlessly joined) */}
            <path
              d="M56 456 H504"
              fill="none"
              stroke={hexToRgba(brand.navy, 0.2)}
              strokeWidth="36"
              strokeLinecap="round"
            />
            {CAPILLARY_ARCH_PATHS.map((d, idx) => (
              <path
                key={`arch-navy-${idx}`}
                data-capillary-arch={idx}
                d={d}
                fill="none"
                stroke={brand.navy}
                strokeWidth="22"
                strokeLinecap="round"
              />
            ))}
            <path
              d="M56 454 H504"
              fill="none"
              stroke={brand.navy}
              strokeWidth="32"
              strokeLinecap="round"
            />

            {/* Pass 2: Deep teal endothelial wall (arches + main trunk) */}
            {CAPILLARY_ARCH_PATHS.map((d, idx) => (
              <path
                key={`arch-wall-${idx}`}
                d={d}
                fill="none"
                stroke={tealTones[3]}
                strokeWidth="17"
                strokeLinecap="round"
              />
            ))}
            <path
              d="M56 454 H504"
              fill="none"
              stroke={tealTones[3]}
              strokeWidth="26"
              strokeLinecap="round"
            />

            {/* Pass 3: Continuous blood-flow lumen (seamless open arch-to-trunk junctions) */}
            {CAPILLARY_ARCH_PATHS.map((d, idx) => (
              <path
                key={`arch-lumen-${idx}`}
                d={d}
                fill="none"
                stroke={ENTITY_COLORS.blood_flow.hex}
                strokeWidth="12"
                strokeLinecap="round"
              />
            ))}
            <path
              d="M56 454 H504"
              fill="none"
              stroke={ENTITY_COLORS.blood_flow.hex}
              strokeWidth="20"
              strokeLinecap="round"
            />

            {/* Pass 4: Specular inner lumen sheen */}
            {CAPILLARY_ARCH_PATHS.map((d, idx) => (
              <path
                key={`arch-sheen-${idx}`}
                d={d}
                fill="none"
                stroke={hexToRgba(brand.off_white, 0.42)}
                strokeWidth="4"
                strokeLinecap="round"
              />
            ))}
            <path
              d="M66 448 H494"
              fill="none"
              stroke={hexToRgba(brand.off_white, 0.45)}
              strokeWidth="5.5"
              strokeLinecap="round"
            />

            {/* Endothelial wall nuclei */}
            {ENDOTHELIAL_NUCLEI.map(([cx, cy, deg], idx) => (
              <g key={`endo-${idx}`} transform={`translate(${cx} ${cy}) rotate(${deg})`}>
                <ellipse rx="9" ry="3" fill={tealTones[0]} opacity="0.85" />
                <ellipse rx="5" ry="1.6" fill={brand.navy} />
              </g>
            ))}

            {/* Static flat-shaded blood flow cells (no drift, no loop) */}
            {CAPILLARY_BLOOD_CELLS.map(([cx, cy, deg], idx) => (
              <g key={`rbc-${idx}`} transform={`translate(${cx} ${cy}) rotate(${deg})`}>
                <ellipse rx="9.5" ry="5.5" fill={brand.navy} />
                <ellipse cy="-0.4" rx="8" ry="4.4" fill={tealTones[1]} />
                <ellipse cy="-0.8" rx="3.8" ry="1.8" fill={brand.off_white} />
              </g>
            ))}
          </g>
        )}
      </g>

      {/* 5. Drug/toxin absorption crossing epithelium into capillaries — cue: absorb */}
      <g data-layer="mucosal-absorption">
        {absorb > 0 && (
          <g data-cue="absorb" data-label-target="absorption" opacity={absorbEase}>
            {/* Trans-epithelial absorption arrow: lumen -> enterocyte -> sub-epithelial capillary lumen */}
            <path
              d="M156 186 V389 M147 378 L156 389 L165 378"
              fill="none"
              stroke={brand.navy}
              strokeWidth="7"
              strokeLinecap="round"
              strokeLinejoin="round"
              opacity="0.32"
            />
            <ProcessArrow
              visible={absorb > 0}
              d="M156 186 V389 M147 378 L156 389 L165 378"
            />

            {/* Capillary bloodstream flow arrow carrying absorbed drug away from lumen */}
            <path
              d="M188 454 H292 M281 446 L292 454 L281 462"
              fill="none"
              stroke={brand.navy}
              strokeWidth="7"
              strokeLinecap="round"
              strokeLinejoin="round"
              opacity="0.35"
            />
            <ProcessArrow
              visible={absorb > 0}
              d="M188 454 H292 M281 446 L292 454 L281 462"
            />

            {/* Drug/toxin particles traversing the epithelium and circulating inside capillaries */}
            {ABSORB_PARTICLES.map((p, idx) => {
              const cx = Number(lerp(p.from[0], p.to[0], absorbEase).toFixed(2));
              const cy = Number(lerp(p.from[1], p.to[1], absorbEase).toFixed(2));
              return (
                <g key={`abs-${idx}`} data-absorb-compartment={p.compartment}>
                  <circle
                    cx={cx}
                    cy={cy}
                    r={particleRadius}
                    fill={brand.yellow}
                    stroke={brand.navy}
                    strokeWidth="1.9"
                  />
                  <circle
                    cx={cx - 1.8}
                    cy={cy - 1.8}
                    r="2"
                    fill={yellowTones[0]}
                  />
                </g>
              );
            })}
          </g>
        )}
      </g>

      {/* 6. Activated charcoal staying inside lumen, binding toxins, blocked from crossing — cue: charcoal_bind */}
      <g data-layer="charcoal-adsorption-barrier">
        {charcoalBind > 0 && (
          <g data-cue="charcoal_bind" opacity={charcoalEase}>
            {/* Dashed ghosts indicating reduced free luminal drug around charcoal */}
            {DEPLETED_LUMINAL_GHOSTS.map(([cx, cy], idx) => (
              <circle
                key={`ghost-${idx}`}
                cx={cx}
                cy={cy}
                r="6.2"
                fill="none"
                stroke={hexToRgba(brand.navy, 0.35)}
                strokeWidth="1.4"
                strokeDasharray="3 3"
              />
            ))}

            {/* Secondary porous activated charcoal granule strictly in lumen (y <= 196 < microvilli 224) */}
            <g data-charcoal-granule="secondary">
              <path
                d="M352 150 Q372 138 390 150 Q402 166 392 184 Q374 198 354 190 Q340 176 352 150 Z"
                fill={hexToRgba(brand.navy, 0.18)}
                transform="translate(3 4)"
              />
              <path
                d="M352 150 Q372 138 390 150 Q402 166 392 184 Q374 198 354 190 Q340 176 352 150 Z"
                fill={charcoalTones[3]}
                stroke={brand.night}
                strokeWidth="2.1"
              />
              <path
                d="M356 155 Q372 145 386 155 Q394 166 386 180 Q372 190 358 184 Q347 174 356 155 Z"
                fill={charcoalTones[2]}
              />
              <path
                d="M360 160 Q372 152 382 158 Q386 164 374 166 Q362 168 356 174 Q354 166 360 160 Z"
                fill={charcoalTones[0]}
                opacity="0.4"
              />
              <path
                data-pore-cavity="true"
                d={SECONDARY_PORE_PATH}
                fill={poreCavityFill}
                stroke={brand.night}
                strokeWidth="1.6"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </g>

            {/* Primary porous activated charcoal granule strictly in lumen (y <= 192 < microvilli 224) */}
            <g data-charcoal-granule="primary" data-label-target="charcoal">
              <path
                d="M402 114 Q436 96 476 108 Q508 122 504 156 Q498 186 458 192 Q414 196 394 170 Q380 140 402 114 Z"
                fill={hexToRgba(brand.navy, 0.2)}
                transform="translate(4 5)"
              />
              <path
                d="M402 114 Q436 96 476 108 Q508 122 504 156 Q498 186 458 192 Q414 196 394 170 Q380 140 402 114 Z"
                fill={charcoalTones[3]}
                stroke={brand.night}
                strokeWidth="2.3"
              />
              <path
                d="M407 120 Q438 104 472 114 Q498 126 495 154 Q490 180 456 185 Q418 188 402 166 Q390 142 407 120 Z"
                fill={charcoalTones[2]}
              />
              <path
                d="M412 125 Q438 112 466 120 Q486 130 484 150 Q478 170 450 174 Q420 176 410 158 Q402 140 412 125 Z"
                fill={charcoalTones[1]}
              />
              <path
                d="M414 126 Q438 114 466 122 Q482 128 482 142 Q452 134 426 142 Q410 148 404 160 Q402 140 414 126 Z"
                fill={charcoalTones[0]}
                opacity="0.45"
              />
              {PRIMARY_PORE_PATHS.map((d, idx) => (
                <path
                  key={`c-pore-${idx}`}
                  data-pore-cavity="true"
                  d={d}
                  fill={poreCavityFill}
                  stroke={brand.night}
                  strokeWidth="1.7"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              ))}
              <path
                d="M446 148 C456 148 464 148 468 152 C464 156 456 156 446 155 Z"
                fill={poreInnerFill}
              />
            </g>

            {/* Adsorption arrows directing luminal toxin particles onto the charcoal surface/pores */}
            <ProcessArrow
              visible={charcoalBind > 0}
              d="M350 112 L384 126 M374 128 L384 126 L379 116"
            />
            <ProcessArrow
              visible={charcoalBind > 0}
              d="M498 94 L479 110 M481 99 L479 110 L490 109"
            />

            {/* Drug/toxin particles bound onto charcoal outer surface & inside pore cavities */}
            {CHARCOAL_BOUND_PARTICLES.map((m, idx) => {
              const cx = Number(lerp(m.from[0], m.to[0], charcoalEase).toFixed(2));
              const cy = Number(lerp(m.from[1], m.to[1], charcoalEase).toFixed(2));
              return (
                <g key={`cb-${idx}`} data-charcoal-bound={m.location}>
                  <circle
                    cx={cx}
                    cy={cy}
                    r={particleRadius - 0.5}
                    fill={brand.yellow}
                    stroke={brand.navy}
                    strokeWidth="1.8"
                  />
                  <circle
                    cx={cx - 1.6}
                    cy={cy - 1.6}
                    r="1.8"
                    fill={yellowTones[0]}
                  />
                </g>
              );
            })}

            {/* Luminal retention barrier cue: charcoal stops above microvilli and never enters blood */}
            <g data-barrier-stop="true">
              <path
                d="M326 218 H508"
                fill="none"
                stroke={brand.off_white}
                strokeWidth="5"
                strokeLinecap="round"
              />
              <path
                d="M326 218 H508"
                fill="none"
                stroke={brand.navy}
                strokeWidth="2.2"
                strokeDasharray="7 5"
                strokeLinecap="round"
              />
              {/* Stop-T bar halting downward path right above the microvilli boundary */}
              <path
                d="M442 195 V213 M424 213 H460"
                fill="none"
                stroke={brand.off_white}
                strokeWidth="6.4"
                strokeLinecap="round"
              />
              <path
                d="M442 195 V213 M424 213 H460"
                fill="none"
                stroke={brand.navy}
                strokeWidth="3"
                strokeLinecap="round"
              />
            </g>
          </g>
        )}
      </g>

      <DiagramAnnotations labels={LABELS} visibleLabels={visibleLabels} />
    </svg>
  );
};
