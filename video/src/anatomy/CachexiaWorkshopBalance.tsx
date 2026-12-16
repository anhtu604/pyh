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
  supply: {left: 40, top: 180, width: 135, height: 200},
  workshop: {left: 185, top: 105, width: 325, height: 345},
  teardown: {left: 225, top: 205, width: 250, height: 215},
};

export const LABELS: DiagramLabels = {
  supply: {text: 'Ít vật liệu vào', region: 'supply', x: 26, y: 42, width: 244, height: 46, anchor: [110, 275] as const, target: 'supply', targetBox: {left: 42, top: 224, width: 136, height: 112}},
  workshop: {text: 'Xưởng cơ thể', region: 'workshop', x: 294, y: 42, width: 232, height: 46, anchor: [345, 132] as const, target: 'workshop', targetBox: {left: 196, top: 114, width: 316, height: 332}},
  teardown: {text: 'Tăng tháo dỡ', region: 'teardown', x: 288, y: 468, width: 234, height: 46, anchor: [365, 345] as const, target: 'teardown', targetBox: {left: 244, top: 214, width: 214, height: 176}},
};

export const CUE_ACTIONS = ['withdraw', 'inflammation', 'waste', 'recycle'] as const;

/**
 * Repair-workshop metaphor for cancer cachexia (S14):
 * reduced incoming building materials + increased internal breakdown.
 * Intentionally contains NO tumor-uptake or muscle->blood->tumor arrow.
 */
export const workshopGeometry = (
  state: OrganProps['state'],
  severity: number,
  _frame: number,
  _fps: number,
  cues?: Record<string, number>,
) => {
  const level = state === 'normal' ? 0 : Math.max(0, Math.min(1, severity));
  const active = (key: string) => (cues ? Math.max(0, Math.min(1, cues[key] ?? 0)) : 1);
  const supplyDrop = level * active('withdraw');
  const teardown = level * Math.max(active('inflammation'), active('waste'));
  const structureRemaining = Math.max(0.32, 1 - teardown * 0.55);
  // FX2 (bác sĩ 2026-12-12, 1a): vào xong đứng yên, không lặp.
  const phase = 0.5;
  return {supplyDrop, teardown, structureRemaining, phase};
};

export const CachexiaWorkshopBalance: React.FC<OrganProps> = ({
  state,
  severity,
  cueProgress,
  visibleLabels = [],
}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const g = workshopGeometry(state, severity, frame, fps, cueProgress);
  const intakeCount = g.supplyDrop > 0.35 ? 1 : 3;

  return (
    <svg
      viewBox="0 0 560 560"
      width="100%"
      height="100%"
      role="img"
      aria-label="Ẩn dụ xưởng sửa chữa vừa ít vật liệu vào vừa tăng tháo dỡ bên trong"
      data-state={state}
      data-view="workshop_balance"
    >
      {/* Left intake chute: narrowed material inflow */}
      <g data-layer="reduced-material-supply" data-label-target="supply">
        <rect
          x="42"
          y="224"
          width="136"
          height="112"
          rx="18"
          fill={hexToRgba(ENTITY_COLORS.tissue_normal.hex, 0.14)}
          stroke={brand.navy}
          strokeWidth="2.5"
        />
        <line
          x1="54"
          y1="258"
          x2="170"
          y2="258"
          stroke={brand.navy}
          strokeWidth="3"
          strokeDasharray={g.supplyDrop > 0.3 ? '6 6' : undefined}
        />
        <line
          x1="54"
          y1="302"
          x2="170"
          y2="302"
          stroke={brand.navy}
          strokeWidth="3"
          strokeDasharray={g.supplyDrop > 0.3 ? '6 6' : undefined}
        />
        {Array.from({length: intakeCount}, (_, i) => (
          <rect
            key={i}
            x={64 + ((g.phase + i / 3) % 1) * 76}
            y="269"
            width="24"
            height="22"
            rx="5"
            fill={brand.teal}
            stroke={brand.navy}
            strokeWidth="2"
          />
        ))}
        <ProcessArrow d="M150 280 H190 L179 270 M190 280 L179 290" visible={g.supplyDrop < 0.85} />
      </g>

      {/* Main workshop building: internal breakdown vs repair */}
      <g data-layer="repair-workshop-shell" data-label-target="workshop">
        <path
          d="M196 176 L354 114 L512 176 V446 H196 Z"
          fill={brand.off_white}
          stroke={brand.navy}
          strokeWidth="3.5"
          strokeLinejoin="round"
        />
        <rect
          x="218"
          y="194"
          width="272"
          height="230"
          rx="18"
          fill={hexToRgba(brand.navy, 0.05)}
          stroke={hexToRgba(brand.navy, 0.24)}
          strokeWidth="2"
        />
      </g>

      {/* Internal structural beams being dismantled */}
      <g data-layer="internal-teardown" data-label-target="teardown">
        {Array.from({length: 5}, (_, i) => {
          const beamH = Math.round(166 * g.structureRemaining);
          const beamY = 224 + (166 - beamH);
          const brokenTop = i >= 3 && g.teardown > 0.25;
          return (
            <g key={i}>
              <rect
                x={244 + i * 46}
                y="224"
                width="30"
                height="166"
                rx="8"
                fill="none"
                stroke={hexToRgba(brand.navy, 0.28)}
                strokeWidth="2"
                strokeDasharray="5 4"
              />
              <rect
                x={244 + i * 46}
                y={beamY}
                width="30"
                height={beamH}
                rx="8"
                fill={brokenTop ? brand.yellow : brand.teal}
                stroke={brand.navy}
                strokeWidth="2"
                opacity={brokenTop ? 0.85 : 0.88}
              />
            </g>
          );
        })}

        {/* Internal disassembly arrows pointing downward inside workshop only */}
        <g opacity={0.35 + g.teardown * 0.65}>
          <ProcessArrow d="M292 228 V344 L280 330 M292 344 L304 330" />
          <ProcessArrow d="M412 214 V366 L400 352 M412 366 L424 352" />
          <circle
            cx="412"
            cy={226 + g.phase * 124}
            r="7"
            fill={brand.yellow}
            stroke={brand.navy}
            strokeWidth="2"
          />
        </g>
      </g>

      <DiagramAnnotations labels={LABELS} visibleLabels={visibleLabels} fontSize={25} />
    </svg>
  );
};
