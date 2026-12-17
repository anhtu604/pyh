import {RenderInputSchema} from '../types';
import {checkR5Scene, checkSceneRenderCapabilities} from './componentRules';

export type ValidationIssue = {
  file: string;
  path: string;
  scene_id: string | null;
  shot_id: string | null;
  clip_id: string | null;
  code: string;
  message: string;
};

export type ValidationResult = {
  ok: boolean;
  issues: ValidationIssue[];
};

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const extractClipId = (raw: unknown): string | null => {
  if (!isRecord(raw)) return null;
  const clipId = raw.clip_id;
  return typeof clipId === 'string' && clipId.trim().length > 0 ? clipId.trim() : null;
};

const extractLocationFromRaw = (
  raw: unknown,
  issuePath: readonly PropertyKey[],
): {scene_id: string | null; shot_id: string | null} => {
  if (!isRecord(raw) || issuePath[0] !== 'scenes' || typeof issuePath[1] !== 'number') {
    return {scene_id: null, shot_id: null};
  }
  const scenes = raw.scenes;
  if (!Array.isArray(scenes)) {
    return {scene_id: null, shot_id: null};
  }
  const rawScene = scenes[issuePath[1]];
  if (!isRecord(rawScene)) {
    return {scene_id: null, shot_id: null};
  }
  const sceneId = typeof rawScene.id === 'string' && rawScene.id.trim() ? rawScene.id : null;
  const shotKey = issuePath[2];
  if (
    (shotKey === 'resolved_shots' || shotKey === 'shots') &&
    typeof issuePath[3] === 'number'
  ) {
    const rawShots = rawScene[shotKey];
    if (Array.isArray(rawShots)) {
      const rawShot = rawShots[issuePath[3]];
      if (isRecord(rawShot) && typeof rawShot.id === 'string' && rawShot.id.trim()) {
        return {scene_id: sceneId, shot_id: rawShot.id};
      }
    }
  }
  return {scene_id: sceneId, shot_id: null};
};

export const validateRenderInput = (json: unknown, file: string): ValidationResult => {
  const clipId = extractClipId(json);
  const parsed = RenderInputSchema.safeParse(json);

  if (!parsed.success) {
    const issues: ValidationIssue[] = parsed.error.issues.map((issue) => {
      const {scene_id, shot_id} = extractLocationFromRaw(json, issue.path);
      return {
        file,
        path: issue.path.map(String).join('.'),
        scene_id,
        shot_id,
        clip_id: clipId,
        code: `zod.${issue.code}`,
        message: issue.message,
      };
    });
    return {ok: false, issues};
  }

  const issues: ValidationIssue[] = [];
  const data = parsed.data;

  data.scenes.forEach((scene, sceneIdx) => {
    const shotIndexById = new Map<string, number>();
    (scene.resolved_shots ?? []).forEach((shot, shotIdx) => {
      if (!shotIndexById.has(shot.id)) {
        shotIndexById.set(shot.id, shotIdx);
      }
    });

    const pushRuleIssues = (ruleIssues: ReturnType<typeof checkSceneRenderCapabilities>): void => {
      for (const ruleIssue of ruleIssues) {
        const shotIdx = ruleIssue.shot_id ? shotIndexById.get(ruleIssue.shot_id) : undefined;
        issues.push({
          file,
          path:
            shotIdx !== undefined
              ? `scenes.${sceneIdx}.resolved_shots.${shotIdx}`
              : `scenes.${sceneIdx}`,
          scene_id: ruleIssue.scene_id || null,
          shot_id: ruleIssue.shot_id || null,
          clip_id: clipId,
          code: ruleIssue.code,
          message: ruleIssue.message,
        });
      }
    };

    if (data.quality_profile === 'r5_v1' && scene.visual !== 'anatomy_3d') {
      pushRuleIssues(checkR5Scene(scene, data.r5_assets));
    }
    pushRuleIssues(
      checkSceneRenderCapabilities(scene, data.format_profile, data.quality_profile),
    );
  });

  return {ok: issues.length === 0, issues};
};
