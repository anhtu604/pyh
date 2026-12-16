import React from 'react';
import {useCurrentFrame, useVideoConfig} from 'remotion';
import type {OrganProps} from './ArterySection';
import {DiagramAnnotations, ProcessArrow, type DiagramLabels} from './annotations';
import {ENTITY_COLORS} from './entityColors';
import {brand} from './palette';
import {hexToRgba} from '../style/pyhStyle';

export const CONTENT_BOX = {left: 36, top: 48, width: 488, height: 464};

export const FOCUS_REGIONS = {
  overview: {left: 0, top: 0, width: 560, height: 560},
  energy: {left: 44, top: 112, width: 210, height: 220},
  protein: {left: 44, top: 344, width: 210, height: 150},
  muscle: {left: 300, top: 120, width: 220, height: 360},
};

export const LABELS: DiagramLabels = {
  energy: {text: 'Năng lượng', region: 'energy', x: 34, y: 42, width: 196, height: 46, anchor: [148, 185] as const, target: 'energy', targetBox: {left: 74, top: 134, width: 162, height: 152}},
  protein: {text: 'Đạm', region: 'protein', x: 40, y: 472, width: 150, height: 46, anchor: [148, 410] as const, target: 'protein', targetBox: {left: 74, top: 302, width: 162, height: 122}},
  muscle: {text: 'Tổng khẩu phần', region: 'muscle', x: 292, y: 42, width: 234, height: 46, anchor: [410, 220] as const, target: 'muscle', targetBox: {left: 310, top: 134, width: 192, height: 290}},
};

export const CUE_ACTIONS = ['recycle', 'waste', 'withdraw'] as const;

/** Qualitative meal energy + protein balance diagram (S11); no patient nutrition prescription. */
export const energyProteinGeometry = (
  state: OrganProps['state'],
  severity: number,
  _frame: number,
  _fps: number,
  cues?: Record<string, number>,
) => {
  const level = state === 'normal' ? 0 : Math.max(0, Math.min(1, severity));
  const active = (key: string) => (cues ? Math.max(0, Math.min(1, cues[key] ?? 0)) : 1);
  const energyDeficit = level * Math.max(active('waste'), active('withdraw'));
  const synthesisActive = 1 - energyDeficit * 0.7;
  // FX2 (bác sĩ 2026-12-12, 1a): vào xong đứng yên, không lặp.
  const phase = 0.5;
  return {energyDeficit, synthesisActive, phase};
};

export const EnergyProteinMealBalance: React.FC<OrganProps> = ({
  state,
  severity,
  cueProgress,
  visibleLabels = [],
}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const g = energyProteinGeometry(state, severity, frame, fps, cueProgress);
  const fuelHeight = Math.round(118 * (1 - g.energyDeficit * 0.72));
  const muscleFillRatio = Math.max(0.32, 1 - g.energyDeficit * 0.55);

  return (
    <svg
      viewBox="0 0 560 560"
      width="100%"
      height="100%"
      role="img"
      aria-label="Sơ đồ bữa ăn đủ năng lượng và đạm trong tổng khẩu phần"
      data-state={state}
      data-view="energy_protein"
    >
      <g data-layer="daily-intake-frame">
        <rect
          x="38"
          y="98"
          width="484"
          height="362"
          rx="28"
          fill={brand.off_white}
          stroke={brand.navy}
          strokeWidth="3"
        />
        <rect
          x="56"
          y="116"
          width="198"
          height="326"
          rx="20"
          fill={hexToRgba(brand.navy, 0.05)}
          stroke={hexToRgba(brand.navy, 0.28)}
          strokeWidth="2"
        />
      </g>

      <g data-layer="energy-fuel" data-label-target="energy">
        <rect
          x="74"
          y="134"
          width="162"
          height="152"
          rx="16"
          fill={hexToRgba(brand.yellow, 0.14)}
          stroke={brand.navy}
          strokeWidth="2.5"
        />
        <rect
          x="94"
          y={272 - fuelHeight}
          width="50"
          height={fuelHeight}
          rx="10"
          fill={brand.yellow}
          stroke={brand.navy}
          strokeWidth="2"
        />
        <rect
          x="94"
          y="154"
          width="50"
          height="118"
          rx="10"
          fill="none"
          stroke={brand.navy}
          strokeWidth="2"
          strokeDasharray="6 4"
        />
        <path
          d="M188 164 L170 208 H192 L176 250 L212 198 H188 Z"
          fill={brand.yellow}
          stroke={brand.navy}
          strokeWidth="2"
          opacity={0.45 + g.synthesisActive * 0.55}
        />
      </g>

      <g data-layer="protein-blocks" data-label-target="protein">
        <rect
          x="74"
          y="302"
          width="162"
          height="122"
          rx="16"
          fill={hexToRgba(ENTITY_COLORS.tissue_normal.hex, 0.16)}
          stroke={brand.navy}
          strokeWidth="2.5"
        />
        {Array.from({length: 4}, (_, i) => (
          <rect
            key={i}
            x={90 + (i % 2) * 66}
            y={322 + Math.floor(i / 2) * 44}
            width="54"
            height="32"
            rx="8"
            fill={brand.teal}
            stroke={brand.navy}
            strokeWidth="2"
          />
        ))}
      </g>

      <g data-layer="synthesis-flow">
        <ProcessArrow d="M242 210 Q282 210 302 252 L290 245 M302 252 L309 238" visible={g.synthesisActive > 0.35} />
        <ProcessArrow d="M242 362 Q282 362 302 316 L290 324 M302 316 L309 330" />
        <circle
          cx={246 + g.phase * 52}
          cy={210 + g.phase * 40}
          r="6"
          fill={brand.yellow}
          opacity={g.synthesisActive}
        />
        <circle cx={246 + g.phase * 52} cy={362 - g.phase * 42} r="6" fill={brand.teal} />
      </g>

      <g data-layer="muscle-repair-stage" data-label-target="muscle">
        <rect
          x="310"
          y="134"
          width="192"
          height="290"
          rx="22"
          fill={hexToRgba(ENTITY_COLORS.tissue_normal.hex, 0.12)}
          stroke={brand.navy}
          strokeWidth="2.5"
        />
        {Array.from({length: 5}, (_, i) => {
          const fiberH = Math.round(212 * muscleFillRatio);
          const fiberY = 172 + (212 - fiberH) / 2;
          return (
            <g key={i}>
              <rect
                x={332 + i * 31}
                y="172"
                width="22"
                height="212"
                rx="11"
                fill="none"
                stroke={hexToRgba(brand.navy, 0.3)}
                strokeWidth="2"
                strokeDasharray="5 4"
              />
              <rect
                x={332 + i * 31}
                y={fiberY}
                width="22"
                height={fiberH}
                rx="11"
                fill={brand.teal}
                stroke={brand.navy}
                strokeWidth="2"
                opacity={0.45 + g.synthesisActive * 0.5}
              />
            </g>
          );
        })}
      </g>

      <DiagramAnnotations labels={LABELS} visibleLabels={visibleLabels} fontSize={25} />
    </svg>
  );
};
