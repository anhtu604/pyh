import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import pyh004S19S34 from '../../__fixtures__/pyh004/render-input-s19-s34.json';
import {LAYOUTS, LayoutContext, type FrameLayout} from '../../layout';
import {computeRepeatedIllustrationMap} from '../../scenes/R5ShotScene';
import type {R5Contract, Scene} from '../../types';
import {formatDisplayText} from './displayText';
import {PresentationPage} from './PresentationPage';
import {planPresentationTimeline, type PresentationPageModel} from './presentationPages';

vi.mock('remotion', () => ({
  AbsoluteFill: 'div',
  Img: 'img',
  staticFile: (path: string) => `static://${path}`,
  useCurrentFrame: () => 0,
  useVideoConfig: () => ({fps: 30, width: 1920, height: 1080}),
}));

const renderWithLayout = (el: React.ReactElement, layout: FrameLayout): string =>
  renderToStaticMarkup(
    React.createElement(LayoutContext.Provider, {value: layout}, el),
  );

const extractPages = (
  scenes: readonly Scene[],
  contract: R5Contract | null | undefined,
  formatProfile: 'youtube_long' | 'vertical_clip',
): PresentationPageModel[] => {
  const repeated = computeRepeatedIllustrationMap(scenes);
  const timeline = planPresentationTimeline(scenes, contract, repeated, formatProfile);
  return timeline
    .filter((seg): seg is {kind: 'page'; page: PresentationPageModel} => seg.kind === 'page')
    .map((seg) => seg.page);
};

const extractTitleText = (html: string): string => {
  const m = html.match(/data-page-title="true"[^>]*><div[^>]*>([^<]*)<\/div><\/div>/);
  return m ? m[1] : '';
};

const extractRevealedLineSceneIds = (html: string): string[] => {
  const matches = [...html.matchAll(/data-page-line-index="\d+"[^>]*>/g)];
  const sceneIds: string[] = [];
  for (const m of matches) {
    const tag = m[0];
    if (!tag.includes('data-line-state="revealed"')) continue;
    const sc = tag.match(/data-line-scene-id="([^"]+)"/)?.[1];
    if (sc) sceneIds.push(sc);
  }
  return sceneIds;
};

describe('PYH-004 PresentationPage (Round 2): dynamic title & scene-gated lines/footer on merged pages', () => {
  const scenes = pyh004S19S34.scenes as unknown as Scene[];
  const contract = pyh004S19S34.r5_contract as unknown as R5Contract;
  const s21 = scenes.find((s) => s.id === 'S21')!;
  const s22 = scenes.find((s) => s.id === 'S22')!;
  const s32 = scenes.find((s) => s.id === 'S32')!;
  const s33 = scenes.find((s) => s.id === 'S33')!;
  const s21Title = formatDisplayText(s21.on_screen_text);
  const s22Title = formatDisplayText(s22.on_screen_text);
  const s32Title = formatDisplayText(s32.on_screen_text);
  const s33Title = formatDisplayText(s33.on_screen_text);

  for (const [formatProfile, layout] of [
    ['youtube_long', LAYOUTS.youtube_long],
    ['vertical_clip', LAYOUTS.vertical_clip],
  ] as const) {
    it(`switches title and isolates lines/footer between S32 and S33 and between S21 and S22 (${formatProfile})`, () => {
      const pages = extractPages(scenes, contract, formatProfile);
      expect(pages.length).toBeGreaterThan(0);

      const findPageForScene = (sceneId: string): PresentationPageModel | undefined =>
        pages.find((p) => p.sceneSlices.some((sl) => sl.scene.id === sceneId));

      // --- Check S32 / S33 ---
      const s32Page = findPageForScene('S32');
      const s33Page = findPageForScene('S33');
      expect(s32Page).toBeDefined();
      expect(s33Page).toBeDefined();
      if (s32Page && s33Page) {
        const s32Slice = s32Page.sceneSlices.find((sl) => sl.scene.id === 'S32')!;
        const s33Slice = s33Page.sceneSlices.find((sl) => sl.scene.id === 'S33')!;
        const s33LineTexts = s33Page.lines.filter((l) => l.sceneId === 'S33').map((l) => l.text);
        const s32LineTexts = s32Page.lines.filter((l) => l.sceneId === 'S32').map((l) => l.text);
        const s33FooterText = s33Page.takeawayFooter?.sceneId === 'S33' ? s33Page.takeawayFooter.text : null;

        // Every sampled frame inside S32: title is S32's, zero S33 lines/footer visible.
        const s32Frames = [
          s32Slice.startFrame,
          Math.floor((s32Slice.startFrame + s32Slice.endFrame) / 2),
          s32Slice.endFrame - 1,
        ];
        for (const f of s32Frames) {
          const html = renderWithLayout(React.createElement(PresentationPage, {page: s32Page, frame: f}), layout);
          expect(extractTitleText(html), `S32 @ f=${f} title`).toBe(s32Title);
          expect(extractRevealedLineSceneIds(html)).not.toContain('S33');
          for (const txt of s33LineTexts) {
            expect(html, `S32 @ f=${f} leaked S33 line "${txt}"`).not.toContain(txt);
          }
          if (s33FooterText) {
            expect(html, `S32 @ f=${f} leaked S33 footer`).not.toContain('data-has-footer="true"');
          }
        }

        // Every sampled frame inside S33: title is S33's, zero S32 lines presented under S33 title.
        const s33Frames = [
          s33Slice.startFrame,
          Math.floor((s33Slice.startFrame + s33Slice.endFrame) / 2),
          s33Slice.endFrame - 1,
        ];
        for (const f of s33Frames) {
          const html = renderWithLayout(React.createElement(PresentationPage, {page: s33Page, frame: f}), layout);
          expect(extractTitleText(html), `S33 @ f=${f} title`).toBe(s33Title);
          expect(extractRevealedLineSceneIds(html)).not.toContain('S32');
          for (const txt of s32LineTexts) {
            expect(html, `S33 @ f=${f} showed S32 line "${txt}" under S33 title`).not.toContain(txt);
          }
        }
      }

      // --- Check S21 / S22 ---
      const s21Page = findPageForScene('S21');
      const s22Page = findPageForScene('S22');
      expect(s21Page).toBeDefined();
      expect(s22Page).toBeDefined();
      if (s21Page && s22Page) {
        const s21Slice = s21Page.sceneSlices.find((sl) => sl.scene.id === 'S21')!;
        const s22Slice = s22Page.sceneSlices.find((sl) => sl.scene.id === 'S22')!;
        const s22LineTexts = s22Page.lines.filter((l) => l.sceneId === 'S22').map((l) => l.text);
        const s21LineTexts = s21Page.lines.filter((l) => l.sceneId === 'S21').map((l) => l.text);

        // Every sampled frame inside S21: title is S21's, zero S22 lines/pills visible.
        const s21Frames = [
          s21Slice.startFrame,
          Math.floor((s21Slice.startFrame + s21Slice.endFrame) / 2),
          s21Slice.endFrame - 1,
        ];
        for (const f of s21Frames) {
          const html = renderWithLayout(React.createElement(PresentationPage, {page: s21Page, frame: f}), layout);
          expect(extractTitleText(html), `S21 @ f=${f} title`).toBe(s21Title);
          expect(extractRevealedLineSceneIds(html)).not.toContain('S22');
          for (const txt of s22LineTexts) {
            expect(html, `S21 @ f=${f} leaked S22 line "${txt}"`).not.toContain(txt);
          }
          expect(html, `S21 @ f=${f} leaked S22 pill`).not.toContain('data-page-keyword="Thận suy giảm"');
        }

        // Every sampled frame inside S22: title is S22's, zero S21 lines presented under S22 title.
        const s22Frames = [
          s22Slice.startFrame,
          Math.floor((s22Slice.startFrame + s22Slice.endFrame) / 2),
          s22Slice.endFrame - 1,
        ];
        for (const f of s22Frames) {
          const html = renderWithLayout(React.createElement(PresentationPage, {page: s22Page, frame: f}), layout);
          expect(extractTitleText(html), `S22 @ f=${f} title`).toBe(s22Title);
          expect(extractRevealedLineSceneIds(html)).not.toContain('S21');
          for (const txt of s21LineTexts) {
            expect(html, `S22 @ f=${f} showed S21 line "${txt}" under S22 title`).not.toContain(txt);
          }
        }
      }
    });
  }
});
