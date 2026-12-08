import React from 'react';
import {AbsoluteFill, useCurrentFrame} from 'remotion';
import {FONT_FAMILY} from '../../fonts';
import type {Box} from '../../layout';
import type {ResolvedR5Shot, Scene} from '../../types';
import {
  isPortraitLayout,
  R5_PALETTE,
  r5Clamp01,
  r5EaseInOut,
  r5EaseOut,
  r5Lerp,
  r5PortraitContentBottom,
  resolveR5Layout,
  type R5LayoutInput,
  type R5RevisionAsset,
} from './ScaleChain';

export type ReferenceDistributionMode =
  | 'forest_plot'
  | 'venn_overlap'
  | 'key_point_card'
  | 'distribution';

export type ForestPlotSpec = {
  pointText: string;
  pointValue: number;
  lowText: string;
  lowValue: number;
  highText: string;
  highValue: number;
  balanceValue: number;
  balanceLabel: string;
  metricLabel: string;
  ciLabel: string;
  highlightFocus: 'interval' | 'balance' | 'inconclusive';
};

export type VennOverlapSpec = {
  leftLabel: string;
  rightLabel: string;
  overlapLabel: string;
  activeRegion: 'overlap' | 'both' | 'left' | 'right';
};

const normalizeSpace = (text: string | null | undefined): string =>
  (text ?? '').replace(/\s+/g, ' ').trim();

const parseViDecimal = (raw: string): number => Number(raw.replace(',', '.'));

const splitNarrationSentences = (narration: string | null | undefined): string[] =>
  normalizeSpace(narration)
    .split(/(?<=[.!?])\s+/)
    .map((s) => s.trim())
    .filter(Boolean);

export const extractShotAlignedSentence = (scene: Scene, shot: ResolvedR5Shot): string | null => {
  const sentences = splitNarrationSentences(scene.narration);
  if (sentences.length === 0) return null;
  const words = scene.words ?? [];
  if (words.length === 0) {
    return sentences[0];
  }
  const overlapping = words.filter(
    (w) => w.end_frame > shot.start_frame && w.start_frame < shot.end_frame,
  );
  if (overlapping.length === 0) {
    return sentences[0];
  }
  const midWord = overlapping[Math.floor(overlapping.length / 2)].text
    .toLocaleLowerCase('vi-VN')
    .replace(/[^\p{L}\p{N}]/gu, '');
  const shotPhrase = overlapping
    .map((w) => w.text)
    .join(' ')
    .toLocaleLowerCase('vi-VN');

  let bestSentence = sentences[0];
  let bestScore = -1;
  for (const s of sentences) {
    const sLower = s.toLocaleLowerCase('vi-VN');
    let score = 0;
    for (const w of overlapping) {
      const token = w.text.toLocaleLowerCase('vi-VN').replace(/[^\p{L}\p{N}]/gu, '');
      if (token.length >= 2 && sLower.includes(token)) {
        score += 1;
      }
    }
    if (midWord && sLower.includes(midWord)) {
      score += 2;
    }
    if (sLower.includes(shotPhrase.slice(0, Math.min(18, shotPhrase.length)))) {
      score += 3;
    }
    if (score > bestScore) {
      bestScore = score;
      bestSentence = s;
    }
  }
  return bestSentence;
};

/**
 * Classifies a ReferenceDistribution shot from doctor-approved scene/shot text
 * so non-distribution data never gets forced onto a bell curve.
 */
export const selectReferenceDistributionMode = (
  scene: Scene,
  shot: ResolvedR5Shot,
): ReferenceDistributionMode => {
  const onScreen = normalizeSpace(scene.on_screen_text);
  const windowText = shot.text_windows.map((w) => normalizeSpace(w.text)).join(' ');
  const combined = `${onScreen} ${windowText}`.trim();
  const fullText = `${combined} ${normalizeSpace(scene.narration)}`.trim();

  // 1. Forest plot when approved text reports Relative Risk + 95% CI (e.g. RR 1,038 (KTC 95%: 0,844–1,278)).
  if (
    /\bRR\s*\d+(?:[,.]\d+)?/i.test(combined) &&
    /(?:KTC|CI)\s*95%[^0-9]*\d+(?:[,.]\d+)?\s*[–-]\s*\d+(?:[,.]\d+)?/i.test(combined)
  ) {
    return 'forest_plot';
  }

  // 2. Venn overlap when approved text explains overlapping primary studies across reviews.
  if (/trùng\s+nghiên\s+cứu|không\s+cộng\s+dồn|dùng\s+chung.*nghiên\s+cứu/i.test(fullText)) {
    return 'venn_overlap';
  }

  // 3. Explicit continuous reference-range / distribution labels stay on distribution curve.
  if (
    /(khoảng\s+tham\s+chiếu|phân\s+bố\s+quần\s+thể|phân\s+bố\s+mẫu)/i.test(combined) &&
    !/\d{1,2}\/\d{4}|\b\d+\s*(?:nghiên\s*cứu|người|RCT|tuần|chu\s*kỳ)\b/i.test(combined)
  ) {
    return 'distribution';
  }

  // 4. Dates, counts, study arms, grades, protein thresholds, or qualitative points -> KeyPointCard.
  if (
    /\d{1,2}\/\d{4}|\bngày\s+\d/i.test(combined) ||
    /\b\d+(?:[,.]\d+)?\s*(?:nghiên\s*cứu|người|nhóm|tổng\s*quan|bên|thứ|phía|RCT|tuần|chu\s*kỳ|gam|g\b|kg)\b/i.test(
      combined,
    ) ||
    /\bđộ\s*\d/i.test(combined) ||
    onScreen.length > 0
  ) {
    return 'key_point_card';
  }

  return 'distribution';
};

export const parseForestPlotSpec = (
  scene: Scene,
  shot: ResolvedR5Shot,
): ForestPlotSpec | null => {
  const source = `${normalizeSpace(scene.on_screen_text)} ${shot.text_windows.map((w) => w.text).join(' ')}`;
  const match = source.match(
    /\bRR\s*(\d+(?:[,.]\d+)?)\s*\(?\s*(?:KTC|CI)\s*95%\s*:?\s*(\d+(?:[,.]\d+)?)\s*[–-]\s*(\d+(?:[,.]\d+)?)/i,
  );
  if (!match) return null;
  const [, pointText, lowText, highText] = match;
  const pointValue = parseViDecimal(pointText);
  const lowValue = parseViDecimal(lowText);
  const highValue = parseViDecimal(highText);
  if (
    !Number.isFinite(pointValue) ||
    !Number.isFinite(lowValue) ||
    !Number.isFinite(highValue) ||
    highValue <= lowValue
  ) {
    return null;
  }

  const winCombined = shot.text_windows.map((w) => w.text.toLocaleLowerCase('vi-VN')).join(' ');
  const highlightFocus: ForestPlotSpec['highlightFocus'] = winCombined.includes('cân bằng')
    ? 'balance'
    : winCombined.includes('phân định')
      ? 'inconclusive'
      : 'interval';

  return {
    pointText,
    pointValue,
    lowText,
    lowValue,
    highText,
    highValue,
    balanceValue: 1,
    balanceLabel: '1,0',
    metricLabel: `RR ${pointText}`,
    ciLabel: `KTC 95%: ${lowText}–${highText}`,
    highlightFocus,
  };
};

export const parseVennOverlapSpec = (
  scene: Scene,
  shot: ResolvedR5Shot,
): VennOverlapSpec => {
  const narration = normalizeSpace(scene.narration);
  const onScreen = normalizeSpace(scene.on_screen_text);
  const winCombined = shot.text_windows.map((w) => w.text.toLocaleLowerCase('vi-VN')).join(' ');

  let leftLabel = 'Tổng quan 1';
  let rightLabel = 'Tổng quan 2';
  const sideMatch = narration.match(
    /Một\s+bên\s+là\s+([^,.]+),\s*bên\s+kia\s+là\s+([^.]+)/i,
  );
  if (sideMatch) {
    leftLabel = sideMatch[1].trim().replace(/^./, (c) => c.toLocaleUpperCase('vi-VN'));
    rightLabel = sideMatch[2].trim().replace(/^./, (c) => c.toLocaleUpperCase('vi-VN'));
  }

  const overlapLabel = /không\s+cộng\s+dồn/i.test(onScreen)
    ? 'Trùng nghiên cứu · Không cộng dồn'
    : 'Trùng nghiên cứu';

  const activeRegion: VennOverlapSpec['activeRegion'] = winCombined.includes('cân nặng')
    ? 'left'
    : winCombined.includes('khối u')
      ? 'right'
      : winCombined.includes('2 thứ')
        ? 'both'
        : 'overlap';

  return {leftLabel, rightLabel, overlapLabel, activeRegion};
};

export type DistributionPoint = {
  /** Normalized x in [0, 1]. */
  x: number;
  /** Normalized y height in [0, 1]. */
  y: number;
};

export type DistributionBand = {
  id: string;
  label: string;
  startX: number;
  endX: number;
  tone: 'teal' | 'yellow' | 'navy';
  claimIds: readonly string[];
};

export type DistributionMarker = {
  id: string;
  label: string;
  x: number;
  tone?: 'navy' | 'teal' | 'alert';
  claimIds: readonly string[];
};

export type DistributionCohort = {
  total: number;
  outsideCount: number;
  caption?: string;
  claimIds: readonly string[];
};

export type ReferenceDistributionProps = {
  shot: ResolvedR5Shot;
  layout: R5LayoutInput;
  assets?: readonly R5RevisionAsset[];
  title: string;
  /** Explicit illustrative badge (always contains "minh họa"). */
  illustrationLabel?: string;
  /** Optional non-Gaussian scope note. */
  scopeNote?: string;
  points: readonly DistributionPoint[];
  bands: readonly DistributionBand[];
  markers?: readonly DistributionMarker[];
  cohort?: DistributionCohort | null;
  mode?: ReferenceDistributionMode;
  forestSpec?: ForestPlotSpec | null;
  vennSpec?: VennOverlapSpec | null;
  shotLabels?: readonly string[];
  shotNote?: string | null;
  frame?: number;
};

export type DistributionGeometry = {
  badgeBox: Box;
  plotBox: Box;
  cohortBox: Box | null;
  noteBox: Box;
};

const BAND_COLORS: Record<DistributionBand['tone'], string> = {
  teal: R5_PALETTE.teal,
  yellow: R5_PALETTE.yellow,
  navy: R5_PALETTE.navy,
};

const MARKER_COLORS: Record<NonNullable<DistributionMarker['tone']>, string> = {
  navy: R5_PALETTE.navy,
  teal: R5_PALETTE.tealDark,
  alert: R5_PALETTE.alert,
};

const sampleCurveY = (sorted: readonly DistributionPoint[], x: number): number => {
  if (sorted.length === 0) return 0;
  if (x <= sorted[0].x) return sorted[0].y;
  const last = sorted[sorted.length - 1];
  if (x >= last.x) return last.y;
  for (let i = 0; i < sorted.length - 1; i++) {
    const a = sorted[i];
    const b = sorted[i + 1];
    if (x >= a.x && x <= b.x) {
      const span = b.x - a.x;
      const t = span > 0 ? (x - a.x) / span : 0;
      return r5Lerp(a.y, b.y, t);
    }
  }
  return last.y;
};

export const computeDistributionGeometry = (
  layoutInput: R5LayoutInput,
  hasCohort: boolean,
): DistributionGeometry => {
  const layout = resolveR5Layout(layoutInput);
  const portrait = isPortraitLayout(layout);

  if (portrait) {
    const maxBottom = r5PortraitContentBottom(layout);
    const badgeBox: Box = {left: 48, top: 88, width: layout.frame.width - 96, height: 84};
    const plotBox: Box = {left: 48, top: 192, width: layout.frame.width - 96, height: 616};
    const cohortBox: Box | null = hasCohort
      ? {left: 48, top: 828, width: layout.frame.width - 96, height: 280}
      : null;
    const noteTop = Math.min(hasCohort ? 1128 : 836, maxBottom - 84);
    const noteBox: Box = {left: 48, top: noteTop, width: layout.frame.width - 96, height: 76};
    return {badgeBox, plotBox, cohortBox, noteBox};
  }

  const badgeBox: Box = {left: 72, top: 36, width: 1776, height: 92};
  const plotBox: Box = {left: 96, top: 148, width: 1728, height: hasCohort ? 520 : 696};
  const cohortBox: Box | null = hasCohort
    ? {left: 96, top: 690, width: 1728, height: 224}
    : null;
  const noteBox: Box = {left: 96, top: 938, width: 1728, height: 92};
  return {badgeBox, plotBox, cohortBox, noteBox};
};

/**
 * Data-driven illustrative reference distribution curve.
 * Receives curve points, shaded bands, markers, and cohort counts via props;
 * explicitly labeled "Minh họa" and never assumes all lab values are Gaussian.
 */
export const ReferenceDistribution: React.FC<ReferenceDistributionProps> = ({
  shot,
  layout: layoutInput,
  title,
  illustrationLabel = 'Minh họa',
  scopeNote = 'Biểu đồ minh họa phân bố — không mặc định mọi chỉ số đều phân phối chuẩn.',
  points,
  bands,
  markers = [],
  cohort = null,
  mode = 'distribution',
  forestSpec = null,
  vennSpec = null,
  shotLabels = [],
  shotNote = null,
  frame,
}) => {
  const currentFrame = useCurrentFrame();
  const effectiveFrame = frame ?? currentFrame;
  const layout = resolveR5Layout(layoutInput);
  const portrait = isPortraitLayout(layout);

  if (mode === 'distribution' && points.length < 2) {
    throw new Error(`ReferenceDistribution (${shot.id}) requires at least 2 curve points`);
  }

  const normalizedBadge = illustrationLabel.toLowerCase().includes('minh họa')
    ? illustrationLabel
    : `${illustrationLabel} (minh họa)`;

  const geom = computeDistributionGeometry(layout, Boolean(cohort && cohort.total > 0));
  const localFrame = Math.max(0, effectiveFrame - shot.start_frame);
  const enterOpacity = Number((0.92 + 0.08 * r5EaseOut(localFrame / 10)).toFixed(3));
  const drawProgress = r5EaseInOut(localFrame / 28);

  if (mode === 'forest_plot' && forestSpec) {
    const plotW = geom.plotBox.width;
    const plotH = geom.plotBox.height;
    const axisMin = Math.min(0.65, Number((forestSpec.lowValue - 0.14).toFixed(2)));
    const axisMax = Math.max(1.45, Number((forestSpec.highValue + 0.14).toFixed(2)));
    const padLeft = portrait ? 64 : 112;
    const padRight = portrait ? 64 : 112;
    const toPlotX = (val: number): number => {
      const t = r5Clamp01((val - axisMin) / Math.max(0.01, axisMax - axisMin));
      return padLeft + t * (plotW - padLeft - padRight);
    };
    const balanceX = toPlotX(forestSpec.balanceValue);
    const lowX = toPlotX(forestSpec.lowValue);
    const highX = toPlotX(forestSpec.highValue);
    const pointX = toPlotX(forestSpec.pointValue);
    const barY = Math.round(plotH * 0.48);
    const animLowX = r5Lerp(pointX, lowX, drawProgress);
    const animHighX = r5Lerp(pointX, highX, drawProgress);
    const labelFont = portrait ? 30 : 36;
    const statFont = portrait ? 32 : 44;

    return (
      <AbsoluteFill
        data-r5-component="ReferenceDistribution"
        data-distribution-mode="forest_plot"
        data-shot-id={shot.id}
        data-layout={portrait ? '9:16' : '16:9'}
        style={{
          backgroundColor: R5_PALETTE.bg,
          fontFamily: FONT_FAMILY,
          overflow: 'hidden',
          opacity: enterOpacity,
        }}
      >
        <div
          style={{
            position: 'absolute',
            left: geom.badgeBox.left,
            top: geom.badgeBox.top,
            width: geom.badgeBox.width,
            minHeight: geom.badgeBox.height,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: portrait ? 'wrap' : 'nowrap',
            gap: 12,
          }}
        >
          <div style={{fontSize: portrait ? 34 : 44, fontWeight: 800, color: R5_PALETTE.navy, lineHeight: 1.18}}>
            {title}
          </div>
          {shotLabels.length > 0 ? (
            <div
              data-forest-shot-pills="true"
              style={{display: 'flex', gap: 10, flexWrap: 'wrap', justifyContent: 'flex-end'}}
            >
              {shotLabels.map((lbl, idx) => (
                <span
                  key={idx}
                  style={{
                    padding: '8px 20px',
                    borderRadius: 999,
                    backgroundColor: idx === shotLabels.length - 1 ? R5_PALETTE.tealDark : R5_PALETTE.navy,
                    color: '#FFFFFF',
                    fontSize: portrait ? 30 : 36,
                    fontWeight: 800,
                    whiteSpace: 'nowrap',
                  }}
                >
                  {lbl}
                </span>
              ))}
            </div>
          ) : null}
        </div>

        <div
          data-distribution-plot="true"
          data-forest-plot="true"
          style={{
            position: 'absolute',
            left: geom.plotBox.left,
            top: geom.plotBox.top,
            width: plotW,
            height: plotH,
            backgroundColor: R5_PALETTE.surface,
            border: `3.5px solid ${R5_PALETTE.border}`,
            borderRadius: 24,
            boxShadow: '0 10px 24px rgba(18, 48, 74, 0.08)',
          }}
        >
          <svg viewBox={`0 0 ${plotW} ${plotH}`} width={plotW} height={plotH}>
            {/* Highlighted balance line (1,0) */}
            <line
              data-forest-balance-line="true"
              x1={balanceX}
              y1={108}
              x2={balanceX}
              y2={plotH - 110}
              stroke={forestSpec.highlightFocus === 'balance' ? R5_PALETTE.alert : R5_PALETTE.navy}
              strokeWidth={forestSpec.highlightFocus === 'balance' ? 6 : 4}
              strokeDasharray="12 8"
            />
            <text
              x={balanceX}
              y={84}
              textAnchor="middle"
              fontSize={labelFont}
              fontWeight={800}
              fill={forestSpec.highlightFocus === 'balance' ? R5_PALETTE.alert : R5_PALETTE.navy}
            >
              Vạch cân bằng ({forestSpec.balanceLabel})
            </text>

            {/* Horizontal axis baseline */}
            <line
              x1={padLeft}
              y1={plotH - 110}
              x2={plotW - padRight}
              y2={plotH - 110}
              stroke={R5_PALETTE.navy}
              strokeWidth={4}
              strokeLinecap="round"
            />

            {/* 95% CI horizontal whisker */}
            <line
              data-forest-ci-bar="true"
              x1={animLowX}
              y1={barY}
              x2={animHighX}
              y2={barY}
              stroke={R5_PALETTE.tealDark}
              strokeWidth={12}
              strokeLinecap="round"
            />
            <line x1={animLowX} y1={barY - 26} x2={animLowX} y2={barY + 26} stroke={R5_PALETTE.tealDark} strokeWidth={7} strokeLinecap="round" />
            <line x1={animHighX} y1={barY - 26} x2={animHighX} y2={barY + 26} stroke={R5_PALETTE.tealDark} strokeWidth={7} strokeLinecap="round" />

            {/* Point estimate diamond/circle */}
            <circle
              data-forest-point="true"
              cx={pointX}
              cy={barY}
              r={20}
              fill={R5_PALETTE.yellow}
              stroke={R5_PALETTE.navy}
              strokeWidth={5}
            />

            {/* Exact approved value labels */}
            <text x={pointX} y={barY - 46} textAnchor="middle" fontSize={statFont} fontWeight={800} fill={R5_PALETTE.navy}>
              {forestSpec.metricLabel}
            </text>
            <text x={lowX} y={barY + 72} textAnchor="middle" fontSize={labelFont} fontWeight={800} fill={R5_PALETTE.tealDark}>
              {forestSpec.lowText}
            </text>
            <text x={highX} y={barY + 72} textAnchor="middle" fontSize={labelFont} fontWeight={800} fill={R5_PALETTE.tealDark}>
              {forestSpec.highText}
            </text>
            <text x={balanceX} y={plotH - 54} textAnchor="middle" fontSize={labelFont} fontWeight={800} fill={R5_PALETTE.navy}>
              {forestSpec.ciLabel}
            </text>
          </svg>
        </div>

        <div
          data-distribution-note="true"
          style={{
            position: 'absolute',
            left: geom.noteBox.left,
            top: geom.noteBox.top,
            width: geom.noteBox.width,
            minHeight: geom.noteBox.height,
            display: 'flex',
            alignItems: 'center',
            fontSize: portrait ? 30 : 38,
            fontWeight: 700,
            color: R5_PALETTE.navy,
            lineHeight: 1.28,
          }}
        >
          {shotNote ?? title}
        </div>
      </AbsoluteFill>
    );
  }

  if (mode === 'venn_overlap' && vennSpec) {
    const plotW = geom.plotBox.width;
    const plotH = geom.plotBox.height;
    const cy = Math.round(plotH * 0.46);
    const r = portrait ? 205 : 242;
    const offset = portrait ? 132 : 178;
    const cx1 = Math.round(plotW / 2 - offset);
    const cx2 = Math.round(plotW / 2 + offset);
    const labelFont = portrait ? 30 : 38;
    const splitTwoLines = (text: string): [string, string | null] => {
      const words = text.trim().split(/\s+/);
      if (words.length <= 2 || text.length <= 14) return [text, null];
      const mid = Math.ceil(words.length / 2);
      return [words.slice(0, mid).join(' '), words.slice(mid).join(' ')];
    };
    const [leftLine1, leftLine2] = splitTwoLines(vennSpec.leftLabel);
    const [rightLine1, rightLine2] = splitTwoLines(vennSpec.rightLabel);
    const leftTextX = cx1 - Math.round(r * (portrait ? 0.22 : 0.28));
    const rightTextX = cx2 + Math.round(r * (portrait ? 0.22 : 0.28));
    const leftActive = vennSpec.activeRegion === 'left' || vennSpec.activeRegion === 'both';
    const rightActive = vennSpec.activeRegion === 'right' || vennSpec.activeRegion === 'both';
    const overlapActive = vennSpec.activeRegion === 'overlap';

    return (
      <AbsoluteFill
        data-r5-component="ReferenceDistribution"
        data-distribution-mode="venn_overlap"
        data-shot-id={shot.id}
        data-layout={portrait ? '9:16' : '16:9'}
        style={{
          backgroundColor: R5_PALETTE.bg,
          fontFamily: FONT_FAMILY,
          overflow: 'hidden',
          opacity: enterOpacity,
        }}
      >
        <div
          style={{
            position: 'absolute',
            left: geom.badgeBox.left,
            top: geom.badgeBox.top,
            width: geom.badgeBox.width,
            minHeight: geom.badgeBox.height,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: portrait ? 'wrap' : 'nowrap',
            gap: 12,
          }}
        >
          <div style={{fontSize: portrait ? 34 : 44, fontWeight: 800, color: R5_PALETTE.navy, lineHeight: 1.18}}>
            {title}
          </div>
          {shotLabels.length > 0 ? (
            <div style={{display: 'flex', gap: 10, flexWrap: 'wrap', justifyContent: 'flex-end'}}>
              {shotLabels.map((lbl, idx) => (
                <span
                  key={idx}
                  style={{
                    padding: '8px 20px',
                    borderRadius: 999,
                    backgroundColor: R5_PALETTE.tealDark,
                    color: '#FFFFFF',
                    fontSize: portrait ? 30 : 36,
                    fontWeight: 800,
                    whiteSpace: 'nowrap',
                  }}
                >
                  {lbl}
                </span>
              ))}
            </div>
          ) : null}
        </div>

        <div
          data-distribution-plot="true"
          data-venn-overlap="true"
          style={{
            position: 'absolute',
            left: geom.plotBox.left,
            top: geom.plotBox.top,
            width: plotW,
            height: plotH,
            backgroundColor: R5_PALETTE.surface,
            border: `3.5px solid ${R5_PALETTE.border}`,
            borderRadius: 24,
            boxShadow: '0 10px 24px rgba(18, 48, 74, 0.08)',
          }}
        >
          <svg viewBox={`0 0 ${plotW} ${plotH}`} width={plotW} height={plotH}>
            <circle
              data-venn-circle="left"
              cx={cx1}
              cy={cy}
              r={r}
              fill={R5_PALETTE.teal}
              fillOpacity={leftActive ? 0.34 : 0.2}
              stroke={leftActive ? R5_PALETTE.tealDark : R5_PALETTE.navy}
              strokeWidth={leftActive ? 6 : 4}
            />
            <circle
              data-venn-circle="right"
              cx={cx2}
              cy={cy}
              r={r}
              fill={R5_PALETTE.yellow}
              fillOpacity={rightActive ? 0.42 : 0.25}
              stroke={rightActive ? R5_PALETTE.alert : R5_PALETTE.navy}
              strokeWidth={rightActive ? 6 : 4}
            />
            {overlapActive ? (
              <ellipse
                data-venn-intersection="true"
                cx={plotW / 2}
                cy={cy}
                rx={Math.max(46, r - offset)}
                ry={Math.round(r * 0.68)}
                fill="none"
                stroke={R5_PALETTE.navy}
                strokeWidth={5}
                strokeDasharray="10 8"
              />
            ) : null}
            <text
              x={leftTextX}
              y={leftLine2 ? cy - 26 : cy - 8}
              textAnchor="middle"
              fontSize={labelFont}
              fontWeight={800}
              fill={R5_PALETTE.navy}
            >
              <tspan x={leftTextX} dy="0">{leftLine1}</tspan>
              {leftLine2 ? <tspan x={leftTextX} dy={labelFont * 1.25}>{leftLine2}</tspan> : null}
            </text>
            <text
              x={rightTextX}
              y={rightLine2 ? cy - 26 : cy - 8}
              textAnchor="middle"
              fontSize={labelFont}
              fontWeight={800}
              fill={R5_PALETTE.navy}
            >
              <tspan x={rightTextX} dy="0">{rightLine1}</tspan>
              {rightLine2 ? <tspan x={rightTextX} dy={labelFont * 1.25}>{rightLine2}</tspan> : null}
            </text>
            <text
              x={plotW / 2}
              y={plotH - 42}
              textAnchor="middle"
              fontSize={portrait ? 30 : 36}
              fontWeight={800}
              fill={R5_PALETTE.tealDark}
            >
              {vennSpec.overlapLabel}
            </text>
          </svg>
        </div>

        <div
          data-distribution-note="true"
          style={{
            position: 'absolute',
            left: geom.noteBox.left,
            top: geom.noteBox.top,
            width: geom.noteBox.width,
            minHeight: geom.noteBox.height,
            display: 'flex',
            alignItems: 'center',
            fontSize: portrait ? 30 : 38,
            fontWeight: 700,
            color: R5_PALETTE.navy,
            lineHeight: 1.28,
          }}
        >
          {shotNote ?? title}
        </div>
      </AbsoluteFill>
    );
  }

  const sorted = [...points]
    .map((p) => ({x: r5Clamp01(p.x), y: r5Clamp01(p.y)}))
    .sort((a, b) => a.x - b.x);

  const padX = 56;
  const padTop = 108;
  const padBottom = 64;
  const innerW = geom.plotBox.width - padX * 2;
  const innerH = geom.plotBox.height - padTop - padBottom;
  const baseY = geom.plotBox.height - padBottom;

  const toSvgX = (nx: number): number => padX + r5Clamp01(nx) * innerW;
  const toSvgY = (ny: number): number => baseY - r5Clamp01(ny) * innerH;

  const strokePath = sorted
    .map((p, i) => `${i === 0 ? 'M' : 'L'} ${toSvgX(p.x).toFixed(1)} ${toSvgY(p.y).toFixed(1)}`)
    .join(' ');

  const buildBandPath = (startX: number, endX: number): string => {
    const lo = Math.min(r5Clamp01(startX), r5Clamp01(endX));
    const hi = Math.max(r5Clamp01(startX), r5Clamp01(endX));
    const interior = sorted.filter((p) => p.x > lo && p.x < hi);
    const bandPts: DistributionPoint[] = [
      {x: lo, y: sampleCurveY(sorted, lo)},
      ...interior,
      {x: hi, y: sampleCurveY(sorted, hi)},
    ];
    const parts = [`M ${toSvgX(lo).toFixed(1)} ${baseY.toFixed(1)}`];
    for (const pt of bandPts) {
      parts.push(`L ${toSvgX(pt.x).toFixed(1)} ${toSvgY(pt.y).toFixed(1)}`);
    }
    parts.push(`L ${toSvgX(hi).toFixed(1)} ${baseY.toFixed(1)} Z`);
    return parts.join(' ');
  };

  return (
    <AbsoluteFill
      data-r5-component="ReferenceDistribution"
      data-shot-id={shot.id}
      data-layout={portrait ? '9:16' : '16:9'}
      style={{
        backgroundColor: R5_PALETTE.bg,
        fontFamily: FONT_FAMILY,
        overflow: 'hidden',
        opacity: enterOpacity,
      }}
    >
      {/* Header + mandatory illustrative badge */}
      <div
        style={{
          position: 'absolute',
          left: geom.badgeBox.left,
          top: geom.badgeBox.top,
          width: geom.badgeBox.width,
          height: geom.badgeBox.height,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 16,
        }}
      >
        <div style={{fontSize: portrait ? 36 : 44, fontWeight: 800, color: R5_PALETTE.navy, lineHeight: 1.18}}>
          {title}
        </div>
        <div
          data-illustration-label="true"
          style={{
            padding: '10px 24px',
            borderRadius: 999,
            backgroundColor: R5_PALETTE.navy,
            color: R5_PALETTE.yellow,
            fontSize: portrait ? 28 : 34,
            fontWeight: 800,
            flexShrink: 0,
          }}
        >
          {normalizedBadge}
        </div>
      </div>

      {/* Curve plot area */}
      <div
        data-distribution-plot="true"
        style={{
          position: 'absolute',
          left: geom.plotBox.left,
          top: geom.plotBox.top,
          width: geom.plotBox.width,
          height: geom.plotBox.height,
          backgroundColor: R5_PALETTE.surface,
          border: `3.5px solid ${R5_PALETTE.border}`,
          borderRadius: 24,
          boxShadow: '0 10px 24px rgba(18, 48, 74, 0.08)',
        }}
      >
        <svg
          viewBox={`0 0 ${geom.plotBox.width} ${geom.plotBox.height}`}
          width={geom.plotBox.width}
          height={geom.plotBox.height}
        >
          {bands.map((band) => {
            const bandSpanPx = Math.max(120, Math.abs(toSvgX(band.endX) - toSvgX(band.startX)) - 24);
            const baseBandFont = portrait ? 34 : 44;
            const estWidth = Math.max(1, Array.from(band.label).length) * baseBandFont * 0.56;
            const bandFont = estWidth > bandSpanPx
              ? Math.max(portrait ? 28 : 34, Math.floor((baseBandFont * bandSpanPx) / estWidth))
              : baseBandFont;
            const midX = toSvgX((band.startX + band.endX) / 2);
            const midY = baseY - Math.max(44, sampleCurveY(sorted, (band.startX + band.endX) / 2) * innerH * 0.45);
            return (
              <g key={band.id} data-band-id={band.id} data-claim-ids={band.claimIds.join(',')}>
                <path
                  d={buildBandPath(band.startX, band.endX)}
                  fill={BAND_COLORS[band.tone]}
                  opacity={band.tone === 'yellow' ? 0.65 : 0.28}
                />
                <text
                  x={midX}
                  y={midY}
                  textAnchor="middle"
                  fontSize={bandFont}
                  fontWeight={800}
                  fill={R5_PALETTE.navy}
                >
                  {band.label}
                </text>
              </g>
            );
          })}

          <line
            x1={padX - 12}
            y1={baseY}
            x2={geom.plotBox.width - padX + 12}
            y2={baseY}
            stroke={R5_PALETTE.navy}
            strokeWidth={5}
            strokeLinecap="round"
          />

          <path
            data-distribution-curve="true"
            d={strokePath}
            fill="none"
            stroke={R5_PALETTE.navy}
            strokeWidth={7}
            strokeLinecap="round"
            strokeDasharray={3000}
            strokeDashoffset={((1 - drawProgress) * 3000).toFixed(1)}
          />

          {markers.map((marker, idx) => {
            const mx = toSvgX(marker.x);
            const color = MARKER_COLORS[marker.tone ?? 'navy'];
            const labelY = 46 + (idx % 2) * 52;
            return (
              <g key={marker.id} data-marker-id={marker.id} data-claim-ids={marker.claimIds.join(',')}>
                <line
                  x1={mx}
                  y1={labelY + 14}
                  x2={mx}
                  y2={baseY}
                  stroke={color}
                  strokeWidth={5}
                  strokeDasharray="10 8"
                />
                <text
                  x={mx}
                  y={labelY}
                  textAnchor="middle"
                  fontSize={portrait ? 28 : 34}
                  fontWeight={800}
                  fill={color}
                >
                  {marker.label}
                </text>
              </g>
            );
          })}
        </svg>
      </div>

      {/* Optional data-driven cohort icons */}
      {cohort && cohort.total > 0 && geom.cohortBox ? (
        <div
          data-distribution-cohort="true"
          data-claim-ids={cohort.claimIds.join(',')}
          style={{
            position: 'absolute',
            left: geom.cohortBox.left,
            top: geom.cohortBox.top,
            width: geom.cohortBox.width,
            height: geom.cohortBox.height,
            backgroundColor: R5_PALETTE.surface,
            border: `3px solid ${R5_PALETTE.navy}`,
            borderRadius: 20,
            padding: '16px 24px',
            display: 'flex',
            flexDirection: 'column',
            justifyContent: 'center',
            gap: 12,
            boxSizing: 'border-box',
          }}
        >
          <div style={{display: 'flex', flexWrap: 'wrap', gap: portrait ? 14 : 18, justifyContent: 'center'}}>
            {Array.from({length: cohort.total}, (_, index) => {
              const isOutside = index >= cohort.total - cohort.outsideCount;
              return (
                <span
                  key={index}
                  data-cohort-outside={String(isOutside)}
                  style={{
                    width: portrait ? 28 : 32,
                    height: portrait ? 28 : 32,
                    borderRadius: 999,
                    backgroundColor: isOutside ? R5_PALETTE.yellow : R5_PALETTE.teal,
                    border: `2.5px solid ${R5_PALETTE.navy}`,
                    display: 'inline-block',
                  }}
                />
              );
            })}
          </div>
          {cohort.caption ? (
            <div style={{textAlign: 'center', fontSize: portrait ? 28 : 34, fontWeight: 700, color: R5_PALETTE.navy}}>
              {cohort.caption}
            </div>
          ) : null}
        </div>
      ) : null}

      {/* Explicit scope note */}
      <div
        data-distribution-note="true"
        style={{
          position: 'absolute',
          left: geom.noteBox.left,
          top: geom.noteBox.top,
          width: geom.noteBox.width,
          minHeight: geom.noteBox.height,
          display: 'flex',
          alignItems: 'center',
          fontSize: portrait ? 26 : 34,
          fontWeight: 700,
          color: R5_PALETTE.muted,
          lineHeight: 1.25,
        }}
      >
        {scopeNote}
      </div>
    </AbsoluteFill>
  );
};
