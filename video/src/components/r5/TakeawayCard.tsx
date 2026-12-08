import React from 'react';
import {Img, staticFile, useCurrentFrame} from 'remotion';
import {FONT_FAMILY} from '../../fonts';
import {boxesIntersect, SAFE_GAP, type Box} from '../../layout';
import type {MascotPose} from '../../style/pyhStyle';
import type {ResolvedR5Shot} from '../../types';
import {
  isPortraitLayout,
  R5_MAX_TAKEAWAY_WORDS,
  R5_PALETTE,
  r5EaseOut,
  r5PortraitContentBottom,
  resolveR5Layout,
  type R5LayoutInput,
  type R5RevisionAsset,
} from './ScaleChain';

export {R5_MAX_TAKEAWAY_WORDS};

export const R5_MAX_MASCOT_AREA_RATIO = 0.25;

const SAFE_RELATIVE_ASSET_PATH =
  /^(?!\.?\/?$)(?![A-Za-z]:)(?!\/)(?!.*\\)(?!.*(?:^|\/)\.\.(?:\/|$))[^\s:]+$/;

export const isValidRelativeAssetPath = (path: string | null | undefined): path is string =>
  typeof path === 'string' &&
  path.length > 0 &&
  path === path.trim() &&
  SAFE_RELATIVE_ASSET_PATH.test(path);

export type TakeawayMascotConfig = {
  assetPath: string;
  pose: MascotPose;
  side?: 'left' | 'right';
};

export type TakeawayStageVisual = {
  assetPath: string;
  alt?: string;
};

export type TakeawayCardProps = {
  shot: ResolvedR5Shot;
  layout: R5LayoutInput;
  assets: readonly R5RevisionAsset[];
  text: string;
  claimIds: readonly string[];
  tag?: string;
  accent?: string;
  mascot?: TakeawayMascotConfig | null;
  stageVisual?: TakeawayStageVisual | null;
  /** Optional close-up anatomy region that neither the takeaway card nor the mascot may overlap. */
  anatomyExclusionBox?: Box | null;
  frame?: number;
};

export type TakeawayGeometry = {
  cardBox: Box;
  placement: 'bottom' | 'top';
  stageVisualBox: Box | null;
  mascotBox: Box | null;
  mascotAreaRatio: number;
  wordCount: number;
};

export const countTakeawayWords = (text: string): number =>
  text
    .trim()
    .split(/\s+/)
    .filter(Boolean).length;

export const computeTakeawayGeometry = (
  layoutInput: R5LayoutInput,
  text: string,
  hasMascot: boolean,
  anatomyExclusionBox?: Box | null,
  mascotSide: 'left' | 'right' = 'right',
  hasStageVisual = false,
): TakeawayGeometry => {
  const layout = resolveR5Layout(layoutInput);
  const portrait = isPortraitLayout(layout);
  const frameArea = layout.frame.width * layout.frame.height;
  const wordCount = countTakeawayWords(text);
  const isStandalone = !hasStageVisual && !anatomyExclusionBox;

  const portraitBottom = r5PortraitContentBottom(layout);
  const topTop = portrait ? 168 : 36;

  let cardBox: Box;
  let placement: 'bottom' | 'top';

  const portraitStandaloneGap = 36;
  const portraitStandaloneMascotHeight = 360;

  if (isStandalone) {
    const cardWidth = portrait ? layout.frame.width - 96 : 1360;
    const cardHeight = portrait ? (hasMascot ? 300 : 340) : 188;
    const cardLeft = Math.round((layout.frame.width - cardWidth) / 2);
    const contentSpan = Math.max(0, portraitBottom - topTop);
    const portraitGroupHeight = hasMascot
      ? cardHeight + portraitStandaloneGap + portraitStandaloneMascotHeight
      : cardHeight;
    const cardTop = portrait
      ? Math.max(topTop, Math.round(topTop + Math.max(0, contentSpan - portraitGroupHeight) / 2))
      : Math.round(layout.frame.height * 0.36);
    cardBox = {left: cardLeft, top: cardTop, width: cardWidth, height: cardHeight};
    placement = 'top';
  } else {
    const cardWidth = portrait ? layout.frame.width - 96 : 1360;
    const cardHeight = portrait ? 116 : 112;
    const cardLeft = Math.round((layout.frame.width - cardWidth) / 2);
    const bottomTop = portrait
      ? portraitBottom - cardHeight - 16
      : layout.frame.height - cardHeight - 38;

    cardBox = {left: cardLeft, top: bottomTop, width: cardWidth, height: cardHeight};
    placement = 'bottom';

    if (anatomyExclusionBox && boxesIntersect(cardBox, anatomyExclusionBox)) {
      const topCandidate: Box = {left: cardLeft, top: topTop, width: cardWidth, height: cardHeight};
      if (!boxesIntersect(topCandidate, anatomyExclusionBox)) {
        cardBox = topCandidate;
        placement = 'top';
      }
    }
  }

  let mascotBox: Box | null = null;
  if (hasMascot) {
    const mascotHeight = portrait
      ? isStandalone
        ? portraitStandaloneMascotHeight
        : 220
      : isStandalone
        ? 320
        : 280;
    const mascotWidth = Math.round(mascotHeight * 0.72);
    const mascotTop = portrait
      ? isStandalone && cardBox.top + cardBox.height + portraitStandaloneGap + mascotHeight <= portraitBottom
        ? cardBox.top + cardBox.height + portraitStandaloneGap
        : Math.max(topTop, cardBox.top - mascotHeight - SAFE_GAP)
      : isStandalone
        ? Math.round(cardBox.top + (cardBox.height - mascotHeight) / 2)
        : layout.frame.height - mascotHeight - 24;

    const sideMargin = !portrait && isStandalone ? 48 : 36;
    const makeSideBox = (side: 'left' | 'right'): Box => ({
      left:
        portrait && isStandalone
          ? Math.round((layout.frame.width - mascotWidth) / 2)
          : side === 'right'
            ? layout.frame.width - mascotWidth - sideMargin
            : sideMargin,
      top: mascotTop,
      width: mascotWidth,
      height: mascotHeight,
    });

    const primary = makeSideBox(mascotSide);
    const alternate = makeSideBox(mascotSide === 'right' ? 'left' : 'right');

    const isSafe = (box: Box): boolean => {
      const areaOk = (box.width * box.height) / frameArea <= R5_MAX_MASCOT_AREA_RATIO;
      const anatomyOk = !anatomyExclusionBox || !boxesIntersect(box, anatomyExclusionBox);
      const captionOk = !portrait || box.top + box.height <= portraitBottom;
      return areaOk && anatomyOk && captionOk;
    };

    if (isSafe(primary)) {
      mascotBox = primary;
    } else if (isSafe(alternate)) {
      mascotBox = alternate;
    }
  }

  let stageVisualBox: Box | null = null;
  if (hasStageVisual) {
    if (portrait) {
      const stageLeft = 48;
      const stageWidth = layout.frame.width - 96;
      const candidate: Box =
        placement === 'bottom'
          ? {
              left: stageLeft,
              top: topTop,
              width: stageWidth,
              height: Math.max(280, (mascotBox ? mascotBox.top - 20 : cardBox.top - 24) - topTop),
            }
          : {
              left: stageLeft,
              top: cardBox.top + cardBox.height + 24,
              width: stageWidth,
              height: Math.max(280, portraitBottom - (cardBox.top + cardBox.height + 24) - 20),
            };
      if (
        candidate.top + candidate.height <= portraitBottom &&
        (!anatomyExclusionBox || !boxesIntersect(candidate, anatomyExclusionBox))
      ) {
        stageVisualBox = candidate;
      }
    } else {
      const stageWidth = 1440;
      const stageLeft = Math.round((layout.frame.width - stageWidth) / 2);
      const candidate: Box =
        placement === 'bottom'
          ? {
              left: stageLeft,
              top: 52,
              width: stageWidth,
              height: Math.max(360, cardBox.top - 52 - 32),
            }
          : {
              left: stageLeft,
              top: cardBox.top + cardBox.height + 28,
              width: stageWidth,
              height: Math.max(320, layout.frame.height - (cardBox.top + cardBox.height + 28) - 48),
            };
      if (!anatomyExclusionBox || !boxesIntersect(candidate, anatomyExclusionBox)) {
        stageVisualBox = candidate;
      }
    }
  }

  const mascotAreaRatio = mascotBox ? (mascotBox.width * mascotBox.height) / frameArea : 0;

  return {
    cardBox,
    placement,
    stageVisualBox,
    mascotBox,
    mascotAreaRatio,
    wordCount,
  };
};

/**
 * Concise takeaway card (<= R5_MAX_TAKEAWAY_WORDS) with optional stage visual and pinned mascot (<= 25% frame area).
 * Automatically avoids overlapping close-up anatomy and 9:16 portrait subtitle zones.
 */
export const TakeawayCard: React.FC<TakeawayCardProps> = ({
  shot,
  layout: layoutInput,
  text,
  claimIds,
  tag,
  accent = R5_PALETTE.yellow,
  mascot = null,
  stageVisual = null,
  anatomyExclusionBox = null,
  frame,
}) => {
  const currentFrame = useCurrentFrame();
  const effectiveFrame = frame ?? currentFrame;
  const layout = resolveR5Layout(layoutInput);
  const portrait = isPortraitLayout(layout);

  if (text.includes('\t')) {
    throw new Error(`TakeawayCard (${shot.id}) forbids tab layout`);
  }
  const wordCount = countTakeawayWords(text);
  if (wordCount === 0 || wordCount > R5_MAX_TAKEAWAY_WORDS) {
    throw new Error(
      `TakeawayCard (${shot.id}) requires 1..${R5_MAX_TAKEAWAY_WORDS} words, got ${wordCount}`,
    );
  }

  const hasValidMascot = Boolean(mascot && isValidRelativeAssetPath(mascot.assetPath));
  const hasValidStageVisual = Boolean(stageVisual && isValidRelativeAssetPath(stageVisual.assetPath));
  const isStandalone = !hasValidStageVisual && !anatomyExclusionBox;
  const geom = computeTakeawayGeometry(
    layout,
    text,
    hasValidMascot,
    anatomyExclusionBox,
    mascot?.side ?? 'right',
    hasValidStageVisual,
  );

  const localFrame = Math.max(0, effectiveFrame - shot.start_frame);
  const shotDuration = Math.max(1, shot.end_frame - shot.start_frame);
  const enterProgress = r5EaseOut(localFrame / 12);
  const opacity = Number((0.95 + 0.05 * enterProgress).toFixed(3));
  const scale = 0.98 + 0.02 * enterProgress;
  const shiftY = (1 - enterProgress) * (geom.placement === 'bottom' ? 12 : -12);
  const bob = Math.sin(localFrame * 0.14) * 3;
  const stageVisualScale = 1 + 0.03 * Math.min(1, localFrame / shotDuration);

  return (
    <div
      data-r5-component="TakeawayCard"
      data-shot-id={shot.id}
      data-layout={portrait ? '9:16' : '16:9'}
      data-word-count={String(geom.wordCount)}
      data-claim-ids={claimIds.join(',')}
      data-placement={geom.placement}
      data-mascot-area-ratio={geom.mascotAreaRatio.toFixed(4)}
      style={{position: 'absolute', inset: 0, pointerEvents: 'none'}}
    >
      {hasValidStageVisual && stageVisual && geom.stageVisualBox ? (
        <div
          data-takeaway-stage-visual="true"
          data-stage-visual-path={stageVisual.assetPath}
          style={{
            position: 'absolute',
            left: geom.stageVisualBox.left,
            top: geom.stageVisualBox.top,
            width: geom.stageVisualBox.width,
            height: geom.stageVisualBox.height,
            borderRadius: 24,
            overflow: 'hidden',
            backgroundColor: R5_PALETTE.surface,
            border: '2px solid rgba(18, 48, 74, 0.1)',
            boxShadow: '0 14px 36px rgba(18, 48, 74, 0.12)',
            opacity,
            boxSizing: 'border-box',
          }}
        >
          <Img
            src={staticFile(stageVisual.assetPath)}
            alt={stageVisual.alt ?? ''}
            style={{
              width: '100%',
              height: '100%',
              objectFit: 'contain',
              transform: `scale(${stageVisualScale.toFixed(4)})`,
              transformOrigin: '50% 50%',
            }}
          />
        </div>
      ) : null}

      <div
        data-takeaway-box="true"
        style={{
          position: 'absolute',
          left: geom.cardBox.left,
          top: geom.cardBox.top,
          width: geom.cardBox.width,
          minHeight: geom.cardBox.height,
          display: 'flex',
          flexDirection: isStandalone && portrait ? 'column' : 'row',
          alignItems: 'center',
          justifyContent: 'center',
          gap: isStandalone && portrait ? 24 : 16,
          backgroundColor: R5_PALETTE.navy,
          color: R5_PALETTE.bg,
          border: `4px solid ${accent}`,
          borderRadius: isStandalone && portrait ? 28 : 20,
          padding: isStandalone
            ? portrait
              ? '40px 44px'
              : '26px 42px'
            : portrait
              ? '14px 24px'
              : '16px 34px',
          boxShadow: '0 10px 26px rgba(18, 48, 74, 0.22)',
          fontFamily: FONT_FAMILY,
          fontSize: isStandalone ? (portrait ? 52 : 50) : portrait ? 38 : 44,
          fontWeight: 800,
          lineHeight: isStandalone && portrait ? 1.28 : 1.2,
          textAlign: isStandalone && portrait ? 'center' : 'left',
          opacity,
          transform: `translateY(${shiftY.toFixed(1)}px) scale(${scale.toFixed(3)})`,
          boxSizing: 'border-box',
        }}
      >
        {tag ? (
          <span
            style={{
              backgroundColor: accent,
              color: R5_PALETTE.navy,
              borderRadius: isStandalone && portrait ? 999 : 12,
              padding: isStandalone && portrait ? '8px 24px' : '6px 18px',
              fontSize: isStandalone && portrait ? 32 : portrait ? 30 : 34,
              fontWeight: 800,
              flexShrink: 0,
            }}
          >
            {tag}
          </span>
        ) : (
          <span
            style={{
              width: 16,
              height: 16,
              borderRadius: 8,
              backgroundColor: accent,
              flexShrink: 0,
            }}
          />
        )}
        <span>{text}</span>
      </div>

      {hasValidMascot && mascot && geom.mascotBox ? (
        <div
          data-takeaway-mascot="true"
          data-mascot-pose={mascot.pose}
          style={{
            position: 'absolute',
            left: geom.mascotBox.left,
            top: geom.mascotBox.top,
            width: geom.mascotBox.width,
            height: geom.mascotBox.height,
            opacity,
            transform: `translateY(${((1 - enterProgress) * 16 + bob).toFixed(1)}px)`,
            filter: 'drop-shadow(0 8px 18px rgba(18, 48, 74, 0.2))',
          }}
        >
          <Img
            src={staticFile(mascot.assetPath)}
            style={{width: '100%', height: '100%', objectFit: 'contain', objectPosition: 'bottom center'}}
          />
        </div>
      ) : null}
    </div>
  );
};
