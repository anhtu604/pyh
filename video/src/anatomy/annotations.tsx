import React from 'react';
import {brand} from './palette';
export type FocusRegion = {left: number; top: number; width: number; height: number};
export type TargetBox = {left: number; top: number; width: number; height: number};
export type DiagramLabel = {
  text: string;
  region: string;
  x: number;
  y: number;
  width: number;
  height: number;
  anchor: readonly [number, number];
  /** Target element id matching SVG `data-label-target="<target>"`. */
  target?: string;
  /** Cue action(s) required to draw the target; omitted when the target is always drawn. */
  requires?: string | readonly string[];
  /** Declared bounding box of the target graphic in diagram viewBox coordinates. */
  targetBox?: TargetBox;
};
export type DiagramLabels = Record<string, DiagramLabel>;

const clamp01 = (v: number): number => Math.max(0, Math.min(1, v));

/** Normalize `label.requires` into an array of cue action names. */
export const labelRequiredCues = (label?: DiagramLabel): readonly string[] => {
  if (!label?.requires) return [];
  return typeof label.requires === 'string' ? [label.requires] : label.requires;
};

/** Collect all cue actions required by currently visible labels. */
export const requiredCuesForLabels = (
  labels: DiagramLabels,
  visibleLabels?: readonly string[],
): Set<string> => {
  const required = new Set<string>();
  if (!visibleLabels || visibleLabels.length === 0) return required;
  for (const id of visibleLabels) {
    for (const action of labelRequiredCues(labels[id])) {
      required.add(action);
    }
  }
  return required;
};

/**
 * FX.25 unified cue-visibility rule (following FX.18b):
 * - When a visible label requires an action, force that cue level to `Math.max(base, 1)`
 *   so the target graphic is drawn in full and no label ever points at empty space.
 * - When no visible label requires an action, keep `base` unchanged so sequential cue
 *   reveals are unaffected.
 */
export const resolveCueLevel = (
  action: string,
  baseValue: number,
  labels: DiagramLabels,
  visibleLabels?: readonly string[],
): number => {
  const base = Number.isFinite(baseValue) ? clamp01(baseValue) : 0;
  return requiredCuesForLabels(labels, visibleLabels).has(action)
    ? Math.max(base, 1)
    : base;
};

/** Resolve every cue action in `actions` with the FX.25 label-target guarantee. */
export const resolveCuesForLabels = <T extends string>(
  actions: readonly T[],
  cueProgress: Record<string, number> | undefined,
  labels: DiagramLabels,
  visibleLabels?: readonly string[],
  defaultWhenUndefined = 1,
): Record<T, number> => {
  const required = requiredCuesForLabels(labels, visibleLabels);
  const resolved = {} as Record<T, number>;
  for (const action of actions) {
    const raw = cueProgress ? (cueProgress[action] ?? 0) : defaultWhenUndefined;
    const base = Number.isFinite(raw) ? clamp01(raw) : 0;
    resolved[action] = required.has(action) ? Math.max(base, 1) : base;
  }
  return resolved;
};

/** Check whether `[x, y]` lies inside `box` (inclusive of borders). */
export const pointInTargetBox = (
  point: readonly [number, number],
  box: TargetBox,
): boolean =>
  point[0] >= box.left &&
  point[0] <= box.left + box.width &&
  point[1] >= box.top &&
  point[1] <= box.top + box.height;

/** Fixed terminology only. Screen-space overlay may reuse this renderer after camera motion. */
export const DiagramAnnotations: React.FC<{labels: DiagramLabels; visibleLabels?: readonly string[]; fontSize?: number}> = ({labels, visibleLabels = [], fontSize = 18}) => <g data-layer="annotations" pointerEvents="none">
  {[...new Set(visibleLabels)].slice(0, 6).map(id => {
    const label = labels[id];
    if (!label) return null;
    const {x, y, width, height, anchor} = label;
    const startX = Math.max(x, Math.min(x + width, anchor[0]));
    const startY = anchor[1] < y ? y : anchor[1] > y + height ? y + height : y + height / 2;
    const baselineOffset = Math.round(fontSize * 0.34);
    return <g key={id} data-label={id}>
      <path data-leader={id} d={`M${startX} ${startY} L${anchor[0]} ${anchor[1]}`} fill="none" stroke={brand.off_white} strokeWidth="4"/>
      <path d={`M${startX} ${startY} L${anchor[0]} ${anchor[1]}`} fill="none" stroke={brand.navy} strokeWidth="1.6"/>
      <circle cx={anchor[0]} cy={anchor[1]} r="3.5" fill={brand.yellow}/>
      <rect x={x} y={y} width={width} height={height} rx="8" fill={brand.off_white} stroke={brand.navy} strokeWidth="1.8"/>
      <text x={x + width / 2} y={y + height / 2 + baselineOffset} textAnchor="middle" fontFamily="Be Vietnam Pro, sans-serif" fontSize={String(fontSize)} fontWeight="800" fill={brand.navy} stroke={brand.off_white} strokeWidth="2.5" paintOrder="stroke fill">{label.text}</text>
    </g>;
  })}
</g>;
export const ProcessArrow: React.FC<{d: string; visible?: boolean}> = ({d, visible = true}) => visible ? <path data-process-arrow="true" d={d} fill="none" stroke={brand.yellow} strokeWidth="4" strokeLinecap="round" strokeLinejoin="round"/> : null;

