import React, {createContext, useContext} from 'react';
import {AbsoluteFill, interpolate, useCurrentFrame} from 'remotion';
import {brand} from '../anatomy/palette';
import {ANATOMY_COMPONENTS, ANATOMY_CONTENT_BOXES, ANATOMY_VIEW_BOXES, ANATOMY_CUE_ACTIONS, ANATOMY_FOCUS_REGIONS, ANATOMY_LABELS, type AnatomySubject} from '../anatomy/registry';
import {Captions, CAPTION_BACKGROUND_COLOR, shouldRenderCaptions} from '../components/Captions';
import {MascotGuide} from '../components/MascotGuide';
import {useLayout, type Box} from '../layout';
import {isMechanismVisual, type RenderInput, type Scene, type VisualStyle} from '../types';
import {activeSceneBeat, beatCamera} from './mechanismBeats';
import {DiagramAnnotations} from '../anatomy/annotations';
import {assertNoR5TabLayout, AuthoredStep, AuthoredWorksheet, panelRows} from '../components/AuthoredPanels';
import {useVisualStyle} from '../scalezoom/context';
import {ScaleZoomStage} from '../scalezoom/ScaleZoomStage';
import {IsoInfographicStage} from '../isoinfo/IsoInfographicStage';
import {
  ChapterBridgeBar,
  computeSceneEnvelope,
  SceneEnvelopeWrapper,
  type SceneTransitionProps,
} from '../motion/sceneEnvelope';
import {
  isScientificHepaticSubject,
  ScientificHepaticArtwork,
} from '../medanim/ScientificHepaticArtwork';
import {SplitClinicalWorksheetStage} from '../medanim/SplitClinicalWorksheetStage';
import {FONT_FAMILY} from '../fonts';

export type MechanismKind = 'anatomy' | 'process' | 'comparison' | 'timelapse';
/** Only resolved alignment cues replace the legacy continuous animation. */
export const anatomyCueProgress = (scene: Scene, frame: number): Record<string, number> | undefined => {
  const anatomy = scene.anatomy;
  const cues = [...(anatomy?.cues ?? []), ...(scene.beats ?? []).filter(beat => beat.action).map(beat => ({action: beat.action!, start_frame: beat.start_frame}))].filter(cue => cue.start_frame !== undefined);
  if (!anatomy || !cues?.length) return undefined;
  const result: Record<string, number> = Object.fromEntries(ANATOMY_CUE_ACTIONS[anatomy.subject].map(action => [action, 0]));
  cues.forEach(cue => {
    const start = cue.start_frame!;
    const next = cues.filter(other => other.start_frame! > start).reduce((end, other) => Math.min(end, other.start_frame!), scene.duration_frames);
    const duration = Math.max(1, Math.min(45, next - start));
    result[cue.action] = Math.max(result[cue.action] ?? 0, Math.max(0, Math.min(1, (frame - start) / duration)));
  });
  return result;
};
/** Trailing scene numbers cycle through four views, including across 09/10 boundaries. */
export const mechanismContentBounds = (subject: AnatomySubject, boxes: readonly Box[], viewport: Box): Box => {
  const content = ANATOMY_CONTENT_BOXES[subject], view = ANATOMY_VIEW_BOXES[subject];
  const mapped = boxes.map(box => {
    const scale = Math.min(box.width / view.width, box.height / view.height);
    return {left: box.left - viewport.left + (box.width - view.width * scale) / 2 + (content.left - view.left) * scale,
      top: box.top - viewport.top + (box.height - view.height * scale) / 2 + (content.top - view.top) * scale,
      width: content.width * scale, height: content.height * scale};
  });
  const left = Math.min(...mapped.map(b => b.left)), top = Math.min(...mapped.map(b => b.top));
  return {left, top, width: Math.max(...mapped.map(b => b.left + b.width)) - left,
    height: Math.max(...mapped.map(b => b.top + b.height)) - top};
};

export const mechanismCamera = (id: string, progress: number, framingIndex?: number,
  fit?: {viewport: Box; content: Box}) => {
  const seed = Array.from(id).reduce((hash, char) => (hash * 31 + char.charCodeAt(0)) >>> 0, 0);
  const suffix = id.match(/(\d+)$/)?.[1];
  const index = framingIndex ?? (suffix ? Number(BigInt(suffix) % 4n) : seed % 4);
  const framing = (['wide', 'left', 'right', 'center'] as const)[index];
  const t = Math.max(0, Math.min(1, progress));
  let zoom = [1, 1.18, 1.18, 1.35][index] + [0.08, 0.14, 0.14, 0.15][index] * t;
  const angle = (seed % 360) * Math.PI / 180;
  let x = [0, 8, -8, 0][index] + Math.cos(angle) * t, y = Math.sin(angle) * t;
  const origin = ['50% 50%', '35% 50%', '65% 50%', '50% 50%'][index];
  if (fit) {
    const {viewport: v, content: c} = fit;
    const maxZoom = Math.min(v.width / c.width, v.height / c.height);
    // Compress the authored camera range into available space, preserving motion.
    zoom = Math.min(maxZoom, 1 + (zoom - 1) / .5 * Math.max(0, Math.min(1.5, maxZoom) - 1));
    const [ox, oy] = origin.split(' ').map(n => parseFloat(n) / 100);
    const clampTranslation = (desired: number, size: number, start: number, extent: number, pivot: number) => {
      const low = -(pivot * size + (start - pivot * size) * zoom);
      const high = size - (pivot * size + (start + extent - pivot * size) * zoom);
      return Math.max(low, Math.min(high, desired / 100 * size)) / size * 100;
    };
    x = clampTranslation(x, v.width, c.left, c.width, ox);
    y = clampTranslation(y, v.height, c.top, c.height, oy);
  }
  return {framing, zoom, x, y, origin};
};

export const MechanismCameraContext = createContext<number | undefined>(undefined);

/** Track the last view of each subject, including across editorial scene breaks. */
export const mechanismSequenceFramings = (scenes: readonly Scene[]): (number | undefined)[] => {
  const previousBySubject = new Map<string, number>();
  const names = ['wide', 'left', 'right', 'center'];
  return scenes.map(scene => {
    if (!isMechanismVisual(scene.visual) || !scene.anatomy) return undefined;
    let view = names.indexOf(mechanismCamera(scene.id, 0).framing);
    if (previousBySubject.get(scene.anatomy.subject) === view) view = (view + 1) % names.length;
    previousBySubject.set(scene.anatomy.subject, view);
    return view;
  });
};

export const MechanismScene: React.FC<{
  scene: Scene;
  kind: MechanismKind;
  visualStyle?: VisualStyle;
  transition?: SceneTransitionProps;
  forceLightCanvas?: boolean;
  qualityProfile?: RenderInput['quality_profile'];
}> = ({scene, kind, visualStyle, transition, forceLightCanvas, qualityProfile}) => {
  const frame = useCurrentFrame();
  const framingIndex = useContext(MechanismCameraContext);
  const contextStyle = useVisualStyle();
  const effectiveStyle = visualStyle ?? contextStyle;
  const frameLayout = useLayout();
  assertNoR5TabLayout(scene, qualityProfile);
  const hasSteps = panelRows(scene, 2, qualityProfile).length > 0;
  // Reserve a separate band for authored ideas; camera and callouts still share the same safe canvas.
  const original = frameLayout.mechanism;
  const shift = (box: Box) => hasSteps ? {...box, top: box.top + 150, height: box.height - 150} : box;
  const layout = {...original, subject: shift(original.subject), comparison: original.comparison.map(shift)};
  if (!scene.anatomy) throw new Error(`${scene.visual} requires anatomy`);
  const light = forceLightCanvas ?? (scene.visual_assets?.some((asset) => asset.role === 'mascot') ?? false);
  const anatomy = scene.anatomy;
  const cueProgress = anatomyCueProgress(scene, frame);
  const env = computeSceneEnvelope(frame, transition);
  const envelopeStyle = transition && transition.durationFrames >= 45
    ? {opacity: env.opacity, transform: env.transform}
    : {};
  if (effectiveStyle === 'scale_zoom' && (kind === 'anatomy' || kind === 'process') && !panelRows(scene, 3, qualityProfile).length) {
    const stage = (
      <ScaleZoomStage
        scene={scene}
        kind={kind}
        cueProgress={cueProgress}
        forceLightCanvas={forceLightCanvas}
      />
    );
    return transition ? <SceneEnvelopeWrapper transition={transition}>{stage}</SceneEnvelopeWrapper> : stage;
  }
  if (effectiveStyle === 'iso_infographic' && (kind === 'anatomy' || kind === 'process') && !panelRows(scene, 3, qualityProfile).length) {
    const stage = <IsoInfographicStage scene={scene} kind={kind} cueProgress={cueProgress} />;
    return transition ? <SceneEnvelopeWrapper transition={transition}>{stage}</SceneEnvelopeWrapper> : stage;
  }
  const Organ = ANATOMY_COMPONENTS[anatomy.subject];
  if (!Organ) throw new Error(`Unsupported anatomy subject: ${anatomy.subject}`);
  const progress = interpolate(frame, [0, Math.max(1, scene.duration_frames - 1)], [0, 1],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  // Cue progress controls the change; do not apply a second scene-wide disease clock.
  const severity = cueProgress ? (anatomy.state === 'normal' && kind !== 'timelapse' && kind !== 'comparison' ? 0 : anatomy.severity)
    : kind === 'comparison' || kind === 'timelapse' ? anatomy.severity * progress
    : anatomy.state === 'normal' ? 0
    : kind === 'anatomy' ? anatomy.severity * (0.4 + 0.6 * progress) : anatomy.severity;
  const boxes = kind === 'comparison' ? layout.comparison : [layout.subject];
  const viewport = {left: Math.min(...boxes.map(b => b.left)), top: Math.min(...boxes.map(b => b.top)),
    width: 0, height: 0};
  viewport.width = Math.max(...boxes.map(b => b.left + b.width)) - viewport.left;
  viewport.height = Math.max(...boxes.map(b => b.top + b.height)) - viewport.top;
  // FX2 (bác sĩ 2026-12-12, 1a): the legacy (beat-less) camera holds its framing instead of a
  // scene-long slow zoom/pan; beat scenes still move the camera only when a narrated beat changes focus.
  const legacyCamera = mechanismCamera(scene.id, 0, framingIndex, {
    viewport, content: mechanismContentBounds(anatomy.subject, boxes, viewport),
  });
  const camera = scene.beats?.length ? beatCamera(scene, frame, ANATOMY_FOCUS_REGIONS[anatomy.subject],
    ANATOMY_VIEW_BOXES[anatomy.subject], boxes, viewport) : legacyCamera;
  const activeBeat = activeSceneBeat(scene, frame);
  const relative = (box: typeof layout.subject) => ({...box, left: box.left - viewport.left, top: box.top - viewport.top});
  const caption = frameLayout.captions;
  // A process can be a clinical history worksheet rather than moving biological tissue (legacy only).
  if (qualityProfile !== 'r5_v1' && panelRows(scene, 3, qualityProfile).length) {
    if (effectiveStyle === 'scale_zoom' || forceLightCanvas) {
      return <SplitClinicalWorksheetStage scene={scene} transition={transition} />;
    }
    return <AbsoluteFill style={{backgroundColor: brand.off_white, ...envelopeStyle}}>
      <AuthoredWorksheet scene={scene} frame={frame}/>
      <MascotGuide scene={scene} continuation={transition?.mascotContinuation} transition={transition}/>
      <Captions text={scene.narration} words={scene.words} durationInFrames={scene.duration_frames}/>
      <ChapterBridgeBar bridge={env.bridge} />
    </AbsoluteFill>;
  }
  if (
    (kind === 'comparison' || kind === 'timelapse') &&
    (effectiveStyle === 'scale_zoom' || forceLightCanvas) &&
    isScientificHepaticSubject(anatomy.subject)
  ) {
    const isVertical = frameLayout.frame.height > frameLayout.frame.width;
    const hasMascot = Boolean(scene.visual_assets?.some((asset) => asset.role === 'mascot'));
    const header = scene.visualTakeaway ?? scene.on_screen_text;
    const stageBox: Box = isVertical
      ? {left: 44, top: header ? 148 : 64, width: frameLayout.frame.width - 88, height: 1120}
      : {
          left: hasMascot ? 280 : 120,
          top: header ? 124 : 56,
          width: frameLayout.frame.width - (hasMascot ? 340 : 240),
          height: header ? 880 : 940,
        };
    return (
      <AbsoluteFill
        data-scientific-stage={kind}
        style={{backgroundColor: brand.off_white, color: brand.navy, ...envelopeStyle}}
      >
        {header ? (
          <div
            data-scalezoom-takeaway="true"
            style={{
              position: 'absolute',
              left: isVertical ? 36 : 44,
              top: 28,
              maxWidth: isVertical ? frameLayout.frame.width - 72 : 1280,
              padding: '12px 22px 14px',
              borderRadius: 12,
              backgroundColor: brand.off_white,
              border: `2px solid ${brand.teal}`,
              fontFamily: FONT_FAMILY,
              fontSize: isVertical ? 24 : 26,
              fontWeight: 800,
              color: brand.navy,
              zIndex: 6,
            }}
          >
            {header}
          </div>
        ) : null}
        <div style={{...stageBox, position: 'absolute'}}>
          <ScientificHepaticArtwork
            subject={anatomy.subject}
            mode={kind}
            state={kind === 'timelapse' ? 'diseased' : anatomy.state}
            severity={severity}
            cueProgress={cueProgress}
            lightBackground
            durationFrames={scene.duration_frames}
          />
        </div>
        <MascotGuide scene={scene} continuation={transition?.mascotContinuation} transition={transition} />
        {shouldRenderCaptions(frameLayout) && !scene.words?.length ? (
          <div
            data-mechanism-caption-band="true"
            style={{
              position: 'absolute',
              left: caption.left,
              bottom: caption.bottom,
              width: caption.width,
              height: caption.height,
              backgroundColor: CAPTION_BACKGROUND_COLOR,
              borderRadius: 16,
            }}
          />
        ) : null}
        <Captions
          variant={scene.words?.length ? 'shorts' : undefined}
          hasMascot={hasMascot}
          text={scene.narration}
          words={scene.words}
          durationInFrames={scene.duration_frames}
        />
        <ChapterBridgeBar bridge={env.bridge} />
      </AbsoluteFill>
    );
  }
  return <AbsoluteFill style={{backgroundColor: light ? brand.off_white : brand.night, color: light ? brand.navy : brand.off_white, ...envelopeStyle}}>
    <div data-mechanism-subject-region="true" style={{...viewport, position: 'absolute', overflow: 'hidden'}}>
    <AbsoluteFill data-mechanism-camera="true" style={{transform: `translate(${camera.x}%, ${camera.y}%) scale(${camera.zoom})`, transformOrigin: camera.origin}} data-framing={camera.framing}>
      {kind === 'comparison' ? <div style={{position: 'absolute', inset: 0, display: 'flex', flexDirection: layout.axis}}>
        {layout.comparison.map((box, i) => <div key={i} style={{...relative(box), position: 'absolute'}}>
          <Organ state={i === 0 ? 'normal' : 'diseased'} severity={i === 0 ? 0 : severity} lightBackground={light} cueProgress={cueProgress} visibleLabels={[]} />
        </div>)}
      </div> : <div style={{...relative(layout.subject), position: 'absolute'}}>
        <Organ state={kind === 'timelapse' ? 'diseased' : anatomy.state} severity={severity} emphasizeFlow={kind === 'process'} lightBackground={light} cueProgress={cueProgress} visibleLabels={[]} />
      </div>}
    </AbsoluteFill>
    {activeBeat?.labels?.length ? boxes.filter((_, index) => kind !== 'comparison' || index === 1).map((box, i) => {
      const view = ANATOMY_VIEW_BOXES[anatomy.subject];
      const scale = Math.min(box.width/view.width, box.height/view.height);
      const offsetX = box.left-viewport.left+(box.width-view.width*scale)/2;
      const offsetY = box.top-viewport.top+(box.height-view.height*scale)/2;
      const labels = Object.fromEntries(Object.entries(ANATOMY_LABELS[anatomy.subject]).map(([id, label]) => {
        const [ax, ay] = label.anchor;
        const px = offsetX+(ax-view.left)*scale, py = offsetY+(ay-view.top)*scale;
        // Labels stay in a fixed overlay while leader endpoints follow the moving artwork.
        const [ox, oy] = camera.origin.split(' ').map(n => parseFloat(n)/100);
        const x = ox*viewport.width+(px-ox*viewport.width)*camera.zoom+camera.x/100*viewport.width;
        const y = oy*viewport.height+(py-oy*viewport.height)*camera.zoom+camera.y/100*viewport.height;
        return [id, {...label, anchor: [(x-offsetX)/scale+view.left, (y-offsetY)/scale+view.top] as const}];
      }));
      return <svg key={i} data-beat-label-overlay="true" viewBox={`${view.left} ${view.top} ${view.width} ${view.height}`}
        style={{...relative(box), position: 'absolute', pointerEvents: 'none'}}>
        <DiagramAnnotations labels={labels} visibleLabels={activeBeat?.labels ?? []} />
      </svg>;
    }) : null}
    </div>
    {hasSteps ? <AuthoredStep scene={scene} frame={frame} box={{left: original.subject.left, top: original.subject.top,
      width: original.subject.width, height: 134}}/> : null}
    <MascotGuide scene={scene} continuation={transition?.mascotContinuation} transition={transition} />
    {shouldRenderCaptions(frameLayout) ? (
      <div data-mechanism-caption-band="true" style={{position: 'absolute', left: caption.left, bottom: caption.bottom,
        width: caption.width, height: caption.height, backgroundColor: CAPTION_BACKGROUND_COLOR, borderRadius: 16}} />
    ) : null}
    <Captions text={scene.narration} words={scene.words} durationInFrames={scene.duration_frames} />
    <ChapterBridgeBar bridge={env.bridge} />
  </AbsoluteFill>;
};
