import React from 'react';
import {AbsoluteFill, interpolate, useCurrentFrame} from 'remotion';
import {brand} from '../anatomy/palette';
import {FONT_FAMILY} from '../fonts';
import {useLayout} from '../layout';
import {computeSceneEnvelope, type SceneTransitionProps} from '../motion/sceneEnvelope';
import type {Scene} from '../types';

export const OUTRO_LINE_HEIGHT = 1.35;
const OUTRO_GLYPH_EM = 0.62;
const MIN_OUTRO_FONT_SIZE = 16;

export const estimateOutroTextHeight = (text: string, width: number, fontSize: number): number => {
  const maxCharsPerLine = Math.max(1, Math.floor(width / (fontSize * OUTRO_GLYPH_EM)));
  const words = text.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return fontSize * OUTRO_LINE_HEIGHT;
  let lines = 1;
  let currentLineChars = 0;
  for (const word of words) {
    const wordLen = Array.from(word).length;
    if (currentLineChars === 0) {
      if (wordLen > maxCharsPerLine) {
        lines += Math.ceil(wordLen / maxCharsPerLine) - 1;
        currentLineChars = wordLen % maxCharsPerLine || maxCharsPerLine;
      } else {
        currentLineChars = wordLen;
      }
    } else if (currentLineChars + 1 + wordLen <= maxCharsPerLine) {
      currentLineChars += 1 + wordLen;
    } else {
      lines += 1;
      if (wordLen > maxCharsPerLine) {
        lines += Math.ceil(wordLen / maxCharsPerLine) - 1;
        currentLineChars = wordLen % maxCharsPerLine || maxCharsPerLine;
      } else {
        currentLineChars = wordLen;
      }
    }
  }
  return lines * fontSize * OUTRO_LINE_HEIGHT;
};

export const outroFontSize = (text: string, width: number, height: number, preferred: number): number => {
  for (let size = preferred; size >= MIN_OUTRO_FONT_SIZE; size -= 1) {
    if (estimateOutroTextHeight(text, width, size) <= height) return size;
  }
  return MIN_OUTRO_FONT_SIZE;
};

export const DEFAULT_OUTRO_CREDITS =
  'Hình giải phẫu: NIAID NIH BioArt (PD) · Servier Medical Art · DBCLS · Reactome (CC BY 4.0)';

const resolveDeclaredOutroCredit = (scene: Scene, frame: number): string | null => {
  const seen = new Set<string>();
  const texts: string[] = [];
  for (const shot of scene.resolved_shots ?? []) {
    const inShot = frame >= shot.start_frame && frame < shot.end_frame;
    if (!inShot) continue;
    for (const win of shot.text_windows) {
      if (win.kind !== 'credit') continue;
      const inWindow = shot.component === 'CreditCard' || (frame >= win.start_frame && frame < win.end_frame);
      if (!inWindow) continue;
      const cleaned = win.text.replace(/\s+/g, ' ').trim();
      if (cleaned && !seen.has(cleaned)) {
        seen.add(cleaned);
        texts.push(cleaned);
      }
    }
  }
  return texts.length > 0 ? texts.join(' · ') : null;
};

export const OutroScene: React.FC<{scene: Scene; transition?: SceneTransitionProps}> = ({scene, transition}) => {
  const frame = useCurrentFrame();
  const layout = useLayout();
  const isLandscape = layout.frame.width >= layout.frame.height;
  const baseOpacity = interpolate(frame, [0, 12], [0, 1], {extrapolateRight: 'clamp'});
  const env = computeSceneEnvelope(frame, transition);
  const envelopeOpacity = transition && transition.durationFrames >= 45 ? env.opacity : baseOpacity;
  const envelopeTransform = transition && transition.durationFrames >= 45 ? env.transform : undefined;
  const declaredCredit = resolveDeclaredOutroCredit(scene, frame);
  if (isLandscape) {
    const brandBox = layout.assets.outroBrand;
    const accentWidth = 180;
    return (
      <AbsoluteFill data-outro-landscape="true" style={{backgroundColor: '#FFFDF7', opacity: envelopeOpacity, transform: envelopeTransform}}>
        <div
          data-outro-accent="true"
          style={{
            position: 'absolute',
            left: Math.round(brandBox.left + (brandBox.width - accentWidth) / 2),
            top: brandBox.top + brandBox.height + 36,
            width: accentWidth,
            height: 6,
            borderRadius: 3,
            backgroundColor: brand.teal,
            opacity: baseOpacity,
          }}
        />
        <div
          data-outro-credits="true"
          style={{
            position: 'absolute',
            left: 120,
            right: 120,
            bottom: 36,
            textAlign: 'center',
            fontFamily: FONT_FAMILY,
            fontSize: 18,
            fontWeight: 600,
            color: brand.charcoal,
            opacity: baseOpacity * 0.78,
          }}
        >
          {declaredCredit ?? DEFAULT_OUTRO_CREDITS}
        </div>
      </AbsoluteFill>
    );
  }
  const t = layout.outroText;
  const fontSize = outroFontSize(scene.narration, t.width, t.height, t.fontSize);
  return (
    <AbsoluteFill style={{backgroundColor: '#FFFDF7', opacity: envelopeOpacity, transform: envelopeTransform}}>
      <div
        data-outro-text="true"
        style={{
          position: 'absolute',
          top: t.top,
          left: t.left,
          width: t.width,
          height: t.height,
          boxSizing: 'border-box',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          overflow: 'hidden',
          overflowWrap: 'anywhere',
          fontFamily: FONT_FAMILY,
          textAlign: 'center',
          fontSize,
          lineHeight: OUTRO_LINE_HEIGHT,
          color: '#202124',
          opacity: baseOpacity,
        }}
      >
        <span>{scene.narration}</span>
      </div>
    </AbsoluteFill>
  );
};
