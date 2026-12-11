import React from 'react';
import {AbsoluteFill, Audio, Sequence, staticFile} from 'remotion';
import {EvidenceHighlightScene} from './scenes/EvidenceHighlightScene';
import {SourceCardScene} from './scenes/SourceCardScene';
import {ChartScene} from './scenes/ChartScene';
import {YouTubeEndCard} from './scenes/YouTubeEndCard';
import {OutroScene} from './scenes/OutroScene';
import {WhiteboardScene} from './scenes/WhiteboardScene';
import {StatGaugeScene} from './scenes/StatGaugeScene';
import {KineticTermScene} from './scenes/KineticTermScene';
import {brand} from './anatomy/palette';
import {SceneMotionOverlay} from './motion/SceneMotionOverlay';
import {sceneTransitionPlan} from './motion/sceneEnvelope';
import {VisualAsset} from './components/VisualAsset';
import {IllustrationVariantsContext} from './components/illustrationVariants';
import {CAPTION_BACKGROUND_COLOR, CAPTION_TEXT_COLOR} from './components/Captions';
import {LAYOUTS, LayoutContext} from './layout';
import {isMechanismVisual, parseRenderInput} from './types';
import {AnatomyScene} from './scenes/AnatomyScene';
import {Anatomy3DScene} from './anatomy3d/Anatomy3DScene';
import {ProcessScene} from './scenes/ProcessScene';
import {ComparisonScene} from './scenes/ComparisonScene';
import {TimelapseScene} from './scenes/TimelapseScene';
import {MechanismCameraContext, mechanismSequenceFramings} from './scenes/MechanismScene';
import {computeRepeatedIllustrationMap, R5ShotScene} from './scenes/R5ShotScene';
import {PresentationPage} from './components/r5/PresentationPage';
import {planPresentationTimeline} from './components/r5/presentationPages';
import type {R5RevisionAsset} from './components/r5/ScaleChain';
import {panelRows} from './components/AuthoredPanels';
import type {IllustrationVariants, RenderInput, Scene, SceneMotion, SceneTiming, VisualStyle} from './types';

const NO_VARIANTS: IllustrationVariants = {};

const ANATOMY_3D_CREDIT_SPECS: ReadonlyArray<{
  match: RegExp;
  id: string;
  path: string;
  name: string;
  author: string;
  repository: string;
  license: string;
  license_url: string;
}> = [
  {
    match: /Z-Anatomy/i,
    id: 'anatomy3d-z-anatomy',
    path: 'anatomy3d/z-anatomy',
    name: 'Mô hình giải phẫu 3D — Z-Anatomy',
    author: 'Z-Anatomy',
    repository: 'z-anatomy.com',
    license: 'CC BY-SA 4.0',
    license_url: 'https://creativecommons.org/licenses/by-sa/4.0/',
  },
  {
    match: /BodyParts3D/i,
    id: 'anatomy3d-bodyparts3d',
    path: 'anatomy3d/bodyparts3d',
    name: 'Mô hình giải phẫu 3D — BodyParts3D',
    author: 'BodyParts3D © DBCLS',
    repository: 'lifesciencedb.jp',
    license: 'CC BY 4.0',
    license_url: 'https://creativecommons.org/licenses/by/4.0/',
  },
  {
    match: /HuBMAP/i,
    id: 'anatomy3d-hubmap-hra',
    path: 'anatomy3d/hubmap-hra',
    name: 'Bản đồ giải phẫu 3D — HuBMAP HRA',
    author: 'HuBMAP Human Reference Atlas',
    repository: 'humanatlas.io',
    license: 'CC BY 4.0',
    license_url: 'https://creativecommons.org/licenses/by/4.0/',
  },
];

/**
 * Collects every licensed visual, 3D anatomy, illustration, and audio source used across
 * the video so CreditCard at S51 attributes the full production accurately.
 */
export const collectVideoCreditAssets = ({
  r5_assets,
  scenes,
  audio_file,
}: {
  r5_assets?: readonly R5RevisionAsset[];
  scenes: readonly Scene[];
  audio_file?: string;
}): R5RevisionAsset[] => {
  const collected: R5RevisionAsset[] = [];
  const seen = new Set<string>();
  const pushUnique = (item: R5RevisionAsset): void => {
    if (!seen.has(item.path)) {
      seen.add(item.path);
      collected.push(item);
    }
  };

  for (const asset of r5_assets ?? []) {
    pushUnique(asset);
  }

  for (const scene of scenes) {
    if (scene.visual !== 'anatomy_3d' || !scene.anatomy3d?.credit) continue;
    const creditText = scene.anatomy3d.credit;
    for (const spec of ANATOMY_3D_CREDIT_SPECS) {
      if (spec.match.test(creditText)) {
        pushUnique({
          id: spec.id,
          path: spec.path,
          name: spec.name,
          author: spec.author,
          repository: spec.repository,
          license: spec.license,
          license_url: spec.license_url,
          transformations: 'Dựng cảnh quay 3D và gắn nhãn giải phẫu tiếng Việt',
        });
      }
    }
  }

  const usesIllustrations = scenes.some(
    (s) =>
      s.visual_assets?.some((a) => a.path.startsWith('assets/illustrations/')) ||
      s.resolved_shots?.some((sh) => sh.asset_paths.some((p) => p.startsWith('assets/illustrations/'))),
  );
  if (usesIllustrations) {
    pushUnique({
      id: 'pyh-illustrations-flux',
      path: 'assets/illustrations/flux2-klein-4b',
      name: 'Hình minh họa (FLUX.2 klein 4B)',
      author: 'Protect Your Health · Black Forest Labs',
      repository: 'Mô hình tạo ảnh cục bộ',
      license: 'Apache-2.0',
      license_url: 'https://www.apache.org/licenses/LICENSE-2.0',
    });
  }

  if (
    audio_file &&
    !/silence\.wav$/i.test(audio_file) &&
    scenes.some((s) => s.visual === 'brand_outro' || s.resolved_shots?.some((sh) => sh.component === 'CreditCard'))
  ) {
    pushUnique({
      id: 'pyh-music-acestep',
      path: 'audio/music.wav',
      name: 'Nhạc nền video (ACE-Step 1.5)',
      author: 'ACE-Step 1.5 · Protect Your Health',
      repository: 'Nhạc nền tạo cục bộ',
      license: 'MIT',
      license_url: 'https://opensource.org/license/mit',
    });
  }

  return collected;
};

const effectiveSceneMotion = (scene: Scene, visualStyle?: VisualStyle): SceneMotion | null | undefined => {
  if (!scene.motion) return scene.motion;
  const hidesUnderlineTitle =
    visualStyle === 'scale_zoom' &&
    (isMechanismVisual(scene.visual) || scene.visual === 'anatomy_3d' || panelRows(scene, 3).length > 0);
  if (!hidesUnderlineTitle || scene.motion.emphasis !== 'marker-underline-title') {
    return scene.motion;
  }
  if (!scene.motion.transition_in) return null;
  return {...scene.motion, emphasis: null, emphasis_text: null};
};

export const activeSceneIndex = (scenes: SceneTiming[], frame: number): number =>
  scenes.findIndex(
    (scene) => frame >= scene.start_frame && frame < scene.start_frame + scene.duration_frames,
  );

export const HealthVideo: React.FC<RenderInput> = (rawInput) => {
  const {audio_file, format_profile, scenes, youtube_cta, visualStyle, quality_profile, r5_contract, r5_assets, illustration_variants} = parseRenderInput(rawInput);
  const isR5 = quality_profile === 'r5_v1';
  const cameraFramings = isR5 ? [] : mechanismSequenceFramings(scenes);
  const repeatedIllustrations = isR5 ? computeRepeatedIllustrationMap(scenes) : null;
  const videoCreditAssets = isR5 ? collectVideoCreditAssets({r5_assets, scenes, audio_file}) : undefined;
  const r5Timeline = isR5
    ? planPresentationTimeline(scenes, r5_contract, repeatedIllustrations, format_profile)
    : null;
  const forceLightCanvas = format_profile === 'youtube_long';

  return (
    <LayoutContext.Provider value={LAYOUTS[format_profile]}>
    <IllustrationVariantsContext.Provider value={illustration_variants ?? NO_VARIANTS}>
    <AbsoluteFill style={{backgroundColor: forceLightCanvas ? brand.off_white : CAPTION_BACKGROUND_COLOR, color: CAPTION_TEXT_COLOR}}>
      <Audio src={staticFile(audio_file)} />
      {isR5 && r5Timeline ? r5Timeline.map((segment) => {
        if (segment.kind === 'anatomy3d') {
          if (!segment.scene.anatomy3d) {
            return null;
          }
          const anatomyProps = {
            ...segment.scene.anatomy3d,
            narration: segment.scene.narration,
            words: segment.scene.words,
            durationInFrames: segment.scene.duration_frames,
          };
          return (
            <Sequence
              key={segment.scene.id}
              from={segment.scene.start_frame}
              durationInFrames={segment.scene.duration_frames}
            >
              <Anatomy3DScene {...anatomyProps} />
            </Sequence>
          );
        }
        if (segment.kind === 'page') {
          return (
            <Sequence
              key={segment.page.id}
              from={segment.page.startFrame}
              durationInFrames={Math.max(1, segment.page.endFrame - segment.page.startFrame)}
            >
              <PresentationPage page={segment.page} />
            </Sequence>
          );
        }
        const transition = sceneTransitionPlan(scenes, segment.sceneIndex);
        return (
          <Sequence
            key={segment.id}
            from={segment.startFrame}
            durationInFrames={Math.max(1, segment.endFrame - segment.startFrame)}
          >
            <R5ShotScene
              scene={segment.scene}
              r5Contract={r5_contract}
              assets={r5_assets}
              creditAssets={videoCreditAssets}
              transition={transition}
              frameOffset={segment.frameOffset}
              suppressedIllustrationPaths={repeatedIllustrations?.get(segment.scene.id)}
            />
          </Sequence>
        );
      }) : scenes.map((scene, index) => {
        const transition = sceneTransitionPlan(scenes, index);
        const motion = effectiveSceneMotion(scene, visualStyle);
        return (
        <Sequence key={scene.id} from={scene.start_frame} durationInFrames={scene.duration_frames}>
          {scene.visual_assets.filter((asset) => asset.role === 'whiteboard').map((asset) => (
            <VisualAsset asset={asset} outro={scene.visual === 'brand_outro'} durationFrames={scene.duration_frames} transition={transition} key={asset.path} />
          ))}
          {scene.visual === 'anatomy_3d' && scene.anatomy3d ? (
            <Anatomy3DScene
              {...scene.anatomy3d}
              narration={scene.narration}
              words={scene.words}
              durationInFrames={scene.duration_frames}
            />
          ) : scene.visual === 'anatomy_animation' ? <MechanismCameraContext.Provider value={cameraFramings[index]}><AnatomyScene scene={scene} visualStyle={visualStyle} transition={transition} forceLightCanvas={forceLightCanvas} /></MechanismCameraContext.Provider>
          : scene.visual === 'process_animation' ? <MechanismCameraContext.Provider value={cameraFramings[index]}><ProcessScene scene={scene} visualStyle={visualStyle} transition={transition} forceLightCanvas={forceLightCanvas} /></MechanismCameraContext.Provider>
          : scene.visual === 'comparison' ? <MechanismCameraContext.Provider value={cameraFramings[index]}><ComparisonScene scene={scene} visualStyle={visualStyle} transition={transition} forceLightCanvas={forceLightCanvas} /></MechanismCameraContext.Provider>
          : scene.visual === 'timelapse' ? <MechanismCameraContext.Provider value={cameraFramings[index]}><TimelapseScene scene={scene} visualStyle={visualStyle} transition={transition} forceLightCanvas={forceLightCanvas} /></MechanismCameraContext.Provider>
          : scene.visual === 'brand_outro' ? (
            <OutroScene scene={scene} transition={transition} />
          ) : scene.visual === 'evidence_highlight' ? (
            <EvidenceHighlightScene scene={scene} transition={transition} />
          ) : scene.visual === 'source_card' ? (
            <SourceCardScene scene={scene} transition={transition} />
          ) : scene.visual === 'chart' && scene.visual_assets.some((asset) => asset.role === 'chart') ? (
            <ChartScene scene={scene} transition={transition} />
          ) : scene.visual === 'stat_gauge' ? (
            <StatGaugeScene scene={scene} transition={transition} />
          ) : scene.visual === 'kinetic_term' ? (
            <KineticTermScene scene={scene} transition={transition} />
          ) : (
            <WhiteboardScene scene={scene} transition={transition} />
          )}
          {scene.visual_assets.filter((asset) => asset.role === 'brand' || asset.role === 'mascot' &&
            !isMechanismVisual(scene.visual) && scene.visual !== 'anatomy_3d').map((asset) => (
            <VisualAsset
              asset={asset}
              outro={scene.visual === 'brand_outro'}
              continuation={asset.role === 'mascot' ? transition.mascotContinuation : undefined}
              transition={transition}
              key={asset.path}
            />
          ))}
          {motion ? <SceneMotionOverlay motion={motion} narration={scene.narration} /> : null}
        </Sequence>
        );
      })}
      {youtube_cta && (
        <Sequence from={Math.max(...scenes.map((s) => s.start_frame + s.duration_frames))}
          durationInFrames={youtube_cta.duration_frames}>
          <YouTubeEndCard text={youtube_cta.text} mascotPath={youtube_cta.mascot_path} logoPath={youtube_cta.logo_path} />
        </Sequence>
      )}
    </AbsoluteFill>
    </IllustrationVariantsContext.Provider>
    </LayoutContext.Provider>
  );
};
