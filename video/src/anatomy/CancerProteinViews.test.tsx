import React from 'react';
// @ts-expect-error @types/react-dom is not installed
import {renderToStaticMarkup} from 'react-dom/server';
import {describe,it,expect,vi} from 'vitest';
import * as Axis from './MuscleTumorAminoAcidBalance';
import * as Turnover from './MuscleProteinTurnover';
import * as Uptake from './TumorProteinUptake';
import * as Section from './MuscleWastingSection';
import * as EnergyProtein from './EnergyProteinMealBalance';
import * as DietGap from './RestrictiveDietGap';
import * as Workshop from './CachexiaWorkshopBalance';
import * as ScaleComp from './ScaleVsMuscleComposition';
import {
  R5_MECHANISM_COMPONENTS,
  R5_MECHANISM_CONTENT_BOXES,
  resolveScaleChainDiagram,
} from './registry';
let frame=0;
vi.mock('remotion',()=>({useCurrentFrame:()=>frame,useVideoConfig:()=>({fps:30})}));
describe('protein metabolism diagrams',()=>{
 it('keeps normal muscle intact and separates inflammation, withdrawal and wasting cues',()=>{
  expect(Axis.proteinGeometry('normal',1,0,30).loss).toBe(0);
  const inflamed=Axis.proteinGeometry('diseased',.8,0,30,{inflammation:1});
  expect(inflamed.inflammation).toBe(.8);expect(inflamed.loss).toBe(0);expect(inflamed.withdraw).toBe(0);
  const wasting=Axis.proteinGeometry('diseased',.8,0,30,{waste:1});
  expect(wasting.loss).toBe(.8);expect(wasting.inflammation).toBe(0);
  expect(Axis.proteinGeometry('diseased',2,0,30).loss).toBe(1);
 });
 it('keeps flow particles still across frames (FX2 1a) while keeping tissue loss qualitative and bounded',()=>{
  const a=Axis.proteinGeometry('diseased',.5,0,30),b=Axis.proteinGeometry('diseased',.5,90,30);
  expect(a.phase).toBe(b.phase);expect(a.loss).toBe(b.loss);
  expect(b.phase).toBeGreaterThanOrEqual(0);expect(b.phase).toBeLessThan(1);
 });
 it('renders distinct anatomical scales and moving processes without invented data',()=>{
  for(const [Component,view] of [[Axis.MuscleTumorAminoAcidBalance,'axis'],[Turnover.MuscleProteinTurnover,'muscle'],[Uptake.TumorProteinUptake,'tumor'],[Section.MuscleWastingSection,'section']] as const){
   frame=0;const first=renderToStaticMarkup(<Component state="diseased" severity={.7}/>);
   frame=90;const next=renderToStaticMarkup(<Component state="diseased" severity={.7}/>);
   expect(first).toContain(`data-view="${view}"`);expect(first).not.toMatch(/<linearGradient|<radialGradient|<filter/);
   expect(next).toBe(first); // FX2 1a: đứng yên giữa các khung khi cue không đổi
   if(view==='section')expect((first.match(/<circle/g)||[]).length).toBeGreaterThan(30);
   else expect(first).toContain('data-process-arrow');
  }
 });
 it('makes cross-sectional fibre area smaller only in the wasting state',()=>{
  const a=renderToStaticMarkup(<Section.MuscleWastingSection state="normal" severity={1}/>);
  const b=renderToStaticMarkup(<Section.MuscleWastingSection state="diseased" severity={1} cueProgress={{waste:1}}/>);
  expect(a).toContain('r="21"');expect(b).not.toContain('r="21"');
 });
 it('renders all 4 new R5 mechanism SVGs with >=75% viewBox coverage, cue motion, and no tumor-arrow on S14 workshop',()=>{
  for(const [id,Component] of Object.entries(R5_MECHANISM_COMPONENTS)){
   frame=0;const normal=renderToStaticMarkup(<Component state="normal" severity={0}/>);
   frame=45;const diseased=renderToStaticMarkup(<Component state="diseased" severity={0.7}/>);
   const [, w, h]=diseased.match(/viewBox="0 0 (\d+) (\d+)"/)!.map(Number);
   const box=R5_MECHANISM_CONTENT_BOXES[id as keyof typeof R5_MECHANISM_CONTENT_BOXES];
   expect(w).toBe(h);
   expect(box.width/w).toBeGreaterThanOrEqual(0.75);
   expect(box.height/h).toBeGreaterThanOrEqual(0.75);
   expect(diseased).not.toMatch(/<linearGradient|<radialGradient|<filter/);
   expect(diseased).not.toBe(normal);
  }
  const workshopHtml=renderToStaticMarkup(
   <Workshop.CachexiaWorkshopBalance
    state="diseased"
    severity={0.55}
    visibleLabels={['supply','workshop','teardown']}
   />
  );
  expect(workshopHtml).toContain('Ít vật liệu vào');
  expect(workshopHtml).toContain('Tăng tháo dỡ');
  expect(workshopHtml).not.toContain('Khối u');
  expect(workshopHtml).not.toContain('Máu');
  expect(workshopHtml).not.toContain('data-layer="tumor-uptake"');
  expect(resolveScaleChainDiagram('muscle_tumor_amino_acid_balance','cachexia_workshop_balance').Component)
   .toBe(Workshop.CachexiaWorkshopBalance);
  expect(resolveScaleChainDiagram('muscle_protein_turnover','energy_protein_meal_balance').Component)
   .toBe(EnergyProtein.EnergyProteinMealBalance);
  expect(resolveScaleChainDiagram('muscle_wasting_section','restrictive_diet_gap').Component)
   .toBe(DietGap.RestrictiveDietGap);
  expect(resolveScaleChainDiagram('muscle_wasting_section','scale_vs_muscle_composition').Component)
   .toBe(ScaleComp.ScaleVsMuscleComposition);

  // Screen-pixel font size check at 1920x1080 (ScaleChain stage diagramSize >= 824px -> >= 34px screen).
  const DIAGRAM_SIZE_16X9 = 824;
  for (const [Comp, labelIds] of [
   [EnergyProtein.EnergyProteinMealBalance, Object.keys(EnergyProtein.LABELS)],
   [DietGap.RestrictiveDietGap, Object.keys(DietGap.LABELS)],
   [Workshop.CachexiaWorkshopBalance, Object.keys(Workshop.LABELS)],
   [ScaleComp.ScaleVsMuscleComposition, Object.keys(ScaleComp.LABELS)],
  ] as const) {
   const markup = renderToStaticMarkup(
    <Comp state="diseased" severity={0.6} visibleLabels={labelIds} />
   );
   const [, , vbH] = markup.match(/viewBox="0 0 (\d+) (\d+)"/)!.map(Number);
   const fontSizes = [...markup.matchAll(/font-size="(\d+(?:\.\d+)?)"/g)].map((m) => Number(m[1]));
   expect(fontSizes.length).toBeGreaterThanOrEqual(labelIds.length);
   for (const svgFs of fontSizes) {
    const renderedPx = (svgFs * DIAGRAM_SIZE_16X9) / vbH;
    expect(renderedPx).toBeGreaterThanOrEqual(34);
   }
  }
 });
});
