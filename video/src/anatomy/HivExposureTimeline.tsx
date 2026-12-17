import React from 'react';
import type {OrganProps} from './ArterySection';
import {DiagramAnnotations, resolveCuesForLabels, type DiagramLabels} from './annotations';
import {brand} from './palette';
import {fourTones, mixHex, smoothstep} from './shade';

/**
 * Qualitative 2D non-linear timeline diagram after possible HIV exposure:
 * - Origin (0): "Lúc tiếp xúc"
 * - On-axis teal band (0 -> 72h, 35% of axis width): "Trong 72 giờ: có thể bắt đầu PEP"
 * - Non-linear scale break (//) + clear gap -> on-axis yellow dashed band (2 -> 4 weeks):
 *   "2–4 tuần: có thể có biểu hiện giống cúm"
 * - Axis tick labels under axis: "0", "72 giờ", "2 tuần", "4 tuần" (no other numbers)
 * - Conditional lower qualitative lane (rendered only when viral_rise / feeling_flat / no_symptom > 0):
 *   gentle rising curve "Vi rút có thể đang nhân lên" vs flat line "Cảm giác của bạn" (no dot markers)
 * - Dimmed 2–4 week band state: "Có người không có biểu hiện" placed below the dimmed yellow band
 * No alarm red, no gradients/filters, reveal-then-still (smoothstep, no drift/loop).
 */

export const CONTENT_BOX = {left: 28, top: 28, width: 504, height: 504};
export const STAGE_FRAME = {left: 28, top: 28, width: 504, height: 504};
export const INNER_FRAME = {left: 34, top: 34, width: 492, height: 492};

/**
 * Reveal each cue within the first 40% of its cue window (<= 18 frames = 0.60 s on a
 * 45-frame cue at 30 fps), then hold completely still (FX2 reveal-then-still).
 */
export const REVEAL_WINDOW_RATIO = 0.4;

export const AXIS_X0 = 64;
export const AXIS_X1 = 504;
export const AXIS_Y = 184;
export const PEP_X1 = 218; // (218 - 64) / (504 - 64) = 154 / 440 = 35.0%
export const SYMPTOM_X0 = 312; // 94px clear gap after PEP band
export const SYMPTOM_X1 = 456;
export const BAND_HEIGHT = 44;
export const BAND_TOP = AXIS_Y - BAND_HEIGHT / 2; // 162 -> sits directly on the axis (162..206)

export const CUE_ACTIONS = [
  'axis',
  'pep_window',
  'symptom_band',
  'viral_rise',
  'feeling_flat',
  'symptom_focus',
  'no_symptom',
] as const;

export const FOCUS_REGIONS = {
  overview: {left: 0, top: 0, width: 560, height: 560},
  axis: {left: 28, top: 140, width: 504, height: 100},
  pep_window: {left: 44, top: 140, width: 196, height: 100},
  symptom_band: {left: 288, top: 140, width: 196, height: 100},
  viral_rise: {left: 44, top: 292, width: 472, height: 164},
  feeling_flat: {left: 44, top: 400, width: 472, height: 60},
};

export const LABELS: DiagramLabels = {
  exposure_zero: {
    text: 'Lúc tiếp xúc',
    region: 'axis',
    x: 44,
    y: 240,
    width: 134,
    height: 34,
    anchor: [64, 194],
    target: 'exposure_zero',
    requires: 'axis',
    targetBox: {left: 52, top: 172, width: 24, height: 24},
  },
  pep_window: {
    text: 'Trong 72 giờ: có thể bắt đầu PEP',
    region: 'pep_window',
    x: 44,
    y: 44,
    width: 286,
    height: 34,
    anchor: [141, 162],
    target: 'pep_window',
    requires: 'pep_window',
    targetBox: {left: 64, top: 162, width: 154, height: 44},
  },
  symptom_band: {
    text: '2–4 tuần: có thể có biểu hiện giống cúm',
    region: 'symptom_band',
    x: 182,
    y: 88,
    width: 334,
    height: 34,
    anchor: [384, 162],
    target: 'symptom_band',
    requires: 'symptom_band',
    targetBox: {left: 312, top: 162, width: 144, height: 44},
  },
  viral_rise: {
    text: 'Vi rút có thể đang nhân lên',
    region: 'viral_rise',
    x: 148,
    y: 304,
    width: 246,
    height: 34,
    anchor: [357, 381],
    target: 'viral_rise',
    requires: 'viral_rise',
    targetBox: {left: 70, top: 344, width: 424, height: 90},
  },
  feeling_flat: {
    text: 'Cảm giác của bạn',
    region: 'feeling_flat',
    x: 196,
    y: 474,
    width: 168,
    height: 34,
    anchor: [280, 434],
    target: 'feeling_flat',
    requires: 'feeling_flat',
    targetBox: {left: 70, top: 426, width: 424, height: 16},
  },
  no_symptom: {
    text: 'Có người không có biểu hiện',
    region: 'symptom_band',
    x: 264,
    y: 240,
    width: 252,
    height: 34,
    anchor: [384, 206],
    target: 'no_symptom',
    requires: 'no_symptom',
    targetBox: {left: 312, top: 162, width: 144, height: 44},
  },
};

const clamp01 = (v: number): number => Math.max(0, Math.min(1, v));

export const revealEase = (raw: number): number =>
  smoothstep(clamp01(raw / REVEAL_WINDOW_RATIO));

// Derived flat palettes strictly from brand tokens (zero alarm red, zero gradients).
const bgTones = [
  mixHex(brand.navy, brand.teal, 0.16),
  mixHex(brand.navy, brand.night, 0.34),
  mixHex(brand.navy, brand.night, 0.64),
  brand.night,
] as const;

const panelSurface = mixHex(brand.navy, brand.night, 0.48);
const panelBorder = mixHex(brand.navy, brand.off_white, 0.18);
const baselineGuide = mixHex(brand.navy, brand.off_white, 0.2);

const tealTones = fourTones(brand.teal);
const tealBandFill = mixHex(brand.teal, brand.navy, 0.48);
const tealBandSoft = mixHex(brand.teal, brand.off_white, 0.38);

const yellowTones = fourTones(brand.yellow);
const yellowBandFill = mixHex(brand.yellow, brand.navy, 0.6);

const viralUnderFill = mixHex(brand.yellow, brand.night, 0.78);
const feelingStroke = mixHex(brand.teal, brand.off_white, 0.48);
const tickTextTone = mixHex(brand.off_white, brand.teal, 0.14);
const mutedRing = mixHex(brand.off_white, brand.navy, 0.35);

// Gentle qualitative rise starting at the same quiet baseline (70, 434) without S-curve plateau.
const VIRAL_RISE_PATH = 'M70 434 C190 426 320 392 494 344';
const VIRAL_UNDER_PATH = `${VIRAL_RISE_PATH} L494 434 L70 434 Z`;
const VIRAL_PATH_LEN = 436;

// Completely flat qualitative feeling line along the baseline.
const FEELING_FLAT_PATH = 'M70 434 L494 434';
const FEELING_PATH_LEN = 424;

const AXIS_LEFT_LEN = 192; // 64 -> 256
const AXIS_RIGHT_LEN = 228; // 272 -> 500

const fmtNum = (n: number): number => Number(n.toFixed(3));

export const HivExposureTimeline: React.FC<OrganProps> = ({
  state,
  severity,
  visibleLabels,
  cueProgress,
}) => {
  const level = state === 'diseased' ? clamp01(severity) : 0;

  // Khi thiếu cue: trạng thái cuối giữ đủ trục, hai dải, hai đường (không trống, không mờ dải 2–4 tuần).
  const baseCues: Record<string, number> = cueProgress
    ? {
        axis: clamp01(cueProgress.axis ?? 0),
        pep_window: clamp01(cueProgress.pep_window ?? 0),
        symptom_band: clamp01(cueProgress.symptom_band ?? 0),
        viral_rise: clamp01(cueProgress.viral_rise ?? 0),
        feeling_flat: clamp01(cueProgress.feeling_flat ?? 0),
        symptom_focus: clamp01(cueProgress.symptom_focus ?? 0),
        no_symptom: clamp01(cueProgress.no_symptom ?? 0),
      }
    : {
        axis: 1,
        pep_window: 1,
        symptom_band: 1,
        viral_rise: 1,
        feeling_flat: 1,
        symptom_focus: 0,
        no_symptom: 0,
      };

  const cues = resolveCuesForLabels(CUE_ACTIONS, baseCues, LABELS, visibleLabels);

  const axisEase = revealEase(cues.axis);
  const pepEase = revealEase(cues.pep_window);
  const symptomBandEase = revealEase(cues.symptom_band);
  const viralCueEase = revealEase(cues.viral_rise);
  const feelingEase = revealEase(cues.feeling_flat);
  const focusEase = revealEase(cues.symptom_focus);
  const noSymptomEase = revealEase(cues.no_symptom);

  // symptom_focus highlights the 2–4 week band; no_symptom dims it while keeping the viral curve intact.
  const showSymptomBand =
    cues.symptom_band > 0 || cues.symptom_focus > 0 || cues.no_symptom > 0;
  const bandRevealEase =
    cues.symptom_band > 0
      ? symptomBandEase
      : cues.symptom_focus > 0
        ? focusEase
        : noSymptomEase;
  const symptomBandOpacity = bandRevealEase * (1 - 0.74 * noSymptomEase);

  const showViralCurve = cues.viral_rise > 0 || cues.no_symptom > 0;
  const viralOpacity = cues.viral_rise > 0 ? viralCueEase : noSymptomEase;

  // Làn dưới chỉ hiện khi viral_rise hoặc feeling_flat (hoặc no_symptom giữ đường vi rút) > 0.
  const showLowerLane = showViralCurve || cues.feeling_flat > 0;
  const lowerLaneEase = revealEase(Math.max(cues.viral_rise, cues.feeling_flat, cues.no_symptom));

  const effectiveVisibleLabels = [
    ...new Set([
      ...(visibleLabels ?? []),
      ...(cues.symptom_focus > 0 ? ['symptom_band'] : []),
      ...(cues.no_symptom > 0 ? ['no_symptom'] : []),
    ]),
  ].slice(0, 6);

  return (
    <svg
      viewBox="0 0 560 560"
      width="100%"
      height="100%"
      role="img"
      aria-label="Sơ đồ trục thời gian sau tiếp xúc HIV: khung 72 giờ bắt đầu PEP và giai đoạn 2–4 tuần"
      data-state={state}
      data-severity={level}
    >
      {/* 1. Stage frame (clean flat dark canvas; lower signal lane appears only when curves activate) */}
      <g data-layer="stage-frame">
        <rect x="30" y="30" width="502" height="502" rx="30" fill={brand.night} opacity="0.24" />
        <rect
          x={STAGE_FRAME.left}
          y={STAGE_FRAME.top}
          width={STAGE_FRAME.width}
          height={STAGE_FRAME.height}
          rx="28"
          fill={bgTones[3]}
        />
        <rect
          x={INNER_FRAME.left}
          y={INNER_FRAME.top}
          width={INNER_FRAME.width}
          height={INNER_FRAME.height}
          rx="24"
          fill={bgTones[2]}
        />
        {showLowerLane && (
          <g data-lane="signal-tracks" opacity={fmtNum(lowerLaneEase)}>
            <rect
              x="44"
              y="292"
              width="472"
              height="164"
              rx="14"
              fill={panelSurface}
              stroke={panelBorder}
              strokeWidth="1.2"
            />
            <path
              d="M58 434 H502"
              fill="none"
              stroke={baselineGuide}
              strokeWidth="1.2"
              strokeDasharray="4 6"
            />
          </g>
        )}
      </g>

      {/* 2. Horizontal non-linear timeline axis & origin 0 ("Lúc tiếp xúc") */}
      <g data-layer="timeline-axis">
        {cues.axis > 0 && (
          <g data-cue="axis" opacity={fmtNum(axisEase)}>
            {/* Left axis segment (0 -> 72h up to non-linear break) */}
            <path
              d={`M${AXIS_X0} ${AXIS_Y} H256`}
              fill="none"
              stroke={brand.off_white}
              strokeWidth="3.2"
              strokeLinecap="round"
              strokeDasharray={AXIS_LEFT_LEN}
              strokeDashoffset={fmtNum(AXIS_LEFT_LEN * (1 - axisEase))}
            />
            {/* Non-linear scale break marker (//) separating 72h scale from weeks scale */}
            <g data-scale-break="nonlinear" opacity={fmtNum(axisEase)}>
              <path
                d="M258 194 L266 174 M266 194 L274 174"
                fill="none"
                stroke={tealTones[0]}
                strokeWidth="2.4"
                strokeLinecap="round"
              />
            </g>
            {/* Right axis segment (after break through 2–4 weeks toward rightward arrow) */}
            <path
              d={`M272 ${AXIS_Y} H500`}
              fill="none"
              stroke={brand.off_white}
              strokeWidth="3.2"
              strokeLinecap="round"
              strokeDasharray={AXIS_RIGHT_LEN}
              strokeDashoffset={fmtNum(AXIS_RIGHT_LEN * (1 - axisEase))}
            />
            {/* Rightward time direction arrowhead */}
            <path
              d={`M491 ${AXIS_Y - 7} L${AXIS_X1} ${AXIS_Y} L491 ${AXIS_Y + 7}`}
              fill="none"
              stroke={brand.off_white}
              strokeWidth="3"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            {/* Origin marker (mốc 0 "Lúc tiếp xúc") */}
            <g data-label-target="exposure_zero">
              <circle
                cx={AXIS_X0}
                cy={AXIS_Y}
                r="10"
                fill={bgTones[3]}
                stroke={tealTones[0]}
                strokeWidth="1.8"
              />
              <circle cx={AXIS_X0} cy={AXIS_Y} r="6.5" fill={brand.off_white} />
              <circle cx={AXIS_X0} cy={AXIS_Y} r="3.2" fill={brand.teal} />
            </g>
            {/* Axis tick label "0" positioned beside origin drop-line so leader never crosses it */}
            <text
              data-axis-tick="0"
              x="56"
              y="224"
              textAnchor="end"
              fontFamily="Be Vietnam Pro, sans-serif"
              fontSize="12"
              fontWeight="700"
              fill={tickTextTone}
            >
              0
            </text>
          </g>
        )}
      </g>

      {/* 3. Early 0 -> 72h PEP band sitting directly ON the axis (~35% of axis width, flat teal) */}
      <g data-layer="pep-window-band">
        {cues.pep_window > 0 && (
          <g
            data-cue="pep_window"
            data-band="pep_window"
            data-label-target="pep_window"
            opacity={fmtNum(pepEase)}
          >
            {/* Flat teal band spanning exact 0 -> 72h segment [AXIS_X0..PEP_X1] on the axis */}
            <rect
              data-band-rect="pep_window"
              x={AXIS_X0}
              y={BAND_TOP}
              width={PEP_X1 - AXIS_X0}
              height={BAND_HEIGHT}
              rx="8"
              fill={tealBandFill}
              stroke={brand.teal}
              strokeWidth="2.6"
            />
            <rect
              x={AXIS_X0 + 3}
              y={BAND_TOP + 3}
              width={PEP_X1 - AXIS_X0 - 6}
              height="6"
              rx="3"
              fill={brand.teal}
              opacity="0.72"
            />
            {cues.axis > 0 && (
              <path
                d={`M${AXIS_X0} ${BAND_TOP + 4} V${BAND_TOP + BAND_HEIGHT - 4}`}
                fill="none"
                stroke={brand.off_white}
                strokeWidth="2.4"
                strokeLinecap="round"
              />
            )}
            {/* Minimal non-numeric capsule icon indicating PEP medicine window */}
            <g transform={`translate(${(AXIS_X0 + PEP_X1) / 2} ${AXIS_Y}) rotate(-22)`}>
              <rect
                x="-12"
                y="-5"
                width="24"
                height="10"
                rx="5"
                fill={brand.off_white}
                stroke={bgTones[3]}
                strokeWidth="1.2"
              />
              <path
                d="M0 -5 H7 A5 5 0 0 1 7 5 H0 Z"
                fill={tealBandSoft}
              />
              <path d="M0 -4.5 V4.5" fill="none" stroke={bgTones[3]} strokeWidth="1.1" />
            </g>
            {/* End tick & label "72 giờ" directly under end of 0 -> 72h segment */}
            <path
              d={`M${PEP_X1} ${BAND_TOP + BAND_HEIGHT} V${BAND_TOP + BAND_HEIGHT + 7}`}
              fill="none"
              stroke={brand.teal}
              strokeWidth="2"
              strokeLinecap="round"
            />
            <text
              data-axis-tick="72h"
              x={PEP_X1}
              y="224"
              textAnchor="middle"
              fontFamily="Be Vietnam Pro, sans-serif"
              fontSize="12"
              fontWeight="700"
              fill={tealTones[0]}
            >
              72 giờ
            </text>
          </g>
        )}
      </g>

      {/* 4. Later 2 -> 4 week possible flu-like symptom band sitting directly ON the axis (flat yellow, dashed) */}
      <g data-layer="symptom-window-band">
        {showSymptomBand && (
          <g
            data-cue={cues.symptom_band > 0 ? 'symptom_band' : undefined}
            data-band="symptom"
            data-label-target="symptom_band"
            opacity={fmtNum(symptomBandOpacity)}
          >
            {/* Flat yellow dashed-border band spanning exact 2 -> 4 week segment [SYMPTOM_X0..SYMPTOM_X1] */}
            <rect
              data-band-rect="symptom"
              x={SYMPTOM_X0}
              y={BAND_TOP}
              width={SYMPTOM_X1 - SYMPTOM_X0}
              height={BAND_HEIGHT}
              rx="8"
              fill={yellowBandFill}
              stroke={brand.yellow}
              strokeWidth="2.6"
              strokeDasharray="8 5"
            />
            {/* Boundary ticks & axis labels "2 tuần" and "4 tuần" */}
            <path
              d={`M${SYMPTOM_X0} ${BAND_TOP + BAND_HEIGHT} V${BAND_TOP + BAND_HEIGHT + 7} M${SYMPTOM_X1} ${BAND_TOP + BAND_HEIGHT} V${BAND_TOP + BAND_HEIGHT + 7}`}
              fill="none"
              stroke={brand.yellow}
              strokeWidth="1.8"
              strokeDasharray="3 2"
            />
            <text
              data-axis-tick="2w"
              x={SYMPTOM_X0}
              y="224"
              textAnchor="middle"
              fontFamily="Be Vietnam Pro, sans-serif"
              fontSize="12"
              fontWeight="700"
              fill={yellowTones[0]}
            >
              2 tuần
            </text>
            <text
              data-axis-tick="4w"
              x={SYMPTOM_X1}
              y="224"
              textAnchor="middle"
              fontFamily="Be Vietnam Pro, sans-serif"
              fontSize="12"
              fontWeight="700"
              fill={yellowTones[0]}
            >
              4 tuần
            </text>
          </g>
        )}

        {/* Focus emphasis frame around 2–4 week band (S47: symptom_focus) */}
        {cues.symptom_focus > 0 && (
          <g
            data-cue="symptom_focus"
            data-symptom-focus="true"
            opacity={fmtNum(focusEase * (1 - 0.55 * noSymptomEase))}
          >
            <rect
              x={SYMPTOM_X0 - 7}
              y={BAND_TOP - 7}
              width={SYMPTOM_X1 - SYMPTOM_X0 + 14}
              height={BAND_HEIGHT + 14}
              rx="12"
              fill="none"
              stroke={yellowTones[0]}
              strokeWidth="2.4"
              strokeDasharray="10 5"
            />
            <path
              d={`M${SYMPTOM_X0 - 7} ${BAND_TOP + 8} V${BAND_TOP - 7} H${SYMPTOM_X0 + 8} M${SYMPTOM_X1 - 8} ${BAND_TOP - 7} H${SYMPTOM_X1 + 7} V${BAND_TOP + 8} M${SYMPTOM_X0 - 7} ${BAND_TOP + BAND_HEIGHT - 8} V${BAND_TOP + BAND_HEIGHT + 7} H${SYMPTOM_X0 + 8} M${SYMPTOM_X1 - 8} ${BAND_TOP + BAND_HEIGHT + 7} H${SYMPTOM_X1 + 7} V${BAND_TOP + BAND_HEIGHT - 8}`}
              fill="none"
              stroke={brand.yellow}
              strokeWidth="3"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </g>
        )}

        {/* Subtle muted outline on dimmed 2–4 week band for S48 (no dashed circle) */}
        {cues.no_symptom > 0 && (
          <g
            data-cue="no_symptom"
            data-no-symptom="true"
            data-label-target="no_symptom"
            opacity={fmtNum(noSymptomEase)}
          >
            <rect
              x={SYMPTOM_X0}
              y={BAND_TOP}
              width={SYMPTOM_X1 - SYMPTOM_X0}
              height={BAND_HEIGHT}
              rx="8"
              fill="none"
              stroke={mutedRing}
              strokeWidth="1.8"
              strokeDasharray="4 6"
            />
          </g>
        )}
      </g>

      {/* 5. Gentle qualitative rising viral curve below the axis (no dot markers; kept full on no_symptom) */}
      <g data-layer="viral-rise-curve">
        {showViralCurve && (
          <g
            data-cue={cues.viral_rise > 0 ? 'viral_rise' : undefined}
            data-curve="viral_rise"
            data-label-target="viral_rise"
            opacity={fmtNum(viralOpacity)}
          >
            <path d={VIRAL_UNDER_PATH} fill={viralUnderFill} opacity={fmtNum(0.24 * viralOpacity)} />
            <path
              d={VIRAL_RISE_PATH}
              fill="none"
              stroke={brand.yellow}
              strokeWidth="3"
              strokeLinecap="round"
              strokeDasharray={VIRAL_PATH_LEN}
              strokeDashoffset={fmtNum(VIRAL_PATH_LEN * (1 - viralOpacity))}
            />
          </g>
        )}
      </g>

      {/* 6. Flat qualitative "Cảm giác của bạn" line below the axis (no dot markers) */}
      <g data-layer="feeling-flat-curve">
        {cues.feeling_flat > 0 && (
          <g
            data-cue="feeling_flat"
            data-curve="feeling_flat"
            data-label-target="feeling_flat"
            opacity={fmtNum(feelingEase)}
          >
            <path
              d={FEELING_FLAT_PATH}
              fill="none"
              stroke={feelingStroke}
              strokeWidth="3"
              strokeLinecap="round"
              strokeDasharray={FEELING_PATH_LEN}
              strokeDashoffset={fmtNum(FEELING_PATH_LEN * (1 - feelingEase))}
            />
          </g>
        )}
      </g>

      <DiagramAnnotations
        labels={LABELS}
        visibleLabels={effectiveVisibleLabels}
        fontSize={13}
      />
    </svg>
  );
};
