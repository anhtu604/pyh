import React from 'react';
import type {OrganProps} from './ArterySection';
import {EsophagusDiagram} from './EsophagusDiagram';
import type {DiagramLabels} from './annotations';
export const CONTENT_BOX = {left: 30, top: 30, width: 500, height: 500};
export const CUE_ACTIONS: readonly string[] = ['swallow', 'press', 'penetrate', 'swell'];
export const FOCUS_REGIONS = {"overview": {"left": 0, "top": 0, "width": 560, "height": 560}, "detail": {"left": 115, "top": 150, "width": 330, "height": 330}};
export const LABELS: DiagramLabels = {
  tube: {text: 'Thực quản', region: 'detail', x: 28, y: 12, width: 226, height: 36, anchor: [210, 330], target: 'tube', targetBox: {left: 36, top: 36, width: 240, height: 488}},
  arch: {text: 'Cung động mạch chủ', region: 'detail', x: 306, y: 12, width: 226, height: 36, anchor: [404, 126], target: 'arch', targetBox: {left: 244, top: 96, width: 308, height: 414}},
  narrow: {text: 'Chỗ hẹp', region: 'detail', x: 28, y: 512, width: 226, height: 36, anchor: [216, 250], target: 'narrow', targetBox: {left: 166, top: 112, width: 76, height: 316}},
};
// esophagus-aortic-arch: original flat diagram; process timing is illustrative, never a clinical scale.
export const EsophagusAorticArch: React.FC<OrganProps> = (props) => <EsophagusDiagram {...props} view="overview" labels={LABELS}/>;
