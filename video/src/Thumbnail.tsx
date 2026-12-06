import React from 'react';
import {AbsoluteFill, Img, staticFile} from 'remotion';
import {brand} from './anatomy/palette';
import {FONT_FAMILY} from './fonts';

export type ThumbnailProps = {
  headline: string;
  background: string;
  logo: string;
  mascot?: string;
  backgroundTheme?: 'off_white' | 'night';
  colors?: {navy: string; night: string; teal: string; yellow: string; off_white: string; charcoal: string};
};

// Each advance is bounded by 1.25 em (including W and Vietnamese diacritics).
// Explicit SVG rows avoid browser wrapping differences and leave 1.55 em for accents.
export const headlineLayout = (headline: string, maxWidth = 780, maxHeight = 488) => {
  const text = headline.normalize('NFC').trim().replace(/\s+/g, ' ');
  for (let fontSize = 88; fontSize >= 20; fontSize--) {
    const limit = Math.floor(maxWidth / (fontSize * 1.25));
    if (limit <= 0) continue;
    const lines: string[] = [];
    let row = '';
    for (const word of text.split(' ')) {
      if (row && Array.from(`${row} ${word}`).length <= limit) {row += ` ${word}`; continue;}
      if (row) {lines.push(row); row = '';}
      const chars = Array.from(word);
      while (chars.length > limit) lines.push(chars.splice(0, limit).join(''));
      row = chars.join('');
    }
    if (row) lines.push(row);
    if (lines.length * fontSize * 1.55 <= maxHeight) return {lines, fontSize};
  }
  throw new Error('Thumbnail headline exceeds the safe area');
};

export const Thumbnail: React.FC<ThumbnailProps> = ({
  headline,
  background,
  logo,
  mascot,
  backgroundTheme,
  colors = brand,
}) => {
  const theme = backgroundTheme ?? 'off_white';
  const isLight = theme === 'off_white';
  const bgColor = isLight ? colors.off_white : colors.night;
  const {lines, fontSize} = mascot
    ? headlineLayout(headline, 600, 246)
    : headlineLayout(headline, 780, 488);
  const textX = mascot ? 56 : 64;
  const yTop = mascot ? 148 : 196;

  return (
    <AbsoluteFill data-thumbnail-theme={theme} style={{backgroundColor: bgColor}}>
      <Img src={staticFile(background)} style={{position: 'absolute', width: 1280, height: 720, objectFit: 'cover'}} />
      <Img src={staticFile(logo)} style={{position: 'absolute', left: 48, top: 18, width: 250, height: 98, objectFit: 'contain'}} />
      <div style={{position: 'absolute', left: 56, top: 124, width: 92, height: 8, backgroundColor: colors.teal}} />
      <svg width={1280} height={720} style={{position: 'absolute', inset: 0}} aria-label={headline}>
        {lines.map((line, i) => {
          const baselineY = yTop + fontSize * 1.215 + i * fontSize * 1.55;
          const isLast = i === lines.length - 1;
          const textFill = isLight ? colors.navy : isLast ? colors.yellow : colors.off_white;
          return (
            <React.Fragment key={i}>
              {isLight && isLast ? (
                <rect
                  x={textX - 14}
                  y={baselineY - fontSize * 0.96}
                  width={Array.from(line).length * fontSize * 0.62 + 28}
                  height={fontSize * 1.28}
                  rx={12}
                  fill={colors.yellow}
                />
              ) : null}
              <text
                x={textX}
                y={baselineY}
                fontFamily={FONT_FAMILY}
                fontWeight={800}
                fontSize={fontSize}
                fill={textFill}
              >
                {line}
              </text>
            </React.Fragment>
          );
        })}
      </svg>
      {mascot ? (
        <Img
          data-thumbnail-mascot="true"
          src={staticFile(mascot)}
          style={{position: 'absolute', left: 48, bottom: 16, width: 235, height: 300, objectFit: 'contain'}}
        />
      ) : null}
    </AbsoluteFill>
  );
};
