import React from 'react';
import {AbsoluteFill, Img, staticFile, useCurrentFrame} from 'remotion';
import {IllustrationImg} from '../illustrationVariants';
import {Captions, shouldRenderCaptions} from '../Captions';
import {FONT_FAMILY} from '../../fonts';
import {shortsContentSafeBox, useLayout, type Box} from '../../layout';
import type {Scene} from '../../types';
import {formatDisplayText, isDuplicateOrNearDuplicateLine} from './displayText';
import {
  computePresentationPageBuildBeats,
  type PresentationPageBuildBeat,
  type PresentationPageFooter,
  type PresentationPageLineIconKind,
  type PresentationPageModel,
} from './presentationPages';
import {
  isPortraitLayout,
  R5_PALETTE,
  r5EaseOut,
  r5PortraitContentBottom,
  resolveR5Layout,
  type R5LayoutInput,
} from './ScaleChain';
import {isValidRelativeAssetPath} from './TakeawayCard';

import {
  estimatePresentationLinesHeight,
  getPresentationCardStyleMetrics,
  PRESENTATION_BUILD_BEAT_HOLD_FRAMES,
  PRESENTATION_BUILD_BEAT_RISE_FRAMES,
  PRESENTATION_BUILD_BEAT_SETTLE_FRAMES,
  PRESENTATION_BUILD_BEAT_TOTAL_FRAMES,
  PRESENTATION_LINE_REVEAL_FRAMES,
  PRESENTATION_MAX_STATIC_GAP_FRAMES,
  PRESENTATION_MIN_BODY_FONT_16X9,
  PRESENTATION_MIN_BODY_FONT_9X16,
  PRESENTATION_MIN_SECONDARY_FONT_16X9,
  PRESENTATION_MIN_TITLE_FONT_16X9,
  PRESENTATION_SPLIT_IMAGE_WIDTH_RATIO_16X9,
} from './presentationPageMetrics';

export {
  PRESENTATION_BUILD_BEAT_HOLD_FRAMES,
  PRESENTATION_BUILD_BEAT_RISE_FRAMES,
  PRESENTATION_BUILD_BEAT_SETTLE_FRAMES,
  PRESENTATION_BUILD_BEAT_TOTAL_FRAMES,
  PRESENTATION_LINE_REVEAL_FRAMES,
  PRESENTATION_MAX_STATIC_GAP_FRAMES,
  PRESENTATION_MIN_BODY_FONT_16X9,
  PRESENTATION_MIN_BODY_FONT_9X16,
  PRESENTATION_MIN_SECONDARY_FONT_16X9,
  PRESENTATION_MIN_TITLE_FONT_16X9,
  PRESENTATION_SPLIT_IMAGE_WIDTH_RATIO_16X9,
};

export type PresentationPageGeometry = {
  readonly portrait: boolean;
  readonly kickerBox: Box;
  readonly titleBox: Box;
  readonly dividerBox: Box;
  readonly splitImageBox: Box | null;
  readonly listBox: Box;
  readonly footerBox: Box | null;
  readonly mascotBox: Box | null;
  readonly kickerFontSize: number;
  readonly titleFontSize: number;
  readonly bodyFontSize: number;
  readonly footerBadgeFontSize: number;
  readonly footerTextFontSize: number;
  readonly itemGap: number;
};

/**
 * On 9:16 portrait clips with burned-in live subtitles, suppress the closing "Chốt" bar when it
 * merely repeats the spoken subtitle text verbatim so the viewer never reads the exact line twice.
 */
export const resolveEffectivePresentationFooter = (
  page: Pick<PresentationPageModel, 'takeawayFooter' | 'sceneSlices'>,
  portrait: boolean,
): PresentationPageFooter | null => {
  const footer = page.takeawayFooter;
  if (!footer) return null;
  if (!portrait) return footer;
  const matchingSlice = page.sceneSlices.find((s) => s.scene.id === footer.sceneId);
  if (
    matchingSlice &&
    isDuplicateOrNearDuplicateLine(footer.text, [matchingSlice.scene.narration])
  ) {
    return null;
  }
  return footer;
};

/**
 * Computes rock-steady fixed coordinates per page layoutKind so kicker, title, list container,
 * split illustration, and optional footer NEVER jump vertically between lines or pages.
 */
export const computePresentationPageGeometry = (
  layoutInput: R5LayoutInput,
  page: Pick<PresentationPageModel, 'layoutKind' | 'title' | 'lines' | 'mascotPath' | 'takeawayFooter' | 'sceneSlices'>,
): PresentationPageGeometry => {
  const layout = resolveR5Layout(layoutInput);
  const portrait = isPortraitLayout(layout);
  const isSplit = page.layoutKind === 'split';
  const lineCount = Math.max(1, page.lines.length);
  const effectiveFooter = resolveEffectivePresentationFooter(page, portrait);
  const hasFooter = Boolean(effectiveFooter);
  const titleChars = Array.from(page.title ?? '').length;

  if (portrait) {
    // FX.20 + FX.30: Keep 9:16 header, split illustration, cards, mascot, and footer strictly inside
    // the project's vertical safe zone (top >= 15% = 288px, left >= 60px, right >= SHORTS_RIGHT_SAFE_MARGIN = 148px,
    // bottom <= r5PortraitContentBottom).
    const safe = shortsContentSafeBox(layout);
    const contentBottom = r5PortraitContentBottom(layout);
    const footerHeight = hasFooter ? 92 : 0;
    const footerGap = hasFooter ? 16 : 0;
    const footerTop = contentBottom - footerHeight;
    const bodyBottom = hasFooter ? footerTop - footerGap : contentBottom - 8;

    const kickerBox: Box = {left: safe.left, top: safe.top, width: safe.width, height: 42};
    const titleBox: Box = {left: safe.left, top: safe.top + 48, width: safe.width, height: 126};
    const dividerBox: Box = {left: safe.left, top: safe.top + 180, width: safe.width, height: 4};
    const bodyTop = safe.top + 196;
    const availableBodyH = Math.max(360, bodyBottom - bodyTop);
    const hasPortraitMascot = isValidRelativeAssetPath(page.mascotPath);

    const cardMetrics = getPresentationCardStyleMetrics(true, page.layoutKind, lineCount);
    let splitImageBox: Box | null = null;
    let listBox: Box;
    let mascotBox: Box | null = null;

    if (hasPortraitMascot) {
      const estimatedListH = estimatePresentationLinesHeight(
        page.lines.map((l) => l.text),
        true,
        page.layoutKind,
        safe.width,
      );
      const mascotGap = 16;
      const maxMascotWidth = Math.min(280, Math.floor(layout.frame.width * 0.27)); // <= 28% clip-plan budget

      if (isSplit) {
        const preferredSplitH = hasFooter
          ? Math.min(250, Math.round(availableBodyH * 0.37))
          : Math.min(300, Math.round(availableBodyH * 0.39));
        const minSplitH = hasFooter ? 200 : 230;
        const roomWithPreferred =
          bodyBottom - (bodyTop + preferredSplitH + 16 + estimatedListH + mascotGap);
        const splitH =
          roomWithPreferred >= 160
            ? preferredSplitH
            : Math.max(
                minSplitH,
                Math.min(preferredSplitH, availableBodyH - estimatedListH - 16 - mascotGap - 160),
              );
        splitImageBox = {
          left: safe.left,
          top: bodyTop,
          width: safe.width,
          height: splitH,
        };
        const listTop = splitImageBox.top + splitImageBox.height + 16;
        const remainingForListAndMascot = Math.max(200, bodyBottom - listTop);
        const verticalMascotH = Math.min(
          260,
          remainingForListAndMascot - estimatedListH - mascotGap,
        );
        if (verticalMascotH >= 140) {
          const mascotWidth = Math.min(maxMascotWidth, Math.round(verticalMascotH * 0.76));
          const listHeight = Math.max(120, remainingForListAndMascot - verticalMascotH - mascotGap);
          listBox = {
            left: safe.left,
            top: listTop,
            width: safe.width,
            height: listHeight,
          };
          mascotBox = {
            left: safe.left + Math.round((safe.width - mascotWidth) / 2),
            top: bodyBottom - verticalMascotH,
            width: mascotWidth,
            height: verticalMascotH,
          };
        } else {
          const mascotWidth = 148;
          const mascotHeight = Math.min(200, remainingForListAndMascot);
          listBox = {
            left: safe.left,
            top: listTop,
            width: Math.max(400, safe.width - mascotWidth - 16),
            height: remainingForListAndMascot,
          };
          mascotBox = {
            left: safe.left + safe.width - mascotWidth,
            top: bodyBottom - mascotHeight,
            width: mascotWidth,
            height: mascotHeight,
          };
        }
      } else {
        const verticalMascotH = Math.min(360, availableBodyH - estimatedListH - 24);
        if (verticalMascotH >= 150) {
          const mascotWidth = Math.min(maxMascotWidth, Math.round(verticalMascotH * 0.76));
          const maxListH = availableBodyH - verticalMascotH - 24;
          const listHeight = Math.min(
            maxListH,
            Math.max(estimatedListH + 36, Math.round(maxListH * 0.55)),
          );
          const groupHeight = listHeight + 24 + verticalMascotH;
          const groupTop = bodyTop + Math.max(0, Math.round((availableBodyH - groupHeight) / 2));
          listBox = {
            left: safe.left,
            top: groupTop,
            width: safe.width,
            height: listHeight,
          };
          mascotBox = {
            left: safe.left + Math.round((safe.width - mascotWidth) / 2),
            top: listBox.top + listBox.height + 24,
            width: mascotWidth,
            height: verticalMascotH,
          };
        } else {
          const mascotWidth = 148;
          const mascotHeight = Math.min(200, availableBodyH);
          listBox = {
            left: safe.left,
            top: bodyTop,
            width: Math.max(400, safe.width - mascotWidth - 16),
            height: availableBodyH,
          };
          mascotBox = {
            left: safe.left + safe.width - mascotWidth,
            top: bodyBottom - mascotHeight,
            width: mascotWidth,
            height: mascotHeight,
          };
        }
      }
    } else {
      splitImageBox = isSplit
        ? {
            left: safe.left,
            top: bodyTop,
            width: safe.width,
            height: hasFooter
              ? Math.min(320, Math.round(availableBodyH * 0.44))
              : Math.min(370, Math.round(availableBodyH * 0.46)),
          }
        : null;

      const listTop = splitImageBox ? splitImageBox.top + splitImageBox.height + 16 : bodyTop;
      listBox = {
        left: safe.left,
        top: listTop,
        width: safe.width,
        height: Math.max(240, bodyBottom - listTop),
      };
    }

    return {
      portrait: true,
      kickerBox,
      titleBox,
      dividerBox,
      splitImageBox,
      listBox,
      footerBox: hasFooter
        ? {
            left: safe.left,
            top: footerTop,
            width: safe.width,
            height: footerHeight,
          }
        : null,
      mascotBox,
      kickerFontSize: PRESENTATION_MIN_SECONDARY_FONT_16X9,
      titleFontSize: titleChars > 52 ? 46 : 50,
      bodyFontSize: cardMetrics.bodyFontSize,
      footerBadgeFontSize: 28,
      footerTextFontSize: 34,
      itemGap: cardMetrics.itemGap,
    };
  }

  // 16:9 (1920x1080): bold high-fill layout (~85-90% of safe frame height) with zero Y-jump.
  const marginX = 64;
  const fullWidth = layout.frame.width - marginX * 2; // 1792px
  const kickerBox: Box = {left: marginX, top: 46, width: fullWidth, height: 52};
  const titleBox: Box = {left: marginX, top: 104, width: fullWidth, height: 142};
  const dividerBox: Box = {left: marginX, top: 256, width: fullWidth, height: 4};

  const footerHeight = 104;
  const footerBox: Box | null = hasFooter
    ? {
        left: marginX,
        top: 920,
        width: fullWidth,
        height: footerHeight,
      }
    : null;

  const bodyTop = 282;
  const bodyBottom = hasFooter ? 900 : 1012;
  const bodyHeight = bodyBottom - bodyTop; // 618px with footer, 730px without footer

  // Split image occupies ~45% frame width and nearly the full content height (zero white strips).
  const splitImgWidth = Math.round(layout.frame.width * PRESENTATION_SPLIT_IMAGE_WIDTH_RATIO_16X9); // 864px
  const splitImageBox: Box | null = isSplit
    ? {
        left: marginX,
        top: bodyTop,
        width: splitImgWidth,
        height: bodyHeight,
      }
    : null;

  const splitGap = 36;
  const listLeft = isSplit ? marginX + splitImgWidth + splitGap : marginX;
  const listWidth = isSplit ? layout.frame.width - marginX - listLeft : fullWidth;

  const listBox: Box = {
    left: listLeft,
    top: bodyTop,
    width: listWidth,
    height: bodyHeight,
  };

  // Typography >= 56px title, >= 48px body (even larger for 1-3 lines so sparse pages fill the stage cleanly).
  const titleFontSize = titleChars <= 52 ? 60 : PRESENTATION_MIN_TITLE_FONT_16X9;
  const cardMetrics = getPresentationCardStyleMetrics(false, page.layoutKind, lineCount);

  return {
    portrait: false,
    kickerBox,
    titleBox,
    dividerBox,
    splitImageBox,
    listBox,
    footerBox,
    mascotBox: null, // Never float mascot over empty list space; keep pages typography-first
    kickerFontSize: 36,
    titleFontSize,
    bodyFontSize: cardMetrics.bodyFontSize,
    footerBadgeFontSize: PRESENTATION_MIN_SECONDARY_FONT_16X9,
    footerTextFontSize: PRESENTATION_MIN_BODY_FONT_16X9,
    itemGap: cardMetrics.itemGap,
  };
};

const shiftWordsForPage = (
  page: PresentationPageModel,
): NonNullable<Scene['words']> => {
  const shifted: Array<{text: string; start_frame: number; end_frame: number}> = [];
  for (const slice of page.sceneSlices) {
    const words = slice.scene.words ?? [];
    const sliceOffset = slice.scene.start_frame - page.startFrame;
    for (const w of words) {
      const globalStart = slice.scene.start_frame + w.start_frame;
      const globalEnd = slice.scene.start_frame + w.end_frame;
      if (globalEnd <= slice.startFrame || globalStart >= slice.endFrame) continue;
      shifted.push({
        text: w.text,
        start_frame: Math.max(0, w.start_frame + sliceOffset),
        end_frame: Math.max(1, w.end_frame + sliceOffset),
      });
    }
  }
  return shifted;
};

export type PresentationPageProps = {
  readonly page: PresentationPageModel;
  readonly frame?: number; // optional global frame override for deterministic tests/stills
};

const PAGE_ENTER_FRAMES = 8; // 0.27s at 30fps (<= 0.4s)

export type PresentationBuildBeatEnvelope = {
  readonly active: boolean;
  readonly draw: number; // 0..1 progressive stroke/underline draw
  readonly intensity: number; // 0..1 rise -> hold -> settle
};

/**
 * Evaluates the smooth rise -> hold -> settle envelope of a 3D.54 structural build-up beat.
 */
export const evaluatePresentationBuildBeat = (
  globalFrame: number,
  beat: Pick<PresentationPageBuildBeat, 'startFrame'>,
  pageEndFrame: number,
): PresentationBuildBeatEnvelope => {
  const elapsed = globalFrame - beat.startFrame;
  if (
    elapsed < 0 ||
    elapsed >= PRESENTATION_BUILD_BEAT_TOTAL_FRAMES ||
    globalFrame >= pageEndFrame - 4
  ) {
    return {active: false, draw: 0, intensity: 0};
  }
  if (elapsed < PRESENTATION_BUILD_BEAT_RISE_FRAMES) {
    const t = r5EaseOut(elapsed / PRESENTATION_BUILD_BEAT_RISE_FRAMES);
    return {active: true, draw: t, intensity: t};
  }
  const settleStart = PRESENTATION_BUILD_BEAT_RISE_FRAMES + PRESENTATION_BUILD_BEAT_HOLD_FRAMES;
  if (elapsed <= settleStart) {
    return {active: true, draw: 1, intensity: 1};
  }
  const u = Math.max(
    0,
    Math.min(1, (elapsed - settleStart) / PRESENTATION_BUILD_BEAT_SETTLE_FRAMES),
  );
  const smooth = u * u * (3 - 2 * u);
  return {active: true, draw: 1, intensity: 1 - smooth};
};

const NeutralLineIcon: React.FC<{
  kind: PresentationPageLineIconKind;
  size: number;
  color?: string;
}> = ({kind, size, color}) => {
  const stroke = color ?? R5_PALETTE.tealDark;
  switch (kind) {
    case 'question':
      return (
        <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <path
            d="M9.5 9.2a2.7 2.7 0 0 1 5.2.9c0 1.8-2.7 2.3-2.7 4"
            stroke={stroke}
            strokeWidth={2.4}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <circle cx="12" cy="17.6" r="1.35" fill={stroke} />
        </svg>
      );
    case 'takeaway':
      return (
        <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <path
            d="M6.5 12.5 10.2 16.2 17.8 8.4"
            stroke={stroke}
            strokeWidth={2.6}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );
    case 'calendar':
      return (
        <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <rect x="4" y="6" width="16" height="14" rx="2.5" stroke={stroke} strokeWidth={2.2} />
          <path d="M8 4v4M16 4v4M4 10.5h16" stroke={stroke} strokeWidth={2.2} strokeLinecap="round" />
        </svg>
      );
    case 'metric':
      return (
        <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <path
            d="M6 18v-5M12 18V7M18 18v-8"
            stroke={stroke}
            strokeWidth={2.6}
            strokeLinecap="round"
          />
        </svg>
      );
    case 'checklist':
      return (
        <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <path
            d="M5.5 8.5 7.5 10.5 11 6.5M14 8.5h5M5.5 15.5 7.5 17.5 11 13.5M14 15.5h5"
            stroke={stroke}
            strokeWidth={2.2}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );
    default:
      return (
        <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <circle cx="12" cy="12" r="4.5" fill={stroke} />
        </svg>
      );
  }
};

type PresentationTitleGroup = {
  readonly title: string;
  readonly startFrame: number;
  readonly sceneIds: ReadonlySet<string>;
};

const resolvePresentationTitleGroups = (
  page: PresentationPageModel,
): PresentationTitleGroup[] => {
  if (page.sceneSlices.length === 0) {
    return [{title: page.title, startFrame: page.startFrame, sceneIds: new Set()}];
  }
  const groups: Array<{title: string; startFrame: number; sceneIds: Set<string>}> = [];
  for (const slice of page.sceneSlices) {
    const sliceTitle = formatDisplayText(slice.scene.on_screen_text);
    const hasOwnLines = page.lines.some((l) => l.sceneId === slice.scene.id);
    const isFooterOnlyTakeaway = Boolean(
      page.takeawayFooter &&
        page.takeawayFooter.sceneId === slice.scene.id &&
        !hasOwnLines &&
        (!sliceTitle || sliceTitle === page.takeawayFooter.text),
    );
    if (groups.length === 0) {
      groups.push({
        title: sliceTitle || page.title,
        startFrame: page.startFrame,
        sceneIds: new Set([slice.scene.id]),
      });
    } else if (
      sliceTitle &&
      !isFooterOnlyTakeaway &&
      sliceTitle !== groups[groups.length - 1].title
    ) {
      groups.push({
        title: sliceTitle,
        startFrame: slice.startFrame,
        sceneIds: new Set([slice.scene.id]),
      });
    } else {
      groups[groups.length - 1].sceneIds.add(slice.scene.id);
    }
  }
  return groups;
};

export const PresentationPage: React.FC<PresentationPageProps> = ({page, frame: frameOverride}) => {
  const layout = useLayout();
  const currentLocalFrame = useCurrentFrame();
  const pageDuration = Math.max(1, page.endFrame - page.startFrame);
  const localFrame =
    frameOverride !== undefined
      ? Math.max(0, Math.min(pageDuration, frameOverride - page.startFrame))
      : Math.max(0, Math.min(pageDuration, currentLocalFrame));
  const globalFrame = page.startFrame + localFrame;
  const enterT = r5EaseOut(localFrame / PAGE_ENTER_FRAMES);

  const exitFrames = 6;
  const framesToEnd = Math.max(0, pageDuration - 1 - localFrame);
  const exitT = framesToEnd < exitFrames ? r5EaseOut((framesToEnd + 1) / exitFrames) : 1;
  const pageOpacity = Number(Math.min(enterT, exitT).toFixed(4));

  const geom = computePresentationPageGeometry(layout, page);
  const effectiveFooter = resolveEffectivePresentationFooter(page, geom.portrait);

  const buildBeats = page.buildBeats ?? computePresentationPageBuildBeats(page, geom.portrait);
  let activeBeat: PresentationPageBuildBeat | null = null;
  let activeBeatState: PresentationBuildBeatEnvelope = {active: false, draw: 0, intensity: 0};
  for (const beat of buildBeats) {
    const state = evaluatePresentationBuildBeat(globalFrame, beat, page.endFrame);
    if (state.active && state.intensity > 0.001) {
      activeBeat = beat;
      activeBeatState = state;
      break;
    }
  }

  // FX2 (bác sĩ 2026-12-12, 1a): split illustrations no longer drift/zoom; they appear and stay still.

  const sceneStartById = new Map<string, number>();
  for (const slice of page.sceneSlices) {
    const existing = sceneStartById.get(slice.scene.id);
    if (existing === undefined || slice.startFrame < existing) {
      sceneStartById.set(slice.scene.id, slice.startFrame);
    }
  }

  const titleGroups = resolvePresentationTitleGroups(page);
  let activeTitleGroup = titleGroups[0];
  for (const grp of titleGroups) {
    if (globalFrame >= grp.startFrame) {
      activeTitleGroup = grp;
    }
  }
  const activeTitle = activeTitleGroup ? activeTitleGroup.title : page.title;
  const titleChangeFrame = activeTitleGroup ? activeTitleGroup.startFrame : page.startFrame;
  const titleOpacity =
    titleChangeFrame > page.startFrame
      ? Number(
          r5EaseOut((globalFrame - titleChangeFrame) / PRESENTATION_LINE_REVEAL_FRAMES).toFixed(4),
        )
      : 1;

  const indexedGroupLines = page.lines
    .map((line, originalIndex) => ({
      line,
      originalIndex,
      effectiveRevealFrame: Math.max(
        line.revealFrame,
        sceneStartById.get(line.sceneId) ?? page.startFrame,
      ),
    }))
    .filter(({line}) => !activeTitleGroup || activeTitleGroup.sceneIds.has(line.sceneId));

  const revealedCount = indexedGroupLines.filter(
    ({effectiveRevealFrame}) => globalFrame >= effectiveRevealFrame,
  ).length;

  const activeSlice =
    page.sceneSlices.find((s) => globalFrame >= s.startFrame && globalFrame < s.endFrame) ??
    page.sceneSlices[page.sceneSlices.length - 1];
  const activeSliceMascot = (activeSlice?.scene.visual_assets ?? []).find(
    (a) => a.role === 'mascot' && isValidRelativeAssetPath(a.path),
  );
  const effectiveMascotPath =
    activeSliceMascot?.path ??
    (page.sceneSlices.length <= 1 && isValidRelativeAssetPath(page.mascotPath)
      ? page.mascotPath
      : null);
  const effectiveMascotPose =
    activeSliceMascot?.pose ?? (effectiveMascotPath ? page.mascotPose : null);

  const footerMinFrame = effectiveFooter
    ? Math.max(
        effectiveFooter.revealFrame,
        sceneStartById.get(effectiveFooter.sceneId) ?? page.startFrame,
      )
    : Number.POSITIVE_INFINITY;
  const footerInActiveGroup = Boolean(
    effectiveFooter &&
      (!activeTitleGroup || activeTitleGroup.sceneIds.has(effectiveFooter.sceneId)),
  );
  const showFooter = Boolean(
    effectiveFooter &&
      geom.footerBox &&
      footerInActiveGroup &&
      globalFrame >= footerMinFrame,
  );
  const footerEnter =
    showFooter && effectiveFooter
      ? r5EaseOut((globalFrame - footerMinFrame) / PRESENTATION_LINE_REVEAL_FRAMES)
      : 0;

  const maxKeywords = geom.portrait ? 1 : 3;
  const keywordEntries = indexedGroupLines
    .filter(
      (entry): entry is typeof entry & {line: typeof entry.line & {keyword: string}} =>
        Boolean(entry.line.keyword),
    )
    .slice(0, maxKeywords);

  const lineCount = page.lines.length;
  const cardMetrics = getPresentationCardStyleMetrics(geom.portrait, page.layoutKind, lineCount);
  const {padY, padX, minCardHeight, iconSize, iconMarginLeft, cardInnerGap, borderPx, lineHeight} = cardMetrics;
  const estimatedListHeight = estimatePresentationLinesHeight(
    page.lines.map((l) => l.text),
    geom.portrait,
    page.layoutKind,
    geom.listBox.width,
  );
  const overflowRisk = estimatedListHeight > geom.listBox.height;

  const portraitCaptions = shouldRenderCaptions(layout);
  const shiftedWords = React.useMemo(
    () => (portraitCaptions ? shiftWordsForPage(page) : []),
    [portraitCaptions, page],
  );

  return (
    <AbsoluteFill
      data-r5-presentation-page={page.id}
      data-page-layout={page.layoutKind}
      data-r5-scene={activeSlice?.scene.id ?? ''}
      data-layout={geom.portrait ? '9:16' : '16:9'}
      data-revealed-count={revealedCount}
      data-has-footer={showFooter ? 'true' : 'false'}
      data-build-beat={activeBeat ? activeBeat.id : 'none'}
      style={{
        backgroundColor: R5_PALETTE.bg,
        fontFamily: FONT_FAMILY,
        overflow: 'hidden',
        opacity: pageOpacity,
      }}
    >
      {/* Fixed kicker badge + optional approved keyword badges that appear quietly with new ideas */}
      <div
        data-page-kicker="true"
        data-kicker-font-size={geom.kickerFontSize}
        style={{
          position: 'absolute',
          left: geom.kickerBox.left,
          top: geom.kickerBox.top,
          width: geom.kickerBox.width,
          height: geom.kickerBox.height,
          display: 'flex',
          alignItems: 'center',
          justifyContent: geom.portrait ? 'space-between' : 'flex-start',
          gap: geom.portrait ? 12 : 24,
        }}
      >
        <div style={{display: 'flex', alignItems: 'center', gap: 12, minWidth: 0, flexShrink: 0}}>
          <div
            style={{
              width: 10,
              height: 30,
              borderRadius: 5,
              backgroundColor: R5_PALETTE.tealDark,
              flexShrink: 0,
            }}
          />
          <span
            style={{
              fontSize: geom.kickerFontSize,
              fontWeight: 800,
              letterSpacing: 1.5,
              color: R5_PALETTE.tealDark,
              textTransform: 'uppercase',
              lineHeight: 1.12,
              whiteSpace: 'nowrap',
            }}
          >
            {page.kicker}
          </span>
        </div>
        {keywordEntries.length > 0 ? (
          <div
            data-page-keywords="true"
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: geom.portrait ? 'flex-end' : 'flex-start',
              gap: 10,
              overflow: 'hidden',
              flexShrink: 1,
            }}
          >
            {keywordEntries.map(({line: entry, effectiveRevealFrame}) => {
              const isShown = globalFrame >= effectiveRevealFrame;
              const kwOpacity = isShown
                ? Number(
                    r5EaseOut((globalFrame - effectiveRevealFrame) / PRESENTATION_LINE_REVEAL_FRAMES).toFixed(4),
                  )
                : 0;
              return (
                <span
                  key={`${entry.id}-kw`}
                  data-page-keyword={entry.keyword}
                  data-keyword-state={isShown ? 'revealed' : 'hidden'}
                  style={{
                    padding: geom.portrait ? '4px 14px' : '4px 18px',
                    borderRadius: 999,
                    backgroundColor: R5_PALETTE.surface,
                    border: `2px solid ${R5_PALETTE.border}`,
                    color: R5_PALETTE.navy,
                    fontSize: geom.portrait ? 26 : PRESENTATION_MIN_SECONDARY_FONT_16X9,
                    fontWeight: 700,
                    lineHeight: 1.12,
                    whiteSpace: 'nowrap',
                    opacity: kwOpacity,
                  }}
                >
                  {entry.keyword}
                </span>
              );
            })}
          </div>
        ) : null}
      </div>

      {/* Fixed bold Title header */}
      <div
        data-page-title="true"
        data-title-font-size={geom.titleFontSize}
        style={{
          position: 'absolute',
          left: geom.titleBox.left,
          top: geom.titleBox.top,
          width: geom.titleBox.width,
          height: geom.titleBox.height,
          display: 'flex',
          alignItems: 'center',
          overflow: 'hidden',
        }}
      >
        <div
          style={{
            fontSize: geom.titleFontSize,
            fontWeight: 800,
            lineHeight: 1.18,
            color: R5_PALETTE.navy,
            display: '-webkit-box',
            WebkitLineClamp: 2,
            WebkitBoxOrient: 'vertical',
            overflow: 'hidden',
            opacity: titleOpacity,
          }}
        >
          {activeTitle}
        </div>
      </div>

      {/* Static editorial divider (never a reading-progress bar) */}
      <div
        data-page-divider="true"
        style={{
          position: 'absolute',
          left: geom.dividerBox.left,
          top: geom.dividerBox.top,
          width: geom.dividerBox.width,
          height: geom.dividerBox.height,
          borderRadius: 999,
          backgroundColor: '#D9E1E5',
        }}
      />

      {/* Steady illustration panel on Split Pages (~45% frame width, warm seamless cream backdrop, no drift) */}
      {geom.splitImageBox && page.illustrationPath && isValidRelativeAssetPath(page.illustrationPath) ? (
        <div
          data-page-illustration="true"
          data-illustration-path={page.illustrationPath}
          style={{
            position: 'absolute',
            left: geom.splitImageBox.left,
            top: geom.splitImageBox.top,
            width: geom.splitImageBox.width,
            height: geom.splitImageBox.height,
            borderRadius: 26,
            backgroundColor: '#FDF7E5',
            border: '2px solid #E3DBC6',
            boxShadow: '0 12px 30px rgba(18, 48, 74, 0.08)',
            overflow: 'hidden',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 0,
            boxSizing: 'border-box',
          }}
        >
          <IllustrationImg
            path={page.illustrationPath}
            style={{
              width: '100%',
              height: '100%',
              objectFit: 'contain',
            }}
          />
        </div>
      ) : null}

      {/* Fixed list container: vertically centered when all cards fit, anchored top if overflowRisk so top/bottom never clip */}
      <div
        data-page-list="true"
        data-vertical-align={overflowRisk ? 'top' : 'center'}
        style={{
          position: 'absolute',
          left: geom.listBox.left,
          top: geom.listBox.top,
          width: geom.listBox.width,
          height: geom.listBox.height,
          display: 'flex',
          flexDirection: 'column',
          justifyContent: overflowRisk ? 'flex-start' : 'center',
          gap: geom.itemGap,
          overflow: 'hidden',
        }}
      >
        {indexedGroupLines.map(({line, originalIndex: idx, effectiveRevealFrame}) => {
          const isRevealed = globalFrame >= effectiveRevealFrame;
          const revealT = isRevealed
            ? r5EaseOut((globalFrame - effectiveRevealFrame) / PRESENTATION_LINE_REVEAL_FRAMES)
            : 0;
          const rowOpacity = isRevealed ? Number(revealT.toFixed(4)) : 0;
          const iconKind: PresentationPageLineIconKind =
            line.iconKind ?? (line.kind === 'question' ? 'question' : line.kind === 'takeaway' ? 'takeaway' : 'point');
          const lineBeatActive = Boolean(
            isRevealed &&
              activeBeat &&
              activeBeat.target === 'line' &&
              activeBeat.lineIndex === idx,
          );
          const beatIntensity = lineBeatActive ? activeBeatState.intensity : 0;
          const beatDraw = lineBeatActive ? activeBeatState.draw : 0;
          const useSecondaryAccent = Boolean(lineBeatActive && activeBeat && activeBeat.beatIndexInLine % 2 === 1);
          const frameStrokeColor = useSecondaryAccent ? R5_PALETTE.navy : R5_PALETTE.tealDark;
          const ruleAccentColor = useSecondaryAccent ? R5_PALETTE.tealDark : R5_PALETTE.teal;
          const iconInverted = lineBeatActive && beatIntensity >= 0.35;

          return (
            <div
              key={line.id}
              data-page-line-index={idx}
              data-line-scene-id={line.sceneId}
              data-line-state={isRevealed ? 'revealed' : 'hidden'}
              data-line-icon={iconKind}
              data-line-font-size={geom.bodyFontSize}
              style={{
                position: 'relative',
                display: 'flex',
                alignItems: 'center',
                gap: cardInnerGap,
                padding: `${padY}px ${padX}px`,
                minHeight: minCardHeight || undefined,
                borderRadius: 20,
                backgroundColor: R5_PALETTE.surface,
                border: `${borderPx}px solid ${R5_PALETTE.border}`,
                boxShadow: '0 3px 10px rgba(18, 48, 74, 0.05)',
                opacity: rowOpacity,
                overflow: 'hidden',
                flexShrink: 0,
                boxSizing: 'border-box',
              }}
            >
              {/* Uniform left editorial accent stripe (gently expands inward on a build-up beat, then settles) */}
              <div
                style={{
                  position: 'absolute',
                  left: 0,
                  top: 0,
                  bottom: 0,
                  width: lineBeatActive ? 8 + Math.round(8 * beatIntensity) : 8,
                  backgroundColor: lineBeatActive ? frameStrokeColor : R5_PALETTE.tealDark,
                }}
              />
              {/* 3D.54 structural idea build-up: progressive framing stroke + bottom rule + connector chevron (zero text highlight) */}
              {lineBeatActive ? (
                <>
                  <svg
                    data-line-build-frame="true"
                    width="100%"
                    height="100%"
                    aria-hidden="true"
                    style={{
                      position: 'absolute',
                      inset: 0,
                      pointerEvents: 'none',
                    }}
                  >
                    <rect
                      x="0"
                      y="0"
                      width="100%"
                      height="100%"
                      rx="18"
                      ry="18"
                      pathLength={100}
                      fill="none"
                      stroke={frameStrokeColor}
                      strokeWidth={12}
                      strokeDasharray="100"
                      strokeDashoffset={(100 * (1 - beatDraw)).toFixed(2)}
                      opacity={Number(beatIntensity.toFixed(4))}
                    />
                  </svg>
                  <div
                    data-line-build-underline="true"
                    style={{
                      position: 'absolute',
                      left: 10,
                      right: 10,
                      bottom: 0,
                      height: 6,
                      pointerEvents: 'none',
                      overflow: 'hidden',
                    }}
                  >
                    <div
                      style={{
                        width: `${(beatDraw * 100).toFixed(2)}%`,
                        height: '100%',
                        borderRadius: 999,
                        backgroundColor: ruleAccentColor,
                        opacity: Number(beatIntensity.toFixed(4)),
                      }}
                    />
                  </div>
                  {activeBeat?.cue === 'connector' ? (
                    <svg
                      data-line-build-connector="true"
                      width={20}
                      height={12}
                      viewBox="0 0 20 12"
                      fill="none"
                      aria-hidden="true"
                      style={{
                        position: 'absolute',
                        top: 9,
                        left: padX + iconMarginLeft + Math.round(iconSize / 2) - 10,
                        pointerEvents: 'none',
                        opacity: Number(beatIntensity.toFixed(4)),
                      }}
                    >
                      <path
                        d="M10 0v8M5 4.5 10 9.5 15 4.5"
                        stroke={frameStrokeColor}
                        strokeWidth={2.4}
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                    </svg>
                  ) : null}
                </>
              ) : null}
              {/* Uniform neutral SVG cue icon badge (rises softly with concentric halo on build-up beat, then settles) */}
              <div
                style={{
                  position: 'relative',
                  marginLeft: iconMarginLeft,
                  width: iconSize,
                  height: iconSize,
                  borderRadius: 999,
                  backgroundColor: iconInverted ? frameStrokeColor : R5_PALETTE.surfaceSoft,
                  color: iconInverted ? '#FFFFFF' : R5_PALETTE.tealDark,
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  flexShrink: 0,
                }}
              >
                {lineBeatActive ? (
                  <div
                    data-line-build-halo="true"
                    style={{
                      position: 'absolute',
                      inset: -5,
                      borderRadius: 999,
                      border: `3px solid ${ruleAccentColor}`,
                      opacity: Number((0.9 * beatIntensity).toFixed(4)),
                      transform: `scale(${(0.92 + 0.18 * beatIntensity).toFixed(4)})`,
                      pointerEvents: 'none',
                    }}
                  />
                ) : null}
                <NeutralLineIcon
                  kind={iconKind}
                  size={geom.portrait ? 22 : 24}
                  color={iconInverted ? '#FFFFFF' : R5_PALETTE.tealDark}
                />
              </div>
              <div
                style={{
                  fontSize: geom.bodyFontSize,
                  fontWeight: 700,
                  lineHeight,
                  color: R5_PALETTE.navy,
                  flex: 1,
                }}
              >
                {line.text}
              </div>
            </div>
          );
        })}
      </div>

      {/* 9:16 portrait mascot when declared in visual_assets (role="mascot"), strictly inside safe zone */}
      {geom.portrait && geom.mascotBox && effectiveMascotPath ? (
        <div
          data-page-mascot="true"
          data-mascot-path={effectiveMascotPath}
          data-mascot-pose={effectiveMascotPose ?? ''}
          style={{
            position: 'absolute',
            left: geom.mascotBox.left,
            top: geom.mascotBox.top,
            width: geom.mascotBox.width,
            height: geom.mascotBox.height,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            pointerEvents: 'none',
          }}
        >
          {page.layoutKind === 'list' ? (
            <div
              aria-hidden="true"
              style={{
                position: 'absolute',
                width: Math.round(Math.min(geom.mascotBox.width, geom.mascotBox.height) * 0.94),
                height: Math.round(Math.min(geom.mascotBox.width, geom.mascotBox.height) * 0.94),
                borderRadius: '50%',
                backgroundColor: 'rgba(24, 166, 166, 0.08)',
                border: '2.5px solid rgba(24, 166, 166, 0.18)',
              }}
            />
          ) : null}
          <Img
            aria-label="PYH mascot"
            src={staticFile(effectiveMascotPath)}
            style={{
              position: 'relative',
              width: '100%',
              height: '100%',
              objectFit: 'contain',
              objectPosition: 'bottom center',
              filter: 'drop-shadow(0 8px 18px rgba(18, 48, 74, 0.18))',
            }}
          />
        </div>
      ) : null}

      {/* At most ONE closing "Chốt" footer per page (suppressed on 9:16 if duplicating live subtitle) */}
      {effectiveFooter && geom.footerBox && showFooter ? (
        (() => {
          const footerBeatActive = Boolean(activeBeat && activeBeat.target === 'footer');
          const footerBeatIntensity = footerBeatActive ? activeBeatState.intensity : 0;
          const footerBeatDraw = footerBeatActive ? activeBeatState.draw : 0;
          return (
            <div
              data-page-footer="true"
              style={{
                position: 'absolute',
                left: geom.footerBox.left,
                top: geom.footerBox.top,
                width: geom.footerBox.width,
                height: geom.footerBox.height,
                borderRadius: 20,
                backgroundColor: '#FFFFFF',
                border: `2.5px solid ${R5_PALETTE.tealDark}`,
                boxShadow: '0 6px 18px rgba(14, 110, 110, 0.1)',
                padding: geom.portrait ? '0 18px' : '0 28px',
                boxSizing: 'border-box',
                display: 'flex',
                alignItems: 'center',
                gap: geom.portrait ? 14 : 22,
                opacity: Number(footerEnter.toFixed(4)),
                overflow: 'hidden',
              }}
            >
              {footerBeatActive ? (
                <>
                  <svg
                    data-footer-build-frame="true"
                    width="100%"
                    height="100%"
                    aria-hidden="true"
                    style={{position: 'absolute', inset: 0, pointerEvents: 'none'}}
                  >
                    <rect
                      x="0"
                      y="0"
                      width="100%"
                      height="100%"
                      rx="18"
                      ry="18"
                      pathLength={100}
                      fill="none"
                      stroke={R5_PALETTE.tealDark}
                      strokeWidth={12}
                      strokeDasharray="100"
                      strokeDashoffset={(100 * (1 - footerBeatDraw)).toFixed(2)}
                      opacity={Number(footerBeatIntensity.toFixed(4))}
                    />
                  </svg>
                  <div
                    data-footer-build-underline="true"
                    style={{
                      position: 'absolute',
                      left: 10,
                      right: 10,
                      bottom: 0,
                      height: 6,
                      pointerEvents: 'none',
                      overflow: 'hidden',
                    }}
                  >
                    <div
                      style={{
                        width: `${(footerBeatDraw * 100).toFixed(2)}%`,
                        height: '100%',
                        borderRadius: 999,
                        backgroundColor: R5_PALETTE.teal,
                        opacity: Number(footerBeatIntensity.toFixed(4)),
                      }}
                    />
                  </div>
                </>
              ) : null}
              <div
                style={{
                  padding: geom.portrait ? '8px 18px' : '10px 24px',
                  borderRadius: 999,
                  backgroundColor: R5_PALETTE.tealDark,
                  color: '#FFFFFF',
                  fontSize: geom.footerBadgeFontSize,
                  fontWeight: 800,
                  letterSpacing: 1,
                  textTransform: 'uppercase',
                  flexShrink: 0,
                }}
              >
                Chốt
              </div>
              <div
                style={{
                  fontSize: geom.footerTextFontSize,
                  fontWeight: 800,
                  color: R5_PALETTE.navy,
                  lineHeight: 1.18,
                  whiteSpace: geom.portrait ? 'normal' : 'nowrap',
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                  flex: 1,
                }}
              >
                {effectiveFooter.text}
              </div>
            </div>
          );
        })()
      ) : null}

      {/* 9:16 vertical clip burned-in captions synchronized across the whole page */}
      {portraitCaptions && activeSlice ? (
        <Captions
          variant="shorts"
          hasMascot={false}
          text={activeSlice.scene.narration}
          words={shiftedWords}
          durationInFrames={pageDuration}
        />
      ) : null}
    </AbsoluteFill>
  );
};
