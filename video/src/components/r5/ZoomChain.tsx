import React from 'react';
import {AbsoluteFill, Img, staticFile, useCurrentFrame} from 'remotion';
import {FONT_FAMILY} from '../../fonts';
import {boxesIntersect, shortsContentSafeBox, type Box} from '../../layout';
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

export type ZoomPairedPanel = {
  id: string;
  label: string;
  assetPath: string;
  active: boolean;
  claimIds?: readonly string[];
};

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
  pairedPanels?: readonly ZoomPairedPanel[] | null;
  pairedCaption?: string | null;
  transitionFrames?: number;
  maxZoomScale?: number;
  frame?: number;
  children?: React.ReactNode;
};

export type ZoomChainGeometry = {
  stageBox: Box;
  stageSafeBox: Box;
  mediaBox: Box;
  organScreenBox: Box;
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
    leaderStart: {x: number; y: number};
    visible: boolean;
    active: boolean;
    opacity: number;
  }>;
  resolvedAssetPath: string | null;
};

const DEFAULT_ZOOM_FRAMES = 20;
const DEFAULT_MAX_ZOOM_SCALE = 1.18;
const MEDIA_REST_FILL_RATIO = 0.84;
const LABEL_PILL_HEIGHT_LANDSCAPE = 64;
const LABEL_PILL_HEIGHT_PORTRAIT = 54;
const LABEL_PILL_WIDTH = 280;

const clampRange = (value: number, min: number, max: number): number =>
  Math.max(min, Math.min(max, value));

const deOverlapVisibleLandmarks = (
  boxes: ZoomChainGeometry['landmarkBoxes'],
  safeTop: number,
  safeBottom: number,
  pillHeight: number,
  minGap = 14,
): void => {
  const visibleIndices = boxes
    .map((item, idx) => ({item, idx}))
    .filter(({item}) => item.visible)
    .sort((a, b) => a.item.box.top - b.item.box.top || a.idx - b.idx)
    .map(({idx}) => idx);

  if (visibleIndices.length <= 1) {
    return;
  }

  const maxTop = Math.max(safeTop, safeBottom - pillHeight);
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

const computeLeaderStart = (box: Box, anchor: {x: number; y: number}): {x: number; y: number} => {
  const midY = box.top + box.height / 2;
  const clampedX = clampRange(anchor.x, box.left + 24, box.left + box.width - 24);
  if (box.left >= anchor.x) {
    return {x: box.left, y: midY};
  }
  if (box.left + box.width <= anchor.x) {
    return {x: box.left + box.width, y: midY};
  }
  if (box.top >= anchor.y) {
    return {x: clampedX, y: box.top};
  }
  if (box.top + box.height <= anchor.y) {
    return {x: clampedX, y: box.top + box.height};
  }
  return {x: box.left + box.width / 2, y: midY};
};

type CalloutZone = {left: number; top: number; right: number; bottom: number};

const placeLandmarksAvoidingStage = (
  landmarkBoxes: ZoomChainGeometry['landmarkBoxes'],
  stageBox: Box,
  organScreenBox: Box,
  orientationBadgeBoxes: readonly Box[],
  safeBounds: CalloutZone,
  pillHeight: number,
): void => {
  const sideGap = 36;
  const trayGap = 14;
  const stageRight = stageBox.left + stageBox.width;
  const stageBottom = stageBox.top + stageBox.height;

  const rightRail: CalloutZone | null =
    safeBounds.right - (stageRight + sideGap) >= LABEL_PILL_WIDTH
      ? {
          left: stageRight + sideGap,
          top: Math.max(safeBounds.top, stageBox.top + 16),
          right: safeBounds.right,
          bottom: Math.min(safeBounds.bottom, stageBottom - 16),
        }
      : null;

  const leftRail: CalloutZone | null =
    stageBox.left - sideGap - safeBounds.left >= LABEL_PILL_WIDTH
      ? {
          left: safeBounds.left,
          top: Math.max(safeBounds.top, stageBox.top + 16),
          right: stageBox.left - sideGap,
          bottom: Math.min(safeBounds.bottom, stageBottom - 16),
        }
      : null;

  const bottomTray: CalloutZone | null =
    safeBounds.bottom - (stageBottom + trayGap) >= pillHeight
      ? {
          left: safeBounds.left,
          top: stageBottom + trayGap,
          right: safeBounds.right,
          bottom: safeBounds.bottom,
        }
      : null;

  if (rightRail || leftRail) {
    for (const item of landmarkBoxes) {
      let rail = rightRail ?? leftRail!;
      if (rightRail && leftRail) {
        const distLeft = Math.abs(item.anchorScreen.x - leftRail.right);
        const distRight = Math.abs(rightRail.left - item.anchorScreen.x);
        rail = distLeft < distRight ? leftRail : rightRail;
      }
      const railWidth = Math.max(LABEL_PILL_WIDTH, rail.right - rail.left);
      const width = Math.min(item.box.width, railWidth);
      const left = rail === leftRail ? rail.right - width : rail.left;
      const maxTop = Math.max(rail.top, rail.bottom - item.box.height);
      const top = clampRange(item.anchorScreen.y - item.box.height / 2, rail.top, maxTop);
      item.box = {left, top, width, height: item.box.height};
    }

    const railTop = Math.min(rightRail?.top ?? Infinity, leftRail?.top ?? Infinity);
    const railBottom = Math.max(rightRail?.bottom ?? -Infinity, leftRail?.bottom ?? -Infinity);
    deOverlapVisibleLandmarks(landmarkBoxes, railTop, railBottom, pillHeight, 16);
  } else if (bottomTray) {
    const trayWidth = Math.max(LABEL_PILL_WIDTH, bottomTray.right - bottomTray.left);
    const colGap = 12;
    const rowGap = 10;
    const maxTop = Math.max(bottomTray.top, bottomTray.bottom - pillHeight);

    // Position all landmarks (including hidden ones) cleanly inside the bottom tray first.
    for (const item of landmarkBoxes) {
      const width = Math.min(item.box.width, trayWidth);
      const left = clampRange(
        item.anchorScreen.x - width / 2,
        bottomTray.left,
        bottomTray.right - width,
      );
      item.box = {left, top: bottomTray.top, width, height: item.box.height};
    }

    // Pack visible landmarks into horizontal rows ordered left-to-right by anchorScreen.x
    // so leader lines stay clear and pills never overlap each other or the stage.
    const visibleSorted = landmarkBoxes
      .map((item, idx) => ({item, idx}))
      .filter(({item}) => item.visible)
      .sort((a, b) => a.item.anchorScreen.x - b.item.anchorScreen.x || a.idx - b.idx);

    const rows: Array<Array<{item: ZoomChainGeometry['landmarkBoxes'][number]; width: number}>> = [];
    for (const {item} of visibleSorted) {
      const width = Math.min(item.box.width, trayWidth);
      const currentRow = rows[rows.length - 1];
      const currentRowWidth = currentRow
        ? currentRow.reduce((sum, entry) => sum + entry.width, 0) + colGap * currentRow.length
        : 0;
      if (!currentRow || currentRowWidth + width > trayWidth) {
        rows.push([{item, width}]);
      } else {
        currentRow.push({item, width});
      }
    }

    rows.forEach((row, rowIdx) => {
      const rowTop = clampRange(
        bottomTray.top + rowIdx * (pillHeight + rowGap),
        bottomTray.top,
        maxTop,
      );
      if (row.length === 1) {
        const entry = row[0];
        const left = clampRange(
          entry.item.anchorScreen.x - entry.width / 2,
          bottomTray.left,
          bottomTray.right - entry.width,
        );
        entry.item.box = {left, top: rowTop, width: entry.width, height: pillHeight};
        return;
      }
      const totalWidth =
        row.reduce((sum, entry) => sum + entry.width, 0) + colGap * (row.length - 1);
      let cursorX = bottomTray.left + Math.max(0, (trayWidth - totalWidth) / 2);
      for (const entry of row) {
        entry.item.box = {
          left: Math.min(cursorX, bottomTray.right - entry.width),
          top: rowTop,
          width: entry.width,
          height: pillHeight,
        };
        cursorX += entry.width + colGap;
      }
    });
  } else {
    // Generic obstacle-avoidance fallback for custom layouts with no exterior rail/tray:
    // keep pills clear of organScreenBox, orientation badges, and previously placed pills.
    const obstacles: Box[] = [organScreenBox, ...orientationBadgeBoxes];
    const placed: Box[] = [];
    const margin = 12;
    const maxTop = Math.max(safeBounds.top, safeBounds.bottom - pillHeight);

    for (const item of landmarkBoxes) {
      const width = Math.min(item.box.width, safeBounds.right - safeBounds.left);
      const candidates: Array<{left: number; top: number}> = [
        {left: organScreenBox.left + organScreenBox.width + margin, top: item.anchorScreen.y - item.box.height / 2},
        {left: organScreenBox.left - width - margin, top: item.anchorScreen.y - item.box.height / 2},
        {left: item.anchorScreen.x - width / 2, top: organScreenBox.top + organScreenBox.height + margin},
        {left: item.anchorScreen.x - width / 2, top: organScreenBox.top - item.box.height - margin},
      ];
      let chosen: Box | null = null;
      let bestDist = Infinity;
      for (const cand of candidates) {
        const box: Box = {
          left: clampRange(cand.left, safeBounds.left, safeBounds.right - width),
          top: clampRange(cand.top, safeBounds.top, maxTop),
          width,
          height: item.box.height,
        };
        const hitsObstacle = obstacles.some((obs) => boxesIntersect(box, obs));
        const hitsPlaced = item.visible && placed.some((p) => boxesIntersect(box, p));
        if (!hitsObstacle && !hitsPlaced) {
          const dist = Math.hypot(
            box.left + box.width / 2 - item.anchorScreen.x,
            box.top + box.height / 2 - item.anchorScreen.y,
          );
          if (dist < bestDist) {
            bestDist = dist;
            chosen = box;
          }
        }
      }
      if (chosen) {
        item.box = chosen;
      }
      if (item.visible) {
        placed.push(item.box);
      }
    }
    deOverlapVisibleLandmarks(landmarkBoxes, safeBounds.top, safeBounds.bottom, pillHeight, 12);
  }

  for (const item of landmarkBoxes) {
    item.leaderStart = computeLeaderStart(item.box, item.anchorScreen);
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
  const portraitSafe = portrait ? shortsContentSafeBox(layout) : null;
  const portraitStageTop = portraitSafe ? portraitSafe.top + 80 : 184;
  const stageBox: Box = portraitSafe
    ? {
        left: portraitSafe.left,
        top: portraitStageTop,
        width: portraitSafe.width,
        height: Math.min(676, Math.max(480, portraitBottom - portraitStageTop - 232)),
      }
    : {
        left: 64,
        top: 120,
        width: 1180,
        height: 872,
      };

  const badgeInsetX = portrait ? 20 : 28;
  const badgeInsetY = portrait ? 18 : 20;
  const badgeWidth = portrait ? 256 : 316;
  const badgeHeight = portrait ? 52 : 62;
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

  // Inner safe viewport inside stageBox, strictly below orientation badges and clear of borders.
  const mediaPadX = portrait ? 24 : 36;
  const mediaPadTop =
    orientationBadgeBoxes.length > 0 ? badgeInsetY + badgeHeight + (portrait ? 16 : 18) : 32;
  const mediaPadBottom = portrait ? 24 : 32;
  const stageSafeBox: Box = {
    left: stageBox.left + mediaPadX,
    top: stageBox.top + mediaPadTop,
    width: Math.max(120, stageBox.width - mediaPadX * 2),
    height: Math.max(120, stageBox.height - mediaPadTop - mediaPadBottom),
  };

  // Resting mediaBox leaves symmetric zoom headroom so the full organ stays uncropped at peak scale.
  const mediaWidth = Math.round(stageSafeBox.width * MEDIA_REST_FILL_RATIO);
  const mediaHeight = Math.round(stageSafeBox.height * MEDIA_REST_FILL_RATIO);
  const mediaBox: Box = {
    left: stageSafeBox.left + Math.round((stageSafeBox.width - mediaWidth) / 2),
    top: stageSafeBox.top + Math.round((stageSafeBox.height - mediaHeight) / 2),
    width: mediaWidth,
    height: mediaHeight,
  };

  const fromX = mediaBox.left + r5Clamp01(props.fromAnchor.x) * mediaBox.width;
  const fromY = mediaBox.top + r5Clamp01(props.fromAnchor.y) * mediaBox.height;
  const toX = mediaBox.left + r5Clamp01(props.toAnchor.x) * mediaBox.width;
  const toY = mediaBox.top + r5Clamp01(props.toAnchor.y) * mediaBox.height;

  const maxContainedScale = Math.min(
    stageSafeBox.width / mediaBox.width,
    stageSafeBox.height / mediaBox.height,
  );
  const effectiveMaxScale = Math.max(1, Math.min(maxScale, maxContainedScale));

  const zoomStart = Math.max(0, duration - transitionFrames);
  const progress = r5EaseInOut((localFrame - zoomStart) / transitionFrames);
  // FX2 (bác sĩ 2026-12-12, 1a): hold the tier still (no slow 3% creep); zoom only at the tier change.
  const holdScale = 1;
  const scale = r5Lerp(holdScale, effectiveMaxScale, progress);
  const safeCenterX = stageSafeBox.left + stageSafeBox.width / 2;
  const safeCenterY = stageSafeBox.top + stageSafeBox.height / 2;
  const originX = toX;
  const originY = toY;
  const rawTx = r5Lerp(0, (safeCenterX - toX) * 0.45, progress);
  const rawTy = r5Lerp(0, (safeCenterY - toY) * 0.45, progress);

  // Clamp camera pan so the transformed organ bounding box stays 100% inside stageSafeBox.
  const unpannedLeft = originX + (mediaBox.left - originX) * scale;
  const unpannedRight = originX + (mediaBox.left + mediaBox.width - originX) * scale;
  const unpannedTop = originY + (mediaBox.top - originY) * scale;
  const unpannedBottom = originY + (mediaBox.top + mediaBox.height - originY) * scale;
  const txMin = stageSafeBox.left - unpannedLeft;
  const txMax = stageSafeBox.left + stageSafeBox.width - unpannedRight;
  const tyMin = stageSafeBox.top - unpannedTop;
  const tyMax = stageSafeBox.top + stageSafeBox.height - unpannedBottom;
  const tx = clampRange(rawTx, Math.min(txMin, txMax), Math.max(txMin, txMax));
  const ty = clampRange(rawTy, Math.min(tyMin, tyMax), Math.max(tyMin, tyMax));

  const organScreenBox: Box = {
    left: unpannedLeft + tx,
    top: unpannedTop + ty,
    width: mediaBox.width * scale,
    height: mediaBox.height * scale,
  };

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

  const pillHeight = portrait ? LABEL_PILL_HEIGHT_PORTRAIT : LABEL_PILL_HEIGHT_LANDSCAPE;
  const charW = portrait ? 17.5 : 21.5;
  const safeLeft = portraitSafe ? portraitSafe.left : 56;
  const safeRight = portraitSafe ? portraitSafe.left + portraitSafe.width : layout.frame.width - safeLeft;
  const maxPillWidth = safeRight - safeLeft;
  const safeTop = portrait ? stageBox.top + 16 : stageBox.top;
  const safeBottom = portrait ? portraitBottom - 12 : layout.frame.height - 56;
  const maxTop = Math.max(safeTop, safeBottom - pillHeight);

  const landmarkBoxes = props.landmarks.map((landmark, idx) => {
    const {revealFrame, revealed} = timings[idx];
    const active = idx === activeIndex;
    const visible = revealed && !(progress > 0 && hasCueTiming && !active);

    const revealLocal = Math.max(0, rawFrame - revealFrame);
    const revealedOpacity =
      idx === 0 && revealFrame === props.shot.start_frame
        ? Number((0.94 + 0.06 * r5EaseOut(revealLocal / 9)).toFixed(3))
        : Number(r5EaseOut(revealLocal / 9).toFixed(3));
    const opacity = !visible ? 0 : revealedOpacity;

    const px = mediaBox.left + r5Clamp01(landmark.x) * mediaBox.width;
    const py = mediaBox.top + r5Clamp01(landmark.y) * mediaBox.height;
    const screenX = originX + (px - originX) * scale + tx;
    const screenY = originY + (py - originY) * scale + ty;

    const pillWidth = Math.min(
      maxPillWidth,
      Math.max(LABEL_PILL_WIDTH, Math.ceil(Array.from(landmark.label).length * charW + 96)),
    );
    const rawLeft = screenX - pillWidth / 2;
    const rawTop = screenY - pillHeight / 2;
    const left = Math.max(safeLeft, Math.min(rawLeft, safeRight - pillWidth));
    const top = Math.max(safeTop, Math.min(rawTop, maxTop));

    const anchorScreen = {
      x: clampRange(screenX, stageSafeBox.left, stageSafeBox.left + stageSafeBox.width),
      y: clampRange(screenY, stageSafeBox.top, stageSafeBox.top + stageSafeBox.height),
    };
    const box: Box = {left, top, width: pillWidth, height: pillHeight};

    return {
      id: landmark.id,
      label: landmark.label,
      claimIds: landmark.claimIds,
      dotColor: landmark.dotColor ?? R5_PALETTE.teal,
      box,
      anchorScreen,
      leaderStart: computeLeaderStart(box, anchorScreen),
      visible,
      active,
      opacity,
    };
  });

  placeLandmarksAvoidingStage(
    landmarkBoxes,
    stageBox,
    organScreenBox,
    orientationBadgeBoxes,
    {
      left: safeLeft,
      top: safeTop,
      right: safeRight,
      bottom: safeBottom,
    },
    pillHeight,
  );

  return {
    stageBox,
    stageSafeBox,
    mediaBox,
    organScreenBox,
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
  pairedPanels = null,
  pairedCaption = null,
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

  const effectiveOrientation: ZoomBodyOrientation =
    pairedPanels && pairedPanels.length >= 2 ? 'none' : bodyOrientation;

  const geom = computeZoomChainGeometry({
    shot,
    layout,
    assets,
    fromAnchor,
    toAnchor,
    landmarks,
    bodyOrientation: effectiveOrientation,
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
    padding: portrait ? '6px 16px' : '8px 20px',
    borderRadius: 999,
    backgroundColor: 'rgba(255, 255, 255, 0.96)',
    border: `2.5px solid ${R5_PALETTE.navy}`,
    fontSize: portrait ? 28 : 34,
    fontWeight: 800,
    color: R5_PALETTE.navy,
    whiteSpace: 'nowrap',
    zIndex: 5,
  };

  const hasPairedPanels = Boolean(pairedPanels && pairedPanels.length >= 2);

  if (hasPairedPanels && pairedPanels) {
    const stageWidth = portrait ? geom.stageBox.width : layout.frame.width - 128;
    const stageLeft = portrait ? geom.stageBox.left : 64;
    const stageTop = portrait ? geom.stageBox.top : 120;
    const stageHeight = portrait ? geom.stageBox.height : 872;
    return (
      <AbsoluteFill
        data-r5-component="ZoomChain"
        data-zoom-paired="true"
        data-shot-id={shot.id}
        data-layout={portrait ? '9:16' : '16:9'}
        data-from-tier={fromAnchor.tierId}
        data-to-tier={toAnchor.tierId}
        data-landmark-count={String(landmarks.length)}
        data-body-orientation="none"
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
            left: stageLeft,
            top: stageTop,
            width: stageWidth,
            height: stageHeight,
            borderRadius: 28,
            backgroundColor: R5_PALETTE.surface,
            border: `3.5px solid ${R5_PALETTE.border}`,
            boxShadow: '0 12px 28px rgba(18, 48, 74, 0.08)',
            padding: portrait ? 24 : 36,
            boxSizing: 'border-box',
            display: 'flex',
            flexDirection: 'column',
            gap: portrait ? 18 : 24,
            opacity: enterOpacity,
          }}
        >
          {pairedCaption ? (
            <div
              data-zoom-paired-caption="true"
              style={{
                fontSize: portrait ? 32 : 44,
                fontWeight: 800,
                color: R5_PALETTE.navy,
                textAlign: 'center',
                lineHeight: 1.2,
              }}
            >
              {pairedCaption}
            </div>
          ) : null}
          <div
            style={{
              flex: 1,
              minHeight: 0,
              display: 'grid',
              gridTemplateColumns: portrait ? '1fr' : `repeat(${pairedPanels.length}, 1fr)`,
              gridTemplateRows: portrait ? `repeat(${pairedPanels.length}, 1fr)` : '1fr',
              gap: portrait ? 18 : 28,
            }}
          >
            {pairedPanels.map((panel) => {
              const panelScale = panel.active ? r5Lerp(1.0, 1.05, r5Clamp01(localFrame / 24)) : 0.98;
              return (
                <div
                  key={panel.id}
                  data-zoom-paired-panel={panel.id}
                  data-paired-active={String(panel.active)}
                  style={{
                    position: 'relative',
                    borderRadius: 22,
                    border: `${panel.active ? 4 : 2.5}px solid ${panel.active ? R5_PALETTE.tealDark : R5_PALETTE.border}`,
                    backgroundColor: panel.active ? '#FFFFFF' : R5_PALETTE.surfaceSoft,
                    boxShadow: panel.active ? '0 12px 26px rgba(14, 110, 110, 0.16)' : 'none',
                    padding: portrait ? 16 : 24,
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    overflow: 'hidden',
                    opacity: panel.active ? 1 : 0.84,
                    boxSizing: 'border-box',
                  }}
                >
                  <div style={{flex: 1, width: '100%', minHeight: 0, display: 'flex', alignItems: 'center', justifyContent: 'center', overflow: 'hidden'}}>
                    <Img
                      src={staticFile(panel.assetPath)}
                      style={{
                        maxWidth: '92%',
                        maxHeight: '92%',
                        objectFit: 'contain',
                        transform: `scale(${panelScale.toFixed(4)})`,
                      }}
                    />
                  </div>
                  <div
                    data-paired-label={panel.id}
                    style={{
                      marginTop: 12,
                      padding: portrait ? '6px 24px' : '8px 30px',
                      borderRadius: 999,
                      backgroundColor: panel.active ? R5_PALETTE.tealDark : R5_PALETTE.navy,
                      color: '#FFFFFF',
                      fontSize: portrait ? 30 : 38,
                      fontWeight: 800,
                      whiteSpace: 'nowrap',
                    }}
                  >
                    {panel.label}
                  </div>
                </div>
              );
            })}
          </div>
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
  }

  return (
    <AbsoluteFill
      data-r5-component="ZoomChain"
      data-shot-id={shot.id}
      data-layout={portrait ? '9:16' : '16:9'}
      data-from-tier={fromAnchor.tierId}
      data-to-tier={toAnchor.tierId}
      data-landmark-count={String(landmarks.length)}
      data-body-orientation={effectiveOrientation}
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
                left: geom.mediaBox.left - geom.stageBox.left,
                top: geom.mediaBox.top - geom.stageBox.top,
                width: geom.mediaBox.width,
                height: geom.mediaBox.height,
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

        {effectiveOrientation === 'patient_right_on_screen_left' ? (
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
          {visibleLandmarks.map((item) => (
            <React.Fragment key={`${item.id}-leader`}>
              <line
                data-landmark-leader={item.id}
                x1={item.leaderStart.x}
                y1={item.leaderStart.y}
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
              gap: 12,
              padding: portrait ? '6px 16px' : '8px 22px',
              borderRadius: 999,
              backgroundColor: 'rgba(255, 255, 255, 0.97)',
              border: `3.5px solid ${R5_PALETTE.navy}`,
              boxShadow: '0 8px 20px rgba(18, 48, 74, 0.14)',
              fontSize: portrait ? 30 : 36,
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
