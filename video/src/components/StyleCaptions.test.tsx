import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {
  boxesIntersect,
  LAYOUTS,
  LayoutContext,
  shortsBottomSafeMargin,
  shortsCaptionSafeBox,
  SHORTS_BOTTOM_SAFE_MARGIN,
  SHORTS_BOTTOM_SAFE_RATIO,
  SHORTS_RIGHT_SAFE_MARGIN,
} from '../layout';
import {Captions} from './Captions';
import {evenWordTiming, firstUseTermWords, paginateCaptions, paginateShortsCaptions} from './captionPaging';
import {StyleCaptions} from './StyleCaptions';

const clock = vi.hoisted(() => ({frame: 0}));
vi.mock('remotion', () => ({useCurrentFrame: () => clock.frame}));

const text = 'Men gan tăng chưa chắc gan bạn đang hỏng. Đây là điều xảy ra bên trong tế bào gan.';
const words = text.split(' ');
const lineText = (l: {text: string}[]) => l.map((w) => w.text).join(' ');

describe('caption line breaking', () => {
  it('16:9 keeps ≤ 2 lines of ≤ 42 characters, one idea per page', () => {
    const pages = paginateCaptions(words, 42, 2);
    expect(pages.map((p) => p.lines.map(lineText))).toEqual([
      ['Men gan tăng chưa chắc gan bạn đang hỏng.'], ['Đây là điều xảy ra bên trong tế bào gan.']]);
  });

  it('9:16 keeps ≤ 2 lines of ≤ 24 characters', () => {
    const pages = paginateCaptions(words, 24, 2);
    expect(pages.length).toBeGreaterThan(1);
    pages.forEach((page) => {
      expect(page.lines.length).toBeLessThanOrEqual(2);
      page.lines.forEach((line) => expect(lineText(line).length).toBeLessThanOrEqual(24));
    });
    expect(pages[0].lines.map(lineText)).toEqual(['Men gan tăng chưa chắc', 'gan bạn đang hỏng.']);
  });

  it('covers every word exactly once, in order, for long text', () => {
    const long = Array.from({length: 60}, (_, i) => `từ${i}`);
    for (const max of [24, 42]) {
      const pages = paginateCaptions(long, max, 2);
      expect(pages.flatMap((p) => p.lines.flat().map((w) => w.index))).toEqual(long.map((_, i) => i));
      pages.forEach((p) => p.lines.forEach((l) => expect(lineText(l).length).toBeLessThanOrEqual(max)));
    }
  });
});

describe('glossary highlight', () => {
  it('marks only the first appearance of a multi-word term', () => {
    const repeated = 'tế bào gan khỏe. Rồi tế bào gan hỏng.'.split(' ');
    expect([...firstUseTermWords(repeated, ['tế bào gan'])]).toEqual([0, 1, 2]);
  });
});

const render = (frame: number, format: keyof typeof LAYOUTS) => {
  clock.frame = frame;
  return renderToStaticMarkup(<LayoutContext.Provider value={LAYOUTS[format]}>
    <StyleCaptions text={text} durationInFrames={300} words={evenWordTiming(text, 4, 14, 12)} glossary={['tế bào gan']} />
  </LayoutContext.Provider>);
};

describe('StyleCaptions', () => {
  it('suppresses burned-in captions on 16:9 youtube_long while keeping 9:16 vertical_clip', () => {
    expect(render(10, 'youtube_long')).toBe('');
    expect(render(4 + 14 * 16 + 2, 'youtube_long')).toBe('');
    expect(render(10, 'vertical_clip')).toContain('data-style-captions="true"');
  });

  it('keeps the whole page static while words are being read in 9:16', () => {
    const html = render(4 + 14 * 2 + 3, 'vertical_clip');
    expect(html).not.toContain('data-active');
    expect(html).not.toContain('text-decoration');
    expect(html).toEqual(render(4 + 14 * 5, 'vertical_clip'));
  });

  it('shows the second sentence on its own page and tints the term yellow in 9:16', () => {
    const html = render(4 + 14 * 16 + 2, 'vertical_clip');
    expect(html).toContain('tế');
    expect(html).not.toContain('hỏng');
    expect(html.match(/data-term="true"/g)).toHaveLength(3);
    expect(html).toContain('#F4B942');
  });

  it('uses 24-character lines in portrait', () => {
    const html = render(10, 'vertical_clip');
    expect(html.match(/data-caption-line="true"/g)).toHaveLength(2);
    expect(html).toContain('data-format="portrait"');
  });

  it('keeps the legacy Captions renderer unless styleA is requested', () => {
    clock.frame = 10;
    const legacy = renderToStaticMarkup(<Captions text="Một hai ba bốn" durationInFrames={90} />);
    expect(legacy).toContain('<svg');
    const styled = renderToStaticMarkup(<Captions variant="styleA" text="Một hai ba bốn" durationInFrames={90} />);
    expect(styled).toContain('data-style-captions');
  });
});


describe('revision 1 caption constraints', () => {
  it('merges fragments and terminal orphans without losing words', () => {
    for (const text of ['Một. Hai ba bốn năm sáu bảy tám.',
      'Máu từ tĩnh mạch cửa và động mạch gan hòa vào nhau, chảy qua xoang gan về tĩnh mạch trung tâm.',
      'Một hai ba bốn năm sáu bảy tám chín mười mười một mười hai mười ba cuối.']) {
      const words = text.split(' ');
      const pages = paginateCaptions(words, 42);
      expect(pages.flatMap((p) => p.lines.flat().map((w) => w.text))).toEqual(words);
      pages.forEach((p) => {
        expect(p.lines.flat().length).toBeGreaterThanOrEqual(4);
        expect(p.lines.length).toBeLessThanOrEqual(2);
        p.lines.forEach((l) => expect(lineText(l).length).toBeLessThanOrEqual(42));
      });
    }
  });
  it('selects one term per page, suppresses repeat terms and requires a visible label', () => {
    clock.frame = 10;
    const render = (previousText: string, end = 100) => renderToStaticMarkup(
      <StyleCaptions text="Bào tương chứa ty thể trong tế bào gan." durationInFrames={100}
        glossary={['bào tương', 'ty thể']} previousText={previousText}
        labelWindows={[{term: 'bào tương', start: 0, end}, {term: 'ty thể', start: 0, end}]} />);
    expect(render('').match(/data-term-group="true"/g)).toHaveLength(1);
    expect(render('Bào tương và ty thể.')).not.toContain('data-term-group');
    expect(render('', 5)).not.toContain('data-term-group');
    expect(render('')).not.toContain('text-decoration');
  });
  it('cannot switch yellow phrases on one page when the label changes', () => {
    const render = (frame: number) => {
      clock.frame = frame;
      return renderToStaticMarkup(<StyleCaptions text="Bào tương chứa ty thể trong tế bào gan." durationInFrames={100}
        glossary={['bào tương', 'ty thể']} labelWindows={[
          {term: 'bào tương', start: 0, end: 20}, {term: 'ty thể', start: 20, end: 100}]} />);
    };
    expect(render(10)).not.toContain('data-term-group');
    expect(render(25)).not.toContain('data-term-group');
    expect(render(10)).toEqual(render(25));
  });
});


it('rejects impossible fragments instead of rendering one-word pages', () => {
  expect(paginateCaptions([], 42)).toEqual([]);
  expect(() => paginateCaptions(['gan'], 42)).toThrow(/four words/);
  expect(() => paginateCaptions(['a'.repeat(42), 'b'.repeat(42), 'c'.repeat(42), 'd'.repeat(42)], 42)).toThrow(/line budget/);
});

describe('Shorts 9:16 Style A static captions and safe zone', () => {
  it('uses Style A off_white 90% / navy static captions inside TikTok/Shorts/Reels safe zones, and suppresses 16:9', () => {
    const safeNoMascot = shortsCaptionSafeBox(LAYOUTS.vertical_clip, false);
    const safeWithMascot = shortsCaptionSafeBox(LAYOUTS.vertical_clip, true);
    for (const box of [safeNoMascot, safeWithMascot]) {
      expect(LAYOUTS.vertical_clip.frame.width - (box.left + box.width)).toBeGreaterThanOrEqual(SHORTS_RIGHT_SAFE_MARGIN);
      expect(LAYOUTS.vertical_clip.frame.height - (box.top + box.height)).toBeGreaterThanOrEqual(SHORTS_BOTTOM_SAFE_MARGIN);
    }

    const words = [
      {text: 'Đừng', start_frame: 0, end_frame: 12},
      {text: 'tự', start_frame: 12, end_frame: 24},
      {text: 'mua', start_frame: 24, end_frame: 40},
      {text: 'thuốc', start_frame: 40, end_frame: 60},
    ];
    const renderShorts = (frame: number) => {
      clock.frame = frame;
      return renderToStaticMarkup(
        <LayoutContext.Provider value={LAYOUTS.vertical_clip}>
          <Captions variant="shorts" text="Đừng tự mua thuốc" durationInFrames={90} words={words} />
        </LayoutContext.Provider>,
      );
    };

    const frameA = renderShorts(15);
    const frameB = renderShorts(28);
    expect(frameA).toContain('data-style-captions="true"');
    expect(frameA).toContain('data-shorts-captions="true"');
    expect(frameA).toContain('rgba(247, 244, 236, 0.9)');
    expect(frameA).toContain('#12304A');
    expect(frameA).not.toContain('rgba(18, 48, 74, 0.92)');
    expect(frameA).not.toContain('data-active');
    expect(frameA).not.toContain('#F4B942');
    expect(frameA).toEqual(frameB);

    // Optional first-use glossary term highlights once with #F4B942 + navy ink
    clock.frame = 10;
    const glossaryHtml = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.vertical_clip}>
        <Captions
          variant="shorts"
          text="Tế bào gan khỏe rồi tế bào gan hỏng."
          durationInFrames={90}
          glossary={['tế bào gan']}
        />
      </LayoutContext.Provider>,
    );
    expect(glossaryHtml.match(/data-term-group="true"/g)).toHaveLength(1);
    expect(glossaryHtml).toContain('#F4B942');
    expect(glossaryHtml).toContain('#12304A');

    // 3D.17 negation-safe paging keeps "không phải" together with "ai" on its page
    const textContent = (html: string) => html.replace(/<[^>]+>/g, '');
    const negationText = 'Công bằng mà nói, không phải ai cố nuốt cơm cũng bị thủng.';
    clock.frame = 0;
    const negPage0 = textContent(renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.vertical_clip}>
        <Captions variant="shorts" text={negationText} durationInFrames={180} />
      </LayoutContext.Provider>,
    ));
    expect(negPage0).toBe('Công bằng mà nói,');

    clock.frame = 60;
    const negPage1 = textContent(renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.vertical_clip}>
        <Captions variant="shorts" text={negationText} durationInFrames={180} />
      </LayoutContext.Provider>,
    ));
    expect(negPage1).toContain('không phải ai');

    // Smooth fallback when timed words are absent (even with < 4 words)
    clock.frame = 10;
    const fallbackHtml = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.vertical_clip}>
        <Captions variant="shorts" text="Men gan tăng" durationInFrames={90} />
      </LayoutContext.Provider>,
    );
    expect(fallbackHtml).toContain('data-shorts-captions="true"');
    expect(fallbackHtml).toContain('Men');

    // 16:9 landscape never burns in captions
    const landscapeHtml = renderToStaticMarkup(
      <LayoutContext.Provider value={LAYOUTS.youtube_long}>
        <Captions variant="shorts" text="Đừng tự mua thuốc" durationInFrames={90} words={words} />
      </LayoutContext.Provider>,
    );
    expect(landscapeHtml).toBe('');
  });

  it('keeps bottom edge <= 78% of frame height across every caption page (with and without mascot) and clears mechanism.subject', () => {
    const layout = LAYOUTS.vertical_clip;
    expect(SHORTS_BOTTOM_SAFE_RATIO).toBeGreaterThanOrEqual(0.22);
    expect(shortsBottomSafeMargin(1920)).toBeGreaterThanOrEqual(1920 * 0.22);
    expect(shortsBottomSafeMargin(1280)).toBeGreaterThanOrEqual(1280 * 0.22);

    const sampleClipNarration =
      'Ăn gạo lứt muối mè kéo dài không thể bỏ đói tế bào ung thư mà làm cơ thể mất khối cơ và suy kiệt nhanh chóng hơn nhiều người nghĩ.';
    const timedWords = evenWordTiming(sampleClipNarration, 0, 8, 0).map((w, i, all) => ({
      ...w,
      end_frame: i + 1 < all.length ? all[i + 1].start_frame : all.length * 8,
    }));
    const totalFrames = timedWords.at(-1)!.end_frame;

    for (const hasMascot of [false, true]) {
      const safeBox = shortsCaptionSafeBox(layout, hasMascot);
      const maxBottomY = layout.frame.height * 0.78;
      expect(safeBox.top + safeBox.height).toBeLessThanOrEqual(maxBottomY);
      expect(boxesIntersect(safeBox, layout.mechanism.subject)).toBe(false);

      const maxChars = hasMascot ? 18 : 22;
      const pages = paginateShortsCaptions(timedWords.map((w) => w.text), maxChars, 2);
      expect(pages.length).toBeGreaterThan(2);
      expect(pages.some((p) => p.lines.length === 2)).toBe(true);

      for (const page of pages) {
        const firstWordIdx = page.lines[0][0].index;
        clock.frame = timedWords[firstWordIdx].start_frame;
        const html = renderToStaticMarkup(
          <LayoutContext.Provider value={layout}>
            <Captions
              variant="shorts"
              hasMascot={hasMascot}
              text={sampleClipNarration}
              durationInFrames={totalFrames}
              words={timedWords}
            />
          </LayoutContext.Provider>,
        );
        const bottomMatch = html.match(/bottom:(\d+(?:\.\d+)?)px/);
        const heightMatch = html.match(/height:(\d+(?:\.\d+)?)px/);
        expect(bottomMatch).not.toBeNull();
        expect(heightMatch).not.toBeNull();
        const bottomPx = Number(bottomMatch![1]);
        const heightPx = Number(heightMatch![1]);
        const boxBottomY = layout.frame.height - bottomPx;
        expect(bottomPx).toBeGreaterThanOrEqual(layout.frame.height * 0.22);
        expect(boxBottomY).toBeLessThanOrEqual(maxBottomY);
        expect(heightPx).toBe(safeBox.height);
        expect(html).toContain('overflow:hidden');
      }
    }
  });
});
