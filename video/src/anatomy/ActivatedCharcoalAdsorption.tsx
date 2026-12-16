import React from 'react';
import type {OrganProps} from './ArterySection';
import {DiagramAnnotations, ProcessArrow, resolveCuesForLabels, type DiagramLabels} from './annotations';
import {ENTITY_COLORS} from './entityColors';
import {brand} from './palette';
import {fourTones, mixHex, smoothstep} from './shade';
import {hexToRgba} from '../style/pyhStyle';

/**
 * Qualitative 2D mechanism diagram: activated charcoal adsorption in the intestinal lumen.
 * Evidence basis: PB-N01 revision 001 claim M03 (sources E12: DOI 10.1186/s13613-020-00762-9;
 * E07: DOI 10.1081/clt-200051867).
 * Qualitative only: no numerical scales, percentages, or specific drug/toxin names.
 */

export const CONTENT_BOX = {left: 28, top: 28, width: 504, height: 504};

export const CUE_ACTIONS = ['pores', 'bind', 'absorb', 'affinity', 'pass'] as const;

export const FOCUS_REGIONS = {
  overview: {left: 0, top: 0, width: 560, height: 560},
  pores: {left: 215, top: 105, width: 310, height: 310},
  compare: {left: 36, top: 190, width: 488, height: 342},
  free_pool: {left: 44, top: 68, width: 472, height: 310},
};

/** Non-binding molecules (off-white/navy triangles): passing right past charcoal, staying free. */
export const NON_BINDING_MOLECULES = [
  {from: [64, 114], to: [88, 108]},
  {from: [136, 98], to: [168, 96]},
  {from: [224, 92], to: [260, 92]},
  {from: [308, 86], to: [348, 88]},
  {from: [406, 96], to: [446, 106]},
  {from: [464, 116], to: [498, 134]},
] as const;

export const LABELS: DiagramLabels = {
  charcoal: {
    text: 'Hạt than hoạt tính',
    region: 'pores',
    x: 320,
    y: 38,
    width: 202,
    height: 34,
    anchor: [396, 146],
    target: 'charcoal',
    targetBox: {left: 222, top: 108, width: 292, height: 292},
  },
  pores: {
    text: 'Lỗ xốp',
    region: 'pores',
    x: 404,
    y: 416,
    width: 118,
    height: 34,
    anchor: [420, 314],
    target: 'pores',
    requires: 'pores',
    targetBox: {left: 238, top: 119, width: 262, height: 273},
  },
  adsorption: {
    text: 'Chất bám (hấp phụ)',
    region: 'compare',
    x: 318,
    y: 480,
    width: 204,
    height: 34,
    anchor: [386, 348],
    target: 'adsorption',
    requires: 'bind',
    targetBox: {left: 238, top: 128, width: 264, height: 228},
  },
  absorption: {
    text: 'Hấp thu qua niêm mạc',
    region: 'compare',
    x: 36,
    y: 266,
    width: 198,
    height: 34,
    anchor: [112, 336],
    target: 'absorption',
    requires: 'absorb',
    targetBox: {left: 104, top: 252, width: 132, height: 252},
  },
  capillary: {
    text: 'Mao mạch',
    region: 'compare',
    x: 176,
    y: 442,
    width: 118,
    height: 28,
    anchor: [248, 490],
    target: 'capillary',
    requires: 'absorb',
    targetBox: {left: 44, top: 474, width: 244, height: 42},
  },
  non_binding: {
    text: 'Chất không bám',
    region: 'free_pool',
    x: 38,
    y: 38,
    width: 176,
    height: 34,
    anchor: NON_BINDING_MOLECULES[1].to,
    target: 'non_binding',
    requires: 'pass',
    targetBox: {left: 78, top: 78, width: 430, height: 66},
  },
};

const clamp01 = (v: number): number => Math.max(0, Math.min(1, v));
const lerp = (a: number, b: number, t: number): number => a + (b - a) * t;

const resolveCueLevels = (
  cueProgress?: Record<string, number>,
  visibleLabels: readonly string[] = [],
) => {
  const cues = resolveCuesForLabels(CUE_ACTIONS, cueProgress, LABELS, visibleLabels, 1);
  const rawPores = cues.pores;
  const rawBind = cues.bind;
  const absorb = cues.absorb;
  const affinity = cues.affinity;
  const pass = cues.pass;

  const poresShown = Math.max(
    rawPores,
    rawBind > 0 || absorb > 0 || affinity > 0 || pass > 0 ? 1 : 0,
  );
  const bindShown = Math.max(
    rawBind,
    absorb > 0 || affinity > 0 || pass > 0 ? 1 : 0,
  );

  return {poresShown, bindShown, absorb, affinity, pass};
};

export const labelsForCues = (
  visibleLabels: readonly string[],
  cueProgress?: Record<string, number>,
): string[] => {
  const {poresShown, bindShown, absorb, pass} = resolveCueLevels(cueProgress, visibleLabels);
  return visibleLabels.filter((id) => {
    switch (id) {
      case 'charcoal':
        return true;
      case 'pores':
        return poresShown > 0;
      case 'adsorption':
        return bindShown > 0;
      case 'absorption':
      case 'capillary':
        return absorb > 0;
      case 'non_binding':
        return pass > 0;
      default:
        return false;
    }
  });
};

const charcoalTones = fourTones(brand.charcoal);
const tealTones = fourTones(brand.teal);
const yellowTones = fourTones(brand.yellow);
const navyTones = fourTones(brand.navy);

const lumenBg = mixHex(brand.off_white, brand.teal, 0.06);
const lumenBand = mixHex(brand.off_white, brand.teal, 0.14);
const laminaBg = mixHex(brand.off_white, brand.teal, 0.24);
const cellFill = mixHex(brand.off_white, ENTITY_COLORS.tissue_normal.hex, 0.34);
const cellShade = mixHex(brand.off_white, ENTITY_COLORS.tissue_normal.hex, 0.52);
/** Bright hollow pore cavity tones (markedly lighter than dark charcoal body). */
const poreCavityFill = mixHex(brand.charcoal, brand.off_white, 0.8);
const poreInnerFill = mixHex(brand.charcoal, brand.off_white, 0.66);

const ENTEROCYTE_XS = [44, 90, 136, 182, 228] as const;

/** High-affinity molecules binding to the outer charcoal surface (clear of pore mouths). */
const OUTER_BOUND_MOLECULES = [
  {from: [222, 166], to: [264, 172]},
  {from: [208, 278], to: [246, 276]},
  {from: [248, 366], to: [284, 346]},
  {from: [442, 114], to: [418, 136]},
  {from: [522, 224], to: [494, 224]},
  {from: [492, 368], to: [464, 348]},
] as const;

/** High-affinity molecules adsorbed inside the bright branching pore channels, hugging inner walls. */
const INNER_PORE_MOLECULES = [
  {from: [242, 228], to: [286, 224]},
  {from: [298, 232], to: [346, 233]},
  {from: [306, 248], to: [328, 266]},
  {from: [332, 132], to: [344, 174]},
  {from: [350, 200], to: [359, 238]},
  {from: [458, 166], to: [426, 198]},
  {from: [488, 282], to: [448, 282]},
  {from: [406, 378], to: [386, 348]},
] as const;

/** Open-mouthed branching pore cavity paths (open across the outer rim to notch the contour). */
const PORE_CAVITY_PATHS = [
  // Left macropore opening at x=238, y=214..244 -> branches into 3 inner channels
  'M238 214 C264 214 282 214 294 208 C302 198 308 188 318 188 C326 188 328 197 321 205 C314 213 310 218 316 222 C332 226 348 226 364 226 C372 226 374 238 364 240 C348 242 332 242 324 246 C332 258 340 268 344 278 C347 286 336 290 331 282 C322 270 314 256 304 248 C286 244 264 244 238 244',
  // Top macropore opening at x=316..346, y=119..123 -> branches down + upper-right fork
  'M316 123 C324 148 332 174 340 198 C346 218 350 236 352 254 C353 263 365 263 366 254 C367 236 364 218 362 206 C376 198 388 190 398 182 C404 176 396 167 389 172 C378 180 366 186 356 188 C350 166 346 144 346 119',
  // Upper-right macropore opening at (452,150)..(474,174) -> branches inward + lower fork
  'M452 150 C434 170 416 192 400 214 C390 228 382 242 376 254 C372 262 382 268 388 260 C396 248 404 238 412 232 C424 238 436 244 446 250 C454 254 459 243 451 238 C440 231 428 224 420 218 C438 198 456 184 474 174',
  // Right-lower macropore opening at (500,268)..(494,298) -> branches inward + lower chamber
  'M500 268 C474 268 446 270 420 274 C402 276 388 278 376 278 C368 278 368 291 376 292 C390 293 402 293 410 296 C412 310 416 324 422 336 C426 344 437 339 434 330 C429 318 426 306 428 298 C452 296 474 296 494 298',
  // Bottom macropore opening at (424,382)..(394,392) -> branches upward + lower-left fork
  'M424 382 C414 358 402 334 390 314 C382 302 370 292 360 284 C353 279 345 289 352 295 C362 304 370 312 372 320 C358 328 342 336 328 344 C320 349 326 360 334 355 C350 346 364 338 376 334 C384 354 390 374 394 392',
] as const;

/** Fine inner micropore pockets branching from main channels. */
const MICROPORE_BRANCH_PATHS = [
  'M338 229 C348 229 358 229 364 233 C358 237 348 237 338 237 Z',
  'M355 224 C358 236 360 246 359 256 C355 256 354 246 353 234 Z',
  'M424 226 C434 232 444 238 450 244 C446 248 436 242 422 234 Z',
  'M415 304 C418 316 422 326 428 334 C432 332 428 318 424 302 Z',
  'M364 328 C352 334 338 342 330 349 C332 353 346 344 366 334 Z',
] as const;

/** Molecules crossing the intestinal epithelium into the capillary (absorption). */
const ABSORB_PATH_POINTS = [
  {from: [112, 252], to: [112, 336]},
  {from: [132, 294], to: [132, 396]},
  {from: [152, 344], to: [152, 444]},
  {from: [132, 434], to: [132, 496]},
  {from: [188, 496], to: [228, 496]},
] as const;

/** Depleted free high-affinity pool (dashed ghosts + remaining few free circles). */
const DEPLETED_FREE_GHOSTS = [
  [84, 198],
  [126, 174],
  [174, 206],
  [210, 146],
] as const;

const RESIDUAL_FREE_HIGH = [
  [92, 234],
  [168, 248],
] as const;

/** Low-affinity molecules (teal diamonds): mostly free in lumen, very few loosely touching charcoal. */
const LOW_AFFINITY_FREE = [
  [78, 154],
  [140, 138],
  [196, 178],
  [156, 218],
  [216, 304],
] as const;

const LOW_AFFINITY_LOOSE_BOUND = [
  [264, 296],
  [358, 376],
] as const;

const diamondPoints = (cx: number, cy: number, r: number): string =>
  `${cx},${cy - r} ${cx + r},${cy} ${cx},${cy + r} ${cx - r},${cy}`;

const trianglePoints = (cx: number, cy: number, r: number): string =>
  `${cx},${cy - r} ${cx + r * 0.92},${cy + r * 0.78} ${cx - r * 0.92},${cy + r * 0.78}`;

export const ActivatedCharcoalAdsorption: React.FC<OrganProps> = ({
  state,
  severity,
  cueProgress,
  visibleLabels = [],
}) => {
  // FX2 (bác sĩ 2026-12-12, 1a): mỗi phần lộ dần theo cueProgress (0→1) rồi đứng yên.
  // Không lặp, không dùng useCurrentFrame để tạo chuyển động liên tục.
  const loadLevel = state === 'diseased' ? clamp01(severity) : 0;

  const {poresShown, bindShown, absorb, affinity, pass} = resolveCueLevels(
    cueProgress,
    visibleLabels,
  );

  const poresEase = smoothstep(poresShown);
  const bindEase = smoothstep(bindShown);
  const absorbEase = smoothstep(absorb);
  const affinityEase = smoothstep(affinity);
  const passEase = smoothstep(pass);

  const highAffinityRadius = 7.5 + loadLevel * 1;

  return (
    <svg
      viewBox="0 0 560 560"
      width="100%"
      height="100%"
      role="img"
      aria-label="Cơ chế than hoạt tính hấp phụ chất trong lòng ruột"
      data-state={state}
      data-severity={loadLevel}
    >
      {/* 1. Intestinal lumen background container */}
      <g data-layer="intestinal-lumen">
        <rect
          x="30"
          y="30"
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
          fill={lumenBg}
          stroke={brand.navy}
          strokeWidth="2.6"
        />
        <rect
          x="34"
          y="34"
          width="492"
          height="312"
          rx="24"
          fill={lumenBand}
          opacity="0.45"
        />
        {/* Calm qualitative lumen streamlines */}
        <path
          d="M52 104 Q168 88 292 102 T506 96"
          fill="none"
          stroke={hexToRgba(brand.teal, 0.25)}
          strokeWidth="2"
          strokeLinecap="round"
        />
        <path
          d="M52 188 Q144 176 226 192"
          fill="none"
          stroke={hexToRgba(brand.teal, 0.22)}
          strokeWidth="1.8"
          strokeLinecap="round"
        />
        <path
          d="M52 262 Q132 252 212 268"
          fill="none"
          stroke={hexToRgba(brand.teal, 0.22)}
          strokeWidth="1.8"
          strokeLinecap="round"
        />
      </g>

      {/* 2. Intestinal epithelium (enterocytes + brush border) and sub-mucosal capillary */}
      <g data-layer="intestinal-epithelium">
        {/* Lamina propria band */}
        <path
          d="M32 442 H296 Q304 442 304 452 V526 H58 Q32 526 32 500 Z"
          fill={laminaBg}
          stroke={hexToRgba(brand.navy, 0.45)}
          strokeWidth="1.4"
        />
        {/* Polarized enterocytes with microvilli brush border */}
        {ENTEROCYTE_XS.map((x, idx) => (
          <g key={x}>
            {/* Brush border microvilli */}
            <path
              d={`M${x + 4} 358 Q${x + 8} 342 ${x + 12} 358 Q${x + 16} 342 ${x + 20} 358 Q${x + 24} 342 ${x + 28} 358 Q${x + 32} 342 ${x + 36} 358 Q${x + 40} 342 ${x + 42} 358`}
              fill={cellFill}
              stroke={brand.navy}
              strokeWidth="1.4"
              strokeLinejoin="round"
            />
            {/* Enterocyte body */}
            <rect
              x={x}
              y="356"
              width="44"
              height="86"
              rx="8"
              fill={idx % 2 === 0 ? cellFill : cellShade}
              stroke={brand.navy}
              strokeWidth="1.8"
            />
            {/* Basal light facet */}
            <rect
              x={x + 4}
              y="362"
              width="12"
              height="74"
              rx="4"
              fill={hexToRgba(brand.off_white, 0.42)}
            />
            {/* Enterocyte nucleus */}
            <ellipse
              cx={x + 22}
              cy="414"
              rx="10"
              ry="13"
              fill={tealTones[2]}
              stroke={brand.navy}
              strokeWidth="1.2"
            />
            <ellipse
              cx={x + 19}
              cy="410"
              rx="4"
              ry="5"
              fill={tealTones[0]}
              opacity="0.7"
            />
          </g>
        ))}

        {/* Sub-mucosal capillary */}
        <g data-label-target="capillary">
          <rect
            x="44"
            y="474"
            width="244"
            height="42"
            rx="21"
            fill={tealTones[3]}
            stroke={brand.navy}
            strokeWidth="2.2"
          />
          <rect
            x="48"
            y="480"
            width="236"
            height="30"
            rx="15"
            fill={ENTITY_COLORS.blood_flow.hex}
          />
          <path
            d="M64 490 H268"
            stroke={hexToRgba(brand.off_white, 0.45)}
            strokeWidth="6"
            strokeLinecap="round"
          />
          {/* Endothelial wall markers */}
          {[86, 152, 224].map((cx) => (
            <ellipse
              key={cx}
              cx={cx}
              cy="478"
              rx="12"
              ry="3"
              fill={tealTones[0]}
              opacity="0.7"
            />
          ))}
        </g>
      </g>

      {/* 3. Large porous activated charcoal granule (4-tone flat craft) */}
      <g data-layer="charcoal-granule" data-label-target="charcoal">
        {/* Flat drop shadow */}
        <path
          d="M276 146 Q336 112 408 134 Q478 156 498 226 Q516 294 468 352 Q420 404 342 396 Q266 386 244 316 Q224 244 276 146 Z"
          fill={hexToRgba(brand.navy, 0.2)}
          transform="translate(6 8)"
        />
        {/* Outer deep carbon rim */}
        <path
          d="M274 142 Q334 108 406 130 Q476 152 496 222 Q514 290 466 348 Q418 400 340 392 Q264 382 242 312 Q222 240 274 142 Z"
          fill={charcoalTones[3]}
          stroke={brand.night}
          strokeWidth="2.4"
        />
        {/* Main carbon body */}
        <path
          d="M282 150 Q338 118 404 138 Q468 158 486 224 Q502 286 458 340 Q414 388 342 382 Q272 372 252 308 Q234 242 282 150 Z"
          fill={charcoalTones[2]}
        />
        {/* Mid-light carbon facet */}
        <path
          d="M288 158 Q340 128 398 146 Q454 164 468 222 Q480 274 442 322 Q396 364 334 358 Q276 348 262 292 Q248 236 288 158 Z"
          fill={charcoalTones[1]}
        />
        {/* Upper-left lit bevel facet */}
        <path
          d="M294 166 Q338 138 392 152 Q434 164 448 202 Q392 184 336 196 Q284 210 266 266 Q256 218 294 166 Z"
          fill={charcoalTones[0]}
          opacity="0.45"
        />
      </g>

      {/* 4. Branching hollow pore cavities (open-mouthed notches + bright channels + thin dark walls) — cue: pores */}
      <g data-layer="charcoal-pores">
        {poresShown > 0 && (
          <g data-cue="pores" data-label-target="pores" opacity={poresEase}>
            {PORE_CAVITY_PATHS.map((d, idx) => (
              <path
                key={`pore-cavity-${idx}`}
                data-pore-cavity="true"
                d={d}
                fill={poreCavityFill}
                stroke={brand.night}
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            ))}
            {MICROPORE_BRANCH_PATHS.map((d, idx) => (
              <path
                key={`pore-inner-${idx}`}
                d={d}
                fill={poreInnerFill}
                stroke="none"
              />
            ))}
          </g>
        )}
      </g>

      {/* 5. Adsorbed high-affinity molecules (outer surface + inside bright pore cavities) — cue: bind */}
      <g data-layer="adsorbed-molecules">
        {bindShown > 0 && (
          <g data-cue="bind" data-label-target="adsorption" opacity={bindEase}>
            {/* Binding direction arrows into outer surface & open pore mouths */}
            <ProcessArrow
              visible={bindShown > 0}
              d="M206 228 L236 228 M228 221 L236 228 L228 235"
            />
            <ProcessArrow
              visible={bindShown > 0}
              d="M326 94 L331 118 M323 111 L331 118 L337 109"
            />

            {/* Molecules adhering to the outer charcoal surface */}
            {OUTER_BOUND_MOLECULES.map((m, idx) => {
              const cx = lerp(m.from[0], m.to[0], bindEase);
              const cy = lerp(m.from[1], m.to[1], bindEase);
              return (
                <g key={`outer-${idx}`} data-molecule-location="outer">
                  <circle
                    cx={cx}
                    cy={cy}
                    r={highAffinityRadius}
                    fill={brand.yellow}
                    stroke={brand.navy}
                    strokeWidth="2"
                  />
                  <circle
                    cx={cx - 2}
                    cy={cy - 2}
                    r="2.4"
                    fill={yellowTones[0]}
                  />
                </g>
              );
            })}

            {/* Molecules adhering to the inner walls inside the bright branching pore channels */}
            {INNER_PORE_MOLECULES.map((m, idx) => {
              const cx = lerp(m.from[0], m.to[0], bindEase);
              const cy = lerp(m.from[1], m.to[1], bindEase);
              return (
                <g key={`inner-${idx}`} data-molecule-location="inner-pore">
                  <circle
                    cx={cx}
                    cy={cy}
                    r={highAffinityRadius - 1}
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
          </g>
        )}
      </g>

      {/* 6. Mucosal absorption pathway (lumen -> enterocytes -> capillary) — cue: absorb */}
      <g data-layer="mucosal-absorption">
        {absorb > 0 && (
          <g data-cue="absorb" data-label-target="absorption" opacity={absorbEase}>
            <ProcessArrow
              visible={absorb > 0}
              d="M132 308 V470 M122 458 L132 470 L142 458"
            />
            {ABSORB_PATH_POINTS.map((p, idx) => {
              const cx = lerp(p.from[0], p.to[0], absorbEase);
              const cy = lerp(p.from[1], p.to[1], absorbEase);
              return (
                <g key={`abs-${idx}`}>
                  <circle
                    cx={cx}
                    cy={cy}
                    r="7"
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
              );
            })}
          </g>
        )}
      </g>

      {/* 7. Free-pool reduction & high- vs low-affinity contrast — cue: affinity */}
      <g data-layer="affinity-comparison">
        {affinity > 0 && (
          <g data-cue="affinity" opacity={affinityEase}>
            {/* Faint dashed rings showing depleted free high-affinity pool */}
            {DEPLETED_FREE_GHOSTS.map(([cx, cy], idx) => (
              <circle
                key={`ghost-${idx}`}
                cx={cx}
                cy={cy}
                r="7"
                fill="none"
                stroke={hexToRgba(brand.navy, 0.35)}
                strokeWidth="1.5"
                strokeDasharray="3 3"
              />
            ))}
            {/* Few residual free high-affinity molecules left in lumen */}
            {RESIDUAL_FREE_HIGH.map(([cx, cy], idx) => (
              <circle
                key={`res-${idx}`}
                cx={cx}
                cy={cy}
                r="7"
                fill={brand.yellow}
                stroke={brand.navy}
                strokeWidth="1.8"
              />
            ))}

            {/* Low-affinity molecules (teal diamonds): mostly free in lumen */}
            {LOW_AFFINITY_FREE.map(([cx, cy], idx) => (
              <polygon
                key={`low-free-${idx}`}
                points={diamondPoints(cx, cy, 8)}
                fill={brand.teal}
                stroke={brand.navy}
                strokeWidth="1.8"
                strokeLinejoin="round"
              />
            ))}
            {/* Only a couple of low-affinity diamonds loosely touching outer charcoal */}
            {LOW_AFFINITY_LOOSE_BOUND.map(([cx, cy], idx) => (
              <polygon
                key={`low-bound-${idx}`}
                points={diamondPoints(cx, cy, 8)}
                fill={tealTones[0]}
                stroke={brand.navy}
                strokeWidth="1.8"
                strokeLinejoin="round"
              />
            ))}
          </g>
        )}
      </g>

      {/* 8. Non-binding molecules passing straight past charcoal — cue: pass */}
      <g data-layer="non-binding-pass">
        {pass > 0 && (
          <g data-cue="pass" data-label-target="non_binding" opacity={passEase}>
            {/* Bypass path curving above the charcoal granule */}
            <path
              d="M66 112 Q220 82 376 92 Q448 98 504 138"
              fill="none"
              stroke={navyTones[1]}
              strokeWidth="2.2"
              strokeDasharray="6 5"
              strokeLinecap="round"
            />
            <ProcessArrow
              visible={pass > 0}
              d="M468 114 L504 138 M492 140 L504 138 L499 126"
            />
            {NON_BINDING_MOLECULES.map((m, idx) => {
              const cx = lerp(m.from[0], m.to[0], passEase);
              const cy = lerp(m.from[1], m.to[1], passEase);
              return (
                <g key={`pass-${idx}`}>
                  <polygon
                    points={trianglePoints(cx, cy, 8.5)}
                    fill={brand.off_white}
                    stroke={brand.navy}
                    strokeWidth="2.2"
                    strokeLinejoin="round"
                  />
                  <circle cx={cx} cy={cy + 1.5} r="2.2" fill={brand.navy} />
                </g>
              );
            })}
          </g>
        )}
      </g>

      <DiagramAnnotations
        labels={LABELS}
        visibleLabels={labelsForCues(visibleLabels, cueProgress)}
        fontSize={17}
      />
    </svg>
  );
};
