import {
  availableMonitors,
  getCurrentWindow,
  PhysicalPosition,
  PhysicalSize,
} from '@tauri-apps/api/window';
import { api, buildVideoUrl, isVideoFilename, ObjectUrlCache, pickFolderDialog } from './api';
import { applyPresetMutation, baseName, ModalController, type PresetMutation } from './modals';
import {
  codesConflictForActions,
  emptyShortcuts,
  formatShortcutLabel,
  resolveCaptureCode,
  resolveDigitFromEvent,
  resolvePeekActionFromEvent,
  sanitizeShortcutsMap,
} from './shortcuts';
import { AppStateMachine, AsyncSerialQueue } from './state';
import type {
  AppSettings,
  FeedbackTone,
  FolderPreset,
  MediaKind,
  MoveRecord,
  PeekInfo,
  PeekKind,
  PresetSaveResult,
  ScanFolderPayload,
  ShortcutAction,
  StartupSource,
  WorkspaceSnapshot,
} from './types';
import { computeRestoredWindowRect, type MonitorRect } from './windowGeometry';
import {
  clampZoomOffsets,
  computeOneToOneScale,
  FIT_ZOOM_STATE,
  formatZoomLabel,
  MAX_ZOOM,
  MIN_ZOOM,
  zoomAroundPoint,
  zoomToOneToOne,
  type ZoomState,
} from './zoom';

function joinPath(folder: string, filename: string): string {
  if (!folder) return filename;
  const sep = folder.endsWith('\\') || folder.endsWith('/') ? '' : '\\';
  return `${folder}${sep}${filename}`;
}

function parentDir(path: string): string {
  const idx = Math.max(path.lastIndexOf('\\'), path.lastIndexOf('/'));
  if (idx < 0) return '';
  if (idx === 2 && path[1] === ':') return path.slice(0, 3);
  if (idx === 0) return path.slice(0, 1);
  return path.slice(0, idx);
}

function formatDuration(sec: number | null | undefined): string {
  if (sec == null || !Number.isFinite(sec) || sec < 0) return '';
  const total = Math.round(sec);
  const hrs = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
  }
  return `${mins}:${String(secs).padStart(2, '0')}`;
}

class PhotoSorterController {
  private readonly stateMachine = new AppStateMachine();
  private readonly urlCache = new ObjectUrlCache(8);
  private modals!: ModalController;

  private sourceFolder = '';
  private destinationFolders: Record<string, string> = {};
  private folderPresets: FolderPreset[] = [];
  private shortcuts: Record<ShortcutAction, string | null> = emptyShortcuts();
  private selectedSortOption = '파일 이름 오름차순';
  private windowGeometry: string | null = null;
  private windowState: 'normal' | 'zoomed' = 'normal';

  private photoList: string[] = [];
  private currentPhotoIndex = 0;
  private currentMediaKind: MediaKind = 'image';
  private currentPhotoDimensions: [number, number] | null = null;
  private currentVideoDurationSec: number | null = null;
  private currentPhotoBadgeTags = '';
  private currentPhotoSidecars: string[] = [];
  private videoMuted = true;
  private activeVideoPath: string | null = null;
  private zoomState: ZoomState = { ...FIT_ZOOM_STATE };
  private isDraggingZoom = false;
  private dragPointerId: number | null = null;
  private dragStartX = 0;
  private dragStartY = 0;
  private dragOriginOffsetX = 0;
  private dragOriginOffsetY = 0;

  private moveHistoryCount = 0;
  private lastMovedRecord: MoveRecord | null = null;
  private previousWorkspace: WorkspaceSnapshot | null = null;

  private peekTriggerCode: string | null = null;
  private peekInfo: PeekInfo | null = null;
  private pendingPeek: { kind: PeekKind; triggerCode: string; token: number } | null = null;
  private peekToken = 0;
  private prePeekFeedback: [string, FeedbackTone] | null = null;
  private lastFeedback: [string, FeedbackTone] = [
    '준비됨 · 원본 폴더와 분류 폴더를 선택한 뒤 [분류 시작]을 누르세요',
    'secondary',
  ];
  private resizeTimer: number | null = null;
  private displayToken = 0;
  private scanToken = 0;
  private displayedPhotoPath: string | null = null;
  private displayedPhotoToken: string | null = null;
  private persistedSourceFolderFallback = '';
  private settingsHydrated = false;
  private settingsSaveBlocked = false;
  private readonly settingsSaveQueue = new AsyncSerialQueue();
  private closeRequested = false;
  private isClosingWindow = false;
  private lastDisplaySkippedCount = 0;
  private cancelPendingVideoWait: (() => void) | null = null;

  private readonly el = {
    btnSource: document.getElementById('btn-source') as HTMLButtonElement,
    btnDest: document.getElementById('btn-dest') as HTMLButtonElement,
    btnShortcuts: document.getElementById('btn-shortcuts') as HTMLButtonElement,
    sortSelect: document.getElementById('sort-select') as HTMLSelectElement,
    btnUndo: document.getElementById('btn-undo') as HTMLButtonElement,
    btnSort: document.getElementById('btn-sort') as HTMLButtonElement,
    modeBadge: document.getElementById('mode-badge') as HTMLSpanElement,
    infoLabel: document.getElementById('info-label') as HTMLSpanElement,
    photoMetaLabel: document.getElementById('photo-meta-label') as HTMLSpanElement,
    stage: document.getElementById('stage') as HTMLElement,
    emptyState: document.getElementById('empty-state') as HTMLDivElement,
    stageImg: document.getElementById('stage-img') as HTMLImageElement,
    stageVideo: document.getElementById('stage-video') as HTMLVideoElement,
    stageVideoFallback: document.getElementById('stage-video-fallback') as HTMLDivElement,
    videoFallbackTitle: document.getElementById('video-fallback-title') as HTMLDivElement,
    videoFallbackBody: document.getElementById('video-fallback-body') as HTMLParagraphElement,
    zoomPill: document.getElementById('zoom-pill') as HTMLDivElement,
    zoomLabel: document.getElementById('zoom-label') as HTMLSpanElement,
    btnZoomReset: document.getElementById('btn-zoom-reset') as HTMLButtonElement,
    destBar: document.getElementById('dest-bar') as HTMLDivElement,
    feedbackLabel: document.getElementById('feedback-label') as HTMLSpanElement,
    historyLabel: document.getElementById('history-label') as HTMLSpanElement,
    modalRoot: document.getElementById('modal-root') as HTMLDivElement,
  };

  async mount(): Promise<void> {
    this.modals = new ModalController({
      modalRoot: this.el.modalRoot,
      stateMachine: this.stateMachine,
      getSourceFolder: () => this.sourceFolder,
      getDestinationFolders: () => ({ ...this.destinationFolders }),
      getFolderPresets: () => [...this.folderPresets],
      getShortcuts: () => ({ ...this.shortcuts }),
      hasPreviousWorkspace: () => this.previousWorkspace !== null,
      onBeforeOpenModal: (kind) => {
        if (kind === 'warning_confirm') this.closeRequested = false;
        this.cancelPendingAndActivePeekForModal();
      },
      onAssignDestSlot: async (slot, folder) => {
        const key = String(slot);
        const prevSlotPath = this.destinationFolders[key];
        this.destinationFolders[key] = folder;
        this.renderChrome();
        const saved = await this.persistSettings(
          true,
          (s) => {
            s.destination_folders[key] = folder;
          },
          { refreshDestPaths: [folder] },
        );
        if (!saved) {
          if (prevSlotPath !== undefined) {
            this.destinationFolders[key] = prevSlotPath;
          } else {
            delete this.destinationFolders[key];
          }
          this.renderChrome();
          return;
        }
        this.setFeedback(`분류 폴더 [${slot}] 연결됨: ${baseName(folder)}`, 'info');
      },
      onClearDestSlot: async (slot) => {
        const key = String(slot);
        const prevSlotPath = this.destinationFolders[key];
        const prevSorting = this.stateMachine.isSorting;
        delete this.destinationFolders[key];
        if (Object.keys(this.destinationFolders).length === 0 && this.stateMachine.isSorting) {
          this.stateMachine.setSorting(false);
        }
        this.renderChrome();
        const saved = await this.persistSettings(true, (s) => {
          delete s.destination_folders[key];
        });
        if (!saved) {
          if (prevSlotPath !== undefined) {
            this.destinationFolders[key] = prevSlotPath;
          }
          this.stateMachine.setSorting(prevSorting);
          this.renderChrome();
          return;
        }
        this.setFeedback(`분류 폴더 [${slot}] 연결을 해제했습니다`, 'info');
      },
      onClearAllDestSlots: async () => {
        const prevDests = { ...this.destinationFolders };
        const prevSorting = this.stateMachine.isSorting;
        this.destinationFolders = {};
        this.stateMachine.setSorting(false);
        this.renderChrome();
        const saved = await this.persistSettings(true, (s) => {
          s.destination_folders = {};
        });
        if (!saved) {
          this.destinationFolders = prevDests;
          this.stateMachine.setSorting(prevSorting);
          this.renderChrome();
          return;
        }
        this.setFeedback('모든 분류 폴더 연결을 초기화했습니다', 'info');
      },
      onBatchAssignDestSlots: async (slots) => {
        const prevDests = { ...this.destinationFolders };
        this.destinationFolders = { ...this.destinationFolders, ...slots };
        this.renderChrome();
        const saved = await this.persistSettings(
          true,
          (s) => {
            s.destination_folders = { ...s.destination_folders, ...slots };
          },
          { refreshDestPaths: Object.values(slots) },
        );
        if (!saved) {
          this.destinationFolders = prevDests;
          this.renderChrome();
          return;
        }
        this.setFeedback(`${Object.keys(slots).length}개 분류 폴더를 일괄 연결했습니다`, 'info');
      },
      onSavePresets: async (mutation: PresetMutation): Promise<PresetSaveResult> => {
        const localCheck = applyPresetMutation(this.folderPresets, mutation);
        if (!localCheck.ok) {
          return { ok: false, error: localCheck.message };
        }
        const prevPresets = this.folderPresets.map((p) => ({
          name: p.name,
          folders: [...p.folders],
        }));
        let rejectMsg: string | null = null;
        let appliedPresets: FolderPreset[] | null = null;
        const saved = await this.persistSettings(
          true,
          (s, fromReload) => {
            const base = fromReload ? s.folder_presets : prevPresets;
            const res = applyPresetMutation(base, mutation);
            if (!res.ok) {
              rejectMsg = res.message;
              return false;
            }
            s.folder_presets = res.presets;
            appliedPresets = res.presets;
            return true;
          },
          { applyPatchToPayload: true },
        );
        if (!saved || rejectMsg !== null) {
          this.folderPresets = prevPresets;
          return { ok: false, error: rejectMsg ?? undefined };
        }
        if (appliedPresets) {
          this.folderPresets = appliedPresets;
        }
        return { ok: true };
      },
      onApplyPresetToCurrent: async (preset) => {
        await this.applyPresetFolders(preset);
      },
      onAssignShortcut: async (action, code) => {
        const prevShortcuts = { ...this.shortcuts };
        const applyShortcutPatch = (map: Record<ShortcutAction, string | null>) => {
          if (code) {
            (Object.keys(map) as ShortcutAction[]).forEach((k) => {
              if (k !== action && codesConflictForActions(action, code, k, map[k])) {
                map[k] = null;
              }
            });
          }
          map[action] = code;
        };
        applyShortcutPatch(this.shortcuts);
        this.renderChrome();
        const saved = await this.persistSettings(true, (s) => {
          applyShortcutPatch(s.shortcuts);
        });
        if (!saved) {
          this.shortcuts = prevShortcuts;
          this.renderChrome();
          return;
        }
        this.setFeedback(
          code ? `단축키 지정됨: ${formatShortcutLabel(code)}` : '단축키를 해제했습니다',
          'info',
        );
      },
      onPerformResort: async (targetFolder, mode) => {
        await this.performResortTransition(targetFolder, mode);
      },
      onRestorePreviousWorkspace: async () => {
        await this.restorePreviousWorkspace();
      },
      onFeedback: (msg, tone) => this.setFeedback(msg, tone),
    });

    this.bindEvents();
    this.stateMachine.startBusy('transition');
    this.renderChrome();
    let initialized = false;
    try {
      const init = await api.initApp();
      this.hydrateFromSettings(init.settings);
      this.settingsHydrated = true;
      if (
        init.settings_status === 'read_error' ||
        init.settings_status === 'corrupt_backup_failed'
      ) {
        this.settingsSaveBlocked = true;
      }

      if (init.startup.folder) {
        const folderName = baseName(init.startup.folder);
        this.photoList = init.photos;
        this.currentPhotoIndex = Math.min(init.initial_index, Math.max(0, init.photos.length - 1));
        if (init.startup_scan_error) {
          this.setFeedback(
            `실행 인자 폴더를 읽지 못했습니다: ${init.startup_scan_error}`,
            'err',
          );
        } else if (init.startup.initial_filename) {
          if (init.requested_found === false) {
            this.setFeedback(
              `실행 인자 파일(${init.startup.initial_filename})을 찾을 수 없어 폴더 처음부터 엽니다: ${folderName}`,
              'info',
            );
          } else if (
            init.resolved_filename &&
            init.resolved_filename.toLowerCase() !== init.startup.initial_filename.toLowerCase()
          ) {
            this.setFeedback(
              `실행 인자 폴더 열림: ${folderName} · ${init.startup.initial_filename} → ${init.resolved_filename}`,
              'info',
            );
          } else {
            this.setFeedback(
              `실행 인자 폴더 열림: ${folderName} · ${init.resolved_filename ?? init.startup.initial_filename}`,
              'info',
            );
          }
        } else {
          this.setFeedback(`실행 인자 폴더 열림: ${folderName}`, 'info');
        }
      } else if (init.startup.error) {
        this.setFeedback(init.startup.error, 'err');
        this.photoList = init.photos;
      } else if (init.settings_warning) {
        this.setFeedback(init.settings_warning, 'err');
        this.photoList = init.settings_recovered ? [] : init.photos;
      } else if (init.settings_recovered) {
        this.setFeedback('설정 파일이 손상되어 백업 후 기본값으로 복구했습니다', 'err');
        this.photoList = [];
      } else if (init.source_offline) {
        this.photoList = [];
        this.setFeedback('이전에 열었던 원본 폴더에 현재 접근할 수 없습니다 (연결 해제됨)', 'err');
      } else if (init.startup_scan_error) {
        this.photoList = [];
        this.setFeedback(`원본 폴더를 읽지 못했습니다: ${init.startup_scan_error}`, 'err');
      } else {
        this.photoList = init.photos;
      }

      await this.applySavedWindowGeometry(init.settings.window_geometry, init.settings.window_state);
      this.renderChrome();
      await this.displayCurrentPhoto();
      initialized = true;
    } finally {
      this.finishBusy(initialized);
    }
  }

  private hydrateFromSettings(settings: AppSettings): void {
    this.sourceFolder = settings.source_folder || '';
    this.persistedSourceFolderFallback = '';
    this.destinationFolders = { ...(settings.destination_folders || {}) };
    this.folderPresets = settings.folder_presets || [];
    this.shortcuts = sanitizeShortcutsMap(settings.shortcuts);
    this.selectedSortOption = settings.selected_sort_option || '파일 이름 오름차순';
    this.el.sortSelect.value = this.selectedSortOption;
    this.windowGeometry = settings.window_geometry;
    this.windowState = settings.window_state === 'zoomed' ? 'zoomed' : 'normal';
  }

  private buildSettingsPayload(): AppSettings {
    return {
      source_folder: this.sourceFolder || this.persistedSourceFolderFallback,
      destination_folders: { ...this.destinationFolders },
      folder_presets: this.folderPresets,
      shortcuts: { ...this.shortcuts },
      selected_sort_option: this.selectedSortOption,
      window_geometry: this.windowGeometry,
      window_state: this.windowState,
    };
  }

  private persistSettings(
    userInitiated = false,
    patchFn?: (s: AppSettings, fromReload: boolean) => boolean | void | Promise<boolean | void>,
    options?: {
      applyPatchToPayload?: boolean;
      changesSourceFolder?: boolean;
      refreshSource?: boolean;
      getSourceScanToken?: () => string | null | undefined;
      refreshDestPaths?: string[];
      onSaved?: (saved: AppSettings) => void;
    },
  ): Promise<boolean> {
    if (this.isClosingWindow) return Promise.resolve(false);
    return this.settingsSaveQueue.enqueue(async () => {
      const saved = await this.persistSettingsInner(userInitiated, patchFn, options);
      if (!saved) this.closeRequested = false;
      return saved;
    });
  }

  private async persistSettingsInner(
    userInitiated = false,
    patchFn?: (s: AppSettings, fromReload: boolean) => boolean | void | Promise<boolean | void>,
    options?: {
      applyPatchToPayload?: boolean;
      changesSourceFolder?: boolean;
      refreshSource?: boolean;
      getSourceScanToken?: () => string | null | undefined;
      refreshDestPaths?: string[];
      onSaved?: (saved: AppSettings) => void;
    },
  ): Promise<boolean> {
    if (!this.settingsHydrated) {
      return false;
    }
    const cloneSettings = (src: AppSettings): AppSettings => ({
      ...src,
      destination_folders: { ...src.destination_folders },
      folder_presets: src.folder_presets.map((p) => ({
        name: p.name,
        folders: [...p.folders],
      })),
      shortcuts: sanitizeShortcutsMap(src.shortcuts),
    });
    const stripOverlappingDests = async (s: AppSettings) => {
      if (!s.source_folder) return;
      for (const key of Object.keys(s.destination_folders)) {
        if (await api.checkSamePath(s.destination_folders[key], s.source_folder)) {
          delete s.destination_folders[key];
        }
      }
    };
    const buildSaveOpts = () => ({
      refreshSource: options?.refreshSource,
      refreshDestPaths: options?.refreshDestPaths,
      sourceScanToken: options?.getSourceScanToken?.() ?? null,
    });

    if (this.settingsSaveBlocked) {
      if (!userInitiated) {
        return false;
      }
      try {
        const reloaded = await api.reloadSettings();
        if (reloaded.status === 'loaded' && reloaded.settings) {
          const activeSource = this.sourceFolder;
          const merged = cloneSettings(reloaded.settings);
          if (activeSource) {
            merged.source_folder = activeSource;
          }
          if (patchFn) {
            const patchOk = await patchFn(merged, true);
            if (patchOk === false) {
              return false;
            }
          } else {
            merged.source_folder = this.sourceFolder || merged.source_folder;
            merged.destination_folders = { ...this.destinationFolders };
            merged.folder_presets = this.folderPresets.map((p) => ({
              name: p.name,
              folders: [...p.folders],
            }));
            merged.shortcuts = { ...this.shortcuts };
            merged.selected_sort_option = this.selectedSortOption;
          }
          await stripOverlappingDests(merged);
          await api.saveSettings(merged, buildSaveOpts());
          const preserveEmptySessionSource =
            !activeSource && !options?.changesSourceFolder && Boolean(merged.source_folder);
          this.hydrateFromSettings(merged);
          if (preserveEmptySessionSource) {
            this.persistedSourceFolderFallback = merged.source_folder || '';
            this.sourceFolder = '';
          }
          this.settingsSaveBlocked = false;
          this.renderChrome();
          options?.onSaved?.(cloneSettings(merged));
          return true;
        }
        if (reloaded.status === 'missing') {
          const payload = cloneSettings(this.buildSettingsPayload());
          if (options?.applyPatchToPayload && patchFn) {
            const patchOk = await patchFn(payload, false);
            if (patchOk === false) {
              return false;
            }
          }
          await stripOverlappingDests(payload);
          await api.saveSettings(payload, buildSaveOpts());
          const preserveEmptySessionSource =
            !this.sourceFolder && !options?.changesSourceFolder && Boolean(payload.source_folder);
          this.hydrateFromSettings(payload);
          if (preserveEmptySessionSource) {
            this.persistedSourceFolderFallback = payload.source_folder || '';
            this.sourceFolder = '';
          }
          this.settingsSaveBlocked = false;
          this.renderChrome();
          options?.onSaved?.(cloneSettings(payload));
          return true;
        }
        const detail = reloaded.warning || '기존 설정 파일을 읽을 수 없습니다.';
        const confirmed = await this.modals.openWarningConfirmAsync(
          '기존 설정 덮어쓰기 확인',
          `${detail}\n\n현재 화면 설정으로 기존 settings.json 파일을 덮어쓸까요?\n(취소하면 변경을 되돌리고 기존 파일을 보존합니다.)`,
          '현재 설정으로 덮어쓰기',
        );
        if (!confirmed) {
          return false;
        }
        const payload = cloneSettings(this.buildSettingsPayload());
        if (options?.applyPatchToPayload && patchFn) {
          const patchOk = await patchFn(payload, false);
          if (patchOk === false) {
            return false;
          }
        }
        await stripOverlappingDests(payload);
        await api.saveSettings(payload, buildSaveOpts());
        const preserveEmptySessionSource =
          !this.sourceFolder && !options?.changesSourceFolder && Boolean(payload.source_folder);
        this.hydrateFromSettings(payload);
        if (preserveEmptySessionSource) {
          this.persistedSourceFolderFallback = payload.source_folder || '';
          this.sourceFolder = '';
        }
        this.settingsSaveBlocked = false;
        this.renderChrome();
        options?.onSaved?.(cloneSettings(payload));
        return true;
      } catch {
        this.setFeedback('설정을 저장하지 못했습니다', 'err');
        return false;
      }
    }
    try {
      const payload = cloneSettings(this.buildSettingsPayload());
      if (options?.applyPatchToPayload && patchFn) {
        const patchOk = await patchFn(payload, false);
        if (patchOk === false) {
          return false;
        }
      }
      await stripOverlappingDests(payload);
      await api.saveSettings(payload, buildSaveOpts());
      options?.onSaved?.(cloneSettings(payload));
      return true;
    } catch {
      this.setFeedback('설정을 저장하지 못했습니다', 'err');
      return false;
    }
  }

  private async captureWindowGeometry(): Promise<void> {
    try {
      const win = getCurrentWindow();
      const maximized = await win.isMaximized();
      if (maximized) {
        this.windowState = 'zoomed';
        return;
      }
      const size = await win.innerSize();
      const pos = await win.outerPosition();
      if (size.width >= 520 && size.height >= 400) {
        const sx = pos.x >= 0 ? `+${pos.x}` : `${pos.x}`;
        const sy = pos.y >= 0 ? `+${pos.y}` : `${pos.y}`;
        this.windowGeometry = `${size.width}x${size.height}${sx}${sy}`;
        this.windowState = 'normal';
      }
    } catch {
      // Ignore headless/test runtime failures
    }
  }

  private async applySavedWindowGeometry(
    geom: string | null | undefined,
    winState: string | null | undefined,
  ): Promise<void> {
    try {
      const win = getCurrentWindow();
      if (geom) {
        let monitorRects: MonitorRect[] = [];
        try {
          const mons = await availableMonitors();
          monitorRects = mons.map((m) => ({
            x: m.position.x,
            y: m.position.y,
            width: m.size.width,
            height: m.size.height,
          }));
        } catch {
          // Fall back to browser screen geometry when monitor enumeration is unavailable
        }
        if (monitorRects.length === 0) {
          const dpr = Number.isFinite(window.devicePixelRatio) && window.devicePixelRatio > 0
            ? window.devicePixelRatio
            : 1;
          monitorRects = [
            {
              x: 0,
              y: 0,
              width: Math.round((window.screen.availWidth || 1920) * dpr),
              height: Math.round((window.screen.availHeight || 1040) * dpr),
            },
          ];
        }
        const rect = computeRestoredWindowRect(geom, monitorRects);
        if (rect) {
          await win.setSize(new PhysicalSize(rect.width, rect.height));
          await win.setPosition(new PhysicalPosition(rect.x, rect.y));
        }
      }
      if (winState === 'zoomed') {
        await win.maximize();
      }
    } catch {
      // Non-fatal
    }
  }

  private bindEvents(): void {
    this.el.btnSource.addEventListener('click', () => void this.selectSourceFolder());
    this.el.btnDest.addEventListener('click', () => {
      if (this.stateMachine.isBusy) {
        this.notifyBusy();
        return;
      }
      this.modals.openDestSettings();
    });
    this.el.btnShortcuts.addEventListener('click', () => {
      if (this.stateMachine.isBusy) {
        this.notifyBusy();
        return;
      }
      this.modals.openShortcuts();
    });
    this.el.sortSelect.addEventListener('change', () => void this.onSortChanged());
    this.el.btnUndo.addEventListener('click', () => void this.undoMove());
    this.el.btnSort.addEventListener('click', () => void this.toggleSortingMode());

    window.addEventListener('keydown', (e) => void this.handleKeyDown(e), { capture: true });
    window.addEventListener('keyup', (e) => void this.handleKeyUp(e));
    window.addEventListener('blur', () => {
      this.peekToken += 1;
      this.pendingPeek = null;
      if (this.stateMachine.activePeek !== null) {
        void this.endPeek(true);
      }
    });

    this.bindStageInteractions();

    window.addEventListener('resize', () => {
      if (!this.zoomState.isFit) {
        this.resetZoom();
      }
      if (this.resizeTimer !== null) {
        window.clearTimeout(this.resizeTimer);
      }
      this.resizeTimer = window.setTimeout(() => {
        void this.captureWindowGeometry();
      }, 250);
    });

    try {
      const win = getCurrentWindow();
      void win.onDragDropEvent(async (event) => {
        if (event.payload.type === 'drop' && event.payload.paths.length > 0) {
          if (this.stateMachine.isBusy || this.stateMachine.hasActiveModal()) return;
          const resolved = await api.resolveDropPath(event.payload.paths[0]);
          await this.applyStartupDrop(resolved);
        }
      });
      void win.onCloseRequested(async (event) => {
        // Tauri destroys the window for any unprevented request, including a second one.
        event.preventDefault();
        if (this.isClosingWindow || this.stateMachine.activeModal === 'warning_confirm') return;
        this.closeRequested = true;
        if (this.stateMachine.isBusy) {
          this.setFeedback('진행 중인 파일 작업이 끝난 뒤 창을 닫습니다...', 'info');
          return;
        }
        await this.closeWindow();
      });
    } catch {
      // Safe no-op in non-Tauri Vitest runs
    }
  }

  private canZoomStageImage(): boolean {
    return (
      this.currentMediaKind === 'image' &&
      !this.el.stageImg.classList.contains('hidden') &&
      !this.modals.isOpen() &&
      !this.stateMachine.isBusy &&
      this.stateMachine.activePeek === null
    );
  }

  private resetZoom(): void {
    this.zoomState = { ...FIT_ZOOM_STATE };
    this.isDraggingZoom = false;
    this.dragPointerId = null;
    this.applyZoomTransform();
  }

  private applyZoomTransform(): void {
    if (
      this.zoomState.isFit ||
      this.currentMediaKind !== 'image' ||
      this.el.stageImg.classList.contains('hidden')
    ) {
      this.el.stageImg.style.transform = '';
      this.el.stage.classList.remove('zoomed', 'zooming-drag');
      this.el.zoomPill.classList.add('hidden');
      return;
    }
    this.el.stageImg.style.transform = `translate(${this.zoomState.offsetX.toFixed(1)}px, ${this.zoomState.offsetY.toFixed(1)}px) scale(${this.zoomState.scale.toFixed(4)})`;
    this.el.stage.classList.add('zoomed');
    this.el.stage.classList.toggle('zooming-drag', this.isDraggingZoom);
    const natW = this.el.stageImg.naturalWidth || this.currentPhotoDimensions?.[0] || 0;
    const dpr = Number.isFinite(window.devicePixelRatio) && window.devicePixelRatio > 0
      ? window.devicePixelRatio
      : 1;
    this.el.zoomLabel.textContent = formatZoomLabel(
      this.zoomState.scale,
      natW,
      this.el.stageImg.clientWidth,
      dpr,
      this.zoomState.isFit,
    );
    this.el.zoomPill.classList.remove('hidden');
  }

  private bindStageInteractions(): void {
    this.el.btnZoomReset.addEventListener('click', (e) => {
      e.stopPropagation();
      this.resetZoom();
    });

    this.el.stage.addEventListener(
      'wheel',
      (e) => {
        if (!this.canZoomStageImage()) return;
        e.preventDefault();
        const rect = this.el.stage.getBoundingClientRect();
        const cursorX = e.clientX - (rect.left + rect.width / 2);
        const cursorY = e.clientY - (rect.top + rect.height / 2);
        const factor = e.deltaY < 0 ? 1.22 : 1 / 1.22;
        const baseW = this.el.stageImg.clientWidth || rect.width;
        const baseH = this.el.stageImg.clientHeight || rect.height;
        if (!this.zoomState.isFit && this.zoomState.scale < MIN_ZOOM) {
          const nextRaw = this.zoomState.scale * factor;
          if (e.deltaY > 0 || nextRaw >= 0.96) {
            this.resetZoom();
            return;
          }
          this.zoomState = zoomToOneToOne(
            this.zoomState,
            nextRaw,
            cursorX,
            cursorY,
            rect.width,
            rect.height,
            baseW,
            baseH,
          );
          this.applyZoomTransform();
          return;
        }
        this.zoomState = zoomAroundPoint(
          this.zoomState,
          this.zoomState.scale * factor,
          cursorX,
          cursorY,
          rect.width,
          rect.height,
          baseW,
          baseH,
          Math.max(MAX_ZOOM, this.zoomState.scale),
        );
        this.applyZoomTransform();
      },
      { passive: false },
    );

    this.el.stageImg.addEventListener('dblclick', (e) => {
      if (!this.canZoomStageImage()) return;
      e.preventDefault();
      if (!this.zoomState.isFit) {
        this.resetZoom();
        return;
      }
      const rect = this.el.stage.getBoundingClientRect();
      const cursorX = e.clientX - (rect.left + rect.width / 2);
      const cursorY = e.clientY - (rect.top + rect.height / 2);
      const baseW = this.el.stageImg.clientWidth || rect.width;
      const baseH = this.el.stageImg.clientHeight || rect.height;
      const natW = this.el.stageImg.naturalWidth || this.currentPhotoDimensions?.[0] || 0;
      const natH = this.el.stageImg.naturalHeight || this.currentPhotoDimensions?.[1] || 0;
      const dpr = Number.isFinite(window.devicePixelRatio) && window.devicePixelRatio > 0
        ? window.devicePixelRatio
        : 1;
      const targetScale = computeOneToOneScale(natW, natH, baseW, baseH, dpr);
      this.zoomState = zoomToOneToOne(
        this.zoomState,
        targetScale,
        cursorX,
        cursorY,
        rect.width,
        rect.height,
        baseW,
        baseH,
      );
      this.applyZoomTransform();
    });

    this.el.stage.addEventListener('pointerdown', (e) => {
      if (e.button !== 0 || !this.canZoomStageImage() || this.zoomState.isFit) return;
      if (e.target === this.el.btnZoomReset) return;
      e.preventDefault();
      this.isDraggingZoom = true;
      this.dragPointerId = e.pointerId;
      this.dragStartX = e.clientX;
      this.dragStartY = e.clientY;
      this.dragOriginOffsetX = this.zoomState.offsetX;
      this.dragOriginOffsetY = this.zoomState.offsetY;
      try {
        this.el.stage.setPointerCapture(e.pointerId);
      } catch {
        // Ignore
      }
      this.applyZoomTransform();
    });

    this.el.stage.addEventListener('pointermove', (e) => {
      if (!this.isDraggingZoom || e.pointerId !== this.dragPointerId) return;
      const rect = this.el.stage.getBoundingClientRect();
      const baseW = this.el.stageImg.clientWidth || rect.width;
      const baseH = this.el.stageImg.clientHeight || rect.height;
      const nextX = this.dragOriginOffsetX + (e.clientX - this.dragStartX);
      const nextY = this.dragOriginOffsetY + (e.clientY - this.dragStartY);
      const clamped = clampZoomOffsets(
        this.zoomState.scale,
        nextX,
        nextY,
        rect.width,
        rect.height,
        baseW,
        baseH,
      );
      this.zoomState = {
        ...this.zoomState,
        offsetX: clamped.offsetX,
        offsetY: clamped.offsetY,
      };
      this.applyZoomTransform();
    });

    const endDrag = (e: PointerEvent) => {
      if (!this.isDraggingZoom || e.pointerId !== this.dragPointerId) return;
      this.isDraggingZoom = false;
      this.dragPointerId = null;
      try {
        this.el.stage.releasePointerCapture(e.pointerId);
      } catch {
        // Ignore
      }
      this.applyZoomTransform();
    };
    this.el.stage.addEventListener('pointerup', endDrag);
    this.el.stage.addEventListener('pointercancel', endDrag);

    this.el.stageVideo.addEventListener('loadedmetadata', () => {
      const vid = this.el.stageVideo;
      if (!this.activeVideoPath) return;
      const dims: [number, number] | null =
        vid.videoWidth > 0 && vid.videoHeight > 0 ? [vid.videoWidth, vid.videoHeight] : null;
      const dur = Number.isFinite(vid.duration) && vid.duration > 0 ? vid.duration : null;
      if (this.peekInfo && this.peekInfo.mediaKind === 'video') {
        if (dims) this.peekInfo.dimensions = dims;
        this.peekInfo.durationSec = dur;
        this.renderPhotoMeta();
      } else if (!this.peekInfo && this.currentMediaKind === 'video') {
        if (dims) this.currentPhotoDimensions = dims;
        this.currentVideoDurationSec = dur;
        this.renderPhotoMeta();
      }
    });

    const recoverSlowVideoDisplay = () => {
      if (!this.activeVideoPath || !this.el.stageVideo.getAttribute('src')) return;
      if (this.el.stageVideo.readyState < 2) return;
      if (!this.el.stageVideoFallback.classList.contains('hidden')) {
        this.el.stageVideoFallback.classList.add('hidden');
        this.el.emptyState.classList.add('hidden');
        this.el.stageImg.classList.add('hidden');
        this.el.stageVideo.classList.remove('hidden');
      }
    };
    this.el.stageVideo.addEventListener('loadeddata', recoverSlowVideoDisplay);
    this.el.stageVideo.addEventListener('canplay', recoverSlowVideoDisplay);

    this.el.stageVideo.addEventListener('error', () => {
      if (!this.activeVideoPath || !this.el.stageVideo.getAttribute('src')) return;
      if (this.peekInfo && this.peekInfo.mediaKind === 'video') {
        this.showVideoFallback(this.peekInfo.name, this.peekInfo.badgeTags || '');
      } else if (this.currentMediaKind === 'video') {
        const filename = this.photoList[this.currentPhotoIndex] ?? '';
        this.showVideoFallback(filename, this.currentPhotoBadgeTags);
      }
    });

    this.el.stageVideo.addEventListener('volumechange', () => {
      if (this.activeVideoPath) {
        this.videoMuted = this.el.stageVideo.muted;
      }
    });
  }

  private async transitionToFolder(opts: {
    targetFolder: string;
    preserveFilename?: string | null;
    notifyEmpty: boolean;
    nextDestMode: 'keep' | 'reset' | { replace: Record<string, string> };
    savePreviousWorkspace: boolean;
    onDoneFeedback: (scan: ScanFolderPayload, cleared: number[]) => void;
    afterTransition?: () => void;
  }): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.notifyBusy();
      return;
    }

    const prevSource = this.sourceFolder;
    const prevDests = { ...this.destinationFolders };
    let usedSort = this.selectedSortOption;
    const scanSeq = ++this.scanToken;
    this.cancelPendingAndActivePeekStateOnly();
    this.stateMachine.startBusy('transition');
    this.renderChrome();

    let succeeded = false;
    let shouldNotifyEmpty = false;
    let scanErrorMsg: string | null = null;
    let cleared: number[] = [];

    try {
      let scan = await api.scanFolder(
        opts.targetFolder,
        usedSort,
        opts.preserveFilename,
        false,
      );
      if (scanSeq !== this.scanToken) return;

      const committedHolder: { value: AppSettings | null } = { value: null };
      let rescanError: unknown = null;
      const saved = await this.persistSettings(
        true,
        async (s, fromReload) => {
          const nextDests: Record<string, string> =
            opts.nextDestMode === 'keep'
              ? fromReload
                ? { ...s.destination_folders, ...prevDests }
                : { ...prevDests }
              : opts.nextDestMode === 'reset'
                ? {}
                : { ...opts.nextDestMode.replace };
          const nextCleared: number[] = [];
          for (const key of Object.keys(nextDests)) {
            if (await api.checkSamePath(nextDests[key], opts.targetFolder)) {
              delete nextDests[key];
              nextCleared.push(Number(key));
            }
          }
          cleared = nextCleared.sort((a, b) => a - b);
          s.source_folder = opts.targetFolder;
          s.destination_folders = nextDests;

          if (s.selected_sort_option !== usedSort) {
            try {
              const resorted = await api.scanFolder(
                opts.targetFolder,
                s.selected_sort_option,
                opts.preserveFilename,
                false,
              );
              if (scanSeq !== this.scanToken) return false;
              scan = resorted;
              usedSort = s.selected_sort_option;
            } catch (scanErr) {
              rescanError = scanErr;
              return false;
            }
          }
          return true;
        },
        {
          applyPatchToPayload: true,
          changesSourceFolder: true,
          refreshSource: true,
          getSourceScanToken: () => scan.scan_dir_token ?? null,
          refreshDestPaths:
            typeof opts.nextDestMode === 'object'
              ? Object.values(opts.nextDestMode.replace)
              : undefined,
          onSaved: (s) => {
            committedHolder.value = s;
          },
        },
      );
      if (rescanError !== null) {
        throw rescanError;
      }
      if (!saved || scanSeq !== this.scanToken) return;

      const resolvedSettings = committedHolder.value;
      this.displayedPhotoPath = null;
      this.displayedPhotoToken = null;
      this.persistedSourceFolderFallback = '';
      this.stateMachine.setSorting(false);
      this.releaseVideoElement();
      this.urlCache.clear();
      void api.clearPhotoCache();

      if (opts.savePreviousWorkspace) {
        this.previousWorkspace = {
          source_folder: prevSource,
          destination_folders: prevDests,
        };
      }
      if (resolvedSettings) {
        this.sourceFolder = resolvedSettings.source_folder;
        this.destinationFolders = { ...resolvedSettings.destination_folders };
      } else {
        this.sourceFolder = opts.targetFolder;
      }
      this.photoList = scan.photos;
      this.currentPhotoIndex = scan.initial_index;
      const skipped = await this.displayCurrentPhoto();
      if (scanSeq !== this.scanToken) return;

      opts.onDoneFeedback(scan, cleared);
      if (skipped > 0) {
        this.setFeedback(`${this.lastFeedback[0]}${this.formatSkipSuffix(skipped)}`, this.lastFeedback[1]);
      }
      succeeded = true;
      shouldNotifyEmpty = opts.notifyEmpty && this.photoList.length === 0;
    } catch (err) {
      if (scanSeq === this.scanToken) {
        scanErrorMsg = String(err);
        this.setFeedback('원본 폴더를 읽지 못했습니다', 'err');
      }
    } finally {
      this.finishBusy(succeeded);
    }

    if (this.isClosingWindow) return;
    if (scanErrorMsg !== null) {
      await this.modals.openNotice('폴더 읽기 오류', scanErrorMsg);
      return;
    }
    if (shouldNotifyEmpty) {
      await this.modals.openNotice('사진이 없습니다', '선택한 원본 폴더에 사진이 없습니다.');
    }
    if (succeeded) {
      opts.afterTransition?.();
    }
  }

  private async applyStartupDrop(resolved: StartupSource): Promise<void> {
    if (!resolved.folder) {
      if (resolved.error) this.setFeedback(resolved.error, 'err');
      return;
    }
    const targetFolder = resolved.folder;
    await this.transitionToFolder({
      targetFolder,
      preserveFilename: resolved.initial_filename,
      notifyEmpty: false,
      nextDestMode: 'keep',
      savePreviousWorkspace: false,
      onDoneFeedback: (scan, cleared) => {
        if (cleared.length > 0) {
          this.setFeedback(`드롭 폴더 열림 (겹치는 [${cleared.join(', ')}] 해제됨)`, 'info');
        } else if (resolved.initial_filename) {
          if (scan.requested_found === false) {
            this.setFeedback(
              `드롭 파일(${resolved.initial_filename})을 찾지 못해 폴더 처음부터 엽니다`,
              'info',
            );
          } else if (
            scan.resolved_filename &&
            scan.resolved_filename.toLowerCase() !== resolved.initial_filename.toLowerCase()
          ) {
            this.setFeedback(
              `드롭 파일 열림: ${resolved.initial_filename} → ${scan.resolved_filename}`,
              'info',
            );
          } else {
            this.setFeedback(
              `드롭 파일 열림: ${scan.resolved_filename ?? resolved.initial_filename}`,
              'info',
            );
          }
        } else {
          this.setFeedback(`드롭 폴더 열림: ${baseName(targetFolder)}`, 'info');
        }
      },
    });
  }

  private finishBusy(succeeded: boolean): void {
    this.stateMachine.endBusy();
    if (!succeeded || this.modals.isOpen()) this.closeRequested = false;
    if (this.closeRequested) {
      void this.closeWindow();
    } else {
      this.renderChrome();
    }
  }

  private async closeWindow(): Promise<void> {
    this.isClosingWindow = true;
    this.cancelPendingAndActivePeekForModal();
    this.stateMachine.startBusy('transition');
    this.renderChrome();
    let destroyed = false;
    try {
      // A previous save may fail and cancel this request before the closing save starts.
      const saved = await this.settingsSaveQueue.enqueue(async () => {
        if (!this.closeRequested || !this.settingsHydrated || this.settingsSaveBlocked) return true;
        await this.captureWindowGeometry();
        return this.persistSettingsInner();
      });
      if (!this.closeRequested) return;
      if (!saved) {
        const exit = await this.modals.openWarningConfirmAsync(
          '설정 저장 실패',
          '설정을 저장하지 못했습니다. 저장하지 않고 창을 닫을까요?',
          '저장하지 않고 종료',
        );
        if (!exit) return;
      }
      await getCurrentWindow().destroy();
      destroyed = true;
      this.releaseVideoElement();
      this.urlCache.clear();
    } catch (err) {
      this.setFeedback(`창을 닫지 못했습니다: ${String(err)}`, 'err');
    } finally {
      if (!destroyed) {
        this.isClosingWindow = false;
        this.finishBusy(false);
      }
    }
  }

  private formatSkipSuffix(skipped: number): string {
    return skipped > 0 ? ` · 불러오기 실패 ${skipped}장 건너뜀` : '';
  }

  private notifyBusy(): void {
    this.setFeedback('파일 작업이 진행 중입니다. 잠시만 기다려주세요', 'info');
  }

  private setFeedback(msg: string, tone: FeedbackTone): void {
    this.lastFeedback = [msg, tone];
    this.el.feedbackLabel.textContent = msg;
    this.el.feedbackLabel.className = `feedback-label tone-${tone}`;
  }

  private renderChrome(): void {
    const labelWithKey = (base: string, action: ShortcutAction) => {
      const k = formatShortcutLabel(this.shortcuts[action]);
      return this.shortcuts[action] ? `${base} (${k})` : base;
    };

    this.el.btnSource.textContent = labelWithKey('원본 폴더', 'select_source_folder');
    this.el.btnDest.textContent = labelWithKey('분류 폴더', 'select_specific_destination_folders');
    this.el.btnShortcuts.textContent = labelWithKey('단축키', 'set_shortcuts');
    this.el.btnUndo.textContent = labelWithKey('실행 취소', 'undo_move');

    const sorting = this.stateMachine.isSorting;
    this.el.btnSort.textContent = labelWithKey(sorting ? '분류 중지' : '분류 시작', 'toggle_sorting_mode');
    this.el.btnSort.className = `btn btn-bold ${sorting ? 'btn-danger' : 'btn-primary'}`;

    const mode = this.stateMachine.mode;
    if (mode === 'moving') {
      this.el.modeBadge.textContent =
        this.stateMachine.activeBusyOp === 'undo'
          ? '복원 중'
          : this.stateMachine.activeBusyOp === 'transition'
            ? '전환 중'
            : '이동 중';
      this.el.modeBadge.className = 'mode-badge badge-moving';
    } else if (this.peekInfo?.mode === 'prev') {
      this.el.modeBadge.textContent = '◀ 직전 비교';
      this.el.modeBadge.className = 'mode-badge badge-peek-prev';
    } else if (this.peekInfo?.mode === 'next') {
      this.el.modeBadge.textContent = '▶ 다음 비교';
      this.el.modeBadge.className = 'mode-badge badge-peek-next';
    } else if (sorting) {
      this.el.modeBadge.textContent = '분류 중';
      this.el.modeBadge.className = 'mode-badge badge-sorting';
    } else {
      this.el.modeBadge.textContent = '대기';
      this.el.modeBadge.className = 'mode-badge badge-idle';
    }

    const mappedCount = Object.keys(this.destinationFolders).length;
    this.el.infoLabel.textContent = `원본 폴더: ${this.sourceFolder || '없음'}  ·  분류 폴더: ${mappedCount}/9`;
    this.el.infoLabel.title = this.sourceFolder;

    const undoKey = this.shortcuts.undo_move;
    this.el.historyLabel.textContent = undoKey
      ? `되돌리기 가능: ${this.moveHistoryCount}건  ·  단축키 ${formatShortcutLabel(undoKey)}`
      : `되돌리기 가능: ${this.moveHistoryCount}건`;

    this.renderDestBar();
    this.renderPhotoMeta();
  }

  private renderDestBar(): void {
    this.el.destBar.innerHTML = '';
    const sorting = this.stateMachine.isSorting;
    for (let slot = 1; slot <= 9; slot += 1) {
      const folderPath = this.destinationFolders[String(slot)];
      const card = document.createElement('div');
      card.className = `slot-card${folderPath ? ' mapped' : ''}${folderPath && sorting ? ' sorting-active' : ''}`;
      card.title = folderPath
        ? `[${slot}] ${baseName(folderPath)}\n${folderPath}\n(우클릭: 재분류 · 휠클릭: 연결 해제)`
        : `[${slot}] 미지정 · 클릭하여 분류 폴더 연결`;

      const cap = document.createElement('span');
      cap.className = 'slot-keycap';
      cap.textContent = String(slot);

      const nameSpan = document.createElement('span');
      nameSpan.className = 'slot-name';
      nameSpan.textContent = folderPath ? baseName(folderPath) : '미지정';

      card.addEventListener('click', () => void this.onSlotLeftClick(slot));
      card.addEventListener('auxclick', (e) => {
        if (e.button === 1) {
          e.preventDefault();
          void this.onSlotMiddleClick(slot);
        }
      });
      card.addEventListener('contextmenu', (e) => {
        e.preventDefault();
        void this.onSlotRightClick(slot);
      });

      card.append(cap, nameSpan);
      this.el.destBar.appendChild(card);
    }
  }

  private formatSidecarSuffix(sidecars?: string[]): string {
    if (!sidecars || sidecars.length === 0) return '';
    const exts: string[] = [];
    for (const name of sidecars) {
      const dot = name.lastIndexOf('.');
      const ext = dot >= 0 ? name.slice(dot + 1).toUpperCase() : '';
      if (ext && !exts.includes(ext)) exts.push(ext);
    }
    return exts.length > 0 ? ` (+${exts.join(', ')})` : '';
  }

  private renderPhotoMeta(): void {
    if (this.peekInfo) {
      const dims = this.peekInfo.dimensions
        ? `  ·  ${this.peekInfo.dimensions[0]}×${this.peekInfo.dimensions[1]}`
        : '';
      const dur = formatDuration(this.peekInfo.durationSec);
      const durSuffix = dur ? `  ·  ${dur}` : '';
      const badgeTags = this.peekInfo.badgeTags || '';
      const prefix =
        this.peekInfo.mode === 'prev'
          ? `[직전 · ${this.peekInfo.folderLabel}]  ·  `
          : `[다음 · ${(this.peekInfo.index ?? 0) + 1} / ${this.photoList.length}]  ·  `;
      const full = `${prefix}${this.peekInfo.name}${badgeTags}${dims}${durSuffix}`;
      this.el.photoMetaLabel.textContent = full;
      this.el.photoMetaLabel.title = full;
      this.el.photoMetaLabel.className = `photo-meta-label peek-${this.peekInfo.mode}`;
      return;
    }

    if (this.photoList.length > 0 && this.currentPhotoIndex < this.photoList.length) {
      const filename = this.photoList[this.currentPhotoIndex];
      const dims = this.currentPhotoDimensions
        ? `  ·  ${this.currentPhotoDimensions[0]}×${this.currentPhotoDimensions[1]}`
        : '';
      const dur =
        this.currentMediaKind === 'video' ? formatDuration(this.currentVideoDurationSec) : '';
      const durSuffix = dur ? `  ·  ${dur}` : '';
      const full = `${this.currentPhotoIndex + 1} / ${this.photoList.length}  ·  ${filename}${this.currentPhotoBadgeTags}${dims}${durSuffix}`;
      const tooltip =
        this.currentPhotoSidecars.length > 0
          ? `${full}  ·  동반 파일: ${this.currentPhotoSidecars.join(', ')}`
          : full;
      this.el.photoMetaLabel.textContent = full;
      this.el.photoMetaLabel.title = tooltip;
      this.el.photoMetaLabel.className = 'photo-meta-label';
    } else {
      this.el.photoMetaLabel.textContent = '사진 없음';
      this.el.photoMetaLabel.title = '';
      this.el.photoMetaLabel.className = 'photo-meta-label muted';
    }
  }

  private async loadPhotoUrl(path: string) {
    const cached = this.urlCache.get(path);
    if (cached) return cached;
    const gen = this.urlCache.getGeneration();
    const meta = await api.getPhotoMeta(path);
    if (isVideoFilename(path) || meta.media_kind === 'video') {
      const entry = {
        mediaKind: 'video' as const,
        url: buildVideoUrl(path, meta.preview_token),
        width: 0,
        height: 0,
        badgeTags: meta.badge_tags || ' [VIDEO]',
        sidecars: meta.sidecars || [],
        previewToken: meta.preview_token,
      };
      this.urlCache.setIfGeneration(path, entry, gen);
      return entry;
    }
    const bytes = await api.getPhotoBytes(path, meta.preview_token);
    const binary: ArrayBuffer =
      bytes instanceof ArrayBuffer
        ? bytes
        : ArrayBuffer.isView(bytes)
          ? new Uint8Array(bytes.buffer, bytes.byteOffset, bytes.byteLength).slice().buffer
          : new Uint8Array(bytes).slice().buffer;
    const blob = new Blob([binary], { type: meta.mime || 'image/jpeg' });
    const url = URL.createObjectURL(blob);
    const entry = {
      mediaKind: 'image' as const,
      url,
      width: meta.width,
      height: meta.height,
      badgeTags: meta.badge_tags || '',
      sidecars: meta.sidecars || [],
      previewToken: meta.preview_token,
    };
    if (!this.urlCache.setIfGeneration(path, entry, gen)) {
      throw new Error('캐시 세대가 만료되었습니다');
    }
    return entry;
  }

  private decodeImageOffscreen(url: string): Promise<void> {
    return new Promise((resolve, reject) => {
      const probe = new Image();
      let settled = false;
      const finish = (ok: boolean, errMsg?: string) => {
        if (settled) return;
        settled = true;
        probe.onload = null;
        probe.onerror = null;
        if (ok) resolve();
        else reject(new Error(errMsg || '이미지 디코드 실패'));
      };
      probe.onload = () => {
        if (typeof probe.decode === 'function') {
          probe
            .decode()
            .then(() => finish(true))
            .catch(() => {
              if (probe.complete && probe.naturalWidth > 0) finish(true);
              else finish(false, '이미지 디코드 실패');
            });
        } else {
          finish(true);
        }
      };
      probe.onerror = () => finish(false, '이미지 로드 실패');
      probe.src = url;
      if (probe.complete) {
        if (probe.naturalWidth > 0) probe.onload?.(new Event('load'));
        else finish(false, '이미지 로드 실패');
      }
    });
  }

  private releaseVideoElement(): void {
    this.cancelPendingVideoWait?.();
    this.cancelPendingVideoWait = null;
    this.activeVideoPath = null;
    this.el.stageVideo.pause();
    this.el.stageVideo.removeAttribute('src');
    this.el.stageVideo.load();
    this.el.stageVideo.classList.add('hidden');
    this.el.stageVideoFallback.classList.add('hidden');
  }

  private showVideoFallback(filename: string, badgeTags: string): void {
    this.el.stageVideo.classList.add('hidden');
    this.el.videoFallbackTitle.textContent = `${filename}${badgeTags}`;
    this.el.videoFallbackBody.textContent =
      '이 동영상 코덱은 브라우저에서 재생할 수 없지만 숫자 키(1~9) 또는 하단 카드로 바로 분류할 수 있습니다.';
    this.el.stageVideoFallback.classList.remove('hidden');
  }

  private showVideoInStage(path: string, url: string): void {
    this.resetZoom();
    this.el.stageImg.classList.add('hidden');
    this.el.stageImg.removeAttribute('src');
    this.el.emptyState.classList.add('hidden');
    this.el.stageVideoFallback.classList.add('hidden');
    this.activeVideoPath = path;
    this.el.stageVideo.muted = this.videoMuted;
    this.el.stageVideo.src = url;
    this.el.stageVideo.classList.remove('hidden');
    void this.el.stageVideo.play().catch(() => {
      // Autoplay fallback or unsupported codec triggers `error` handler cleanly
    });
  }

  private showVideoAndWaitReady(
    path: string,
    url: string,
    filename: string,
    badgeTags: string,
    token: number,
  ): Promise<'ready' | 'fallback' | 'stale'> {
    this.releaseVideoElement();
    this.resetZoom();
    this.el.stageImg.classList.add('hidden');
    this.el.stageImg.removeAttribute('src');
    this.el.emptyState.classList.add('hidden');
    this.el.stageVideoFallback.classList.add('hidden');
    this.activeVideoPath = path;

    const vid = this.el.stageVideo;
    vid.muted = this.videoMuted;
    vid.classList.remove('hidden');

    return new Promise((resolve) => {
      let settled = false;
      let timer: number | null = null;
      const finish = (outcome: 'ready' | 'fallback' | 'stale') => {
        if (settled) return;
        settled = true;
        if (timer !== null) {
          window.clearTimeout(timer);
          timer = null;
        }
        vid.removeEventListener('loadeddata', onReady);
        vid.removeEventListener('canplay', onReady);
        vid.removeEventListener('error', onError);
        this.cancelPendingVideoWait = null;
        resolve(outcome);
      };
      const onReady = () => {
        if (token !== this.displayToken || this.activeVideoPath !== path) {
          finish('stale');
          return;
        }
        finish('ready');
      };
      const onError = () => {
        if (token !== this.displayToken || this.activeVideoPath !== path) {
          finish('stale');
          return;
        }
        this.showVideoFallback(filename, badgeTags);
        finish('fallback');
      };
      this.cancelPendingVideoWait = () => finish('stale');

      vid.addEventListener('loadeddata', onReady);
      vid.addEventListener('canplay', onReady);
      vid.addEventListener('error', onError);
      vid.src = url;
      void vid.play().catch(() => {
        // Unsupported codec or autoplay block resolves cleanly via `error` or timeout fallback
      });

      if (token !== this.displayToken || this.activeVideoPath !== path) {
        finish('stale');
        return;
      }
      if (vid.readyState >= 2) {
        onReady();
        return;
      }
      timer = window.setTimeout(() => {
        if (token !== this.displayToken || this.activeVideoPath !== path) {
          finish('stale');
          return;
        }
        if (vid.readyState >= 2) {
          finish('ready');
        } else {
          this.showVideoFallback(filename, badgeTags);
          finish('fallback');
        }
      }, 4000);
    });
  }

  private showEmptyStage(noSource: boolean): void {
    this.displayedPhotoPath = null;
    this.displayedPhotoToken = null;
    this.resetZoom();
    this.releaseVideoElement();
    this.currentMediaKind = 'image';
    this.currentVideoDurationSec = null;
    this.el.stageImg.classList.add('hidden');
    this.el.stageImg.removeAttribute('src');
    this.el.emptyState.classList.remove('hidden');
    const titleEl = this.el.emptyState.querySelector('.empty-title')!;
    const bodyEl = this.el.emptyState.querySelector('.empty-body')!;
    if (noSource) {
      titleEl.textContent = '원본 폴더를 선택해 사진을 불러오세요';
      bodyEl.innerHTML =
        '상단 <strong>원본 폴더</strong> 버튼이나 폴더·사진 파일 드래그 앤 드롭으로 바로 열 수 있습니다.<br />하단 1~9번 카드에 분류 폴더를 연결한 뒤 숫자 키로 빠르게 분류하세요.';
    } else {
      titleEl.textContent = '분류할 사진이 없습니다';
      bodyEl.textContent = '다른 원본 폴더를 선택하거나 [실행 취소]로 직전 이동을 되돌릴 수 있습니다.';
    }
  }

  private async displayCurrentPhoto(): Promise<number> {
    this.lastDisplaySkippedCount = 0;
    if (this.stateMachine.activePeek !== null) return 0;
    const token = ++this.displayToken;
    this.cancelPendingVideoWait?.();
    this.cancelPendingVideoWait = null;
    this.displayedPhotoPath = null;
    this.displayedPhotoToken = null;
    this.resetZoom();
    if (this.photoList.length > 0 && this.currentPhotoIndex >= this.photoList.length) {
      this.currentPhotoIndex = 0;
    }

    let attempts = 0;
    let skippedCount = 0;
    while (attempts < this.photoList.length) {
      const filename = this.photoList[this.currentPhotoIndex];
      const fullPath = joinPath(this.sourceFolder, filename);
      try {
        const entry = await this.loadPhotoUrl(fullPath);
        if (token !== this.displayToken || this.stateMachine.activePeek !== null) {
          return skippedCount;
        }
        this.currentMediaKind = entry.mediaKind;
        this.currentPhotoBadgeTags = entry.badgeTags;
        this.currentPhotoSidecars = entry.sidecars;
        if (entry.mediaKind === 'video') {
          this.currentPhotoDimensions = null;
          this.currentVideoDurationSec = null;
          const status = await this.showVideoAndWaitReady(
            fullPath,
            entry.url,
            filename,
            entry.badgeTags,
            token,
          );
          if (
            status === 'stale' ||
            token !== this.displayToken ||
            this.stateMachine.activePeek !== null
          ) {
            return skippedCount;
          }
        } else {
          await this.decodeImageOffscreen(entry.url);
          if (token !== this.displayToken || this.stateMachine.activePeek !== null) {
            return skippedCount;
          }
          this.releaseVideoElement();
          this.el.stageImg.src = entry.url;
          this.currentVideoDurationSec = null;
          this.currentPhotoDimensions = [entry.width, entry.height];
          this.el.stageImg.classList.remove('hidden');
          this.el.emptyState.classList.add('hidden');
        }
        if (token !== this.displayToken || this.stateMachine.activePeek !== null) {
          return skippedCount;
        }
        this.displayedPhotoPath = fullPath;
        this.displayedPhotoToken = entry.previewToken;
        this.lastDisplaySkippedCount = skippedCount;
        this.renderChrome();
        if (skippedCount > 0) {
          this.setFeedback(`불러올 수 없는 사진 ${skippedCount}장을 건너뛰었습니다`, 'err');
        }
        this.schedulePreload();
        return skippedCount;
      } catch {
        if (token !== this.displayToken || this.stateMachine.activePeek !== null) {
          return skippedCount;
        }
        skippedCount += 1;
        attempts += 1;
        if (attempts >= this.photoList.length) {
          this.lastDisplaySkippedCount = skippedCount;
          this.currentPhotoDimensions = null;
          this.currentVideoDurationSec = null;
          this.currentPhotoBadgeTags = '';
          this.currentPhotoSidecars = [];
          this.stateMachine.setSorting(false);
          this.showEmptyStage(!this.sourceFolder);
          this.renderChrome();
          if (!this.closeRequested && !this.isClosingWindow) {
            await this.modals.openNotice('오류', '유효한 이미지 또는 동영상 파일을 찾을 수 없습니다.');
          }
          return skippedCount;
        }
        this.currentPhotoIndex = (this.currentPhotoIndex + 1) % this.photoList.length;
      }
    }

    this.lastDisplaySkippedCount = skippedCount;
    this.currentPhotoDimensions = null;
    this.currentVideoDurationSec = null;
    this.currentPhotoBadgeTags = '';
    this.currentPhotoSidecars = [];
    this.showEmptyStage(!this.sourceFolder);
    this.renderChrome();
    return skippedCount;
  }

  private schedulePreload(): void {
    const candidates: string[] = [];
    if (this.photoList.length > 1 && this.sourceFolder) {
      for (const offset of [1, 2]) {
        const idx = (this.currentPhotoIndex + offset) % this.photoList.length;
        if (idx === this.currentPhotoIndex) continue;
        const name = this.photoList[idx];
        const full = joinPath(this.sourceFolder, name);
        if (!isVideoFilename(name) && !candidates.includes(full)) {
          candidates.push(full);
        }
      }
    }
    if (this.lastMovedRecord?.dest_path && !isVideoFilename(this.lastMovedRecord.filename)) {
      candidates.push(this.lastMovedRecord.dest_path);
    }
    if (candidates.length > 0) {
      void api.preloadPhotos(candidates);
    }
  }

  private async reloadPhotos(
    notifyEmpty: boolean,
    preserveFilename?: string | null,
    activate = false,
  ): Promise<ScanFolderPayload | null> {
    const scanSeq = ++this.scanToken;
    this.cancelPendingAndActivePeekStateOnly();
    if (!this.sourceFolder) {
      this.photoList = [];
      this.currentPhotoIndex = 0;
      await this.displayCurrentPhoto();
      return null;
    }
    try {
      const scan = await api.scanFolder(
        this.sourceFolder,
        this.selectedSortOption,
        preserveFilename,
        activate,
        true,
      );
      if (scanSeq !== this.scanToken) return null;
      this.photoList = scan.photos;
      this.currentPhotoIndex = scan.initial_index;
      const skipped = await this.displayCurrentPhoto();
      if (scanSeq !== this.scanToken) return null;
      if (this.photoList.length > 0) {
        this.setFeedback(
          `${this.photoList.length}장의 사진을 불러왔습니다${this.formatSkipSuffix(skipped)}`,
          'info',
        );
      } else {
        this.setFeedback('선택한 원본 폴더에 사진이 없습니다', 'secondary');
        if (notifyEmpty) {
          await this.modals.openNotice('사진이 없습니다', '선택한 원본 폴더에 사진이 없습니다.');
        }
      }
      return scan;
    } catch (err) {
      if (scanSeq !== this.scanToken) return null;
      this.photoList = [];
      this.currentPhotoIndex = 0;
      this.stateMachine.setSorting(false);
      await this.displayCurrentPhoto();
      this.setFeedback('원본 폴더를 읽지 못했습니다', 'err');
      await this.modals.openNotice('폴더 읽기 오류', String(err));
      return null;
    }
  }

  private async selectSourceFolder(): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.notifyBusy();
      return;
    }
    const defaultDir = this.sourceFolder ? await api.getParentDir(this.sourceFolder) : null;
    const folder = await pickFolderDialog('원본 폴더 선택', defaultDir);
    if (!folder) return;
    await this.transitionToFolder({
      targetFolder: folder,
      notifyEmpty: true,
      nextDestMode: 'keep',
      savePreviousWorkspace: false,
      onDoneFeedback: (_scan, cleared) => {
        if (cleared.length > 0) {
          this.setFeedback(
            `새 원본 폴더와 겹치는 분류 폴더 [${cleared.join(', ')}] 연결을 해제했습니다`,
            'info',
          );
        }
      },
    });
  }

  private async onSortChanged(): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.el.sortSelect.value = this.selectedSortOption;
      this.notifyBusy();
      return;
    }
    const prevSort = this.selectedSortOption;
    const nextSort = this.el.sortSelect.value;
    this.el.sortSelect.blur();
    if (this.sourceFolder) {
      const preserve = this.photoList[this.currentPhotoIndex] ?? null;
      const scanSeq = ++this.scanToken;
      this.cancelPendingAndActivePeekStateOnly();
      this.stateMachine.startBusy('transition');
      this.renderChrome();
      let sortErrorMsg: string | null = null;
      let succeeded = false;
      try {
        const scan = await api.scanFolder(this.sourceFolder, nextSort, preserve, false, true);
        if (scanSeq !== this.scanToken) return;
        this.selectedSortOption = nextSort;
        const saved = await this.persistSettings(true, (s) => {
          s.selected_sort_option = nextSort;
        });
        if (!saved) {
          this.selectedSortOption = prevSort;
          this.el.sortSelect.value = prevSort;
          return;
        }
        this.photoList = scan.photos;
        this.currentPhotoIndex = scan.initial_index;
        const skipped = await this.displayCurrentPhoto();
        this.setFeedback(
          `${this.photoList.length}장의 사진을 불러왔습니다${this.formatSkipSuffix(skipped)}`,
          'info',
        );
        succeeded = true;
      } catch (err) {
        if (scanSeq === this.scanToken) {
          this.selectedSortOption = prevSort;
          this.el.sortSelect.value = prevSort;
          sortErrorMsg = String(err);
          this.setFeedback('정렬 중 폴더를 읽지 못했습니다', 'err');
        }
      } finally {
        this.finishBusy(succeeded);
      }
      if (sortErrorMsg !== null) {
        await this.modals.openNotice('폴더 읽기 오류', sortErrorMsg);
      }
      return;
    }

    this.selectedSortOption = nextSort;
    const saved = await this.persistSettings(true, (s) => {
      s.selected_sort_option = nextSort;
    });
    if (!saved) {
      this.selectedSortOption = prevSort;
      this.el.sortSelect.value = prevSort;
    }
  }

  private async onSlotLeftClick(slot: number): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.notifyBusy();
      return;
    }
    if (this.stateMachine.mode === 'peeking' || this.pendingPeek !== null) {
      this.setFeedback('비교 미리보기 키를 뗀 뒤 분류하세요', 'info');
      return;
    }
    if (!this.destinationFolders[String(slot)]) {
      const picked = await pickFolderDialog(`분류 폴더 ${slot} 선택`, this.sourceFolder || null);
      if (!picked) return;
      if (this.sourceFolder && (await api.checkSamePath(picked, this.sourceFolder))) {
        await this.modals.openNotice(
          '분류 폴더 지정 불가',
          '원본 폴더와 같은 폴더는 분류 폴더로 지정할 수 없습니다.',
        );
        return;
      }
      const prevDests = { ...this.destinationFolders };
      this.destinationFolders[String(slot)] = picked;
      this.renderChrome();
      const saved = await this.persistSettings(
        true,
        (s) => {
          s.destination_folders[String(slot)] = picked;
        },
        { refreshDestPaths: [picked] },
      );
      if (!saved) {
        this.destinationFolders = prevDests;
        this.renderChrome();
        return;
      }
      this.setFeedback(`분류 폴더 [${slot}] 연결됨: ${baseName(picked)}`, 'info');
      return;
    }
    if (this.stateMachine.canClassify()) {
      await this.movePhoto(slot);
      return;
    }
    this.setFeedback(`먼저 [분류 시작]을 누른 뒤 ${slot}번 키나 폴더 카드를 사용하세요`, 'info');
  }

  private async onSlotMiddleClick(slot: number): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.notifyBusy();
      return;
    }
    const path = this.destinationFolders[String(slot)];
    if (!path) {
      this.setFeedback(`분류 폴더 [${slot}]은(는) 이미 비어 있습니다`, 'secondary');
      return;
    }
    this.modals.openWarningConfirm(
      '분류 폴더 연결 해제',
      `[${slot}] ${baseName(path)} 분류 폴더 연결을 해제할까요?\n(실제 폴더나 사진 파일은 삭제되지 않습니다.)`,
      '연결 해제',
      async () => {
        const prevDests = { ...this.destinationFolders };
        const prevSorting = this.stateMachine.isSorting;
        delete this.destinationFolders[String(slot)];
        if (Object.keys(this.destinationFolders).length === 0 && this.stateMachine.isSorting) {
          this.stateMachine.setSorting(false);
        }
        this.renderChrome();
        const saved = await this.persistSettings(true, (s) => {
          delete s.destination_folders[String(slot)];
        });
        if (!saved) {
          this.destinationFolders = prevDests;
          this.stateMachine.setSorting(prevSorting);
          this.renderChrome();
          return;
        }
        this.setFeedback(`분류 폴더 [${slot}] 연결을 해제했습니다`, 'info');
      },
    );
  }

  private async onSlotRightClick(slot: number): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.notifyBusy();
      return;
    }
    if (!this.destinationFolders[String(slot)]) {
      this.setFeedback('연결된 분류 폴더 카드에서 우클릭하면 재분류할 수 있습니다', 'info');
      return;
    }
    this.modals.openResortConfirm(slot);
  }

  private async toggleSortingMode(): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.notifyBusy();
      return;
    }
    if (!this.sourceFolder) {
      await this.modals.openNotice('원본 폴더 없음', '먼저 원본 폴더를 선택하세요.');
      return;
    }
    if (Object.keys(this.destinationFolders).length === 0) {
      await this.modals.openNotice('분류 폴더 없음', '적어도 하나의 분류 폴더를 선택하세요.');
      return;
    }
    const nextSorting = !this.stateMachine.isSorting;
    if (nextSorting && this.photoList.length === 0) {
      await this.modals.openNotice('사진이 없습니다', '더 이상 분류할 사진이 없습니다.');
      return;
    }
    this.stateMachine.setSorting(nextSorting);
    this.renderChrome();
    this.setFeedback(
      nextSorting
        ? '분류 중 · 숫자 키(1~9) 또는 하단 폴더 카드로 이동하세요'
        : '분류 대기 상태로 전환했습니다',
      nextSorting ? 'info' : 'secondary',
    );
  }

  private evictUrlCacheForRecord(record: MoveRecord | null): void {
    if (!record) return;
    this.urlCache.delete(record.source_path);
    this.urlCache.delete(record.dest_path);
    const srcDir = parentDir(record.source_path);
    const dstDir = parentDir(record.dest_path);
    for (const sc of record.sidecar_names ?? []) {
      if (srcDir) this.urlCache.delete(joinPath(srcDir, sc));
      if (dstDir) this.urlCache.delete(joinPath(dstDir, sc));
    }
  }

  private async movePhoto(slot: number): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.notifyBusy();
      return;
    }
    if (this.pendingPeek !== null || this.stateMachine.mode === 'peeking') {
      this.setFeedback('비교 미리보기 키를 뗀 뒤 분류하세요', 'info');
      return;
    }
    if (this.currentPhotoIndex >= this.photoList.length) {
      this.stateMachine.setSorting(false);
      this.renderChrome();
      await this.modals.openNotice('사진이 없습니다', '더 이상 분류할 사진이 없습니다.');
      return;
    }
    const destFolder = this.destinationFolders[String(slot)];
    if (!destFolder) return;

    const filename = this.photoList[this.currentPhotoIndex];
    const srcFullPath = joinPath(this.sourceFolder, filename);
    const dstFullPath = joinPath(destFolder, filename);
    const expectedToken = this.displayedPhotoToken;
    if (this.displayedPhotoPath !== srcFullPath || !expectedToken) {
      this.notifyBusy();
      return;
    }

    const destName = baseName(destFolder);
    this.displayedPhotoPath = null;
    this.displayedPhotoToken = null;
    this.resetZoom();
    this.releaseVideoElement();
    this.urlCache.delete(srcFullPath);
    this.urlCache.delete(dstFullPath);
    this.stateMachine.startBusy('move');
    this.renderChrome();
    this.setFeedback(`이동 중: ${filename} → [${slot}] ${destName}`, 'info');

    let finished = false;
    let moveError: string | null = null;
    const prevHistCount = this.moveHistoryCount;
    try {
      const record = await api.movePhoto(
        this.sourceFolder,
        destFolder,
        filename,
        expectedToken,
      );
      this.evictUrlCacheForRecord(record);
      this.lastMovedRecord = record;
      this.moveHistoryCount = await api.getMoveHistoryCount().catch(() => this.moveHistoryCount + 1);
      this.photoList.splice(this.currentPhotoIndex, 1);

      finished = this.photoList.length === 0;
      if (finished) {
        this.stateMachine.setSorting(false);
      } else if (this.currentPhotoIndex >= this.photoList.length) {
        this.currentPhotoIndex = 0;
      }
      const sidecarSuffix = this.formatSidecarSuffix(record.sidecar_names);
      const skipped = await this.displayCurrentPhoto();
      this.setFeedback(
        `이동됨: ${filename}${sidecarSuffix} → [${slot}] ${destName}${this.formatSkipSuffix(skipped)}`,
        'ok',
      );
    } catch (err) {
      moveError = String(err);
      this.urlCache.clear();
      this.moveHistoryCount = await api.getMoveHistoryCount().catch(() => this.moveHistoryCount);
      this.lastMovedRecord = await api.getLastMoved().catch(() => this.lastMovedRecord);
      let skipped = 0;
      if (this.moveHistoryCount > prevHistCount) {
        await this.reloadPhotos(false);
        skipped = this.lastDisplaySkippedCount;
      } else {
        skipped = await this.displayCurrentPhoto();
      }
      this.setFeedback(`이동 실패: ${filename}${this.formatSkipSuffix(skipped)}`, 'err');
    } finally {
      this.finishBusy(moveError === null);
    }

    if (moveError !== null) {
      await this.modals.openNotice('이동 오류', moveError);
    } else if (finished && !this.isClosingWindow) {
      await this.modals.openNotice('완료', '모든 사진이 분류되었습니다.');
    }
  }

  private async undoMove(): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.notifyBusy();
      return;
    }
    if (this.moveHistoryCount === 0) {
      this.setFeedback('실행 취소할 이동 기록이 없습니다', 'info');
      await this.modals.openNotice('실행 취소 불가', '실행 취소할 작업이 없습니다.');
      return;
    }
    this.cancelPendingAndActivePeekStateOnly();

    this.displayedPhotoPath = null;
    this.displayedPhotoToken = null;
    this.resetZoom();
    this.releaseVideoElement();
    this.stateMachine.startBusy('undo');
    this.renderChrome();
    this.setFeedback('직전 이동 복원 중...', 'info');

    const prevRecord = this.lastMovedRecord;
    let undoError: string | null = null;
    try {
      const restored = await api.undoMove();
      this.evictUrlCacheForRecord(prevRecord);
      this.evictUrlCacheForRecord(restored);
      this.moveHistoryCount = await api.getMoveHistoryCount().catch(() => Math.max(0, this.moveHistoryCount - 1));
      this.lastMovedRecord = await api.getLastMoved().catch(() => null);

      const matchesCurrentSource =
        Boolean(this.sourceFolder) &&
        (await api.checkSamePath(joinPath(this.sourceFolder, restored.filename), restored.source_path));
      if (restored.is_partial_recovery || restored.restored_primary === false) {
        if (this.sourceFolder) {
          await this.reloadPhotos(false, restored.restored_primary ? restored.filename : undefined);
        } else {
          await this.displayCurrentPhoto();
        }
      } else if (matchesCurrentSource && !this.photoList.includes(restored.filename)) {
        const insertAt = Math.min(this.currentPhotoIndex, this.photoList.length);
        this.currentPhotoIndex = insertAt;
        this.photoList.splice(insertAt, 0, restored.filename);
        await this.displayCurrentPhoto();
      } else {
        await this.displayCurrentPhoto();
      }
      const sidecarSuffix = this.formatSidecarSuffix(restored.sidecar_names);
      const restoreLabel = restored.is_partial_recovery && !restored.restored_primary
        ? `${restored.filename} 잔여 동반 파일 정리`
        : `${restored.filename}${sidecarSuffix} 복원`;
      this.setFeedback(
        `실행 취소됨: ${restoreLabel}${this.formatSkipSuffix(this.lastDisplaySkippedCount)}`,
        'info',
      );
    } catch (err) {
      undoError = String(err);
      this.urlCache.clear();
      this.moveHistoryCount = await api.getMoveHistoryCount().catch(() => this.moveHistoryCount);
      this.lastMovedRecord = await api.getLastMoved().catch(() => this.lastMovedRecord);
      if (this.sourceFolder) {
        await this.reloadPhotos(false);
      } else {
        await this.displayCurrentPhoto();
      }
      this.setFeedback(
        `실행 취소 실패${this.formatSkipSuffix(this.lastDisplaySkippedCount)}`,
        'err',
      );
    } finally {
      this.finishBusy(undoError === null);
    }

    if (undoError !== null) {
      const isManualRecovery =
        Boolean(this.lastMovedRecord?.has_manual_recovery) ||
        undoError.includes('수동 확인이 필요한 항목');
      if (isManualRecovery) {
        const acked = await this.modals.openWarningConfirmAsync(
          '수동 복구 항목 확인',
          `${undoError}\n\n수동으로 파일 상태를 확인·복구한 뒤 아래 버튼을 누르면 이 수동 복구 항목만 기록에서 해제하고 이전 실행 취소 기록을 계속 사용할 수 있습니다.`,
          '수동 복구 완료(기록 해제)',
        );
        if (acked) {
          this.stateMachine.startBusy('undo');
          this.renderChrome();
          let released = false;
          try {
            this.moveHistoryCount = await api.acknowledgeManualRecovery();
            this.lastMovedRecord = await api.getLastMoved().catch(() => null);
            this.setFeedback('수동 복구 항목 기록을 해제했습니다', 'ok');
            released = true;
          } catch (ackErr) {
            await this.modals.openNotice('수동 복구 해제 오류', String(ackErr));
          } finally {
            this.finishBusy(released);
          }
        }
      } else {
        await this.modals.openNotice('실행 취소 오류', undoError);
      }
    }
  }

  private async refreshCurrentFolder(): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.notifyBusy();
      return;
    }
    if (!this.sourceFolder) {
      this.setFeedback('새로고침할 원본 폴더가 선택되지 않았습니다', 'info');
      return;
    }
    this.urlCache.clear();
    void api.clearPhotoCache();
    const preserve = this.photoList[this.currentPhotoIndex] ?? null;
    this.stateMachine.startBusy('transition');
    this.renderChrome();
    let refreshed: ScanFolderPayload | null = null;
    try {
      refreshed = await this.reloadPhotos(false, preserve);
    } finally {
      this.finishBusy(refreshed !== null);
    }
    if (refreshed !== null && !this.isClosingWindow) {
      this.setFeedback(
        `폴더를 새로고침했습니다 (${this.photoList.length}장)${this.formatSkipSuffix(this.lastDisplaySkippedCount)}`,
        'info',
      );
    }
  }

  private cancelPendingAndActivePeekStateOnly(): void {
    this.peekToken += 1;
    this.pendingPeek = null;
    if (this.stateMachine.activePeek !== null) {
      this.stateMachine.endPeek();
    }
    this.peekTriggerCode = null;
    this.peekInfo = null;
    const prev = this.prePeekFeedback;
    this.prePeekFeedback = null;
    if (prev) {
      this.setFeedback(prev[0], prev[1]);
    }
  }

  private cancelPendingAndActivePeekForModal(): void {
    const hadActivePeek = this.stateMachine.activePeek !== null;
    this.cancelPendingAndActivePeekStateOnly();
    if (hadActivePeek) {
      void this.displayCurrentPhoto();
    }
  }

  private async startPeek(kind: PeekKind, triggerCode: string): Promise<void> {
    if (
      !this.stateMachine.canPeek() ||
      this.stateMachine.activePeek === kind ||
      this.pendingPeek?.kind === kind
    ) {
      return;
    }

    const myToken = ++this.peekToken;
    this.pendingPeek = { kind, triggerCode, token: myToken };
    const isStillPending = () =>
      this.pendingPeek !== null &&
      this.pendingPeek.token === myToken &&
      this.stateMachine.canPeek();

    if (kind === 'prev') {
      const last = this.lastMovedRecord ?? (await api.getLastMoved().catch(() => null));
      if (!isStillPending()) return;
      if (!last) {
        this.pendingPeek = null;
        this.setFeedback('비교할 직전 분류 사진이 없습니다', 'info');
        return;
      }
      try {
        const entry = await this.loadPhotoUrl(last.dest_path);
        if (!isStillPending()) return;
        let folderLabel = baseName(last.dest_folder);
        for (const k of Object.keys(this.destinationFolders)) {
          if (await api.checkSamePath(this.destinationFolders[k], last.dest_folder)) {
            if (!isStillPending()) return;
            folderLabel = `[${k}] ${folderLabel}`;
            break;
          }
        }
        if (!isStillPending()) return;
        if (entry.mediaKind !== 'video') {
          await this.decodeImageOffscreen(entry.url);
          if (!isStillPending()) return;
        }
        this.pendingPeek = null;
        if (!this.stateMachine.startPeek('prev')) return;
        this.displayToken += 1;
        this.cancelPendingVideoWait?.();
        this.cancelPendingVideoWait = null;
        this.displayedPhotoPath = null;
        this.displayedPhotoToken = null;
        this.resetZoom();
        this.prePeekFeedback = [...this.lastFeedback];
        this.peekTriggerCode = triggerCode;
        this.peekInfo = {
          mode: 'prev',
          mediaKind: entry.mediaKind,
          path: last.dest_path,
          name: last.filename,
          badgeTags: entry.badgeTags,
          dimensions: entry.mediaKind === 'video' ? null : [entry.width, entry.height],
          durationSec: null,
          folderLabel,
        };
        if (entry.mediaKind === 'video') {
          this.showVideoInStage(last.dest_path, entry.url);
        } else {
          this.releaseVideoElement();
          this.el.stageImg.src = entry.url;
          this.el.stageImg.classList.remove('hidden');
          this.el.emptyState.classList.add('hidden');
        }
        this.renderChrome();
        this.setFeedback('직전 분류 항목 비교 중 · 키를 떼면 현재 항목으로 돌아옵니다', 'info');
      } catch {
        if (this.pendingPeek?.token === myToken) {
          this.pendingPeek = null;
        }
        this.setFeedback('직전 분류 항목을 불러올 수 없습니다', 'err');
      }
      return;
    }

    if (!this.sourceFolder || this.photoList.length <= 1) {
      if (this.pendingPeek?.token === myToken) {
        this.pendingPeek = null;
      }
      this.setFeedback('비교할 다음 사진이 없습니다', 'info');
      return;
    }
    for (let step = 1; step < this.photoList.length; step += 1) {
      if (!isStillPending()) return;
      const idx = (this.currentPhotoIndex + step) % this.photoList.length;
      const nextName = this.photoList[idx];
      const nextPath = joinPath(this.sourceFolder, nextName);
      try {
        const entry = await this.loadPhotoUrl(nextPath);
        if (!isStillPending()) return;
        if (entry.mediaKind !== 'video') {
          await this.decodeImageOffscreen(entry.url);
          if (!isStillPending()) return;
        }
        this.pendingPeek = null;
        if (!this.stateMachine.startPeek('next')) return;
        this.displayToken += 1;
        this.cancelPendingVideoWait?.();
        this.cancelPendingVideoWait = null;
        this.displayedPhotoPath = null;
        this.displayedPhotoToken = null;
        this.resetZoom();
        this.prePeekFeedback = [...this.lastFeedback];
        this.peekTriggerCode = triggerCode;
        this.peekInfo = {
          mode: 'next',
          mediaKind: entry.mediaKind,
          path: nextPath,
          name: nextName,
          badgeTags: entry.badgeTags,
          dimensions: entry.mediaKind === 'video' ? null : [entry.width, entry.height],
          durationSec: null,
          index: idx,
        };
        if (entry.mediaKind === 'video') {
          this.showVideoInStage(nextPath, entry.url);
        } else {
          this.releaseVideoElement();
          this.el.stageImg.src = entry.url;
          this.el.stageImg.classList.remove('hidden');
          this.el.emptyState.classList.add('hidden');
        }
        this.renderChrome();
        this.setFeedback('다음 예정 항목 비교 중 · 키를 떼면 현재 항목으로 돌아옵니다', 'info');
        return;
      } catch {
        continue;
      }
    }
    if (this.pendingPeek?.token === myToken) {
      this.pendingPeek = null;
    }
    this.setFeedback('비교할 다음 사진이 없습니다', 'info');
  }

  private async endPeek(restoreDisplay: boolean): Promise<void> {
    this.peekToken += 1;
    this.pendingPeek = null;
    if (this.stateMachine.activePeek === null) return;
    this.stateMachine.endPeek();
    this.peekTriggerCode = null;
    this.peekInfo = null;
    const prev = this.prePeekFeedback;
    this.prePeekFeedback = null;
    if (prev) {
      this.setFeedback(prev[0], prev[1]);
    }
    if (restoreDisplay) {
      await this.displayCurrentPhoto();
    } else {
      this.renderChrome();
    }
  }

  private async applyPresetFolders(preset: FolderPreset): Promise<void> {
    if (this.stateMachine.isBusy) return;
    if (!this.sourceFolder) {
      await this.modals.openNotice('원본 폴더 없음', '프리셋을 적용할 원본 폴더를 먼저 선택하세요.');
      return;
    }
    this.stateMachine.startBusy('transition');
    this.renderChrome();
    let applied = false;
    try {
      const res = await api.applyPreset(this.sourceFolder, preset.folders);
      const prevDests = { ...this.destinationFolders };
      this.destinationFolders = res.slots;
      this.renderChrome();
      const saved = await this.persistSettings(
        true,
        (s) => {
          s.destination_folders = { ...res.slots };
        },
        { refreshDestPaths: Object.values(res.slots) },
      );
      if (!saved) {
        this.destinationFolders = prevDests;
        return;
      }
      applied = true;
      this.setFeedback(
        `프리셋 적용: ${preset.name} (신규 생성 ${res.created_count}개, 기존 연결 ${res.reused_count}개)`,
        'ok',
      );
    } catch (err) {
      this.setFeedback('프리셋 적용 실패', 'err');
      await this.modals.openNotice('프리셋 오류', String(err));
    } finally {
      this.finishBusy(applied);
    }
  }

  private async performResortTransition(
    targetFolder: string,
    mode: 'keep' | 'reset_preset' | 'reset_settings',
  ): Promise<void> {
    const folderName = baseName(targetFolder);
    await this.transitionToFolder({
      targetFolder,
      notifyEmpty: mode === 'keep',
      nextDestMode: mode === 'keep' ? 'keep' : 'reset',
      savePreviousWorkspace: true,
      onDoneFeedback: (_scan, cleared) => {
        if (mode === 'keep') {
          this.setFeedback(
            cleared.length > 0
              ? `재분류 전환: ${folderName} (겹치는 [${cleared.join(', ')}] 해제됨)`
              : `재분류 전환: ${folderName}`,
            'info',
          );
        } else if (mode === 'reset_preset') {
          this.setFeedback(`재분류 전환: ${folderName} · 적용할 프리셋을 선택하세요`, 'info');
        } else {
          this.setFeedback(`재분류 전환: ${folderName} · 분류 폴더를 새로 지정하세요`, 'info');
        }
      },
      afterTransition: () => {
        if (mode === 'reset_preset') {
          this.modals.openPresets(true);
        } else if (mode === 'reset_settings') {
          this.modals.openDestSettings();
        }
      },
    });
  }

  private async restorePreviousWorkspace(): Promise<void> {
    if (!this.previousWorkspace) {
      this.setFeedback('되돌아갈 직전 작업 폴더 기록이 없습니다', 'info');
      return;
    }
    const prev = this.previousWorkspace;
    await this.transitionToFolder({
      targetFolder: prev.source_folder,
      notifyEmpty: false,
      nextDestMode: { replace: prev.destination_folders },
      savePreviousWorkspace: true,
      onDoneFeedback: () => {
        this.setFeedback(`직전 작업 폴더로 복귀됨: ${baseName(this.sourceFolder)}`, 'info');
      },
    });
  }

  private async handleKeyDown(e: KeyboardEvent): Promise<void> {
    if (this.modals.isOpen()) {
      this.modals.handleKeyDown(e);
      return;
    }
    if (this.stateMachine.isBusy) {
      e.preventDefault();
      this.notifyBusy();
      return;
    }
    if (e.target instanceof HTMLSelectElement) {
      return;
    }

    if ((e.ctrlKey || e.metaKey) && !e.altKey) {
      const code = resolveCaptureCode(e);
      if (code === 'KeyZ' || e.key.toLowerCase() === 'z' || e.keyCode === 90) {
        e.preventDefault();
        e.stopPropagation();
        if (!e.repeat) {
          await this.undoMove();
        }
      }
      return;
    }
    if (e.altKey) return;

    if (e.code === 'Escape' || e.key === 'Escape') {
      if (this.pendingPeek !== null || this.stateMachine.mode === 'peeking') {
        e.preventDefault();
        e.stopPropagation();
        await this.endPeek(true);
        return;
      }
      if (!this.zoomState.isFit) {
        e.preventDefault();
        e.stopPropagation();
        this.resetZoom();
        this.setFeedback('확대 보기를 해제했습니다 (원본 맞춤)', 'info');
        return;
      }
      if (this.stateMachine.isSorting) {
        e.preventDefault();
        e.stopPropagation();
        this.stateMachine.setSorting(false);
        this.renderChrome();
        this.setFeedback('분류 대기 상태로 전환했습니다 (Esc)', 'secondary');
        return;
      }
    }

    if (e.code === 'F5' && !Object.values(this.shortcuts).includes('F5')) {
      e.preventDefault();
      e.stopPropagation();
      if (!e.repeat) {
        await this.refreshCurrentFolder();
      }
      return;
    }

    const peekMatch = resolvePeekActionFromEvent(e, this.shortcuts);
    if (peekMatch) {
      e.preventDefault();
      e.stopPropagation();
      if (!e.repeat) {
        await this.startPeek(peekMatch.kind, peekMatch.triggerCode);
      }
      return;
    }

    const digit = resolveDigitFromEvent(e);
    if (this.stateMachine.isSorting && digit !== null) {
      e.stopPropagation();
      if (this.pendingPeek !== null || !this.stateMachine.canClassify()) {
        e.preventDefault();
        this.setFeedback('비교 미리보기 키를 뗀 뒤 분류하세요', 'info');
        return;
      }
      if (this.destinationFolders[String(digit)]) {
        e.preventDefault();
        if (!e.repeat) {
          await this.movePhoto(digit);
        }
        return;
      }
    }

    const code = resolveCaptureCode(e);
    if (
      code === 'Space' &&
      this.currentMediaKind === 'video' &&
      this.stateMachine.activePeek === null &&
      this.pendingPeek === null &&
      !this.el.stageVideo.classList.contains('hidden') &&
      !Object.values(this.shortcuts).includes('Space')
    ) {
      e.preventDefault();
      e.stopPropagation();
      if (!e.repeat) {
        if (this.el.stageVideo.paused) {
          void this.el.stageVideo.play().catch(() => {});
        } else {
          this.el.stageVideo.pause();
        }
      }
      return;
    }

    if (!code || !this.stateMachine.canExecuteGlobalShortcut()) return;
    const matchedAction = (Object.keys(this.shortcuts) as ShortcutAction[]).find(
      (act) => act !== 'peek_prev' && act !== 'peek_next' && this.shortcuts[act] === code,
    );
    if (matchedAction) {
      e.preventDefault();
      e.stopPropagation();
      if (!e.repeat) {
        await this.executeAction(matchedAction);
      }
    }
  }

  private async handleKeyUp(e: KeyboardEvent): Promise<void> {
    const peekMatch = resolvePeekActionFromEvent(e, this.shortcuts);
    const code = resolveCaptureCode(e);

    if (
      this.pendingPeek &&
      ((peekMatch && peekMatch.kind === this.pendingPeek.kind) ||
        (code !== null && code === this.pendingPeek.triggerCode))
    ) {
      e.preventDefault();
      this.peekToken += 1;
      this.pendingPeek = null;
      return;
    }

    if (this.stateMachine.activePeek === null) return;
    if (
      (peekMatch && peekMatch.kind === this.stateMachine.activePeek) ||
      (this.peekTriggerCode !== null && code === this.peekTriggerCode)
    ) {
      e.preventDefault();
      await this.endPeek(true);
    }
  }

  private async executeAction(action: ShortcutAction): Promise<void> {
    switch (action) {
      case 'select_source_folder':
        await this.selectSourceFolder();
        break;
      case 'select_specific_destination_folders':
      case 'select_all_destination_folders':
        this.modals.openDestSettings();
        break;
      case 'resort_folder':
        await this.modals.openResortPicker();
        break;
      case 'set_shortcuts':
        this.modals.openShortcuts();
        break;
      case 'toggle_sorting_mode':
        await this.toggleSortingMode();
        break;
      case 'undo_move':
        await this.undoMove();
        break;
      default:
        break;
    }
  }
}

window.addEventListener('DOMContentLoaded', () => {
  const app = new PhotoSorterController();
  void app.mount();
});
