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
  scale: {left: 44, top: 145, width: 204, height: 245},
  composition: {left: 268, top: 112, width: 248, height: 344},
};

export const LABELS: DiagramLabels = {
  scale: {text: 'Cái cân', region: 'scale', x: 42, y: 42, width: 176, height: 46, anchor: [146, 224] as const, target: 'scale', targetBox: {left: 44, top: 148, width: 202, height: 242}},
  muscle: {text: 'Khối cơ', region: 'composition', x: 288, y: 468, width: 182, height: 46, anchor: [345, 368] as const, target: 'muscle', targetBox: {left: 312, top: 250, width: 66, height: 168}},
  fat: {text: 'Mỡ che hộ', region: 'composition', x: 332, y: 42, width: 192, height: 46, anchor: [345, 205] as const, target: 'fat', targetBox: {left: 312, top: 154, width: 66, height: 200}},
};

export const CUE_ACTIONS = ['waste', 'withdraw', 'recycle'] as const;

/**
 * Qualitative scale vs internal muscle/fat composition diagram (S17-S18):
 * total weight on scale stays lumped together while muscle shrinks and fat masks it.
 * Never displays fabricated kg readings.
 */
export const scaleCompositionGeometry = (
  state: OrganProps['state'],
  severity: number,
  _frame: number,
  _fps: number,
  cues?: Record<string, number>,
) => {
  const level = state === 'normal' ? 0 : Math.max(0, Math.min(1, severity));
  const active = (key: string) => (cues ? Math.max(0, Math.min(1, cues[key] ?? 0)) : 1);
  const muscleDrop = level * Math.max(active('waste'), active('withdraw'));
  const fatMask = muscleDrop * 0.92;
  // FX2 (bác sĩ 2026-12-12, 1a): vào xong đứng yên, không lặp.
  const phase = 0.5;
  return {muscleDrop, fatMask, phase};
};

export const ScaleVsMuscleComposition: React.FC<OrganProps> = ({
  state,
  severity,
  cueProgress,
  visibleLabels = [],
}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const g = scaleCompositionGeometry(state, severity, frame, fps, cueProgress);

  const totalBarH = 264;
  const baseY = 418;
  const muscleH = Math.round(168 * (1 - g.muscleDrop * 0.62));
  const fatH = Math.round(96 + (168 - muscleH) * 0.95);
  const combinedH = Math.min(totalBarH, muscleH + fatH);
  const needleAngleDeg = -8 + Math.sin(g.phase * Math.PI * 2) * 3;

  return (
    <svg
      viewBox="0 0 560 560"
      width="100%"
      height="100%"
      role="img"
      aria-label="Sơ đồ cái cân cộng gộp chung trong khi cơ giảm và mỡ che hộ"
      data-state={state}
      data-view="scale_composition"
    >
      {/* Left: Home scale showing a single lumped total without distinguishing muscle vs fat */}
      <g data-layer="home-scale-lumped" data-label-target="scale">
        <rect
          x="44"
          y="148"
          width="202"
          height="242"
          rx="28"
          fill={brand.off_white}
          stroke={brand.navy}
          strokeWidth="3.5"
        />
        {/* Scale dial window (no fabricated numbers) */}
        <rect
          x="84"
          y="174"
          width="122"
          height="68"
          rx="16"
          fill={brand.navy}
        />
        <path
          d="M104 226 A44 44 0 0 1 186 226"
          fill="none"
          stroke={brand.off_white}
          strokeWidth="3"
          strokeLinecap="round"
          opacity={0.7}
        />
        <line
          x1="145"
          y1="228"
          x2="145"
          y2="188"
          stroke={brand.yellow}
          strokeWidth="4"
          strokeLinecap="round"
          transform={`rotate(${needleAngleDeg.toFixed(1)} 145 228)`}
        />
        <circle cx="145" cy="228" r="5" fill={brand.yellow} />
        {/* Footpad grooves */}
        <rect x="74" y="268" width="54" height="92" rx="12" fill={hexToRgba(brand.navy, 0.08)} stroke={brand.navy} strokeWidth="2" />
        <rect x="162" y="268" width="54" height="92" rx="12" fill={hexToRgba(brand.navy, 0.08)} stroke={brand.navy} strokeWidth="2" />
      </g>

      {/* Connector bracket from internal composition to single scale total */}
      <g data-layer="lumped-sum-bracket">
        <path
          d="M276 168 H260 V394 H276 M248 280 H260"
          fill="none"
          stroke={brand.navy}
          strokeWidth="3"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </g>

      {/* Right: Internal composition bars (Muscle shrinks downward, Fat expands to mask total) */}
      <g data-layer="muscle-fat-composition">
        <rect
          x="284"
          y="112"
          width="234"
          height="346"
          rx="24"
          fill={brand.off_white}
          stroke={brand.navy}
          strokeWidth="3"
        />

        {/* Combined column (total weight looks nearly unchanged) */}
        <rect
          x="312"
          y={baseY - totalBarH}
          width="66"
          height={totalBarH}
          rx="12"
          fill="none"
          stroke={hexToRgba(brand.navy, 0.3)}
          strokeWidth="2"
          strokeDasharray="6 4"
        />
        {/* Muscle slice at bottom of column */}
        <rect
          data-label-target="muscle"
          x="312"
          y={baseY - muscleH}
          width="66"
          height={muscleH}
          rx="10"
          fill={brand.teal}
          stroke={brand.navy}
          strokeWidth="2.5"
        />
        {/* Fat slice stacked above muscle */}
        <rect
          data-label-target="fat"
          x="312"
          y={baseY - combinedH}
          width="66"
          height={Math.max(24, combinedH - muscleH)}
          rx="10"
          fill={brand.yellow}
          stroke={brand.navy}
          strokeWidth="2.5"
        />

        {/* Separate Muscle vs Fat columns on far right to make divergence crystal clear */}
        <rect
          x="408"
          y={baseY - 168}
          width="36"
          height="168"
          rx="8"
          fill="none"
          stroke={hexToRgba(brand.navy, 0.3)}
          strokeWidth="2"
          strokeDasharray="5 4"
        />
        <rect
          x="408"
          y={baseY - muscleH}
          width="36"
          height={muscleH}
          rx="8"
          fill={ENTITY_COLORS.tissue_normal.hex}
          stroke={brand.navy}
          strokeWidth="2"
        />
        <rect
          x="456"
          y={baseY - fatH}
          width="36"
          height={fatH}
          rx="8"
          fill={brand.yellow}
          stroke={brand.navy}
          strokeWidth="2"
        />

        {/* Downward arrow on Muscle, Upward masking arrow on Fat */}
        <ProcessArrow d="M426 254 V334 L417 322 M426 334 L435 322" visible={g.muscleDrop > 0.15} />
        <ProcessArrow d="M474 334 V248 L465 260 M474 248 L483 260" visible={g.fatMask > 0.15} />
      </g>

      <DiagramAnnotations labels={LABELS} visibleLabels={visibleLabels} fontSize={25} />
    </svg>
  );
};
