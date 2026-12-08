import React from 'react';
import {AbsoluteFill, OffthreadVideo, staticFile, useCurrentFrame, useVideoConfig} from 'remotion';
import {brand} from '../anatomy/palette';
import {Captions, shouldRenderCaptions} from '../components/Captions';
import {R5_PALETTE} from '../components/r5/ScaleChain';
import {localizeTierLabel} from '../components/r5/tierLabels';
import {FONT_FAMILY} from '../fonts';
import {SAFE_GAP, shortsCaptionSafeBox, useLayout, type Box, type FrameLayout} from '../layout';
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

export type Anatomy3DFlowHint = {
  readonly vessel: string;
  readonly particles: readonly string[];
  readonly frame?: number;
};

export type Anatomy3DSceneProps = Anatomy3DProps & {
  narration: string;
  words?: Scene['words'];
  durationInFrames?: number;
  template?: string;
  flows?: readonly Anatomy3DFlowHint[];
};

export type VisibleLabelItem = {
  readonly label: Anatomy3DLabel;
  readonly anchorPoint: readonly [number, number];
  readonly index: number;
  readonly preferLeft?: boolean;
};

export type Anatomy3DCameraMotion = {
  readonly scaleFactor: number;
  readonly translateX: number;
  readonly translateY: number;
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

export type Anatomy3DViewport = {
  readonly contentBox: Box;
  readonly videoBox: Box;
  readonly scale: number;
};

export type Anatomy3DCreditGeometry = Box & {
  readonly fontSize: number;
  readonly lines: number;
  readonly maxWidth: number;
};

export const ANATOMY3D_ZOOM_BAR_FONT_SIZE = {landscape: 34, portrait: 30} as const;
export const ANATOMY3D_LABEL_FONT_SIZE = {landscape: 36, portrait: 32} as const;
export const ANATOMY3D_LEGEND_FONT_SIZE = {landscape: 34, portrait: 34} as const;
export const ANATOMY3D_CREDIT_FONT_SIZE = {landscape: 34, portrait: 26} as const;

const PARTICLE_LEGEND_ENTRIES: Record<string, Anatomy3DLegendItem> = {
  glycerol: {color: '#D96B27', text: 'Glycerol'},
  lactate: {color: '#18A6A6', text: 'Lactate'},
  amino_acid: {color: '#7E4BA8', text: 'Axit amin'},
  glucose_new: {color: '#F4B942', text: 'Đường mới'},
  protein_chain: {color: '#2B7A78', text: 'Protein cơ'},
};

/**
 * Resolves the color legend items for 3D particle/molecule flows.
 * Uses explicit `legend` when provided; otherwise infers cleanly from `flows`, `template`,
 * or scene labels/anchors/narration (for S04 and S09 without modifying `storyboard.yaml`).
 */
export const resolveAnatomy3DLegend = ({
  legend,
  flows,
  template,
  labels,
  zoomChain,
  anchors,
  narration,
}: {
  legend?: readonly Anatomy3DLegendItem[];
  flows?: readonly Anatomy3DFlowHint[];
  template?: string;
  labels?: readonly Anatomy3DLabel[];
  zoomChain?: readonly string[];
  anchors?: ProjectedAnchors;
  narration?: string;
}): readonly Anatomy3DLegendItem[] => {
  if (legend && legend.length > 0) return legend;

  if (flows && flows.length > 0) {
    const keys: string[] = [];
    const seen = new Set<string>();
    const addKey = (k: string) => {
      if (!seen.has(k) && k in PARTICLE_LEGEND_ENTRIES) {
        seen.add(k);
        keys.push(k);
      }
    };
    for (const flow of flows) {
      for (const p of flow.particles) {
        addKey(p);
      }
    }
    if (template === 'organ_cutaway' || flows.some((f) => f.vessel.startsWith('renal_artery_'))) {
      addKey('glucose_new');
    }
    if (template === 'muscle_zoom' || flows.some((f) => f.vessel === 'brachial_artery')) {
      addKey('protein_chain');
    }
    if (keys.length > 0) return keys.map((k) => PARTICLE_LEGEND_ENTRIES[k]);
  }

  if (template === 'organ_cutaway') {
    return [
      PARTICLE_LEGEND_ENTRIES.glycerol,
      PARTICLE_LEGEND_ENTRIES.lactate,
      PARTICLE_LEGEND_ENTRIES.amino_acid,
      PARTICLE_LEGEND_ENTRIES.glucose_new,
    ];
  }
  if (template === 'muscle_zoom') {
    return [
      PARTICLE_LEGEND_ENTRIES.amino_acid,
      PARTICLE_LEGEND_ENTRIES.protein_chain,
    ];
  }

  const labelAnchors = new Set((labels ?? []).map((l) => l.anchor));
  const frameAnchorKeys = new Set(
    Object.values(anchors?.frames ?? {}).flatMap((m) => Object.keys(m)),
  );
  const hasAnchor = (k: string) => labelAnchors.has(k) || frameAnchorKeys.has(k);
  const tiers = new Set((zoomChain ?? []).map((t) => t.toLowerCase()));
  const text = (narration ?? '').toLowerCase();

  const isRenalCutawayFlow =
    (hasAnchor('renal_artery_left') || hasAnchor('renal_artery_right') || hasAnchor('kidney_cortex_l') || hasAnchor('kidney_cortex_r')) &&
    (tiers.has('vỏ thận') || /glycerol|lactate|đường mới/.test(text));
  if (isRenalCutawayFlow) {
    return [
      PARTICLE_LEGEND_ENTRIES.glycerol,
      PARTICLE_LEGEND_ENTRIES.lactate,
      PARTICLE_LEGEND_ENTRIES.amino_acid,
      PARTICLE_LEGEND_ENTRIES.glucose_new,
    ];
  }

  const isMuscleFascicleFlow =
    (hasAnchor('muscle_cut') || hasAnchor('amino_stream')) &&
    (tiers.has('bó sợi cơ') || tiers.has('bên trong cơ') || tiers.has('khối cơ') || /protein|axit amin/.test(text));
  if (isMuscleFascicleFlow) {
    return [
      PARTICLE_LEGEND_ENTRIES.amino_acid,
      PARTICLE_LEGEND_ENTRIES.protein_chain,
    ];
  }

  return [];
};

const MAX_SIMULTANEOUS_LABELS = 2;
const SAFE_MARGIN_RATIO = 0.05;
const PILL_HEIGHT_LANDSCAPE = 72;
const PILL_HEIGHT_PORTRAIT = 64;
const PILL_MIN_WIDTH = 180;
const PILL_MAX_WIDTH = 620;
const LABEL_OFFSET_X = 140;
const LABEL_OFFSET_Y = 48;
const LABEL_FADE_FRAMES = 6;
const ZOOM_BAR_GUARD_RIGHT_LANDSCAPE = 860;
const ZOOM_BAR_GUARD_BOTTOM_LANDSCAPE = 120;
const ZOOM_BAR_GUARD_BOTTOM_PORTRAIT = 184;
const MOTION_DRIFT_HZ = 0.1;
const MOTION_PAN_X_RATIO = 0.018;
const MOTION_PAN_Y_RATIO = 0.006;
const LANDSCAPE_REST_SCALE_RATIO = 1.04 / 1.08;
const PORTRAIT_LETTERBOX_END_SCALE = 1.03;
const PORTRAIT_NATIVE_START_SCALE = 1.04;
const PORTRAIT_NATIVE_END_SCALE = 1.07;

/**
 * Computes a subtle, bounded, deterministic floating-camera drift and gentle push-in
 * so 3D anatomy scenes stay visually alive even after the Blender camera settles,
 * without cropping the subject or exposing frame edges.
 */
export const computeAnatomy3DCameraMotion = (
  frame: number,
  totalFrames: number,
  fps: number,
  layout: FrameLayout,
  viewport: Anatomy3DViewport,
  canvasW: number,
  canvasH: number,
): Anatomy3DCameraMotion => {
  const safeFps = fps > 0 && Number.isFinite(fps) ? fps : 30;
  const progress = totalFrames > 1 ? clamp(frame / (totalFrames - 1), 0, 1) : 0;
  const timeSec = Math.max(0, frame) / safeFps;
  const phase = 2 * Math.PI * MOTION_DRIFT_HZ * timeSec;
  const portrait = layout.frame.width < layout.frame.height;

  let scaleFactor: number;
  if (!portrait) {
    // Landscape viewport base scale is 1.08x; sweep gently 1.04x -> 1.08x so peak zoom never exceeds baseline.
    scaleFactor = LANDSCAPE_REST_SCALE_RATIO + (1 - LANDSCAPE_REST_SCALE_RATIO) * progress;
  } else if (canvasW > canvasH) {
    // 16:9 3D clip inside 9:16 portrait already has ample horizontal bleed inside contentBox.
    scaleFactor = 1 + (PORTRAIT_LETTERBOX_END_SCALE - 1) * progress;
  } else {
    scaleFactor =
      PORTRAIT_NATIVE_START_SCALE +
      (PORTRAIT_NATIVE_END_SCALE - PORTRAIT_NATIVE_START_SCALE) * progress;
  }

  const translateX = layout.frame.width * MOTION_PAN_X_RATIO * Math.sin(phase);
  const translateY = viewport.contentBox.height * MOTION_PAN_Y_RATIO * Math.cos(phase);

  return {scaleFactor, translateX, translateY};
};

export const applyAnatomy3DCameraMotion = (
  viewport: Anatomy3DViewport,
  motion: Anatomy3DCameraMotion,
): Anatomy3DViewport => {
  const cx = viewport.videoBox.left + viewport.videoBox.width / 2;
  const cy = viewport.videoBox.top + viewport.videoBox.height / 2;
  const width = viewport.videoBox.width * motion.scaleFactor;
  const height = viewport.videoBox.height * motion.scaleFactor;
  return {
    contentBox: viewport.contentBox,
    videoBox: {
      left: cx - width / 2 + motion.translateX,
      top: cy - height / 2 + motion.translateY,
      width,
      height,
    },
    scale: viewport.scale * motion.scaleFactor,
  };
};

export const computeAnatomy3DZoomBarBox = (layout: FrameLayout): Box => {
  const portrait = layout.frame.width < layout.frame.height;
  return portrait
    ? {left: 48, top: 82, width: layout.frame.width - 96, height: 78}
    : {left: 48, top: 24, width: layout.frame.width - 96, height: 76};
};

/**
 * Computes the clipped content box and 3D video placement for both 16:9 and 9:16.
 * In 9:16 with a 16:9 3D source clip, enlarges the video to fill the portrait content box
 * so the 3D subject is prominent instead of letterboxed small inside empty space.
 */
export const computeAnatomy3DViewport = (
  layout: FrameLayout,
  canvasW: number,
  canvasH: number,
): Anatomy3DViewport => {
  const frameW = layout.frame.width;
  const frameH = layout.frame.height;
  const portrait = frameW < frameH;

  if (portrait) {
    const zoomBar = computeAnatomy3DZoomBarBox(layout);
    const contentTop = zoomBar.top + zoomBar.height + 20;
    const captionCeiling = shouldRenderCaptions(layout)
      ? shortsCaptionSafeBox(layout, false).top - SAFE_GAP
      : frameH - SAFE_GAP;
    const contentHeight = Math.max(400, captionCeiling - contentTop);
    const contentBox: Box = {
      left: 0,
      top: contentTop,
      width: frameW,
      height: contentHeight,
    };

    if (canvasW > canvasH) {
      const availableH = Math.max(320, contentHeight);
      const scale = Math.min(availableH / canvasH, (frameW * 1.55) / canvasW);
      const videoW = canvasW * scale;
      const videoH = canvasH * scale;
      return {
        contentBox,
        videoBox: {
          left: (frameW - videoW) / 2,
          top: contentTop + (availableH - videoH) / 2,
          width: videoW,
          height: videoH,
        },
        scale,
      };
    }

    const scale = Math.min(frameW / canvasW, frameH / canvasH);
    const videoW = canvasW * scale;
    const videoH = canvasH * scale;
    return {
      contentBox,
      videoBox: {
        left: (frameW - videoW) / 2,
        top: (frameH - videoH) / 2,
        width: videoW,
        height: videoH,
      },
      scale,
    };
  }

  const contentBox: Box = {left: 0, top: 0, width: frameW, height: frameH};
  const baseScale = Math.min(frameW / canvasW, frameH / canvasH);
  const scale = baseScale * 1.08;
  const videoW = canvasW * scale;
  const videoH = canvasH * scale;
  return {
    contentBox,
    videoBox: {
      left: (frameW - videoW) / 2,
      top: (frameH - videoH) / 2,
      width: videoW,
      height: videoH,
    },
    scale,
  };
};

export const computeAnatomy3DCreditBox = (
  layout: FrameLayout,
  credit: string,
): Anatomy3DCreditGeometry => {
  const portrait = layout.frame.width < layout.frame.height;
  const marginX = 48;
  const maxWidth = layout.frame.width - marginX * 2;
  const fontSize = portrait ? ANATOMY3D_CREDIT_FONT_SIZE.portrait : ANATOMY3D_CREDIT_FONT_SIZE.landscape;
  const padX = portrait ? 20 : 24;
  const padY = 10;
  const innerMaxW = Math.max(120, maxWidth - padX * 2);
  const charW = fontSize * 0.56;
  const textWidth = Array.from(credit.trim()).length * charW;
  const lines = Math.max(1, Math.ceil(textWidth / innerMaxW));
  const width = lines > 1 ? maxWidth : Math.min(maxWidth, Math.ceil(textWidth + padX * 2 + 8));
  const height = Math.round(lines * fontSize * 1.35 + padY * 2);
  const bottomEdge = shouldRenderCaptions(layout)
    ? shortsCaptionSafeBox(layout, false).top - SAFE_GAP
    : layout.frame.height - 48;
  const left = Math.round((layout.frame.width - width) / 2);
  const top = bottomEdge - height;
  return {left, top, width, height, fontSize, lines, maxWidth};
};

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

const estimatePillWidth = (text: string, portrait: boolean): number => {
  const charW = portrait ? 18.8 : 21.2;
  return clamp(Math.round(Array.from(text).length * charW + 88), PILL_MIN_WIDTH, PILL_MAX_WIDTH);
};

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
  const portrait = width < height;
  const marginX = Math.ceil(width * SAFE_MARGIN_RATIO);
  const marginY = Math.ceil(height * SAFE_MARGIN_RATIO);
  const minX = marginX;
  const minY = marginY;
  const safeBottom = maxBottomY !== undefined ? Math.min(height - marginY, maxBottomY) : height - marginY;
  const pillH = portrait ? PILL_HEIGHT_PORTRAIT : PILL_HEIGHT_LANDSCAPE;
  const zoomGuardRight = portrait ? width - marginX : ZOOM_BAR_GUARD_RIGHT_LANDSCAPE;
  const zoomGuardBottom = portrait ? ZOOM_BAR_GUARD_BOTTOM_PORTRAIT : ZOOM_BAR_GUARD_BOTTOM_LANDSCAPE;
  const labelOffsetX = portrait ? 88 : LABEL_OFFSET_X;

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
    const pillW = Math.min(
      estimatePillWidth(item.label.text, portrait),
      Math.max(PILL_MIN_WIDTH, width - marginX * 2),
    );
    const maxX = Math.max(minX, width - marginX - pillW);
    const maxY = Math.max(minY, safeBottom - pillH);

    const anchorX = clamp(item.anchorPoint[0], 0, width);
    const anchorY = clamp(item.anchorPoint[1], 0, height);

    // Offset away from the anchor into the cleaner horizontal side.
    // Prefer clamping on the chosen side if at least 24px of leader clearance remains
    // before flipping across the subject.
    const preferLeft = item.preferLeft ?? anchorX <= width * 0.5;
    const candLeft = anchorX - labelOffsetX - pillW;
    const candRight = anchorX + labelOffsetX;
    let x0: number;
    if (preferLeft) {
      if (candLeft >= minX) {
        x0 = candLeft;
      } else if (minX + pillW + 24 <= anchorX) {
        x0 = minX;
      } else {
        x0 = candRight;
      }
    } else if (candRight <= maxX) {
      x0 = candRight;
    } else if (anchorX + 24 <= maxX) {
      x0 = maxX;
    } else {
      x0 = candLeft;
    }
    x0 = clamp(x0, minX, maxX);

    let y0 = anchorY > height * 0.35
      ? anchorY - pillH / 2 - LABEL_OFFSET_Y
      : anchorY - pillH / 2 + LABEL_OFFSET_Y;
    y0 = clamp(y0, minY, maxY);

    // Avoid top-left zoom bar area when space allows.
    if (x0 < zoomGuardRight && y0 < zoomGuardBottom && zoomGuardBottom <= maxY) {
      y0 = zoomGuardBottom;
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
  credit: _credit,
  narration,
  words,
  durationInFrames,
  template,
  flows,
}) => {
  const frame = useCurrentFrame();
  const videoConfig = useVideoConfig();
  const layout = useLayout();
  const portrait = layout.frame.width < layout.frame.height;
  const hasCaptions = shouldRenderCaptions(layout);

  const canvasW = anchors.width || videoConfig.width || 1920;
  const canvasH = anchors.height || videoConfig.height || 1080;
  const frameW = layout.frame.width;
  const frameH = layout.frame.height;

  const baseViewport = computeAnatomy3DViewport(layout, canvasW, canvasH);
  const totalFrames = inferTotalFrames(durationInFrames, anchors, videoConfig.durationInFrames);
  const motion = computeAnatomy3DCameraMotion(
    frame,
    totalFrames,
    videoConfig.fps || anchors.fps || 30,
    layout,
    baseViewport,
    canvasW,
    canvasH,
  );
  const viewport = applyAnatomy3DCameraMotion(baseViewport, motion);
  const zoomBarBox = computeAnatomy3DZoomBarBox(layout);

  // projected_anchors.json uses 1-based string frame keys ("1", "2", ...).
  const frameAnchors = anchors.frames[String(frame + 1)];
  const activeTier = resolveActiveZoomTier(zoomChain, zoomSteps, frame);
  const visibleLabels = selectVisibleLabels(labels, frameAnchors, frame, MAX_SIMULTANEOUS_LABELS);
  const frameVisibleLabels: VisibleLabelItem[] = visibleLabels.map((item) => {
    const baseAnchorX = baseViewport.videoBox.left + item.anchorPoint[0] * baseViewport.scale;
    return {
      ...item,
      preferLeft: baseAnchorX <= frameW * 0.5,
      anchorPoint: [
        viewport.videoBox.left + item.anchorPoint[0] * viewport.scale,
        viewport.videoBox.top + item.anchorPoint[1] * viewport.scale,
      ] as const,
    };
  });

  const captionCeiling = hasCaptions
    ? shortsCaptionSafeBox(layout, false).top - SAFE_GAP
    : undefined;
  const maxLabelBottomY = captionCeiling;

  const labelBoxes = computeSafeLabelBoxes(frameVisibleLabels, frameW, frameH, frame, maxLabelBottomY);

  const safeMarginX = Math.ceil(frameW * SAFE_MARGIN_RATIO);
  const safeMarginY = Math.ceil(frameH * SAFE_MARGIN_RATIO);
  const captionClearBottom = hasCaptions
    ? frameH - (shortsCaptionSafeBox(layout, false).top - SAFE_GAP)
    : undefined;
  const legendLeft = safeMarginX;
  const legendBottom = captionClearBottom ?? safeMarginY;

  const resolvedLegend = resolveAnatomy3DLegend({
    legend,
    flows,
    template,
    labels,
    zoomChain,
    anchors,
    narration,
  });

  const labelFontSize = portrait ? ANATOMY3D_LABEL_FONT_SIZE.portrait : ANATOMY3D_LABEL_FONT_SIZE.landscape;
  const legendFontSize = portrait ? ANATOMY3D_LEGEND_FONT_SIZE.portrait : ANATOMY3D_LEGEND_FONT_SIZE.landscape;
  const zoomBarFontSize = portrait
    ? ANATOMY3D_ZOOM_BAR_FONT_SIZE.portrait
    : ANATOMY3D_ZOOM_BAR_FONT_SIZE.landscape;

  const borderStroke = hexToRgba(brand.navy, 0.18);
  const cardShadow = `0 6px 16px ${hexToRgba(brand.navy, 0.12)}`;

  return (
    <AbsoluteFill
      data-anatomy3d-scene="true"
      data-anatomy3d-frame={frame}
      data-layout={portrait ? '9:16' : '16:9'}
      style={{
        backgroundColor: brand.off_white,
        fontFamily: FONT_FAMILY,
        overflow: 'hidden',
      }}
    >
      <div
        data-anatomy3d-viewport="true"
        style={{
          position: 'absolute',
          left: viewport.contentBox.left,
          top: viewport.contentBox.top,
          width: viewport.contentBox.width,
          height: viewport.contentBox.height,
          overflow: 'hidden',
        }}
      >
        <div
          data-anatomy3d-motion-layer="true"
          data-motion-scale={motion.scaleFactor.toFixed(4)}
          data-motion-tx={motion.translateX.toFixed(2)}
          data-motion-ty={motion.translateY.toFixed(2)}
          style={{
            position: 'absolute',
            left: viewport.videoBox.left - viewport.contentBox.left,
            top: viewport.videoBox.top - viewport.contentBox.top,
            width: viewport.videoBox.width,
            height: viewport.videoBox.height,
          }}
        >
          <OffthreadVideo
            src={resolveClipSrc(clipSrc)}
            style={{width: '100%', height: '100%', objectFit: 'contain'}}
          />
        </div>
      </div>

      {/* Leader lines and pill labels in true screen pixel coordinates */}
      {labelBoxes.length > 0 ? (
        <svg
          data-anatomy3d-labels-layer="true"
          viewBox={`0 0 ${frameW} ${frameH}`}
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
            const dotX = box.x0 + 26;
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
                  stroke={hexToRgba(brand.off_white, 0.9)}
                  strokeWidth={6}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
                <polyline
                  data-anatomy3d-leader={box.label.anchor}
                  points={points}
                  fill="none"
                  stroke={hexToRgba(brand.navy, 0.85)}
                  strokeWidth={2.5}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
                <circle
                  cx={box.anchorX}
                  cy={box.anchorY}
                  r={6.5}
                  fill={dotColor}
                  stroke={brand.navy}
                  strokeWidth={2.5}
                />

                {/* White pill matching R5 legibility: navy border, left color dot, bold Be Vietnam Pro */}
                <rect
                  x={box.x0 + 2}
                  y={box.y0 + 3}
                  width={box.width}
                  height={box.height}
                  rx={radius}
                  ry={radius}
                  fill={hexToRgba(brand.navy, 0.12)}
                />
                <rect
                  x={box.x0}
                  y={box.y0}
                  width={box.width}
                  height={box.height}
                  rx={radius}
                  ry={radius}
                  fill="rgba(255, 255, 255, 0.96)"
                  stroke={R5_PALETTE.navy}
                  strokeWidth={2.5}
                />
                <circle cx={dotX} cy={centerY} r={8} fill={dotColor} />
                <text
                  x={box.x0 + 44}
                  y={centerY}
                  dominantBaseline="central"
                  fill={brand.navy}
                  fontFamily={FONT_FAMILY}
                  fontSize={labelFontSize}
                  fontWeight={700}
                >
                  {box.label.text}
                </text>
              </g>
            );
          })}
        </svg>
      ) : null}

      {/* Top-left R5-consistent scale tier bar */}
      {zoomChain.length > 0 ? (
        <div
          data-anatomy3d-zoom-bar="true"
          data-active-tier={activeTier}
          style={{
            position: 'absolute',
            top: zoomBarBox.top,
            left: zoomBarBox.left,
            maxWidth: zoomBarBox.width,
            minHeight: zoomBarBox.height,
            display: 'inline-flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            gap: portrait ? 6 : 8,
            padding: portrait ? '8px 18px' : '8px 22px',
            borderRadius: 999,
            backgroundColor: 'rgba(255, 255, 255, 0.94)',
            border: `2.5px solid ${R5_PALETTE.navy}`,
            boxShadow: cardShadow,
            fontFamily: FONT_FAMILY,
            fontSize: zoomBarFontSize,
            fontWeight: 800,
            boxSizing: 'border-box',
            pointerEvents: 'none',
          }}
        >
          {zoomChain.map((tier, idx) => {
            const isActive = tier === activeTier;
            const displayLabel = localizeTierLabel(tier);
            return (
              <React.Fragment key={tier}>
                {idx > 0 ? (
                  <span
                    aria-hidden="true"
                    style={{
                      color: R5_PALETTE.border,
                      fontSize: zoomBarFontSize,
                      fontWeight: 800,
                      lineHeight: 1,
                    }}
                  >
                    →
                  </span>
                ) : null}
                <span
                  data-zoom-tier={tier}
                  data-zoom-active={isActive ? 'true' : 'false'}
                  style={{
                    padding: portrait ? '6px 16px' : '6px 18px',
                    borderRadius: 999,
                    backgroundColor: isActive ? R5_PALETTE.tealDark : 'transparent',
                    color: isActive ? '#FFFFFF' : R5_PALETTE.muted,
                    fontSize: zoomBarFontSize,
                    fontWeight: 800,
                    lineHeight: 1.2,
                    whiteSpace: 'nowrap',
                  }}
                >
                  {displayLabel}
                </span>
              </React.Fragment>
            );
          })}
        </div>
      ) : null}

      {/* Bottom-left color legend card (auto-derived for S04/S09 flows when legend prop is omitted) */}
      {resolvedLegend.length > 0 ? (
        <div
          data-anatomy3d-legend="true"
          data-legend-left={legendLeft}
          data-legend-bottom={legendBottom}
          data-legend-font-size={legendFontSize}
          style={{
            position: 'absolute',
            left: legendLeft,
            bottom: legendBottom,
            maxWidth: frameW - safeMarginX * 2,
            display: 'flex',
            flexDirection: 'column',
            gap: 8,
            padding: '14px 20px',
            borderRadius: 14,
            backgroundColor: 'rgba(255, 255, 255, 0.96)',
            border: `2.5px solid ${R5_PALETTE.navy}`,
            boxShadow: cardShadow,
            pointerEvents: 'none',
          }}
        >
          {resolvedLegend.map((item) => (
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
                  width: 18,
                  height: 18,
                  borderRadius: '50%',
                  backgroundColor: item.color,
                  border: '1.5px solid rgba(30, 45, 61, 0.35)',
                  boxSizing: 'border-box',
                  flexShrink: 0,
                }}
              />
              <span
                style={{
                  color: brand.navy,
                  fontSize: legendFontSize,
                  fontWeight: 700,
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
