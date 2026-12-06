import React from 'react';
import {AbsoluteFill, Img, staticFile, useCurrentFrame} from 'remotion';
import {FONT_FAMILY} from '../../fonts';
import type {Box} from '../../layout';
import type {ResolvedR5Shot} from '../../types';
import {
  isPortraitLayout,
  R5_PALETTE,
  r5Clamp01,
  r5EaseInOut,
  r5EaseOut,
  r5Lerp,
  r5PortraitContentBottom,
  resolveR5Layout,
  ScaleChain,
  type R5LayoutInput,
  type R5RevisionAsset,
  type ScaleTier,
} from './ScaleChain';

export type ZoomAnchor = {
  tierId: string;
  /** Normalized horizontal position within the stage viewport (0..1). */
  x: number;
  /** Normalized vertical position within the stage viewport (0..1). */
  y: number;
  /** Optional focus reticle radius in pixels (defaults to 48). */
  radius?: number;
  /** Optional short anchor label (from claim-backed data). */
  label?: string;
  claimIds?: readonly string[];
};

export type ZoomLandmark = {
  id: string;
  label: string;
  /** Normalized position within the stage viewport (0..1). */
  x: number;
  y: number;
  claimIds: readonly string[];
  dotColor?: string;
  startFrame?: number;
  endFrame?: number;
};

export type ZoomBodyOrientation = 'patient_right_on_screen_left' | 'none';

export type ZoomChainProps = {
  shot: ResolvedR5Shot;
  layout: R5LayoutInput;
  assets: readonly R5RevisionAsset[];
  fromAnchor: ZoomAnchor;
  toAnchor: ZoomAnchor;
  /** At least one positioning landmark (vùng định vị) with claim attribution. */
  landmarks: readonly ZoomLandmark[];
  tiers?: readonly ScaleTier[];
  bodyOrientation?: ZoomBodyOrientation;
  transitionFrames?: number;
  maxZoomScale?: number;
  frame?: number;
  children?: React.ReactNode;
};

export type ZoomChainGeometry = {
  stageBox: Box;
  anatomyCloseUpBox: Box;
  orientationBadgeBoxes: Box[];
  fromPoint: {x: number; y: number; tierId: string};
  toPoint: {x: number; y: number; tierId: string};
  camera: {
    scale: number;
    tx: number;
    ty: number;
    originX: number;
    originY: number;
    progress: number;
  };
  landmarkBoxes: Array<{
    id: string;
    label: string;
    claimIds: readonly string[];
    dotColor: string;
    box: Box;
    anchorScreen: {x: number; y: number};
    visible: boolean;
    active: boolean;
    opacity: number;
  }>;
  resolvedAssetPath: string | null;
};

const DEFAULT_ZOOM_FRAMES = 20;
const DEFAULT_MAX_ZOOM_SCALE = 2.2;
const LABEL_PILL_HEIGHT = 48;
const LABEL_PILL_WIDTH = 240;

const deOverlapVisibleLandmarks = (
  boxes: ZoomChainGeometry['landmarkBoxes'],
  safeTop: number,
  safeBottom: number,
): void => {
  const visibleIndices = boxes
    .map((item, idx) => ({item, idx}))
    .filter(({item}) => item.visible)
    .sort((a, b) => a.item.box.top - b.item.box.top || a.idx - b.idx)
    .map(({idx}) => idx);

  if (visibleIndices.length <= 1) {
    return;
  }

  const minGap = 12;
  const maxTop = Math.max(safeTop, safeBottom - LABEL_PILL_HEIGHT);
  const overlapsHorizontally = (a: Box, b: Box): boolean =>
    a.left < b.left + b.width + minGap && b.left < a.left + a.width + minGap;

  for (let i = 1; i < visibleIndices.length; i += 1) {
    const cur = boxes[visibleIndices[i]].box;
    for (let j = 0; j < i; j += 1) {
      const prev = boxes[visibleIndices[j]].box;
      if (overlapsHorizontally(prev, cur) && cur.top < prev.top + prev.height + minGap) {
        cur.top = Math.min(maxTop, prev.top + prev.height + minGap);
      }
    }
  }

  for (let i = visibleIndices.length - 2; i >= 0; i -= 1) {
    const cur = boxes[visibleIndices[i]].box;
    for (let j = i + 1; j < visibleIndices.length; j += 1) {
      const next = boxes[visibleIndices[j]].box;
      if (overlapsHorizontally(cur, next) && cur.top + cur.height + minGap > next.top) {
        cur.top = Math.max(safeTop, next.top - cur.height - minGap);
      }
    }
  }
};

const matchRevisionAssetPath = (
  shot: ResolvedR5Shot,
  assets: readonly R5RevisionAsset[],
): string | null => {
  const allowed = new Set(assets.map((a) => a.path));
  for (const path of shot.asset_paths) {
    if (allowed.has(path)) {
      return path;
    }
  }
  return assets[0]?.path ?? null;
};

export const computeZoomChainGeometry = (
  props: Pick<
    ZoomChainProps,
    | 'shot'
    | 'layout'
    | 'assets'
    | 'fromAnchor'
    | 'toAnchor'
    | 'landmarks'
    | 'bodyOrientation'
    | 'transitionFrames'
    | 'maxZoomScale'
    | 'frame'
  >,
): ZoomChainGeometry => {
  const layout = resolveR5Layout(props.layout);
  const portrait = isPortraitLayout(layout);
  const bodyOrientation = props.bodyOrientation ?? 'patient_right_on_screen_left';
  const duration = Math.max(1, props.shot.end_frame - props.shot.start_frame);
  const rawFrame = props.frame ?? props.shot.start_frame;
  const localFrame = Math.max(0, Math.min(duration, rawFrame - props.shot.start_frame));
  const transitionFrames = Math.max(1, props.transitionFrames ?? DEFAULT_ZOOM_FRAMES);
  const rawMaxScale = Math.max(1, props.maxZoomScale ?? DEFAULT_MAX_ZOOM_SCALE);
  const maxScale = portrait ? Math.min(rawMaxScale, 1.55) : rawMaxScale;

  const portraitBottom = r5PortraitContentBottom(layout);
  const stageBox: Box = portrait
    ? {
        left: 48,
        top: 184,
        width: layout.frame.width - 96,
        height: Math.min(960, portraitBottom - 184 - 160),
      }
    : {
        left: 110,
        top: 112,
        width: 1120,
        height: 820,
      };

  const fromX = stageBox.left + r5Clamp01(props.fromAnchor.x) * stageBox.width;
  const fromY = stageBox.top + r5Clamp01(props.fromAnchor.y) * stageBox.height;
  const toX = stageBox.left + r5Clamp01(props.toAnchor.x) * stageBox.width;
  const toY = stageBox.top + r5Clamp01(props.toAnchor.y) * stageBox.height;

  const zoomStart = Math.max(0, duration - transitionFrames);
  const progress = r5EaseInOut((localFrame - zoomStart) / transitionFrames);
  const holdScale = 1 + 0.04 * r5Clamp01(localFrame / Math.max(1, zoomStart));
  const scale = r5Lerp(holdScale, maxScale, progress);
  const stageCenterX = stageBox.left + stageBox.width / 2;
  const stageCenterY = stageBox.top + stageBox.height / 2;
  const tx = r5Lerp(0, (stageCenterX - toX) * 0.45, progress);
  const ty = r5Lerp(0, (stageCenterY - toY) * 0.45, progress);
  const originX = toX;
  const originY = toY;

  const explicitStartFrames = props.landmarks
    .map((lm) => lm.startFrame)
    .filter((v): v is number => v !== undefined);
  const hasCueTiming =
    new Set(explicitStartFrames).size > 1 ||
    explicitStartFrames.some((sf) => sf > props.shot.start_frame);

  const preZoomFrames = Math.max(1, zoomStart > 0 ? zoomStart : duration);
  const stepFrames =
    props.landmarks.length > 1
      ? Math.min(105, Math.max(1, Math.floor(preZoomFrames / props.landmarks.length)))
      : preZoomFrames;

  const timings = props.landmarks.map((lm, idx) => {
    const revealFrame = hasCueTiming
      ? (lm.startFrame ?? props.shot.start_frame)
      : props.shot.start_frame + idx * stepFrames;
    const hideFrame = hasCueTiming
      ? (lm.endFrame ?? props.shot.end_frame)
      : idx + 1 < props.landmarks.length
        ? props.shot.start_frame + (idx + 1) * stepFrames
        : props.shot.end_frame;
    return {
      revealFrame,
      hideFrame,
      revealed: rawFrame >= revealFrame,
    };
  });

  let activeIndex = -1;
  for (let i = timings.length - 1; i >= 0; i -= 1) {
    const t = timings[i];
    if (t.revealed && rawFrame >= t.revealFrame && rawFrame < t.hideFrame) {
      activeIndex = i;
      break;
    }
  }
  if (activeIndex < 0) {
    for (let i = timings.length - 1; i >= 0; i -= 1) {
      if (timings[i].revealed) {
        activeIndex = i;
        break;
      }
    }
  }

  const badgeInsetX = portrait ? 20 : 28;
  const badgeInsetY = portrait ? 18 : 20;
  const badgeWidth = portrait ? 236 : 272;
  const badgeHeight = portrait ? 48 : 54;
  const orientationBadgeBoxes: Box[] =
    bodyOrientation === 'patient_right_on_screen_left'
      ? [
          {
            left: stageBox.left + badgeInsetX,
            top: stageBox.top + badgeInsetY,
            width: badgeWidth,
            height: badgeHeight,
          },
          {
            left: stageBox.left + stageBox.width - badgeInsetX - badgeWidth,
            top: stageBox.top + badgeInsetY,
            width: badgeWidth,
            height: badgeHeight,
          },
        ]
      : [];

  const charW = portrait ? 15.5 : 16.5;
  const safeLeft = portrait ? 48 : 60;
  const safeRight = layout.frame.width - safeLeft;
  const maxPillWidth = safeRight - safeLeft;
  const safeTop =
    orientationBadgeBoxes.length > 0
      ? stageBox.top + badgeInsetY + badgeHeight + 14
      : stageBox.top + 16;
  const safeBottom = portrait
    ? Math.min(stageBox.top + stageBox.height - 12, portraitBottom - 12)
    : layout.frame.height - 60;
  const maxTop = Math.max(safeTop, safeBottom - LABEL_PILL_HEIGHT);

  const landmarkBoxes = props.landmarks.map((landmark, idx) => {
    const {revealFrame, revealed} = timings[idx];
    const active = idx === activeIndex;
    const visible = revealed && !(progress > 0 && hasCueTiming && !active);

    const revealLocal = Math.max(0, rawFrame - revealFrame);
    const activeOpacity =
      idx === 0 && revealFrame === props.shot.start_frame
        ? Number((0.94 + 0.06 * r5EaseOut(revealLocal / 10)).toFixed(3))
        : Number(Math.min(1, 0.25 + 0.75 * r5EaseOut(revealLocal / 10)).toFixed(3));
    const opacity = !visible ? 0 : active ? activeOpacity : 0.58;

    const px = stageBox.left + r5Clamp01(landmark.x) * stageBox.width;
    const py = stageBox.top + r5Clamp01(landmark.y) * stageBox.height;
    const screenX = originX + (px - originX) * scale + tx;
    const screenY = originY + (py - originY) * scale + ty;

    const pillWidth = Math.min(
      maxPillWidth,
      Math.max(LABEL_PILL_WIDTH, Math.ceil(Array.from(landmark.label).length * charW + 76)),
    );
    const rawLeft = screenX - pillWidth / 2;
    const rawTop = screenY - LABEL_PILL_HEIGHT / 2;
    const left = Math.max(safeLeft, Math.min(rawLeft, safeRight - pillWidth));
    const top = Math.max(safeTop, Math.min(rawTop, maxTop));

    const anchorScreen = {
      x: Math.max(safeLeft, Math.min(screenX, safeRight)),
      y: Math.max(safeTop, Math.min(screenY, safeBottom)),
    };

    return {
      id: landmark.id,
      label: landmark.label,
      claimIds: landmark.claimIds,
      dotColor: landmark.dotColor ?? R5_PALETTE.teal,
      box: {left, top, width: pillWidth, height: LABEL_PILL_HEIGHT},
      anchorScreen,
      visible,
      active,
      opacity,
    };
  });

  deOverlapVisibleLandmarks(landmarkBoxes, safeTop, safeBottom);

  return {
    stageBox,
    anatomyCloseUpBox: stageBox,
    orientationBadgeBoxes,
    fromPoint: {x: fromX, y: fromY, tierId: props.fromAnchor.tierId},
    toPoint: {x: toX, y: toY, tierId: props.toAnchor.tierId},
    camera: {
      scale,
      tx,
      ty,
      originX,
      originY,
      progress,
    },
    landmarkBoxes,
    resolvedAssetPath: matchRevisionAssetPath(props.shot, props.assets),
  };
};

/**
 * Deterministic camera zoom controller connecting two anatomical tiers via explicit anchors.
 * Organ-agnostic: asset paths, landmarks, and tier labels are supplied via props.
 */
export const ZoomChain: React.FC<ZoomChainProps> = ({
  shot,
  layout: layoutInput,
  assets,
  fromAnchor,
  toAnchor,
  landmarks,
  tiers,
  bodyOrientation = 'patient_right_on_screen_left',
  transitionFrames = DEFAULT_ZOOM_FRAMES,
  maxZoomScale = DEFAULT_MAX_ZOOM_SCALE,
  frame,
  children,
}) => {
  const currentFrame = useCurrentFrame();
  const effectiveFrame = frame ?? currentFrame;
  const layout = resolveR5Layout(layoutInput);
  const portrait = isPortraitLayout(layout);

  if (landmarks.length === 0) {
    throw new Error(`ZoomChain (${shot.id}) requires at least one positioning landmark`);
  }

  const geom = computeZoomChainGeometry({
    shot,
    layout,
    assets,
    fromAnchor,
    toAnchor,
    landmarks,
    bodyOrientation,
    transitionFrames,
    maxZoomScale,
    frame: effectiveFrame,
  });

  const localFrame = Math.max(0, effectiveFrame - shot.start_frame);
  const enterOpacity = Number((0.92 + 0.08 * r5EaseOut(localFrame / 10)).toFixed(3));
  const reticleRadius = toAnchor.radius ?? 48;

  const localFromX = geom.fromPoint.x - geom.stageBox.left;
  const localFromY = geom.fromPoint.y - geom.stageBox.top;
  const localToX = geom.toPoint.x - geom.stageBox.left;
  const localToY = geom.toPoint.y - geom.stageBox.top;

  const visibleLandmarks = geom.landmarkBoxes.filter((item) => item.visible);
  const activeLandmarkIdx = Math.max(
    0,
    geom.landmarkBoxes.findIndex((item) => item.active),
  );
  const resolvedScaleActiveTierId =
    tiers && tiers.length > 0
      ? tiers.some((t) => t.id === fromAnchor.tierId)
        ? fromAnchor.tierId
        : tiers[Math.min(tiers.length - 1, activeLandmarkIdx)].id
      : fromAnchor.tierId;

  const orientationBadgeStyle: React.CSSProperties = {
    position: 'absolute',
    top: portrait ? 18 : 20,
    padding: portrait ? '6px 14px' : '6px 16px',
    borderRadius: 999,
    backgroundColor: 'rgba(247, 244, 236, 0.94)',
    border: `2px solid ${R5_PALETTE.navy}`,
    fontSize: portrait ? 26 : 30,
    fontWeight: 800,
    color: R5_PALETTE.navy,
    whiteSpace: 'nowrap',
    zIndex: 5,
  };

  return (
    <AbsoluteFill
      data-r5-component="ZoomChain"
      data-shot-id={shot.id}
      data-layout={portrait ? '9:16' : '16:9'}
      data-from-tier={fromAnchor.tierId}
      data-to-tier={toAnchor.tierId}
      data-landmark-count={String(landmarks.length)}
      data-body-orientation={bodyOrientation}
      style={{
        backgroundColor: R5_PALETTE.bg,
        fontFamily: FONT_FAMILY,
        overflow: 'hidden',
      }}
    >
      <div
        data-zoom-stage="true"
        style={{
          position: 'absolute',
          left: geom.stageBox.left,
          top: geom.stageBox.top,
          width: geom.stageBox.width,
          height: geom.stageBox.height,
          borderRadius: 28,
          backgroundColor: R5_PALETTE.surface,
          border: `3.5px solid ${R5_PALETTE.border}`,
          overflow: 'hidden',
          boxShadow: '0 12px 28px rgba(18, 48, 74, 0.08)',
        }}
      >
        <div
          data-zoom-camera="true"
          data-camera-scale={geom.camera.scale.toFixed(4)}
          style={{
            position: 'absolute',
            inset: 0,
            opacity: enterOpacity,
            transform: `translate(${geom.camera.tx.toFixed(1)}px, ${geom.camera.ty.toFixed(1)}px) scale(${geom.camera.scale.toFixed(4)})`,
            transformOrigin: `${localToX.toFixed(1)}px ${localToY.toFixed(1)}px`,
          }}
        >
          {geom.resolvedAssetPath ? (
            <Img
              src={staticFile(geom.resolvedAssetPath)}
              style={{
                position: 'absolute',
                inset: 0,
                width: '100%',
                height: '100%',
                objectFit: 'contain',
              }}
            />
          ) : null}

          <svg
            viewBox={`0 0 ${geom.stageBox.width} ${geom.stageBox.height}`}
            width={geom.stageBox.width}
            height={geom.stageBox.height}
            style={{position: 'absolute', inset: 0, pointerEvents: 'none'}}
          >
            {/* Anchor connector from source tier anchor to target tier anchor */}
            <line
              data-anchor-connector="true"
              data-from-tier={fromAnchor.tierId}
              data-to-tier={toAnchor.tierId}
              x1={localFromX}
              y1={localFromY}
              x2={localToX}
              y2={localToY}
              stroke={R5_PALETTE.teal}
              strokeWidth={4}
              strokeDasharray="10 8"
              opacity={0.75}
            />
            <circle
              data-anchor-point="from"
              cx={localFromX}
              cy={localFromY}
              r={10}
              fill={R5_PALETTE.navy}
              stroke={R5_PALETTE.bg}
              strokeWidth={3}
            />
            <circle
              data-anchor-point="to"
              cx={localToX}
              cy={localToY}
              r={reticleRadius}
              fill="rgba(24, 166, 166, 0.16)"
              stroke={R5_PALETTE.teal}
              strokeWidth={5}
              strokeDasharray="10 6"
            />
          </svg>

          {children}
        </div>

        {bodyOrientation === 'patient_right_on_screen_left' ? (
          <>
            <div
              data-orientation-side="right"
              style={{...orientationBadgeStyle, left: portrait ? 20 : 28}}
            >
              PHẢI (cơ thể)
            </div>
            <div
              data-orientation-side="left"
              style={{...orientationBadgeStyle, right: portrait ? 20 : 28}}
            >
              TRÁI (cơ thể)
            </div>
          </>
        ) : null}
      </div>

      {/* Screen-space overlay for claim-backed anatomical positioning landmarks */}
      <div
        data-zoom-landmarks="true"
        style={{position: 'absolute', inset: 0, pointerEvents: 'none', zIndex: 4}}
      >
        <svg
          viewBox={`0 0 ${layout.frame.width} ${layout.frame.height}`}
          width={layout.frame.width}
          height={layout.frame.height}
          style={{position: 'absolute', inset: 0, pointerEvents: 'none'}}
        >
          {visibleLandmarks
            .filter((item) => item.active)
            .map((item) => (
              <React.Fragment key={`${item.id}-leader`}>
                <line
                  data-landmark-leader={item.id}
                  x1={item.box.left + item.box.width / 2}
                  y1={item.box.top + item.box.height / 2}
                  x2={item.anchorScreen.x}
                  y2={item.anchorScreen.y}
                  stroke={R5_PALETTE.teal}
                  strokeWidth={2.5}
                  strokeDasharray="6 5"
                  opacity={Number((item.opacity * 0.85).toFixed(3))}
                />
                <circle
                  data-landmark-anchor={item.id}
                  cx={item.anchorScreen.x}
                  cy={item.anchorScreen.y}
                  r={6}
                  fill={item.dotColor}
                  stroke={R5_PALETTE.bg}
                  strokeWidth={2.5}
                  opacity={item.opacity}
                />
              </React.Fragment>
            ))}
        </svg>

        {visibleLandmarks.map((item) => (
          <div
            key={item.id}
            data-landmark-id={item.id}
            data-landmark-active={String(item.active)}
            data-claim-ids={item.claimIds.join(',')}
            style={{
              position: 'absolute',
              left: item.box.left,
              top: item.box.top,
              width: item.box.width,
              height: item.box.height,
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: 10,
              padding: '6px 16px',
              borderRadius: 999,
              backgroundColor: 'rgba(247, 244, 236, 0.96)',
              border: `3px solid ${item.active ? R5_PALETTE.teal : R5_PALETTE.navy}`,
              boxShadow: '0 6px 16px rgba(18, 48, 74, 0.12)',
              fontSize: portrait ? 24 : 26,
              fontWeight: 800,
              color: R5_PALETTE.navy,
              opacity: item.opacity,
              boxSizing: 'border-box',
              whiteSpace: 'nowrap',
            }}
          >
            <span
              style={{
                width: 14,
                height: 14,
                borderRadius: 7,
                backgroundColor: item.dotColor,
                border: `2px solid ${R5_PALETTE.navy}`,
                flexShrink: 0,
              }}
            />
            <span>{item.label}</span>
          </div>
        ))}
      </div>

      {tiers && tiers.length > 0 ? (
        <ScaleChain
          shot={shot}
          layout={layout}
          assets={assets}
          tiers={tiers}
          activeTierId={resolvedScaleActiveTierId}
          frame={effectiveFrame}
        />
      ) : null}
    </AbsoluteFill>
  );
};
