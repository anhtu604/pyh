import type {FormatProfile} from '../../format';
import type {R5Contract, ResolvedR5Shot, Scene} from '../../types';
import {
  FALLBACK_KEYPOINT_ILLUSTRATION_PATHS,
  selectScaleChainPresentation,
} from '../../scenes/R5ShotScene';
import {
  compactDisplayLine,
  formatDisplayText,
  hasSpokenFormText,
  isDuplicateOrNearDuplicateLine,
} from './displayText';
import {isCompleteKeyPoint, R5_KICKERS, resolveKeyPointKicker} from './KeyPointCard';
import {selectReferenceDistributionMode} from './ReferenceDistribution';
import {isValidRelativeAssetPath} from './TakeawayCard';

const NON_ANATOMY_ILLUSTRATION_PREFIX = 'assets/illustrations/';

export const MIN_PRESENTATION_PAGE_FRAMES = 240; // 8.0s at 30fps
export const MAX_PRESENTATION_PAGE_FRAMES = 780; // 26.0s cap before splitting text runs
export const MAX_SPLIT_PAGE_FRAMES = 740;
export const MAX_LINES_LIST_16X9 = 5;
export const MAX_LINES_SPLIT_16X9 = 4;
export const MAX_LINES_LIST_9X16 = 4;
export const MAX_LINES_SPLIT_9X16 = 3;

export type PresentationPageLineKind = 'point' | 'question' | 'takeaway';

export type PresentationPageLineIconKind =
  | 'question'
  | 'takeaway'
  | 'calendar'
  | 'metric'
  | 'checklist'
  | 'point';

export type PresentationPageLine = {
  readonly id: string;
  readonly text: string;
  readonly revealFrame: number; // global frame
  readonly endFrame: number; // global frame
  readonly kind: PresentationPageLineKind;
  readonly sceneId: string;
  /** Neutral structural icon category derived from line kind/display tokens (never adds new claims). */
  readonly iconKind?: PresentationPageLineIconKind;
  /** Optional concise keyword badge sourced strictly from doctor-approved shot label text_windows. */
  readonly keyword?: string | null;
};

export type PresentationPageFooter = {
  readonly text: string;
  readonly revealFrame: number; // global frame
  readonly sceneId: string;
};

export type PresentationPageSceneSlice = {
  readonly scene: Scene;
  readonly startFrame: number; // global frame
  readonly endFrame: number; // global frame
};

export type PresentationPageModel = {
  readonly id: string;
  readonly layoutKind: 'list' | 'split';
  readonly startFrame: number; // global frame
  readonly endFrame: number; // global frame
  readonly blockId: string | null;
  readonly kicker: string;
  readonly title: string;
  readonly illustrationPath: string | null;
  readonly mascotPath: string | null;
  readonly mascotPose: string | null;
  readonly lines: readonly PresentationPageLine[];
  readonly takeawayFooter: PresentationPageFooter | null;
  readonly sceneSlices: readonly PresentationPageSceneSlice[];
  readonly shotIds: readonly string[];
};

export type PresentationTimelineSegment =
  | {
      readonly kind: 'page';
      readonly page: PresentationPageModel;
    }
  | {
      readonly kind: 'anatomy3d';
      readonly scene: Scene;
    }
  | {
      readonly kind: 'scene_slice';
      readonly id: string;
      readonly scene: Scene;
      readonly sceneIndex: number;
      readonly startFrame: number;
      readonly endFrame: number;
      readonly frameOffset: number;
      readonly shotIds: readonly string[];
    };

type RawResolvedShot = NonNullable<Scene['resolved_shots']>[number];

const toResolvedShot = (raw: RawResolvedShot): ResolvedR5Shot => ({
  ...raw,
  long_shot_reason: raw.long_shot_reason ?? null,
  text_windows: raw.text_windows.map((w) => ({
    ...w,
    claim_ids: w.claim_ids ?? [],
    exception_reason: w.exception_reason ?? null,
  })),
});

const getShotIllustrationPath = (scene: Scene, shot: ResolvedR5Shot): string | null => {
  const fromShot = shot.asset_paths.find((p) => p.startsWith(NON_ANATOMY_ILLUSTRATION_PREFIX));
  if (fromShot) return fromShot;
  const fromScene = (scene.visual_assets ?? []).find(
    (a) => a.role === 'whiteboard' && a.path.startsWith(NON_ANATOMY_ILLUSTRATION_PREFIX),
  )?.path;
  return fromScene ?? null;
};

/**
 * Classifies whether a shot renders a special visual diagram/3D/lab/credit (kept intact)
 * or a card/story/takeaway message that belongs on a steady PresentationPage.
 */
export const isPageableR5Shot = (scene: Scene, shot: ResolvedR5Shot): boolean => {
  if (scene.visual === 'anatomy_3d' || scene.visual === 'brand_outro') {
    return false;
  }
  switch (shot.component) {
    case 'ZoomChain':
    case 'VnLabSheet':
    case 'CreditCard':
    case 'R5LiverLeakSignature':
      return false;
    case 'ScaleChain':
      return selectScaleChainPresentation(scene, shot).mode === 'key_point_card';
    case 'ReferenceDistribution':
      return selectReferenceDistributionMode(scene, shot) === 'key_point_card';
    case 'StoryShot':
    case 'TakeawayCard':
      return true;
    default:
      return false;
  }
};

const resolveSceneBlock = (
  scene: Scene,
  shots: readonly ResolvedR5Shot[],
  r5Contract?: R5Contract | null,
): {id: string | null; professionalUpdate: boolean; questionText: string | null; isTakeawayLine: boolean} => {
  if (!r5Contract?.blocks?.length) {
    return {id: null, professionalUpdate: false, questionText: null, isTakeawayLine: false};
  }
  const byLine = scene.script_line_id
    ? r5Contract.blocks.find((b) => b.line_ids.includes(scene.script_line_id!))
    : undefined;
  const block =
    byLine ??
    (() => {
      const qids = new Set(shots.flatMap((s) => s.question_ids));
      return r5Contract.blocks.find((b) => b.question_ids.some((q) => qids.has(q)));
    })();
  if (!block) {
    return {id: null, professionalUpdate: false, questionText: null, isTakeawayLine: false};
  }
  const primaryQ = r5Contract.questions.find((q) => block.question_ids.includes(q.id));
  return {
    id: block.id,
    professionalUpdate: block.professional_update,
    questionText: primaryQ?.text ?? null,
    isTakeawayLine: Boolean(scene.script_line_id && block.takeaway_line_id === scene.script_line_id),
  };
};

type PageableChunk = {
  readonly scene: Scene;
  readonly sceneIndex: number;
  readonly shots: readonly ResolvedR5Shot[];
  readonly startFrame: number; // global
  readonly endFrame: number; // global
  readonly durationFrames: number;
  readonly blockId: string | null;
  readonly professionalUpdate: boolean;
  readonly blockQuestionText: string | null;
  readonly isBlockTakeawayScene: boolean;
  readonly freshIllustrationPath: string | null;
  readonly hasQuestionWindow: boolean;
  readonly hasTakeawayWindow: boolean;
};

type InternalSegment =
  | {
      readonly kind: 'anatomy3d';
      readonly scene: Scene;
    }
  | {
      readonly kind: 'scene_slice';
      readonly id: string;
      readonly scene: Scene;
      readonly sceneIndex: number;
      readonly startFrame: number;
      readonly endFrame: number;
      readonly frameOffset: number;
      readonly shotIds: readonly string[];
    }
  | {
      readonly kind: 'pageable_chunk';
      readonly chunk: PageableChunk;
    };

const pickChunkFreshIllustration = (
  scene: Scene,
  shots: readonly ResolvedR5Shot[],
  suppressedByScene: ReadonlyMap<string, ReadonlySet<string>> | null,
): string | null => {
  const suppressed = suppressedByScene?.get(scene.id);
  for (const shot of shots) {
    const p = getShotIllustrationPath(scene, shot);
    if (!p) continue;
    if (!isValidRelativeAssetPath(p)) continue;
    if (FALLBACK_KEYPOINT_ILLUSTRATION_PATHS.has(p)) continue;
    if (suppressed?.has(p)) continue;
    return p;
  }
  return null;
};

const estimateChunkLineCost = (chunk: PageableChunk): number => {
  const hasOnScreen = Boolean(formatDisplayText(chunk.scene.on_screen_text));
  const twCount = chunk.shots.reduce(
    (acc, sh) => acc + sh.text_windows.filter((w) => w.kind === 'question' || w.kind === 'takeaway').length,
    0,
  );
  return Math.max(1, Math.min(2, (hasOnScreen ? 1 : 0) + (twCount > 0 ? 1 : 0)));
};

const splitSentences = (narration: string | null | undefined): string[] =>
  (narration ?? '')
    .replace(/\s+/g, ' ')
    .trim()
    .split(/(?<=[.!?])\s+/)
    .map((s) => s.trim())
    .filter(Boolean);

const normalizeToken = (raw: string): string =>
  raw.toLocaleLowerCase('vi-VN').replace(/[^\p{L}\p{N}]/gu, '');

const alignSentenceRevealFrames = (
  scene: Scene,
  chunkStartGlobal: number,
  chunkEndGlobal: number,
  sentences: readonly string[],
): number[] => {
  const words = scene.words ?? [];
  const results: number[] = [];
  const localChunkStart = Math.max(0, chunkStartGlobal - scene.start_frame);
  const localChunkEnd = Math.max(localChunkStart + 1, chunkEndGlobal - scene.start_frame);

  let wordCursor = words.findIndex((w) => w.end_frame > localChunkStart);
  if (wordCursor < 0) wordCursor = 0;

  for (let i = 0; i < sentences.length; i += 1) {
    const sentence = sentences[i];
    const sTokens = sentence
      .split(/\s+/)
      .map(normalizeToken)
      .filter((t) => t.length >= 2)
      .slice(0, 4);

    let matchedLocal =
      localChunkStart + Math.round(((localChunkEnd - localChunkStart) * i) / Math.max(1, sentences.length));

    if (words.length > 0 && sTokens.length > 0) {
      for (let wi = wordCursor; wi < words.length; wi += 1) {
        if (words[wi].start_frame >= localChunkEnd) break;
        const wTok = normalizeToken(words[wi].text);
        if (wTok && sTokens[0] === wTok) {
          // Verify nearby match for robustness
          const windowSlice = words
            .slice(wi, Math.min(words.length, wi + 6))
            .map((w) => normalizeToken(w.text));
          const hits = sTokens.filter((t) => windowSlice.includes(t)).length;
          if (hits >= Math.min(2, sTokens.length)) {
            matchedLocal = Math.max(localChunkStart, words[wi].start_frame);
            wordCursor = wi + 1;
            break;
          }
        }
      }
    }

    const globalReveal = Math.min(chunkEndGlobal - 20, Math.max(chunkStartGlobal, scene.start_frame + matchedLocal));
    const monotonicReveal =
      results.length > 0 ? Math.max(results[results.length - 1] + 24, globalReveal) : globalReveal;
    results.push(Math.min(chunkEndGlobal - 12, monotonicReveal));
  }
  return results;
};

const inferLineIconKind = (
  text: string,
  kind: PresentationPageLineKind,
): PresentationPageLineIconKind => {
  if (kind === 'question' || text.endsWith('?')) return 'question';
  if (kind === 'takeaway') return 'takeaway';
  if (/\b\d{1,2}\/\d{2,4}\b|\btháng\s+\d{1,2}\/\d{4}\b|\bnăm\s+\d{4}\b|\btuần\b|\bchu\s+kỳ\b/i.test(text)) {
    return 'calendar';
  }
  if (/\b\d+(?:[,.]\d+)?\s*(?:%|g\b|kg\b|mg\b|người|nghiên\s+cứu|RCT|tổng\s+quan|nhóm|độ\s+\d)/i.test(text)) {
    return 'metric';
  }
  if (/ghi\s+lại|báo\s+đội|đánh\s+giá|theo\s+dõi|hỏi\s+bác\s+sĩ|tránh\s+/i.test(text)) {
    return 'checklist';
  }
  return 'point';
};

const pickApprovedKeywordForLine = (
  chunks: readonly PageableChunk[],
  sceneId: string,
  revealFrame: number,
  seenKeywords: string[],
): string | null => {
  const candidates: Array<{text: string; dist: number}> = [];
  for (const chunk of chunks) {
    if (chunk.scene.id !== sceneId) continue;
    for (const sh of chunk.shots) {
      for (const tw of sh.text_windows) {
        if (tw.kind !== 'label') continue;
        const formatted = formatDisplayText(tw.text);
        if (!formatted || hasSpokenFormText(formatted)) continue;
        const wordCount = formatted.split(/\s+/).filter(Boolean).length;
        if (wordCount === 0 || wordCount > 3 || Array.from(formatted).length > 22) continue;
        if (isDuplicateOrNearDuplicateLine(formatted, seenKeywords)) continue;
        const globalStart = chunk.scene.start_frame + tw.start_frame;
        candidates.push({text: formatted, dist: Math.abs(globalStart - revealFrame)});
      }
    }
  }
  if (candidates.length === 0) return null;
  candidates.sort((a, b) => a.dist - b.dist);
  const chosen = candidates[0].text;
  seenKeywords.push(chosen);
  return chosen;
};

const choosePageIllustration = (chunks: readonly PageableChunk[]): string | null => {
  // Prefer longest chunk with a fresh non-suppressed illustration so a brief pre-shot doesn't override a main split card.
  let best: PageableChunk | null = null;
  for (const c of chunks) {
    if (!c.freshIllustrationPath) continue;
    if (!best || c.durationFrames > best.durationFrames) {
      best = c;
    }
  }
  return best?.freshIllustrationPath ?? null;
};

const buildPageFromChunks = (
  chunks: readonly PageableChunk[],
  pageIndex: number,
  maxLinesSplit: number,
  maxLinesList: number,
  previousPageTexts: readonly string[],
): PresentationPageModel => {
  const first = chunks[0];
  const last = chunks[chunks.length - 1];
  const startFrame = first.startFrame;
  const endFrame = last.endFrame;
  const illustrationPath = choosePageIllustration(chunks);
  const layoutKind: 'list' | 'split' = illustrationPath ? 'split' : 'list';
  const maxLines = layoutKind === 'split' ? maxLinesSplit : maxLinesList;
  const lineCharCap = layoutKind === 'split' ? 88 : 108;

  // Choose mascot from dominant or final chunk
  const mascotAsset =
    chunks
      .slice()
      .reverse()
      .flatMap((c) => c.scene.visual_assets ?? [])
      .find((a) => a.role === 'mascot' && isValidRelativeAssetPath(a.path)) ?? null;

  // Resolve kicker
  const isProfUpdate = chunks.some((c) => c.professionalUpdate);
  const allShots = chunks.flatMap((c) => c.shots);
  const hasQuestionWindow = allShots.some((sh) => sh.text_windows.some((w) => w.kind === 'question'));
  const hasTakeawayOnly = chunks.every((c) => c.hasTakeawayWindow && !c.hasQuestionWindow);
  let kicker = isProfUpdate ? R5_KICKERS.profUpdate : resolveKeyPointKicker(first.scene, first.shots[0], null);
  if (!isProfUpdate) {
    if (hasTakeawayOnly) kicker = R5_KICKERS.takeaway;
    else if (hasQuestionWindow && chunks.every((c) => c.hasQuestionWindow || (c.scene.on_screen_text ?? '').endsWith('?'))) {
      kicker = R5_KICKERS.question;
    } else if (kicker === R5_KICKERS.question && chunks.length > 1) {
      kicker = R5_KICKERS.point;
    }
  }

  // Extract a single closing "Chốt" footer if the tail chunk ends with an explicit takeaway window
  // (e.g. closing block takeaways S08, S33, S47, or closing S06_SH02 / S20_SH02 / S28_SH05 / S48_SH02).
  let takeawayFooter: PresentationPageFooter | null = null;
  const lastTakeawayShot = [...last.shots]
    .reverse()
    .find((sh) => sh.text_windows.some((w) => w.kind === 'takeaway'));
  const lastIsTrailingTakeaway =
    last.shots[last.shots.length - 1]?.id === lastTakeawayShot?.id &&
    (chunks.length > 1 || last.shots.length > 1);
  if (lastIsTrailingTakeaway && lastTakeawayShot) {
    const tw = [...lastTakeawayShot.text_windows].reverse().find((w) => w.kind === 'takeaway');
    if (tw) {
      const cleanedFooter = formatDisplayText(tw.text);
      if (cleanedFooter && !hasSpokenFormText(cleanedFooter)) {
        takeawayFooter = {
          text: cleanedFooter,
          revealFrame: last.scene.start_frame + tw.start_frame,
          sceneId: last.scene.id,
        };
      }
    }
  }

  // Pick fixed page Title strictly from this page's own constituent chunks (never reuse a broad block question across unrelated pages).
  let rawTitle = '';
  const nonFooterChunks =
    chunks.length > 1 && last.isBlockTakeawayScene ? chunks.slice(0, -1) : chunks;
  if (nonFooterChunks.length === 1) {
    rawTitle = formatDisplayText(nonFooterChunks[0].scene.on_screen_text);
  } else {
    const primaryChunk = nonFooterChunks[0];
    const dominantChunk = nonFooterChunks.reduce((a, b) => (b.durationFrames > a.durationFrames ? b : a));
    const primaryTitle = formatDisplayText(primaryChunk.scene.on_screen_text);
    const dominantTitle = formatDisplayText(dominantChunk.scene.on_screen_text);

    if (
      primaryTitle &&
      Array.from(primaryTitle).length <= 74 &&
      !isDuplicateOrNearDuplicateLine(primaryTitle, previousPageTexts)
    ) {
      rawTitle = primaryTitle;
    } else if (dominantTitle && !isDuplicateOrNearDuplicateLine(dominantTitle, previousPageTexts)) {
      rawTitle = compactDisplayLine(dominantTitle, 74);
    } else {
      rawTitle = compactDisplayLine(primaryTitle || dominantTitle, 74);
    }
  }
  if (!rawTitle) {
    rawTitle = formatDisplayText(
      allShots.find((sh) => sh.text_windows.some((w) => w.kind === 'question' || w.kind === 'takeaway'))
        ?.text_windows.find((w) => w.kind === 'question' || w.kind === 'takeaway')?.text ??
        first.scene.on_screen_text ??
        kicker,
    );
  }
  const title = compactDisplayLine(rawTitle, 74);

  // Build progressive lines strictly from display strings first, then normalized fallback sentences
  const candidateLines: Array<{
    text: string;
    revealFrame: number;
    kind: PresentationPageLineKind;
    sceneId: string;
  }> = [];
  const seenInPage: string[] = [
    ...(title ? [title] : []),
    ...(takeawayFooter ? [takeawayFooter.text] : []),
  ];
  const seenAcrossBoundary = [...seenInPage, ...previousPageTexts];

  const tryPushLine = (
    rawText: string,
    revealFrame: number,
    kind: PresentationPageLineKind,
    sceneId: string,
  ): boolean => {
    const compacted = compactDisplayLine(rawText, lineCharCap);
    if (!compacted || !isCompleteKeyPoint(compacted)) return false;
    if (hasSpokenFormText(compacted)) return false;
    if (isDuplicateOrNearDuplicateLine(compacted, seenAcrossBoundary)) return false;
    seenAcrossBoundary.push(compacted);
    candidateLines.push({text: compacted, revealFrame, kind, sceneId});
    return true;
  };

  for (const chunk of chunks) {
    let chunkContributed = 0;
    const onScreen = formatDisplayText(chunk.scene.on_screen_text);
    if (onScreen && !chunk.isBlockTakeawayScene) {
      if (tryPushLine(onScreen, chunk.startFrame, onScreen.endsWith('?') ? 'question' : 'point', chunk.scene.id)) {
        chunkContributed += 1;
      }
    }

    for (const sh of chunk.shots) {
      for (const tw of sh.text_windows) {
        if (tw.kind !== 'question' && tw.kind !== 'takeaway') continue;
        // Skip the promoted footer takeaway so it renders once in takeawayFooter
        if (
          takeawayFooter &&
          chunk.scene.id === takeawayFooter.sceneId &&
          isDuplicateOrNearDuplicateLine(formatDisplayText(tw.text), [takeawayFooter.text])
        ) {
          continue;
        }
        if (
          tryPushLine(
            tw.text,
            chunk.scene.start_frame + tw.start_frame,
            tw.kind === 'question' ? 'question' : 'takeaway',
            chunk.scene.id,
          )
        ) {
          chunkContributed += 1;
        }
      }
    }

    // Add concise normalized narration points when a chunk needs progressive bullets
    // (or page currently has < 2 lines after collecting explicit text/windows).
    const sentences = splitSentences(chunk.scene.narration)
      .map((s) => formatDisplayText(s))
      .filter((s) => isCompleteKeyPoint(s) && !hasSpokenFormText(s));
    const hasSubstantive = sentences.some((s) => Array.from(s.split(/\s+/)).length >= 6);
    const revealFrames = alignSentenceRevealFrames(
      chunk.scene,
      chunk.startFrame,
      chunk.endFrame,
      sentences,
    );
    const needMoreFromChunk = chunkContributed === 0;
    if (needMoreFromChunk && !chunk.isBlockTakeawayScene) {
      for (let i = 0; i < sentences.length; i += 1) {
        if (candidateLines.length >= maxLines) break;
        const sentence = sentences[i];
        if (hasSubstantive && sentence.split(/\s+/).length <= 5 && i === 0) continue;
        if (kicker === R5_KICKERS.question && !sentence.endsWith('?')) continue;
        const pushed = tryPushLine(
          sentence,
          revealFrames[i] ?? chunk.startFrame,
          sentence.endsWith('?') ? 'question' : 'point',
          chunk.scene.id,
        );
        if (pushed && chunks.length > 1 && chunkContributed >= 1) {
          break; // 1-2 lines per constituent chunk across multi-scene pages
        }
        if (pushed) chunkContributed += 1;
      }
    }
  }

  // Ensure multi-chunk pages also have at least 2 progressive lines whenever speech gives clear subpoints
  if (candidateLines.length < 2) {
    for (const chunk of nonFooterChunks) {
      if (candidateLines.length >= Math.min(maxLines, 3)) break;
      const sentences = splitSentences(chunk.scene.narration)
        .map((s) => formatDisplayText(s))
        .filter((s) => isCompleteKeyPoint(s) && !hasSpokenFormText(s));
      const hasSubstantive = sentences.some((s) => s.split(/\s+/).length >= 6);
      const revealFrames = alignSentenceRevealFrames(
        chunk.scene,
        chunk.startFrame,
        chunk.endFrame,
        sentences,
      );
      for (let i = 0; i < sentences.length; i += 1) {
        if (candidateLines.length >= Math.min(maxLines, 3)) break;
        const sentence = sentences[i];
        if (hasSubstantive && sentence.split(/\s+/).length <= 5 && i === 0) continue;
        if (kicker === R5_KICKERS.question && !sentence.endsWith('?')) continue;
        tryPushLine(
          sentence,
          revealFrames[i] ?? chunk.startFrame,
          sentence.endsWith('?') ? 'question' : 'point',
          chunk.scene.id,
        );
      }
    }
  }

  // Last-resort guarantee: ensure at least 1 line (or 2 when page >= 6s) from normalized scene text
  if (candidateLines.length === 0) {
    const fallbackText =
      formatDisplayText(first.scene.on_screen_text) ||
      compactDisplayLine(first.scene.narration, lineCharCap);
    if (fallbackText && !hasSpokenFormText(fallbackText)) {
      candidateLines.push({
        text: fallbackText,
        revealFrame: startFrame,
        kind: fallbackText.endsWith('?') ? 'question' : 'point',
        sceneId: first.scene.id,
      });
    }
  }

  // Sort strictly ascending by revealFrame and space slightly so lines reveal crisply without clumping
  candidateLines.sort((a, b) => a.revealFrame - b.revealFrame);
  const cappedLines = candidateLines.slice(0, maxLines);

  const lines: PresentationPageLine[] = [];
  const seenKeywords: string[] = [];
  for (let i = 0; i < cappedLines.length; i += 1) {
    const c = cappedLines[i];
    const minReveal = i === 0 ? startFrame : lines[i - 1].revealFrame + 24;
    const clampedReveal = Math.min(
      endFrame - Math.max(15, (cappedLines.length - i) * 12),
      Math.max(startFrame, Math.max(c.revealFrame, minReveal)),
    );
    const effectiveReveal = i === 0 ? startFrame : clampedReveal;
    const keyword = pickApprovedKeywordForLine(chunks, c.sceneId, effectiveReveal, seenKeywords);
    lines.push({
      id: `page-${pageIndex}-L${i + 1}`,
      text: c.text,
      revealFrame: effectiveReveal,
      endFrame,
      kind: c.kind,
      sceneId: c.sceneId,
      iconKind: inferLineIconKind(c.text, c.kind),
      keyword,
    });
  }

  for (let i = 0; i < lines.length; i += 1) {
    const nextReveal =
      i < lines.length - 1
        ? lines[i + 1].revealFrame
        : takeawayFooter
          ? Math.max(lines[i].revealFrame + 15, takeawayFooter.revealFrame)
          : endFrame;
    lines[i] = {...lines[i], endFrame: Math.min(endFrame, nextReveal)};
  }

  // Sync page header kicker cleanly if mixed question/point lines ended up under question kicker
  if (
    kicker === R5_KICKERS.question &&
    lines.some((l) => l.kind !== 'question' && !l.text.endsWith('?'))
  ) {
    kicker = isProfUpdate ? R5_KICKERS.profUpdate : R5_KICKERS.point;
  }

  // Merge contiguous sceneSlices by scene id
  const sceneSlices: PresentationPageSceneSlice[] = chunks.map((c) => ({
    scene: c.scene,
    startFrame: c.startFrame,
    endFrame: c.endFrame,
  }));

  return {
    id: `R5_PAGE_${String(pageIndex + 1).padStart(2, '0')}_${first.scene.id}${
      last.scene.id !== first.scene.id ? `_${last.scene.id}` : ''
    }`,
    layoutKind,
    startFrame,
    endFrame,
    blockId: first.blockId,
    kicker,
    title,
    illustrationPath,
    mascotPath: mascotAsset?.path ?? null,
    mascotPose: mascotAsset?.pose ?? null,
    lines,
    takeawayFooter,
    sceneSlices,
    shotIds: allShots.map((sh) => sh.id),
  };
};

/**
 * Plans the top-level presentation timeline for an R5 video:
 * - Preserves 3D anatomy, mechanism ScaleChain/ZoomChain, Forest/Venn distributions, LabSheet, CreditCard, and Outro intact.
 * - Groups consecutive pageable card/story/takeaway shots within the same idea block into steady multi-line Pages.
 */
export const planPresentationTimeline = (
  scenes: readonly Scene[],
  r5Contract?: R5Contract | null,
  suppressedIllustrationPathsByScene?: ReadonlyMap<string, ReadonlySet<string>> | null,
  formatProfile: FormatProfile = 'youtube_long',
): PresentationTimelineSegment[] => {
  const portrait = formatProfile === 'vertical_clip';
  const maxLinesSplit = portrait ? MAX_LINES_SPLIT_9X16 : MAX_LINES_SPLIT_16X9;
  const maxLinesList = portrait ? MAX_LINES_LIST_9X16 : MAX_LINES_LIST_16X9;

  // Step 1: Decompose scenes into chronological anatomy3d, special scene_slice, and pageable_chunk segments.
  const rawSegments: InternalSegment[] = [];
  for (let sceneIndex = 0; sceneIndex < scenes.length; sceneIndex += 1) {
    const scene = scenes[sceneIndex];
    if (scene.visual === 'anatomy_3d' && scene.anatomy3d) {
      rawSegments.push({kind: 'anatomy3d', scene});
      continue;
    }
    const rawShots = scene.resolved_shots;
    if (!rawShots?.length) {
      throw new Error(`R5 scene ${scene.id} requires resolved_shots; legacy fallback is forbidden`);
    }
    const shots = rawShots.map(toResolvedShot);

    const hasDedicatedDistributionScene =
      scene.visual === 'brand_outro' ||
      shots.some(
        (sh) =>
          sh.component === 'ReferenceDistribution' &&
          selectReferenceDistributionMode(scene, sh) !== 'key_point_card',
      );

    if (hasDedicatedDistributionScene) {
      rawSegments.push({
        kind: 'scene_slice',
        id: `slice-${scene.id}-all`,
        scene,
        sceneIndex,
        startFrame: scene.start_frame,
        endFrame: scene.start_frame + scene.duration_frames,
        frameOffset: 0,
        shotIds: shots.map((s) => s.id),
      });
      continue;
    }

    // Group contiguous shots within this scene by pageable vs special
    let cursor = 0;
    while (cursor < shots.length) {
      const pageable = isPageableR5Shot(scene, shots[cursor]);
      let end = cursor + 1;
      while (end < shots.length && isPageableR5Shot(scene, shots[end]) === pageable) {
        end += 1;
      }
      const runShots = shots.slice(cursor, end);
      const isWholeScene = cursor === 0 && end === shots.length;
      const startFrame = isWholeScene
        ? scene.start_frame
        : scene.start_frame + runShots[0].start_frame;
      const endFrame = isWholeScene
        ? scene.start_frame + scene.duration_frames
        : scene.start_frame + runShots[runShots.length - 1].end_frame;

      if (!pageable) {
        rawSegments.push({
          kind: 'scene_slice',
          id: `slice-${scene.id}-${runShots[0].id}`,
          scene,
          sceneIndex,
          startFrame,
          endFrame,
          frameOffset: startFrame - scene.start_frame,
          shotIds: runShots.map((s) => s.id),
        });
      } else {
        const block = resolveSceneBlock(scene, runShots, r5Contract);
        const freshIllus = pickChunkFreshIllustration(
          scene,
          runShots,
          suppressedIllustrationPathsByScene ?? null,
        );
        rawSegments.push({
          kind: 'pageable_chunk',
          chunk: {
            scene,
            sceneIndex,
            shots: runShots,
            startFrame,
            endFrame,
            durationFrames: endFrame - startFrame,
            blockId: block.id,
            professionalUpdate: block.professionalUpdate,
            blockQuestionText: block.questionText,
            isBlockTakeawayScene: block.isTakeawayLine,
            freshIllustrationPath: freshIllus,
            hasQuestionWindow: runShots.some((s) => s.text_windows.some((w) => w.kind === 'question')),
            hasTakeawayWindow: runShots.some((s) => s.text_windows.some((w) => w.kind === 'takeaway')),
          },
        });
      }
      cursor = end;
    }
  }

  // Step 2: Partition contiguous pageable_chunk runs (same blockId) into PresentationPages.
  const timeline: PresentationTimelineSegment[] = [];
  let pageCounter = 0;
  let prevPageLines: string[] = [];

  let i = 0;
  while (i < rawSegments.length) {
    const seg = rawSegments[i];
    if (seg.kind !== 'pageable_chunk') {
      timeline.push(seg);
      i += 1;
      continue;
    }

    // Collect contiguous pageable_chunk run sharing blockId
    const run: PageableChunk[] = [seg.chunk];
    let j = i + 1;
    while (j < rawSegments.length) {
      const next = rawSegments[j];
      if (next.kind !== 'pageable_chunk') break;
      if (next.chunk.blockId !== run[0].blockId) break;
      run.push(next.chunk);
      j += 1;
    }

    // Preserve isolated single-shot chunks (e.g., 1-shot legacy/unit scenes, S19, S50_SH04, S52, S53) via R5ShotScene
    if (run.length === 1 && run[0].shots.length === 1) {
      const only = run[0];
      timeline.push({
        kind: 'scene_slice',
        id: `slice-${only.scene.id}-${only.shots[0].id}`,
        scene: only.scene,
        sceneIndex: only.sceneIndex,
        startFrame: only.startFrame,
        endFrame: only.endFrame,
        frameOffset: only.startFrame - only.scene.start_frame,
        shotIds: only.shots.map((s) => s.id),
      });
      i = j;
      continue;
    }

    // Partition `run` into balanced steady pages >= 8s where contiguous shots allow
    let groupStart = 0;
    while (groupStart < run.length) {
      const group: PageableChunk[] = [run[groupStart]];
      let groupFrames = run[groupStart].durationFrames;
      let groupLineEst = estimateChunkLineCost(run[groupStart]);
      let activeFreshIllus = run[groupStart].freshIllustrationPath;
      let groupEnd = groupStart + 1;

      while (groupEnd < run.length) {
        const nextChunk = run[groupEnd];
        const nextCost = estimateChunkLineCost(nextChunk);
        const currentSplit = Boolean(activeFreshIllus || nextChunk.freshIllustrationPath);
        const capLines = currentSplit ? maxLinesSplit : maxLinesList;
        const capFrames = currentSplit ? MAX_SPLIT_PAGE_FRAMES : MAX_PRESENTATION_PAGE_FRAMES;

        // If the previous group ended on an explicit block-takeaway closing slide, stop page here.
        if (group[group.length - 1].isBlockTakeawayScene) {
          break;
        }

        const isNextTrailingShortTakeaway =
          nextChunk.durationFrames < MIN_PRESENTATION_PAGE_FRAMES &&
          (nextChunk.isBlockTakeawayScene || groupEnd === run.length - 1);

        // Must merge if current page is shorter than 8s AND either nextChunk doesn't start a brand-new fresh illustration OR merging leaves both aligned cleanly.
        if (groupFrames < MIN_PRESENTATION_PAGE_FRAMES) {
          if (
            groupLineEst + nextCost > Math.max(capLines, 4) &&
            groupLineEst >= 2
          ) {
            break;
          }
          group.push(nextChunk);
          groupFrames += nextChunk.durationFrames;
          groupLineEst += nextCost;
          activeFreshIllus = choosePageIllustration(group);
          groupEnd += 1;
          continue;
        }

        // Absorb trailing short (< 8s) chunks (like S08=2.3s, S33=2.1s, S38=7.6s, S46=7.9s, S47=2.2s)
        // when the chunk doesn't introduce a distinct fresh illustration.
        if (
          isNextTrailingShortTakeaway &&
          (!nextChunk.freshIllustrationPath || nextChunk.durationFrames < MIN_PRESENTATION_PAGE_FRAMES) &&
          groupLineEst <= capLines
        ) {
          group.push(nextChunk);
          groupFrames += nextChunk.durationFrames;
          if (!nextChunk.isBlockTakeawayScene) groupLineEst += nextCost;
          activeFreshIllus = choosePageIllustration(group);
          groupEnd += 1;
          continue;
        }

        // Do not overwrite an already-steady (>=8s) page with a new fresh illustration from nextChunk.
        if (nextChunk.freshIllustrationPath && nextChunk.freshIllustrationPath !== activeFreshIllus) {
          break;
        }

        // Look ahead: if current group is ALREADY >= 8s (no fresh illus), and absorbing nextChunk
        // would leave a single <8s un-illustrated chunk right before a chunk with a NEW fresh illustration,
        // stop now so [nextChunk + shortChunk] merge cleanly instead of stranding the short chunk onto the fresh image!
        const chunkAfterNext = groupEnd + 1 < run.length ? run[groupEnd + 1] : null;
        if (
          !activeFreshIllus &&
          chunkAfterNext &&
          chunkAfterNext.durationFrames < MIN_PRESENTATION_PAGE_FRAMES &&
          !chunkAfterNext.freshIllustrationPath &&
          !chunkAfterNext.isBlockTakeawayScene &&
          (groupEnd + 2 >= run.length || Boolean(run[groupEnd + 2].freshIllustrationPath)) &&
          nextChunk.durationFrames + chunkAfterNext.durationFrames <= MAX_PRESENTATION_PAGE_FRAMES
        ) {
          break;
        }

        // Merge same-theme continuation chunk (e.g. S20+S21, S23+S24, S25+S26, S28+S29, S39+S40, S41+S42, S45+S46)
        if (
          groupFrames + nextChunk.durationFrames <= capFrames &&
          groupLineEst + nextCost <= capLines
        ) {
          group.push(nextChunk);
          groupFrames += nextChunk.durationFrames;
          groupLineEst += nextCost;
          activeFreshIllus = choosePageIllustration(group);
          groupEnd += 1;
          continue;
        }

        break;
      }

      const page = buildPageFromChunks(
        group,
        pageCounter,
        maxLinesSplit,
        maxLinesList,
        prevPageLines,
      );
      pageCounter += 1;
      prevPageLines = [
        page.title,
        ...page.lines.map((l) => l.text),
        ...(page.takeawayFooter ? [page.takeawayFooter.text] : []),
      ];
      timeline.push({kind: 'page', page});
      groupStart = groupEnd;
    }

    i = j;
  }

  return timeline;
};

/**
 * Counts visual screen/page changes per minute in the planned timeline (each mounted Sequence boundary).
 */
export const countPageTransitionsPerMinute = (
  timeline: readonly PresentationTimelineSegment[],
  totalDurationFrames: number,
  fps = 30,
): number => {
  if (timeline.length <= 1 || totalDurationFrames <= 0) return 0;
  const minutes = totalDurationFrames / fps / 60;
  return Number(((timeline.length - 1) / minutes).toFixed(2));
};

/**
 * Counts legacy shot-by-shot cuts per minute across raw scenes + resolved_shots (Before baseline).
 */
export const countLegacyShotTransitionsPerMinute = (
  scenes: readonly Scene[],
  totalDurationFrames: number,
  fps = 30,
): number => {
  if (totalDurationFrames <= 0) return 0;
  let unitCount = 0;
  for (const scene of scenes) {
    if (scene.visual === 'anatomy_3d') {
      unitCount += 1;
    } else {
      unitCount += Math.max(1, scene.resolved_shots?.length ?? 0);
    }
  }
  if (unitCount <= 1) return 0;
  const minutes = totalDurationFrames / fps / 60;
  return Number(((unitCount - 1) / minutes).toFixed(2));
};
