import React from 'react';
import {useCurrentFrame} from 'remotion';
import {shortsCaptionSafeBox, useLayout} from '../layout';
import {hexToRgba, formatOf, pyhCaptions, pyhColors, pyhStroke, pyhType} from '../style/pyhStyle';
import {evenWordTiming, firstUseTermWords, paginateCaptions, paginateShortsCaptions, pageAtFrame, type TimedWord} from './captionPaging';

export type StyleCaptionsProps = {
  text: string;
  durationInFrames: number;
  words?: readonly TimedWord[];
  /** Terms already labelled on the diagram; highlighted yellow on first use. */
  glossary?: readonly string[];
  /** Draw the band behind the text (default true). */
  band?: boolean;
  previousText?: string;
  labelWindows?: readonly {term: string; start: number; end: number}[];
  /** 'static' preserves fixed Style A paging; 'shorts' renders static paged Style A captions inside TikTok/Shorts/Reels safe zones. */
  highlightMode?: 'static' | 'shorts';
  /** Reserves space for a left-corner mascot in 9:16 Shorts mode. */
  hasMascot?: boolean;
};

export const StyleCaptions: React.FC<StyleCaptionsProps> = ({
  text,
  durationInFrames,
  words: timed,
  glossary = [],
  band = true,
  previousText = '',
  labelWindows,
  highlightMode = 'static',
  hasMascot = false,
}) => {
  const frame = useCurrentFrame();
  const layout = useLayout();
  const format = formatOf(layout);
  if (format === 'landscape') return null;
  const c = layout.captions;
  const limits = pyhCaptions[format];
  const isShorts = highlightMode === 'shorts';
  const words: TimedWord[] = timed?.length ? [...timed]
    : evenWordTiming(text, 0, Math.max(1, durationInFrames / Math.max(1, text.trim().split(/\s+/).length)), 0)
      .map((w, i, all) => ({...w, end_frame: i + 1 < all.length ? all[i + 1].start_frame : durationInFrames}));
  const plain = words.map((w) => w.text);
  const maxChars = isShorts ? (hasMascot ? 18 : 22) : limits.maxCharsPerLine;
  const pages = isShorts
    ? paginateShortsCaptions(plain, maxChars, limits.maxLines)
    : paginateCaptions(plain, maxChars, limits.maxLines);
  const page = pageAtFrame(pages, words, frame);

  const prior = previousText.trim().split(/\s+/).filter(Boolean);
  const pageIndices = page?.lines.flat().map((w) => w.index) ?? [];
  const pageStart = words[pageIndices[0]]?.start_frame ?? 0;
  const pageEnd = words[(pageIndices.at(-1) ?? -1) + 1]?.start_frame ?? durationInFrames;
  // Fix the choice per page; changing the label cannot select a second yellow phrase.
  const candidates = glossary.flatMap((term) => {
    if (firstUseTermWords(prior, [term]).size) return [];
    const indices = [...firstUseTermWords(plain, [term])];
    if (!indices.length || !page?.lines.some((line) => indices.every((i) => line.some((w) => w.index === i)))) return [];
    if (labelWindows && !labelWindows.some((w) => w.term.toLowerCase() === term.toLowerCase()
      && w.start <= pageStart && w.end >= pageEnd)) return [];
    return [{term, indices}];
  });
  const chosen = candidates[0];
  const termWords = new Set(chosen?.indices ?? []);

  const safeBox = isShorts ? shortsCaptionSafeBox(layout, hasMascot) : undefined;
  const fontSize = isShorts ? Math.min(c.fontSize, hasMascot ? 36 : 42) : c.fontSize;
  const boxStyle: React.CSSProperties = safeBox
    ? {
        left: safeBox.left,
        bottom: layout.frame.height - (safeBox.top + safeBox.height),
        width: safeBox.width,
        height: safeBox.height,
        padding: '10px 18px',
        gap: 4,
        border: band ? `2px solid ${hexToRgba(pyhColors.ink, 0.16)}` : undefined,
        lineHeight: 1.32,
        overflow: 'hidden',
        zIndex: 8,
      }
    : {
        left: c.left,
        bottom: c.bottom,
        width: c.width,
        height: c.height,
        lineHeight: 1.3,
      };

  return <div data-style-captions="true" data-shorts-captions={isShorts ? 'true' : undefined} data-format={format} aria-label="Phụ đề đang đọc"
    style={{
      position: 'absolute',
      ...boxStyle,
      boxSizing: 'border-box',
      display: 'flex',
      flexDirection: 'column',
      justifyContent: 'center',
      alignItems: 'center',
      backgroundColor: band ? hexToRgba(pyhColors.background, pyhCaptions.bandOpacity) : undefined,
      borderRadius: pyhStroke.radius,
      fontFamily: pyhType.fontFamily,
      fontSize,
      fontWeight: pyhType.bodyWeight,
      color: pyhColors.ink,
      textAlign: 'center',
    }}>
    {page?.lines.map((line) => <div key={line[0].index} data-caption-line="true" style={{whiteSpace: 'nowrap'}}>
      {groupTerms(line, termWords).map((group) => {
        const words = group.words.map((w, i) => {
          return <React.Fragment key={w.index}>{i > 0 ? ' ' : null}
            <span data-word={w.index} data-term={group.term ? 'true' : undefined}
              style={{color: pyhColors.ink, fontWeight: pyhType.bodyWeight}}>{w.text}</span>
          </React.Fragment>;
        });
        const lead = group.start > 0 ? ' ' : null;
        return <React.Fragment key={group.words[0].index}>{lead}
          {group.term ? <span data-term-group="true" style={{backgroundColor: pyhColors.alert, borderRadius: 8, padding: '0 10px'}}>{words}</span> : words}
        </React.Fragment>;
      })}
    </div>)}
  </div>;
};

type Group = {term: boolean; start: number; words: {index: number; text: string}[]};
/** Consecutive glossary words share one continuous yellow band. */
const groupTerms = (line: {index: number; text: string}[], terms: ReadonlySet<number>): Group[] => {
  const groups: Group[] = [];
  line.forEach((word, position) => {
    const term = terms.has(word.index);
    const last = groups[groups.length - 1];
    if (last && last.term === term) last.words.push(word);
    else groups.push({term, start: position, words: [word]});
  });
  return groups;
};
