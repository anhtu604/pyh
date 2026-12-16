import {LAYOUTS, shortsContentSafeBox, type FrameLayout} from '../../layout';
import {r5PortraitContentBottom} from './ScaleChain';

export const PRESENTATION_MIN_TITLE_FONT_16X9 = 56;
export const PRESENTATION_MIN_BODY_FONT_16X9 = 48;
export const PRESENTATION_MIN_SECONDARY_FONT_16X9 = 34;
export const PRESENTATION_MIN_BODY_FONT_9X16 = 52;
export const PRESENTATION_SPLIT_IMAGE_WIDTH_RATIO_16X9 = 0.45;
export const PRESENTATION_LINE_REVEAL_FRAMES = 9; // 0.30s at 30fps (<= 0.4s)

/**
 * 3D.54 build-up cadence constants, mirrored in Python motion_estimate.py.
 * FX2 (bác sĩ 2026-12-12, 1a): the renderer no longer inserts build-up beats to break long
 * holds. A held page longer than PRESENTATION_MAX_STATIC_GAP_FRAMES is only a video-gate
 * WARNING; new visual change happens only when narration introduces a new idea.
 * The beat envelope constants remain for explicitly supplied beats.
 */
export const PRESENTATION_MAX_STATIC_GAP_FRAMES = 135;
export const PRESENTATION_BUILD_BEAT_RISE_FRAMES = 9;
export const PRESENTATION_BUILD_BEAT_HOLD_FRAMES = 24;
export const PRESENTATION_BUILD_BEAT_SETTLE_FRAMES = 15;
export const PRESENTATION_BUILD_BEAT_TOTAL_FRAMES = 48;

export const PRESENTATION_CARD_LINE_HEIGHT = 1.18;
export const PRESENTATION_CARD_BORDER_PX = 2;
export const PRESENTATION_CARD_ICON_MARGIN_LEFT = 6;
export const PRESENTATION_CARD_ICON_SIZE_16X9 = 44;
export const PRESENTATION_CARD_ICON_SIZE_9X16 = 40;
export const PRESENTATION_CARD_INNER_GAP_16X9 = 20;
export const PRESENTATION_CARD_INNER_GAP_9X16 = 16;
export const PRESENTATION_CARD_PAD_X_16X9 = 28;
export const PRESENTATION_CARD_PAD_X_9X16 = 20;

/**
 * Conservative width safety factor for Be Vietnam Pro Bold/ExtraBold (700/800) with Vietnamese
 * diacritics so planned cards never wrap onto an unexpected extra line in Chromium.
 */
export const PRESENTATION_TEXT_WIDTH_SAFETY_FACTOR = 1.07;

export type PresentationCardStyleMetrics = {
  readonly bodyFontSize: number;
  readonly itemGap: number;
  readonly padY: number;
  readonly padX: number;
  readonly minCardHeight: number;
  readonly iconSize: number;
  readonly iconMarginLeft: number;
  readonly cardInnerGap: number;
  readonly borderPx: number;
  readonly lineHeight: number;
};

export type PresentationListBoxDimensions = {
  readonly width: number;
  readonly height: number;
};

/**
 * Shared card layout & typography metrics used identically by PresentationPage.tsx (renderer)
 * and presentationPages.ts (planner). Never shrinks fonts below the approved minimums.
 */
export const getPresentationCardStyleMetrics = (
  portrait: boolean,
  layoutKind: 'list' | 'split',
  lineCountInput: number,
): PresentationCardStyleMetrics => {
  const lineCount = Math.max(1, lineCountInput);
  const isSplit = layoutKind === 'split';

  if (portrait) {
    const bodyFontSize = isSplit
      ? PRESENTATION_MIN_BODY_FONT_9X16
      : lineCount <= 2
        ? 58
        : PRESENTATION_MIN_BODY_FONT_9X16;
    const itemGap = lineCount >= 4 ? 12 : 18;
    const padY = lineCount <= 2 ? 18 : 12;
    return {
      bodyFontSize,
      itemGap,
      padY,
      padX: PRESENTATION_CARD_PAD_X_9X16,
      minCardHeight: 0,
      iconSize: PRESENTATION_CARD_ICON_SIZE_9X16,
      iconMarginLeft: PRESENTATION_CARD_ICON_MARGIN_LEFT,
      cardInnerGap: PRESENTATION_CARD_INNER_GAP_9X16,
      borderPx: PRESENTATION_CARD_BORDER_PX,
      lineHeight: PRESENTATION_CARD_LINE_HEIGHT,
    };
  }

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

  const itemGap = isSplit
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
          : 14;

  const padY = isSplit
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

  const minCardHeight = !isSplit
    ? lineCount <= 2
      ? 164
      : lineCount === 3
        ? 124
        : 0
    : lineCount <= 2
      ? 148
      : 0;

  return {
    bodyFontSize,
    itemGap,
    padY,
    padX: PRESENTATION_CARD_PAD_X_16X9,
    minCardHeight,
    iconSize: PRESENTATION_CARD_ICON_SIZE_16X9,
    iconMarginLeft: PRESENTATION_CARD_ICON_MARGIN_LEFT,
    cardInnerGap: PRESENTATION_CARD_INNER_GAP_16X9,
    borderPx: PRESENTATION_CARD_BORDER_PX,
    lineHeight: PRESENTATION_CARD_LINE_HEIGHT,
  };
};

/**
 * Exact visible listBox width & height matching computePresentationPageGeometry.
 */
export const getPresentationListBoxDimensions = (
  portrait: boolean,
  layoutKind: 'list' | 'split',
  hasFooter: boolean,
  layoutOverride?: FrameLayout,
): PresentationListBoxDimensions => {
  const layout = layoutOverride ?? (portrait ? LAYOUTS.vertical_clip : LAYOUTS.youtube_long);
  const isSplit = layoutKind === 'split';

  if (portrait) {
    const safe = shortsContentSafeBox(layout);
    const contentBottom = r5PortraitContentBottom(layout);
    const footerHeight = hasFooter ? 92 : 0;
    const footerGap = hasFooter ? 16 : 0;
    const footerTop = contentBottom - footerHeight;
    const bodyBottom = hasFooter ? footerTop - footerGap : contentBottom - 8;
    const bodyTop = safe.top + 196;
    const availableBodyH = Math.max(360, bodyBottom - bodyTop);
    const splitImageH = isSplit
      ? hasFooter
        ? Math.min(320, Math.round(availableBodyH * 0.44))
        : Math.min(370, Math.round(availableBodyH * 0.46))
      : 0;
    const listTop = isSplit ? bodyTop + splitImageH + 16 : bodyTop;
    return {
      width: safe.width,
      height: Math.max(240, bodyBottom - listTop),
    };
  }

  const marginX = 64;
  const fullWidth = layout.frame.width - marginX * 2; // 1792px
  const splitImgWidth = Math.round(layout.frame.width * PRESENTATION_SPLIT_IMAGE_WIDTH_RATIO_16X9); // 864px
  const splitGap = 36;
  const listLeft = isSplit ? marginX + splitImgWidth + splitGap : marginX;
  const width = isSplit ? layout.frame.width - marginX - listLeft : fullWidth; // 892px split / 1792px list
  const bodyTop = 282;
  const bodyBottom = hasFooter ? 900 : 1012;
  return {
    width,
    height: bodyBottom - bodyTop, // 618px with footer / 730px without footer
  };
};

/**
 * Estimates character advance width ratio (relative to fontSize) for Be Vietnam Pro ExtraBold.
 */
const charWidthRatio = (ch: string): number => {
  if (ch === ' ') return 0.28;
  if (".,:;!'|iIlíìỉĩịÍÌỈĨỊ".includes(ch)) return 0.34;
  if ("jtfr1()[]/-–".includes(ch)) return 0.44;
  if ("mwMW@%—".includes(ch)) return 0.88;
  if (/[A-ZÀÁẢÃẠĂẮẰẲẴẶÂẤẦẨẪẬĐÈÉẺẼẸÊẾỀỂỄỆÌÍỈĨỊÒÓỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢÙÚỦŨỤƯỨỪỬỮỰỲÝỶỸỴ]/.test(ch)) {
    return 0.72;
  }
  if (/[0-9]/.test(ch)) return 0.62;
  return 0.60;
};

const measureWordWidthPx = (word: string, fontSizePx: number): number => {
  let ratioSum = 0;
  for (const ch of Array.from(word)) {
    ratioSum += charWidthRatio(ch);
  }
  return ratioSum * fontSizePx * PRESENTATION_TEXT_WIDTH_SAFETY_FACTOR;
};

/**
 * Simulates CSS word wrapping (`overflow-wrap: break-word`) inside `availableWidthPx`.
 */
export const estimateWrappedLineCount = (
  text: string,
  availableWidthPx: number,
  fontSizePx: number,
): number => {
  const cleaned = text.replace(/\s+/g, ' ').trim();
  if (!cleaned) return 1;
  const maxW = Math.max(fontSizePx * 2, availableWidthPx);
  const spaceW = 0.28 * fontSizePx * PRESENTATION_TEXT_WIDTH_SAFETY_FACTOR;
  const words = cleaned.split(' ');

  let lines = 1;
  let currentW = 0;

  for (const word of words) {
    const wordW = measureWordWidthPx(word, fontSizePx);
    if (currentW === 0) {
      if (wordW <= maxW) {
        currentW = wordW;
      } else {
        const extraLines = Math.ceil(wordW / maxW);
        lines += extraLines - 1;
        currentW = wordW - (extraLines - 1) * maxW;
      }
      continue;
    }

    if (currentW + spaceW + wordW <= maxW) {
      currentW += spaceW + wordW;
    } else {
      lines += 1;
      if (wordW <= maxW) {
        currentW = wordW;
      } else {
        const extraLines = Math.ceil(wordW / maxW);
        lines += extraLines - 1;
        currentW = wordW - (extraLines - 1) * maxW;
      }
    }
  }

  return Math.max(1, lines);
};

export const getPresentationCardTextWidth = (
  listWidthPx: number,
  metrics: PresentationCardStyleMetrics,
): number =>
  Math.max(
    120,
    listWidthPx -
      metrics.padX * 2 -
      metrics.borderPx * 2 -
      metrics.iconMarginLeft -
      metrics.iconSize -
      metrics.cardInnerGap,
  );

export const estimatePresentationCardHeight = (
  text: string,
  listWidthPx: number,
  metrics: PresentationCardStyleMetrics,
): number => {
  const textWidthPx = getPresentationCardTextWidth(listWidthPx, metrics);
  const wrappedLines = estimateWrappedLineCount(text, textWidthPx, metrics.bodyFontSize);
  const textHeight = Math.ceil(wrappedLines * metrics.bodyFontSize * metrics.lineHeight);
  const innerHeight = Math.max(metrics.iconSize, textHeight);
  return Math.max(
    metrics.minCardHeight,
    innerHeight + metrics.padY * 2 + metrics.borderPx * 2,
  );
};

export const estimatePresentationLinesHeight = (
  texts: readonly string[],
  portrait: boolean,
  layoutKind: 'list' | 'split',
  listWidthPx: number,
): number => {
  if (texts.length === 0) return 0;
  const metrics = getPresentationCardStyleMetrics(portrait, layoutKind, texts.length);
  let total = 0;
  for (let i = 0; i < texts.length; i += 1) {
    total += estimatePresentationCardHeight(texts[i], listWidthPx, metrics);
    if (i > 0) total += metrics.itemGap;
  }
  return total;
};

export const doesPresentationPageFit = (
  texts: readonly string[],
  portrait: boolean,
  layoutKind: 'list' | 'split',
  hasFooter: boolean,
  layoutOverride?: FrameLayout,
): {fits: boolean; estimatedHeight: number; availableHeight: number; listWidth: number} => {
  const box = getPresentationListBoxDimensions(portrait, layoutKind, hasFooter, layoutOverride);
  const estimatedHeight = estimatePresentationLinesHeight(texts, portrait, layoutKind, box.width);
  return {
    fits: estimatedHeight <= box.height,
    estimatedHeight,
    availableHeight: box.height,
    listWidth: box.width,
  };
};
