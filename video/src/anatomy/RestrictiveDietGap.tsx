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
  energy: {left: 52, top: 130, width: 456, height: 90},
  protein: {left: 52, top: 238, width: 456, height: 90},
  micronutrients: {left: 52, top: 346, width: 456, height: 90},
};

export const LABELS: DiagramLabels = {
  energy: {text: 'Năng lượng', region: 'energy', x: 30, y: 42, width: 196, height: 46, anchor: [160, 175] as const, target: 'energy', targetBox: {left: 68, top: 136, width: 424, height: 80}},
  protein: {text: 'Đạm', region: 'protein', x: 356, y: 42, width: 162, height: 46, anchor: [280, 282] as const, target: 'protein', targetBox: {left: 68, top: 244, width: 424, height: 80}},
  micronutrients: {text: 'Vi chất', region: 'micronutrients', x: 340, y: 474, width: 178, height: 46, anchor: [390, 390] as const, target: 'micronutrients', targetBox: {left: 68, top: 352, width: 424, height: 80}},
};

export const CUE_ACTIONS = ['withdraw', 'waste'] as const;

/** Qualitative 3-part nutrient deficit diagram for ungrounded restrictive diets (S12). */
export const restrictiveDietGeometry = (
  state: OrganProps['state'],
  severity: number,
  _frame: number,
  _fps: number,
  cues?: Record<string, number>,
) => {
  const level = state === 'normal' ? 0 : Math.max(0, Math.min(1, severity));
  const active = (key: string) => (cues ? Math.max(0, Math.min(1, cues[key] ?? 0)) : 1);
  const gapRatio = level * Math.max(active('withdraw'), active('waste'), 0.35 * level);
  const riskPulse = level * active('waste');
  // FX2 (bác sĩ 2026-12-12, 1a): vào xong đứng yên, không lặp.
  const phase = 0.5;
  return {gapRatio, riskPulse, phase};
};

const NUTRIENT_BANDS = [
  {id: 'energy', y: 136, baseFill: 0.42},
  {id: 'protein', y: 244, baseFill: 0.46},
  {id: 'micronutrients', y: 352, baseFill: 0.38},
] as const;

export const RestrictiveDietGap: React.FC<OrganProps> = ({
  state,
  severity,
  cueProgress,
  visibleLabels = [],
}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const g = restrictiveDietGeometry(state, severity, frame, fps, cueProgress);
  const barX = 68;
  const fullWidth = 424;

  return (
    <svg
      viewBox="0 0 560 560"
      width="100%"
      height="100%"
      role="img"
      aria-label="Sơ đồ khẩu phần kiêng thiếu căn cứ gây thiếu hụt năng lượng, đạm và vi chất"
      data-state={state}
      data-view="restrictive_gap"
    >
      <g data-layer="intake-container">
        <rect
          x="40"
          y="102"
          width="480"
          height="364"
          rx="28"
          fill={brand.off_white}
          stroke={brand.navy}
          strokeWidth="3"
        />
      </g>

      <g data-layer="three-part-deficit">
        {NUTRIENT_BANDS.map((band, idx) => {
          const retainedRatio = Math.max(0.24, 1 - g.gapRatio * (0.58 + idx * 0.06));
          const retainedW = Math.round(fullWidth * retainedRatio);
          const gapW = fullWidth - retainedW;
          return (
            <g key={band.id} data-deficit-band={band.id} data-label-target={band.id}>
              {/* Full baseline requirement outline */}
              <rect
                x={barX}
                y={band.y}
                width={fullWidth}
                height="80"
                rx="16"
                fill={hexToRgba(brand.yellow, 0.14 + g.riskPulse * 0.12)}
                stroke={brand.navy}
                strokeWidth="2.5"
                strokeDasharray="10 7"
              />
              {/* Retained intake */}
              <rect
                x={barX}
                y={band.y}
                width={retainedW}
                height="80"
                rx="16"
                fill={ENTITY_COLORS.tissue_normal.hex}
                opacity={0.78}
                stroke={brand.navy}
                strokeWidth="2.5"
              />
              {/* Deficit gap highlight */}
              {gapW > 18 ? (
                <g>
                  <rect
                    x={barX + retainedW + 6}
                    y={band.y + 8}
                    width={Math.max(10, gapW - 14)}
                    height="64"
                    rx="12"
                    fill={hexToRgba(brand.yellow, 0.45)}
                    stroke={brand.navy}
                    strokeWidth="2"
                  />
                  <path
                    d={`M${barX + retainedW + 22} ${band.y + 24} L${barX + fullWidth - 22} ${band.y + 56}`}
                    stroke={brand.navy}
                    strokeWidth="2.5"
                    strokeLinecap="round"
                    opacity={0.45}
                  />
                </g>
              ) : null}
            </g>
          );
        })}
      </g>

      <g data-layer="deficit-drop-cue" opacity={0.4 + g.riskPulse * 0.6}>
        <ProcessArrow d="M460 156 V412 L448 398 M460 412 L472 398" />
        <circle cx="460" cy={164 + g.phase * 230} r="7" fill={brand.yellow} stroke={brand.navy} strokeWidth="2" />
      </g>

      <DiagramAnnotations labels={LABELS} visibleLabels={visibleLabels} fontSize={25} />
    </svg>
  );
};
