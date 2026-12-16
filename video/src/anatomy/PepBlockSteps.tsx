import React from 'react';
import type {OrganProps} from './ArterySection';
import {brand} from './palette';
import {DiagramAnnotations, ProcessArrow, resolveCuesForLabels, type DiagramLabels} from './annotations';
import {fourTones, mixHex, smoothstep} from './shade';

export const CONTENT_BOX = {left: 28, top: 28, width: 504, height: 504};
export const CUE_ACTIONS = ['enter', 'block_rt', 'block_integrate'] as const;
export const FOCUS_REGIONS = {
  overview: {left: 0, top: 0, width: 560, height: 560},
  hiv: {left: 48, top: 68, width: 170, height: 155},
  block_rt: {left: 112, top: 205, width: 206, height: 148},
  block_integrate: {left: 205, top: 312, width: 215, height: 160},
  nucleus: {left: 164, top: 336, width: 256, height: 176},
};
export const LABELS: DiagramLabels = {
  hiv: {text: 'HIV', region: 'hiv', x: 24, y: 18, width: 108, height: 36, anchor: [118, 120], target: 'hiv', requires: 'enter', targetBox: {left: 83, top: 85, width: 70, height: 70}},
  block_rt: {text: 'Chặn sao chép ngược', region: 'block_rt', x: 294, y: 18, width: 242, height: 36, anchor: [222, 268], target: 'block_rt', requires: 'block_rt', targetBox: {left: 198, top: 240, width: 48, height: 55}},
  block_integrate: {text: 'Chặn tích hợp', region: 'block_integrate', x: 342, y: 504, width: 194, height: 36, anchor: [324, 376], target: 'block_integrate', requires: 'block_integrate', targetBox: {left: 298, top: 356, width: 52, height: 46}},
  host_dna: {text: 'DNA tế bào', region: 'nucleus', x: 24, y: 504, width: 164, height: 36, anchor: [244, 434], target: 'host_dna', targetBox: {left: 188, top: 414, width: 124, height: 40}},
};

const clamp01 = (v: number) => Math.max(0, Math.min(1, v));

const bgTones = [
  mixHex(brand.navy, brand.teal, 0.22),
  mixHex(brand.navy, brand.night, 0.35),
  mixHex(brand.navy, brand.night, 0.65),
  brand.night,
] as const;

const cellTones = fourTones(brand.teal);
const cellSoft = mixHex(brand.teal, brand.off_white, 0.48);
const cellDeep = mixHex(brand.navy, brand.teal, 0.42);
const navyTones = fourTones(brand.navy);
const yellowTones = fourTones(brand.yellow);
const charcoalTones = fourTones(brand.charcoal);

const cd4Positions = [
  {x: 78, y: 184, rot: -16},
  {x: 118, y: 168, rot: -7},
  {x: 164, y: 161, rot: -2},
] as const;

const sideReceptors = [
  {x: 368, y: 164, rot: 4},
  {x: 432, y: 174, rot: 13},
] as const;

const mitochondria = [
  {cx: 96, cy: 312, rot: -24},
  {cx: 444, cy: 340, rot: 22},
  {cx: 108, cy: 434, rot: 18},
] as const;

const ribosomes = [
  [76, 246], [148, 224], [134, 356], [420, 232], [468, 276],
  [384, 314], [472, 412], [434, 474], [156, 488], [392, 496],
] as const;

const nuclearPores = [
  {x: 204, y: 378, rot: -28},
  {x: 262, y: 356, rot: -8},
  {x: 324, y: 358, rot: 12},
  {x: 380, y: 382, rot: 32},
  {x: 182, y: 448, rot: -72},
  {x: 392, y: 454, rot: 68},
] as const;

const dnaRungs = [196, 209, 222, 235, 248, 261, 274, 287, 300] as const;

const virionSpikeAngles = [0, 36, 72, 108, 144, 180, 216, 252, 288, 324] as const;

/**
 * Qualitative schematic showing PEP intervention points in a host T-helper cell:
 * blocking reverse transcription and viral DNA integration while host DNA
 * remains intact and no new virions bud.
 */
export const PepBlockSteps: React.FC<OrganProps> = ({
  state,
  severity,
  visibleLabels,
  cueProgress,
}) => {

  const isDiseased = state === 'diseased';
  const level = isDiseased ? clamp01(severity) : 0;

  const baseCues: Record<string, number> = {
    enter: isDiseased ? clamp01(cueProgress ? (cueProgress.enter ?? 0) : level) : 0,
    block_rt: isDiseased ? clamp01(cueProgress ? (cueProgress.block_rt ?? 0) : level) : 0,
    block_integrate: isDiseased ? clamp01(cueProgress ? (cueProgress.block_integrate ?? 0) : level) : 0,
  };
  const {enter, block_rt: blockRt, block_integrate: blockIntegrate} = resolveCuesForLabels(
    CUE_ACTIONS,
    baseCues,
    LABELS,
    visibleLabels,
  );

  const enterEase = smoothstep(enter);
  const rtEase = smoothstep(blockRt);
  const intEase = smoothstep(blockIntegrate);

  // FX2 (bác sĩ 2026-12-12, 1a): vào xong đứng yên, không lặp.
  const bob = 0;
  const shieldPulse = 1;
  const virionY = 104 + 16 * enterEase + bob * 0.6;

  return (
    <svg
      viewBox="0 0 560 560"
      width="100%"
      height="100%"
      role="img"
      aria-label="Điểm can thiệp của PEP ngăn sao chép ngược và tích hợp DNA"
      data-state={state}
      data-severity={level}
    >
      {/* 1. Sample window & extracellular upper zone */}
      <g data-layer="sample-window">
        <rect x="30" y="30" width="504" height="504" rx="32" fill={brand.night} opacity="0.24" />
        <rect x="28" y="28" width="504" height="504" rx="32" fill={bgTones[3]} />
        <rect x="34" y="34" width="492" height="492" rx="28" fill={bgTones[2]} />
        <rect x="34" y="34" width="492" height="218" rx="28" fill={bgTones[1]} />
        <ellipse cx="264" cy="112" rx="194" ry="66" fill={bgTones[0]} opacity="0.55" />
        <path d="M52 82 Q178 62 308 84 T506 76" fill="none" stroke={bgTones[0]} strokeWidth="1.2" opacity="0.35" />
        <path d="M48 134 Q192 118 336 138 T512 128" fill="none" stroke={bgTones[0]} strokeWidth="1" opacity="0.28" />
        <circle cx="74" cy="96" r="4" fill={bgTones[0]} opacity="0.45" />
        <circle cx="238" cy="78" r="3" fill={bgTones[0]} opacity="0.4" />
        <circle cx="384" cy="98" r="4.5" fill={bgTones[0]} opacity="0.42" />
        <circle cx="478" cy="112" r="3.5" fill={bgTones[0]} opacity="0.38" />
      </g>

      {/* 2. Host T-helper cell membrane, CD4 receptors & cytoplasmic organelles */}
      <g data-layer="host-cell-membrane">
        <path
          d="M28 224 Q146 164 282 162 Q418 164 532 224 V500 Q532 532 500 532 H60 Q28 532 28 500 Z"
          fill={cellTones[3]}
        />
        <path
          d="M28 232 Q146 173 282 171 Q418 173 532 232 V500 Q532 532 500 532 H60 Q28 532 28 500 Z"
          fill={cellTones[2]}
        />
        <path
          d="M34 242 Q148 184 282 182 Q416 184 526 242 V496 Q526 526 496 526 H64 Q34 526 34 496 Z"
          fill={cellTones[1]}
        />
        <path
          d="M42 252 Q150 198 282 196 Q390 198 486 236 Q374 222 254 228 Q134 234 42 282 Z"
          fill={cellTones[0]}
          opacity="0.4"
        />
        <path d="M28 224 Q146 164 282 162 Q418 164 532 224" fill="none" stroke={cellTones[0]} strokeWidth="1.8" />
        <path d="M34 242 Q148 184 282 182 Q416 184 526 242" fill="none" stroke={cellDeep} strokeWidth="1.2" opacity="0.7" />

        {cd4Positions.map((r, i) => (
          <g key={i} transform={`translate(${r.x} ${r.y}) rotate(${r.rot})`}>
            <ellipse cx="0" cy="14" rx="8" ry="4" fill={cellDeep} />
            <rect x="-3.2" y="-14" width="6.4" height="28" rx="3" fill={cellTones[0]} stroke={cellDeep} strokeWidth="0.9" />
            <path d="M-9 -20 L0 -12 L9 -20 L5 -24 L0 -18 L-5 -24 Z" fill={cellSoft} stroke={cellDeep} strokeWidth="0.8" />
          </g>
        ))}

        {sideReceptors.map((r, i) => (
          <g key={i} transform={`translate(${r.x} ${r.y}) rotate(${r.rot})`}>
            <ellipse cx="0" cy="12" rx="7" ry="3.5" fill={cellDeep} />
            <path d="M-3 12 V-10 M3 12 V-10 M-6 -12 Q0 -18 6 -12" fill="none" stroke={cellSoft} strokeWidth="2.4" strokeLinecap="round" />
          </g>
        ))}

        {/* Endoplasmic reticulum cisternae */}
        <path d="M126 376 Q142 332 184 316 Q216 306 238 316" fill="none" stroke={cellDeep} strokeWidth="10" strokeLinecap="round" opacity="0.55" />
        <path d="M126 376 Q142 332 184 316 Q216 306 238 316" fill="none" stroke={cellTones[0]} strokeWidth="5" strokeLinecap="round" opacity="0.65" />
        <path d="M142 396 Q156 356 196 340 Q222 330 244 338" fill="none" stroke={cellDeep} strokeWidth="8" strokeLinecap="round" opacity="0.5" />
        <path d="M142 396 Q156 356 196 340 Q222 330 244 338" fill="none" stroke={cellSoft} strokeWidth="3.5" strokeLinecap="round" opacity="0.6" />

        {/* Golgi apparatus & vesicles */}
        <path d="M352 248 Q386 236 418 248" fill="none" stroke={cellDeep} strokeWidth="7" strokeLinecap="round" opacity="0.6" />
        <path d="M352 248 Q386 236 418 248" fill="none" stroke={cellTones[0]} strokeWidth="3.5" strokeLinecap="round" />
        <path d="M360 264 Q392 252 424 264" fill="none" stroke={cellDeep} strokeWidth="6.5" strokeLinecap="round" opacity="0.6" />
        <path d="M360 264 Q392 252 424 264" fill="none" stroke={cellSoft} strokeWidth="3" strokeLinecap="round" />
        <circle cx="342" cy="252" r="4.5" fill={cellSoft} />
        <circle cx="432" cy="258" r="5" fill={cellTones[0]} />
        <circle cx="424" cy="276" r="4" fill={cellSoft} />

        {/* Mitochondria with cristae */}
        {mitochondria.map((m, i) => (
          <g key={i} transform={`translate(${m.cx} ${m.cy}) rotate(${m.rot})`}>
            <ellipse cx="0" cy="2" rx="28" ry="13" fill={cellDeep} opacity="0.55" />
            <ellipse cx="0" cy="0" rx="26" ry="12" fill={cellTones[3]} stroke={cellTones[0]} strokeWidth="1" />
            <ellipse cx="0" cy="0" rx="20" ry="8" fill={cellTones[2]} />
            <path d="M-15 0 L-10 -5 L-5 5 L0 -5 L5 5 L10 -5 L15 0" fill="none" stroke={cellTones[0]} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
          </g>
        ))}

        {/* Cytoplasmic ribosomes */}
        {ribosomes.map(([rx, ry], i) => (
          <circle
            key={i}
            cx={rx}
            cy={ry}
            r={i % 2 === 0 ? 3.2 : 2.5}
            fill={i % 2 === 0 ? cellSoft : cellTones[0]}
            opacity="0.72"
          />
        ))}
      </g>

      {/* 3. Host cell nucleus & completely intact, unintegrated DNA tế bào */}
      <g data-layer="host-nucleus">
        <ellipse cx="290" cy="428" rx="122" ry="77" fill={brand.night} opacity="0.34" />
        <ellipse cx="288" cy="424" rx="118" ry="74" fill={navyTones[3]} />
        <ellipse cx="288" cy="424" rx="111" ry="68" fill={navyTones[2]} />
        <ellipse cx="288" cy="424" rx="104" ry="62" fill={navyTones[1]} />
        <ellipse cx="268" cy="406" rx="76" ry="42" fill={navyTones[0]} opacity="0.45" />
        <ellipse cx="348" cy="428" rx="22" ry="18" fill={navyTones[3]} />
        <ellipse cx="343" cy="423" rx="12" ry="9" fill={navyTones[0]} opacity="0.42" />

        {nuclearPores.map((p, i) => (
          <g key={i} transform={`translate(${p.x} ${p.y}) rotate(${p.rot})`}>
            <rect x="-9" y="-4" width="18" height="8" rx="4" fill={navyTones[3]} stroke={cellTones[0]} strokeWidth="0.9" />
            <ellipse cx="0" cy="0" rx="5" ry="2.2" fill={cellTones[0]} opacity="0.75" />
          </g>
        ))}

        {/* Intact, unintegrated host double-stranded DNA */}
        <g data-host-dna="intact" data-label-target="host_dna">
          {dnaRungs.map((rx, idx) => {
            const phase = (rx - 196) * 0.095;
            const yTop = 434 + Math.sin(phase) * 12;
            const yBot = 434 - Math.sin(phase) * 12;
            return (
              <path
                key={idx}
                d={`M${rx} ${yTop} L${rx} ${yBot}`}
                stroke={idx % 2 === 0 ? cellSoft : navyTones[0]}
                strokeWidth="2.4"
                strokeLinecap="round"
              />
            );
          })}
          <path
            d="M188 434 C202 414 218 414 232 434 C246 454 262 454 276 434 C290 414 304 414 312 434"
            fill="none"
            stroke={brand.off_white}
            strokeWidth="3.6"
            strokeLinecap="round"
          />
          <path
            d="M188 434 C202 454 218 454 232 434 C246 414 262 414 276 434 C290 454 304 454 312 434"
            fill="none"
            stroke={cellTones[0]}
            strokeWidth="3.6"
            strokeLinecap="round"
          />
        </g>
      </g>

      {/* 4. Viral entry: HIV docking on CD4 and releasing viral RNA */}
      <g data-layer="viral-entry">
        {enter > 0 && (
          <g data-step="enter" opacity={0.25 + 0.75 * enterEase}>
            <g data-label-target="hiv">
              <circle cx="120" cy={virionY + 3} r="31" fill={brand.night} opacity="0.34" />
              {virionSpikeAngles.map((deg) => {
                const rad = (deg * Math.PI) / 180;
                const sx = 118 + Math.cos(rad) * 28;
                const sy = virionY + Math.sin(rad) * 28;
                const ex = 118 + Math.cos(rad) * 35;
                const ey = virionY + Math.sin(rad) * 35;
                return (
                  <g key={deg}>
                    <path d={`M${sx} ${sy} L${ex} ${ey}`} stroke={yellowTones[2]} strokeWidth="2.4" strokeLinecap="round" />
                    <circle cx={ex} cy={ey} r="3.4" fill={brand.yellow} stroke={navyTones[3]} strokeWidth="0.7" />
                  </g>
                );
              })}
              <circle cx="118" cy={virionY} r="28" fill={charcoalTones[3]} />
              <circle cx="118" cy={virionY} r="24" fill={charcoalTones[1]} />
              <circle cx="112" cy={virionY - 5} r="17" fill={charcoalTones[0]} opacity="0.5" />
              <path
                d={`M107 ${virionY - 12} L129 ${virionY - 12} L123 ${virionY + 13} L113 ${virionY + 13} Z`}
                fill={navyTones[2]}
                stroke={navyTones[0]}
                strokeWidth="1"
              />
              <path
                d={`M114 ${virionY - 6} Q118 ${virionY} 115 ${virionY + 7} M121 ${virionY - 6} Q117 ${virionY + 1} 120 ${virionY + 8}`}
                fill="none"
                stroke={brand.off_white}
                strokeWidth="1.8"
                strokeLinecap="round"
              />
            </g>
            {/* Released viral RNA entering cytoplasm */}
            <path
              d="M124 156 Q138 190 156 208 Q174 224 188 240"
              fill="none"
              stroke={brand.yellow}
              strokeWidth="3.2"
              strokeLinecap="round"
            />
            <path
              d="M130 162 Q144 194 162 212 Q178 228 192 244"
              fill="none"
              stroke={brand.off_white}
              strokeWidth="1.6"
              strokeDasharray="4 4"
              strokeLinecap="round"
            />
            <ProcessArrow
              visible={enter > 0}
              d="M138 182 Q158 206 180 228 M168 226 L180 228 L178 216"
            />
          </g>
        )}
      </g>

      {/* 5. Reverse transcription block */}
      <g data-layer="reverse-transcription-block">
        {blockRt > 0 && (
          <g data-block="rt" opacity={0.25 + 0.75 * rtEase}>
            {/* Reverse transcriptase enzyme attempting RNA copy */}
            <ellipse cx="196" cy="258" rx="22" ry="14" fill={charcoalTones[3]} />
            <ellipse cx="196" cy="256" rx="19" ry="11" fill={charcoalTones[1]} />
            <ellipse cx="191" cy="253" rx="10" ry="5" fill={charcoalTones[0]} opacity="0.65" />
            <path
              d="M174 252 Q196 244 214 260"
              fill="none"
              stroke={yellowTones[0]}
              strokeWidth="2.4"
              strokeDasharray="4 4"
              strokeLinecap="round"
            />
            {/* Halted viral DNA synthesis path */}
            <path
              d="M214 264 L252 292"
              fill="none"
              stroke={brand.off_white}
              strokeWidth="2"
              strokeDasharray="3 5"
              opacity="0.45"
            />
            {/* 4-tone yellow + navy blocking shield/clamp at (222, 268) */}
            <g data-label-target="block_rt" transform={`translate(222 268) scale(${shieldPulse})`}>
              <path d="M0 -28 L24 -17 L21 10 L0 27 L-21 10 L-24 -17 Z" fill={brand.night} opacity="0.34" transform="translate(2 3)" />
              <path d="M0 -28 L24 -17 L21 10 L0 27 L-21 10 L-24 -17 Z" fill={navyTones[3]} />
              <path d="M0 -24 L20 -14 L17 8 L0 23 L-17 8 L-20 -14 Z" fill={yellowTones[2]} />
              <path d="M0 -21 L17 -12 L14 6 L0 19 L-14 6 L-17 -12 Z" fill={yellowTones[1]} />
              <path d="M0 -21 L17 -12 L0 0 L-17 -12 Z" fill={yellowTones[0]} opacity="0.85" />
              <path d="M0 0 L14 6 L0 19 L-14 6 Z" fill={yellowTones[3]} opacity="0.55" />
              <circle cx="0" cy="0" r="11" fill={navyTones[1]} stroke={navyTones[3]} strokeWidth="1.5" />
              <path d="M-5 -5 L5 5 M5 -5 L-5 5" stroke={brand.off_white} strokeWidth="2.8" strokeLinecap="round" />
            </g>
          </g>
        )}
      </g>

      {/* 6. Integration block across nuclear pore */}
      <g data-layer="integration-block">
        {blockIntegrate > 0 && (
          <g data-block="integrate" opacity={0.25 + 0.75 * intEase}>
            {/* Pre-integration complex stalled before nuclear pore */}
            <ellipse cx="294" cy="342" rx="20" ry="12" fill={charcoalTones[3]} />
            <ellipse cx="294" cy="340" rx="17" ry="9.5" fill={charcoalTones[1]} />
            <ellipse cx="289" cy="337" rx="9" ry="4.5" fill={charcoalTones[0]} opacity="0.6" />
            <path
              d="M276 336 Q296 342 314 360"
              fill="none"
              stroke={yellowTones[0]}
              strokeWidth="2.2"
              strokeDasharray="4 4"
              strokeLinecap="round"
            />
            {/* 4-tone yellow + navy blocking shield/clamp at (324, 376) */}
            <g data-label-target="block_integrate" transform={`translate(324 376) scale(${shieldPulse})`}>
              <path d="M-26 -20 H26 L22 12 L0 26 L-22 12 Z" fill={brand.night} opacity="0.34" transform="translate(2 3)" />
              <path d="M-26 -20 H26 L22 12 L0 26 L-22 12 Z" fill={navyTones[3]} />
              <path d="M-22 -16 H22 L18 10 L0 22 L-18 10 Z" fill={yellowTones[2]} />
              <path d="M-19 -13 H19 L15 8 L0 18 L-15 8 Z" fill={yellowTones[1]} />
              <path d="M-19 -13 H19 L0 1 L-19 -13 Z" fill={yellowTones[0]} opacity="0.82" />
              <path d="M-15 8 L0 1 L15 8 L0 18 Z" fill={yellowTones[3]} opacity="0.55" />
              <rect x="-15" y="-5" width="30" height="10" rx="4" fill={navyTones[1]} stroke={navyTones[3]} strokeWidth="1.2" />
              <path d="M-9 0 H9" stroke={brand.off_white} strokeWidth="3.2" strokeLinecap="round" />
            </g>
          </g>
        )}
      </g>

      {/* 7. Halted budding at upper-right membrane: no new virions produced */}
      <g data-layer="halted-budding">
        {(blockRt > 0 || blockIntegrate > 0) && (
          <g data-halted-budding="true">
            <circle
              cx="432"
              cy="156"
              r="24"
              fill="none"
              stroke={cellTones[0]}
              strokeWidth="2.2"
              strokeDasharray="5 5"
              opacity="0.62"
            />
            <circle
              cx="432"
              cy="156"
              r="14"
              fill="none"
              stroke={brand.off_white}
              strokeWidth="1.5"
              strokeDasharray="3 4"
              opacity="0.4"
            />
            <path
              d="M423 147 L441 165 M441 147 L423 165"
              stroke={cellTones[0]}
              strokeWidth="2.6"
              strokeLinecap="round"
              opacity="0.68"
            />
          </g>
        )}
      </g>

      <DiagramAnnotations labels={LABELS} visibleLabels={visibleLabels} />
    </svg>
  );
};
