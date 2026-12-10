export const LONG_SCENE_SECONDS = 8;
export const DRIFT_SEGMENT_SECONDS = 8;
export const DRIFT_MAX_SCALE = 1.08;
export const DRIFT_MAX_PAN_X_PCT = 1.5;
export const DRIFT_MAX_PAN_Y_PCT = 1.0;

/**
 * 3D.54: Split PresentationPage illustration drift parameters.
 * Smooth quadrature (90°-phase-shifted) pan+zoom keeps velocity gently non-zero
 * across turnarounds while staying strictly <= 12% zoom and clipping cleanly inside overflow:hidden.
 */
export const PRESENTATION_DRIFT_MIN_SECONDS = 6;
export const PRESENTATION_DRIFT_CYCLE_SECONDS = 10;
export const PRESENTATION_DRIFT_MIN_SCALE = 1.05;
export const PRESENTATION_DRIFT_MAX_SCALE = 1.10;
export const PRESENTATION_DRIFT_PAN_X_PCT = 2.4;
export const PRESENTATION_DRIFT_PAN_Y_PCT = 1.6;

export type SlowDriftState = {
  active: boolean;
  scale: number;
  translateX: number;
  translateY: number;
  transform: string | undefined;
};

/**
 * Continuous slow zoom/pan for long illustration scenes (>= 8s).
 * Reverses direction smoothly every ~8s (cosine ease-in-out) with no jump at segment boundaries.
 */
export const slowDriftTransform = (
  frame: number,
  durationFrames: number,
  fps = 30,
): SlowDriftState => {
  const minFrames = LONG_SCENE_SECONDS * fps;
  if (durationFrames < minFrames) {
    return {active: false, scale: 1, translateX: 0, translateY: 0, transform: undefined};
  }
  const segmentFrames = DRIFT_SEGMENT_SECONDS * fps;
  const clamped = Math.max(0, Math.min(frame, durationFrames));
  const segmentIndex = Math.floor(clamped / segmentFrames);
  const localProgress = (clamped % segmentFrames) / segmentFrames;
  const eased = 0.5 - 0.5 * Math.cos(Math.PI * localProgress);
  const factor = segmentIndex % 2 === 0 ? eased : 1 - eased;

  const scale = 1 + (DRIFT_MAX_SCALE - 1) * factor;
  const translateX = DRIFT_MAX_PAN_X_PCT * factor;
  const translateY = -DRIFT_MAX_PAN_Y_PCT * factor;
  return {
    active: true,
    scale,
    translateX,
    translateY,
    transform: `translate(${translateX.toFixed(3)}%, ${translateY.toFixed(3)}%) scale(${scale.toFixed(4)})`,
  };
};

/**
 * Continuous soft pan+zoom for split PresentationPage illustrations (>= 6s).
 * Phase-shifted X/Y/scale motion prevents dead-stop plateaus at reversals while
 * staying within [1.065, 1.115] scale (<= 12% zoom) so edges never pull away.
 */
export const presentationDriftTransform = (
  frame: number,
  durationFrames: number,
  fps = 30,
): SlowDriftState => {
  const minFrames = PRESENTATION_DRIFT_MIN_SECONDS * fps;
  if (durationFrames < minFrames) {
    return {active: false, scale: 1, translateX: 0, translateY: 0, transform: undefined};
  }
  const cycleFrames = PRESENTATION_DRIFT_CYCLE_SECONDS * fps;
  const clamped = Math.max(0, Math.min(frame, durationFrames));
  const theta = (2 * Math.PI * clamped) / cycleFrames;
  const translateX = PRESENTATION_DRIFT_PAN_X_PCT * Math.sin(theta);
  const translateY = -PRESENTATION_DRIFT_PAN_Y_PCT * Math.cos(theta);
  const scale =
    PRESENTATION_DRIFT_MIN_SCALE +
    (PRESENTATION_DRIFT_MAX_SCALE - PRESENTATION_DRIFT_MIN_SCALE) * (0.5 - 0.5 * Math.cos(theta));
  return {
    active: true,
    scale,
    translateX,
    translateY,
    transform: `translate(${translateX.toFixed(3)}%, ${translateY.toFixed(3)}%) scale(${scale.toFixed(4)})`,
  };
};
