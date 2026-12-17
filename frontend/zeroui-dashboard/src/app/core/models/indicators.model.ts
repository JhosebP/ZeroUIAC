import { AdaptationWeights } from './adaptation-state.model';

export interface Fatigue {
  level: 'low' | 'medium' | 'high' | 'unavailable';
  score: number | null;
  coverage: 'partial' | 'full' | 'unavailable' | 'unknown';
  components: Partial<Record<'voice_error'|'movement'|'duration'|'switching'|'action_interval', number>>;
}
export interface Device {
  device: 'camera' | 'microphone';
  required: boolean; authorized: boolean; available: boolean | null;
  state: string; capture_observed: boolean; interaction_suspended: boolean;
  withdrawn: boolean; release_unknown: boolean;
}
export interface Configuration {
  factors: {head_sensitivity_factor: number; limb_sensitivity_factor: number};
  weights: AdaptationWeights;
}
export interface Safety {
  enabled: boolean; effective: boolean; blocked: boolean; policy_configured: boolean;
  state: 'waiting' | 'disabled' | 'policy_pending' | 'provisional' | 'restore_error' | 'unavailable';
  provisional_action: string | null; last: string | null;
  base_x: number; base_y: number;
  confirmed: Configuration | null; applied: Configuration | null;
}
