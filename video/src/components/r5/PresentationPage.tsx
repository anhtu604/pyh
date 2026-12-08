import React from 'react';
import {AbsoluteFill, Img, staticFile, useCurrentFrame} from 'remotion';
import {Captions, shouldRenderCaptions} from '../Captions';
import {FONT_FAMILY} from '../../fonts';
import {useLayout, type Box} from '../../layout';
import type {Scene} from '../../types';
import {isDuplicateOrNearDuplicateLine} from './displayText';
import type {
  PresentationPageFooter,
  PresentationPageLineIconKind,
  PresentationPageModel,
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

export const PRESENTATION_MIN_TITLE_FONT_16X9 = 56;
export const PRESENTATION_MIN_BODY_FONT_16X9 = 48;
export const PRESENTATION_MIN_SECONDARY_FONT_16X9 = 34;
export const PRESENTATION_MIN_BODY_FONT_9X16 = 52;
export const PRESENTATION_SPLIT_IMAGE_WIDTH_RATIO_16X9 = 0.45;
export const PRESENTATION_LINE_REVEAL_FRAMES = 9; // 0.30s at 30fps (<= 0.4s)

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
    const paddingX = 44;
    const width = layout.frame.width - paddingX * 2; // 992px
    const contentBottom = r5PortraitContentBottom(layout);
    const footerHeight = hasFooter ? 92 : 0;
    const footerGap = hasFooter ? 16 : 0;
    const footerTop = contentBottom - footerHeight;
    const bodyBottom = hasFooter ? footerTop - footerGap : contentBottom - 8;

    const kickerBox: Box = {left: paddingX, top: 72, width, height: 46};
    const titleBox: Box = {left: paddingX, top: 124, width, height: 136};
    const dividerBox: Box = {left: paddingX, top: 268, width, height: 4};
    const bodyTop = 286;
    const availableBodyH = Math.max(420, bodyBottom - bodyTop);

    const splitImageBox: Box | null = isSplit
      ? {
          left: paddingX,
          top: bodyTop,
          width,
          height: hasFooter
            ? Math.min(440, Math.round(availableBodyH * 0.48))
            : Math.min(520, Math.round(availableBodyH * 0.53)),
        }
      : null;

    const listTop = splitImageBox ? splitImageBox.top + splitImageBox.height + 16 : bodyTop;
    const listBox: Box = {
      left: paddingX,
      top: listTop,
      width,
      height: Math.max(280, bodyBottom - listTop),
    };

    const bodyFontSize = isSplit
      ? PRESENTATION_MIN_BODY_FONT_9X16
      : lineCount <= 2
        ? 58
        : PRESENTATION_MIN_BODY_FONT_9X16;

    return {
      portrait: true,
      kickerBox,
      titleBox,
      dividerBox,
      splitImageBox,
      listBox,
      footerBox: hasFooter
        ? {
            left: paddingX,
            top: footerTop,
            width,
            height: footerHeight,
          }
        : null,
      mascotBox: null, // Never float mascot on 9:16
      kickerFontSize: PRESENTATION_MIN_SECONDARY_FONT_16X9,
      titleFontSize: titleChars > 56 ? 50 : 54,
      bodyFontSize,
      footerBadgeFontSize: 28,
      footerTextFontSize: 34,
      itemGap: lineCount >= 4 ? 12 : 18,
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
  const bodyFontSize = isSplit
    ? lineCount <= 2
      ? 54
      : lineCount === 3
        ? 50
        : PRESENTATION_MIN_BODY_FONT_16X9
    : lineCount <= 2
      ? 60
      : lineCount === 3
        ? 54
        : lineCount === 4
          ? 50
          : PRESENTATION_MIN_BODY_FONT_16X9;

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
    bodyFontSize,
    footerBadgeFontSize: PRESENTATION_MIN_SECONDARY_FONT_16X9,
    footerTextFontSize: PRESENTATION_MIN_BODY_FONT_16X9,
    itemGap: isSplit
      ? lineCount <= 2
        ? 28
        : lineCount === 3
          ? 20
          : 14
      : lineCount <= 2
        ? 32
        : lineCount === 3
          ? 24
          : lineCount === 4
            ? 16
            : 14,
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

const NeutralLineIcon: React.FC<{kind: PresentationPageLineIconKind; size: number}> = ({
  kind,
  size,
}) => {
  const stroke = R5_PALETTE.tealDark;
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

  const revealedCount = page.lines.filter((line) => globalFrame >= line.revealFrame).length;

  const activeSlice =
    page.sceneSlices.find((s) => globalFrame >= s.startFrame && globalFrame < s.endFrame) ??
    page.sceneSlices[page.sceneSlices.length - 1];

  const showFooter = Boolean(
    effectiveFooter &&
      geom.footerBox &&
      globalFrame >= effectiveFooter.revealFrame,
  );
  const footerEnter =
    showFooter && effectiveFooter
      ? r5EaseOut((globalFrame - effectiveFooter.revealFrame) / PRESENTATION_LINE_REVEAL_FRAMES)
      : 0;

  const maxKeywords = geom.portrait ? 1 : 3;
  const keywordEntries = page.lines
    .filter((line): line is typeof line & {keyword: string} => Boolean(line.keyword))
    .slice(0, maxKeywords);

  const lineCount = page.lines.length;
  const isSplit = page.layoutKind === 'split';
  const padY = geom.portrait
    ? lineCount <= 2
      ? 18
      : 12
    : isSplit
      ? lineCount <= 2
        ? 26
        : lineCount === 3
          ? 18
          : 11
      : lineCount <= 2
        ? 34
        : lineCount === 3
          ? 24
          : lineCount === 4
            ? 15
            : 11;
  const minCardHeight =
    !geom.portrait && !isSplit
      ? lineCount <= 2
        ? 164
        : lineCount === 3
          ? 124
          : 0
      : !geom.portrait && isSplit && lineCount <= 2
        ? 148
        : 0;
  const padX = geom.portrait ? 20 : 28;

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
            {keywordEntries.map((entry) => {
              const isShown = globalFrame >= entry.revealFrame;
              const kwOpacity = isShown
                ? Number(
                    r5EaseOut((globalFrame - entry.revealFrame) / PRESENTATION_LINE_REVEAL_FRAMES).toFixed(4),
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
          }}
        >
          {page.title}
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

      {/* Steady illustration panel on Split Pages (~45% frame width, warm seamless cream backdrop) */}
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
          <Img
            src={staticFile(page.illustrationPath)}
            style={{
              width: '100%',
              height: '100%',
              objectFit: 'contain',
            }}
          />
        </div>
      ) : null}

      {/* Vertically centered fixed list container (all lines laid out upfront so progressive reveal causes zero Y-shift) */}
      <div
        data-page-list="true"
        data-vertical-align="center"
        style={{
          position: 'absolute',
          left: geom.listBox.left,
          top: geom.listBox.top,
          width: geom.listBox.width,
          height: geom.listBox.height,
          display: 'flex',
          flexDirection: 'column',
          justifyContent: 'center',
          gap: geom.itemGap,
          overflow: 'hidden',
        }}
      >
        {page.lines.map((line, idx) => {
          const isRevealed = globalFrame >= line.revealFrame;
          const revealT = isRevealed
            ? r5EaseOut((globalFrame - line.revealFrame) / PRESENTATION_LINE_REVEAL_FRAMES)
            : 0;
          const rowOpacity = isRevealed ? Number(revealT.toFixed(4)) : 0;
          const iconKind: PresentationPageLineIconKind =
            line.iconKind ?? (line.kind === 'question' ? 'question' : line.kind === 'takeaway' ? 'takeaway' : 'point');

          return (
            <div
              key={line.id}
              data-page-line-index={idx}
              data-line-state={isRevealed ? 'revealed' : 'hidden'}
              data-line-icon={iconKind}
              data-line-font-size={geom.bodyFontSize}
              style={{
                position: 'relative',
                display: 'flex',
                alignItems: 'center',
                gap: geom.portrait ? 16 : 20,
                padding: `${padY}px ${padX}px`,
                minHeight: minCardHeight || undefined,
                borderRadius: 20,
                backgroundColor: R5_PALETTE.surface,
                border: `2px solid ${R5_PALETTE.border}`,
                boxShadow: '0 3px 10px rgba(18, 48, 74, 0.05)',
                opacity: rowOpacity,
                overflow: 'hidden',
                flexShrink: 0,
                boxSizing: 'border-box',
              }}
            >
              {/* Uniform left editorial accent stripe (identical on every line) */}
              <div
                style={{
                  position: 'absolute',
                  left: 0,
                  top: 0,
                  bottom: 0,
                  width: 8,
                  backgroundColor: R5_PALETTE.tealDark,
                }}
              />
              {/* Uniform neutral SVG cue icon badge */}
              <div
                style={{
                  marginLeft: 6,
                  width: geom.portrait ? 40 : 44,
                  height: geom.portrait ? 40 : 44,
                  borderRadius: 999,
                  backgroundColor: R5_PALETTE.surfaceSoft,
                  color: R5_PALETTE.tealDark,
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  flexShrink: 0,
                }}
              >
                <NeutralLineIcon kind={iconKind} size={geom.portrait ? 22 : 24} />
              </div>
              <div
                style={{
                  fontSize: geom.bodyFontSize,
                  fontWeight: 700,
                  lineHeight: 1.18,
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

      {/* At most ONE closing "Chốt" footer per page (suppressed on 9:16 if duplicating live subtitle) */}
      {effectiveFooter && geom.footerBox && showFooter ? (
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
          }}
        >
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
