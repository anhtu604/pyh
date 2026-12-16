export type FormatProfile = 'vertical_clip' | 'vertical_full' | 'youtube_long';

export const isVerticalFormat = (profile: FormatProfile): boolean =>
  profile === 'vertical_clip' || profile === 'vertical_full';

export const FORMAT_SIZES: Record<FormatProfile, {width: number; height: number}> = {
  vertical_clip: {width: 1080, height: 1920},
  vertical_full: {width: 1080, height: 1920},
  youtube_long: {width: 1920, height: 1080},
};

export const FORMAT_MAX_FRAMES: Record<FormatProfile, number> = {
  vertical_clip: 180 * 30,
  vertical_full: 600 * 30,
  youtube_long: 25 * 60 * 30,
};
