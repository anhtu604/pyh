import React from 'react';
import type {OrganProps} from './ArterySection';
import {brand} from './palette';
import {DiagramAnnotations, ProcessArrow, type DiagramLabels} from './annotations';
import {fourTones, mixHex, smoothstep} from './shade';

export const CONTENT_BOX = {left: 28, top: 28, width: 504, height: 504};

export const CUE_ACTIONS = ['surface', 'epithelium', 'contact', 'immune'] as const;

export const FOCUS_REGIONS = {
  overview: {left: 0, top: 0, width: 560, height: 560},
  mucosa: {left: 36, top: 140, width: 488, height: 196},
  epithelium: {left: 44, top: 160, width: 472, height: 148},
  immune: {left: 112, top: 248, width: 336, height: 176},
  contact: {left: 124, top: 82, width: 292, height: 120},
};

export const LABELS: DiagramLabels = {
  mucosa: {text: 'Niêm mạc', region: 'mucosa', x: 24, y: 18, width: 148, height: 36, anchor: [112, 174], target: 'mucosa', targetBox: {left: 32, top: 152, width: 496, height: 38}},
  epithelium: {text: 'Biểu mô', region: 'epithelium', x: 396, y: 18, width: 140, height: 36, anchor: [432, 224], target: 'epithelium', targetBox: {left: 32, top: 160, width: 496, height: 146}},
  immune: {text: 'Tế bào miễn dịch', region: 'immune', x: 320, y: 504, width: 216, height: 36, anchor: [348, 344], target: 'immune', targetBox: {left: 324, top: 324, width: 48, height: 40}},
};

const clamp01 = (v: number) => Math.max(0, Math.min(1, v));

const lumenBase = mixHex(brand.off_white, brand.teal, 0.08);
const lumenMid = mixHex(brand.off_white, brand.teal, 0.16);
const lumenNear = mixHex(brand.off_white, brand.teal, 0.24);

const stromaTones = fourTones(mixHex(brand.off_white, brand.teal, 0.34));
const fiberStroke = mixHex(brand.navy, brand.teal, 0.32);
const fibroblastFill = mixHex(brand.off_white, brand.teal, 0.55);

const vesselWall = mixHex(brand.navy, brand.teal, 0.26);
const vesselLumen = mixHex(brand.navy, brand.teal, 0.58);
const vesselInner = mixHex(brand.off_white, brand.teal, 0.38);

const epiTones = fourTones(brand.teal);
const epiSoft = mixHex(brand.off_white, brand.teal, 0.45);
const epiSuperficial = mixHex(brand.off_white, brand.teal, 0.68);
const epiApicalFilm = mixHex(brand.off_white, brand.teal, 0.85);
const epiNucleusMid = mixHex(brand.navy, brand.teal, 0.34);

const immuneRestTones = fourTones(mixHex(brand.navy, brand.teal, 0.45));
const immuneActiveTones = fourTones(brand.yellow);
const fluidTones = fourTones(brand.teal);

const basementPath =
  'M32 292 Q78 306 125 284 Q172 306 220 294 Q250 284 280 280 Q318 306 364 294 Q400 282 435 284 Q482 306 528 292';

const fibroblasts = [
  [88, 344, -6],
  [186, 408, 8],
  [326, 412, -5],
  [462, 340, 7],
  [244, 502, -3],
] as const;

const capillaryLoops = [
  'M96 466 C94 406 104 360 125 360 C146 360 156 406 154 466',
  'M250 466 C248 402 258 356 280 356 C302 356 312 402 310 466',
  'M406 466 C404 408 414 362 435 362 C456 362 466 408 464 466',
] as const;

const endothelialNodes = [
  [101, 412, -84],
  [125, 360, 0],
  [149, 414, 84],
  [255, 408, -84],
  [280, 356, 0],
  [305, 410, 84],
  [411, 414, -84],
  [435, 362, 0],
] as const;

const basalCellsY = [278, 278, 270, 278, 276, 268, 278, 276, 270, 278] as const;
const midLowerX = [68, 120, 172, 224, 276, 328, 380, 432, 484] as const;
const midUpperX = [94, 146, 198, 250, 302, 354, 406, 458, 502] as const;
const superficialX = [80, 146, 212, 278, 344, 410, 476] as const;

/**
 * Flat-shaded cross section of non-keratinized moist mucosa exposed to fluid
 * on a completely intact epithelial surface (no wound, cut, or needle).
 */
export const MucosaExposure: React.FC<OrganProps> = ({
  state,
  severity,
  visibleLabels,
  focus,
  cueProgress,
}) => {
  const level = state === 'normal' ? 0 : clamp01(severity);
  const cue = (action: (typeof CUE_ACTIONS)[number]) =>
    clamp01(cueProgress?.[action] ?? 0);

  const surfaceProgress = cueProgress ? cue('surface') : focus === 'mucosa' ? 1 : 0;
  const epitheliumProgress = cueProgress ? cue('epithelium') : focus === 'epithelium' ? 1 : 0;
  const contactProgress = level * (cueProgress ? cue('contact') : 1);
  const immuneProgress = level * (cueProgress ? cue('immune') : 1);

  const contactActive = state === 'diseased' && contactProgress > 0;
  const immuneActive = state === 'diseased' && immuneProgress > 0;

  const ct = contactActive ? smoothstep(contactProgress) : 0;
  const spreadHalf = 24 + ct * 56;
  const domeHeight = 48 - ct * 22;
  const baseY = 162;

  const itones = immuneActive ? immuneActiveTones : immuneRestTones;
  // FX2 (bác sĩ 2026-12-12, 1a): vào xong đứng yên, không lặp.
  const pulse = immuneActive ? 0.8 : 0;
  const bloodDrift = 0;

  return (
    <svg
      viewBox="0 0 560 560"
      width="100%"
      height="100%"
      role="img"
      aria-label="Mặt cắt niêm mạc tiếp xúc dịch trên bề mặt nguyên vẹn"
      data-state={state}
      data-severity={level}
      data-intact-surface="true"
    >
      {/* 1. Sample cutaway window and moist luminal space */}
      <g data-layer="sample-window">
        <rect x="33" y="33" width="500" height="500" rx="32" fill={brand.night} opacity="0.22" />
        <rect x="28" y="28" width="504" height="504" rx="32" fill={brand.navy} />
        <rect x="32" y="32" width="496" height="280" rx="28" fill={lumenBase} />
        <ellipse cx="280" cy="108" rx="218" ry="72" fill={lumenMid} />
        <path d="M32 132 Q160 118 280 132 T528 128 V176 H32Z" fill={lumenNear} />
        <rect
          x="34"
          y="34"
          width="492"
          height="492"
          rx="26"
          fill="none"
          stroke={brand.off_white}
          strokeWidth="1.4"
          opacity="0.65"
        />
      </g>

      {/* 2. Lamina propria connective tissue with wavy fibers and fibroblasts */}
      <g data-layer="lamina-propria">
        <path
          d={`${basementPath} V500 Q528 528 500 528 H60 Q32 528 32 500Z`}
          fill={stromaTones[3]}
        />
        <path
          d="M32 332 Q140 316 260 332 T528 326 V500 Q528 528 500 528 H60 Q32 528 32 500Z"
          fill={stromaTones[2]}
        />
        <path
          d={`${basementPath} V406 Q400 422 280 408 T32 414Z`}
          fill={stromaTones[1]}
        />
        <path
          d={`${basementPath} V322 Q435 304 364 318 T220 316 T125 306 T32 318Z`}
          fill={stromaTones[0]}
        />
        <path
          d="M46 334 Q138 318 228 336 T412 332 T514 330 M48 496 Q150 482 258 498 T512 492"
          fill="none"
          stroke={fiberStroke}
          strokeWidth="1.6"
          strokeLinecap="round"
        />
        <path
          d="M52 346 Q146 330 234 348 T418 344 T510 342 M54 508 Q154 494 264 510 T508 504"
          fill="none"
          stroke={stromaTones[0]}
          strokeWidth="1"
          opacity="0.7"
          strokeLinecap="round"
        />
        {fibroblasts.map(([cx, cy, deg], index) => (
          <g key={index} transform={`translate(${cx} ${cy}) rotate(${deg})`}>
            <path
              d="M-24 0 Q-9 -5.5 0 -5.5 Q9 -5.5 24 0 Q9 5.5 0 5.5 Q-9 5.5 -24 0Z"
              fill={fibroblastFill}
              stroke={brand.navy}
              strokeWidth="0.75"
            />
            <ellipse rx="6.5" ry="2.4" fill={brand.navy} />
          </g>
        ))}
      </g>

      {/* 3. Subepithelial capillary plexus loops and intraluminal blood cells */}
      <g data-layer="capillaries">
        <path
          d="M52 468 Q168 458 280 470 T508 466"
          fill="none"
          stroke={brand.night}
          strokeWidth="28"
          strokeLinecap="round"
          opacity="0.2"
        />
        <path
          d="M52 466 Q168 456 280 468 T508 464"
          fill="none"
          stroke={brand.navy}
          strokeWidth="24"
          strokeLinecap="round"
        />
        <path
          d="M52 466 Q168 456 280 468 T508 464"
          fill="none"
          stroke={vesselWall}
          strokeWidth="18"
          strokeLinecap="round"
        />
        <path
          d="M54 466 Q168 456 280 468 T506 464"
          fill="none"
          stroke={vesselLumen}
          strokeWidth="12"
          strokeLinecap="round"
        />
        <path
          d="M60 464 Q168 454 280 466 T500 462"
          fill="none"
          stroke={vesselInner}
          strokeWidth="5"
          strokeLinecap="round"
          opacity="0.65"
        />

        {capillaryLoops.map((loopD, index) => (
          <g key={index}>
            <path
              d={loopD}
              fill="none"
              stroke={brand.navy}
              strokeWidth="17"
              strokeLinecap="round"
            />
            <path
              d={loopD}
              fill="none"
              stroke={vesselWall}
              strokeWidth="13"
              strokeLinecap="round"
            />
            <path
              d={loopD}
              fill="none"
              stroke={vesselLumen}
              strokeWidth="8.5"
              strokeLinecap="round"
            />
            <path
              d={loopD}
              fill="none"
              stroke={vesselInner}
              strokeWidth="3.2"
              strokeLinecap="round"
              opacity="0.6"
            />
          </g>
        ))}

        {endothelialNodes.map(([cx, cy, deg], index) => (
          <g key={index} transform={`translate(${cx} ${cy}) rotate(${deg})`}>
            <ellipse rx="7.5" ry="2.8" fill={vesselWall} />
            <ellipse rx="4.5" ry="1.6" fill={brand.navy} />
          </g>
        ))}

        {[0, 1, 2, 3, 4, 5].map((index) => {
          const x = 68 + ((index * 68 + bloodDrift) % 410);
          const y = 464 + (index % 2 === 0 ? -2 : 3);
          return (
            <g
              key={index}
              transform={`translate(${x} ${y}) rotate(${(index % 3 - 1) * 8})`}
            >
              <ellipse rx="10.5" ry="6.2" fill={brand.navy} />
              <ellipse cy="-0.5" rx="9" ry="5" fill={brand.teal} />
              <ellipse cy="-0.8" rx="4.4" ry="2.1" fill={brand.off_white} />
            </g>
          );
        })}
      </g>

      {/* 4. Non-keratinized stratified squamous epithelium with moist intact film */}
      <g data-layer="epithelium" data-label-target="epithelium">
        <path
          d={basementPath}
          fill="none"
          stroke={brand.night}
          strokeWidth="5"
          opacity="0.18"
        />
        <path
          d={`M32 166 Q160 160 280 166 T528 166 V292 Q482 306 435 284 Q400 282 364 294 Q318 306 280 280 Q250 284 220 294 Q172 306 125 284 Q78 306 32 292Z`}
          fill={epiTones[2]}
        />
        <path
          d="M32 194 Q160 190 280 194 T528 194 V254 Q435 244 364 256 T220 256 T125 246 T32 254Z"
          fill={epiTones[1]}
        />
        <path
          d="M32 166 Q160 160 280 166 T528 166 V198 Q400 192 280 198 T32 196Z"
          fill={epiSuperficial}
        />

        {/* Basal cuboidal cells with tall oval nuclei */}
        {basalCellsY.map((cy, index) => {
          const cx = 58 + index * 49;
          return (
            <g key={index}>
              <rect
                x={cx - 19}
                y={cy - 15}
                width="38"
                height="26"
                rx="8"
                fill={epiTones[1]}
                stroke={epiTones[3]}
                strokeWidth="1"
              />
              <ellipse cx={cx} cy={cy - 2} rx="7" ry="9" fill={brand.navy} />
            </g>
          );
        })}

        {/* Intermediate polygonal epithelial cell tiers */}
        {midLowerX.map((cx, index) => {
          const cy = 236 + (index % 2 === 0 ? -3 : 3);
          return (
            <g key={index}>
              <rect
                x={cx - 21}
                y={cy - 12}
                width="42"
                height="24"
                rx="10"
                fill={epiSoft}
                stroke={epiTones[2]}
                strokeWidth="1"
              />
              <ellipse cx={cx} cy={cy} rx="6.5" ry="5" fill={brand.navy} opacity="0.9" />
            </g>
          );
        })}
        {midUpperX.map((cx, index) => {
          const cy = 208 + (index % 2 === 0 ? 2 : -2);
          return (
            <g key={index}>
              <rect
                x={cx - 21}
                y={cy - 10}
                width="42"
                height="20"
                rx="9"
                fill={epiSoft}
                stroke={epiTones[2]}
                strokeWidth="0.95"
              />
              <ellipse cx={cx} cy={cy} rx="6.2" ry="4.2" fill={brand.navy} opacity="0.86" />
            </g>
          );
        })}

        {/* Superficial flattened nucleated squamous cells & moist mucus film (mucosal surface) */}
        <g data-label-target="mucosa">
          {superficialX.map((cx, index) => {
            const sy = 180 + (index % 2 === 0 ? -1 : 1.5);
            return (
              <g key={index}>
                <ellipse
                  cx={cx}
                  cy={sy}
                  rx="30"
                  ry="7.5"
                  fill={epiSuperficial}
                  stroke={epiTones[1]}
                  strokeWidth="1"
                />
                <ellipse cx={cx} cy={sy} rx="9.5" ry="3" fill={epiNucleusMid} />
              </g>
            );
          })}

          {/* Smooth, unbroken moist mucosal mucus film */}
          <path
            d="M32 158 Q160 152 280 158 T528 158 V167 Q400 163 280 167 T32 167Z"
            fill={epiApicalFilm}
          />
          <path
            d="M40 160 Q160 154 280 160 T520 160"
            fill="none"
            stroke={brand.off_white}
            strokeWidth="2.2"
            strokeLinecap="round"
            opacity="0.9"
          />
          <path
            d="M32 166 Q160 160 280 166 T528 166"
            fill="none"
            stroke={brand.teal}
            strokeWidth="1.4"
            opacity="0.7"
          />
        </g>
        <path
          d={basementPath}
          fill="none"
          stroke={brand.navy}
          strokeWidth="2.8"
          strokeLinecap="round"
        />

        {epitheliumProgress > 0 && (
          <path
            data-cue-active="epithelium"
            d="M38 166 Q160 160 280 166 T522 166 V288 Q435 280 364 292 T220 292 T125 282 T38 290Z"
            fill="none"
            stroke={brand.yellow}
            strokeWidth="3.5"
            opacity={smoothstep(epitheliumProgress) * 0.9}
          />
        )}
        {surfaceProgress > 0 && (
          <path
            data-cue-active="surface"
            d="M36 160 Q160 154 280 160 T524 160"
            fill="none"
            stroke={brand.yellow}
            strokeWidth="5.5"
            strokeLinecap="round"
            opacity={smoothstep(surfaceProgress) * 0.95}
          />
        )}
      </g>

      {/* 5. Resident mucosal immune cells: intraepithelial dendritic + lamina propria APC/T-cells */}
      <g data-layer="immune-cells">
        {/* Intraepithelial Langerhans / dendritic cells extending branches between intact cells */}
        {[
          [176, 246],
          [388, 242],
        ].map(([cx, cy], index) => (
          <g key={index} transform={`translate(${cx} ${cy})`}>
            <path
              d="M0 -42 L4 -14 L22 -30 L10 -6 L24 4 L8 8 L12 24 L0 12 L-14 22 L-8 6 L-24 2 L-10 -8 L-20 -32 L-4 -14Z"
              fill={brand.night}
              opacity="0.16"
              transform="translate(1.5 2)"
            />
            <path
              d="M0 -42 L4 -14 L22 -30 L10 -6 L24 4 L8 8 L12 24 L0 12 L-14 22 L-8 6 L-24 2 L-10 -8 L-20 -32 L-4 -14Z"
              fill={itones[2]}
              stroke={brand.navy}
              strokeWidth="1"
              strokeLinejoin="round"
            />
            <circle r="8.5" fill={itones[1]} />
            <circle cx="-1.5" cy="-1.5" r="4.5" fill={itones[0]} />
            <ellipse rx="4.2" ry="3.2" fill={brand.navy} />
            {immuneActive && (
              <circle
                data-immune-active="true"
                r="14"
                fill="none"
                stroke={brand.yellow}
                strokeWidth="2"
                opacity={pulse * smoothstep(immuneProgress)}
              />
            )}
          </g>
        ))}

        {/* Lamina propria resident macrophage */}
        <g transform="translate(212 356)">
          <path
            d="M-24 2 C-26 -10 -14 -18 -2 -16 C10 -20 22 -12 24 0 C26 12 14 19 2 17 C-10 21 -22 14 -24 2Z"
            fill={brand.night}
            opacity="0.18"
            transform="translate(2 2)"
          />
          <path
            d="M-24 2 C-26 -10 -14 -18 -2 -16 C10 -20 22 -12 24 0 C26 12 14 19 2 17 C-10 21 -22 14 -24 2Z"
            fill={itones[2]}
            stroke={brand.navy}
            strokeWidth="1.2"
          />
          <path
            d="M-19 1 C-20 -8 -10 -14 -1 -12 C8 -15 17 -9 18 0 C19 9 10 14 1 13 C-8 15 -18 10 -19 1Z"
            fill={itones[1]}
          />
          <ellipse cx="-6" cy="-4" rx="7" ry="4" fill={itones[0]} />
          <path
            d="M-7 -6 C-12 -1 -9 8 -1 9 C5 9 9 5 7 2 C2 4 1 -2 3 -5 C0 -8 -4 -8 -7 -6Z"
            fill={brand.navy}
          />
          <circle cx="-2" cy="1" r="1.8" fill={brand.off_white} />
          {immuneActive && (
            <ellipse
              data-immune-active="true"
              rx="28"
              ry="21"
              fill="none"
              stroke={brand.yellow}
              strokeWidth="2.4"
              opacity={pulse * smoothstep(immuneProgress)}
            />
          )}
        </g>

        {/* Lamina propria T-helper lymphocyte */}
        <g transform="translate(282 376)">
          <circle cx="1.5" cy="2" r="15.5" fill={brand.night} opacity="0.18" />
          <circle r="15" fill={itones[2]} stroke={brand.navy} strokeWidth="1.2" />
          <circle r="12" fill={itones[1]} />
          <ellipse cx="-3" cy="-4" rx="5.5" ry="3.2" fill={itones[0]} />
          <circle cx="0.5" cy="1" r="8.2" fill={brand.navy} />
          <circle cx="-1.5" cy="-0.5" r="2" fill={brand.off_white} />
          {immuneActive && (
            <circle
              data-immune-active="true"
              r="19.5"
              fill="none"
              stroke={brand.yellow}
              strokeWidth="2.2"
              opacity={pulse * smoothstep(immuneProgress)}
            />
          )}
        </g>

        {/* Primary lamina propria immune sentinel at anchor (348, 344) */}
        <g data-label-target="immune" transform="translate(348 344)">
          <path
            d="M-22 0 C-23 -12 -12 -20 0 -18 C12 -21 23 -11 22 1 C24 13 12 21 0 18 C-12 21 -21 12 -22 0Z"
            fill={brand.night}
            opacity="0.18"
            transform="translate(2 2)"
          />
          <path
            d="M-22 0 C-23 -12 -12 -20 0 -18 C12 -21 23 -11 22 1 C24 13 12 21 0 18 C-12 21 -21 12 -22 0Z"
            fill={itones[2]}
            stroke={brand.navy}
            strokeWidth="1.3"
          />
          <ellipse rx="15.5" ry="12.5" fill={itones[1]} />
          <ellipse cx="-4.5" cy="-4.5" rx="6.5" ry="3.8" fill={itones[0]} />
          <ellipse cx="1" cy="1" rx="8.2" ry="6.4" fill={brand.navy} />
          <circle cx="-1" cy="-0.5" r="2" fill={brand.off_white} />
          {immuneActive && (
            <circle
              data-immune-active="true"
              r="27"
              fill="none"
              stroke={brand.yellow}
              strokeWidth="2.6"
              opacity={pulse * smoothstep(immuneProgress)}
            />
          )}
        </g>

        {immuneActive && (
          <g opacity={smoothstep(immuneProgress) * 0.9}>
            <circle cx="246" cy="348" r="3" fill={brand.yellow} />
            <circle cx="264" cy="356" r="2.6" fill={brand.yellow} />
            <circle cx="314" cy="354" r="3" fill={brand.yellow} />
            <circle cx="364" cy="312" r="2.8" fill={brand.yellow} />
          </g>
        )}
      </g>

      {/* 6. Fluid droplet / mucosal surface contact on intact epithelium */}
      <g data-layer="fluid-contact">
        {!contactActive ? (
          <g>
            <ellipse cx="240" cy="144" rx="18" ry="4" fill={brand.night} opacity="0.12" />
            <path
              d="M240 86 C250 100 262 110 262 121 C262 132 252 138 240 138 C228 138 218 132 218 121 C218 110 230 100 240 86Z"
              fill={fluidTones[2]}
              stroke={brand.navy}
              strokeWidth="1.6"
            />
            <path
              d="M240 91 C248 103 257 112 257 121 C257 129 249 134 240 134 C231 134 223 129 223 121 C223 112 232 103 240 91Z"
              fill={fluidTones[1]}
            />
            <path
              d="M230 120 Q231 110 237 104"
              fill="none"
              stroke={brand.off_white}
              strokeWidth="3.2"
              strokeLinecap="round"
            />
          </g>
        ) : (
          <g data-surface-contact="true">
            <ellipse
              cx="240"
              cy={baseY + 2}
              rx={spreadHalf + 6}
              ry="5.5"
              fill={brand.night}
              opacity="0.16"
            />
            <path
              d={`M${240 - spreadHalf} ${baseY} C${240 - spreadHalf} ${baseY - domeHeight * 0.65} ${240 - spreadHalf * 0.42} ${baseY - domeHeight} 240 ${baseY - domeHeight} C${240 + spreadHalf * 0.42} ${baseY - domeHeight} ${240 + spreadHalf} ${baseY - domeHeight * 0.65} ${240 + spreadHalf} ${baseY} Q240 ${baseY + 4} ${240 - spreadHalf} ${baseY}Z`}
              fill={fluidTones[2]}
              stroke={brand.navy}
              strokeWidth="1.6"
            />
            <path
              d={`M${240 - spreadHalf + 6} ${baseY - 1.5} C${240 - spreadHalf + 6} ${baseY - domeHeight * 0.6} ${240 - spreadHalf * 0.36} ${baseY - domeHeight + 4} 240 ${baseY - domeHeight + 4} C${240 + spreadHalf * 0.36} ${baseY - domeHeight + 4} ${240 + spreadHalf - 6} ${baseY - domeHeight * 0.6} ${240 + spreadHalf - 6} ${baseY - 1.5} Q240 ${baseY + 1.5} ${240 - spreadHalf + 6} ${baseY - 1.5}Z`}
              fill={fluidTones[1]}
            />
            <ellipse
              cx={240 - spreadHalf * 0.16}
              cy={baseY - domeHeight * 0.48}
              rx={spreadHalf * 0.46}
              ry={domeHeight * 0.24}
              fill={fluidTones[0]}
              opacity="0.7"
            />
            <path
              d={`M${240 - spreadHalf * 0.56} ${baseY - domeHeight * 0.44} Q${240 - spreadHalf * 0.22} ${baseY - domeHeight * 0.72} ${240 + spreadHalf * 0.12} ${baseY - domeHeight * 0.68}`}
              fill="none"
              stroke={brand.off_white}
              strokeWidth="3.2"
              strokeLinecap="round"
            />
            <path
              d={`M${240 - spreadHalf + 4} ${baseY} Q240 ${baseY + 3.5} ${240 + spreadHalf - 4} ${baseY}`}
              fill="none"
              stroke={brand.yellow}
              strokeWidth="4"
              strokeLinecap="round"
              opacity={0.45 + 0.5 * ct}
            />
            {[
              [240 - spreadHalf * 0.55, baseY - 4],
              [240 - spreadHalf * 0.18, baseY - 6],
              [240 + spreadHalf * 0.18, baseY - 5],
              [240 + spreadHalf * 0.55, baseY - 4],
            ].map(([px, py], index) => (
              <circle
                key={index}
                cx={px}
                cy={py}
                r="2.8"
                fill={fluidTones[0]}
                stroke={brand.yellow}
                strokeWidth="1.2"
              />
            ))}
          </g>
        )}
        <ProcessArrow
          visible={contactActive}
          d="M276 168 C294 214 316 266 340 318 L328 308 M340 318 L345 303"
        />
      </g>

      <DiagramAnnotations labels={LABELS} visibleLabels={visibleLabels} />
    </svg>
  );
};
