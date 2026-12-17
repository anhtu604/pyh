import React from 'react';
import {AbsoluteFill, useCurrentFrame} from 'remotion';
import {FONT_FAMILY} from '../../fonts';
import type {Box} from '../../layout';
import type {ResolvedR5Shot} from '../../types';
import {
  D1_MAX_TEXT_SECONDS,
  isPortraitLayout,
  R5_FPS,
  R5_PALETTE,
  r5EaseOut,
  r5PortraitContentBottom,
  resolveR5Layout,
  type R5LayoutInput,
  type R5RevisionAsset,
} from './ScaleChain';

export const CREDIT_MAX_PAGE_SECONDS = D1_MAX_TEXT_SECONDS;
export const CREDIT_MAX_PAGE_FRAMES = CREDIT_MAX_PAGE_SECONDS * R5_FPS;

/** Minimum on-screen reading duration policy for CreditCard shots (FX.20).
 * Mirrored in Python `src/healthvideo/render/quality.py` (mandatory attribution:
 * bounded by CREDIT_MAX_READ_SECONDS / D1_MAX_TEXT_SECONDS, excluded from D1
 * text-only screen fraction so readable credit holds never trip the 15% cap). */
export const CREDIT_MIN_READ_SECONDS = 3.5;
export const CREDIT_MAX_READ_SECONDS = CREDIT_MAX_PAGE_SECONDS;
export const CREDIT_BASE_SETTLE_SECONDS = 1.0;
export const CREDIT_WORDS_PER_SECOND = 5.0;
export const CREDIT_FALLBACK_WORDS_PER_ASSET = 6;
export const CREDIT_MIN_ADJACENT_SHOT_FRAMES = R5_FPS; // 1.0s minimum preserved on borrowed adjacent shots

export const countCreditCardWords = (
  shot: Pick<ResolvedR5Shot, 'text_windows' | 'asset_paths'>,
): number => {
  const creditText = shot.text_windows
    .filter((w) => w.kind === 'credit')
    .map((w) => w.text.trim())
    .filter(Boolean)
    .join(' ');
  if (creditText) {
    return creditText.split(/\s+/).filter(Boolean).length;
  }
  const uniqueAssets = new Set(shot.asset_paths).size;
  return Math.min(uniqueAssets, 3) * CREDIT_FALLBACK_WORDS_PER_ASSET;
};

export const computeCreditMinDurationFrames = (
  shot: Pick<ResolvedR5Shot, 'text_windows' | 'asset_paths'>,
  fps = R5_FPS,
): number => {
  const words = countCreditCardWords(shot);
  const seconds = Math.max(
    CREDIT_MIN_READ_SECONDS,
    Math.min(CREDIT_MAX_READ_SECONDS, CREDIT_BASE_SETTLE_SECONDS + words / CREDIT_WORDS_PER_SECOND),
  );
  return Math.ceil(seconds * fps);
};

/** Extracts unique, non-empty `kind: 'credit'` text window strings declared on the given shots. */
export const extractCreditWindowTexts = (
  shots: readonly Pick<ResolvedR5Shot, 'text_windows'>[],
): string[] => {
  const seen = new Set<string>();
  const texts: string[] = [];
  for (const shot of shots) {
    for (const win of shot.text_windows) {
      if (win.kind !== 'credit') continue;
      const cleaned = win.text.replace(/\s+/g, ' ').trim();
      if (cleaned && !seen.has(cleaned)) {
        seen.add(cleaned);
        texts.push(cleaned);
      }
    }
  }
  return texts;
};

/**
 * Builds the concise attribution line for a CreditCard shot (or brand_outro card):
 * prefers explicit storyboard `kind: 'credit'` text windows, falling back to unique
 * author/repository/license entries from the resolved asset provenance list.
 */
export const buildCreditSummaryLine = (
  shot: Pick<ResolvedR5Shot, 'text_windows'>,
  assets: readonly R5RevisionAsset[],
): string | null => {
  const declared = extractCreditWindowTexts([shot]);
  if (declared.length > 0) {
    return declared.join(' · ');
  }
  if (assets.length === 0) {
    return null;
  }
  const grouped: string[] = [];
  const seen = new Set<string>();
  for (const asset of assets) {
    const entry = asset.repository
      ? `${asset.author} (${asset.license}, ${asset.repository})`
      : `${asset.author} (${asset.license})`;
    if (!seen.has(entry)) {
      seen.add(entry);
      grouped.push(entry);
    }
  }
  return grouped.length > 0 ? `Nguồn hình ảnh: ${grouped.join('; ')}.` : null;
};

const KNOWN_ASSET_DISPLAY_NAMES_VI: Readonly<Record<string, string>> = {
  'servier-liver-gallbladder': 'Hình giải phẫu gan và túi mật — Servier Medical Art',
  'servier-kidney-section': 'Hình mặt cắt dọc thận — Servier Medical Art',
  'reactome-muscle-r-ico-014108': 'Hình sợi cơ vân — Reactome Icon Library',
};

export const formatCreditAssetName = (asset: R5RevisionAsset): string => {
  const rawName = asset.name?.trim() || '';
  const slugKey = (asset.id || rawName || asset.path)
    .split('/')
    .pop()
    ?.replace(/\.(png|svg|jpg|jpeg|webp)$/i, '')
    .toLowerCase();
  if (slugKey && Object.prototype.hasOwnProperty.call(KNOWN_ASSET_DISPLAY_NAMES_VI, slugKey)) {
    if (!rawName || rawName.toLowerCase() === slugKey) {
      return KNOWN_ASSET_DISPLAY_NAMES_VI[slugKey];
    }
  }
  return rawName || asset.id || asset.path;
};

export const formatCreditLicenseUrl = (
  license: string,
  licenseUrl?: string | null,
): string | null => {
  const trimmed = licenseUrl?.trim();
  if (trimmed) {
    return trimmed.replace(/^https?:\/\//i, '');
  }
  const norm = license.trim().toUpperCase();
  if (norm === 'CC BY 4.0') return 'creativecommons.org/licenses/by/4.0/';
  if (norm === 'CC BY-SA 4.0') return 'creativecommons.org/licenses/by-sa/4.0/';
  if (norm === 'APACHE-2.0') return 'apache.org/licenses/LICENSE-2.0';
  if (norm === 'MIT') return 'opensource.org/license/mit';
  return null;
};

export type CreditCardProps = {
  shot: ResolvedR5Shot;
  layout: R5LayoutInput;
  /** Strictly the list of assets actually used in this video/revision. */
  assets: readonly R5RevisionAsset[];
  title?: string;
  disclaimer?: string;
  itemsPerPage?: number;
  /** Frames per page; capped to CREDIT_MAX_PAGE_FRAMES (<= 6s per D1). */
  pageDurationFrames?: number;
  frame?: number;
};

export type CreditPagination = {
  pages: R5RevisionAsset[][];
  totalPages: number;
  currentPageIndex: number;
  currentPageItems: R5RevisionAsset[];
  pageDurationFrames: number;
  pageDurationSeconds: number;
  cardBox: Box;
};

export const paginateCreditAssets = (
  assets: readonly R5RevisionAsset[],
  itemsPerPage: number,
): R5RevisionAsset[][] => {
  const safePageSize = Math.max(1, Math.floor(itemsPerPage));
  const seen = new Set<string>();
  const unique: R5RevisionAsset[] = [];
  for (const asset of assets) {
    if (!seen.has(asset.path)) {
      seen.add(asset.path);
      unique.push(asset);
    }
  }
  if (unique.length === 0) {
    return [[]];
  }
  const pages: R5RevisionAsset[][] = [];
  for (let i = 0; i < unique.length; i += safePageSize) {
    pages.push(unique.slice(i, i + safePageSize));
  }
  return pages;
};

export const computeCreditPagination = (
  props: Pick<
    CreditCardProps,
    'shot' | 'layout' | 'assets' | 'itemsPerPage' | 'pageDurationFrames' | 'frame'
  >,
): CreditPagination => {
  const layout = resolveR5Layout(props.layout);
  const portrait = isPortraitLayout(layout);
  const defaultPerPage = 3;
  const pages = paginateCreditAssets(props.assets, props.itemsPerPage ?? defaultPerPage);
  const totalPages = pages.length;

  const shotDuration = Math.max(1, props.shot.end_frame - props.shot.start_frame);
  const requestedPageFrames =
    props.pageDurationFrames ?? Math.ceil(shotDuration / totalPages);
  // Enforce D1 budget: each credit page holds for at most 6 seconds (180 frames at 30fps).
  const pageDurationFrames = Math.max(1, Math.min(CREDIT_MAX_PAGE_FRAMES, requestedPageFrames));
  const pageDurationSeconds = pageDurationFrames / R5_FPS;

  const rawFrame = props.frame ?? props.shot.start_frame;
  const localFrame = Math.max(0, rawFrame - props.shot.start_frame);
  const currentPageIndex = Math.min(
    totalPages - 1,
    Math.floor(localFrame / pageDurationFrames),
  );

  const cardBox: Box = portrait
    ? {
        left: 48,
        top: 104,
        width: layout.frame.width - 96,
        height: r5PortraitContentBottom(layout) - 120,
      }
    : {
        left: 88,
        top: 64,
        width: layout.frame.width - 176,
        height: layout.frame.height - 128,
      };

  return {
    pages,
    totalPages,
    currentPageIndex,
    currentPageItems: pages[currentPageIndex] ?? [],
    pageDurationFrames,
    pageDurationSeconds,
    cardBox,
  };
};

/**
 * End credit card generated strictly from the passed-in used assets list.
 * Paginates automatically and caps each page duration at <= 6s (D1 budget).
 */
export const CreditCard: React.FC<CreditCardProps> = ({
  shot,
  layout: layoutInput,
  assets,
  title = 'Nguồn hình ảnh khoa học',
  disclaimer = 'Nội dung mang tính giáo dục sức khỏe · Không thay thế tư vấn khám bệnh trực tiếp',
  itemsPerPage,
  pageDurationFrames,
  frame,
}) => {
  const currentFrame = useCurrentFrame();
  const effectiveFrame = frame ?? currentFrame;
  const layout = resolveR5Layout(layoutInput);
  const portrait = isPortraitLayout(layout);

  const pagination = computeCreditPagination({
    shot,
    layout,
    assets,
    itemsPerPage,
    pageDurationFrames,
    frame: effectiveFrame,
  });

  const localFrame = Math.max(0, effectiveFrame - shot.start_frame);
  // FX2 (bác sĩ 2026-12-12, 1a): mỗi trang credit chỉ fade vào một lần rồi đứng yên (không lặp modulo ở trang cuối).
  const pageLocalFrame = Math.max(0, localFrame - pagination.currentPageIndex * pagination.pageDurationFrames);
  const opacity = Number((0.92 + 0.08 * r5EaseOut(pageLocalFrame / 10)).toFixed(3));
  const declaredCreditTexts = extractCreditWindowTexts([shot]);
  const declaredCreditLine = declaredCreditTexts.length > 0 ? declaredCreditTexts.join(' · ') : null;

  return (
    <AbsoluteFill
      data-r5-component="CreditCard"
      data-shot-id={shot.id}
      data-layout={portrait ? '9:16' : '16:9'}
      data-page-index={String(pagination.currentPageIndex)}
      data-total-pages={String(pagination.totalPages)}
      data-page-seconds={pagination.pageDurationSeconds.toFixed(2)}
      style={{
        backgroundColor: R5_PALETTE.navy,
        color: R5_PALETTE.bg,
        fontFamily: FONT_FAMILY,
        overflow: 'hidden',
      }}
    >
      <div
        data-credit-card-box="true"
        style={{
          position: 'absolute',
          left: pagination.cardBox.left,
          top: pagination.cardBox.top,
          width: pagination.cardBox.width,
          height: pagination.cardBox.height,
          display: 'flex',
          flexDirection: 'column',
          justifyContent: 'space-between',
          opacity,
          boxSizing: 'border-box',
        }}
      >
        <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 16}}>
          <div style={{fontSize: portrait ? 40 : 46, fontWeight: 800, color: R5_PALETTE.yellow}}>
            {title}
          </div>
          {pagination.totalPages > 1 ? (
            <div
              data-credit-pager="true"
              style={{
                padding: '8px 20px',
                borderRadius: 999,
                backgroundColor: 'rgba(14, 110, 110, 0.5)',
                border: '2px solid #6EE7E7',
                fontSize: portrait ? 28 : 34,
                fontWeight: 800,
                color: R5_PALETTE.bg,
                flexShrink: 0,
              }}
            >
              Trang {pagination.currentPageIndex + 1}/{pagination.totalPages}
            </div>
          ) : null}
        </div>

        <ul
          data-credit-list="true"
          style={{
            listStyle: 'none',
            margin: declaredCreditLine ? '16px 0' : '24px 0',
            padding: 0,
            display: 'flex',
            flexDirection: 'column',
            gap: portrait ? (declaredCreditLine ? 14 : 18) : (declaredCreditLine ? 16 : 22),
            flex: 1,
          }}
        >
          {pagination.currentPageItems.map((asset) => {
            const displayName = formatCreditAssetName(asset);
            const authorLine = asset.repository
              ? `${asset.author} (${asset.repository})`
              : asset.author;
            const licenseUrlText = formatCreditLicenseUrl(asset.license, asset.license_url);
            return (
              <li
                key={asset.path}
                data-credit-asset={asset.path}
                style={{
                  backgroundColor: 'rgba(255, 255, 255, 0.1)',
                  border: '2.5px solid rgba(247, 244, 236, 0.32)',
                  borderRadius: 20,
                  padding: portrait ? '16px 22px' : '18px 28px',
                }}
              >
                <div style={{fontSize: portrait ? 34 : 44, fontWeight: 800, color: R5_PALETTE.bg, lineHeight: 1.18}}>
                  {displayName}
                </div>
                <div style={{fontSize: portrait ? 26 : 34, fontWeight: 700, color: '#6EE7E7', marginTop: 6, lineHeight: 1.24}}>
                  {authorLine} · {asset.license}
                </div>
                {licenseUrlText ? (
                  <div
                    data-credit-license-url="true"
                    style={{fontSize: portrait ? 24 : 34, fontWeight: 600, color: '#D9E2EC', marginTop: 4, lineHeight: 1.2}}
                  >
                    {licenseUrlText}
                  </div>
                ) : null}
                {asset.transformations ? (
                  <div style={{fontSize: portrait ? 24 : 34, color: '#E2E8F0', marginTop: 4, lineHeight: 1.22}}>
                    Biến đổi: {asset.transformations}
                  </div>
                ) : null}
              </li>
            );
          })}
        </ul>

        {declaredCreditLine ? (
          <div
            data-credit-window-text="true"
            style={{
              backgroundColor: 'rgba(24, 166, 166, 0.16)',
              border: '2px solid rgba(110, 231, 231, 0.55)',
              borderRadius: 16,
              padding: portrait ? '12px 18px' : '12px 24px',
              marginBottom: portrait ? 12 : 14,
              fontSize: portrait ? 24 : 26,
              fontWeight: 700,
              color: R5_PALETTE.bg,
              lineHeight: 1.32,
            }}
          >
            {declaredCreditLine}
          </div>
        ) : null}

        <div style={{fontSize: portrait ? 26 : 34, fontWeight: 700, color: '#D9E2EC', textAlign: 'right', lineHeight: 1.25}}>
          {disclaimer}
        </div>
      </div>
    </AbsoluteFill>
  );
};
