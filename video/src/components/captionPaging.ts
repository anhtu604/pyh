// Word-lit captions for style A: line breaking by character budget and first-use glossary highlight.
import type {StyleFormat} from '../style/pyhStyle';
import {pyhCaptions} from '../style/pyhStyle';

export type TimedWord = {text: string; start_frame: number; end_frame: number};
export type CaptionLine = {index: number; text: string}[];
export type CaptionPage = {startIndex: number; lines: CaptionLine[]};

const SENTENCE_END = /[.!?;…]$/;
const CLAUSE_END = /[,:]$/;
const SINGLE_NEGATIONS = new Set(['không', 'chưa', 'đừng', 'chẳng', 'chớ', 'chả']);
const DOUBLE_NEGATIONS = new Set(['không phải', 'không nên', 'đừng có']);

const normNegationWord = (value: string): string =>
  value.toLowerCase().replace(/[.,:;!?…"“”()'‘’\[\]–—-]/g, '');

/** Number of trailing negation words at boundary `end` (0 when safe to break). */
export const negationTailLength = (words: readonly string[], end: number): number => {
  if (end <= 0 || end >= words.length) return 0;
  if (SENTENCE_END.test(words[end - 1])) return 0;
  const last = normNegationWord(words[end - 1]);
  if (end >= 2 && !SENTENCE_END.test(words[end - 2])) {
    const pair = `${normNegationWord(words[end - 2])} ${last}`;
    if (DOUBLE_NEGATIONS.has(pair)) return 2;
  }
  return SINGLE_NEGATIONS.has(last) ? 1 : 0;
};

/** True when breaking a page right after `words[end - 1]` would strand a Vietnamese negation phrase. */
export const endsWithNegation = (words: readonly string[], end: number): boolean =>
  negationTailLength(words, end) > 0;

const startsWithNegation = (words: readonly string[], start: number): boolean => {
  if (start < 0 || start >= words.length) return false;
  const first = normNegationWord(words[start]);
  if (SINGLE_NEGATIONS.has(first)) return true;
  if (start + 1 < words.length && !SENTENCE_END.test(words[start])) {
    return DOUBLE_NEGATIONS.has(`${first} ${normNegationWord(words[start + 1])}`);
  }
  return false;
};

/** Partition by meaning, with no short orphan pages; balance two-line pages.
 * Never end a page on a Vietnamese negation phrase; keep it with the clause it negates.
 * Reject impossible inputs rather than emitting an orphan page or inventing words. */
export const paginateCaptions = (words: readonly string[], maxCharsPerLine: number, maxLines = 2): CaptionPage[] => {
  if (!words.length) return [];
  if (words.length < 4) throw new Error('Style captions require at least four words; merge this fragment with adjacent speech.');
  const length = (a: number, b: number) => words.slice(a, b).join(' ').length;
  const split = (a: number, b: number): number[] | undefined => {
    if (length(a, b) <= maxCharsPerLine || b - a === 1) return [b];
    if (maxLines < 2) return undefined;
    let best: number | undefined;
    let cost = Infinity;
    for (let k = a + 1; k < b; k++) {
      if (length(a, k) > maxCharsPerLine || length(k, b) > maxCharsPerLine) continue;
      const negationPenalty = endsWithNegation(words, k) ? 12 : 0;
      const beforeNegBonus = (CLAUSE_END.test(words[k - 1]) || SENTENCE_END.test(words[k - 1])) && startsWithNegation(words, k) ? 6 : 0;
      const c = Math.abs(length(a, k) - length(k, b)) - (CLAUSE_END.test(words[k - 1]) ? 4 : 0) + negationPenalty - beforeNegBonus;
      if (c < cost) {best = k; cost = c;}
    }
    return best === undefined ? undefined : [best, b];
  };
  const costs = Array(words.length + 1).fill(Infinity) as number[];
  const choices = new Map<number, {end: number; breaks: number[]}>();
  costs[words.length] = 0;
  for (let a = words.length - 1; a >= 0; a--) {
    for (let b = a + 1; b <= words.length; b++) {
      // Never end a page on a negation phrase (it would invert the meaning of the next page).
      if (endsWithNegation(words, b)) continue;
      const breaks = split(a, b);
      if (!breaks) continue;
      // A short whole input is unavoidable; otherwise require >=4 words per page,
      // allowing a heavily penalized fallback only when shifting a negation phrase to the next page.
      let shortNegationFallback = 0;
      if (b - a < 4 && words.length >= 4) {
        const allowForNegation = startsWithNegation(words, b) || (startsWithNegation(words, a) && b === words.length);
        if (!allowForNegation) continue;
        shortNegationFallback = 2000;
      }
      const sentence = SENTENCE_END.test(words[b - 1]);
      const clause = CLAUSE_END.test(words[b - 1]);
      const internalStops = words.slice(a, b - 1).filter((w) => SENTENCE_END.test(w)).length;
      let internalNegClauses = 0;
      for (let i = a + 1; i < b; i++) {
        if (CLAUSE_END.test(words[i - 1]) && startsWithNegation(words, i)) internalNegClauses += 1;
      }
      const beforeNegationBonus = (clause || sentence) && startsWithNegation(words, b) ? -16 : 0;
      const cost = costs[b] + 100 + (sentence || b === words.length ? 0 : 24)
        + internalStops * 160 + internalNegClauses * 120 + (clause ? -8 : 0)
        + beforeNegationBonus + shortNegationFallback;
      if (cost < costs[a]) {costs[a] = cost; choices.set(a, {end: b, breaks});}
    }
  }
  if (!choices.has(0)) throw new Error('Caption text cannot fit the line budget with at least four words per page.');
  const pages: CaptionPage[] = [];
  for (let a = 0; a < words.length;) {
    const {end, breaks} = choices.get(a)!;
    let cursor = a;
    const lines = breaks.map((b) => {
      const line = words.slice(cursor, b).map((text, i) => ({text, index: cursor + i}));
      cursor = b; return line;
    });
    pages.push({startIndex: a, lines}); a = end;
  }
  return pages;
};

/** Shorts 9:16 paging with a negation-safe chunking fallback for short (<4 words) or over-budget inputs. */
export const paginateShortsCaptions = (words: readonly string[], maxCharsPerLine: number, maxLines = 2): CaptionPage[] => {
  try {
    return paginateCaptions(words, maxCharsPerLine, maxLines);
  } catch {
    if (!words.length) return [];
    const pages: CaptionPage[] = [];
    const perPage = 6;
    for (let i = 0; i < words.length;) {
      let end = Math.min(words.length, i + perPage);
      while (end > i && endsWithNegation(words, end)) {
        end -= negationTailLength(words, end);
      }
      if (end === i) {
        end = Math.min(words.length, i + perPage);
        while (end < words.length && endsWithNegation(words, end)) {
          end += 1;
        }
      }
      const chunk = words.slice(i, end).map((text, off) => ({index: i + off, text}));
      const split = Math.ceil(chunk.length / 2);
      const lines = [chunk.slice(0, split), chunk.slice(split)].filter((l) => l.length > 0);
      pages.push({startIndex: i, lines});
      i = end;
    }
    return pages;
  }
};
export const pageAtFrame = (pages: readonly CaptionPage[], words: readonly TimedWord[], frame: number): CaptionPage | undefined =>
  [...pages].reverse().find((p) => frame >= words[p.startIndex].start_frame) ?? pages[0];

const norm = (value: string): string => value.toLowerCase().replace(/[.,:;!?…"“”()]/g, '');

/** Word indices that belong to the first appearance of each glossary term (multi-word terms allowed). */
export const firstUseTermWords = (words: readonly string[], terms: readonly string[]): Set<number> => {
  const result = new Set<number>();
  const normalized = words.map(norm);
  terms.forEach((term) => {
    const parts = term.split(/\s+/).map(norm).filter(Boolean);
    if (!parts.length) return;
    for (let start = 0; start + parts.length <= words.length; start++) {
      if (parts.every((part, offset) => normalized[start + offset] === part)) {
        parts.forEach((_, offset) => result.add(start + offset));
        return;
      }
    }
  });
  return result;
};

/** Even word timing for samples without TTS timing. */
export const evenWordTiming = (text: string, firstFrame: number, framesPerWord: number, hold = framesPerWord - 2): TimedWord[] =>
  text.trim().split(/\s+/).filter(Boolean).map((word, i) => ({
    text: word, start_frame: firstFrame + i * framesPerWord, end_frame: firstFrame + i * framesPerWord + hold}));

export const captionLimits = (format: StyleFormat) => pyhCaptions[format];

