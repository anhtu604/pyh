import {FONT_FAMILY} from '../fonts';
import React from 'react';
import {useCurrentFrame} from 'remotion';
import {useLayout, type FrameLayout} from '../layout';
import type {Scene} from '../types';
import {StyleCaptions} from './StyleCaptions';

export const shouldRenderCaptions = (layout: FrameLayout): boolean =>
  layout.frame.width < layout.frame.height;

type CaptionsProps = {
  text: string;
  durationInFrames: number;
  words?: Scene['words'];
  /** 'styleA' uses static paged captions; 'shorts' uses static paged off_white 90% / navy captions in Shorts/TikTok safe zone. */
  variant?: 'styleA' | 'shorts';
  glossary?: readonly string[];
  hasMascot?: boolean;
};

export const MAX_CAPTION_WORDS = 6;

export const CAPTION_BACKGROUND_COLOR = '#FFFDF7';
export const CAPTION_TEXT_COLOR = '#202124';
export const CAPTION_ACTIVE_COLOR = '#9A3412';

type CaptionWord = {
  index: number;
  text: string;
};

// ponytail: average glyph ≈ 0.6em for Be Vietnam Pro; measure with canvas if rows still overflow.
const GLYPH_EM = 0.6;

// Shrinks an over-long row; never stretches glyphs to fill the band.
export const captionFontSize = (text: string, fontSize: number, maxWidth: number): number => {
  const estimate = Array.from(text).length * fontSize * GLYPH_EM;
  return estimate > maxWidth ? Math.floor(fontSize * maxWidth / estimate) : fontSize;
};

const relativeLuminance = (color: string): number => {
  const match = /^#([0-9a-f]{6})$/i.exec(color);
  if (!match) {
    throw new Error(`Caption color must be a six-digit hex value: ${color}`);
  }
  const channels = [0, 2, 4].map((offset) =>
    Number.parseInt(match[1].slice(offset, offset + 2), 16) / 255,
  );
  const linear = channels.map((channel) =>
    channel <= 0.04045
      ? channel / 12.92
      : ((channel + 0.055) / 1.055) ** 2.4,
  );
  return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
};

export const captionContrastRatio = (
  foreground: string,
  background: string,
): number => {
  const foregroundLuminance = relativeLuminance(foreground);
  const backgroundLuminance = relativeLuminance(background);
  return (
    (Math.max(foregroundLuminance, backgroundLuminance) + 0.05) /
    (Math.min(foregroundLuminance, backgroundLuminance) + 0.05)
  );
};

export const captionRows = (
  words: readonly string[],
  activeIndex: number,
  maxWords: number,
): {startIndex: number; rows: CaptionWord[][]} => {
  const pageSize = Math.max(1, Math.floor(maxWords));
  const safeIndex = Math.max(0, Math.min(activeIndex, Math.max(words.length - 1, 0)));
  const startIndex = Math.floor(safeIndex / pageSize) * pageSize;
  const page = words
    .slice(startIndex, startIndex + pageSize)
    .map((text, offset) => ({index: startIndex + offset, text}));
  const firstRowLength = Math.ceil(page.length / 2);
  const rows = [page.slice(0, firstRowLength), page.slice(firstRowLength)].filter(
    (row) => row.length > 0,
  );

  return {startIndex, rows};
};

export const Captions: React.FC<CaptionsProps> = ({variant, glossary, hasMascot, ...rest}) => {
  const layout = useLayout();
  if (!shouldRenderCaptions(layout)) return null;
  if (variant === 'styleA') {
    return <StyleCaptions text={rest.text} durationInFrames={rest.durationInFrames} words={rest.words} glossary={glossary} />;
  }
  if (variant === 'shorts') {
    return <StyleCaptions highlightMode="shorts" hasMascot={hasMascot} text={rest.text} durationInFrames={rest.durationInFrames} words={rest.words} glossary={glossary} />;
  }
  return <LegacyCaptions {...rest} />;
};

const LegacyCaptions: React.FC<Omit<CaptionsProps, 'variant' | 'glossary'>> = ({text, durationInFrames, words: timedWords}) => {
  const frame = useCurrentFrame();
  const c = useLayout().captions;
  const words = timedWords?.length ? timedWords.map(word => word.text) : text.trim().split(/\s+/).filter(Boolean);
  const activeWord = timedWords?.length ? timedWords.findIndex(word => frame >= word.start_frame && frame < word.end_frame) : words.length === 0
    ? -1
    : Math.min(words.length - 1, Math.floor((frame / Math.max(durationInFrames, 1)) * words.length));
  // Keep the current page through pauses, without highlighting an unspoken word.
  const pageWord = timedWords?.length && activeWord < 0
    ? timedWords.reduce((last, word, index) => word.start_frame <= frame ? index : last, 0) : activeWord;
  const layout = captionRows(words, pageWord, c.maxWords);

  return (
    <svg
      aria-label="Phụ đề đang đọc"
      viewBox={`0 0 ${c.width} ${c.height}`}
      style={{
        bottom: c.bottom,
        height: c.height,
        left: c.left,
        position: 'absolute',
        width: c.width,
      }}
    >
      {layout.rows.map((row, rowIndex) => {
        const fontSize = captionFontSize(row.map((word) => word.text).join(' '), c.fontSize, c.maxTextWidth);
        return (
          <text
            key={row[0]?.index}
            fill={CAPTION_TEXT_COLOR}
            fontFamily={FONT_FAMILY}
            fontSize={String(fontSize)}
            fontWeight="600"
            textAnchor="middle"
            x={String(c.width / 2)}
            y={c.rowY[rowIndex === 0 ? 0 : 1]}
          >
            {row.map((word, index) => (
              <tspan fill={word.index === activeWord ? CAPTION_ACTIVE_COLOR : undefined} key={word.index}>
                {word.text}{index < row.length - 1 ? ' ' : null}
              </tspan>
            ))}
          </text>
        );
      })}
    </svg>
  );
};
