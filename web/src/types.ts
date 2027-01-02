export interface Entity {
  id: string;
  kind: string;
  key: string;
  source: string;
  data: Record<string, unknown>;
}
export interface Fact {
  entity_id: string;
  kind: string;
  emperor_words: string;
  detail: Record<string, unknown>;
}
export interface Records {
  entities: Entity[];
  facts: Fact[];
  office_departments?: Record<string, string>;
}
export type Panel = 'roster' | 'orders' | 'history' | 'settings' | 'saves' | 'menu' | 'petitions' | null;
export type TextUpdate = string | { replace: string };
export type AskTopic = { label: string; excerpt: string };
export interface Turn { id: string; emperor_words: string; scene: string; context_label?: string | null }
export interface Night {
  id: string; closed: boolean; hall: string[]; turns: Turn[]; result: 'translated' | 'unhandled' | null;
  date: { year: number; month: number };
  setting: { time_of_day: string; location: string } | null;
}
export interface Interaction { action: string; status: string; payload: { words?: string; turn_id?: string; log?: string; message?: string; type?: string } }
export interface PetitionOption { title: string; note: string; cost_wan?: Record<string, number>; }
export interface Petition { id: string; text: string; options: PetitionOption[]; dispositions: (string | null)[]; signer?: string | null; revision_of?: string | null; choice: number | null }
export interface Matter { id: string; title: string; signers: string[]; petitions: Petition[]; ruled?: boolean }
export interface Desk {
  date: { year: number; month: number };
  whisper?: string | null;
  rumour: string | null;
  echoes: { decree_id: string; title: string; line: string; detail: string }[];
  reports: { decree_id: string; item_id: string; handler: string; text: string }[];
  matters: Matter[];
  world: { line: string; priority?: '头条' | '大事' | '琐事' }[];
  waiting: { line: string }[];
  delayed: string[];
  filled: boolean;
  closed: boolean;
}
export interface Settings { backend: '' | 'api' | 'claude-cli' | 'codex' | 'grok' | 'pi'; interface: 'responses' | 'chat'; model: string; base_url: string; api_key: string; effort: string }
export interface Configuration extends Settings { month_model: Settings | null; light_model?: Settings | null }
interface Statement {
  income: Record<string, number>;
  expense: Record<string, number>;
  unpaid?: Record<string, number>;
  net: number;
}
export interface TreasuryDetail {
  date: Desk['date'];
  movements_date: Desk['date'];
  provincial_army_unpaid: number;
  // Each treasury by its own name.
  [account: string]: Statement | Desk['date'] | number;
}
// first_year is the Gregorian year of its 元年.
export interface Era { name: string; first_year: number }
export interface Snapshot {
  navigation: number;
  saves: { name: string; saved_at: number }[];
  missing_settings: ('model' | 'base_url')[];
  save: string | null;
  settings: Configuration;
  required_settings: Partial<Record<Settings['backend'], (keyof Settings)[]>>;
  game: null | {
    live: { delta?: string };
    reign_stats?: { months: number; approved: number; held: number; returned: number; forced: number; audiences: number } | null;
    game_over?: { ending: string; title: string; epitaph: string } | null;
    treasury?: Record<string, number>;
    treasury_detail: TreasuryDetail | null;
    face: 'desk' | 'audience' | 'month';
    date: { year: number; month: number };
    eras: Era[];
    night: Night | null;
    running: boolean;
    failure: Interaction | null;
    reported: Interaction | null;
    pending: Interaction | null;
    waiting_people?: string[];
    desk: Desk;
  };
}
export type Action = {
  action: 'choose';
  petition: string;
  option: number;
  note?: string;
} | {
  action: 'new' | 'load' | 'continue' | 'menu' | 'settings' | 'open' | 'say' | 'dismiss' | 'month' | 'retry' | 'discard';
  save?: string;
  words?: string;
  context?: AskTopic;
  public_decree?: boolean;
  turn_id?: string;
  settings?: Configuration;
}
