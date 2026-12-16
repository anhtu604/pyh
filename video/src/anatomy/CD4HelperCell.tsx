import React from 'react';
import {useCurrentFrame, useVideoConfig} from 'remotion';
import type {OrganProps} from './ArterySection';
import {brand} from './palette';
import {DiagramAnnotations, ProcessArrow, type DiagramLabels} from './annotations';
import {fourTones, mixHex, smoothstep} from './shade';

export const CONTENT_BOX = {left: 28, top: 28, width: 504, height: 504};
export const CUE_ACTIONS = ['highlight_cd4', 'signal', 'target'] as const;
export const FOCUS_REGIONS = {
  overview: {left: 0, top: 0, width: 560, height: 560},
  cell: {left: 96, top: 96, width: 368, height: 368},
  cd4: {left: 260, top: 76, width: 220, height: 196},
  nucleus: {left: 164, top: 176, width: 212, height: 212},
};
export const LABELS: DiagramLabels = {
  cell: {text: 'Tế bào T hỗ trợ', region: 'cell', x: 24, y: 20, width: 204, height: 36, anchor: [216, 176], target: 'cell', targetBox: {left: 118, top: 138, width: 306, height: 304}},
  cd4: {text: 'Thụ thể CD4', region: 'cd4', x: 344, y: 20, width: 184, height: 36, anchor: [374, 152], target: 'cd4', targetBox: {left: 348, top: 132, width: 44, height: 48}},
  nucleus: {text: 'Nhân tế bào', region: 'nucleus', x: 24, y: 504, width: 176, height: 36, anchor: [248, 326], target: 'nucleus', targetBox: {left: 162, top: 200, width: 186, height: 188}},
};

const CELL_CX = 270;
const CELL_CY = 290;
const NUC_CX = 256;
const NUC_CY = 294;

// Pre-derived 4-tone flat shading palettes from approved brand tokens.
const nightTones = fourTones(brand.night);
const navyTones = fourTones(brand.navy);
const tealTones = fourTones(brand.teal);
const yellowTones = fourTones(brand.yellow);
const offWhiteTones = fourTones(brand.off_white);
const charcoalTones = fourTones(brand.charcoal);

const windowDeep = mixHex(brand.night, brand.navy, 0.45);
const windowShade = mixHex(brand.night, brand.teal, 0.14);
const windowMid = mixHex(brand.navy, brand.teal, 0.22);
const windowLight = mixHex(brand.navy, brand.teal, 0.36);
const windowArc = mixHex(brand.teal, brand.off_white, 0.25);

const cytoplasmRim = mixHex(brand.teal, brand.off_white, 0.45);
const matrixTone = mixHex(brand.navy, brand.teal, 0.38);
const golgiLight = mixHex(brand.teal, brand.off_white, 0.56);
const nucleolusCore = mixHex(brand.navy, brand.off_white, 0.32);

const fmt = (n: number): number => Number(n.toFixed(2));
const clamp01 = (v: number): number => Math.max(0, Math.min(1, v));

const closedSmoothPath = (pts: readonly (readonly [number, number])[]): string => {
  const n = pts.length;
  const segs: string[] = [`M${fmt(pts[0][0])} ${fmt(pts[0][1])}`];
  for (let i = 0; i < n; i++) {
    const p0 = pts[(i - 1 + n) % n];
    const p1 = pts[i];
    const p2 = pts[(i + 1) % n];
    const p3 = pts[(i + 2) % n];
    const c1x = p1[0] + (p2[0] - p0[0]) / 6;
    const c1y = p1[1] + (p2[1] - p0[1]) / 6;
    const c2x = p2[0] - (p3[0] - p1[0]) / 6;
    const c2y = p2[1] - (p3[1] - p1[1]) / 6;
    segs.push(`C${fmt(c1x)} ${fmt(c1y)} ${fmt(c2x)} ${fmt(c2y)} ${fmt(p2[0])} ${fmt(p2[1])}`);
  }
  segs.push('Z');
  return segs.join(' ');
};

const cellRadius = (theta: number): number =>
  150 + 5 * Math.cos(3 * theta - 0.5) + 3.5 * Math.sin(5 * theta + 0.9) + 2.5 * Math.cos(2 * theta + 0.4);

const cellPoint = (theta: number, scale = 1, dx = 0, dy = 0): readonly [number, number] => {
  const r = cellRadius(theta) * scale;
  const rx = (152 / 150) * r;
  const ry = (148 / 150) * r;
  return [CELL_CX + dx + rx * Math.cos(theta), CELL_CY + dy + ry * Math.sin(theta)] as const;
};

const buildCellPath = (scale = 1, dx = 0, dy = 0): string => {
  const count = 48;
  const pts = Array.from({length: count}, (_, i) => cellPoint((i * Math.PI * 2) / count, scale, dx, dy));
  return closedSmoothPath(pts);
};

const nucleusRadius = (theta: number): number => {
  const delta = Math.atan2(Math.sin(theta - 0.25), Math.cos(theta - 0.25));
  const notch = Math.exp(-Math.pow(delta / 0.55, 2));
  return 92 - 9 * notch + 2.2 * Math.cos(3 * theta + 0.7);
};

const nucleusPoint = (theta: number, scale = 1, dx = 0, dy = 0): readonly [number, number] => {
  const r = nucleusRadius(theta) * scale;
  return [NUC_CX + dx + r * Math.cos(theta), NUC_CY + dy + r * Math.sin(theta)] as const;
};

const buildNucleusPath = (scale = 1, dx = 0, dy = 0): string => {
  const count = 40;
  const pts = Array.from({length: count}, (_, i) => nucleusPoint((i * Math.PI * 2) / count, scale, dx, dy));
  return closedSmoothPath(pts);
};

// Static anatomical contour paths (viewBox 560x560).
const CELL_SHADOW_PATH = buildCellPath(1.01, 4, 6);
const CELL_DEEP_PATH = buildCellPath(1.0);
const CELL_SHADE_PATH = buildCellPath(0.965);
const CELL_MID_PATH = buildCellPath(0.925);
const CELL_LIT_PATH = buildCellPath(0.76, -12, -12);
const CELL_RIM_PATH = buildCellPath(0.985);

const NUC_SHADOW_PATH = buildNucleusPath(1.02, 2.5, 3.5);
const NUC_DEEP_PATH = buildNucleusPath(1.0);
const NUC_SHADE_PATH = buildNucleusPath(0.94);
const NUC_MID_PATH = buildNucleusPath(0.86, -2, -2);
const NUC_LIT_PATH = buildNucleusPath(0.66, -11, -11);

// 10 CD4 transmembrane receptors evenly spaced from the upper-right focal receptor at [374, 152].
const TARGET_CD4_THETA = Math.atan2(152 - CELL_CY, 374 - CELL_CX);
const CD4_RECEPTORS = Array.from({length: 10}, (_, i) => {
  const theta = TARGET_CD4_THETA + (i * Math.PI * 2) / 10;
  const anchor = cellPoint(theta, 0.995);
  const outwardAngle =
    i === 0 ? Math.atan2(152 - anchor[1], 374 - anchor[0]) : Math.atan2(anchor[1] - CELL_CY, anchor[0] - CELL_CX);
  const deg = (outwardAngle * 180) / Math.PI + 90;
  return {index: i, x: fmt(anchor[0]), y: fmt(anchor[1]), deg: fmt(deg), isFocal: i === 0};
});

const MITOCHONDRIA = [
  {x: 356, y: 232, deg: -28, sx: 1},
  {x: 366, y: 358, deg: 32, sx: 0.95},
  {x: 272, y: 174, deg: 8, sx: 0.9},
  {x: 194, y: 396, deg: -22, sx: 0.88},
] as const;

const SECRETORY_VESICLES = [
  {x: 342, y: 260, r: 5.5},
  {x: 362, y: 272, r: 4.8},
  {x: 376, y: 286, r: 4.2},
  {x: 338, y: 340, r: 5.2},
  {x: 318, y: 192, r: 4.6},
] as const;

const HETEROCHROMATIN = [
  {cx: 196, cy: 256, rx: 16, ry: 9, deg: -52},
  {cx: 248, cy: 218, rx: 18, ry: 8, deg: 6},
  {cx: 306, cy: 238, rx: 15, ry: 8, deg: 44},
  {cx: 204, cy: 346, rx: 17, ry: 9, deg: 42},
  {cx: 288, cy: 364, rx: 16, ry: 8, deg: -22},
] as const;

const NUCLEAR_PORES = Array.from({length: 12}, (_, i) => {
  const theta = (i * Math.PI * 2) / 12 + 0.14;
  const pt = nucleusPoint(theta, 0.985);
  return {x: fmt(pt[0]), y: fmt(pt[1])};
});

const VIRION_PATHS = [
  {startX: 472, startY: 88, dockX: 392, dockY: 128, r: 23, spinOffset: 0.15},
  {startX: 496, startY: 204, dockX: 462, dockY: 229, r: 20, spinOffset: 0.6},
  {startX: 330, startY: 86, dockX: 344, dockY: 114, r: 18, spinOffset: 1.05},
] as const;

/**
 * Helper T-lymphocyte (CD4+) cellular diagram with transmembrane CD4 receptors
 * and HIV-1 envelope gp120 docking in the diseased state.
 */
export const CD4HelperCell: React.FC<OrganProps> = ({state, severity, cueProgress, visibleLabels}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const safeFps = fps > 0 ? fps : 30;
  const tSec = frame / safeFps;

  const level = state === 'normal' ? 0 : clamp01(severity);
  const cue = (action: (typeof CUE_ACTIONS)[number]): number => clamp01(cueProgress?.[action] ?? 0);

  const cd4Highlight = cueProgress
    ? cue('highlight_cd4')
    : state === 'diseased' && level > 0
      ? 0.65 + 0.35 * level
      : 0;

  const signalStrength = cueProgress
    ? cue('signal')
    : (state === 'diseased' ? 0.55 + 0.45 * level : 0.35) * 0.86;

  const targetActive = state === 'diseased' && level > 0 && (cueProgress ? cue('target') > 0 : true);
  const targetApproach = targetActive
    ? cueProgress
      ? smoothstep(cue('target'))
      : (0.22 + 0.78 * smoothstep(Math.min(1, tSec / 2.2))) * (0.55 + 0.45 * level)
    : 0;

  // FX2 (bác sĩ 2026-12-12, 1a): vào xong thì đứng yên, không "thở"/lắc/xoay lặp liên tục.
  const cellTransform: string | undefined = undefined;

  return (
    <svg
      viewBox="0 0 560 560"
      width="100%"
      height="100%"
      role="img"
      aria-label="Tế bào T hỗ trợ và thụ thể CD4"
      data-state={state}
      data-severity={level}
    >
      {/* 1. Cellular microenvironment window (4+ flat dark-navy/teal tones + soft drop shadow + fluid arcs) */}
      <g data-layer="sample-window">
        <rect x="32" y="32" width="500" height="500" rx="32" fill={brand.night} opacity="0.22" />
        <rect x="28" y="28" width="504" height="504" rx="32" fill={windowDeep} />
        <rect x="34" y="34" width="492" height="492" rx="28" fill={windowShade} />
        <ellipse cx="280" cy="290" rx="226" ry="214" fill={windowMid} />
        <ellipse cx="236" cy="240" rx="164" ry="148" fill={windowLight} opacity="0.58" />
        <path
          d="M52 104 Q168 78 286 98 T506 86 M48 456 Q178 432 298 458 T508 446"
          fill="none"
          stroke={windowArc}
          strokeWidth="0.9"
          opacity="0.42"
        />
        <circle cx="88" cy="134" r="5" fill={nightTones[0]} opacity="0.35" />
        <circle cx="472" cy="398" r="6" fill={windowLight} opacity="0.45" />
        <circle cx="104" cy="422" r="4.5" fill={windowMid} opacity="0.65" />
        <circle cx="458" cy="138" r="4" fill={windowArc} opacity="0.35" />
      </g>

      {/* 2. Prominent helper T-lymphocyte silhouette (4 flat teal tones + specular rim + drop shadow) */}
      <g data-layer="helper-t-cell" data-label-target="cell" transform={cellTransform}>
        <path d={CELL_SHADOW_PATH} fill={brand.night} opacity="0.24" />
        <path d={CELL_DEEP_PATH} fill={tealTones[3]} />
        <path d={CELL_SHADE_PATH} fill={tealTones[2]} />
        <path d={CELL_MID_PATH} fill={tealTones[1]} />
        <path d={CELL_LIT_PATH} fill={tealTones[0]} opacity="0.48" />
        <path d={CELL_RIM_PATH} fill="none" stroke={cytoplasmRim} strokeWidth="0.9" opacity="0.85" />
      </g>

      {/* 3. Large rounded/slightly indented lymphocyte nucleus (4 flat navy tones + heterochromatin + pores + nucleolus) */}
      <g data-layer="cell-nucleus" data-label-target="nucleus">
        <path d={NUC_SHADOW_PATH} fill={brand.night} opacity="0.28" />
        <path d={NUC_DEEP_PATH} fill={navyTones[3]} />
        <path d={NUC_SHADE_PATH} fill={navyTones[2]} />
        <path d={NUC_MID_PATH} fill={navyTones[1]} />
        <path d={NUC_LIT_PATH} fill={navyTones[0]} opacity="0.52" />
        {HETEROCHROMATIN.map((patch, idx) => (
          <ellipse
            key={idx}
            cx={patch.cx}
            cy={patch.cy}
            rx={patch.rx}
            ry={patch.ry}
            transform={`rotate(${patch.deg} ${patch.cx} ${patch.cy})`}
            fill={navyTones[3]}
            opacity="0.72"
          />
        ))}
        <circle cx="238" cy="282" r="19" fill={navyTones[3]} />
        <circle cx="237" cy="281" r="14" fill={navyTones[0]} opacity="0.82" />
        <circle cx="235" cy="279" r="6.5" fill={nucleolusCore} />
        {NUCLEAR_PORES.map((pore, idx) => (
          <g key={idx}>
            <circle cx={pore.x} cy={pore.y} r="2.2" fill={navyTones[0]} />
            <circle cx={pore.x} cy={pore.y} r="1.0" fill={brand.night} />
          </g>
        ))}
      </g>

      {/* 4. Cytoplasmic organelles + calm immune coordination signal */}
      <g data-layer="cell-organelles">
        {/* Rough endoplasmic reticulum arcs with bound ribosomes */}
        <path d="M168 240 Q154 276 164 316" fill="none" stroke={golgiLight} strokeWidth="2.1" strokeLinecap="round" opacity="0.78" />
        <path d="M159 246 Q146 278 156 312" fill="none" stroke={tealTones[0]} strokeWidth="1.6" strokeLinecap="round" opacity="0.72" />
        <path d="M312 378 Q338 362 350 338" fill="none" stroke={golgiLight} strokeWidth="2.0" strokeLinecap="round" opacity="0.76" />
        <path d="M318 386 Q344 370 356 344" fill="none" stroke={tealTones[0]} strokeWidth="1.5" strokeLinecap="round" opacity="0.68" />
        {[
          [164, 248],
          [158, 270],
          [158, 294],
          [162, 312],
          [318, 375],
          [332, 366],
          [344, 353],
          [351, 340],
        ].map(([rx, ry], idx) => (
          <circle key={idx} cx={rx} cy={ry} r="1.35" fill={brand.off_white} opacity="0.85" />
        ))}

        {/* Golgi cisternae near nuclear indentation */}
        <path d="M342 280 Q356 296 346 318" fill="none" stroke={golgiLight} strokeWidth="3.2" strokeLinecap="round" />
        <path d="M350 278 Q366 298 354 322" fill="none" stroke={tealTones[0]} strokeWidth="2.8" strokeLinecap="round" />
        <path d="M358 282 Q374 300 362 320" fill="none" stroke={golgiLight} strokeWidth="2.4" strokeLinecap="round" />
        <path d="M366 287 Q380 302 370 317" fill="none" stroke={tealTones[3]} strokeWidth="2.0" strokeLinecap="round" />

        {/* Mitochondria with folded cristae */}
        {MITOCHONDRIA.map((m, idx) => (
          <g key={idx} transform={`translate(${m.x} ${m.y}) rotate(${m.deg}) scale(${m.sx})`}>
            <ellipse rx="17" ry="8.5" fill={tealTones[3]} stroke={tealTones[0]} strokeWidth="0.75" />
            <ellipse rx="14" ry="6.2" fill={matrixTone} />
            <path
              d="M-11 0 L-7 -3.8 L-3 3.8 L1 -3.8 L5 3.8 L9 -3.2 L12 0"
              fill="none"
              stroke={tealTones[0]}
              strokeWidth="1.15"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            <path d="M-10 -4.5 Q0 -6.2 10 -4.5" fill="none" stroke={cytoplasmRim} strokeWidth="0.7" opacity="0.65" />
          </g>
        ))}

        {/* Secretory vesicles */}
        {SECRETORY_VESICLES.map((v, idx) => (
          <g key={idx}>
            <circle cx={v.x} cy={v.y} r={v.r} fill={tealTones[3]} stroke={tealTones[0]} strokeWidth="0.65" />
            <circle cx={v.x - 1} cy={v.y - 1} r={v.r * 0.48} fill={brand.off_white} opacity="0.82" />
          </g>
        ))}

        {/* Calm immune coordination signal arcs and cytokine vesicles */}
        {signalStrength > 0 && (
          <g data-immune-signal="true" opacity={fmt(0.32 + 0.68 * signalStrength)}>
            {[0, 1, 2].map((arcIdx) => {
              const rArc = 32 + arcIdx * 18;
              const x1 = 412 + rArc * 0.78;
              const y1 = 294 - rArc * 0.42;
              const x2 = 412 + rArc * 0.64;
              const y2 = 294 + rArc * 0.72;
              return (
                <path
                  key={arcIdx}
                  d={`M${fmt(x1)} ${fmt(y1)} Q${fmt(422 + rArc)} 304 ${fmt(x2)} ${fmt(y2)}`}
                  fill="none"
                  stroke={arcIdx === 0 ? yellowTones[0] : yellowTones[1]}
                  strokeWidth={1.6 - arcIdx * 0.25}
                  strokeDasharray="4 3"
                  strokeLinecap="round"
                />
              );
            })}
            {[0, 1, 2, 3, 4].map((vIdx) => {
              const drift = vIdx * 0.2;
              const vx = 418 + drift * 64;
              const vy = 278 + vIdx * 18;
              return (
                <g key={vIdx} opacity={fmt(1 - 0.45 * drift)}>
                  <circle cx={fmt(vx)} cy={fmt(vy)} r="5.4" fill={yellowTones[2]} opacity="0.35" />
                  <circle cx={fmt(vx)} cy={fmt(vy)} r="3.2" fill={yellowTones[1]} stroke={yellowTones[0]} strokeWidth="0.6" />
                  <circle cx={fmt(vx - 0.9)} cy={fmt(vy - 0.9)} r="1.2" fill={brand.off_white} />
                </g>
              );
            })}
          </g>
        )}
      </g>

      {/* 5. 10 transmembrane CD4 receptors (4-domain Ig-like stalks + globular tip, 4 flat yellow tones) */}
      <g
        data-layer="cd4-receptors"
        data-cd4-highlight={cd4Highlight > 0 ? 'true' : undefined}
        transform={cellTransform}
      >
        {CD4_RECEPTORS.map((rec) => (
          <g
            key={rec.index}
            data-cd4-receptor="true"
            data-cd4-focal={rec.isFocal ? 'true' : undefined}
            data-label-target={rec.isFocal ? 'cd4' : undefined}
            transform={`translate(${rec.x} ${rec.y}) rotate(${rec.deg})`}
          >
            <ellipse cx="0" cy="4.5" rx="2.8" ry="4.5" fill={yellowTones[3]} />
            <rect x="-4.5" y="-3" width="9" height="6" rx="2" fill={yellowTones[3]} />
            <rect x="-1.8" y="-25" width="3.6" height="23" fill={yellowTones[2]} />
            <ellipse cx="0" cy="-6.5" rx="4.2" ry="3.2" fill={yellowTones[3]} />
            <ellipse cx="0" cy="-12.8" rx="4.4" ry="3.3" fill={yellowTones[2]} />
            <ellipse cx="0" cy="-19.2" rx="4.6" ry="3.4" fill={yellowTones[1]} />
            <ellipse cx="0" cy="-26" rx="6.2" ry="4.8" fill={yellowTones[1]} />
            <ellipse cx="-1.2" cy="-27.2" rx="3.7" ry="2.4" fill={yellowTones[0]} />
            {cd4Highlight > 0 && (
              <ellipse
                cx="0"
                cy="-18"
                rx={rec.isFocal ? 11.5 : 9.2}
                ry={rec.isFocal ? 16.5 : 14}
                fill="none"
                stroke={yellowTones[0]}
                strokeWidth={rec.isFocal ? 2.1 : 1.3}
                opacity={fmt(cd4Highlight * (rec.isFocal ? 0.92 : 0.65))}
              />
            )}
          </g>
        ))}
      </g>

      {/* 6. Viral approach and CD4 docking (empty/quiet in normal state) */}
      <g data-layer="viral-approach">
        {targetActive && (
          <>
            {VIRION_PATHS.map((v, idx) => {
              const cx = v.startX + (v.dockX - v.startX) * targetApproach;
              const cy = v.startY + (v.dockY - v.startY) * targetApproach;
              const spin = idx * 28 + v.spinOffset * 40;
              return (
                <g
                  key={idx}
                  data-hiv-virion="true"
                  transform={`translate(${fmt(cx)} ${fmt(cy)}) rotate(${fmt(spin)})`}
                >
                  <circle cx="2" cy="3" r={v.r} fill={brand.night} opacity="0.28" />
                  {Array.from({length: 8}, (_, sIdx) => {
                    const spikeDeg = sIdx * 45;
                    return (
                      <g key={sIdx} transform={`rotate(${spikeDeg})`}>
                        <rect x="-1.4" y={-(v.r + 5)} width="2.8" height="6" fill={charcoalTones[0]} />
                        <circle cx="0" cy={-(v.r + 6)} r="3.4" fill={yellowTones[1]} />
                      </g>
                    );
                  })}
                  <circle cx="0" cy="0" r={v.r} fill={charcoalTones[2]} stroke={charcoalTones[0]} strokeWidth="0.9" />
                  <circle cx="0" cy="0" r={fmt(v.r * 0.78)} fill={charcoalTones[1]} />
                  <circle cx={fmt(-v.r * 0.14)} cy={fmt(-v.r * 0.14)} r={fmt(v.r * 0.56)} fill={navyTones[0]} opacity="0.45" />
                  <polygon
                    points={`0,${fmt(-v.r * 0.52)} ${fmt(v.r * 0.34)},${fmt(v.r * 0.36)} ${fmt(-v.r * 0.34)},${fmt(v.r * 0.36)}`}
                    fill={offWhiteTones[2]}
                  />
                  <polygon
                    points={`0,${fmt(-v.r * 0.52)} 0,${fmt(v.r * 0.36)} ${fmt(-v.r * 0.34)},${fmt(v.r * 0.36)}`}
                    fill={offWhiteTones[1]}
                  />
                  <circle cx="-2.2" cy={fmt(v.r * 0.08)} r="2.1" fill={yellowTones[0]} />
                  <circle cx="2.4" cy={fmt(v.r * 0.14)} r="1.9" fill={navyTones[1]} />
                </g>
              );
            })}
            <ProcessArrow
              visible={targetActive}
              d="M446 92 L414 116 L427 115 M414 116 L419 104"
            />
          </>
        )}
      </g>

      <DiagramAnnotations labels={LABELS} visibleLabels={visibleLabels} />
    </svg>
  );
};
