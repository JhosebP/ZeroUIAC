export type Channel = 'head' | 'limb' | 'voice';
export interface Context {
  scope: 'engine' | 'administration';
  mode: 'personalized' | 'unassigned' | null;
  profile_name: string | null;
  channels: Channel[];
  capabilities: string[];
}
