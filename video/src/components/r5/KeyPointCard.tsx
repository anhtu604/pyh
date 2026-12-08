import React from 'react';
import {AbsoluteFill, Img, staticFile, useCurrentFrame} from 'remotion';
import {FONT_FAMILY} from '../../fonts';
import type {Box} from '../../layout';
import type {MascotPose} from '../../style/pyhStyle';
import type {R5Contract, ResolvedR5Shot, Scene} from '../../types';
import {formatDisplayText} from './displayText';
import {
  isPortraitLayout,
  R5_FPS,
  R5_PALETTE,
  r5Clamp01,
  r5EaseOut,
  r5PortraitContentBottom,
  resolveR5Layout,
  type R5LayoutInput,
} from './ScaleChain';
import {isValidRelativeAssetPath} from './TakeawayCard';

export const KEY_POINT_CARD_MIN_CONTENT_FONT_16X9 = 44;
export const KEY_POINT_CARD_MIN_SECONDARY_FONT_16X9 = 34;
export const KEY_POINT_MIN_WORDS = 4;

export type KeyPointItem = {
  readonly id: string;
  readonly indexLabel: string;
  readonly text: string;
  readonly accentColor: string;
  readonly startFrame: number;
  readonly endFrame: number;
  readonly claimIds: readonly string[];
};

export type KeyPointCardMascot = {
  readonly assetPath: string;
  readonly pose: MascotPose;
};

export type KeyPointCardBuildOptions = {
  readonly shotSequenceIndex?: number;
  readonly previousShotTexts?: readonly string[];
  readonly preferTimedNarration?: boolean;
};

export type KeyPointCardProps = {
  readonly shot: ResolvedR5Shot;
  readonly layout: R5LayoutInput;
  readonly kicker: string;
  readonly items: readonly KeyPointItem[];
  readonly mascot?: KeyPointCardMascot | null;
  readonly suppressedAssetPath?: string | null;
  readonly activeIndexOverride?: number | null;
  readonly frame?: number;
};

export type KeyPointCardGeometry = {
  readonly kickerBox: Box;
  readonly stackBox: Box;
  readonly itemBoxes: readonly Box[];
  readonly mascotBox: Box | null;
  readonly kickerFontSize: number;
  readonly indexFontSize: number;
  readonly textFontSize: number;
  readonly motion: {
    readonly tx: number;
    readonly ty: number;
    readonly scale: number;
  };
};

const ACCENT_CYCLE = [R5_PALETTE.teal, R5_PALETTE.yellow, R5_PALETTE.alert] as const;
const CARD_KICKER_COLOR = '#0E6E6E'; // 5.2:1 contrast on #F7F4EC
const CARD_INDEX_COLOR = '#33485C'; // 9.4:1 contrast on #FFFFFF
const MAX_KEY_POINT_ITEMS = 3;

const normalizeText = (value: string | null | undefined): string =>
  (value ?? '').replace(/\s+/g, ' ').trim();

const capitalizeFirst = (text: string): string => {
  const chars = Array.from(text);
  if (chars.length === 0) return text;
  chars[0] = chars[0].toLocaleUpperCase('vi-VN');
  return chars.join('');
};

export const countKeyPointWords = (text: string): number =>
  normalizeText(text)
    .split(/\s+/)
    .filter((token) => /[\p{L}\p{N}]/u.test(token)).length;

/**
 * Every row rendered on KeyPointCard must be a complete standalone thought (>= 4 words),
 * never a 2-3 word label cue fragment cut out of narration.
 */
export const isCompleteKeyPoint = (text: string): boolean => {
  const cleaned = normalizeText(text);
  return cleaned.length > 0 && countKeyPointWords(cleaned) >= KEY_POINT_MIN_WORDS;
};

const splitApprovedClauses = (text: string): string[] => {
  const cleaned = normalizeText(text);
  if (!cleaned) return [];
  for (const sep of [' — ', '; ']) {
    if (cleaned.includes(sep)) {
      const parts = cleaned
        .split(sep)
        .map((p, idx) => (idx === 0 ? p.trim() : capitalizeFirst(p.trim())))
        .filter(Boolean);
      if (parts.length >= 2 && parts.every((p) => isCompleteKeyPoint(p))) {
        return parts.slice(0, 2);
      }
    }
  }
  return [cleaned];
};

const formatIndex = (idx: number): string => String(idx + 1).padStart(2, '0');

const splitApprovedSentences = (narration: string | null | undefined): string[] =>
  normalizeText(narration)
    .split(/(?<=[.!?])\s+/)
    .map((s) => s.trim())
    .filter(Boolean);

const isQuestionLine = (text: string): boolean => normalizeText(text).endsWith('?');

const normalizeTokenSet = (text: string): Set<string> =>
  new Set(
    normalizeText(text)
      .toLocaleLowerCase('vi-VN')
      .split(/\s+/)
      .map((t) => t.replace(/[^\p{L}\p{N}]/gu, ''))
      .filter((t) => t.length >= 2),
  );

const isNearDuplicateQuestion = (a: string, b: string): boolean => {
  const setA = normalizeTokenSet(a);
  const setB = normalizeTokenSet(b);
  if (setA.size === 0 || setB.size === 0) return false;
  let shared = 0;
  for (const tok of setA) {
    if (setB.has(tok)) shared += 1;
  }
  const minSize = Math.min(setA.size, setB.size);
  return shared / minSize >= 0.75;
};

const selectTimedNarrationSentence = (
  scene: Scene,
  shot: ResolvedR5Shot,
  previousLower: ReadonlySet<string>,
): string | null => {
  const sentences = splitApprovedSentences(scene.narration).filter((s) => isCompleteKeyPoint(s));
  if (sentences.length === 0) return null;

  const words = scene.words ?? [];
  const overlapping = words.filter(
    (w) => w.end_frame > shot.start_frame && w.start_frame < shot.end_frame,
  );

  if (overlapping.length > 0) {
    const scored = sentences.map((sentence, idx) => {
      const lower = sentence.toLocaleLowerCase('vi-VN');
      let score = 0;
      for (const w of overlapping) {
        const tok = w.text.toLocaleLowerCase('vi-VN').replace(/[^\p{L}\p{N}]/gu, '');
        if (tok.length >= 2 && lower.includes(tok)) {
          score += 1;
        }
      }
      const midTok = overlapping[Math.floor(overlapping.length / 2)].text
        .toLocaleLowerCase('vi-VN')
        .replace(/[^\p{L}\p{N}]/gu, '');
      if (midTok && lower.includes(midTok)) {
        score += 3;
      }
      return {sentence, idx, score, unseen: !previousLower.has(lower)};
    });

    const unseenBest = scored
      .filter((x) => x.unseen)
      .sort((a, b) => b.score - a.score || a.idx - b.idx)[0];
    if (unseenBest && unseenBest.score > 0) {
      return unseenBest.sentence;
    }
  }

  return sentences.find((s) => !previousLower.has(s.toLocaleLowerCase('vi-VN'))) ?? null;
};

export const R5_KICKERS = {
  point: 'ĐIỂM CHÍNH',
  question: 'CÂU HỎI CẦN HỎI',
  takeaway: 'ĐIỀU CẦN NHỚ',
  profUpdate: 'CẬP NHẬT BẰNG CHỨNG',
} as const;

export const resolveKeyPointKicker = (
  scene: Scene,
  shot: ResolvedR5Shot,
  r5Contract?: R5Contract | null,
): string => {
  const questionWin = shot.text_windows.find((w) => w.kind === 'question');
  const takeawayWin = shot.text_windows.find((w) => w.kind === 'takeaway');
  const onScreen = normalizeText(scene.on_screen_text);
  const isProfUpdate = Boolean(
    r5Contract?.blocks.some(
      (b) => b.professional_update && scene.script_line_id && b.line_ids.includes(scene.script_line_id),
    ),
  );
  if (questionWin || onScreen.endsWith('?') || /^hỏi\s+bác\s+sĩ/i.test(onScreen)) {
    return R5_KICKERS.question;
  }
  if (takeawayWin || shot.component === 'TakeawayCard') {
    return R5_KICKERS.takeaway;
  }
  if (isProfUpdate) {
    return R5_KICKERS.profUpdate;
  }
  return R5_KICKERS.point;
};

/**
 * Derives PYH-003-style key-point items strictly from doctor-approved scene/shot fields
 * (`question`/`takeaway` windows, `scene.on_screen_text`, and timed `scene.narration` sentences),
 * rejecting short `< 4`-word label cue fragments and never padding rows just to reach 3 items.
 */
export const buildKeyPointCardModel = (
  scene: Scene,
  shot: ResolvedR5Shot,
  r5Contract?: R5Contract | null,
  options?: KeyPointCardBuildOptions,
): {kicker: string; items: KeyPointItem[]} => {
  const shotStart = shot.start_frame;
  const shotEnd = Math.max(shotStart + 1, shot.end_frame);
  const questionWin = shot.text_windows.find((w) => w.kind === 'question');
  const takeawayWin = shot.text_windows.find((w) => w.kind === 'takeaway');
  const onScreen = formatDisplayText(scene.on_screen_text);
  const previousLower = new Set(
    (options?.previousShotTexts ?? []).map((t) => normalizeText(t).toLowerCase()).filter(Boolean),
  );

  let kicker = resolveKeyPointKicker(scene, shot, r5Contract);

  const rawEntries: Array<{
    text: string;
    startFrame: number;
    endFrame: number;
    claimIds: readonly string[];
  }> = [];
  const seenLower = new Set<string>();
  const pushUniqueComplete = (
    text: string,
    startFrame: number,
    endFrame: number,
    claimIds: readonly string[],
  ): void => {
    const cleaned = formatDisplayText(text);
    if (!isCompleteKeyPoint(cleaned)) return;
    const key = cleaned.toLowerCase();
    if (seenLower.has(key)) return;
    seenLower.add(key);
    rawEntries.push({text: cleaned, startFrame, endFrame, claimIds});
  };

  if (questionWin || takeawayWin) {
    const primary = questionWin ?? takeawayWin!;
    pushUniqueComplete(primary.text, primary.start_frame, primary.end_frame, primary.claim_ids);
    if (questionWin) {
      // Keep only genuine question lines under CÂU HỎI CẦN HỎI so assertions never mix under question header.
      if (onScreen && isQuestionLine(onScreen)) {
        for (const clause of splitApprovedClauses(onScreen)) {
          if (rawEntries.length >= MAX_KEY_POINT_ITEMS) break;
          if (isQuestionLine(clause)) {
            pushUniqueComplete(clause, shotStart, shotEnd, primary.claim_ids);
          }
        }
      }
      if (rawEntries.length < 2) {
        const questionSentence = splitApprovedSentences(scene.narration).find(
          (s) =>
            isQuestionLine(s) &&
            isCompleteKeyPoint(s) &&
            !seenLower.has(s.toLowerCase()) &&
            !previousLower.has(s.toLowerCase()) &&
            !rawEntries.some((existing) => isNearDuplicateQuestion(existing.text, s)),
        );
        if (questionSentence) {
          pushUniqueComplete(questionSentence, shotStart, shotEnd, primary.claim_ids);
        }
      }
    } else if (onScreen) {
      for (const clause of splitApprovedClauses(onScreen)) {
        if (rawEntries.length >= MAX_KEY_POINT_ITEMS) break;
        if (options && previousLower.has(clause.toLowerCase()) && rawEntries.length >= 1) continue;
        pushUniqueComplete(clause, shotStart, shotEnd, primary.claim_ids);
      }
    }
  } else if (options && ((options.shotSequenceIndex ?? 0) > 0 || options.preferTimedNarration)) {
    const timedSentence = selectTimedNarrationSentence(scene, shot, previousLower);
    if (timedSentence) {
      pushUniqueComplete(timedSentence, shotStart, shotEnd, []);
    }
    if (rawEntries.length === 0 && onScreen) {
      for (const clause of splitApprovedClauses(onScreen)) {
        if (rawEntries.length >= MAX_KEY_POINT_ITEMS) break;
        pushUniqueComplete(clause, shotStart, shotEnd, []);
      }
    }
  } else if (onScreen) {
    for (const clause of splitApprovedClauses(onScreen)) {
      if (rawEntries.length >= MAX_KEY_POINT_ITEMS) break;
      pushUniqueComplete(clause, shotStart, shotEnd, []);
    }
  }

  // Only fall back to a complete sentence from approved narration if neither text_window nor on_screen_text yielded one.
  if (rawEntries.length === 0) {
    const sentences = splitApprovedSentences(scene.narration);
    const firstComplete =
      sentences.find((s) => isCompleteKeyPoint(s) && !previousLower.has(s.toLowerCase())) ??
      sentences.find((s) => isCompleteKeyPoint(s));
    if (firstComplete) {
      pushUniqueComplete(firstComplete, shotStart, shotEnd, []);
    } else if (onScreen) {
      rawEntries.push({text: onScreen, startFrame: shotStart, endFrame: shotEnd, claimIds: []});
    }
  }

  // Guard: CÂU HỎI CẦN HỎI must never sit over non-question assertion lines.
  if (
    kicker === 'CÂU HỎI CẦN HỎI' &&
    rawEntries.some((e) => !isQuestionLine(e.text) && !/^hỏi\s+bác\s+sĩ/i.test(e.text))
  ) {
    kicker = 'ĐIỀU CẦN NHỚ';
  }

  const capped = rawEntries.slice(0, MAX_KEY_POINT_ITEMS);
  const items: KeyPointItem[] = capped.map((entry, idx) => ({
    id: `${shot.id}-kp-${idx}`,
    indexLabel: formatIndex(idx),
    text: entry.text,
    accentColor: ACCENT_CYCLE[idx % ACCENT_CYCLE.length],
    startFrame: entry.startFrame,
    endFrame: entry.endFrame,
    claimIds: entry.claimIds,
  }));

  return {kicker, items};
};

export const computeKeyPointCardGeometry = (
  props: Pick<KeyPointCardProps, 'shot' | 'layout' | 'items' | 'mascot' | 'frame'>,
): KeyPointCardGeometry => {
  const layout = resolveR5Layout(props.layout);
  const portrait = isPortraitLayout(layout);
  const hasMascot = Boolean(props.mascot && isValidRelativeAssetPath(props.mascot.assetPath));
  const count = Math.max(1, Math.min(MAX_KEY_POINT_ITEMS, props.items.length));
  const maxChars = Math.max(1, ...props.items.map((item) => Array.from(item.text).length));

  const duration = Math.max(1, props.shot.end_frame - props.shot.start_frame);
  const rawFrame = props.frame ?? props.shot.start_frame;
  const localFrame = Math.max(0, Math.min(duration, rawFrame - props.shot.start_frame));
  const progress = r5Clamp01(localFrame / duration);
  const timeSec = localFrame / R5_FPS;

  // Subtle continuous motion keeps long card shots alive (zero static runs > 6s) without jitter.
  const panAmpX = count === 1 ? (portrait ? 14 : 24) : portrait ? 10 : 18;
  const motion = {
    tx: Number((Math.sin(2 * Math.PI * 0.12 * timeSec) * panAmpX).toFixed(2)),
    ty: Number((Math.cos(2 * Math.PI * 0.12 * timeSec) * (portrait ? 6 : 8)).toFixed(2)),
    scale: Number((1 + 0.028 * progress).toFixed(4)),
  };

  if (portrait) {
    const portraitBottom = r5PortraitContentBottom(layout);
    const marginX = 48;
    const cardWidth = layout.frame.width - marginX * 2;
    const kickerFontSize = 34;
    const indexFontSize = 38;
    const textFontSize = maxChars > 56 ? 38 : maxChars > 40 ? 42 : 46;
    const gap = 22;
    const mascotReserve = hasMascot && count <= 2 ? 240 : 0;
    const availableTop = 148;
    const availableBottom = portraitBottom - 24 - mascotReserve;
    const kickerH = 48;
    const kickerGap = 24;
    const maxStackH = Math.max(240, availableBottom - availableTop - kickerH - kickerGap);
    const itemHeight = Math.min(
      count === 1 ? (maxChars > 96 ? 340 : 260) : count === 2 ? 210 : 176,
      Math.floor((maxStackH - gap * (count - 1)) / count),
    );
    const stackHeight = itemHeight * count + gap * (count - 1);
    const groupTop = 180;

    const kickerBox: Box = {
      left: marginX,
      top: groupTop,
      width: cardWidth,
      height: kickerH,
    };
    const stackTop = groupTop + kickerH + kickerGap;
    const stackBox: Box = {
      left: marginX,
      top: stackTop,
      width: cardWidth,
      height: stackHeight,
    };
    const itemBoxes: Box[] = Array.from({length: count}, (_, idx) => ({
      left: marginX,
      top: stackTop + idx * (itemHeight + gap),
      width: cardWidth,
      height: itemHeight,
    }));

    const mascotBox: Box | null =
      mascotReserve > 0
        ? {
            left: layout.frame.width - 210 - 48,
            top: portraitBottom - 220 - 16,
            width: 172,
            height: 220,
          }
        : null;

    return {
      kickerBox,
      stackBox,
      itemBoxes,
      mascotBox,
      kickerFontSize,
      indexFontSize,
      textFontSize,
      motion,
    };
  }

  // 16:9 landscape layout matching PYH-003 (pyh003_q_open.png) proportions with >= 44px body, >= 34px kicker.
  const marginLeft = 132;
  const cardWidth = hasMascot ? 1420 : 1620;
  const kickerFontSize = 36;
  const indexFontSize = 46;
  const textFontSize =
    count === 1
      ? maxChars > 66
        ? 48
        : 54
      : maxChars > 66
        ? 44
        : maxChars > 46
          ? 48
          : 52;
  const kickerH = 50;
  const kickerGap = 28;
  const gap = 28;
  const itemHeight = count === 1 ? (maxChars > 96 ? 328 : 268) : count === 2 ? 196 : 168;
  const stackHeight = itemHeight * count + gap * (count - 1);
  const groupTop = 210;

  const kickerBox: Box = {
    left: marginLeft,
    top: groupTop,
    width: cardWidth,
    height: kickerH,
  };
  const stackTop = groupTop + kickerH + kickerGap;
  const stackBox: Box = {
    left: marginLeft,
    top: stackTop,
    width: cardWidth,
    height: stackHeight,
  };
  const itemBoxes: Box[] = Array.from({length: count}, (_, idx) => ({
    left: marginLeft,
    top: stackTop + idx * (itemHeight + gap),
    width: cardWidth,
    height: itemHeight,
  }));

  const mascotBox: Box | null = hasMascot
    ? {
        left: layout.frame.width - 248 - 44,
        top: layout.frame.height - 320 - 28,
        width: 248,
        height: 320,
      }
    : null;

  return {
    kickerBox,
    stackBox,
    itemBoxes,
    mascotBox,
    kickerFontSize,
    indexFontSize,
    textFontSize,
    motion,
  };
};

/**
 * PYH-003-style high-readability numbered key-point / question card.
 * Used automatically when a non-anatomy illustration would otherwise repeat across scenes.
 */
export const KeyPointCard: React.FC<KeyPointCardProps> = ({
  shot,
  layout: layoutInput,
  kicker,
  items,
  mascot = null,
  suppressedAssetPath = null,
  activeIndexOverride = null,
  frame,
}) => {
  const currentFrame = useCurrentFrame();
  const effectiveFrame = frame ?? currentFrame;
  const layout = resolveR5Layout(layoutInput);
  const portrait = isPortraitLayout(layout);

  const geom = computeKeyPointCardGeometry({
    shot,
    layout,
    items,
    mascot,
    frame: effectiveFrame,
  });

  const localFrame = Math.max(0, effectiveFrame - shot.start_frame);
  const shotDuration = Math.max(1, shot.end_frame - shot.start_frame);
  const progress = r5Clamp01(localFrame / shotDuration);
  const bob = Math.sin(localFrame * 0.1) * 4;

  // Highlight the latest timed cue item that has arrived; when all items share shot start, keep card 01 primary.
  let activeIdx =
    activeIndexOverride !== null && activeIndexOverride >= 0 && activeIndexOverride < items.length
      ? activeIndexOverride
      : 0;
  if (activeIndexOverride === null) {
    for (let i = items.length - 1; i >= 1; i -= 1) {
      if (
        items[i].startFrame > shot.start_frame &&
        effectiveFrame >= items[i].startFrame &&
        effectiveFrame < items[i].endFrame
      ) {
        activeIdx = i;
        break;
      }
    }
  }

  return (
    <AbsoluteFill
      data-r5-component="KeyPointCard"
      data-shot-id={shot.id}
      data-layout={portrait ? '9:16' : '16:9'}
      data-suppressed-asset={suppressedAssetPath ?? ''}
      data-item-count={String(items.length)}
      style={{
        backgroundColor: R5_PALETTE.bg,
        backgroundImage:
          'radial-gradient(circle at 46% 42%, #FFFFFF 0%, #F7F4EC 64%, #EFECE2 100%)',
        fontFamily: FONT_FAMILY,
        overflow: 'hidden',
      }}
    >
      <div
        data-keypoint-stage="true"
        style={{
          position: 'absolute',
          inset: 0,
          transform: `translate(${geom.motion.tx}px, ${geom.motion.ty}px) scale(${geom.motion.scale})`,
          transformOrigin: '50% 50%',
        }}
      >
        <div
          data-keypoint-kicker="true"
          style={{
            position: 'absolute',
            left: geom.kickerBox.left,
            top: geom.kickerBox.top,
            width: geom.kickerBox.width,
            height: geom.kickerBox.height,
            display: 'flex',
            alignItems: 'center',
            color: CARD_KICKER_COLOR,
            fontSize: geom.kickerFontSize,
            fontWeight: 800,
            letterSpacing: '0.04em',
            textTransform: 'uppercase',
            lineHeight: 1.2,
          }}
        >
          {kicker}
        </div>

        {items.slice(0, geom.itemBoxes.length).map((item, idx) => {
          const box = geom.itemBoxes[idx];
          const revealStart = idx === 0 ? shot.start_frame : Math.min(item.startFrame, shot.start_frame + idx * 10);
          const revealLocal = Math.max(0, effectiveFrame - revealStart);
          const enter = r5EaseOut(revealLocal / 10);
          const opacity =
            idx === 0
              ? Number((0.94 + 0.06 * enter).toFixed(3))
              : Number((0.15 + 0.85 * enter).toFixed(3));
          const slideX = idx === 0 ? 0 : (1 - enter) * 24;
          const isActive = idx === activeIdx;

          return (
            <div
              key={item.id}
              data-keypoint-item={item.id}
              data-keypoint-active={String(isActive)}
              data-claim-ids={item.claimIds.join(',')}
              style={{
                position: 'absolute',
                left: box.left,
                top: box.top,
                width: box.width,
                height: box.height,
                display: 'flex',
                alignItems: 'center',
                gap: portrait ? 24 : 34,
                padding: portrait ? '20px 28px 20px 36px' : '24px 40px 24px 46px',
                borderRadius: 24,
                backgroundColor: R5_PALETTE.surface,
                border: `${isActive ? 4 : 3}px solid ${R5_PALETTE.navy}`,
                boxShadow: isActive
                  ? '0 14px 32px rgba(18, 48, 74, 0.14)'
                  : '0 8px 20px rgba(18, 48, 74, 0.08)',
                overflow: 'hidden',
                boxSizing: 'border-box',
                opacity,
                transform: `translateX(${slideX.toFixed(1)}px)`,
              }}
            >
              {/* Left colored accent stripe matching PYH-003 */}
              <div
                aria-hidden="true"
                style={{
                  position: 'absolute',
                  left: 0,
                  top: 0,
                  bottom: 0,
                  width: 18,
                  backgroundColor: item.accentColor,
                }}
              />
              {/* Subtle continuous reading-progress bar along bottom edge of active card */}
              {isActive ? (
                <div
                  aria-hidden="true"
                  style={{
                    position: 'absolute',
                    left: 18,
                    bottom: 0,
                    height: 6,
                    width: `${Math.max(8, Math.round(progress * 100))}%`,
                    backgroundColor: item.accentColor,
                    opacity: 0.72,
                  }}
                />
              ) : null}

              {items.length > 1 ? (
                <span
                  data-keypoint-index={item.indexLabel}
                  style={{
                    color: CARD_INDEX_COLOR,
                    fontSize: geom.indexFontSize,
                    fontWeight: 800,
                    lineHeight: 1.1,
                    flexShrink: 0,
                  }}
                >
                  {item.indexLabel}
                </span>
              ) : null}
              <span
                data-keypoint-text="true"
                style={{
                  color: R5_PALETTE.navy,
                  fontSize: geom.textFontSize,
                  fontWeight: 800,
                  lineHeight: 1.24,
                  overflowWrap: 'break-word',
                }}
              >
                {item.text}
              </span>
            </div>
          );
        })}
      </div>

      {mascot && isValidRelativeAssetPath(mascot.assetPath) && geom.mascotBox ? (
        <div
          data-keypoint-mascot="true"
          data-mascot-pose={mascot.pose}
          style={{
            position: 'absolute',
            left: geom.mascotBox.left,
            top: geom.mascotBox.top,
            width: geom.mascotBox.width,
            height: geom.mascotBox.height,
            transform: `translateY(${bob.toFixed(1)}px)`,
            filter: 'drop-shadow(0 8px 18px rgba(18, 48, 74, 0.18))',
          }}
        >
          <Img
            src={staticFile(mascot.assetPath)}
            style={{width: '100%', height: '100%', objectFit: 'contain', objectPosition: 'bottom center'}}
          />
        </div>
      ) : null}
    </AbsoluteFill>
  );
};
