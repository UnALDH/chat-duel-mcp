export interface LocaleOption {
  code: string;
  label: string;
}

export interface ParticipantInfo {
  participant_id: string;
  client_label?: string;
  model_label?: string;
  stance?: string;
  turns_used?: number;
  avg_turn_seconds?: number | null;
  live_state?: string;
}

export interface ObjectionItem {
  id: string;
  text: string;
}

export interface AddressedObjection {
  id: string;
  status: "addressed" | "conceded" | "unresolved";
  note?: string;
}

export interface LedgerObjection {
  id: string;
  text: string;
  status: "addressed" | "conceded" | "unresolved";
  raised_by: string;
  raised_seq: number;
  raised_round: number;
  resolved_by?: string | null;
  resolved_seq?: number | null;
  note?: string;
  legacy?: boolean;
}

export interface LedgerAgreement {
  text: string;
  sender: string;
  seq: number;
  round: number;
}

export interface ObjectionLedger {
  items: LedgerObjection[];
  unresolved: LedgerObjection[];
  resolved: LedgerObjection[];
  agreements: LedgerAgreement[];
}

export interface MessageInfo {
  seq: number;
  sender: string;
  round: number;
  stance_tag: string;
  content: string;
  agreements?: string[];
  objections?: string[];
  objection_items?: ObjectionItem[];
  addressed_objections?: AddressedObjection[];
  changed_mind_because?: string;
  sealed?: boolean;
  created_at: string;
}

export interface AddendumInfo {
  participant_id: string;
  outcome: string;
  verdict: string;
  recorded_at: string;
}

export interface RoomSummary {
  room_id: string;
  topic: string;
  status: string;
  message_count: number;
  blind_opening?: boolean;
  revision?: number;
}

export interface RoomMeta {
  room_id: string;
  topic: string;
  status: string;
  current_round: number;
  max_rounds: number;
  blind_opening?: boolean;
  blind_locked?: boolean;
  total_messages: number;
  concluded_by?: string | null;
  outcome?: string | null;
  verdict?: string | null;
  transcript_path?: string | null;
  revision?: number;
}

export interface OverviewSnapshot {
  room: RoomMeta | null;
  rooms: RoomSummary[];
  participants: ParticipantInfo[];
  messages: MessageInfo[];
  addenda: AddendumInfo[];
  ledger?: ObjectionLedger;
  markdown: string;
  truncated: boolean;
  resolved_locale: string;
  available_locales: LocaleOption[];
  ui_strings: Record<string, string>;
  server_time: string;
}

export interface FatalErrorState {
  status: number;
  message: string;
}
