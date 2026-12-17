import * as AltAstTissueDistributionModule from './AltAstTissueDistribution';
import * as HepaticFibrosisSectionModule from './HepaticFibrosisSection';
import * as HepaticToxicInjuryModule from './HepaticToxicInjury';
import * as HepaticSynthesisAndBileModule from './HepaticSynthesisAndBile';
import * as HepatocyteSinusoidUnitModule from './HepatocyteSinusoidUnit';
import * as IntestinalVitaminCAbsorptionModule from './IntestinalVitaminCAbsorption';
import * as ActivatedCharcoalAdsorptionModule from './ActivatedCharcoalAdsorption';
import * as SmallIntestinalEpitheliumAndCapillariesModule from './SmallIntestinalEpitheliumAndCapillaries';
import * as CalciumOxalateCrystalModule from './CalciumOxalateCrystal';
import * as VitaminCOxalatePathwayModule from './VitaminCOxalatePathway';
import * as VitaminCTransportModule from './VitaminCTransport';
import * as RenalTubuleOxalateModule from './RenalTubuleOxalate';
import * as MuscleWastingSectionModule from './MuscleWastingSection';
import * as TumorProteinUptakeModule from './TumorProteinUptake';
import * as MuscleProteinTurnoverModule from './MuscleProteinTurnover';
import * as MuscleTumorAminoAcidBalanceModule from './MuscleTumorAminoAcidBalance';
import * as EnergyProteinMealBalanceModule from './EnergyProteinMealBalance';
import * as RestrictiveDietGapModule from './RestrictiveDietGap';
import * as CachexiaWorkshopBalanceModule from './CachexiaWorkshopBalance';
import * as ScaleVsMuscleCompositionModule from './ScaleVsMuscleComposition';
import * as EsophagusTransverseImpactionModule from './EsophagusTransverseImpaction';
import * as EsophagusWallPenetrationModule from './EsophagusWallPenetration';
import * as SkinBarrierCrossSectionModule from './SkinBarrierCrossSection';
import * as MucosaExposureModule from './MucosaExposure';
import * as CD4HelperCellModule from './CD4HelperCell';
import * as HivReplicationStepsModule from './HivReplicationSteps';
import * as PepBlockStepsModule from './PepBlockSteps';
import * as HivExposureTimelineModule from './HivExposureTimeline';
import * as EsophagusFoodBolusModule from './EsophagusFoodBolus';
import * as EsophagusAorticArchModule from './EsophagusAorticArch';
import type React from 'react';
import type {Anatomy} from '../types';
import type {OrganProps} from './ArterySection';
import type {FocusRegion,DiagramLabels} from './annotations';
import library from './library.json';
import * as UrateFluidModule from './UrateFluid';
import * as InflammationSignalModule from './InflammationSignal';
import * as ArterySectionModule from './ArterySection';
import * as HepaticCellModule from './HepaticCell';
import * as LiverLobuleModule from './LiverLobule';
import * as LiverOrganModule from './LiverOrgan';
import * as HeartModule from './Heart';
import * as GoutFootOverviewModule from './GoutFootOverview';
import * as UrateCrystalCloseUpModule from './UrateCrystalCloseUp';
import * as UrateDepositionModule from './UrateDeposition';

export type AnatomySubject = Anatomy['subject'];
export const ANATOMY_SUBJECTS = Object.keys(library.components);
export const ANATOMY_CUE_ACTIONS: Record<AnatomySubject, readonly string[]> = {
  alt_ast_tissue_distribution: AltAstTissueDistributionModule.CUE_ACTIONS,
  hepatic_fibrosis_section: HepaticFibrosisSectionModule.CUE_ACTIONS,
  hepatic_toxic_injury: HepaticToxicInjuryModule.CUE_ACTIONS,
  hepatic_synthesis_and_bile: HepaticSynthesisAndBileModule.CUE_ACTIONS,
  hepatocyte_sinusoid_unit: HepatocyteSinusoidUnitModule.CUE_ACTIONS,
  intestinal_vitamin_c_absorption: IntestinalVitaminCAbsorptionModule.CUE_ACTIONS,
  activated_charcoal_adsorption: ActivatedCharcoalAdsorptionModule.CUE_ACTIONS,
  small_intestinal_epithelium_and_capillaries: SmallIntestinalEpitheliumAndCapillariesModule.CUE_ACTIONS,
  calcium_oxalate_crystal: CalciumOxalateCrystalModule.CUE_ACTIONS,
  vitamin_c_oxalate_pathway: VitaminCOxalatePathwayModule.CUE_ACTIONS,
  vitamin_c_transport: VitaminCTransportModule.CUE_ACTIONS,
  renal_tubule_oxalate: RenalTubuleOxalateModule.CUE_ACTIONS,
  skin_barrier_cross_section: SkinBarrierCrossSectionModule.CUE_ACTIONS,
  mucosa_exposure: MucosaExposureModule.CUE_ACTIONS,
  cd4_helper_cell: CD4HelperCellModule.CUE_ACTIONS,
  hiv_replication_steps: HivReplicationStepsModule.CUE_ACTIONS,
  pep_block_steps: PepBlockStepsModule.CUE_ACTIONS,
  hiv_exposure_timeline: HivExposureTimelineModule.CUE_ACTIONS,
  muscle_wasting_section: MuscleWastingSectionModule.CUE_ACTIONS,
  tumor_protein_uptake: TumorProteinUptakeModule.CUE_ACTIONS,
  muscle_protein_turnover: MuscleProteinTurnoverModule.CUE_ACTIONS,
  muscle_tumor_amino_acid_balance: MuscleTumorAminoAcidBalanceModule.CUE_ACTIONS,
  esophagus_transverse_impaction: EsophagusTransverseImpactionModule.CUE_ACTIONS,
  esophagus_wall_penetration: EsophagusWallPenetrationModule.CUE_ACTIONS,
  esophagus_food_bolus: EsophagusFoodBolusModule.CUE_ACTIONS,
  esophagus_aortic_arch_impaction: EsophagusAorticArchModule.CUE_ACTIONS,
  joint_fluid_urate_to_inflammation: UrateFluidModule.CUE_ACTIONS,
  immune_cell_alarm: InflammationSignalModule.CUE_ACTIONS,
  artery_cross_section: ArterySectionModule.CUE_ACTIONS,
  hepatic_cell_and_tissue_lipid_balance: HepaticCellModule.CUE_ACTIONS,
  liver_lobule: LiverLobuleModule.CUE_ACTIONS,
  liver_organ: LiverOrganModule.CUE_ACTIONS,
  heart: HeartModule.CUE_ACTIONS,
  gout_foot_overview: GoutFootOverviewModule.CUE_ACTIONS,
  urate_crystal_close_up: UrateCrystalCloseUpModule.CUE_ACTIONS,
  urate_deposition: UrateDepositionModule.CUE_ACTIONS,
};
export const ANATOMY_CONTENT_BOXES: Record<AnatomySubject, FocusRegion> = {
  alt_ast_tissue_distribution: AltAstTissueDistributionModule.CONTENT_BOX,
  hepatic_fibrosis_section: HepaticFibrosisSectionModule.CONTENT_BOX,
  hepatic_toxic_injury: HepaticToxicInjuryModule.CONTENT_BOX,
  hepatic_synthesis_and_bile: HepaticSynthesisAndBileModule.CONTENT_BOX,
  hepatocyte_sinusoid_unit: HepatocyteSinusoidUnitModule.CONTENT_BOX,
  intestinal_vitamin_c_absorption: IntestinalVitaminCAbsorptionModule.CONTENT_BOX,
  activated_charcoal_adsorption: ActivatedCharcoalAdsorptionModule.CONTENT_BOX,
  small_intestinal_epithelium_and_capillaries: SmallIntestinalEpitheliumAndCapillariesModule.CONTENT_BOX,
  calcium_oxalate_crystal: CalciumOxalateCrystalModule.CONTENT_BOX,
  vitamin_c_oxalate_pathway: VitaminCOxalatePathwayModule.CONTENT_BOX,
  vitamin_c_transport: VitaminCTransportModule.CONTENT_BOX,
  renal_tubule_oxalate: RenalTubuleOxalateModule.CONTENT_BOX,
  skin_barrier_cross_section: SkinBarrierCrossSectionModule.CONTENT_BOX,
  mucosa_exposure: MucosaExposureModule.CONTENT_BOX,
  cd4_helper_cell: CD4HelperCellModule.CONTENT_BOX,
  hiv_replication_steps: HivReplicationStepsModule.CONTENT_BOX,
  pep_block_steps: PepBlockStepsModule.CONTENT_BOX,
  hiv_exposure_timeline: HivExposureTimelineModule.CONTENT_BOX,
  muscle_wasting_section: MuscleWastingSectionModule.CONTENT_BOX,
  tumor_protein_uptake: TumorProteinUptakeModule.CONTENT_BOX,
  muscle_protein_turnover: MuscleProteinTurnoverModule.CONTENT_BOX,
  muscle_tumor_amino_acid_balance: MuscleTumorAminoAcidBalanceModule.CONTENT_BOX,
  esophagus_transverse_impaction: EsophagusTransverseImpactionModule.CONTENT_BOX,
  esophagus_wall_penetration: EsophagusWallPenetrationModule.CONTENT_BOX,
  esophagus_food_bolus: EsophagusFoodBolusModule.CONTENT_BOX,
  esophagus_aortic_arch_impaction: EsophagusAorticArchModule.CONTENT_BOX,
  joint_fluid_urate_to_inflammation: UrateFluidModule.CONTENT_BOX,
  immune_cell_alarm: InflammationSignalModule.CONTENT_BOX,
  artery_cross_section: ArterySectionModule.CONTENT_BOX,
  hepatic_cell_and_tissue_lipid_balance: HepaticCellModule.CONTENT_BOX,
  liver_lobule: LiverLobuleModule.CONTENT_BOX,
  liver_organ: LiverOrganModule.CONTENT_BOX,
  heart: HeartModule.CONTENT_BOX,
  gout_foot_overview: GoutFootOverviewModule.CONTENT_BOX,
  urate_crystal_close_up: UrateCrystalCloseUpModule.CONTENT_BOX,
  urate_deposition: UrateDepositionModule.CONTENT_BOX,
};
export const ANATOMY_FOCUS_REGIONS: Record<AnatomySubject, Record<string, FocusRegion>> = {
  alt_ast_tissue_distribution: AltAstTissueDistributionModule.FOCUS_REGIONS,
  hepatic_fibrosis_section: HepaticFibrosisSectionModule.FOCUS_REGIONS,
  hepatic_toxic_injury: HepaticToxicInjuryModule.FOCUS_REGIONS,
  hepatic_synthesis_and_bile: HepaticSynthesisAndBileModule.FOCUS_REGIONS,
  hepatocyte_sinusoid_unit: HepatocyteSinusoidUnitModule.FOCUS_REGIONS,
  intestinal_vitamin_c_absorption: IntestinalVitaminCAbsorptionModule.FOCUS_REGIONS,
  activated_charcoal_adsorption: ActivatedCharcoalAdsorptionModule.FOCUS_REGIONS,
  small_intestinal_epithelium_and_capillaries: SmallIntestinalEpitheliumAndCapillariesModule.FOCUS_REGIONS,
  calcium_oxalate_crystal: CalciumOxalateCrystalModule.FOCUS_REGIONS,
  vitamin_c_oxalate_pathway: VitaminCOxalatePathwayModule.FOCUS_REGIONS,
  vitamin_c_transport: VitaminCTransportModule.FOCUS_REGIONS,
  renal_tubule_oxalate: RenalTubuleOxalateModule.FOCUS_REGIONS,
  skin_barrier_cross_section: SkinBarrierCrossSectionModule.FOCUS_REGIONS,
  mucosa_exposure: MucosaExposureModule.FOCUS_REGIONS,
  cd4_helper_cell: CD4HelperCellModule.FOCUS_REGIONS,
  hiv_replication_steps: HivReplicationStepsModule.FOCUS_REGIONS,
  pep_block_steps: PepBlockStepsModule.FOCUS_REGIONS,
  hiv_exposure_timeline: HivExposureTimelineModule.FOCUS_REGIONS,
  muscle_wasting_section: MuscleWastingSectionModule.FOCUS_REGIONS,
  tumor_protein_uptake: TumorProteinUptakeModule.FOCUS_REGIONS,
  muscle_protein_turnover: MuscleProteinTurnoverModule.FOCUS_REGIONS,
  muscle_tumor_amino_acid_balance: MuscleTumorAminoAcidBalanceModule.FOCUS_REGIONS,
  esophagus_transverse_impaction: EsophagusTransverseImpactionModule.FOCUS_REGIONS,
  esophagus_wall_penetration: EsophagusWallPenetrationModule.FOCUS_REGIONS,
  esophagus_food_bolus: EsophagusFoodBolusModule.FOCUS_REGIONS,
  esophagus_aortic_arch_impaction: EsophagusAorticArchModule.FOCUS_REGIONS,
  joint_fluid_urate_to_inflammation: UrateFluidModule.FOCUS_REGIONS,
  immune_cell_alarm: InflammationSignalModule.FOCUS_REGIONS,
  artery_cross_section: ArterySectionModule.FOCUS_REGIONS,
  hepatic_cell_and_tissue_lipid_balance: HepaticCellModule.FOCUS_REGIONS,
  liver_lobule: LiverLobuleModule.FOCUS_REGIONS,
  liver_organ: LiverOrganModule.FOCUS_REGIONS,
  heart: HeartModule.FOCUS_REGIONS,
  gout_foot_overview: GoutFootOverviewModule.FOCUS_REGIONS,
  urate_crystal_close_up: UrateCrystalCloseUpModule.FOCUS_REGIONS,
  urate_deposition: UrateDepositionModule.FOCUS_REGIONS,
};
export const ANATOMY_LABELS: Record<AnatomySubject, DiagramLabels> = {
  alt_ast_tissue_distribution: AltAstTissueDistributionModule.LABELS,
  hepatic_fibrosis_section: HepaticFibrosisSectionModule.LABELS,
  hepatic_toxic_injury: HepaticToxicInjuryModule.LABELS,
  hepatic_synthesis_and_bile: HepaticSynthesisAndBileModule.LABELS,
  hepatocyte_sinusoid_unit: HepatocyteSinusoidUnitModule.LABELS,
  intestinal_vitamin_c_absorption: IntestinalVitaminCAbsorptionModule.LABELS,
  activated_charcoal_adsorption: ActivatedCharcoalAdsorptionModule.LABELS,
  small_intestinal_epithelium_and_capillaries: SmallIntestinalEpitheliumAndCapillariesModule.LABELS,
  calcium_oxalate_crystal: CalciumOxalateCrystalModule.LABELS,
  vitamin_c_oxalate_pathway: VitaminCOxalatePathwayModule.LABELS,
  vitamin_c_transport: VitaminCTransportModule.LABELS,
  renal_tubule_oxalate: RenalTubuleOxalateModule.LABELS,
  skin_barrier_cross_section: SkinBarrierCrossSectionModule.LABELS,
  mucosa_exposure: MucosaExposureModule.LABELS,
  cd4_helper_cell: CD4HelperCellModule.LABELS,
  hiv_replication_steps: HivReplicationStepsModule.LABELS,
  pep_block_steps: PepBlockStepsModule.LABELS,
  hiv_exposure_timeline: HivExposureTimelineModule.LABELS,
  muscle_wasting_section: MuscleWastingSectionModule.LABELS,
  tumor_protein_uptake: TumorProteinUptakeModule.LABELS,
  muscle_protein_turnover: MuscleProteinTurnoverModule.LABELS,
  muscle_tumor_amino_acid_balance: MuscleTumorAminoAcidBalanceModule.LABELS,
  esophagus_transverse_impaction: EsophagusTransverseImpactionModule.LABELS,
  esophagus_wall_penetration: EsophagusWallPenetrationModule.LABELS,
  esophagus_food_bolus: EsophagusFoodBolusModule.LABELS,
  esophagus_aortic_arch_impaction: EsophagusAorticArchModule.LABELS,
  joint_fluid_urate_to_inflammation: UrateFluidModule.LABELS,
  immune_cell_alarm: InflammationSignalModule.LABELS,
  artery_cross_section: ArterySectionModule.LABELS,
  hepatic_cell_and_tissue_lipid_balance: HepaticCellModule.LABELS,
  liver_lobule: LiverLobuleModule.LABELS,
  liver_organ: LiverOrganModule.LABELS,
  heart: HeartModule.LABELS,
  gout_foot_overview: GoutFootOverviewModule.LABELS,
  urate_crystal_close_up: UrateCrystalCloseUpModule.LABELS,
  urate_deposition: UrateDepositionModule.LABELS,
};
export const ANATOMY_COMPONENTS: Record<AnatomySubject, React.FC<OrganProps>> = {
  alt_ast_tissue_distribution: AltAstTissueDistributionModule.AltAstTissueDistribution,
  hepatic_fibrosis_section: HepaticFibrosisSectionModule.HepaticFibrosisSection,
  hepatic_toxic_injury: HepaticToxicInjuryModule.HepaticToxicInjury,
  hepatic_synthesis_and_bile: HepaticSynthesisAndBileModule.HepaticSynthesisAndBile,
  hepatocyte_sinusoid_unit: HepatocyteSinusoidUnitModule.HepatocyteSinusoidUnit,
  intestinal_vitamin_c_absorption: IntestinalVitaminCAbsorptionModule.IntestinalVitaminCAbsorption,
  activated_charcoal_adsorption: ActivatedCharcoalAdsorptionModule.ActivatedCharcoalAdsorption,
  small_intestinal_epithelium_and_capillaries: SmallIntestinalEpitheliumAndCapillariesModule.SmallIntestinalEpitheliumAndCapillaries,
  calcium_oxalate_crystal: CalciumOxalateCrystalModule.CalciumOxalateCrystal,
  vitamin_c_oxalate_pathway: VitaminCOxalatePathwayModule.VitaminCOxalatePathway,
  vitamin_c_transport: VitaminCTransportModule.VitaminCTransport,
  renal_tubule_oxalate: RenalTubuleOxalateModule.RenalTubuleOxalate,
  skin_barrier_cross_section: SkinBarrierCrossSectionModule.SkinBarrierCrossSection,
  mucosa_exposure: MucosaExposureModule.MucosaExposure,
  cd4_helper_cell: CD4HelperCellModule.CD4HelperCell,
  hiv_replication_steps: HivReplicationStepsModule.HivReplicationSteps,
  pep_block_steps: PepBlockStepsModule.PepBlockSteps,
  hiv_exposure_timeline: HivExposureTimelineModule.HivExposureTimeline,
  muscle_wasting_section: MuscleWastingSectionModule.MuscleWastingSection,
  tumor_protein_uptake: TumorProteinUptakeModule.TumorProteinUptake,
  muscle_protein_turnover: MuscleProteinTurnoverModule.MuscleProteinTurnover,
  muscle_tumor_amino_acid_balance: MuscleTumorAminoAcidBalanceModule.MuscleTumorAminoAcidBalance,
  esophagus_transverse_impaction: EsophagusTransverseImpactionModule.EsophagusTransverseImpaction,
  esophagus_wall_penetration: EsophagusWallPenetrationModule.EsophagusWallPenetration,
  esophagus_food_bolus: EsophagusFoodBolusModule.EsophagusFoodBolus,
  esophagus_aortic_arch_impaction: EsophagusAorticArchModule.EsophagusAorticArch,
  joint_fluid_urate_to_inflammation: UrateFluidModule.UrateFluid,
  immune_cell_alarm: InflammationSignalModule.InflammationSignal,
  artery_cross_section: ArterySectionModule.ArterySection,
  hepatic_cell_and_tissue_lipid_balance: HepaticCellModule.HepaticCell,
  liver_lobule: LiverLobuleModule.LiverLobule,
  liver_organ: LiverOrganModule.LiverOrgan,
  heart: HeartModule.Heart,
  gout_foot_overview: GoutFootOverviewModule.GoutFootOverview,
  urate_crystal_close_up: UrateCrystalCloseUpModule.UrateCrystalCloseUp,
  urate_deposition: UrateDepositionModule.UrateDeposition,
};
export const ANATOMY_VIEW_BOXES: Record<AnatomySubject, FocusRegion> = {
  alt_ast_tissue_distribution: {left:0,top:0,width:560,height:560},
  hepatocyte_sinusoid_unit: {left:0,top:0,width:560,height:560},
  hepatic_synthesis_and_bile: {left:0,top:0,width:560,height:560},
  hepatic_toxic_injury: {left:0,top:0,width:560,height:560},
  hepatic_fibrosis_section: {left:0,top:0,width:560,height:560},
  intestinal_vitamin_c_absorption: {left:0,top:0,width:560,height:560},
  activated_charcoal_adsorption: {left:0,top:0,width:560,height:560},
  small_intestinal_epithelium_and_capillaries: {left:0,top:0,width:560,height:560},
  calcium_oxalate_crystal: {left:0,top:0,width:560,height:560},
  vitamin_c_oxalate_pathway: {left:0,top:0,width:560,height:560},
  vitamin_c_transport: {left:0,top:0,width:560,height:560},
  renal_tubule_oxalate: {left:0,top:0,width:560,height:560},
  skin_barrier_cross_section: SkinBarrierCrossSectionModule.FOCUS_REGIONS.overview,
  mucosa_exposure: MucosaExposureModule.FOCUS_REGIONS.overview,
  cd4_helper_cell: CD4HelperCellModule.FOCUS_REGIONS.overview,
  hiv_replication_steps: HivReplicationStepsModule.FOCUS_REGIONS.overview,
  pep_block_steps: PepBlockStepsModule.FOCUS_REGIONS.overview,
  hiv_exposure_timeline: HivExposureTimelineModule.FOCUS_REGIONS.overview,
  muscle_wasting_section: {left:0,top:0,width:560,height:560},
  tumor_protein_uptake: {left:0,top:0,width:560,height:560},
  muscle_protein_turnover: {left:0,top:0,width:560,height:560},
  muscle_tumor_amino_acid_balance: {left:0,top:0,width:560,height:560},
  esophagus_transverse_impaction: {left:0,top:0,width:560,height:560},
  esophagus_wall_penetration: {left:0,top:0,width:560,height:560},
  esophagus_food_bolus: {left:0,top:0,width:560,height:560},
  esophagus_aortic_arch_impaction: {left:0,top:0,width:560,height:560},
  joint_fluid_urate_to_inflammation: {left:0,top:0,width:560,height:560},
  immune_cell_alarm: {left:0,top:0,width:560,height:560},
  artery_cross_section: {left:0,top:0,width:560,height:560},
  hepatic_cell_and_tissue_lipid_balance: {left:0,top:0,width:560,height:560},
  liver_lobule: {left:0,top:0,width:560,height:560},
  liver_organ: {left:0,top:0,width:560,height:560},
  heart: {left:80,top:10,width:520,height:520},
  gout_foot_overview: {left:0,top:0,width:560,height:560},
  urate_crystal_close_up: {left:0,top:0,width:560,height:560},
  urate_deposition: {left:0,top:0,width:560,height:560},
};

export type AnatomyScaleTier = 'organ' | 'tissue' | 'cell' | 'molecule';
export type AnatomyStateOption = 'normal' | 'diseased';

export type AnatomyRegistryEntry = {
  readonly id: AnatomySubject;
  readonly scaleLevel: AnatomyScaleTier;
  readonly supportedStates: readonly AnatomyStateOption[];
  readonly source: 'PYH code-drawn';
  readonly reviewedByDoctor: boolean;
};

const entry = (
  id: AnatomySubject,
  scaleLevel: AnatomyScaleTier,
  supportedStates: readonly AnatomyStateOption[] = ['normal', 'diseased'],
): AnatomyRegistryEntry => ({
  id,
  scaleLevel,
  supportedStates,
  source: 'PYH code-drawn',
  reviewedByDoctor: false,
});

/** Canonical subject registry for MechanismScene and Scale Zoom. */
export const ANATOMY_REGISTRY: Readonly<Record<AnatomySubject, AnatomyRegistryEntry>> = {
  liver_organ: entry('liver_organ', 'organ'),
  heart: entry('heart', 'organ'),
  gout_foot_overview: entry('gout_foot_overview', 'organ'),
  alt_ast_tissue_distribution: entry('alt_ast_tissue_distribution', 'organ'),
  esophagus_aortic_arch_impaction: entry('esophagus_aortic_arch_impaction', 'organ'),
  esophagus_food_bolus: entry('esophagus_food_bolus', 'organ'),
  esophagus_transverse_impaction: entry('esophagus_transverse_impaction', 'organ'),
  hiv_exposure_timeline: entry('hiv_exposure_timeline', 'organ'),

  liver_lobule: entry('liver_lobule', 'tissue'),
  artery_cross_section: entry('artery_cross_section', 'tissue'),
  hepatic_fibrosis_section: entry('hepatic_fibrosis_section', 'tissue'),
  muscle_wasting_section: entry('muscle_wasting_section', 'tissue'),
  esophagus_wall_penetration: entry('esophagus_wall_penetration', 'tissue'),
  intestinal_vitamin_c_absorption: entry('intestinal_vitamin_c_absorption', 'tissue'),
  activated_charcoal_adsorption: entry('activated_charcoal_adsorption', 'tissue'),
  small_intestinal_epithelium_and_capillaries: entry('small_intestinal_epithelium_and_capillaries', 'tissue'),
  renal_tubule_oxalate: entry('renal_tubule_oxalate', 'tissue'),
  skin_barrier_cross_section: entry('skin_barrier_cross_section', 'tissue'),
  mucosa_exposure: entry('mucosa_exposure', 'tissue'),

  hepatocyte_sinusoid_unit: entry('hepatocyte_sinusoid_unit', 'cell'),
  hepatic_toxic_injury: entry('hepatic_toxic_injury', 'cell'),
  hepatic_synthesis_and_bile: entry('hepatic_synthesis_and_bile', 'cell'),
  hepatic_cell_and_tissue_lipid_balance: entry('hepatic_cell_and_tissue_lipid_balance', 'cell'),
  immune_cell_alarm: entry('immune_cell_alarm', 'cell'),
  cd4_helper_cell: entry('cd4_helper_cell', 'cell'),
  hiv_replication_steps: entry('hiv_replication_steps', 'cell'),
  pep_block_steps: entry('pep_block_steps', 'cell'),
  tumor_protein_uptake: entry('tumor_protein_uptake', 'cell'),
  muscle_protein_turnover: entry('muscle_protein_turnover', 'cell'),
  muscle_tumor_amino_acid_balance: entry('muscle_tumor_amino_acid_balance', 'cell'),
  vitamin_c_transport: entry('vitamin_c_transport', 'cell'),
  joint_fluid_urate_to_inflammation: entry('joint_fluid_urate_to_inflammation', 'cell'),

  calcium_oxalate_crystal: entry('calcium_oxalate_crystal', 'molecule'),
  vitamin_c_oxalate_pathway: entry('vitamin_c_oxalate_pathway', 'molecule'),
  urate_crystal_close_up: entry('urate_crystal_close_up', 'molecule'),
  urate_deposition: entry('urate_deposition', 'molecule'),
};

export type R5MechanismDiagramId =
  | 'energy_protein_meal_balance'
  | 'restrictive_diet_gap'
  | 'cachexia_workshop_balance'
  | 'scale_vs_muscle_composition';

export const R5_MECHANISM_COMPONENTS: Readonly<Record<R5MechanismDiagramId, React.FC<OrganProps>>> = {
  energy_protein_meal_balance: EnergyProteinMealBalanceModule.EnergyProteinMealBalance,
  restrictive_diet_gap: RestrictiveDietGapModule.RestrictiveDietGap,
  cachexia_workshop_balance: CachexiaWorkshopBalanceModule.CachexiaWorkshopBalance,
  scale_vs_muscle_composition: ScaleVsMuscleCompositionModule.ScaleVsMuscleComposition,
};

export const R5_MECHANISM_CUE_ACTIONS: Readonly<Record<R5MechanismDiagramId, readonly string[]>> = {
  energy_protein_meal_balance: EnergyProteinMealBalanceModule.CUE_ACTIONS,
  restrictive_diet_gap: RestrictiveDietGapModule.CUE_ACTIONS,
  cachexia_workshop_balance: CachexiaWorkshopBalanceModule.CUE_ACTIONS,
  scale_vs_muscle_composition: ScaleVsMuscleCompositionModule.CUE_ACTIONS,
};

export const R5_MECHANISM_LABELS: Readonly<Record<R5MechanismDiagramId, DiagramLabels>> = {
  energy_protein_meal_balance: EnergyProteinMealBalanceModule.LABELS,
  restrictive_diet_gap: RestrictiveDietGapModule.LABELS,
  cachexia_workshop_balance: CachexiaWorkshopBalanceModule.LABELS,
  scale_vs_muscle_composition: ScaleVsMuscleCompositionModule.LABELS,
};

export const R5_MECHANISM_CONTENT_BOXES: Readonly<Record<R5MechanismDiagramId, FocusRegion>> = {
  energy_protein_meal_balance: EnergyProteinMealBalanceModule.CONTENT_BOX,
  restrictive_diet_gap: RestrictiveDietGapModule.CONTENT_BOX,
  cachexia_workshop_balance: CachexiaWorkshopBalanceModule.CONTENT_BOX,
  scale_vs_muscle_composition: ScaleVsMuscleCompositionModule.CONTENT_BOX,
};

export const R5_MECHANISM_FOCUS_REGIONS: Readonly<Record<R5MechanismDiagramId, Record<string, FocusRegion>>> = {
  energy_protein_meal_balance: EnergyProteinMealBalanceModule.FOCUS_REGIONS,
  restrictive_diet_gap: RestrictiveDietGapModule.FOCUS_REGIONS,
  cachexia_workshop_balance: CachexiaWorkshopBalanceModule.FOCUS_REGIONS,
  scale_vs_muscle_composition: ScaleVsMuscleCompositionModule.FOCUS_REGIONS,
};

export const resolveScaleChainDiagram = (
  subject: AnatomySubject,
  diagramId?: R5MechanismDiagramId | null,
): {
  id: string;
  Component: React.FC<OrganProps>;
  cueActions: readonly string[];
  labels: DiagramLabels;
} => {
  if (diagramId && Object.prototype.hasOwnProperty.call(R5_MECHANISM_COMPONENTS, diagramId)) {
    return {
      id: diagramId,
      Component: R5_MECHANISM_COMPONENTS[diagramId],
      cueActions: R5_MECHANISM_CUE_ACTIONS[diagramId],
      labels: R5_MECHANISM_LABELS[diagramId],
    };
  }
  return {
    id: subject,
    Component: ANATOMY_COMPONENTS[subject],
    cueActions: ANATOMY_CUE_ACTIONS[subject] ?? [],
    labels: ANATOMY_LABELS[subject] ?? {},
  };
};
