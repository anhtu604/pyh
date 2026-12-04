import React from 'react';
import {AbsoluteFill, OffthreadVideo, staticFile, useCurrentFrame, useVideoConfig} from 'remotion';
import {brand} from '../anatomy/palette';
import {Captions, shouldRenderCaptions} from '../components/Captions';
import {FONT_FAMILY} from '../fonts';
import {SAFE_GAP, shortsCaptionSafeBox, useLayout, type FrameLayout} from '../layout';
import {hexToRgba} from '../style/pyhStyle';
import type {
  Anatomy3DLabel,
  Anatomy3DLegendItem,
  Anatomy3DProps,
  Anatomy3DZoomStep,
  ProjectedAnchors,
  Scene,
} from '../types';

export type {
  Anatomy3DLabel,
  Anatomy3DLegendItem,
  Anatomy3DProps,
  Anatomy3DZoomStep,
  ProjectedAnchors,
};

export type Anatomy3DSceneProps = Anatomy3DProps & {
  narration: string;
  words?: Scene['words'];
  durationInFrames?: number;
};

export type VisibleLabelItem = {
  readonly label: Anatomy3DLabel;
  readonly anchorPoint: readonly [number, number];
  readonly index: number;
};

export type ComputedLabelBox = {
  readonly label: Anatomy3DLabel;
  readonly anchorX: number;
  readonly anchorY: number;
  readonly x0: number;
  readonly y0: number;
  readonly width: number;
  readonly height: number;
  readonly connX: number;
  readonly connY: number;
  readonly midX: number;
  readonly opacity: number;
};

const MAX_SIMULTANEOUS_LABELS = 2;
const SAFE_MARGIN_RATIO = 0.05;
const PILL_HEIGHT = 50;
const PILL_MIN_WIDTH = 148;
const PILL_MAX_WIDTH = 460;
const LABEL_OFFSET_X = 160;
const LABEL_OFFSET_Y = 48;
const LABEL_FADE_FRAMES = 6;
const ZOOM_BAR_GUARD_RIGHT = 460;
const ZOOM_BAR_GUARD_BOTTOM = 104;

const clamp = (value: number, min: number, max: number): number =>
  Math.max(min, Math.min(max, value));

const resolveClipSrc = (clipSrc: string): string =>
  /^(?:https?:|data:|blob:|\/)/i.test(clipSrc) ? clipSrc : staticFile(clipSrc);

/**
 * Resolves the active zoom tier at a 0-based scene-local frame.
 * Picks the latest step whose `fromFrame <= frame`; falls back to the first step or chain entry.
 */
export const resolveActiveZoomTier = (
  zoomChain: readonly string[],
  zoomSteps: readonly Anatomy3DZoomStep[],
  frame: number,
): string => {
  let activeStep: Anatomy3DZoomStep | null = null;
  for (const step of zoomSteps) {
    if (step.fromFrame <= frame && (activeStep === null || step.fromFrame >= activeStep.fromFrame)) {
      activeStep = step;
    }
  }
  if (activeStep) return activeStep.tier;
  return zoomSteps[0]?.tier ?? zoomChain[0] ?? '';
};

/**
 * Selects visible labels for the current 0-based frame:
 * - Only labels where `fromFrame <= frame <= toFrame`
 * - Hides labels whose anchor is missing or non-finite in the current frame
 * - Enforces at most `maxLabels` (default 2) simultaneously, keeping the newest by `fromFrame`
 */
export const selectVisibleLabels = (
  labels: readonly Anatomy3DLabel[],
  frameAnchors: Record<string, readonly [number, number]> | undefined,
  frame: number,
  maxLabels: number = MAX_SIMULTANEOUS_LABELS,
): VisibleLabelItem[] => {
  if (!frameAnchors || maxLabels <= 0) return [];

  const active: VisibleLabelItem[] = [];
  labels.forEach((label, index) => {
    if (frame < label.fromFrame || frame > label.toFrame) return;
    const coords = frameAnchors[label.anchor];
    if (!coords || coords.length < 2) return;
    const [ax, ay] = coords;
    if (!Number.isFinite(ax) || !Number.isFinite(ay)) return;
    active.push({label, anchorPoint: [ax, ay], index});
  });

  if (active.length <= maxLabels) return active;

  const newest = [...active]
    .sort((a, b) => (b.label.fromFrame - a.label.fromFrame) || (b.index - a.index))
    .slice(0, maxLabels);

  return newest.sort((a, b) => a.index - b.index);
};

const labelFadeOpacity = (frame: number, fromFrame: number, toFrame: number): number => {
  if (frame < fromFrame || frame > toFrame) return 0;
  const span = toFrame - fromFrame + 1;
  if (span <= LABEL_FADE_FRAMES) return 1;
  const fadeIn = Math.min(1, (frame - fromFrame + 1) / LABEL_FADE_FRAMES);
  const fadeOut = Math.min(1, (toFrame - frame + 1) / LABEL_FADE_FRAMES);
  return Math.min(fadeIn, fadeOut);
};

const estimatePillWidth = (text: string): number =>
  clamp(Math.round(Array.from(text).length * 14.5 + 72), PILL_MIN_WIDTH, PILL_MAX_WIDTH);

const boxesOverlap = (
  a: {x0: number; y0: number; width: number; height: number},
  b: {x0: number; y0: number; width: number; height: number},
  gap = 12,
): boolean =>
  a.x0 < b.x0 + b.width + gap &&
  a.x0 + a.width + gap > b.x0 &&
  a.y0 < b.y0 + b.height + gap &&
  a.y0 + a.height + gap > b.y0;

/**
 * Maps the 9:16 Shorts caption safe ceiling (`shortsCaptionSafeBox.top - SAFE_GAP`)
 * into the anchor SVG's canvas coordinate space so labels never overlap captions.
 */
export const captionSafeBottomCanvasY = (
  layout: FrameLayout,
  canvasW: number,
  canvasH: number,
): number | undefined => {
  if (!shouldRenderCaptions(layout)) return undefined;
  const captionCeiling = shortsCaptionSafeBox(layout, false).top - SAFE_GAP;
  const scale = Math.min(layout.frame.width / canvasW, layout.frame.height / canvasH);
  const renderedH = canvasH * scale;
  const offsetY = (layout.frame.height - renderedH) / 2;
  return Math.floor((captionCeiling - offsetY) / scale);
};

/**
 * Computes safe-zone pill placements (>= 5% margin from all edges, plus above 9:16 captions)
 * and leader-line geometry.
 */
export const computeSafeLabelBoxes = (
  items: readonly VisibleLabelItem[],
  width: number,
  height: number,
  frame: number,
  maxBottomY?: number,
): ComputedLabelBox[] => {
  const marginX = Math.ceil(width * SAFE_MARGIN_RATIO);
  const marginY = Math.ceil(height * SAFE_MARGIN_RATIO);
  const minX = marginX;
  const minY = marginY;
  const safeBottom = maxBottomY !== undefined ? Math.min(height - marginY, maxBottomY) : height - marginY;

  const placed: Array<{
    item: VisibleLabelItem;
    anchorX: number;
    anchorY: number;
    x0: number;
    y0: number;
    width: number;
    height: number;
  }> = [];

  for (const item of items) {
    const pillW = Math.min(estimatePillWidth(item.label.text), Math.max(PILL_MIN_WIDTH, width - marginX * 2));
    const pillH = PILL_HEIGHT;
    const maxX = Math.max(minX, width - marginX - pillW);
    const maxY = Math.max(minY, safeBottom - pillH);

    const anchorX = clamp(item.anchorPoint[0], 0, width);
    const anchorY = clamp(item.anchorPoint[1], 0, height);

    // Offset away from the anchor into the cleaner horizontal side, flipping if near edge.
    const preferLeft = anchorX <= width * 0.5;
    const candLeft = anchorX - LABEL_OFFSET_X - pillW;
    const candRight = anchorX + LABEL_OFFSET_X;
    let x0: number;
    if (preferLeft) {
      x0 = candLeft >= minX ? candLeft : candRight;
    } else {
      x0 = candRight <= maxX ? candRight : candLeft;
    }
    x0 = clamp(x0, minX, maxX);

    let y0 = anchorY > height * 0.35
      ? anchorY - pillH / 2 - LABEL_OFFSET_Y
      : anchorY - pillH / 2 + LABEL_OFFSET_Y;
    y0 = clamp(y0, minY, maxY);

    // Avoid top-left zoom bar area when space allows.
    if (x0 < ZOOM_BAR_GUARD_RIGHT && y0 < ZOOM_BAR_GUARD_BOTTOM && ZOOM_BAR_GUARD_BOTTOM <= maxY) {
      y0 = ZOOM_BAR_GUARD_BOTTOM;
    }

    // Separate vertically if overlapping an earlier pill (max 2 labels).
    for (const prev of placed) {
      if (boxesOverlap({x0, y0, width: pillW, height: pillH}, prev)) {
        const below = prev.y0 + prev.height + 16;
        const above = prev.y0 - pillH - 16;
        if (below <= maxY) {
          y0 = below;
        } else if (above >= minY) {
          y0 = above;
        }
      }
    }
    y0 = clamp(y0, minY, maxY);

    placed.push({item, anchorX, anchorY, x0, y0, width: pillW, height: pillH});
  }

  return placed.map(({item, anchorX, anchorY, x0, y0, width: pillW, height: pillH}) => {
    const bx = x0 + pillW / 2;
    const by = y0 + pillH / 2;
    const x1 = x0 + pillW;
    const y1 = y0 + pillH;

    let connX: number;
    let connY: number;
    if (Math.abs(anchorX - bx) < pillW * 0.45) {
      connX = bx;
      connY = anchorY > by ? y1 : y0;
    } else {
      connX = anchorX > bx ? x1 : x0;
      connY = by;
    }
    const midX = connX + (anchorX - connX) * 0.25;

    return {
      label: item.label,
      anchorX,
      anchorY,
      x0,
      y0,
      width: pillW,
      height: pillH,
      connX,
      connY,
      midX,
      opacity: labelFadeOpacity(frame, item.label.fromFrame, item.label.toFrame),
    };
  });
};

const inferTotalFrames = (
  durationInFrames: number | undefined,
  anchors: ProjectedAnchors,
  videoDuration: number | undefined,
): number => {
  if (durationInFrames && durationInFrames > 0) return durationInFrames;
  let maxKey = 0;
  for (const key of Object.keys(anchors.frames)) {
    const n = Number(key);
    if (Number.isFinite(n) && n > maxKey) maxKey = n;
  }
  if (maxKey > 0) return maxKey;
  return videoDuration && videoDuration > 0 ? videoDuration : 1;
};

/**
 * Shows the credit pill during the closing window of the scene (fading in smoothly).
 */
export const resolveCreditOpacity = (frame: number, totalFrames: number): number => {
  if (totalFrames <= 1) return 1;
  const windowFrames = Math.min(60, Math.max(1, Math.round(totalFrames * 0.15)));
  const startFrame = Math.max(0, totalFrames - windowFrames);
  if (frame < startFrame) return 0;
  const ramp = Math.min(10, Math.max(1, Math.floor(windowFrames / 2)));
  return Math.min(1, (frame - startFrame + 1) / ramp);
};

export const Anatomy3DScene: React.FC<Anatomy3DSceneProps> = ({
  clipSrc,
  anchors,
  zoomChain,
  zoomSteps,
  labels,
  legend,
  credit,
  narration,
  words,
  durationInFrames,
}) => {
  const frame = useCurrentFrame();
  const videoConfig = useVideoConfig();
  const layout = useLayout();
  const hasCaptions = shouldRenderCaptions(layout);

  const canvasW = anchors.width || videoConfig.width || 1920;
  const canvasH = anchors.height || videoConfig.height || 1080;

  // projected_anchors.json uses 1-based string frame keys ("1", "2", ...).
  const frameAnchors = anchors.frames[String(frame + 1)];
  const activeTier = resolveActiveZoomTier(zoomChain, zoomSteps, frame);
  const visibleLabels = selectVisibleLabels(labels, frameAnchors, frame, MAX_SIMULTANEOUS_LABELS);
  const maxLabelBottomY = captionSafeBottomCanvasY(layout, canvasW, canvasH);
  const labelBoxes = computeSafeLabelBoxes(visibleLabels, canvasW, canvasH, frame, maxLabelBottomY);

  const totalFrames = inferTotalFrames(durationInFrames, anchors, videoConfig.durationInFrames);
  const creditOpacity = credit?.trim() ? resolveCreditOpacity(frame, totalFrames) : 0;

  const captionClearBottom = hasCaptions
    ? layout.frame.height - (shortsCaptionSafeBox(layout, false).top - SAFE_GAP)
    : undefined;
  const legendBottom = captionClearBottom ?? 52;
  const creditBottom = captionClearBottom ?? 48;

  const borderStroke = hexToRgba(brand.navy, 0.18);
  const cardShadow = `0 3px 10px ${hexToRgba(brand.navy, 0.12)}`;

  return (
    <AbsoluteFill
      data-anatomy3d-scene="true"
      data-anatomy3d-frame={frame}
      style={{
        backgroundColor: brand.off_white,
        fontFamily: FONT_FAMILY,
        overflow: 'hidden',
      }}
    >
      <OffthreadVideo
        src={resolveClipSrc(clipSrc)}
        style={{width: '100%', height: '100%', objectFit: 'contain'}}
      />

      {/* Leader lines and pill labels in the anchor coordinate space */}
      {labelBoxes.length > 0 ? (
        <svg
          data-anatomy3d-labels-layer="true"
          viewBox={`0 0 ${canvasW} ${canvasH}`}
          preserveAspectRatio="xMidYMid meet"
          style={{
            position: 'absolute',
            inset: 0,
            width: '100%',
            height: '100%',
            pointerEvents: 'none',
          }}
        >
          {labelBoxes.map((box) => {
            const dotColor = box.label.color ?? brand.teal;
            const points = `${box.connX},${box.connY} ${box.midX},${box.connY} ${box.anchorX},${box.anchorY}`;
            const radius = box.height / 2;
            const dotX = box.x0 + 22;
            const centerY = box.y0 + box.height / 2;
            return (
              <g
                key={`${box.label.anchor}-${box.label.fromFrame}-${box.label.text}`}
                data-anatomy3d-label={box.label.anchor}
                data-label-x={Math.round(box.x0)}
                data-label-y={Math.round(box.y0)}
                data-label-w={Math.round(box.width)}
                data-label-h={Math.round(box.height)}
                opacity={box.opacity}
              >
                {/* Off-white halo + crisp navy leader line */}
                <polyline
                  points={points}
                  fill="none"
                  stroke={hexToRgba(brand.off_white, 0.88)}
                  strokeWidth={5}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
                <polyline
                  data-anatomy3d-leader={box.label.anchor}
                  points={points}
                  fill="none"
                  stroke={hexToRgba(brand.navy, 0.82)}
                  strokeWidth={2}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
                <circle
                  cx={box.anchorX}
                  cy={box.anchorY}
                  r={5.5}
                  fill={dotColor}
                  stroke={brand.navy}
                  strokeWidth={2}
                />

                {/* White pill with thin border, left color dot, navy Be Vietnam Pro text */}
                <rect
                  x={box.x0 + 2}
                  y={box.y0 + 3}
                  width={box.width}
                  height={box.height}
                  rx={radius}
                  ry={radius}
                  fill={hexToRgba(brand.navy, 0.11)}
                />
                <rect
                  x={box.x0}
                  y={box.y0}
                  width={box.width}
                  height={box.height}
                  rx={radius}
                  ry={radius}
                  fill="white"
                  stroke={borderStroke}
                  strokeWidth={2}
                />
                <circle cx={dotX} cy={centerY} r={7} fill={dotColor} />
                <text
                  x={box.x0 + 38}
                  y={centerY}
                  dominantBaseline="central"
                  fill={brand.navy}
                  fontFamily={FONT_FAMILY}
                  fontSize={26}
                  fontWeight={600}
                >
                  {box.label.text}
                </text>
              </g>
            );
          })}
        </svg>
      ) : null}

      {/* Top-left PYH-003 style zoom bar */}
      {zoomChain.length > 0 ? (
        <div
          data-anatomy3d-zoom-bar="true"
          data-active-tier={activeTier}
          style={{
            position: 'absolute',
            top: 34,
            left: 44,
            maxWidth: layout.frame.width - 88,
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            gap: 8,
            padding: '6px 14px',
            borderRadius: 999,
            backgroundColor: 'white',
            border: `2px solid ${borderStroke}`,
            boxShadow: cardShadow,
            pointerEvents: 'none',
          }}
        >
          {zoomChain.map((tier, idx) => {
            const isActive = tier === activeTier;
            return (
              <React.Fragment key={tier}>
                {idx > 0 ? (
                  <span
                    aria-hidden="true"
                    style={{
                      color: hexToRgba(brand.charcoal, 0.38),
                      fontSize: 20,
                      fontWeight: 800,
                      lineHeight: 1,
                    }}
                  >
                    ·
                  </span>
                ) : null}
                <span
                  data-zoom-tier={tier}
                  data-zoom-active={isActive ? 'true' : 'false'}
                  style={{
                    padding: isActive ? '5px 14px' : '5px 10px',
                    borderRadius: 999,
                    backgroundColor: isActive ? brand.teal : 'transparent',
                    color: isActive ? 'white' : hexToRgba(brand.charcoal, 0.58),
                    fontSize: 20,
                    fontWeight: isActive ? 800 : 600,
                    lineHeight: 1.2,
                    whiteSpace: 'nowrap',
                  }}
                >
                  {tier}
                </span>
              </React.Fragment>
            );
          })}
        </div>
      ) : null}

      {/* Bottom-left color legend card */}
      {legend && legend.length > 0 ? (
        <div
          data-anatomy3d-legend="true"
          style={{
            position: 'absolute',
            left: 44,
            bottom: legendBottom,
            display: 'flex',
            flexDirection: 'column',
            gap: 10,
            padding: '14px 20px',
            borderRadius: 14,
            backgroundColor: 'white',
            border: `2px solid ${borderStroke}`,
            boxShadow: cardShadow,
            pointerEvents: 'none',
          }}
        >
          {legend.map((item) => (
            <div
              key={`${item.color}-${item.text}`}
              data-anatomy3d-legend-item={item.text}
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 12,
              }}
            >
              <span
                aria-hidden="true"
                style={{
                  width: 14,
                  height: 14,
                  borderRadius: '50%',
                  backgroundColor: item.color,
                  flexShrink: 0,
                }}
              />
              <span
                style={{
                  color: brand.navy,
                  fontSize: 22,
                  fontWeight: 600,
                  lineHeight: 1.25,
                  whiteSpace: 'nowrap',
                }}
              >
                {item.text}
              </span>
            </div>
          ))}
        </div>
      ) : null}

      {/* End-of-scene attribution credit pill */}
      {credit?.trim() && creditOpacity > 0 ? (
        <div
          data-anatomy3d-credit="true"
          style={{
            position: 'absolute',
            left: '50%',
            bottom: creditBottom,
            transform: 'translateX(-50%)',
            padding: '10px 24px',
            borderRadius: 999,
            backgroundColor: 'white',
            border: `2px solid ${borderStroke}`,
            boxShadow: cardShadow,
            color: brand.navy,
            fontSize: 22,
            fontWeight: 600,
            lineHeight: 1.25,
            whiteSpace: 'nowrap',
            opacity: creditOpacity,
            pointerEvents: 'none',
          }}
        >
          {credit}
        </div>
      ) : null}

      {/* 9:16 Shorts/Reels captions (automatically suppressed in 16:9 via shouldRenderCaptions) */}
      <Captions
        variant="shorts"
        text={narration}
        durationInFrames={totalFrames}
        words={words}
      />
    </AbsoluteFill>
  );
};
