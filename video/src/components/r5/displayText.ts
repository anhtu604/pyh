/**
 * General Vietnamese display-text normalization, spoken-form detection, and deduplication.
 * Ensures on-screen presentation pages show compact display text (DD/MM/YYYY, MM/YYYY,
 * digits, standard Latin/medical terms) rather than TTS voice-prep / spoken-form text.
 */

const PHONETIC_REPLACEMENTS: ReadonlyArray<readonly [RegExp, string]> = [
  [/ét[\s-]+pen/gi, 'ESPEN'],
  [/prô[\s-]+tê[\s-]+in/gi, 'protein'],
  [/a[\s-]+xít\s+a[\s-]+min/gi, 'axit amin'],
  [/gli[\s-]+xê[\s-]+rôn/gi, 'glycerol'],
  [/lác[\s-]+tát/gi, 'lactate'],
  [/ca[\s-]+xe[\s-]+xi[\s-]+a/gi, 'cachexia'],
  [/xê[\s-]+tôn/gi, 'ketone'],
  [/in[\s-]+xu[\s-]+lin/gi, 'insulin'],
];

const SINGLE_DIGIT_MAP: Record<string, number> = {
  'không': 0,
  'một': 1,
  'mốt': 1,
  'hai': 2,
  'ba': 3,
  'bốn': 4,
  'tư': 4,
  'năm': 5,
  'lăm': 5,
  'nhăm': 5,
  'sáu': 6,
  'bảy': 7,
  'bẩy': 7,
  'tám': 8,
  'chín': 9,
};

const TEEN_TENS_PREFIX_WORDS = [
  'mười\\s+lăm',
  'mười\\s+một',
  'mười\\s+hai',
  'mười\\s+ba',
  'mười\\s+bốn',
  'mười\\s+tư',
  'mười\\s+sáu',
  'mười\\s+bảy',
  'mười\\s+bẩy',
  'mười\\s+tám',
  'mười\\s+chín',
  'mười',
  '(?:hai|ba|bốn|năm|sáu|bảy|bẩy|tám|chín)\\s+mươi(?:\\s+(?:mốt|tư|lăm|nhăm|một|hai|ba|bốn|sáu|bảy|bẩy|tám|chín))?',
  '(?:hai|ba|bốn|năm|sáu|bảy|bẩy|tám|chín)\\s+(?:mốt|tư|lăm|một|hai|ba|bốn|sáu|bảy|bẩy|tám|chín)',
  'không|một|hai|ba|bốn|tư|năm|sáu|bảy|bẩy|tám|chín',
];

const SPOKEN_99_PATTERN = `(?:${TEEN_TENS_PREFIX_WORDS.join('|')})`;
const SPOKEN_999_PATTERN =
  `(?:(?:một|hai|ba|bốn|năm|sáu|bảy|bẩy|tám|chín)\\s+trăm(?:\\s+(?:lẻ|linh)\\s+${SPOKEN_99_PATTERN}|\\s+${SPOKEN_99_PATTERN})?|${SPOKEN_99_PATTERN})`;

const SPOKEN_YEAR_PATTERN =
  `(?:hai\\s+(?:nghìn|ngàn)\\s+không\\s+trăm\\s+${SPOKEN_99_PATTERN}|hai\\s+(?:nghìn|ngàn)\\s+linh\\s+(?:một|hai|ba|bốn|tư|năm|sáu|bảy|bẩy|tám|chín)|một\\s+(?:nghìn|ngàn)\\s+chín\\s+trăm\\s+${SPOKEN_99_PATTERN})`;

export const parseSpokenVietnameseInt = (phrase: string): number | null => {
  const tokens = phrase
    .toLocaleLowerCase('vi-VN')
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  if (tokens.length === 0) return null;

  // Handle years 1900-2099
  const joined = tokens.join(' ');
  const y2kMatch = joined.match(/^hai\s+(?:nghìn|ngàn)\s+không\s+trăm\s+(.+)$/);
  if (y2kMatch) {
    const tail = parseSpokenVietnameseInt(y2kMatch[1]);
    return tail !== null && tail >= 0 && tail <= 99 ? 2000 + tail : null;
  }
  const y2kLinhMatch = joined.match(/^hai\s+(?:nghìn|ngàn)\s+(?:lẻ|linh)\s+(.+)$/);
  if (y2kLinhMatch) {
    const tail = parseSpokenVietnameseInt(y2kLinhMatch[1]);
    return tail !== null && tail >= 0 && tail <= 9 ? 2000 + tail : null;
  }
  const y19Match = joined.match(/^một\s+(?:nghìn|ngàn)\s+chín\s+trăm\s+(.+)$/);
  if (y19Match) {
    const tail = parseSpokenVietnameseInt(y19Match[1]);
    return tail !== null && tail >= 0 && tail <= 99 ? 1900 + tail : null;
  }

  let idx = 0;
  let total = 0;

  // Hundreds
  if (tokens.length >= 2 && tokens[1] === 'trăm') {
    const h = SINGLE_DIGIT_MAP[tokens[0]];
    if (h === undefined || h === 0) return null;
    total += h * 100;
    idx = 2;
    if (idx >= tokens.length) return total;
    if (tokens[idx] === 'lẻ' || tokens[idx] === 'linh') {
      idx += 1;
      if (idx !== tokens.length - 1) return null;
      const u = SINGLE_DIGIT_MAP[tokens[idx]];
      return u !== undefined ? total + u : null;
    }
  }

  const rest = tokens.slice(idx);
  if (rest.length === 0) return total;
  if (rest.length === 1) {
    if (rest[0] === 'mười') return total + 10;
    const d = SINGLE_DIGIT_MAP[rest[0]];
    return d !== undefined ? total + d : null;
  }
  if (rest.length === 2 && rest[0] === 'mười') {
    const u = SINGLE_DIGIT_MAP[rest[1]];
    return u !== undefined ? total + 10 + u : null;
  }
  if (rest.length >= 2 && rest[1] === 'mươi') {
    const tens = SINGLE_DIGIT_MAP[rest[0]];
    if (tens === undefined || tens < 2) return null;
    if (rest.length === 2) return total + tens * 10;
    if (rest.length === 3) {
      const u = SINGLE_DIGIT_MAP[rest[2]];
      return u !== undefined ? total + tens * 10 + u : null;
    }
    return null;
  }
  // Colloquial tens without "mươi": "hai lăm", "ba hai", "bốn mốt"
  if (rest.length === 2) {
    const tens = SINGLE_DIGIT_MAP[rest[0]];
    const u = SINGLE_DIGIT_MAP[rest[1]];
    if (tens !== undefined && tens >= 2 && u !== undefined) {
      return total + tens * 10 + u;
    }
  }
  return null;
};

const pad2 = (n: number): string => String(n).padStart(2, '0');

const normalizeUnitText = (unitRaw: string): string => {
  const lower = unitRaw.toLocaleLowerCase('vi-VN').replace(/\s+/g, ' ').trim();
  if (lower === 'gam' || lower === 'g') return 'g';
  if (lower === 'ki lô gam' || lower === 'ki-lô-gam' || lower === 'kg') return 'kg';
  if (lower === 'mi li gam' || lower === 'mg') return 'mg';
  if (lower === 'mi li lít' || lower === 'ml') return 'ml';
  if (lower === 'phần trăm' || lower === '%') return '%';
  return lower;
};

const WB_START = '(?:^|(?<=[\\s(\\[,:;–-]))';
const WB_END = '(?=[.,;!?:)\\s]|$)';

const DATE_DMY_RE = new RegExp(
  `${WB_START}ngày\\s+(${SPOKEN_99_PATTERN}|\\d{1,2})\\s+tháng\\s+(${SPOKEN_99_PATTERN}|\\d{1,2})\\s+năm\\s+(${SPOKEN_YEAR_PATTERN}|\\d{4})${WB_END}`,
  'gi',
);
const DATE_FIND_DMY_RE = new RegExp(
  `${WB_START}ngày\\s+tìm\\s+(${SPOKEN_99_PATTERN}|\\d{1,2})\\s+tháng\\s+(${SPOKEN_99_PATTERN}|\\d{1,2})\\s+năm\\s+(${SPOKEN_YEAR_PATTERN}|\\d{4})${WB_END}`,
  'gi',
);
const MONTH_YEAR_RE = new RegExp(
  `${WB_START}tháng\\s+(${SPOKEN_99_PATTERN}|\\d{1,2})\\s+năm\\s+(${SPOKEN_YEAR_PATTERN}|\\d{4})${WB_END}`,
  'gi',
);
const YEAR_ONLY_RE = new RegExp(`${WB_START}năm\\s+(${SPOKEN_YEAR_PATTERN})${WB_END}`, 'gi');
const DECIMAL_WITH_UNIT_RE = new RegExp(
  `${WB_START}(${SPOKEN_99_PATTERN}|\\d+)\\s+phẩy\\s+(${SPOKEN_99_PATTERN}|\\d+)\\s*(gam|ki[\\s-]+lô[\\s-]+gam|mi[\\s-]+li[\\s-]+gam|mi[\\s-]+li[\\s-]+lít|phần\\s+trăm|g|kg|mg|ml|%)?${WB_END}`,
  'gi',
);
const PER_KG_SPOKEN_RE = new RegExp(
  `${WB_START}(${SPOKEN_999_PATTERN}|\\d+(?:,\\d+)?)\\s+gam\\s+(?:cho\\s+)?mỗi\\s+ki[\\s-]+lô[\\s-]+gam(?:\\s+cân\\s+nặng)?(?:\\s+(?:mỗi|một)\\s+ngày)?${WB_END}`,
  'gi',
);
const GRADE_RE = new RegExp(`${WB_START}độ\\s+(${SPOKEN_99_PATTERN})${WB_END}`, 'gi');

const COUNTABLE_NOUN_PATTERN =
  '(?:người\\s+bệnh|bệnh\\s+nhân|người|nghiên\\s+cứu|tổng\\s+quan|nhóm|tuần|chu\\s+kỳ|tháng|năm|ngày|gam|ki[\\s-]+lô[\\s-]+gam|mi[\\s-]+li[\\s-]+gam|lần|bữa|ca|món|phần\\s+trăm|RCT)';
const COUNT_WITH_NOUN_RE = new RegExp(
  `(?:^|(?<=[\\s(\\[,:;–-]))(${SPOKEN_999_PATTERN})\\s+(${COUNTABLE_NOUN_PATTERN})(?=[\\s.,;!?):\\-]|$)`,
  'gi',
);

const parseIntOrSpoken = (raw: string): number | null => {
  const trimmed = raw.trim();
  if (/^\d+$/.test(trimmed)) return Number.parseInt(trimmed, 10);
  return parseSpokenVietnameseInt(trimmed);
};

/**
 * Converts voice-prep / spoken-form Vietnamese phrases (spelled-out dates, numbers,
 * units, and phonetic hyphens) into clean display form without mutating meaning.
 */
export const formatDisplayText = (raw: string | null | undefined): string => {
  let text = (raw ?? '').replace(/\s+/g, ' ').trim();
  if (!text) return '';

  // 1. Revert phonetic hyphenations first.
  for (const [pattern, replacement] of PHONETIC_REPLACEMENTS) {
    text = text.replace(pattern, replacement);
  }

  // 2. Spoken full dates: "ngày tìm DD tháng MM năm YYYY" / "ngày DD tháng MM năm YYYY"
  text = text.replace(DATE_FIND_DMY_RE, (full, dRaw: string, mRaw: string, yRaw: string) => {
    const d = parseIntOrSpoken(dRaw);
    const m = parseIntOrSpoken(mRaw);
    const y = parseIntOrSpoken(yRaw);
    if (d !== null && m !== null && y !== null && d >= 1 && d <= 31 && m >= 1 && m <= 12) {
      return `ngày tìm ${pad2(d)}/${pad2(m)}/${y}`;
    }
    return full;
  });

  text = text.replace(DATE_DMY_RE, (full, dRaw: string, mRaw: string, yRaw: string) => {
    const d = parseIntOrSpoken(dRaw);
    const m = parseIntOrSpoken(mRaw);
    const y = parseIntOrSpoken(yRaw);
    if (d !== null && m !== null && y !== null && d >= 1 && d <= 31 && m >= 1 && m <= 12) {
      return `${pad2(d)}/${pad2(m)}/${y}`;
    }
    return full;
  });

  // 3. Spoken month + year: "tháng chín năm hai nghìn không trăm hai mươi lăm" -> "tháng 09/2025"
  text = text.replace(MONTH_YEAR_RE, (full, mRaw: string, yRaw: string) => {
    const m = parseIntOrSpoken(mRaw);
    const y = parseIntOrSpoken(yRaw);
    if (m !== null && y !== null && m >= 1 && m <= 12) {
      return `tháng ${pad2(m)}/${y}`;
    }
    return full;
  });

  // 4. Standalone spoken year: "năm hai nghìn không trăm hai mươi mốt" -> "năm 2021"
  text = text.replace(YEAR_ONLY_RE, (full, yRaw: string) => {
    const y = parseIntOrSpoken(yRaw);
    return y !== null ? `năm ${y}` : full;
  });

  // 5. "một gam cho mỗi ki lô gam cân nặng mỗi ngày" -> "1 g/kg/ngày" (or "1 g/kg")
  text = text.replace(PER_KG_SPOKEN_RE, (full, numRaw: string) => {
    const trimmed = numRaw.trim();
    const n = /^\d+(?:,\d+)?$/.test(trimmed) ? trimmed : parseIntOrSpoken(trimmed);
    if (n === null) return full;
    const perDay = /(?:mỗi|một)\s+ngày$/i.test(full);
    return perDay ? `${n} g/kg/ngày` : `${n} g/kg`;
  });

  // 6. Spoken decimals: "một phẩy năm gam" -> "1,5 g"
  text = text.replace(
    DECIMAL_WITH_UNIT_RE,
    (full, intRaw: string, fracRaw: string, unitRaw: string | undefined) => {
      const i = parseIntOrSpoken(intRaw);
      const f = parseIntOrSpoken(fracRaw);
      if (i === null || f === null) return full;
      const numStr = `${i},${f}`;
      return unitRaw ? `${numStr} ${normalizeUnitText(unitRaw)}` : numStr;
    },
  );

  // 7. Toxicity/severity grade: "độ hai" -> "độ 2"
  text = text.replace(GRADE_RE, (full, nRaw: string) => {
    const n = parseIntOrSpoken(nRaw);
    return n !== null && n >= 1 && n <= 5 ? `độ ${n}` : full;
  });

  // 8. Spoken counts directly before countable nouns ("sáu trăm hai mươi lăm người" -> "625 người")
  text = text.replace(COUNT_WITH_NOUN_RE, (full, numRaw: string, nounRaw: string) => {
    // Keep idiomatic singular Vietnamese expressions ("một năm" = 1 year unless digit-prefixed, Wait: "hai tuần" -> "2 tuần")
    if (/^một$/i.test(numRaw.trim()) && /^(?:người|lần|ngày|tháng|năm|bữa|nhóm|món|tổng\s+quan)$/i.test(nounRaw.trim())) {
      return full;
    }
    const n = parseIntOrSpoken(numRaw);
    if (n === null) return full;
    const normNoun = normalizeUnitText(nounRaw);
    return `${n} ${normNoun}`;
  });

  // 9. Remaining standalone spoken units
  text = text
    .replace(/(?:^|(?<=[\s([,:;–-]))ki[\s-]+lô[\s-]+gam(?=[.,;!?:)\s]|$)/gi, 'kg')
    .replace(/(?:^|(?<=[\s([,:;–-]))mi[\s-]+li[\s-]+gam(?=[.,;!?:)\s]|$)/gi, 'mg')
    .replace(/(?:^|(?<=[\s([,:;–-]))mi[\s-]+li[\s-]+lít(?=[.,;!?:)\s]|$)/gi, 'ml')
    .replace(/(\d+(?:,\d+)?)\s+gam(?=\s|[,.;!?)]|$)/gi, '$1 g')
    .replace(/(\d+(?:,\d+)?)\s+phần\s+trăm(?=\s|[,.;!?)]|$)/gi, '$1%');

  return text.replace(/\s+/g, ' ').trim();
};

const SPOKEN_FORM_PATTERNS: readonly RegExp[] = [
  /hai\s+(?:nghìn|ngàn)\s+không\s+trăm/i,
  /tháng\s+(?:một|hai|ba|tư|bốn|năm|sáu|bảy|bẩy|tám|chín|mười|mười\s+một|mười\s+hai)\s+năm/i,
  /(?:^|(?<=[\s([,:;–-]))(?:hai|ba|bốn|năm|sáu|bảy|bẩy|tám|chín)\s+(?:mươi|trăm)(?=[.,;!?:)\s]|$)/i,
  /ki[\s-]+lô[\s-]+gam/i,
  /phẩy\s+(?:một|hai|ba|bốn|năm|sáu|bảy|bẩy|tám|chín)/i,
  /(?:ét[\s-]+pen|prô[\s-]+tê[\s-]+in|a[\s-]+xít\s+a[\s-]+min|gli[\s-]+xê[\s-]+rôn|lác[\s-]+tát)/i,
  /(?:^|(?<=[\s([,:;–-]))(?:một|hai|ba|bốn|năm|sáu|bảy|bẩy|tám|chín)\s+gam(?=[.,;!?:)\s]|$)/i,
  /(?:^|(?<=[\s([,:;–-]))độ\s+(?:một|hai|ba|bốn|năm)(?=[.,;!?:)\s]|$)/i,
];

/**
 * Returns true if any TTS / spelled-out spoken Vietnamese form leaked into display text.
 */
export const hasSpokenFormText = (text: string | null | undefined): boolean => {
  const cleaned = (text ?? '').replace(/\s+/g, ' ').trim();
  if (!cleaned) return false;
  return SPOKEN_FORM_PATTERNS.some((pattern) => pattern.test(cleaned));
};

export const normalizeForDedup = (text: string): string =>
  text
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/đ/g, 'd')
    .replace(/Đ/g, 'd')
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, ' ')
    .replace(/\s+/g, ' ')
    .trim();

const dedupTokens = (text: string): Set<string> =>
  new Set(
    normalizeForDedup(text)
      .split(' ')
      .filter((t) => t.length >= 2),
  );

/**
 * Detects exact, substring, or high-overlap near-duplicate lines so the same point
 * never repeats inside a page or across adjacent pages.
 */
export const isDuplicateOrNearDuplicateLine = (
  candidate: string,
  existing: readonly string[],
): boolean => {
  const normCand = normalizeForDedup(candidate);
  if (!normCand) return true;
  const candToks = dedupTokens(candidate);

  for (const prev of existing) {
    const normPrev = normalizeForDedup(prev);
    if (!normPrev) continue;
    if (normCand === normPrev) return true;

    const minLen = Math.min(normCand.length, normPrev.length);
    if (minLen >= 16 && (normCand.includes(normPrev) || normPrev.includes(normCand))) {
      return true;
    }

    const prevToks = dedupTokens(prev);
    if (candToks.size >= 3 && prevToks.size >= 3) {
      let inter = 0;
      for (const tok of candToks) {
        if (prevToks.has(tok)) inter += 1;
      }
      const union = candToks.size + prevToks.size - inter;
      const jaccard = union > 0 ? inter / union : 0;
      const overlapMin = inter / Math.min(candToks.size, prevToks.size);
      if (jaccard >= 0.72 || overlapMin >= 0.85 || (overlapMin >= 0.68 && inter >= 4)) {
        return true;
      }
    }
  }
  return false;
};

/**
 * Keeps complete semantic clauses within maxChars without ever cutting mid-word.
 */
export const compactDisplayLine = (raw: string, maxChars: number): string => {
  const formatted = formatDisplayText(raw);
  if (Array.from(formatted).length <= maxChars) return formatted;

  // Prefer keeping the leading complete sentence or semicolon/em-dash clause if sufficient.
  for (const sep of ['. ', '; ', ' — ']) {
    const idx = formatted.indexOf(sep);
    if (idx >= 18 && idx <= maxChars) {
      return formatted.slice(0, idx).replace(/[,;:\s]+$/, '').trim();
    }
  }

  // Next, try splitting at a comma+space clause boundary (never break inside decimal commas like "0,844").
  let bestComma = -1;
  for (let i = 0; i < formatted.length - 1; i += 1) {
    if (formatted[i] === ',' && formatted[i + 1] === ' ' && i <= maxChars && i >= Math.floor(maxChars * 0.45)) {
      bestComma = i;
    }
  }
  if (bestComma > 0) {
    return formatted.slice(0, bestComma).trim();
  }

  return formatted;
};
