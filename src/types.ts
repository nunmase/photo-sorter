export type AppMode = 'idle' | 'sorting' | 'moving' | 'peeking' | 'modal';

export type ModalKind =
  | 'dest_settings'
  | 'shortcuts'
  | 'capturing_key'
  | 'presets'
  | 'preset_editor'
  | 'resort_picker'
  | 'resort_confirm'
  | 'warning_confirm';

export type PeekKind = 'prev' | 'next';

export type ShortcutAction =
  | 'select_source_folder'
  | 'select_all_destination_folders'
  | 'select_specific_destination_folders'
  | 'resort_folder'
  | 'set_shortcuts'
  | 'toggle_sorting_mode'
  | 'undo_move'
  | 'peek_prev'
  | 'peek_next';

export type MediaKind = 'image' | 'video';

export type FeedbackTone = 'ok' | 'info' | 'err' | 'secondary';

export interface StartupSource {
  folder: string | null;
  initial_filename: string | null;
  error: string | null;
}

export interface FolderPreset {
  name: string;
  folders: string[];
}

export interface AppSettings {
  source_folder: string;
  destination_folders: Record<string, string>;
  folder_presets: FolderPreset[];
  shortcuts: Record<ShortcutAction, string | null>;
  selected_sort_option: string;
  window_geometry: string | null;
  window_state: string | null;
}

export interface MoveRecord {
  source_path: string;
  dest_path: string;
  filename: string;
  dest_folder: string;
  sidecar_names?: string[];
  is_partial_recovery?: boolean;
  restored_primary?: boolean;
  has_manual_recovery?: boolean;
}

export interface InitAppPayload {
  startup: StartupSource;
  settings: AppSettings;
  settings_recovered: boolean;
  settings_status?: string;
  settings_warning?: string | null;
  startup_scan_error?: string | null;
  source_offline?: boolean;
  photos: string[];
  initial_index: number;
  requested_found?: boolean;
  resolved_filename?: string | null;
  dest_counts: Record<string, number>;
}

export interface ReloadSettingsPayload {
  status: string;
  settings: AppSettings | null;
  warning: string | null;
}

export interface ScanFolderPayload {
  photos: string[];
  initial_index: number;
  requested_found?: boolean;
  resolved_filename?: string | null;
  scan_dir_token?: string | null;
}

export interface PhotoMetaResponse {
  media_kind: MediaKind;
  width: number;
  height: number;
  mime: string;
  badge_tags: string;
  sidecars: string[];
  preview_token: string;
}

export type PresetSaveResult = { ok: true } | { ok: false; error?: string };

export type PresetMutation =
  | { kind: 'add'; preset: FolderPreset }
  | { kind: 'update'; previousName: string; index: number; preset: FolderPreset }
  | { kind: 'delete'; name: string; index: number };

export interface PresetApplyResult {
  slots: Record<string, string>;
  created_count: number;
  reused_count: number;
}

export interface WorkspaceSnapshot {
  source_folder: string;
  destination_folders: Record<string, string>;
}

export interface PeekInfo {
  mode: PeekKind;
  mediaKind: MediaKind;
  path: string;
  name: string;
  badgeTags?: string;
  dimensions: [number, number] | null;
  durationSec?: number | null;
  folderLabel?: string;
  index?: number;
}
