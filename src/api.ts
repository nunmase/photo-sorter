import { convertFileSrc, invoke } from '@tauri-apps/api/core';
import { open } from '@tauri-apps/plugin-dialog';
import type {
  AppSettings,
  InitAppPayload,
  MediaKind,
  MoveRecord,
  PhotoMetaResponse,
  PresetApplyResult,
  ReloadSettingsPayload,
  ScanFolderPayload,
  StartupSource,
} from './types';

export function isVideoFilename(name: string): boolean {
  return /\.(mp4|mov|m4v|webm)$/i.test(name);
}

export function buildVideoUrl(filePath: string, previewToken?: string | null): string {
  const base = convertFileSrc(filePath, 'video');
  if (!previewToken) return base;
  const sep = base.includes('?') ? '&' : '?';
  return `${base}${sep}pt=${encodeURIComponent(previewToken)}`;
}

export const api = {
  initApp: () => invoke<InitAppPayload>('init_app'),
  reloadSettings: () => invoke<ReloadSettingsPayload>('reload_settings'),
  scanFolder: (
    folder: string,
    sortOption: string,
    preserveFilename?: string | null,
    activate = false,
    requirePinnedSource = false,
  ) =>
    invoke<ScanFolderPayload>('scan_folder', {
      folder,
      sortOption,
      preserveFilename: preserveFilename ?? null,
      activate,
      requirePinnedSource,
    }),
  getPhotoMeta: (path: string) => invoke<PhotoMetaResponse>('get_photo_meta', { path }),
  getPhotoBytes: (path: string, previewToken: string) =>
    invoke<ArrayBuffer | number[]>('get_photo_bytes', { path, previewToken }),
  preloadPhotos: (paths: string[]) => invoke<void>('preload_photos', { paths }),
  clearPhotoCache: () => invoke<void>('clear_photo_cache'),
  movePhoto: (
    sourceFolder: string,
    destFolder: string,
    filename: string,
    previewToken?: string | null,
  ) =>
    invoke<MoveRecord>('move_photo', {
      sourceFolder,
      destFolder,
      filename,
      previewToken: previewToken ?? null,
    }),
  undoMove: () => invoke<MoveRecord>('undo_move'),
  acknowledgeManualRecovery: () => invoke<number>('acknowledge_manual_recovery'),
  getLastMoved: () => invoke<MoveRecord | null>('get_last_moved'),
  getMoveHistoryCount: () => invoke<number>('get_move_history_count'),
  countPhotos: (folders: Record<string, string>) =>
    invoke<Record<string, number>>('count_photos', { folders }),
  validatePresetText: (rawText: string) => invoke<string[]>('validate_preset_text', { rawText }),
  applyPreset: (sourceFolder: string, folderNames: string[]) =>
    invoke<PresetApplyResult>('apply_preset', { sourceFolder, folderNames }),
  saveSettings: (
    payload: AppSettings,
    options?: { refreshSource?: boolean; refreshDestPaths?: string[]; sourceScanToken?: string | null },
  ) =>
    invoke<void>('save_settings', {
      payload,
      refreshSource: options?.refreshSource ?? false,
      refreshDestPaths: options?.refreshDestPaths ?? [],
      sourceScanToken: options?.sourceScanToken ?? null,
    }),
  resolveDropPath: (rawPath: string) => invoke<StartupSource>('resolve_drop_path', { rawPath }),
  getParentDir: (path: string) => invoke<string | null>('get_parent_dir', { path }),
  checkSamePath: (pathA: string, pathB: string) =>
    invoke<boolean>('check_same_path', { pathA, pathB }),
};

export async function pickFolderDialog(title: string, defaultPath?: string | null): Promise<string | null> {
  const result = await open({
    title,
    directory: true,
    multiple: false,
    defaultPath: defaultPath || undefined,
  });
  return typeof result === 'string' && result.trim() ? result : null;
}

export interface CachedPhotoUrl {
  mediaKind: MediaKind;
  url: string;
  width: number;
  height: number;
  badgeTags: string;
  sidecars: string[];
  previewToken: string;
}

export class ObjectUrlCache {
  private readonly maxEntries: number;
  private readonly map = new Map<string, CachedPhotoUrl>();
  private readonly revokeFn: (url: string) => void;
  private generation = 0;

  constructor(maxEntries = 8, revokeFn: (url: string) => void = (u) => URL.revokeObjectURL(u)) {
    this.maxEntries = Math.max(2, maxEntries);
    this.revokeFn = revokeFn;
  }

  getGeneration(): number {
    return this.generation;
  }

  bumpGeneration(): void {
    this.generation += 1;
  }

  private canonicalSepKey(path: string): string {
    return path.replace(/\\/g, '/').replace(/\/+$/, '');
  }

  get(path: string): CachedPhotoUrl | undefined {
    const key = this.canonicalSepKey(path);
    const existing = this.map.get(key);
    if (!existing) return undefined;
    this.map.delete(key);
    this.map.set(key, existing);
    return existing;
  }

  setIfGeneration(path: string, entry: CachedPhotoUrl, expectedGeneration: number): boolean {
    if (expectedGeneration !== this.generation) {
      if (entry.url.startsWith('blob:')) {
        this.revokeFn(entry.url);
      }
      return false;
    }
    this.set(path, entry);
    return true;
  }

  set(path: string, entry: CachedPhotoUrl): void {
    const key = this.canonicalSepKey(path);
    const prev = this.map.get(key);
    if (prev && prev.url !== entry.url && prev.url.startsWith('blob:')) {
      this.revokeFn(prev.url);
    }
    this.map.delete(key);
    this.map.set(key, entry);
    while (this.map.size > this.maxEntries) {
      const oldest = this.map.keys().next().value;
      if (!oldest) break;
      const oldEntry = this.map.get(oldest);
      this.map.delete(oldest);
      if (oldEntry && oldEntry.url.startsWith('blob:')) {
        this.revokeFn(oldEntry.url);
      }
    }
  }

  delete(path: string): void {
    this.generation += 1;
    const targetLower = this.canonicalSepKey(path).toLowerCase();
    for (const k of Array.from(this.map.keys())) {
      if (k.toLowerCase() === targetLower) {
        const prev = this.map.get(k);
        this.map.delete(k);
        if (prev && prev.url.startsWith('blob:')) {
          this.revokeFn(prev.url);
        }
      }
    }
  }

  clear(): void {
    this.generation += 1;
    for (const entry of this.map.values()) {
      if (entry.url.startsWith('blob:')) {
        this.revokeFn(entry.url);
      }
    }
    this.map.clear();
  }

  get size(): number {
    return this.map.size;
  }
}
