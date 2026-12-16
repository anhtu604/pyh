import React from 'react';
import {AbsoluteFill, useCurrentFrame} from 'remotion';
import {FONT_FAMILY} from '../../fonts';
import {shortsContentSafeBox, type Box} from '../../layout';
import {pyhColors, pyhStroke} from '../../style/pyhStyle';
import type {ResolvedR5Shot} from '../../types';
import {
  isPortraitLayout,
  R5_PALETTE,
  r5EaseOut,
  resolveR5Layout,
  type R5LayoutInput,
} from './ScaleChain';

export const MYTH_BADGE_LABEL = 'MẸO TRUYỀN MIỆNG';
export const MYTH_STAMP_LABEL = 'SAI';
export const MYTH_STAMP_COLOR = '#C8282D';

const MYTH_STAMP_ACTION_TOKENS = [
  'sai',
  'stamp',
  'dong_dau',
  'gach',
  'bac_bo',
  'cross',
  'reject',
] as const;

export type MythOpenerProps = {
  shot: ResolvedR5Shot;
  layout: R5LayoutInput;
  /** Optional explicit scene-local frame when the red SAI stamp slams onto the bubble. */
  stampFrame?: number;
  frame?: number;
};

export type MythOpenerGeometry = {
  portrait: boolean;
  quote: string;
  formattedQuote: string;
  badgeLabel: string;
  stampLabel: string;
  stampFrame: number;
  stamped: boolean;
  safeBox: Box;
  characterBox: Box;
  bubbleBox: Box;
  stampBox: Box;
  quoteFontSize: number;
  enterOpacity: number;
  stampOpacity: number;
  stampScale: number;
  slashProgress: number;
  impactFlash: number;
};

/** Trim outer quotation marks and normalize whitespace for bubble display and matching. */
export const normalizeMythQuoteText = (raw: string): string => {
  let cleaned = (raw ?? '').trim();
  if (
    cleaned.length >= 2 &&
    ((cleaned.startsWith('“') && cleaned.endsWith('”')) ||
      (cleaned.startsWith('"') && cleaned.endsWith('"')) ||
      (cleaned.startsWith('«') && cleaned.endsWith('»')))
  ) {
    cleaned = cleaned.slice(1, -1).trim();
  }
  return cleaned.replace(/\s+/g, ' ');
};

/** Extract the quoted folk myth from the first non-credit/non-scale_bar text window. */
export const resolveMythQuoteText = (shot: ResolvedR5Shot): string | null => {
  for (const win of shot.text_windows) {
    if (win.kind === 'credit' || win.kind === 'scale_bar') {
      continue;
    }
    const cleaned = normalizeMythQuoteText(win.text);
    if (cleaned.length > 0) {
      return cleaned;
    }
  }
  return null;
};

/**
 * Resolve scene-local SAI stamp onset frame.
 * Mirrors Python `domain/quality_standards.py:resolve_myth_stamp_frame` identically.
 */
export const resolveMythStampFrame = (shot: ResolvedR5Shot): number => {
  const shotStart = shot.start_frame;
  const shotEnd = shot.end_frame;
  const duration = Math.max(1, shotEnd - shotStart);
  const midActions = shot.actions.filter(
    (action) => action.start_frame > shotStart && action.start_frame < shotEnd,
  );
  if (midActions.length > 0) {
    const preferred = midActions.filter((action) => {
      const hay = `${action.actor} ${action.change} ${action.outcome}`.toLowerCase();
      return MYTH_STAMP_ACTION_TOKENS.some((token) => hay.includes(token));
    });
    const pool = preferred.length > 0 ? preferred : midActions;
    const chosen = pool.reduce((best, cur) => (cur.start_frame < best.start_frame ? cur : best));
    return chosen.start_frame;
  }
  const defaultOffset = Math.floor((duration * 62 + 50) / 100);
  const minOffset = duration >= 24 ? 18 : Math.max(1, Math.floor(duration / 3));
  const maxOffset = duration >= 36 ? duration - 24 : Math.max(minOffset, duration - 1);
  return shotStart + Math.max(minOffset, Math.min(maxOffset, defaultOffset));
};

const pickQuoteFontSize = (charCount: number, portrait: boolean): number => {
  if (portrait) {
    if (charCount <= 44) return 52;
    if (charCount <= 64) return 46;
    if (charCount <= 88) return 40;
    return 34;
  }
  if (charCount <= 44) return 64;
  if (charCount <= 64) return 56;
  if (charCount <= 88) return 48;
  return 42;
};

export const computeMythOpenerGeometry = (
  props: Pick<MythOpenerProps, 'shot' | 'layout' | 'stampFrame' | 'frame'>,
): MythOpenerGeometry => {
  const quote = resolveMythQuoteText(props.shot);
  if (!quote) {
    throw new Error(
      `MythOpener (${props.shot.id}) requires a non-empty text_window containing the quoted folk myth`,
    );
  }
  const layout = resolveR5Layout(props.layout);
  const portrait = isPortraitLayout(layout);
  const formattedQuote = `“${quote}”`;
  const stampFrame = props.stampFrame ?? resolveMythStampFrame(props.shot);
  const rawFrame = props.frame ?? props.shot.start_frame;
  const localFrame = Math.max(0, rawFrame - props.shot.start_frame);

  const enterOpacity = Number((0.85 + 0.15 * r5EaseOut(localFrame / 8)).toFixed(3));
  const stamped = rawFrame >= stampFrame;
  let stampOpacity = 0;
  let stampScale = 1.35;
  let slashProgress = 0;
  let impactFlash = 0;
  if (stamped) {
    const delta = Math.max(0, rawFrame - stampFrame);
    const t = Math.min(1, (delta + 1) / 7);
    const eased = r5EaseOut(t);
    stampOpacity = Number((0.92 + 0.08 * eased).toFixed(3));
    stampScale = Number((1.28 - 0.28 * eased).toFixed(3));
    slashProgress = Number((0.68 + 0.32 * eased).toFixed(3));
    impactFlash = delta <= 3 ? Number((0.14 * (1 - delta / 4)).toFixed(3)) : 0;
  }

  const safeBox: Box = portrait
    ? shortsContentSafeBox(layout)
    : {
        left: 84,
        top: 76,
        width: layout.frame.width - 168,
        height: layout.frame.height - 152,
      };

  let characterBox: Box;
  let bubbleBox: Box;
  if (portrait) {
    const bubbleTop = safeBox.top + 8;
    const bubbleHeight = Math.min(476, Math.round(safeBox.height * 0.48));
    bubbleBox = {
      left: safeBox.left,
      top: bubbleTop,
      width: safeBox.width,
      height: bubbleHeight,
    };
    const tailGap = 32;
    const charTop = bubbleBox.top + bubbleBox.height + tailGap;
    const charHeight = Math.max(240, safeBox.top + safeBox.height - charTop);
    const charWidth = Math.min(safeBox.width, Math.round(charHeight * 1.06));
    characterBox = {
      left: safeBox.left + Math.round((safeBox.width - charWidth) / 2),
      top: charTop,
      width: charWidth,
      height: charHeight,
    };
  } else {
    const charWidth = 560;
    const charHeight = 700;
    characterBox = {
      left: safeBox.left + 12,
      top: safeBox.top + Math.round((safeBox.height - charHeight) / 2),
      width: charWidth,
      height: charHeight,
    };
    const bubbleGap = 64;
    const bubbleLeft = characterBox.left + characterBox.width + bubbleGap;
    const bubbleWidth = safeBox.left + safeBox.width - bubbleLeft - 12;
    const bubbleHeight = 680;
    bubbleBox = {
      left: bubbleLeft,
      top: safeBox.top + Math.round((safeBox.height - bubbleHeight) / 2),
      width: bubbleWidth,
      height: bubbleHeight,
    };
  }

  const stampWidth = portrait ? 344 : 430;
  const stampHeight = portrait ? 168 : 206;
  const stampBox: Box = {
    left: bubbleBox.left + Math.round((bubbleBox.width - stampWidth) / 2),
    top: bubbleBox.top + Math.round((bubbleBox.height - stampHeight) / 2) + (portrait ? 26 : 30),
    width: stampWidth,
    height: stampHeight,
  };

  return {
    portrait,
    quote,
    formattedQuote,
    badgeLabel: MYTH_BADGE_LABEL,
    stampLabel: MYTH_STAMP_LABEL,
    stampFrame,
    stamped,
    safeBox,
    characterBox,
    bubbleBox,
    stampBox,
    quoteFontSize: pickQuoteFontSize(formattedQuote.length, portrait),
    enterOpacity,
    stampOpacity,
    stampScale,
    slashProgress,
    impactFlash,
  };
};

/**
 * Self-drawn 2D flat editorial character ("người mách mẹo") in PYH channel style.
 * Deliberately distinct from the PYH doctor mascot (no glasses, no teal bomber jacket,
 * no doctor attire) and stylized generically so it never resembles a real person.
 */
const TipSpeakerSvg: React.FC<{stamped: boolean; portrait: boolean}> = ({stamped, portrait}) => {
  const ink = pyhColors.ink;
  const strokeW = pyhStroke.width;
  const backdropFill = stamped ? '#F5E4E3' : '#EFE7D4';
  const backdropRing = stamped ? 'rgba(200, 40, 45, 0.26)' : 'rgba(18, 48, 74, 0.14)';
  const skinFill = '#F4C9A4';
  const skinShade = '#E4B188';
  const cheekFill = '#E99B84';
  const hairFill = '#22364A';
  const sweaterFill = pyhColors.alert; // Warm ochre-yellow casual knit, distinct from teal mascot jacket
  const sweaterShadow = '#DC9E28';
  const collarFill = pyhColors.background;
  const eyeShiftX = portrait ? 2 : 5;
  const eyeShiftY = portrait ? -4 : -1;

  return (
    <svg
      data-myth-character="true"
      data-character-reaction={stamped ? 'startled' : 'telling_tip'}
      viewBox="0 0 440 460"
      width="100%"
      height="100%"
      role="img"
      aria-label="Nhân vật minh họa người mách mẹo truyền miệng"
      style={{display: 'block', overflow: 'visible'}}
    >
      {/* Editorial rounded portrait medallion */}
      <circle
        cx="216"
        cy="244"
        r="186"
        fill={backdropFill}
        stroke={backdropRing}
        strokeWidth="6"
      />
      <circle
        cx="216"
        cy="244"
        r="164"
        fill="none"
        stroke={stamped ? 'rgba(200, 40, 45, 0.18)' : 'rgba(244, 185, 66, 0.35)'}
        strokeWidth="4"
        strokeDasharray="12 10"
      />

      {/* Hair back volume + neat casual top bun */}
      <circle
        cx="176"
        cy="80"
        r="34"
        fill={hairFill}
        stroke={ink}
        strokeWidth={strokeW}
      />
      {/* Hair tie */}
      <path
        d="M 156 105 Q 178 96 202 106"
        fill="none"
        stroke={pyhColors.alert}
        strokeWidth="10"
        strokeLinecap="round"
      />
      <path
        d="M 122 184 C 110 232, 118 278, 146 296 L 288 296 C 314 274, 318 226, 306 184 Z"
        fill={hairFill}
        stroke={ink}
        strokeWidth={strokeW}
        strokeLinejoin="round"
      />

      {/* Torso / casual mustard knit sweater (no medical coat or teal jacket) */}
      <path
        d="M 86 420 C 92 336, 138 296, 216 296 C 294 296, 340 336, 346 420 Z"
        fill={sweaterFill}
        stroke={ink}
        strokeWidth={strokeW}
        strokeLinejoin="round"
      />
      {/* Subtle shoulder/sleeve fold lines */}
      <path
        d="M 142 354 C 140 378, 138 398, 138 418"
        fill="none"
        stroke={sweaterShadow}
        strokeWidth="7"
        strokeLinecap="round"
      />
      <path
        d="M 290 354 C 292 378, 294 398, 294 418"
        fill="none"
        stroke={sweaterShadow}
        strokeWidth="7"
        strokeLinecap="round"
      />
      {/* Casual ribbed knit collar */}
      <path
        d="M 168 298 Q 216 346 264 298 L 252 288 Q 216 322 180 288 Z"
        fill={collarFill}
        stroke={ink}
        strokeWidth={strokeW}
        strokeLinejoin="round"
      />

      {/* Neck */}
      <path
        d="M 192 260 L 192 302 Q 216 318 240 302 L 240 260 Z"
        fill={skinShade}
        stroke={ink}
        strokeWidth={strokeW}
        strokeLinejoin="round"
      />

      {/* Ears */}
      <ellipse cx="132" cy="202" rx="16" ry="22" fill={skinFill} stroke={ink} strokeWidth={strokeW} />
      <path d="M 130 194 Q 124 202 132 210" fill="none" stroke={ink} strokeWidth="4" strokeLinecap="round" />
      <ellipse cx="300" cy="202" rx="16" ry="22" fill={skinFill} stroke={ink} strokeWidth={strokeW} />
      <path d="M 302 194 Q 308 202 300 210" fill="none" stroke={ink} strokeWidth="4" strokeLinecap="round" />

      {/* Head shape */}
      <rect
        x="136"
        y="112"
        width="160"
        height="168"
        rx="74"
        ry="76"
        fill={skinFill}
        stroke={ink}
        strokeWidth={strokeW}
      />

      {/* Front hair swoop */}
      <path
        d="M 132 188 C 128 122, 168 92, 218 92 C 268 92, 304 124, 302 188 C 288 156, 260 144, 224 148 C 194 152, 162 142, 132 188 Z"
        fill={hairFill}
        stroke={ink}
        strokeWidth={strokeW}
        strokeLinejoin="round"
      />
      {/* Hair accent clip */}
      <rect
        x="246"
        y="128"
        width="26"
        height="10"
        rx="5"
        transform="rotate(24 259 133)"
        fill={pyhColors.alert}
        stroke={ink}
        strokeWidth="4"
      />

      {/* Soft cheeks */}
      <ellipse cx="166" cy="222" rx="16" ry="9" fill={cheekFill} opacity="0.48" />
      <ellipse cx="266" cy="222" rx="16" ry="9" fill={cheekFill} opacity="0.48" />

      {/* Eyebrows — confident tip-giver before stamp, surprised after */}
      {stamped ? (
        <>
          <path d="M 164 166 Q 182 152 198 164" fill="none" stroke={ink} strokeWidth="6" strokeLinecap="round" />
          <path d="M 234 164 Q 250 152 268 166" fill="none" stroke={ink} strokeWidth="6" strokeLinecap="round" />
        </>
      ) : (
        <>
          <path d="M 166 174 Q 182 164 198 172" fill="none" stroke={ink} strokeWidth="6" strokeLinecap="round" />
          <path d="M 234 168 Q 252 156 270 166" fill="none" stroke={ink} strokeWidth="6" strokeLinecap="round" />
        </>
      )}

      {/* Eyes (no glasses!) */}
      {stamped ? (
        <>
          <circle cx="182" cy="194" r="12" fill="#FFFFFF" stroke={ink} strokeWidth="5" />
          <circle cx={182 + eyeShiftX * 0.5} cy={194 + eyeShiftY * 0.5} r="5.5" fill={ink} />
          <circle cx="250" cy="194" r="12" fill="#FFFFFF" stroke={ink} strokeWidth="5" />
          <circle cx={250 + eyeShiftX * 0.5} cy={194 + eyeShiftY * 0.5} r="5.5" fill={ink} />
        </>
      ) : (
        <>
          <ellipse cx="182" cy="196" rx="9" ry="11" fill={ink} />
          <circle cx={180 + eyeShiftX * 0.4} cy={192 + eyeShiftY * 0.4} r="3" fill="#FFFFFF" />
          <ellipse cx="250" cy="196" rx="9" ry="11" fill={ink} />
          <circle cx={248 + eyeShiftX * 0.4} cy={192 + eyeShiftY * 0.4} r="3" fill="#FFFFFF" />
        </>
      )}

      {/* Simple editorial nose */}
      <path
        d="M 216 196 Q 224 210 214 216"
        fill="none"
        stroke={ink}
        strokeWidth="5"
        strokeLinecap="round"
      />

      {/* Mouth — leaning-in confident tip smile before stamp, startled 'o' after */}
      {stamped ? (
        <ellipse cx="216" cy="242" rx="12" ry="14" fill="#9E3B3F" stroke={ink} strokeWidth="5" />
      ) : (
        <path
          d="M 192 234 Q 216 254 242 232 Q 238 256 216 256 Q 196 256 192 234 Z"
          fill="#9E3B3F"
          stroke={ink}
          strokeWidth="5"
          strokeLinejoin="round"
        />
      )}
      {!stamped ? (
        <path
          d="M 200 237 Q 216 244 234 236"
          fill="none"
          stroke="#FFFFFF"
          strokeWidth="4"
          strokeLinecap="round"
        />
      ) : null}

      {/* Expressive "mách nhỏ" cupped-hand gesture next to cheek (pulls down slightly on stamp) */}
      <g transform={stamped ? 'translate(10, 14) rotate(8 310 310)' : 'translate(0, 0)'}>
        {/* Seamless forearm sleeve rising from the sweater */}
        <path
          d="M 276 376 C 284 344, 294 316, 298 286 L 336 286 C 336 318, 326 350, 314 382"
          fill={sweaterFill}
          stroke={ink}
          strokeWidth={strokeW}
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        {/* Clean stylized cartoon cupped hand (mitten-silhouette, zero finger distortion) */}
        <path
          d="M 294 292 C 282 268, 280 236, 294 222 C 304 212, 318 216, 322 230 C 334 228, 344 242, 340 264 C 336 282, 324 296, 306 298 Z"
          fill={skinFill}
          stroke={ink}
          strokeWidth={strokeW}
          strokeLinejoin="round"
        />
        <path
          d="M 308 242 Q 304 260 310 276"
          fill="none"
          stroke={ink}
          strokeWidth="4.5"
          strokeLinecap="round"
        />
      </g>

      {/* Subtle whisper/tip sound arcs before stamp, or surprise lines after stamp */}
      {stamped ? (
        <g stroke={MYTH_STAMP_COLOR} strokeWidth="6" strokeLinecap="round">
          <line x1="94" y1="126" x2="112" y2="140" />
          <line x1="82" y1="156" x2="104" y2="160" />
          <line x1="336" y1="124" x2="318" y2="140" />
        </g>
      ) : (
        <g stroke={ink} strokeWidth="5" strokeLinecap="round" fill="none" opacity="0.65">
          <path d="M 346 218 Q 360 232 348 248" />
          <path d="M 364 206 Q 382 230 366 258" />
        </g>
      )}
    </svg>
  );
};

/**
 * PB series myth-rebuttal opening R5 shot.
 * Self-drawn "người mách mẹo" SVG speaker + speech bubble ("MẸO TRUYỀN MIỆNG" + quoted myth),
 * slammed with a bold red SAI cross-out stamp at `stampFrame` and held through the end of the scene.
 */
export const MythOpener: React.FC<MythOpenerProps> = ({
  shot,
  layout: layoutInput,
  stampFrame,
  frame,
}) => {
  const currentFrame = useCurrentFrame();
  const effectiveFrame = frame ?? currentFrame;
  const geom = computeMythOpenerGeometry({
    shot,
    layout: layoutInput,
    stampFrame,
    frame: effectiveFrame,
  });

  const bubbleBorderColor = geom.stamped ? MYTH_STAMP_COLOR : pyhColors.ink;
  const bubbleFillColor = geom.stamped ? '#FCEFEF' : R5_PALETTE.surface;
  const slashDashLen = 1400;
  const slashDashOffset = Math.round(slashDashLen * (1 - geom.slashProgress));

  return (
    <AbsoluteFill
      data-r5-component="MythOpener"
      data-shot-id={shot.id}
      data-layout={geom.portrait ? '9:16' : '16:9'}
      data-myth-stamped={geom.stamped ? 'true' : 'false'}
      data-stamp-frame={String(geom.stampFrame)}
      style={{
        backgroundColor: R5_PALETTE.bg,
        backgroundImage:
          'radial-gradient(circle at 50% 42%, #FFFFFF 0%, #F7F4EC 62%, #EFECE2 100%)',
        fontFamily: FONT_FAMILY,
        overflow: 'hidden',
      }}
    >
      {/* Subtle corner pattern accent for editorial polish */}
      <div
        aria-hidden="true"
        style={{
          position: 'absolute',
          left: geom.safeBox.left,
          top: geom.safeBox.top,
          width: geom.safeBox.width,
          height: geom.safeBox.height,
          pointerEvents: 'none',
        }}
      />

      {/* Speech bubble with pointer tail */}
      <div
        data-myth-bubble="true"
        style={{
          position: 'absolute',
          zIndex: 2,
          isolation: 'isolate',
          left: geom.bubbleBox.left,
          top: geom.bubbleBox.top,
          width: geom.bubbleBox.width,
          height: geom.bubbleBox.height,
          borderRadius: 34,
          backgroundColor: bubbleFillColor,
          border: `${pyhStroke.width}px solid ${bubbleBorderColor}`,
          boxShadow: geom.stamped
            ? '0 14px 30px rgba(200, 40, 45, 0.14)'
            : '0 14px 0 rgba(18, 48, 74, 0.11)',
          boxSizing: 'border-box',
          padding: geom.portrait ? '34px 38px 36px' : '46px 56px 48px',
          display: 'flex',
          flexDirection: 'column',
          justifyContent: 'space-between',
          opacity: geom.enterOpacity,
        }}
      >
        {/* Speech bubble tail SVG connecting bubble to speaker */}
        {geom.portrait ? (
          <svg
            aria-hidden="true"
            viewBox="0 0 84 44"
            width={84}
            height={44}
            style={{
              position: 'absolute',
              left: '50%',
              bottom: -38,
              transform: 'translateX(-50%)',
              overflow: 'visible',
            }}
          >
            <path
              d="M 14 0 L 42 36 L 70 0"
              fill={bubbleFillColor}
              stroke={bubbleBorderColor}
              strokeWidth={pyhStroke.width}
              strokeLinejoin="round"
              strokeLinecap="round"
            />
            <rect
              x="10"
              y="-6"
              width="64"
              height="10"
              fill={bubbleFillColor}
            />
          </svg>
        ) : (
          <svg
            aria-hidden="true"
            viewBox="0 0 54 88"
            width={54}
            height={88}
            style={{
              position: 'absolute',
              left: -48,
              top: '50%',
              transform: 'translateY(-50%)',
              overflow: 'visible',
            }}
          >
            <path
              d="M 52 14 L 8 44 L 52 74"
              fill={bubbleFillColor}
              stroke={bubbleBorderColor}
              strokeWidth={pyhStroke.width}
              strokeLinejoin="round"
              strokeLinecap="round"
            />
            <rect
              x="46"
              y="10"
              width="12"
              height="68"
              fill={bubbleFillColor}
            />
          </svg>
        )}

        {/* Small myth label pill (stays crisp above the cross-out lines) */}
        <div
          style={{
            position: 'relative',
            zIndex: 2,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'flex-start',
          }}
        >
          <div
            data-myth-badge="true"
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 10,
              padding: geom.portrait ? '8px 20px' : '10px 24px',
              borderRadius: 999,
              backgroundColor: pyhColors.alert,
              border: `3.5px solid ${pyhColors.ink}`,
              color: pyhColors.ink,
              fontSize: geom.portrait ? 24 : 26,
              fontWeight: 800,
              letterSpacing: '0.06em',
              lineHeight: 1.1,
              whiteSpace: 'nowrap',
            }}
          >
            <span
              aria-hidden="true"
              style={{
                width: 11,
                height: 11,
                borderRadius: 999,
                backgroundColor: pyhColors.ink,
                flexShrink: 0,
              }}
            />
            <span>{geom.badgeLabel}</span>
          </div>
        </div>

        {/* Quoted myth text */}
        <div
          data-myth-quote="true"
          style={{
            flex: 1,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: geom.portrait ? '16px 8px 10px' : '22px 12px 16px',
          }}
        >
          <p
            style={{
              margin: 0,
              color: pyhColors.ink,
              fontSize: geom.quoteFontSize,
              fontWeight: 800,
              lineHeight: 1.24,
              textAlign: 'center',
              opacity: geom.stamped ? 0.44 : 1,
              wordBreak: 'break-word',
              overflowWrap: 'break-word',
            }}
          >
            {geom.formattedQuote}
          </p>
        </div>

        {/* Red cross-out overlay clipped inside the speech bubble (below pill header) */}
        {geom.stamped ? (
          <div
            data-myth-crossout="true"
            style={{
              position: 'absolute',
              inset: 0,
              zIndex: 1,
              borderRadius: 28,
              backgroundColor:
                geom.impactFlash > 0
                  ? `rgba(200, 40, 45, ${geom.impactFlash.toFixed(3)})`
                  : 'transparent',
              pointerEvents: 'none',
              overflow: 'hidden',
            }}
          >
            <svg
              aria-hidden="true"
              viewBox="0 0 1000 600"
              preserveAspectRatio="none"
              width="100%"
              height="100%"
              style={{display: 'block'}}
            >
              <line
                x1="64"
                y1="146"
                x2="936"
                y2="544"
                stroke={MYTH_STAMP_COLOR}
                strokeWidth="18"
                strokeLinecap="round"
                strokeDasharray={slashDashLen}
                strokeDashoffset={slashDashOffset}
                opacity="0.80"
              />
              <line
                x1="936"
                y1="146"
                x2="64"
                y2="544"
                stroke={MYTH_STAMP_COLOR}
                strokeWidth="18"
                strokeLinecap="round"
                strokeDasharray={slashDashLen}
                strokeDashoffset={slashDashOffset}
                opacity="0.80"
              />
            </svg>
          </div>
        ) : null}
      </div>

      {/* Self-drawn "người mách mẹo" SVG character */}
      <div
        data-myth-character-stage="true"
        style={{
          position: 'absolute',
          zIndex: 2,
          left: geom.characterBox.left,
          top: geom.characterBox.top,
          width: geom.characterBox.width,
          height: geom.characterBox.height,
          opacity: geom.enterOpacity,
        }}
      >
        <TipSpeakerSvg stamped={geom.stamped} portrait={geom.portrait} />
      </div>

      {/* Bold red rubber-stamp SAI badge */}
      {geom.stamped ? (
        <div
          data-myth-stamp="true"
          style={{
            position: 'absolute',
            zIndex: 10,
            left: geom.stampBox.left,
            top: geom.stampBox.top,
            width: geom.stampBox.width,
            height: geom.stampBox.height,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            borderRadius: 22,
            backgroundColor: 'rgba(255, 246, 246, 0.92)',
            border: `9px solid ${MYTH_STAMP_COLOR}`,
            boxShadow: '0 14px 34px rgba(200, 40, 45, 0.28)',
            boxSizing: 'border-box',
            opacity: geom.stampOpacity,
            transform: `rotate(-10deg) scale(${geom.stampScale.toFixed(3)})`,
            transformOrigin: '50% 50%',
            pointerEvents: 'none',
          }}
        >
          <div
            style={{
              position: 'absolute',
              inset: 8,
              borderRadius: 12,
              border: `3px dashed rgba(200, 40, 45, 0.65)`,
              pointerEvents: 'none',
            }}
          />
          <span
            style={{
              color: MYTH_STAMP_COLOR,
              fontSize: geom.portrait ? 102 : 122,
              fontWeight: 900,
              letterSpacing: '0.12em',
              lineHeight: 1,
              paddingLeft: '0.12em',
            }}
          >
            {geom.stampLabel}
          </span>
        </div>
      ) : null}
    </AbsoluteFill>
  );
};
