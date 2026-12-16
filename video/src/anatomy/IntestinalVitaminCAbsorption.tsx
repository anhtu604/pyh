import React from 'react';
import type {OrganProps} from './ArterySection';
import {DiagramAnnotations, ProcessArrow, resolveCueLevel, type DiagramLabels} from './annotations';
import {brand} from './palette';
import {ENTITY_COLORS} from './entityColors';
import {hexToRgba} from '../style/pyhStyle';
export const CONTENT_BOX = {left: 40, top: 55, width: 480, height: 450};
export const FOCUS_REGIONS = {
  overview: {left: 0, top: 0, width: 560, height: 560},
  detail: {left: 65, top: 125, width: 430, height: 310},
};
export const VILLUS_CENTERS = [120, 230, 340] as const;
export const PARTICLES: ReadonlyArray<{cx: number; cy: number}> = [
  {cx: 75, cy: 140},
  {cx: 108, cy: 170},
  {cx: 140, cy: 140},
  {cx: 175, cy: 170},
  {cx: 208, cy: 140},
  {cx: 242, cy: 170},
  {cx: 275, cy: 140},
  {cx: 296, cy: 170},
  {cx: 344, cy: 140},
  {cx: 375, cy: 170},
  {cx: 408, cy: 140},
  {cx: 442, cy: 170},
];
export const LABELS: DiagramLabels = {
  lumen: {text: 'Lòng ruột', region: 'detail', x: 30, y: 55, width: 230, height: 36, anchor: [160, 132] as const, target: 'lumen', targetBox: {left: 45, top: 110, width: 470, height: 280}},
  cells: {text: 'Tế bào hấp thu', region: 'detail', x: 300, y: 55, width: 230, height: 36, anchor: [320, 280] as const, target: 'cells', targetBox: {left: 45, top: 195, width: 470, height: 275}},
  blood: {text: 'Mạch máu', region: 'detail', x: 160, y: 490, width: 230, height: 36, anchor: [430, 432] as const, target: 'blood', targetBox: {left: 70, top: 421, width: 420, height: 22}},
};
export const CUE_ACTIONS = ['flow', 'absorb', 'retain'] as const;
/** Qualitative intestinal absorption; severity is illustrative, not a dose-response scale. */
export const IntestinalVitaminCAbsorption: React.FC<OrganProps> = ({state, severity, cueProgress, visibleLabels = []}) => {
  // FX2 (bác sĩ 2026-12-12, 1a): vào xong đứng yên, không lặp.
  const disease = state === 'diseased' ? Math.max(0, Math.min(1, severity)) : 0;
  const rawAbsorb = cueProgress?.absorb;
  const baseAbsorb =
    typeof rawAbsorb === 'number' && Number.isFinite(rawAbsorb)
      ? Math.max(0, Math.min(1, rawAbsorb))
      : 0;
  const absorb = resolveCueLevel('absorb', baseAbsorb, LABELS, visibleLabels);
  return (
    <svg viewBox="0 0 560 560" width="100%" height="100%" role="img" aria-label="Hấp thu vitamin C ở ruột" data-state={state}>
      <g data-layer="intestinal-absorption">
        <rect data-label-target="lumen" x="45" y="110" width="470" height="360" rx="25" fill={hexToRgba(ENTITY_COLORS.tissue_normal.hex, 0.16)} stroke={brand.navy} strokeWidth="3" />
        <path
          data-label-target="cells"
          d="M45 390 L75 390 Q95 390 95 340 V230 Q95 195 120 195 Q145 195 145 230 V340 Q145 390 175 390 Q205 390 205 340 V230 Q205 195 230 195 Q255 195 255 230 V340 Q255 390 285 390 Q315 390 315 340 V230 Q315 195 340 195 Q365 195 365 230 V340 Q365 390 395 390 H515 V470 H45Z"
          fill={hexToRgba(ENTITY_COLORS.tissue_normal.hex, 0.32)}
          stroke={brand.navy}
          strokeWidth="2"
        />
        {VILLUS_CENTERS.map((x) => (
          <g key={x}>
            <path d={`M${x - 15} 340 V235 Q${x} 210 ${x + 15} 235 V340`} fill={hexToRgba(brand.off_white, 0.72)} stroke={hexToRgba(brand.navy, 0.45)} />
            {Array.from({length: 8}, (_, i) => (
              <path key={i} d={`M${x - 20} ${245 + i * 14} H${x - 10} M${x + 10} ${245 + i * 14} H${x + 20}`} stroke={brand.navy} />
            ))}
          </g>
        ))}
        <g data-label-target="blood">
          <path d="M70 432 H490" stroke={ENTITY_COLORS.blood_flow.hex} strokeWidth="22" />
          <path d="M70 427 H490" stroke={hexToRgba(brand.off_white, 0.45)} strokeWidth="9" />
        </g>
        {PARTICLES.map((p, i) => (
          <circle key={i} cx={p.cx} cy={p.cy} r={6 + disease * 2} fill={brand.yellow} stroke={brand.navy} />
        ))}
        {absorb > 0 && (
          <g data-cue="absorb" opacity={Number(absorb.toFixed(3))}>
            <ProcessArrow d="M230 260 V365 L218 353 M230 365 L242 353" />
            <circle data-absorb-dot="true" cx="230" cy={260 + 100 * absorb * (1 - disease * 0.5)} r="6" fill={brand.yellow} />
          </g>
        )}
      </g>
      <DiagramAnnotations labels={LABELS} visibleLabels={visibleLabels} />
    </svg>
  );
};
