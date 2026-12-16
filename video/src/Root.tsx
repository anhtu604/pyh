import React from 'react';
import {Composition} from 'remotion';
import {HealthVideo} from './HealthVideo';
import {Thumbnail} from './Thumbnail';
import {MedAnimAlveolarGasExchange} from './medanim/MedAnimAlveolarGasExchange';
import {MedAnimAtheroscleroticPlaqueRupture} from './medanim/MedAnimAtheroscleroticPlaqueRupture';
import {MedAnimLiverEnzymeLeak, MedAnimLiverEnzymeLeakVertical} from './medanim/MedAnimLiverEnzymeLeak';
import {MedAnimMacrophagePhagocytosis} from './medanim/MedAnimMacrophagePhagocytosis';
import {MEDANIM_DURATION_FRAMES} from './medanim/medAnimShared';
import {FPS as MEDANIM_FPS, TOTAL_FRAMES as MEDANIM_LIVER_FRAMES} from './medanim/liverEnzymeLeak';
import {parseRenderInput} from './types';
import type {RenderInput, Scene} from './types';

export const MIN_DURATION_IN_FRAMES = 1350;

const defaultProps: RenderInput = {
  schema_version: '1.0',
  title: 'Protect Your Health',
  audio_file: 'audio/silence.wav',
  scenes: [
    {
      schema_version: '1.0',
      id: 'S01',
      start_frame: 0,
      duration_frames: MIN_DURATION_IN_FRAMES,
      narration: 'Bản xem trước video y tế dự phòng.',
      visual: 'whiteboard',
      visual_assets: [],
    },
  ],
  visual_budget_profile: 'explain_first_v1',
  format_profile: 'vertical_clip',
  width: 1080,
  height: 1920,
  fps: 30,
};

export const durationFromScenes = (scenes: Scene[]): number =>
  scenes.length ? Math.max(...scenes.map((scene) => scene.start_frame + scene.duration_frames))
    : MIN_DURATION_IN_FRAMES;

export const metadataFromProps = (props: unknown) => {
  const input = parseRenderInput(props);
  return {durationInFrames: durationFromScenes(input.scenes) + (input.youtube_cta?.duration_frames ?? 0), width: input.width, height: input.height};
};

const longFormDefaults: RenderInput = {
  ...defaultProps,
  format_profile: 'youtube_long',
  width: 1920,
  height: 1080,
  scenes: [{...defaultProps.scenes[0], duration_frames: 1800, chapter_id: 'CH01'}],
};

export const verticalClipDefaults: RenderInput = {
  ...defaultProps,
  audio_file: 'audio/clips/CL01.wav',
  scenes: [{...defaultProps.scenes[0], duration_frames: 1710}],
  youtube_cta: {text: 'Xem bản đầy đủ trên YouTube',
    mascot_path: 'clips/cta/welcome.svg', logo_path: 'clips/cta/logo.svg', duration_frames: 90},
};

export const verticalFullDefaults: RenderInput = {
  ...defaultProps,
  format_profile: 'vertical_full',
  width: 1080,
  height: 1920,
  scenes: [{...defaultProps.scenes[0], duration_frames: 1800, chapter_id: 'CH01'}],
};

export const RemotionRoot: React.FC = () => (
  <>
    <Composition id="Thumbnail" component={Thumbnail} durationInFrames={1} fps={30}
      width={1280} height={720} defaultProps={{headline: 'Hiểu để bảo vệ sức khỏe', background: 'thumbnail-background.png', logo: 'logo.svg'}} />
    <Composition
      id="HealthVideo"
      component={HealthVideo}
      defaultProps={defaultProps}
      durationInFrames={MIN_DURATION_IN_FRAMES}
      fps={30}
      width={1080}
      height={1920}
      calculateMetadata={({props}) => metadataFromProps(props)}
    />
    <Composition
      id="LongForm"
      component={HealthVideo}
      defaultProps={longFormDefaults}
      durationInFrames={1800}
      fps={30}
      width={1920}
      height={1080}
      calculateMetadata={({props}) => metadataFromProps(props)}
    />
    <Composition
      id="VerticalClip"
      component={HealthVideo}
      defaultProps={verticalClipDefaults}
      durationInFrames={1800}
      fps={30}
      width={1080}
      height={1920}
      calculateMetadata={({props}) => metadataFromProps(props)}
    />
    <Composition
      id="VerticalFull"
      component={HealthVideo}
      defaultProps={verticalFullDefaults}
      durationInFrames={1800}
      fps={30}
      width={1080}
      height={1920}
      calculateMetadata={({props}) => metadataFromProps(props)}
    />
    <Composition id="MedAnimLiverEnzymeLeak" component={MedAnimLiverEnzymeLeak} durationInFrames={MEDANIM_LIVER_FRAMES}
      fps={MEDANIM_FPS} width={1920} height={1080} />
    <Composition id="MedAnimLiverEnzymeLeakVertical" component={MedAnimLiverEnzymeLeakVertical} durationInFrames={MEDANIM_LIVER_FRAMES}
      fps={MEDANIM_FPS} width={1080} height={1920} />
    <Composition id="MedAnimAlveolarGasExchange" component={MedAnimAlveolarGasExchange} durationInFrames={MEDANIM_DURATION_FRAMES}
      fps={MEDANIM_FPS} width={1920} height={1080} />
    <Composition id="MedAnimMacrophagePhagocytosis" component={MedAnimMacrophagePhagocytosis} durationInFrames={MEDANIM_DURATION_FRAMES}
      fps={MEDANIM_FPS} width={1920} height={1080} />
    <Composition id="MedAnimAtheroscleroticPlaqueRupture" component={MedAnimAtheroscleroticPlaqueRupture} durationInFrames={MEDANIM_DURATION_FRAMES}
      fps={MEDANIM_FPS} width={1920} height={1080} />
  </>
);
