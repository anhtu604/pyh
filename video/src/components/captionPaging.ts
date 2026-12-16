// Word-lit captions for style A: line breaking by character budget and first-use glossary highlight.
import type {StyleFormat} from '../style/pyhStyle';
import {pyhCaptions} from '../style/pyhStyle';

export type TimedWord = {text: string; start_frame: number; end_frame: number};
export type CaptionLine = {index: number; text: string}[];
export type CaptionPage = {startIndex: number; lines: CaptionLine[]};

const SENTENCE_END = /[.!?;…]$/;
const CLAUSE_END = /[,:]$/;
const PUNCT_END = /[.!?;:,…]$/;
const SINGLE_NEGATIONS = new Set(['không', 'chưa', 'đừng', 'chẳng', 'chớ', 'chả']);
const DOUBLE_NEGATIONS = new Set(['không phải', 'không nên', 'đừng có']);

/**
 * Common Vietnamese two-syllable compounds and medical/anatomical noun phrases that must not
 * be split across 9:16 subtitle line or page boundaries. Superset of Python
 * `workflows/subtitles.py::_VI_UNBREAKABLE_COMPOUNDS`.
 */
export const VI_UNBREAKABLE_COMPOUNDS: ReadonlySet<string> = new Set([
  // Shared with Python SRT subtitle QA (workflows/subtitles.py)
  'nghiên cứu', 'bác sĩ', 'bệnh nhân', 'ung thư', 'khối u', 'điều trị',
  'tế bào', 'cơ quan', 'cơ thể', 'dinh dưỡng', 'sức khỏe', 'sức khoẻ',
  'xét nghiệm', 'hóa trị', 'hoá trị', 'xạ trị', 'phẫu thuật', 'lâm sàng',
  'bằng chứng', 'tổng quan', 'phân tích', 'dữ liệu', 'nguy cơ', 'tác dụng',
  'miễn dịch', 'chuyển hóa', 'chuyển hoá', 'huyết áp', 'đường huyết',
  'mỡ máu', 'men gan', 'suy thận', 'tiêu hóa', 'tiêu hoá',
  // Anatomical, clinical, and preventive-health compounds
  'âm đạo', 'hậu môn', 'niêm mạc', 'thực quản', 'dạ dày', 'ruột non', 'ruột già',
  'túi mật', 'động mạch', 'tĩnh mạch', 'mao mạch', 'mạch máu', 'bạch cầu', 'hồng cầu',
  'tiểu cầu', 'kháng thể', 'kháng nguyên', 'bạch huyết', 'tủy xương', 'xương khớp',
  'bề mặt', 'lớp da', 'vết thương', 'tổn thương', 'hàng rào', 'đường máu',
  'tinh dịch', 'dịch tiết', 'máu mới', 'bào tương', 'ty thể', 'tinh thể',
  'sỏi thận', 'viêm gan', 'xơ gan', 'suy gan', 'gan nhiễm', 'nhiễm mỡ',
  'dự phòng', 'phơi nhiễm', 'truyền nhiễm', 'ngoại trú', 'nội trú', 'nội soi',
  'cấp cứu', 'bệnh viện', 'phòng khám', 'chuyên khoa', 'cơ sở', 'y tế',
  'chỉ định', 'kê đơn', 'liệu trình', 'hướng dẫn', 'khuyến cáo', 'triệu chứng',
  'tác nhân', 'vi rút', 'vi khuẩn', 'nhiễm trùng', 'nhiễm khuẩn', 'tái khám',
  'đánh giá', 'theo dõi', 'sơ cứu', 'xử trí', 'cân nhắc', 'liên hệ',
  'tiếp xúc', 'quan hệ', 'bao cao', 'cao su', 'kim tiêm', 'xà phòng',
  'vòi nước', 'nước sạch', 'nặn bóp', 'xuyên da', 'chảy máu', 'chức năng',
  'người bệnh', 'đội ngũ', 'tình trạng', 'kết quả', 'thời gian', 'thời điểm',
  'tình huống', 'bối cảnh', 'phản ứng', 'cửa sổ', 'khẩu phần', 'năng lượng',
  'chất béo', 'tinh bột', 'thực phẩm', 'bổ sung', 'a xít', 'axit uric',
  // High-frequency Vietnamese two-syllable compounds
  'sự cố', 'khả năng', 'hướng chuyển', 'bắt đầu', 'kết thúc', 'xảy ra',
  'có thể', 'cần thiết', 'quan trọng', 'liên tục', 'thường quy', 'lý tưởng',
  'cụ thể', 'trực tiếp', 'tự nhiên', 'an toàn', 'nghiêm trọng', 'khẩn cấp',
  'chính xác', 'tối đa', 'tối thiểu', 'mỗi ngày', 'hằng ngày', 'hàng ngày',
  'bên trong', 'bên ngoài', 'ngoài đường', 'tại chỗ', 'tại nhà', 'ban đầu',
  'tiếp theo', 'trước khi', 'sau khi', 'trong khi', 'bởi vì', 'tuy nhiên',
  'ngoài ra', 'nghĩa là', 'tức là', 'hoặc là', 'càng sớm', 'càng tốt',
  'đầy đủ', 'rõ ràng', 'thực tế', 'hiện nay', 'lúc này', 'lập tức',
  'chưa chắc', 'vẫn còn', 'nhiều người', 'người lớn', 'trẻ em', 'phụ nữ',
  'nam giới', 'gia đình', 'cộng đồng', 'thói quen', 'giấc ngủ', 'vận động',
  'cân nặng', 'chiều cao', 'độ tuổi', 'thông tin', 'lời khuyên', 'câu hỏi',
  'vấn đề', 'điều kiện', 'trường hợp', 'mức độ', 'tỷ lệ', 'tỉ lệ',
  'giai đoạn', 'quá trình', 'hoạt động', 'cấu trúc', 'hệ thống', 'phần trăm',
  'nguyên nhân', 'hậu quả', 'biện pháp', 'phương pháp', 'ảnh hưởng', 'liên quan',
  'hầu hết', 'tất cả', 'một số', 'hôm nay', 'ngày mai',
]);

const VI_TENS_PREFIXES = new Set(['hai', 'ba', 'bốn', 'năm', 'sáu', 'bảy', 'tám', 'chín']);
const VI_NUMBER_CONNECTORS = new Set(['mươi', 'mười', 'linh', 'lẻ', 'trăm', 'nghìn', 'ngàn', 'phẩy']);
const VI_ONES_WORDS = new Set([
  'một', 'mốt', 'hai', 'ba', 'bốn', 'tư', 'năm', 'lăm', 'nhăm', 'sáu', 'bảy', 'tám', 'chín',
]);
const VI_MEASURE_UNITS = new Set([
  'giờ', 'phút', 'giây', 'ngày', 'tuần', 'tháng', 'năm', 'tuổi',
  'gam', 'mg', 'mcg', 'kg', 'g', 'lít', 'ml', 'lần', 'viên', 'liều', 'độ', 'phần', 'lượt',
]);
const VI_CLAUSE_STARTERS = new Set(['và', 'hoặc', 'hay', 'nhưng', 'rồi', 'nếu', 'khi', 'để', 'vì', 'nên', 'mà']);
const MAX_PORTRAIT_CAPTION_CHARS = 28;

const isVietnameseNumberToken = (token: string): boolean =>
  /^\d+(?:[.,]\d+)?$/.test(token) ||
  VI_ONES_WORDS.has(token) ||
  token === 'mươi' ||
  token === 'mười' ||
  token === 'chục' ||
  token === 'trăm' ||
  token === 'nghìn' ||
  token === 'ngàn';

const normNegationWord = (value: string): string =>
  value.toLowerCase().replace(/[.,:;!?…"“”()'‘’\[\]–—-]/g, '');

/**
 * True when breaking right between `words[boundary - 1]` and `words[boundary]` would split
 * a known Vietnamese compound word, medical/anatomical noun phrase, or spoken number+unit phrase.
 */
export const splitsVietnameseCompound = (words: readonly string[], boundary: number): boolean => {
  if (boundary <= 0 || boundary >= words.length) return false;
  if (PUNCT_END.test(words[boundary - 1].trim())) return false;
  const left = normNegationWord(words[boundary - 1]);
  const right = normNegationWord(words[boundary]);
  if (!left || !right) return false;
  if (VI_UNBREAKABLE_COMPOUNDS.has(`${left} ${right}`)) return true;
  if (VI_TENS_PREFIXES.has(left) && right === 'mươi') return true;
  if (VI_NUMBER_CONNECTORS.has(left) && VI_ONES_WORDS.has(right)) return true;
  if (isVietnameseNumberToken(left) && VI_MEASURE_UNITS.has(right)) return true;
  return false;
};

const startsClauseAfterBreak = (words: readonly string[], boundary: number): boolean => {
  if (boundary <= 0 || boundary >= words.length) return false;
  if (splitsVietnameseCompound(words, boundary)) return false;
  return VI_CLAUSE_STARTERS.has(normNegationWord(words[boundary]));
};

export type PaginateCaptionsOptions = {
  /** Protect Vietnamese compounds & prefer phrase boundaries (default true for 9:16 budgets <= 28 chars). */
  readonly protectVietnameseCompounds?: boolean;
};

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
 * For 9:16 subtitles, avoid splitting Vietnamese compound words across lines or pages.
 * Reject impossible inputs rather than emitting an orphan page or inventing words. */
export const paginateCaptions = (
  words: readonly string[],
  maxCharsPerLine: number,
  maxLines = 2,
  options?: PaginateCaptionsOptions,
): CaptionPage[] => {
  if (!words.length) return [];
  if (words.length < 4) throw new Error('Style captions require at least four words; merge this fragment with adjacent speech.');
  const protectCompounds = options?.protectVietnameseCompounds ?? maxCharsPerLine <= MAX_PORTRAIT_CAPTION_CHARS;
  const length = (a: number, b: number) => words.slice(a, b).join(' ').length;
  const split = (a: number, b: number): number[] | undefined => {
    if (length(a, b) <= maxCharsPerLine || b - a === 1) return [b];
    if (maxLines < 2) return undefined;
    let best: number | undefined;
    let cost = Infinity;
    for (let k = a + 1; k < b; k++) {
      if (length(a, k) > maxCharsPerLine || length(k, b) > maxCharsPerLine) continue;
      const negationPenalty = endsWithNegation(words, k) ? 12 : 0;
      const compoundPenalty = protectCompounds && splitsVietnameseCompound(words, k) ? 80 : 0;
      const punctBonus = CLAUSE_END.test(words[k - 1])
        ? (protectCompounds ? 10 : 4)
        : (protectCompounds && SENTENCE_END.test(words[k - 1]) ? 10 : 0);
      const clauseStarterBonus = protectCompounds && startsClauseAfterBreak(words, k) ? 4 : 0;
      const beforeNegBonus = (CLAUSE_END.test(words[k - 1]) || SENTENCE_END.test(words[k - 1])) && startsWithNegation(words, k) ? 6 : 0;
      const c = Math.abs(length(a, k) - length(k, b)) - punctBonus - clauseStarterBonus + negationPenalty + compoundPenalty - beforeNegBonus;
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
      const pageCompoundPenalty = protectCompounds && splitsVietnameseCompound(words, b) ? 500 : 0;
      const lineCompoundPenalty = protectCompounds && breaks.length === 2 && splitsVietnameseCompound(words, breaks[0]) ? 260 : 0;
      const clauseStarterBonus = protectCompounds && startsClauseAfterBreak(words, b) ? -6 : 0;
      const clauseBonus = clause ? (protectCompounds ? -14 : -8) : 0;
      const cost = costs[b] + 100 + (sentence || b === words.length ? 0 : 24)
        + internalStops * 160 + internalNegClauses * 120 + clauseBonus
        + beforeNegationBonus + clauseStarterBonus
        + pageCompoundPenalty + lineCompoundPenalty + shortNegationFallback;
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

/** Shorts 9:16 paging with a negation- and compound-safe chunking fallback for short (<4 words) or over-budget inputs. */
export const paginateShortsCaptions = (words: readonly string[], maxCharsPerLine: number, maxLines = 2): CaptionPage[] => {
  try {
    return paginateCaptions(words, maxCharsPerLine, maxLines, {protectVietnameseCompounds: true});
  } catch {
    if (!words.length) return [];
    const pages: CaptionPage[] = [];
    const perPage = 6;
    for (let i = 0; i < words.length;) {
      let end = Math.min(words.length, i + perPage);
      while (end > i && (endsWithNegation(words, end) || splitsVietnameseCompound(words, end))) {
        const tail = negationTailLength(words, end);
        end -= tail > 0 ? tail : 1;
      }
      if (end === i) {
        end = Math.min(words.length, i + perPage);
        while (end < words.length && (endsWithNegation(words, end) || splitsVietnameseCompound(words, end))) {
          end += 1;
        }
      }
      const chunk = words.slice(i, end).map((text, off) => ({index: i + off, text}));
      let splitIdx = Math.ceil(chunk.length / 2);
      if (chunk.length >= 2 && splitsVietnameseCompound(words, i + splitIdx)) {
        const candidates = [splitIdx - 1, splitIdx + 1].filter(
          (k) => k > 0 && k < chunk.length && !splitsVietnameseCompound(words, i + k),
        );
        if (candidates.length > 0) {
          splitIdx = candidates[0];
        }
      }
      const lines = [chunk.slice(0, splitIdx), chunk.slice(splitIdx)].filter((l) => l.length > 0);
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

