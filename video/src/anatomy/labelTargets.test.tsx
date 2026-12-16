import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it, vi} from 'vitest';
import {
  labelRequiredCues,
  pointInTargetBox,
  resolveCueLevel,
  resolveCuesForLabels,
  type DiagramLabels,
} from './annotations';
import type {OrganProps} from './ArterySection';
import {
  ANATOMY_COMPONENTS,
  ANATOMY_CUE_ACTIONS,
  ANATOMY_LABELS,
  R5_MECHANISM_COMPONENTS,
  R5_MECHANISM_CUE_ACTIONS,
  R5_MECHANISM_LABELS,
} from './registry';

vi.mock('remotion', () => ({
  useCurrentFrame: () => 120,
  useVideoConfig: () => ({fps: 30}),
}));

type RegisteredDiagram = {
  id: string;
  Component: React.FC<OrganProps>;
  cueActions: readonly string[];
  labels: DiagramLabels;
};

const ALL_REGISTERED_DIAGRAMS: readonly RegisteredDiagram[] = [
  ...(Object.keys(ANATOMY_COMPONENTS) as (keyof typeof ANATOMY_COMPONENTS)[]).map((subject) => ({
    id: subject,
    Component: ANATOMY_COMPONENTS[subject],
    cueActions: ANATOMY_CUE_ACTIONS[subject] ?? [],
    labels: ANATOMY_LABELS[subject] ?? {},
  })),
  ...(Object.keys(R5_MECHANISM_COMPONENTS) as (keyof typeof R5_MECHANISM_COMPONENTS)[]).map((id) => ({
    id,
    Component: R5_MECHANISM_COMPONENTS[id],
    cueActions: R5_MECHANISM_CUE_ACTIONS[id] ?? [],
    labels: R5_MECHANISM_LABELS[id] ?? {},
  })),
];

type ParsedTargetMatch = {
  tag: string;
  selfOpacity: number;
  ancestorMinOpacity: number;
  hiddenByStyle: boolean;
  hasVisibleContent: boolean;
};

const parseNumericOpacity = (attrText: string): number => {
  const match = attrText.match(/\bopacity="([^"]+)"/i);
  if (!match) return 1;
  const parsed = Number(match[1]);
  return Number.isFinite(parsed) ? parsed : 1;
};

const isHiddenByAttrs = (attrText: string): boolean =>
  /\bvisibility="hidden"/i.test(attrText) || /\bdisplay="none"/i.test(attrText);

const GRAPHIC_TAGS = new Set(['path', 'rect', 'circle', 'ellipse', 'polygon', 'polyline', 'line', 'text']);

/**
 * Lightweight SVG tag-stack scanner that locates every element with
 * `data-label-target="<targetId>"`, checks its own + every ancestor's opacity
 * and visibility, and confirms that a `<g>` target actually contains graphic primitives.
 */
const findLabelTargetsInSvg = (svg: string, targetId: string): ParsedTargetMatch[] => {
  const tokenRe = /<(\/?)([a-zA-Z][\w:-]*)([^>]*?)(\/?)>/g;
  type StackEntry = {
    tag: string;
    opacity: number;
    hidden: boolean;
    targetRecord?: ParsedTargetMatch;
  };
  const stack: StackEntry[] = [];
  const matches: ParsedTargetMatch[] = [];
  const targetAttr = `data-label-target="${targetId}"`;

  let match: RegExpExecArray | null;
  while ((match = tokenRe.exec(svg)) !== null) {
    const [, closingSlash, tagName, attrs, selfClosingSlash] = match;
    const tag = tagName.toLowerCase();

    if (closingSlash) {
      while (stack.length > 0) {
        const popped = stack.pop()!;
        if (popped.tag === tag) break;
      }
      continue;
    }

    const selfOpacity = parseNumericOpacity(attrs);
    const selfHidden = isHiddenByAttrs(attrs);
    const isGraphic = GRAPHIC_TAGS.has(tag);

    if (isGraphic && selfOpacity > 0 && !selfHidden) {
      for (const ancestor of stack) {
        if (ancestor.targetRecord) {
          ancestor.targetRecord.hasVisibleContent = true;
        }
      }
    }

    let targetRecord: ParsedTargetMatch | undefined;
    if (attrs.includes(targetAttr)) {
      let ancestorMinOpacity = selfOpacity;
      let hiddenByStyle = selfHidden;
      for (const ancestor of stack) {
        if (ancestor.opacity < ancestorMinOpacity) ancestorMinOpacity = ancestor.opacity;
        if (ancestor.hidden) hiddenByStyle = true;
      }
      targetRecord = {
        tag,
        selfOpacity,
        ancestorMinOpacity,
        hiddenByStyle,
        hasVisibleContent: isGraphic,
      };
      matches.push(targetRecord);
    }

    if (!selfClosingSlash) {
      stack.push({tag, opacity: selfOpacity, hidden: selfHidden, targetRecord});
    }
  }

  return matches;
};

describe('FX.25 label-target contract across all registered anatomy components', () => {
  it('detects missing targets, zero-opacity ancestors, and empty target groups accurately', () => {
    const hiddenByAncestor = findLabelTargetsInSvg(
      '<svg><g opacity="0"><g data-label-target="x"><circle cx="10" cy="10" r="5"/></g></g></svg>',
      'x',
    );
    expect(hiddenByAncestor).toHaveLength(1);
    expect(hiddenByAncestor[0].ancestorMinOpacity).toBe(0);

    const emptyGroup = findLabelTargetsInSvg('<svg><g data-label-target="x"></g></svg>', 'x');
    expect(emptyGroup).toHaveLength(1);
    expect(emptyGroup[0].hasVisibleContent).toBe(false);

    const visible = findLabelTargetsInSvg(
      '<svg><g opacity="0.8"><g data-label-target="x"><path d="M0 0 L10 10"/></g></g></svg>',
      'x',
    );
    expect(visible).toHaveLength(1);
    expect(visible[0].ancestorMinOpacity).toBe(0.8);
    expect(visible[0].hasVisibleContent).toBe(true);
  });

  it('scans all 39 registered diagrams from registry.ts', () => {
    expect(ALL_REGISTERED_DIAGRAMS.length).toBe(39);
    const withCues = ALL_REGISTERED_DIAGRAMS.filter((d) => d.cueActions.length > 0);
    expect(withCues.length).toBeGreaterThanOrEqual(35);
  });

  it('helper resolveCueLevel and resolveCuesForLabels force only cues required by visibleLabels', () => {
    const sampleLabels: DiagramLabels = {
      always: {
        text: 'Always',
        region: 'overview',
        x: 10,
        y: 10,
        width: 80,
        height: 30,
        anchor: [50, 50],
        target: 'always',
        targetBox: {left: 20, top: 20, width: 60, height: 60},
      },
      stepA: {
        text: 'Step A',
        region: 'overview',
        x: 10,
        y: 50,
        width: 80,
        height: 30,
        anchor: [100, 100],
        target: 'stepA',
        requires: 'a',
        targetBox: {left: 80, top: 80, width: 40, height: 40},
      },
      stepBC: {
        text: 'Step BC',
        region: 'overview',
        x: 10,
        y: 90,
        width: 80,
        height: 30,
        anchor: [150, 150],
        target: 'stepBC',
        requires: ['b', 'c'],
        targetBox: {left: 130, top: 130, width: 40, height: 40},
      },
    };

    expect(resolveCueLevel('a', 0, sampleLabels, [])).toBe(0);
    expect(resolveCueLevel('a', 0.3, sampleLabels, [])).toBe(0.3);
    expect(resolveCueLevel('a', 0, sampleLabels, ['stepA'])).toBe(1);
    expect(resolveCueLevel('a', 0.3, sampleLabels, ['stepA'])).toBe(1);
    expect(resolveCueLevel('b', 0, sampleLabels, ['stepA'])).toBe(0);

    expect(
      resolveCuesForLabels(['a', 'b', 'c'] as const, {a: 0, b: 0.4, c: 0}, sampleLabels, ['stepA']),
    ).toEqual({a: 1, b: 0.4, c: 0});

    expect(
      resolveCuesForLabels(['a', 'b', 'c'] as const, {a: 0, b: 0, c: 0}, sampleLabels, ['stepBC']),
    ).toEqual({a: 0, b: 1, c: 1});
  });

  const cueDiagrams = ALL_REGISTERED_DIAGRAMS.filter((d) => d.cueActions.length > 0);

  it.each(cueDiagrams.map((d) => [d.id, d] as const))(
    '%s declares target, targetBox, valid requires, and renders visible target for every label across undefined / 0 / 1 cues',
    (id, {Component, cueActions, labels}) => {
      const labelEntries = Object.entries(labels);
      const zeroCues = Object.fromEntries(cueActions.map((a) => [a, 0]));
      const oneCues = Object.fromEntries(cueActions.map((a) => [a, 1]));

      const cueStates: ReadonlyArray<{name: string; cueProgress: Record<string, number> | undefined}> = [
        {name: 'cueProgress=undefined', cueProgress: undefined},
        {name: 'cueProgress=all 0', cueProgress: zeroCues},
        {name: 'cueProgress=all 1', cueProgress: oneCues},
      ];

      for (const [labelId, label] of labelEntries) {
        // 1. Metadata contract: fails immediately if a component forgets target or targetBox.
        expect(label.target, `${id}/${labelId} must declare target`).toBe(labelId);
        expect(label.targetBox, `${id}/${labelId} must declare targetBox`).toBeDefined();
        const box = label.targetBox!;
        expect(box.width, `${id}/${labelId} targetBox width`).toBeGreaterThan(0);
        expect(box.height, `${id}/${labelId} targetBox height`).toBeGreaterThan(0);
        expect(
          pointInTargetBox(label.anchor, box),
          `${id}/${labelId} anchor [${label.anchor.join(', ')}] must lie inside targetBox ${JSON.stringify(box)}`,
        ).toBe(true);

        for (const reqAction of labelRequiredCues(label)) {
          expect(
            cueActions,
            `${id}/${labelId} requires unknown cue action "${reqAction}"`,
          ).toContain(reqAction);
        }

        // 2. Render contract in diseased state across undefined / all 0 / all 1 cues.
        for (const {name, cueProgress} of cueStates) {
          const svg = renderToStaticMarkup(
            <Component
              state="diseased"
              severity={1}
              cueProgress={cueProgress}
              visibleLabels={[labelId]}
            />,
          );
          expect(svg, `${id}/${labelId} (${name}) must render data-label`).toContain(
            `data-label="${labelId}"`,
          );

          const matches = findLabelTargetsInSvg(svg, label.target!);
          expect(
            matches.length,
            `${id}/${labelId} (${name}) missing [data-label-target="${label.target}"]`,
          ).toBeGreaterThan(0);
          expect(
            matches.some(
              (m) => m.ancestorMinOpacity > 0 && !m.hiddenByStyle && m.hasVisibleContent,
            ),
            `${id}/${labelId} (${name}) target hidden or empty: ${JSON.stringify(matches)}`,
          ).toBe(true);
        }

        // 3. Normal state safety: if a label IS rendered in normal state, its target must also be visible.
        for (const {name, cueProgress} of cueStates) {
          const normalSvg = renderToStaticMarkup(
            <Component
              state="normal"
              severity={0}
              cueProgress={cueProgress}
              visibleLabels={[labelId]}
            />,
          );
          if (normalSvg.includes(`data-label="${labelId}"`)) {
            const matches = findLabelTargetsInSvg(normalSvg, label.target!);
            expect(
              matches.length,
              `${id}/${labelId} normal (${name}) rendered label without [data-label-target="${label.target}"]`,
            ).toBeGreaterThan(0);
            expect(
              matches.some(
                (m) => m.ancestorMinOpacity > 0 && !m.hiddenByStyle && m.hasVisibleContent,
              ),
              `${id}/${labelId} normal (${name}) target hidden or empty: ${JSON.stringify(matches)}`,
            ).toBe(true);
          }
        }
      }
    },
  );
});
