import { convertFileSrc, invoke } from '@tauri-apps/api/core';
import { open } from '@tauri-apps/plugin-dialog';
import type {
  AppSettings,
  InitAppPayload,
  MediaKind,
  MoveRecord,
  PhotoMetaResponse,
  PresetApplyResult,
  ScanFolderPayload,
  StartupSource,
} from './types';

export function isVideoFilename(name: string): boolean {
  return /\.(mp4|mov|m4v|webm)$/i.test(name);
}

export function buildVideoUrl(filePath: string): string {
  return convertFileSrc(filePath, 'video');
}

export const api = {
  initApp: () => invoke<InitAppPayload>('init_app'),
  scanFolder: (folder: string, sortOption: string, preserveFilename?: string | null) =>
    invoke<ScanFolderPayload>('scan_folder', {
      folder,
      sortOption,
      preserveFilename: preserveFilename ?? null,
    }),
  getPhotoMeta: (path: string) => invoke<PhotoMetaResponse>('get_photo_meta', { path }),
  getPhotoBytes: (path: string) => invoke<ArrayBuffer | number[]>('get_photo_bytes', { path }),
  preloadPhotos: (paths: string[]) => invoke<void>('preload_photos', { paths }),
  clearPhotoCache: () => invoke<void>('clear_photo_cache'),
  movePhoto: (sourceFolder: string, destFolder: string, filename: string) =>
    invoke<MoveRecord>('move_photo', { sourceFolder, destFolder, filename }),
  undoMove: () => invoke<MoveRecord>('undo_move'),
  getLastMoved: () => invoke<MoveRecord | null>('get_last_moved'),
  countPhotos: (folders: Record<string, string>) =>
    invoke<Record<string, number>>('count_photos', { folders }),
  validatePresetText: (rawText: string) => invoke<string[]>('validate_preset_text', { rawText }),
  applyPreset: (sourceFolder: string, folderNames: string[]) =>
    invoke<PresetApplyResult>('apply_preset', { sourceFolder, folderNames }),
  saveSettings: (payload: AppSettings) => invoke<void>('save_settings', { payload }),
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
}

export class ObjectUrlCache {
  private readonly maxEntries: number;
  private readonly map = new Map<string, CachedPhotoUrl>();
  private readonly revokeFn: (url: string) => void;

  constructor(maxEntries = 8, revokeFn: (url: string) => void = (u) => URL.revokeObjectURL(u)) {
    this.maxEntries = Math.max(2, maxEntries);
    this.revokeFn = revokeFn;
  }

  get(path: string): CachedPhotoUrl | undefined {
    const existing = this.map.get(path);
    if (!existing) return undefined;
    this.map.delete(path);
    this.map.set(path, existing);
    return existing;
  }

  set(path: string, entry: CachedPhotoUrl): void {
    const prev = this.map.get(path);
    if (prev && prev.url !== entry.url && prev.url.startsWith('blob:')) {
      this.revokeFn(prev.url);
    }
    this.map.delete(path);
    this.map.set(path, entry);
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
    const prev = this.map.get(path);
    if (prev) {
      this.map.delete(path);
      if (prev.url.startsWith('blob:')) {
        this.revokeFn(prev.url);
      }
    }
  }

  clear(): void {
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
