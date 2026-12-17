import { Channel } from './context.model';

export type Revision = string | null;
export type Mode = 'manual' | 'assisted';
export interface ProfileRow {
  id: string; name: string; enabled: boolean; mode: Mode;
  status: 'pending' | 'ready'; has_draft: boolean;
}
export interface Catalog {
  revision: Revision;
  selected_id: string | null;
  selection_uncertain: boolean;
  profiles: ProfileRow[];
}
export interface Settings {
  sensitivity_x: number; sensitivity_y: number; dead_zone: number;
  selected_limb: 'izquierda' | 'derecha';
  microphone_gain: number; microphone_sample_rate: number;
}
export type ReviewField = 'neutral' | 'range' | 'gain' | 'sample_rate' | 'limb';
export interface Measurement {
  state: 'idle' | 'pending' | 'ready' | 'denied' | 'cancelled' | 'expired' | 'failed' | 'unavailable';
  phase: 'permission' | 'preparing' | 'searching' | 'positioning' | 'measuring' | 'releasing' | null;
  reference: string | null;
  remaining_ms: number | null;
  release_unknown: boolean;
}
export interface Draft {
  review_fields: ReviewField[];
  channels: Channel[]; available: Channel[]; pending: string[];
  settings: Settings; neutral_recorded: boolean;
}
export interface Detail {
  draft: Draft | null;
  revision: Revision; profile: ProfileRow; channels: Channel[];
  settings: Settings; neutral_recorded: boolean;
}
export interface Ack { saved: true; profile_id: string | null }
