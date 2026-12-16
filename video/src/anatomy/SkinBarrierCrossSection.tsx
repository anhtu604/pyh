import React from 'react';
import type {OrganProps} from './ArterySection';
import {DiagramAnnotations, ProcessArrow, resolveCueLevel, type DiagramLabels} from './annotations';
import library from './library.json';
import {brand} from './palette';

const definition = library.components.skin_barrier_cross_section;

export const CONTENT_BOX = {left: 40, top: 47, width: 480, height: 452};
export const CUE_ACTIONS = ['surface', 'epidermis', 'dermis', 'penetrate'] as const;
export const FOCUS_REGIONS = definition.focus_regions;
export const LABELS: DiagramLabels = Object.fromEntries(
  Object.entries(definition.labels).map(([id, label]) => [
    id, {...label, anchor: [label.anchor[0], label.anchor[1]] as const},
  ]),
);

const clamp = (value: number) => Math.min(1, Math.max(0, value));
const surface = 'M44 181 C104 174 143 188 195 180 S281 177 325 181 S415 175 477 181';
const basement = 'M44 237 C70 228 86 249 111 238 S149 227 169 239 S206 247 227 237 S267 227 286 239 S324 247 346 237 S381 227 401 239 S442 248 477 237';
const vessel = 'M67 437 C147 403 190 442 254 422 S353 397 403 414 S445 436 464 426';

export const SkinBarrierCrossSection: React.FC<OrganProps> = ({
  state, severity, visibleLabels, cueProgress,
}) => {
  const puncture = state === 'diseased';
  const basePenetrate = puncture ? clamp(severity) * clamp(cueProgress?.penetrate ?? 1) : 0;
  const progress = puncture ? resolveCueLevel('penetrate', basePenetrate, LABELS, visibleLabels) : 0;
  const tipX = 376 - progress * 54;
  const tipY = 165 + progress * 185;
  const shaftY = 65 + progress * 24;
  const shaftX = tipX + (tipY - shaftY) * 0.34;
  const focus = (cue: string) => clamp(cueProgress?.[cue] ?? 0);
  const labels = visibleLabels?.filter((label) => puncture || label !== 'needle');

  return (
    <svg viewBox="0 0 560 560" width="100%" height="100%" role="img"
      aria-label="Mặt cắt hàng rào da" data-state={state}>
      <g data-layer="dermis" data-label-target="dermis">
        <path d="M477 237 L517 201 V454 L477 494Z" fill={brand.teal} />
        <path d={`${basement} V494 H44Z`} fill={brand.off_white} />
        <path d={`${basement} V494 H44Z`} fill={brand.teal} opacity=".29" />
        <path d="M44 279 C131 258 181 324 265 278 S408 276 477 268 V321 C376 344 338 306 260 328 S127 333 44 344Z"
          fill={brand.teal} opacity=".22" />
        <g data-label-target="connective">
          {[0, 1, 2].map((row) => (
            <path key={row}
              d={`M63 ${333 + row * 19} C118 ${287 + row * 19} 151 ${371 + row * 19} 205 ${336 + row * 19} S292 ${343 + row * 19} 331 ${318 + row * 19} S410 ${348 + row * 19} 455 ${332 + row * 19}`}
              fill="none" stroke={brand.navy} strokeWidth="3" opacity=".32" />
          ))}
        </g>
        <path d="M61 270 Q157 294 239 265 T453 270 V388 H61Z"
          fill={brand.yellow} opacity={focus('dermis') * 0.15} />
      </g>
      <g data-layer="blood-vessels" data-label-target="vessels" fill="none" strokeLinecap="round">
        <path d={vessel} stroke={brand.navy} strokeWidth="25" />
        <path d={vessel} stroke={brand.teal} strokeWidth="13" />
        <path d="M148 424 C139 398 132 373 161 354 M259 420 Q287 392 278 371 M401 414 Q424 392 430 370"
          stroke={brand.navy} strokeWidth="9" />
      </g>
      <g data-layer="epidermis" data-label-target="epidermis">
        <path d="M477 181 L517 145 V201 L477 237Z" fill={brand.yellow} />
        <path d="M477 181 L517 145 V201 L477 237Z" fill={brand.navy} opacity=".22" />
        <path d={`${basement} V181 H44Z`} fill={brand.yellow} />
        <path d={`${surface} L517 145 C365 136 196 139 84 145Z`} fill={brand.off_white} />
        <path d={`${surface} L517 145 C365 136 196 139 84 145Z`} fill={brand.yellow} opacity=".35" />
        <path d={`${surface} V199 Q401 192 327 200 T189 199 T44 200Z`} fill={brand.off_white} opacity=".45" />
        <path d={basement} stroke={brand.navy} strokeWidth="3" fill="none" />
        {Array.from({length: 11}, (_, index) => (
          <ellipse key={index} cx={68 + index * 38} cy={217 + (index % 3) * 4}
            rx="12" ry="5" fill={brand.navy} opacity=".24" />
        ))}
        <path d={surface} stroke={brand.yellow} strokeWidth="4" opacity={focus('epidermis')} fill="none" />
      </g>
      <g data-layer="surface-drop" data-label-target="surface">
        <ellipse cx="163" cy="171" rx="46" ry="10" fill={brand.navy} opacity=".16" />
        <path d="M122 163 C122 149 144 138 164 110 C179 135 205 149 205 164 C205 182 122 181 122 163Z"
          fill={brand.teal} stroke={brand.navy} strokeWidth="2" />
        <path d="M141 157 Q144 145 157 137" fill="none" stroke={brand.off_white} strokeWidth="4" strokeLinecap="round" />
        <ellipse cx="163" cy="168" rx="50" ry="17" fill="none"
          stroke={brand.yellow} strokeWidth="3" opacity={focus('surface')} />
      </g>
      {puncture && (
        <g data-layer="needle-path" data-label-target="needle">
          <path d={`M${shaftX} ${shaftY} l12 4 L${tipX + 11} ${tipY - 15} L${tipX} ${tipY}Z`}
            fill={brand.off_white} stroke={brand.navy} strokeWidth="2" />
          <ProcessArrow visible={progress > 0} d={`M398 173 L${tipX + 36} ${tipY + 10} l-4 -17 m4 17 l14 -9`} />
        </g>
      )}
      <DiagramAnnotations labels={puncture ? {
        ...LABELS, needle: {...LABELS.needle, anchor: [tipX, tipY]},
      } : LABELS} visibleLabels={labels} />
    </svg>
  );
};
