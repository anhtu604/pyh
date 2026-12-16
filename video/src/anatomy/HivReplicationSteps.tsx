import React from 'react';
import {useCurrentFrame, useVideoConfig} from 'remotion';
import type {OrganProps} from './ArterySection';
import {brand} from './palette';
import {DiagramAnnotations, ProcessArrow, requiredCuesForLabels, type DiagramLabels} from './annotations';
import {fourTones, mixHex, smoothstep} from './shade';

export const CONTENT_BOX = {left: 28, top: 28, width: 504, height: 504};
export const CUE_ACTIONS = ['bind', 'enter', 'reverse_transcribe', 'integrate', 'bud'] as const;
export const FOCUS_REGIONS = {
  overview: {left: 0, top: 0, width: 560, height: 560},
  bind: {left: 48, top: 64, width: 175, height: 155},
  rna: {left: 118, top: 170, width: 175, height: 145},
  dna: {left: 148, top: 248, width: 180, height: 130},
  nucleus: {left: 164, top: 320, width: 252, height: 185},
  bud: {left: 344, top: 76, width: 184, height: 196},
};
export const LABELS: DiagramLabels = {
  hiv: {text: 'HIV', region: 'bind', x: 24, y: 18, width: 108, height: 36, anchor: [118, 114], target: 'hiv', requires: 'bind', targetBox: {left: 86, top: 82, width: 64, height: 64}},
  viral_rna: {text: 'RNA vi rút', region: 'rna', x: 150, y: 18, width: 148, height: 36, anchor: [198, 224], target: 'viral_rna', requires: 'enter', targetBox: {left: 170, top: 210, width: 58, height: 28}},
  viral_dna: {text: 'DNA vi rút', region: 'dna', x: 24, y: 312, width: 148, height: 36, anchor: [224, 310], target: 'viral_dna', requires: 'reverse_transcribe', targetBox: {left: 192, top: 298, width: 68, height: 24}},
  host_dna: {text: 'DNA tế bào', region: 'nucleus', x: 194, y: 504, width: 162, height: 36, anchor: [288, 412], target: 'host_dna', targetBox: {left: 208, top: 398, width: 148, height: 28}},
  new_virus: {text: 'Vi rút mới', region: 'bud', x: 386, y: 18, width: 150, height: 36, anchor: [446, 134], target: 'new_virus', requires: 'bud', targetBox: {left: 417, top: 105, width: 58, height: 58}},
};

const clamp = (value: number) => Math.max(0, Math.min(1, value));

// Derived 4-tone flat palettes from brand tokens only.
const windowTones = fourTones(brand.night);
const navyTones = fourTones(brand.navy);
const tealTones = fourTones(brand.teal);
const yellowTones = fourTones(brand.yellow);
const charcoalTones = fourTones(brand.charcoal);
const offWhiteTones = fourTones(brand.off_white);

const cytoplasmMid = mixHex(brand.teal, brand.navy, 0.55);
const cytoplasmDeep = mixHex(brand.teal, brand.night, 0.72);
const cytoplasmLight = mixHex(brand.teal, brand.off_white, 0.28);
const organelleBody = mixHex(brand.teal, brand.navy, 0.35);

const virionEnvelope = mixHex(brand.yellow, brand.charcoal, 0.25);
const virionEnvelopeLit = mixHex(brand.yellow, brand.off_white, 0.3);
const virionEnvelopeDeep = mixHex(brand.yellow, brand.navy, 0.45);
const capsidBody = mixHex(brand.charcoal, brand.navy, 0.35);
const capsidLit = mixHex(brand.charcoal, brand.off_white, 0.25);
const enzymeColor = mixHex(brand.yellow, brand.teal, 0.35);

const membraneBeads: readonly [number, number][] = [
  [54, 198], [70, 182], [90, 170], [148, 161], [176, 161], [204, 162],
  [234, 163], [264, 163], [294, 164], [324, 165], [354, 167], [384, 171],
  [456, 189], [482, 206],
];

const ribosomes: readonly [number, number][] = [
  [84, 246], [108, 336], [136, 384], [146, 444], [174, 304], [254, 248],
  [318, 256], [344, 294], [386, 326], [424, 372], [442, 396], [404, 468],
];

const mitochondria: readonly [number, number, number][] = [
  [96, 286, -24],
  [454, 306, 22],
  [434, 444, -18],
];

const nuclearPorePairs: readonly [number, number, number][] = [
  [236, 345, -34],
  [348, 348, 34],
  [174, 404, -82],
  [402, 424, 84],
];

const hostDnaRungs = [220, 234, 248, 262, 276, 290, 304, 318, 332, 346] as const;

const virionSpikes = (cx: number, cy: number, radius: number, count: number, offsetDeg = 0) =>
  Array.from({length: count}, (_, idx) => {
    const angle = ((idx * 360) / count + offsetDeg) * (Math.PI / 180);
    const sx = cx + Math.cos(angle) * radius;
    const sy = cy + Math.sin(angle) * radius;
    const hx = cx + Math.cos(angle) * (radius + 7);
    const hy = cy + Math.sin(angle) * (radius + 7);
    return {sx, sy, hx, hy};
  });

const HivVirion: React.FC<{
  cx: number;
  cy: number;
  radius: number;
  spikeCount: number;
  opacity?: number;
}> = ({cx, cy, radius, spikeCount, opacity = 1}) => {
  const spikes = virionSpikes(cx, cy, radius, spikeCount, 90);
  const innerR = radius * 0.78;
  const matrixR = radius * 0.64;
  return (
    <g opacity={opacity}>
      {spikes.map(({sx, sy, hx, hy}, idx) => (
        <g key={idx}>
          <path
            d={`M${sx.toFixed(1)} ${sy.toFixed(1)} L${hx.toFixed(1)} ${hy.toFixed(1)}`}
            stroke={yellowTones[2]}
            strokeWidth="2.4"
            strokeLinecap="round"
          />
          <circle cx={hx} cy={hy} r={radius > 16 ? 3.8 : 2.8} fill={idx % 2 === 0 ? brand.yellow : yellowTones[0]} />
        </g>
      ))}
      <circle cx={cx} cy={cy} r={radius} fill={virionEnvelopeDeep} />
      <circle cx={cx - 1.2} cy={cy - 1.2} r={radius - 2} fill={virionEnvelope} />
      <path
        d={`M${cx - radius * 0.72} ${cy - radius * 0.25} A${radius * 0.85} ${radius * 0.85} 0 0 1 ${cx + radius * 0.35} ${cy - radius * 0.72}`}
        fill="none"
        stroke={virionEnvelopeLit}
        strokeWidth="2.2"
        strokeLinecap="round"
      />
      <circle cx={cx} cy={cy} r={innerR} fill={capsidBody} />
      <circle cx={cx} cy={cy} r={matrixR} fill={navyTones[3]} />
      <path
        d={`M${cx - radius * 0.34} ${cy - radius * 0.42} L${cx + radius * 0.34} ${cy - radius * 0.42} L${cx + radius * 0.2} ${cy + radius * 0.44} L${cx - radius * 0.2} ${cy + radius * 0.44}Z`}
        fill={capsidLit}
      />
      <path
        d={`M${cx - radius * 0.14} ${cy - radius * 0.26} Q${cx + radius * 0.06} ${cy - radius * 0.06} ${cx - radius * 0.1} ${cy + radius * 0.22}`}
        fill="none"
        stroke={brand.yellow}
        strokeWidth="1.8"
        strokeLinecap="round"
      />
      <path
        d={`M${cx + radius * 0.14} ${cy - radius * 0.24} Q${cx - radius * 0.04} ${cy + radius * 0.04} ${cx + radius * 0.1} ${cy + radius * 0.24}`}
        fill="none"
        stroke={offWhiteTones[1]}
        strokeWidth="1.6"
        strokeLinecap="round"
      />
      <circle cx={cx - radius * 0.08} cy={cy + radius * 0.28} r={radius > 16 ? 2.2 : 1.6} fill={tealTones[0]} />
    </g>
  );
};

export const HivReplicationSteps: React.FC<OrganProps> = ({
  state,
  severity,
  visibleLabels,
  cueProgress,
}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const level = state === 'normal' ? 0 : clamp(severity);
  const t = clamp(frame / Math.max(1, fps) / 6);

  const requiredCues = requiredCuesForLabels(LABELS, visibleLabels);

  const resolveStep = (action: (typeof CUE_ACTIONS)[number], start: number, span: number) => {
    const base =
      level <= 0
        ? 0
        : cueProgress
          ? level * clamp(cueProgress[action] ?? 0)
          : level * (0.35 + 0.65 * smoothstep((t - start) / span));
    return requiredCues.has(action) ? Math.max(base, 1) : base;
  };

  const bind = resolveStep('bind', 0, 0.25);
  const enter = resolveStep('enter', 0.18, 0.25);
  const reverseTranscribe = resolveStep('reverse_transcribe', 0.36, 0.25);
  const integrate = resolveStep('integrate', 0.54, 0.25);
  const bud = resolveStep('bud', 0.72, 0.28);

  const bindActive = bind > 0;
  const enterActive = enter > 0;
  const rtActive = reverseTranscribe > 0;
  const integrateActive = integrate > 0;
  const budActive = bud > 0;

  const bindVirionY = 114 - (1 - smoothstep(bind)) * 18;
  const budVirionY = 138 - smoothstep(bud) * 4;
  // FX2 (bác sĩ 2026-12-12, 1a): vào xong đứng yên, không lặp.
  const rnaWaveShift = 0;

  return (
    <svg
      viewBox="0 0 560 560"
      width="100%"
      height="100%"
      role="img"
      aria-label="Chu trình nhân lên của HIV trong tế bào T CD4"
      data-state={state}
      data-severity={level}
    >
      {/* 1. Extracellular & specimen window (4 flat dark tones) */}
      <g data-layer="sample-window">
        <rect x="30" y="30" width="500" height="500" rx="32" fill={brand.night} opacity="0.24" />
        <rect x="28" y="28" width="504" height="504" rx="32" fill={windowTones[3]} />
        <rect x="34" y="34" width="492" height="492" rx="28" fill={brand.night} />
        <rect x="38" y="38" width="484" height="224" rx="24" fill={navyTones[3]} />
        <ellipse cx="280" cy="116" rx="206" ry="70" fill={brand.navy} opacity="0.72" />
        <path
          d="M52 92 Q178 68 308 90 T506 82 M56 138 Q194 114 334 138 T504 130"
          fill="none"
          stroke={navyTones[0]}
          strokeWidth="1"
          opacity="0.32"
        />
        <circle cx="72" cy="76" r="5" fill={navyTones[2]} />
        <circle cx="256" cy="70" r="4" fill={navyTones[1]} />
        <circle cx="348" cy="84" r="5.5" fill={navyTones[2]} />
        <circle cx="486" cy="78" r="4.5" fill={navyTones[1]} />
        <rect
          x="30"
          y="30"
          width="500"
          height="500"
          rx="30"
          fill="none"
          stroke={tealTones[2]}
          strokeWidth="1.2"
          opacity="0.5"
        />
      </g>

      {/* 2. Host CD4 T-cell plasma membrane, receptors & cytoplasmic organelles */}
      <g data-layer="host-cell-membrane">
        <path
          d="M44 234 C44 180 90 162 158 166 C236 170 320 166 400 178 C474 190 520 226 520 302 C520 422 478 520 288 520 C100 520 44 430 44 302 Z"
          fill={brand.night}
          opacity="0.28"
        />
        <path
          d="M42 228 C42 174 88 156 156 160 C235 164 318 160 398 172 C472 184 518 220 518 296 C518 418 476 516 286 516 C98 516 42 426 42 296 Z"
          fill={tealTones[3]}
        />
        <path
          d="M47 229 C47 179 91 162 157 166 C235 170 317 166 396 178 C467 189 512 224 512 297 C512 414 471 510 286 510 C103 510 47 422 47 297 Z"
          fill={tealTones[1]}
        />
        <path
          d="M52 231 C52 184 94 168 158 172 C235 176 316 172 394 183 C462 194 506 227 506 298 C506 409 466 504 286 504 C108 504 52 418 52 298 Z"
          fill={tealTones[2]}
        />
        <path
          d="M57 233 C57 189 97 174 159 178 C235 182 315 178 392 189 C457 199 500 231 500 299 C500 404 461 498 286 498 C113 498 57 414 57 299 Z"
          fill={cytoplasmDeep}
        />
        <ellipse cx="268" cy="274" rx="186" ry="88" fill={cytoplasmMid} opacity="0.72" />
        <ellipse cx="242" cy="242" rx="132" ry="52" fill={organelleBody} opacity="0.45" />
        <path
          d="M66 196 C106 164 166 160 248 164 C312 167 368 169 418 178"
          fill="none"
          stroke={tealTones[0]}
          strokeWidth="1.3"
          strokeLinecap="round"
          opacity="0.8"
        />

        {/* Phospholipid head beads along upper plasma membrane */}
        {membraneBeads.map(([bx, by], idx) => (
          <circle
            key={idx}
            cx={bx}
            cy={by}
            r="3"
            fill={idx % 2 === 0 ? tealTones[0] : offWhiteTones[2]}
            opacity="0.72"
          />
        ))}

        {/* Surface CD4 receptor stalks & co-receptor */}
        <g>
          <rect x="114" y="146" width="8" height="22" rx="3" fill={tealTones[0]} />
          <path
            d="M107 142 Q118 152 129 142 L126 150 Q118 157 110 150 Z"
            fill={offWhiteTones[1]}
          />
          <circle cx="118" cy="145" r="3" fill={tealTones[1]} />
          {/* Secondary resting CD4 receptor */}
          <rect x="82" y="156" width="6" height="18" rx="2.5" fill={tealTones[1]} />
          <circle cx="85" cy="154" r="4" fill={tealTones[0]} />
          {/* Co-receptor serpentine loop */}
          <path
            d="M132 164 C132 153 141 153 141 164 C141 154 149 154 149 164"
            fill="none"
            stroke={offWhiteTones[2]}
            strokeWidth="2.4"
            strokeLinecap="round"
          />
        </g>

        {/* Rough endoplasmic reticulum folds (left and lower-right) */}
        <g>
          <path
            d="M78 352 Q118 338 142 362 Q156 382 124 398 Q92 414 114 438 Q134 456 156 446"
            fill="none"
            stroke={tealTones[2]}
            strokeWidth="8"
            strokeLinecap="round"
          />
          <path
            d="M78 352 Q118 338 142 362 Q156 382 124 398 Q92 414 114 438 Q134 456 156 446"
            fill="none"
            stroke={tealTones[0]}
            strokeWidth="2.2"
            strokeLinecap="round"
          />
          <path
            d="M412 356 Q448 344 468 372 Q480 392 448 408 Q418 422 436 448"
            fill="none"
            stroke={tealTones[2]}
            strokeWidth="7"
            strokeLinecap="round"
          />
          <path
            d="M412 356 Q448 344 468 372 Q480 392 448 408 Q418 422 436 448"
            fill="none"
            stroke={tealTones[0]}
            strokeWidth="2"
            strokeLinecap="round"
          />
        </g>

        {/* Golgi apparatus stacked cisternae + transport vesicles */}
        <g>
          {[0, 1, 2, 3].map((row) => (
            <path
              key={row}
              d={`M${352 + row * 4} ${248 + row * 12} Q${392 + row * 3} ${236 + row * 12} ${426 - row * 3} ${252 + row * 12}`}
              fill="none"
              stroke={row % 2 === 0 ? tealTones[0] : cytoplasmLight}
              strokeWidth="5"
              strokeLinecap="round"
            />
          ))}
          <circle cx="344" cy="256" r="4" fill={tealTones[0]} />
          <circle cx="434" cy="264" r="4.5" fill={offWhiteTones[2]} />
          <circle cx="426" cy="288" r="3.5" fill={tealTones[1]} />
        </g>

        {/* Mitochondria with inner cristae */}
        {mitochondria.map(([mx, my, deg], idx) => (
          <g key={idx} transform={`translate(${mx} ${my}) rotate(${deg})`}>
            <ellipse rx="24" ry="12" fill={navyTones[2]} />
            <ellipse rx="20" ry="9" fill={tealTones[2]} />
            <path
              d="M-15 0 L-10 -5 L-4 5 L2 -5 L8 5 L14 -4"
              fill="none"
              stroke={tealTones[0]}
              strokeWidth="1.8"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </g>
        ))}

        {/* Cytoskeletal tracks & free ribosomes */}
        <path
          d="M112 224 Q202 252 292 246 T446 218 M132 292 Q232 308 358 302"
          fill="none"
          stroke={tealTones[1]}
          strokeWidth="1"
          opacity="0.32"
        />
        {ribosomes.map(([rx, ry], idx) => (
          <circle
            key={idx}
            cx={rx}
            cy={ry}
            r="2.4"
            fill={idx % 3 === 0 ? offWhiteTones[1] : tealTones[0]}
          />
        ))}
      </g>

      {/* 3. Host cell nucleus, nuclear pores & intact double-stranded host DNA */}
      <g data-layer="host-nucleus">
        <ellipse cx="290" cy="420" rx="120" ry="80" fill={brand.night} opacity="0.3" />
        <ellipse cx="288" cy="416" rx="118" ry="78" fill={navyTones[3]} />
        <ellipse cx="288" cy="416" rx="111" ry="72" fill={navyTones[1]} />
        <ellipse cx="285" cy="413" rx="103" ry="65" fill={navyTones[2]} />
        <ellipse cx="276" cy="404" rx="76" ry="44" fill={navyTones[0]} opacity="0.34" />

        {/* Nuclear envelope rim with pore gaps */}
        <path
          d="M248 343 A115 75 0 0 1 334 345 M362 356 A115 75 0 0 1 402 410 M398 438 A115 75 0 0 1 178 438 M174 392 A115 75 0 0 1 224 352"
          fill="none"
          stroke={tealTones[0]}
          strokeWidth="2.4"
          strokeLinecap="round"
          opacity="0.78"
        />

        {/* Nuclear pore complexes */}
        {nuclearPorePairs.map(([px, py, deg], idx) => (
          <g key={idx} transform={`translate(${px} ${py}) rotate(${deg})`}>
            <circle cx="-8" cy="0" r="4" fill={tealTones[0]} />
            <circle cx="8" cy="0" r="4" fill={tealTones[0]} />
            <rect x="-5" y="-3" width="10" height="6" rx="2" fill={navyTones[3]} />
          </g>
        ))}

        {/* Nucleolus */}
        <circle cx="354" cy="442" r="16" fill={navyTones[3]} />
        <circle cx="351" cy="439" r="10.5" fill={navyTones[1]} />
        <circle cx="348" cy="436" r="4.5" fill={navyTones[0]} opacity="0.5" />

        {/* Intact double-stranded host DNA helix centered at (288, 412) */}
        <g data-label-target="host_dna">
          {hostDnaRungs.map((rx, idx) => {
            const wave = Math.sin((rx - 216) * 0.085) * 11;
            const yTop = 412 - Math.abs(wave) - 2;
            const yBot = 412 + Math.abs(wave) + 2;
            return (
              <rect
                key={rx}
                x={rx - 1.2}
                y={yTop}
                width="2.4"
                height={Math.max(4, yBot - yTop)}
                rx="1"
                fill={idx % 2 === 0 ? tealTones[0] : offWhiteTones[1]}
                opacity="0.88"
              />
            );
          })}
          <path
            d="M210 412 Q228 394 246 412 T282 412 T318 412 T354 412"
            fill="none"
            stroke={tealTones[0]}
            strokeWidth="3.2"
            strokeLinecap="round"
          />
          <path
            d="M210 412 Q228 430 246 412 T282 412 T318 412 T354 412"
            fill="none"
            stroke={offWhiteTones[1]}
            strokeWidth="3"
            strokeLinecap="round"
          />
        </g>
      </g>

      {/* 4. HIV attachment & CD4 binding */}
      {bindActive ? (
        <g data-layer="hiv-binding" data-step="bind">
          <ellipse
            cx="118"
            cy="148"
            rx={16 + smoothstep(bind) * 4}
            ry="6"
            fill="none"
            stroke={brand.yellow}
            strokeWidth="2"
            opacity={0.45 + 0.55 * smoothstep(bind)}
          />
          <g data-label-target="hiv">
            <HivVirion
              cx={118}
              cy={bindVirionY}
              radius={25}
              spikeCount={10}
              opacity={0.45 + 0.55 * smoothstep(bind)}
            />
          </g>
        </g>
      ) : (
        <g data-layer="hiv-binding" />
      )}

      {/* 5. Viral fusion & RNA release into cytoplasm */}
      {enterActive ? (
        <g data-layer="viral-entry" data-step="enter">
          <path
            d="M144 163 Q156 177 170 164"
            fill={navyTones[3]}
            stroke={virionEnvelope}
            strokeWidth="2.5"
            strokeLinecap="round"
          />
          {/* Uncoating capsid fragments */}
          <path
            d="M164 198 L178 192 L182 208 L168 212 Z"
            fill={capsidBody}
          />
          <path
            d="M181 206 L193 200 L195 212 L184 216 Z"
            fill={capsidLit}
          />
          {/* Released single-stranded viral RNA centered at (198, 224) */}
          <g data-label-target="viral_rna" opacity={0.45 + 0.55 * smoothstep(enter)}>
            <path
              d={`M172 ${220 + rnaWaveShift * 0.4} Q185 ${208 - rnaWaveShift} 198 ${224 + rnaWaveShift * 0.5} T226 ${232 - rnaWaveShift * 0.4}`}
              fill="none"
              stroke={brand.yellow}
              strokeWidth="3.6"
              strokeLinecap="round"
            />
            <path
              d={`M175 ${220 + rnaWaveShift * 0.4} Q185 ${210 - rnaWaveShift} 198 ${224 + rnaWaveShift * 0.5} T223 ${232 - rnaWaveShift * 0.4}`}
              fill="none"
              stroke={yellowTones[0]}
              strokeWidth="1.4"
              strokeLinecap="round"
            />
            {[179, 188, 198, 208, 218].map((nx, idx) => (
              <circle
                key={nx}
                cx={nx}
                cy={218 + (idx % 2 === 0 ? -4 : 6)}
                r="2.2"
                fill={idx % 2 === 0 ? offWhiteTones[1] : yellowTones[0]}
              />
            ))}
          </g>
          <ProcessArrow d="M134 152 Q160 174 176 196 M166 192 L176 196 L175 185" />
        </g>
      ) : (
        <g data-layer="viral-entry" />
      )}

      {/* 6. Reverse transcription of viral RNA into viral dsDNA */}
      {rtActive ? (
        <g data-layer="reverse-transcription" data-step="reverse_transcribe">
          <path
            d="M206 244 Q212 260 218 274"
            fill="none"
            stroke={yellowTones[2]}
            strokeWidth="2.4"
            strokeDasharray="4 4"
            strokeLinecap="round"
          />
          {/* Viral RNA strand entering reverse transcriptase */}
          <path
            d="M190 272 Q204 264 214 282"
            fill="none"
            stroke={brand.yellow}
            strokeWidth="2.6"
            strokeLinecap="round"
          />
          {/* Reverse transcriptase enzyme complex */}
          <g opacity={0.45 + 0.55 * smoothstep(reverseTranscribe)}>
            <ellipse cx="216" cy="288" rx="18" ry="12" fill={tealTones[3]} />
            <ellipse cx="228" cy="292" rx="17" ry="11" fill={enzymeColor} />
            <ellipse cx="222" cy="286" rx="11" ry="6" fill={tealTones[0]} opacity="0.6" />
          </g>
          {/* Synthesized double-stranded viral DNA centered at (224, 310) */}
          <g data-label-target="viral_dna" opacity={0.45 + 0.55 * smoothstep(reverseTranscribe)}>
            {[202, 212, 222, 232, 242, 252].map((dx, idx) => (
              <rect
                key={dx}
                x={dx - 1}
                y="302"
                width="2.2"
                height="16"
                rx="1"
                fill={idx % 2 === 0 ? offWhiteTones[1] : tealTones[0]}
              />
            ))}
            <path
              d="M194 306 Q208 295 224 306 T258 308"
              fill="none"
              stroke={brand.yellow}
              strokeWidth="3.2"
              strokeLinecap="round"
            />
            <path
              d="M194 314 Q208 325 224 314 T258 314"
              fill="none"
              stroke={yellowTones[0]}
              strokeWidth="2.8"
              strokeLinecap="round"
            />
          </g>
        </g>
      ) : (
        <g data-layer="reverse-transcription" />
      )}

      {/* 7. Nuclear entry & proviral DNA integration into host genome */}
      {integrateActive ? (
        <g data-layer="dna-integration" data-step="integrate">
          {/* Viral DNA passing through left nuclear pore into nucleus */}
          <path
            d="M236 322 Q234 342 246 364 T266 394"
            fill="none"
            stroke={brand.yellow}
            strokeWidth="2.6"
            strokeDasharray="5 4"
            strokeLinecap="round"
          />
          <circle cx="242" cy="356" r="5" fill={enzymeColor} />
          <circle cx="250" cy="364" r="4" fill={brand.yellow} />

          {/* Spliced yellow proviral DNA segment inside host DNA at (288, 412) */}
          <g opacity={0.45 + 0.55 * smoothstep(integrate)}>
            {[268, 278, 288, 298, 308].map((px, idx) => (
              <rect
                key={px}
                x={px - 1.3}
                y="402"
                width="2.6"
                height="20"
                rx="1"
                fill={idx % 2 === 0 ? brand.yellow : offWhiteTones[1]}
              />
            ))}
            <path
              d="M262 412 Q274 394 288 412 T314 412"
              fill="none"
              stroke={brand.yellow}
              strokeWidth="4"
              strokeLinecap="round"
            />
            <path
              d="M262 412 Q274 430 288 412 T314 412"
              fill="none"
              stroke={yellowTones[0]}
              strokeWidth="3.4"
              strokeLinecap="round"
            />
            <circle cx="262" cy="412" r="4.2" fill={brand.yellow} stroke={brand.navy} strokeWidth="1.4" />
            <circle cx="314" cy="412" r="4.2" fill={brand.yellow} stroke={brand.navy} strokeWidth="1.4" />
          </g>
        </g>
      ) : (
        <g data-layer="dna-integration" />
      )}

      {/* 8. Viral transcription, assembly & budding of new HIV virions */}
      {budActive ? (
        <g data-layer="viral-budding" data-step="bud">
          {/* Newly transcribed viral RNA & Gag assembly beneath plasma membrane */}
          <path
            d="M396 226 Q408 214 420 224 T438 210"
            fill="none"
            stroke={brand.yellow}
            strokeWidth="2.6"
            strokeLinecap="round"
          />
          <path
            d="M406 196 Q424 184 442 198"
            fill="none"
            stroke={virionEnvelope}
            strokeWidth="5"
            strokeLinecap="round"
          />
          {[408, 416, 424, 432, 440].map((gx, idx) => (
            <circle
              key={gx}
              cx={gx}
              cy={198 + (idx % 2) * 3}
              r="2.8"
              fill={idx % 2 === 0 ? capsidLit : brand.yellow}
            />
          ))}
          {/* Membrane budding neck */}
          <path
            d="M416 182 Q428 164 444 174"
            fill="none"
            stroke={tealTones[0]}
            strokeWidth="2.8"
            strokeLinecap="round"
          />
          {/* Primary newly budded HIV virion centered around (446, 134) */}
          <g data-label-target="new_virus">
            <HivVirion
              cx={446}
              cy={budVirionY}
              radius={22}
              spikeCount={8}
              opacity={0.45 + 0.55 * smoothstep(bud)}
            />
          </g>
          {/* Secondary releasing HIV virion */}
          <HivVirion
            cx={490}
            cy={168}
            radius={14}
            spikeCount={6}
            opacity={0.4 + 0.6 * smoothstep(bud)}
          />
          <ProcessArrow d="M352 342 Q378 290 404 236 M394 242 L404 236 L406 247" />
        </g>
      ) : (
        <g data-layer="viral-budding" />
      )}

      <DiagramAnnotations labels={LABELS} visibleLabels={visibleLabels} />
    </svg>
  );
};
