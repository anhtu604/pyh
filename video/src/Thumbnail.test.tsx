import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {expect, it, vi} from 'vitest';
import {brand} from './anatomy/palette';
import {headlineLayout, Thumbnail} from './Thumbnail';

vi.mock('remotion', () => ({
  AbsoluteFill: ({children, ...props}: React.HTMLAttributes<HTMLDivElement>) => <div {...props}>{children}</div>,
  Img: (props: React.ImgHTMLAttributes<HTMLImageElement>) => <img {...props} />,
  staticFile: (s: string) => s,
}));

it.each(['Ắ'.repeat(60), 'Tại sao huyết áp tăng âm thầm khiến chúng ta khó nhận ra dấu?!!'.padEnd(60, 'ế').slice(0, 60), 'W'.repeat(60)])(
  'renders sixty Vietnamese characters inside the safe headline box: %s', (headline) => {
    expect(headline).toHaveLength(60);
    const layout = headlineLayout(headline);
    expect(layout.lines.join('').replace(/\s/g, '')).toBe(headline.replace(/\s/g, ''));
    // Conservative advance bound is wider than every glyph in the bundled font.
    for (const line of layout.lines) expect(Array.from(line).length * layout.fontSize * 1.25).toBeLessThanOrEqual(780);
    expect(layout.lines.length * layout.fontSize * 1.55).toBeLessThanOrEqual(488);
    const html = renderToStaticMarkup(<Thumbnail headline={headline} background="bg.png" logo="logo.svg" />);
    expect(html).toContain('bg.png');
    expect(html).toContain('logo.svg');
    expect(html).not.toContain('claim:');
  },
);

it('renders flat off_white and night themes with zero gradients', () => {
  const lightHtml = renderToStaticMarkup(
    <Thumbnail headline="Huyết áp cao" background="bg.png" logo="logo.svg" backgroundTheme="off_white" />,
  );
  expect(lightHtml).not.toMatch(/linear-gradient|radial-gradient/i);
  expect(lightHtml).toContain('data-thumbnail-theme="off_white"');
  expect(lightHtml).toContain(`background-color:${brand.off_white}`);
  expect(lightHtml).toContain(`fill="${brand.navy}"`);
  expect(lightHtml).toContain(`fill="${brand.yellow}"`);

  const nightHtml = renderToStaticMarkup(
    <Thumbnail headline="Huyết áp cao" background="bg.png" logo="logo.svg" backgroundTheme="night" />,
  );
  expect(nightHtml).not.toMatch(/linear-gradient|radial-gradient/i);
  expect(nightHtml).toContain('data-thumbnail-theme="night"');
  expect(nightHtml).toContain(`background-color:${brand.night}`);
  expect(nightHtml).toContain(`fill="${brand.off_white}"`);
  expect(nightHtml).toContain(`fill="${brand.yellow}"`);
});

it('renders mascot image in lower-left safe area when mascot prop is provided', () => {
  const html = renderToStaticMarkup(
    <Thumbnail
      headline="Vì sao tăng huyết áp?"
      background="bg.png"
      logo="logo.svg"
      mascot="mascot-thinking.png"
      backgroundTheme="off_white"
    />,
  );
  expect(html).not.toMatch(/linear-gradient|radial-gradient/i);
  expect(html).toContain('data-thumbnail-mascot="true"');
  expect(html).toContain('src="mascot-thinking.png"');
});
