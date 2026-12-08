import React from 'react';
import {useCurrentFrame} from 'remotion';
import {
  resolveScaleChainDiagram,
  type R5MechanismDiagramId,
} from '../../anatomy/registry';
import {FONT_FAMILY} from '../../fonts';
import type {FormatProfile} from '../../format';
import {
  captionBox,
  LAYOUTS,
  SAFE_GAP,
  shortsCaptionSafeBox,
  type Box,
  type FrameLayout,
} from '../../layout';
import type {Anatomy, ResolvedR5Shot} from '../../types';
import {localizeTierLabel, resolveApprovedTierLabel} from './tierLabels';

/** Brand palette tokens required by R5 (navy, teal, yellow, warm off-white). */
export const R5_PALETTE = {
  navy: '#12304A',
  teal: '#18A6A6',
  tealDark: '#0E6E6E',
  yellow: '#F4B942',
  bg: '#F7F4EC',
  surface: '#FFFFFF',
  surfaceSoft: '#EFECE2',
  muted: '#33485C',
  border: '#CBD4DA',
  alert: '#C84B52',
} as const;

export const R5_FPS = 30;
export const D1_MAX_TEXT_SECONDS = 6;
export const R5_MAX_TAKEAWAY_WORDS = 8;
export const R5_MAX_LABEL_WORDS = 3;
export const R5_MAX_SIMULTANEOUS_LABELS = 2;

export type R5LayoutInput = FrameLayout | FormatProfile;

export type R5RevisionAsset = {
  id?: string;
  path: string;
  name?: string;
  author: string;
  repository?: string;
  license: string;
  license_url?: string | null;
  source_page?: string | null;
  role?: string | null;
  transformations?: string | null;
};

export type ScaleTier = {
  id: string;
  label: string;
};

export type ScaleChainProps = {
  shot: ResolvedR5Shot;
  layout: R5LayoutInput;
  assets?: readonly R5RevisionAsset[];
  tiers: readonly ScaleTier[];
  activeTierId?: string | null;
  anatomy?: Anatomy | null;
  diagramId?: R5MechanismDiagramId | null;
  frame?: number;
};

export type ScaleChainAnatomyState = {
  stageBox: Box;
  activeActionIndex: number;
  shotProgress: number;
  severity: number;
  cueProgress: Record<string, number> | undefined;
  visibleLabels: string[];
  activeLabelWindows: Array<{
    id: string;
    text: string;
    claimIds: readonly string[];
    startFrame?: number;
  }>;
  camera: {
    scale: number;
    tx: number;
    ty: number;
  };
};

export type ScaleChainGeometry = {
  box: Box;
  activeTierId: string | null;
  activeIndex: number;
  compacted: boolean;
  visibleTiers: Array<{
    id: string;
    label: string;
    index: number;
    active: boolean;
    visited: boolean;
  }>;
};

export const resolveR5Layout = (layout: R5LayoutInput): FrameLayout =>
  typeof layout === 'string' ? LAYOUTS[layout] : layout;

export const isPortraitLayout = (layout: FrameLayout): boolean =>
  layout.frame.width < layout.frame.height;

/** Reserved subtitle boxes in 9:16 portrait mode that R5 labels/cards must never overlap. */
export const r5PortraitCaptionZones = (layout: FrameLayout): Box[] => {
  if (!isPortraitLayout(layout)) {
    return [];
  }
  return [
    shortsCaptionSafeBox(layout, false),
    shortsCaptionSafeBox(layout, true),
    captionBox(layout),
  ];
};

/** Highest Y coordinate available above the 9:16 subtitle band (inclusive of SAFE_GAP). */
export const r5PortraitContentBottom = (layout: FrameLayout): number => {
  const zones = r5PortraitCaptionZones(layout);
  if (zones.length === 0) {
    return layout.frame.height - SAFE_GAP;
  }
  return Math.min(...zones.map((z) => z.top)) - SAFE_GAP;
};

export const r5Clamp01 = (value: number): number => Math.max(0, Math.min(1, value));
export const r5Lerp = (a: number, b: number, t: number): number => a + (b - a) * t;
export const r5EaseOut = (t: number): number => {
  const u = r5Clamp01(t);
  return 1 - (1 - u) ** 3;
};
export const r5EaseInOut = (t: number): number => {
  const u = r5Clamp01(t);
  return u < 0.5 ? 4 * u * u * u : 1 - (-2 * u + 2) ** 3 / 2;
};

export const computeScaleChainGeometry = (
  layoutInput: R5LayoutInput,
  tiers: readonly ScaleTier[],
  activeTierId: string | null,
): ScaleChainGeometry => {
  const layout = resolveR5Layout(layoutInput);
  const portrait = isPortraitLayout(layout);
  const approvedTiers: Array<{tier: ScaleTier; label: string}> = [];
  for (const tier of tiers) {
    const resolved = resolveApprovedTierLabel(tier.label);
    if (resolved) {
      approvedTiers.push({tier, label: resolved});
    }
  }

  const box: Box = portrait
    ? {left: 48, top: 82, width: layout.frame.width - 96, height: 78}
    : {left: 48, top: 24, width: layout.frame.width - 96, height: 76};

  if (approvedTiers.length === 0) {
    return {
      box,
      activeTierId: null,
      activeIndex: -1,
      compacted: false,
      visibleTiers: [],
    };
  }

  const activeIndex = activeTierId
    ? approvedTiers.findIndex((entry) => entry.tier.id === activeTierId)
    : -1;

  // In 9:16 portrait mode, compact long chains (> 4 tiers) or long Vietnamese label chains
  // around the active tier so viewers always see where they are without overflowing 984px width.
  const totalLabelChars = approvedTiers.reduce(
    (sum, entry) => sum + Array.from(entry.label).length,
    0,
  );
  const compacted =
    portrait && (approvedTiers.length > 4 || (approvedTiers.length > 2 && totalLabelChars > 34));
  let indices: number[];
  if (!compacted) {
    indices = approvedTiers.map((_, i) => i);
  } else {
    const center = activeIndex >= 0 ? activeIndex : 0;
    const start = Math.max(0, Math.min(center - 1, approvedTiers.length - 3));
    indices = [start, start + 1, start + 2].filter((i) => i >= 0 && i < approvedTiers.length);
  }

  const visibleTiers = indices.map((index) => {
    const entry = approvedTiers[index];
    return {
      id: entry.tier.id,
      label: entry.label,
      index,
      active: index === activeIndex,
      visited: activeIndex >= 0 && index < activeIndex,
    };
  });

  return {
    box,
    activeTierId: activeIndex >= 0 ? approvedTiers[activeIndex].tier.id : null,
    activeIndex,
    compacted,
    visibleTiers,
  };
};

export const computeScaleChainAnatomyState = (
  shot: ResolvedR5Shot,
  layoutInput: R5LayoutInput,
  anatomy: Anatomy,
  frame: number,
  diagramId?: R5MechanismDiagramId | null,
): ScaleChainAnatomyState => {
  const layout = resolveR5Layout(layoutInput);
  const portrait = isPortraitLayout(layout);
  const duration = Math.max(1, shot.end_frame - shot.start_frame);
  const localFrame = Math.max(0, Math.min(duration, frame - shot.start_frame));
  const shotProgress = r5Clamp01(localFrame / duration);

  const portraitBottom = r5PortraitContentBottom(layout);
  const stageBox: Box = portrait
    ? {
        left: 48,
        top: 172,
        width: layout.frame.width - 96,
        height: Math.max(480, portraitBottom - 172 - 16),
      }
    : {
        left: 64,
        top: 108,
        width: layout.frame.width - 128,
        height: layout.frame.height - 152,
      };

  const actions = shot.actions;
  let activeActionIndex = -1;
  if (actions.length > 0) {
    const exact = actions.findIndex((a) => frame >= a.start_frame && frame < a.end_frame);
    if (exact >= 0) {
      activeActionIndex = exact;
    } else if (frame < actions[0].start_frame) {
      activeActionIndex = 0;
    } else {
      let lastStarted = 0;
      for (let i = 0; i < actions.length; i++) {
        if (frame >= actions[i].start_frame) {
          lastStarted = i;
        }
      }
      activeActionIndex = lastStarted;
    }
  }

  const resolvedDiagram = resolveScaleChainDiagram(anatomy.subject, diagramId);
  const cueActions = resolvedDiagram.cueActions;
  const resolvedAnatomyCues = (anatomy.cues ?? []).filter((c) => c.start_frame !== undefined);
  let cueProgress: Record<string, number> | undefined;
  if (cueActions.length > 0) {
    const result: Record<string, number> = Object.fromEntries(cueActions.map((a) => [a, 0]));
    for (const cue of resolvedAnatomyCues) {
      const start = cue.start_frame!;
      const next = resolvedAnatomyCues
        .filter((other) => other.start_frame! > start)
        .reduce((end, other) => Math.min(end, other.start_frame!), shot.end_frame);
      const cueDur = Math.max(1, Math.min(45, next - start));
      result[cue.action] = Math.max(result[cue.action] ?? 0, r5Clamp01((frame - start) / cueDur));
    }

    if (actions.length > 0) {
      actions.forEach((action) => {
        const actionDur = Math.max(1, action.end_frame - action.start_frame);
        const progress = r5Clamp01((frame - action.start_frame) / actionDur);
        const target = cueActions.includes(action.change)
          ? action.change
          : cueActions.includes(action.outcome)
            ? action.outcome
            : null;
        if (target !== null) {
          result[target] = Math.max(result[target] ?? 0, progress);
        }
      });
    } else if (resolvedAnatomyCues.length === 0) {
      const seg = 1 / cueActions.length;
      cueActions.forEach((actionName, idx) => {
        result[actionName] = r5Clamp01((shotProgress - idx * seg) / seg);
      });
    }
    cueProgress = result;
  }

  const allLabelIds = Object.keys(resolvedDiagram.labels);
  let visibleLabels: string[] = [];
  if (allLabelIds.length > 0) {
    if (resolvedAnatomyCues.length > 0) {
      const startedCues = resolvedAnatomyCues.filter((c) => frame >= c.start_frame!).length;
      const count = Math.max(
        1,
        Math.min(
          allLabelIds.length,
          Math.ceil((Math.max(1, startedCues) / resolvedAnatomyCues.length) * allLabelIds.length),
        ),
      );
      visibleLabels = allLabelIds.slice(0, count);
    } else if (actions.length > 1) {
      const ratio = (activeActionIndex + 1) / actions.length;
      const count = Math.max(1, Math.min(allLabelIds.length, Math.ceil(ratio * allLabelIds.length)));
      visibleLabels = allLabelIds.slice(0, count);
    } else {
      const stepFrames = Math.min(105, Math.max(1, Math.floor(duration / allLabelIds.length)));
      const count = Math.min(allLabelIds.length, 1 + Math.floor(localFrame / stepFrames));
      visibleLabels = allLabelIds.slice(0, count);
    }
  }

  const labelWindows = shot.text_windows.filter((w) => w.kind === 'label');
  const sameWindowGroups = new Map<string, number[]>();
  labelWindows.forEach((w, idx) => {
    const key = `${w.start_frame}:${w.end_frame}`;
    const group = sameWindowGroups.get(key) ?? [];
    group.push(idx);
    sameWindowGroups.set(key, group);
  });

  const activeLabelWindows = labelWindows
    .map((w, idx) => {
      const key = `${w.start_frame}:${w.end_frame}`;
      const sameWindowGroup = sameWindowGroups.get(key)!;
      let revealStart = w.start_frame;
      if (sameWindowGroup.length >= 2) {
        const posInGroup = sameWindowGroup.indexOf(idx);
        const groupDur = Math.max(1, w.end_frame - w.start_frame);
        const stepFrames = Math.min(105, Math.max(1, Math.floor(groupDur / sameWindowGroup.length)));
        revealStart = w.start_frame + posInGroup * stepFrames;
      }
      return {
        id: `${shot.id}-label-${idx}`,
        text: w.text,
        claimIds: w.claim_ids,
        startFrame: revealStart,
        endFrame: w.end_frame,
      };
    })
    .filter((w) => frame >= w.startFrame && frame < w.endFrame)
    .slice(-R5_MAX_SIMULTANEOUS_LABELS)
    .map(({id, text, claimIds, startFrame}) => ({
      id,
      text,
      claimIds,
      startFrame,
    }));

  const severity = anatomy.state === 'normal' ? 0 : anatomy.severity;
  const cueBoost = activeActionIndex > 0 ? 0.025 * Math.min(activeActionIndex, 4) : 0;
  const scale = Number((1.0 + 0.07 * shotProgress + cueBoost).toFixed(4));
  const tx = Number(
    (
      r5Lerp(portrait ? -6 : -12, portrait ? 6 : 12, shotProgress) +
      (activeActionIndex >= 0 ? (activeActionIndex % 2 === 0 ? -4 : 4) : 0)
    ).toFixed(2),
  );
  const ty = Number(r5Lerp(5, -5, shotProgress).toFixed(2));

  return {
    stageBox,
    activeActionIndex,
    shotProgress,
    severity,
    cueProgress,
    visibleLabels,
    activeLabelWindows,
    camera: {scale, tx, ty},
  };
};

/**
 * Deterministic anatomical/conceptual scale chain bar ("A -> B -> C").
 * When `anatomy` is provided, renders the registered anatomy SVG diagram in the main stage
 * driven by `shot.actions` cues and overlays the scale chain bar at the top as a legend.
 * Tier labels come strictly from props; no organ-specific chain is hardcoded.
 */
export const ScaleChain: React.FC<ScaleChainProps> = ({
  shot,
  layout: layoutInput,
  tiers,
  activeTierId,
  anatomy = null,
  diagramId = null,
  frame,
}) => {
  const currentFrame = useCurrentFrame();
  const effectiveFrame = frame ?? currentFrame;
  const layout = resolveR5Layout(layoutInput);
  const portrait = isPortraitLayout(layout);

  if (tiers.length === 0 && !anatomy) {
    return null;
  }

  const resolvedActive = activeTierId !== undefined ? activeTierId : shot.tier;
  const geom = computeScaleChainGeometry(layout, tiers, resolvedActive);
  const localFrame = Math.max(0, effectiveFrame - shot.start_frame);
  const enterOpacity = 0.92 + 0.08 * r5EaseOut(localFrame / 10);

  const firstVisible = geom.visibleTiers[0]?.index ?? 0;
  const lastVisible = geom.visibleTiers[geom.visibleTiers.length - 1]?.index ?? -1;

  const tierBar = geom.visibleTiers.length > 0 ? (
    <div
      data-r5-component="ScaleChain"
      data-shot-id={shot.id}
      data-layout={portrait ? '9:16' : '16:9'}
      data-active-tier={geom.activeTierId ?? ''}
      data-compacted={String(geom.compacted)}
      aria-label="Thanh tầng phóng to"
      style={{
        position: 'absolute',
        left: geom.box.left,
        top: geom.box.top,
        maxWidth: geom.box.width,
        minHeight: geom.box.height,
        display: 'inline-flex',
        alignItems: 'center',
        gap: portrait ? 6 : 8,
        padding: portrait ? '8px 18px' : '8px 22px',
        borderRadius: 999,
        backgroundColor: 'rgba(255, 255, 255, 0.94)',
        border: `2.5px solid ${R5_PALETTE.navy}`,
        boxShadow: '0 6px 16px rgba(18, 48, 74, 0.12)',
        fontFamily: FONT_FAMILY,
        fontSize: portrait ? 30 : 34,
        fontWeight: 800,
        opacity: Number(enterOpacity.toFixed(3)),
        boxSizing: 'border-box',
        whiteSpace: 'nowrap',
        zIndex: 2,
      }}
    >
      {geom.compacted && firstVisible > 0 ? (
        <span style={{color: R5_PALETTE.muted, padding: '0 4px'}} aria-hidden="true">
          … →
        </span>
      ) : null}
      {geom.visibleTiers.map((tier, idx) => (
        <React.Fragment key={tier.id}>
          <span
            data-tier-id={tier.id}
            data-tier-active={String(tier.active)}
            style={{
              padding: portrait ? '6px 16px' : '6px 18px',
              borderRadius: 999,
              backgroundColor: tier.active ? R5_PALETTE.tealDark : 'transparent',
              color: tier.active
                ? '#FFFFFF'
                : tier.visited
                  ? R5_PALETTE.navy
                  : R5_PALETTE.muted,
            }}
          >
            {tier.label}
          </span>
          {idx < geom.visibleTiers.length - 1 ? (
            <span style={{color: R5_PALETTE.border}} aria-hidden="true">
              →
            </span>
          ) : null}
        </React.Fragment>
      ))}
      {geom.compacted && lastVisible < tiers.length - 1 ? (
        <span style={{color: R5_PALETTE.muted, padding: '0 4px'}} aria-hidden="true">
          → …
        </span>
      ) : null}
    </div>
  ) : null;

  const resolvedDiagram = anatomy ? resolveScaleChainDiagram(anatomy.subject, diagramId) : null;
  const Organ = resolvedDiagram?.Component;
  if (!anatomy || !Organ || !resolvedDiagram) {
    return tierBar;
  }

  const anatomyState = computeScaleChainAnatomyState(shot, layout, anatomy, effectiveFrame, diagramId);
  const hasCueDots = shot.actions.length > 1;
  const bottomCueClearance = hasCueDots ? (portrait ? 48 : 52) : 0;
  const diagramSize = Math.min(
    anatomyState.stageBox.width - 48,
    anatomyState.stageBox.height - (hasCueDots ? 104 : 56),
  );

  return (
    <div
      data-scalechain-container="true"
      style={{position: 'absolute', inset: 0, overflow: 'hidden'}}
    >
      <div
        data-scalechain-anatomy-stage="true"
        data-anatomy-subject={anatomy.subject}
        data-anatomy-diagram={resolvedDiagram.id}
        data-anatomy-state={anatomy.state}
        data-active-action-index={String(anatomyState.activeActionIndex)}
        data-shot-progress={anatomyState.shotProgress.toFixed(3)}
        style={{
          position: 'absolute',
          left: anatomyState.stageBox.left,
          top: anatomyState.stageBox.top,
          width: anatomyState.stageBox.width,
          height: anatomyState.stageBox.height,
          borderRadius: 28,
          backgroundColor: R5_PALETTE.surface,
          border: `2px solid ${R5_PALETTE.border}`,
          boxShadow: '0 14px 36px rgba(18, 48, 74, 0.08)',
          overflow: 'hidden',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          paddingBottom: bottomCueClearance,
          boxSizing: 'border-box',
          zIndex: 1,
        }}
      >
        <div
          data-scalechain-anatomy-camera="true"
          style={{
            width: diagramSize,
            height: diagramSize,
            transform: `translate(${anatomyState.camera.tx}px, ${anatomyState.camera.ty}px) scale(${anatomyState.camera.scale})`,
            transformOrigin: '50% 50%',
          }}
        >
          <Organ
            state={anatomy.state}
            severity={anatomyState.severity}
            lightBackground
            cueProgress={anatomyState.cueProgress}
            visibleLabels={anatomyState.visibleLabels}
          />
        </div>

        {anatomyState.activeLabelWindows.length > 0 ? (
          <div
            data-scalechain-labels="true"
            style={{
              position: 'absolute',
              left: 24,
              top: 24,
              display: 'flex',
              flexDirection: 'column',
              gap: 12,
              maxWidth: Math.min(560, anatomyState.stageBox.width - 48),
            }}
          >
            {anatomyState.activeLabelWindows.map((win, idx) => {
              const labelStart = win.startFrame ?? shot.start_frame;
              const labelAge = Math.max(0, effectiveFrame - labelStart);
              const fadeProgress = r5EaseOut(labelAge / 12);
              const pillOpacity = Number(
                (labelStart <= shot.start_frame
                  ? 0.9 + 0.1 * fadeProgress
                  : 0.2 + 0.8 * fadeProgress
                ).toFixed(3),
              );
              const isNewest = idx === anatomyState.activeLabelWindows.length - 1;
              const pulseProgress =
                isNewest && labelAge < 24 ? Math.sin((labelAge / 12) * Math.PI) : 0;
              const pillScale = Number((1 + 0.02 * Math.max(0, pulseProgress)).toFixed(4));
              return (
                <div
                  key={win.id}
                  data-scalechain-label={win.id}
                  data-claim-ids={win.claimIds.join(',')}
                  data-label-newest={String(isNewest)}
                  style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 12,
                    padding: '10px 22px',
                    borderRadius: 999,
                    backgroundColor: 'rgba(247, 244, 236, 0.96)',
                    border: `3px solid ${isNewest ? R5_PALETTE.tealDark : R5_PALETTE.navy}`,
                    boxShadow: isNewest
                      ? '0 8px 20px rgba(14, 110, 110, 0.24)'
                      : '0 6px 16px rgba(18, 48, 74, 0.12)',
                    fontFamily: FONT_FAMILY,
                    fontSize: portrait ? 32 : 36,
                    fontWeight: 800,
                    color: R5_PALETTE.navy,
                    opacity: pillOpacity,
                    transform: `scale(${pillScale})`,
                    transformOrigin: 'left center',
                  }}
                >
                  <span
                    style={{
                      width: 10,
                      height: 10,
                      borderRadius: 5,
                      backgroundColor: isNewest ? R5_PALETTE.yellow : R5_PALETTE.teal,
                      flexShrink: 0,
                    }}
                  />
                  <span>{win.text}</span>
                </div>
              );
            })}
          </div>
        ) : null}

        {shot.actions.length > 1 ? (
          <div
            data-scalechain-cue-steps="true"
            aria-hidden="true"
            style={{
              position: 'absolute',
              bottom: 18,
              left: '50%',
              transform: 'translateX(-50%)',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 10,
              padding: '6px 14px',
              borderRadius: 999,
              backgroundColor: 'rgba(247, 244, 236, 0.92)',
              border: `1.5px solid ${R5_PALETTE.border}`,
            }}
          >
            {shot.actions.map((_, idx) => {
              const active = idx === anatomyState.activeActionIndex;
              const visited = idx < anatomyState.activeActionIndex;
              return (
                <span
                  key={idx}
                  data-scalechain-cue-step={String(idx)}
                  data-cue-active={String(active)}
                  style={{
                    width: active ? 24 : 10,
                    height: 10,
                    borderRadius: 999,
                    backgroundColor: active
                      ? R5_PALETTE.teal
                      : visited
                        ? R5_PALETTE.navy
                        : R5_PALETTE.border,
                  }}
                />
              );
            })}
          </div>
        ) : null}
      </div>
      {tierBar}
    </div>
  );
};
