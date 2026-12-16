import {describe, expect, it} from 'vitest';
import {metadataFromProps, verticalClipDefaults, verticalFullDefaults} from './Root';
import {parseRenderInput} from './types';

const scene = {id: 'S01', start_frame: 0, duration_frames: 1800, narration: 'N',
  visual: 'whiteboard' as const, chapter_id: 'CH01'};

describe('format profile', () => {
  it('keeps legacy input vertical', () => {
    expect(metadataFromProps({title: 'T', audio_file: 'a.wav', scenes: [scene]}))
      .toEqual({durationInFrames: 1800, width: 1080, height: 1920});
  });

  it('renders youtube_long landscape', () => {
    expect(metadataFromProps({title: 'T', audio_file: 'a.wav', scenes: [scene],
      format_profile: 'youtube_long', width: 1920, height: 1080}))
      .toEqual({durationInFrames: 1800, width: 1920, height: 1080});
  });

  it('rejects size that mismatches the profile', () => {
    expect(() => parseRenderInput({title: 'T', audio_file: 'a.wav',
      format_profile: 'youtube_long', width: 1080, height: 1920}))
      .toThrow(/youtube_long requires 1920x1080/);
  });

  it('rejects malformed chapter ids', () => {
    expect(() => parseRenderInput({title: 'T', audio_file: 'a.wav',
      scenes: [{...scene, chapter_id: 'one'}]})).toThrow();
  });
});

describe('vertical clip', () => {
  it('defaults to a 60 s 9:16 clip including CTA', () => {
    expect(metadataFromProps(verticalClipDefaults))
      .toEqual({durationInFrames: 1800, width: 1080, height: 1920});
  });

  it('accepts a Python clip render input (re-timed, no chapter)', () => {
    const clip = {title: 'T', audio_file: 'audio/clips/CL01.wav', format_profile: 'vertical_clip',
      width: 1080, height: 1920, scenes: [
        {id: 'S01', start_frame: 0, duration_frames: 900, narration: 'A', visual: 'whiteboard'},
        {id: 'S02', start_frame: 900, duration_frames: 600, narration: 'B', visual: 'whiteboard'},
      ]};
    expect(metadataFromProps(clip)).toEqual({durationInFrames: 1500, width: 1080, height: 1920});
  });
});

it('appends the fixed YouTube card outside storyboard scenes', () => {
  expect(metadataFromProps({...verticalClipDefaults, scenes: [{...scene, duration_frames: 5310}],
    youtube_cta: {text: 'Custom YouTube invitation', mascot_path: 'clips/cta/welcome.svg', duration_frames: 90}}))
    .toEqual({durationInFrames: 5400, width: 1080, height: 1920});
});


it('accepts PNG mascots and defaults the logo for legacy CTA input', () => {
  const input = {...verticalClipDefaults, youtube_cta: {text: 'YouTube', mascot_path: 'clips/cta/welcome.png'}};
  const parsed = parseRenderInput(input);
  expect(parsed.youtube_cta?.mascot_path).toBe('clips/cta/welcome.png');
  expect(parsed.youtube_cta?.logo_path).toBe('clips/cta/logo.svg');
  expect(parseRenderInput({...input, youtube_cta: {...input.youtube_cta, logo_path: 'brand/reverse.svg'}})
    .youtube_cta?.logo_path).toBe('brand/reverse.svg');
  for (const path of ['../logo.svg', '/logo.svg', 'C:/logo.svg', 'a\\logo.svg']) {
    expect(() => parseRenderInput({...input, youtube_cta: {...input.youtube_cta, logo_path: path}})).toThrow();
  }
});

describe('vertical clip CTA duration bounds', () => {
  const cta = {text: 'Custom YouTube invitation', mascot_path: 'clips/cta/welcome.svg', duration_frames: 90 as const};

  it('accepts a 900-frame vertical clip (810f scene + 90f CTA)', () => {
    const input = {
      ...verticalClipDefaults,
      scenes: [{...scene, duration_frames: 810}],
      youtube_cta: cta,
    };
    expect(parseRenderInput(input).youtube_cta?.duration_frames).toBe(90);
    expect(metadataFromProps(input)).toEqual({durationInFrames: 900, width: 1080, height: 1920});
  });

  it('rejects a 5401-frame vertical clip with youtube_cta', () => {
    const input = {
      ...verticalClipDefaults,
      scenes: [{...scene, duration_frames: 5311}],
      youtube_cta: cta,
    };
    expect(() => parseRenderInput(input))
      .toThrow(/CTA clip duration must be at most 180 s with non-empty content/);
  });

  it('rejects a 0-frame content clip with youtube_cta (frames <= 90)', () => {
    const input = {
      ...verticalClipDefaults,
      scenes: [],
      youtube_cta: cta,
    };
    expect(() => parseRenderInput(input))
      .toThrow(/CTA clip duration must be at most 180 s with non-empty content/);
  });
});

describe('vertical_full (TikTok full 9:16)', () => {
  it('defaults VerticalFull to 1080x1920 without youtube_cta', () => {
    expect(verticalFullDefaults.format_profile).toBe('vertical_full');
    expect(verticalFullDefaults.youtube_cta).toBeUndefined();
    expect(metadataFromProps(verticalFullDefaults))
      .toEqual({durationInFrames: 1800, width: 1080, height: 1920});
  });

  it('accepts full-length vertical video over 180 s (e.g. 456.8 s PB-N01)', () => {
    const input = {
      ...verticalFullDefaults,
      scenes: [{...scene, duration_frames: 13704}],
    };
    expect(metadataFromProps(input)).toEqual({durationInFrames: 13704, width: 1080, height: 1920});
  });

  it('rejects dimension mismatch on vertical_full', () => {
    expect(() => parseRenderInput({
      ...verticalFullDefaults,
      width: 1920,
      height: 1080,
    })).toThrow(/vertical_full requires 1080x1920/);
  });

  it('allows CTA up to 600 s on vertical_full and rejects > 600 s', () => {
    const cta = {text: 'Xem thêm', mascot_path: 'clips/cta/welcome.svg', duration_frames: 90 as const};
    expect(metadataFromProps({
      ...verticalFullDefaults,
      scenes: [{...scene, duration_frames: 17910}],
      youtube_cta: cta,
    })).toEqual({durationInFrames: 18000, width: 1080, height: 1920});
    expect(() => parseRenderInput({
      ...verticalFullDefaults,
      scenes: [{...scene, duration_frames: 17911}],
      youtube_cta: cta,
    })).toThrow(/CTA clip duration must be at most 600 s/);
  });
});
