import { getCurrentWindow, PhysicalPosition, PhysicalSize } from '@tauri-apps/api/window';
import { api, ObjectUrlCache, pickFolderDialog } from './api';
import { baseName, ModalController } from './modals';
import {
  emptyShortcuts,
  formatShortcutLabel,
  normalizeStoredShortcut,
  resolveCaptureCode,
  resolveDigitFromEvent,
  resolvePeekActionFromEvent,
} from './shortcuts';
import { AppStateMachine } from './state';
import type {
  AppSettings,
  FeedbackTone,
  FolderPreset,
  MoveRecord,
  PeekInfo,
  PeekKind,
  ShortcutAction,
  StartupSource,
  WorkspaceSnapshot,
} from './types';

function joinPath(folder: string, filename: string): string {
  if (!folder) return filename;
  const sep = folder.endsWith('\\') || folder.endsWith('/') ? '' : '\\';
  return `${folder}${sep}${filename}`;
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
  private currentPhotoDimensions: [number, number] | null = null;
  private currentPhotoBadgeTags = '';
  private currentPhotoSidecars: string[] = [];
  private moveHistoryCount = 0;
  private lastMovedRecord: MoveRecord | null = null;
  private previousWorkspace: WorkspaceSnapshot | null = null;

  private peekTriggerCode: string | null = null;
  private peekInfo: PeekInfo | null = null;
  private prePeekFeedback: [string, FeedbackTone] | null = null;
  private lastFeedback: [string, FeedbackTone] = [
    '준비됨 · 원본 폴더와 분류 폴더를 선택한 뒤 [분류 시작]을 누르세요',
    'secondary',
  ];
  private resizeTimer: number | null = null;
  private displayToken = 0;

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
    emptyState: document.getElementById('empty-state') as HTMLDivElement,
    stageImg: document.getElementById('stage-img') as HTMLImageElement,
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
      onAssignDestSlot: async (slot, folder) => {
        this.destinationFolders[String(slot)] = folder;
        this.renderChrome();
        await this.persistSettings();
        this.setFeedback(`분류 폴더 [${slot}] 연결됨: ${baseName(folder)}`, 'info');
      },
      onClearDestSlot: async (slot) => {
        delete this.destinationFolders[String(slot)];
        if (Object.keys(this.destinationFolders).length === 0 && this.stateMachine.isSorting) {
          this.stateMachine.setSorting(false);
        }
        this.renderChrome();
        await this.persistSettings();
        this.setFeedback(`분류 폴더 [${slot}] 연결을 해제했습니다`, 'info');
      },
      onClearAllDestSlots: async () => {
        this.destinationFolders = {};
        this.stateMachine.setSorting(false);
        this.renderChrome();
        await this.persistSettings();
        this.setFeedback('모든 분류 폴더 연결을 초기화했습니다', 'info');
      },
      onBatchAssignDestSlots: async (slots) => {
        this.destinationFolders = { ...this.destinationFolders, ...slots };
        this.renderChrome();
        await this.persistSettings();
        this.setFeedback(`${Object.keys(slots).length}개 분류 폴더를 일괄 연결했습니다`, 'info');
      },
      onSavePresets: async (presets) => {
        this.folderPresets = presets.slice(0, 9);
        await this.persistSettings();
      },
      onApplyPresetToCurrent: async (preset) => {
        await this.applyPresetFolders(preset);
      },
      onAssignShortcut: async (action, code) => {
        if (code) {
          (Object.keys(this.shortcuts) as ShortcutAction[]).forEach((k) => {
            if (k !== action && this.shortcuts[k] === code) {
              this.shortcuts[k] = null;
            }
          });
        }
        this.shortcuts[action] = code;
        this.renderChrome();
        await this.persistSettings();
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
    const init = await api.initApp();
    this.hydrateFromSettings(init.settings);

    if (init.startup.folder) {
      const folderName = baseName(init.startup.folder);
      this.photoList = init.photos;
      this.currentPhotoIndex = Math.min(init.initial_index, Math.max(0, init.photos.length - 1));
      if (init.startup.initial_filename) {
        this.setFeedback(`실행 인자 폴더 열림: ${folderName} · ${init.startup.initial_filename}`, 'info');
      } else {
        this.setFeedback(`실행 인자 폴더 열림: ${folderName}`, 'info');
      }
    } else if (init.startup.error) {
      this.setFeedback(init.startup.error, 'err');
      this.photoList = init.photos;
    } else if (init.settings_recovered) {
      this.setFeedback('설정 파일이 손상되어 백업 후 기본값으로 복구했습니다', 'err');
      this.photoList = [];
    } else {
      this.photoList = init.photos;
    }

    await this.applySavedWindowGeometry(init.settings.window_geometry, init.settings.window_state);
    this.renderChrome();
    await this.displayCurrentPhoto();
  }

  private hydrateFromSettings(settings: AppSettings): void {
    this.sourceFolder = settings.source_folder || '';
    this.destinationFolders = { ...(settings.destination_folders || {}) };
    this.folderPresets = settings.folder_presets || [];
    const normalized = emptyShortcuts();
    for (const key of Object.keys(normalized) as ShortcutAction[]) {
      normalized[key] = normalizeStoredShortcut(settings.shortcuts?.[key] ?? null);
    }
    this.shortcuts = normalized;
    this.selectedSortOption = settings.selected_sort_option || '파일 이름 오름차순';
    this.el.sortSelect.value = this.selectedSortOption;
    this.windowGeometry = settings.window_geometry;
    this.windowState = settings.window_state === 'zoomed' ? 'zoomed' : 'normal';
  }

  private buildSettingsPayload(): AppSettings {
    return {
      source_folder: this.sourceFolder,
      destination_folders: { ...this.destinationFolders },
      folder_presets: this.folderPresets,
      shortcuts: { ...this.shortcuts },
      selected_sort_option: this.selectedSortOption,
      window_geometry: this.windowGeometry,
      window_state: this.windowState,
    };
  }

  private async persistSettings(): Promise<void> {
    try {
      await api.saveSettings(this.buildSettingsPayload());
    } catch {
      this.setFeedback('설정을 저장하지 못했습니다', 'err');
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
      const size = await win.outerSize();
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
        const m = /^(\d+)x(\d+)([+-]\d+)([+-]\d+)$/.exec(geom.trim());
        if (m) {
          const w = Math.max(520, Math.min(Number(m[1]), window.screen.availWidth - 40));
          const h = Math.max(400, Math.min(Number(m[2]), window.screen.availHeight - 60));
          const x = Math.max(0, Math.min(Number(m[3]), window.screen.availWidth - w));
          const y = Math.max(0, Math.min(Number(m[4]), window.screen.availHeight - h));
          await win.setSize(new PhysicalSize(w, h));
          await win.setPosition(new PhysicalPosition(x, y));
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

    window.addEventListener('keydown', (e) => void this.handleKeyDown(e));
    window.addEventListener('keyup', (e) => void this.handleKeyUp(e));
    window.addEventListener('blur', () => {
      if (this.stateMachine.activePeek !== null) {
        void this.endPeek(true);
      }
    });

    window.addEventListener('resize', () => {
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
      void win.onCloseRequested(async () => {
        await this.captureWindowGeometry();
        await this.persistSettings();
        this.urlCache.clear();
      });
    } catch {
      // Safe no-op in non-Tauri Vitest runs
    }
  }

  private async applyStartupDrop(resolved: StartupSource): Promise<void> {
    if (!resolved.folder) {
      if (resolved.error) this.setFeedback(resolved.error, 'err');
      return;
    }
    this.sourceFolder = resolved.folder;
    const cleared = await this.clearDestinationOverlaps(resolved.folder);
    this.stateMachine.setSorting(false);
    this.urlCache.clear();
    await this.reloadPhotos(false, resolved.initial_filename);
    await this.persistSettings();
    if (cleared.length > 0) {
      this.setFeedback(`드롭 폴더 열림 (겹치는 [${cleared.join(', ')}] 해제됨)`, 'info');
    } else if (resolved.initial_filename) {
      this.setFeedback(`드롭 파일 열림: ${resolved.initial_filename}`, 'info');
    } else {
      this.setFeedback(`드롭 폴더 열림: ${baseName(resolved.folder)}`, 'info');
    }
  }

  private async clearDestinationOverlaps(sourcePath: string): Promise<number[]> {
    const cleared: number[] = [];
    for (const key of Object.keys(this.destinationFolders)) {
      if (await api.checkSamePath(this.destinationFolders[key], sourcePath)) {
        delete this.destinationFolders[key];
        cleared.push(Number(key));
      }
    }
    return cleared.sort((a, b) => a - b);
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
      this.el.modeBadge.textContent = this.stateMachine.activeBusyOp === 'undo' ? '복원 중' : '이동 중';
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
      const dims = this.peekInfo.dimensions ? `  ·  ${this.peekInfo.dimensions[0]}×${this.peekInfo.dimensions[1]}` : '';
      const badgeTags = this.peekInfo.badgeTags || '';
      const prefix =
        this.peekInfo.mode === 'prev'
          ? `[직전 · ${this.peekInfo.folderLabel}]  ·  `
          : `[다음 · ${(this.peekInfo.index ?? 0) + 1} / ${this.photoList.length}]  ·  `;
      const full = `${prefix}${this.peekInfo.name}${badgeTags}${dims}`;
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
      const full = `${this.currentPhotoIndex + 1} / ${this.photoList.length}  ·  ${filename}${this.currentPhotoBadgeTags}${dims}`;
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
    const [meta, bytes] = await Promise.all([api.getPhotoMeta(path), api.getPhotoBytes(path)]);
    const binary: ArrayBuffer =
      bytes instanceof ArrayBuffer
        ? bytes
        : ArrayBuffer.isView(bytes)
          ? new Uint8Array(bytes.buffer, bytes.byteOffset, bytes.byteLength).slice().buffer
          : new Uint8Array(bytes).slice().buffer;
    const blob = new Blob([binary], { type: meta.mime || 'image/jpeg' });
    const url = URL.createObjectURL(blob);
    const entry = {
      url,
      width: meta.width,
      height: meta.height,
      badgeTags: meta.badge_tags || '',
      sidecars: meta.sidecars || [],
    };
    this.urlCache.set(path, entry);
    return entry;
  }

  private showEmptyStage(noSource: boolean): void {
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

  private async displayCurrentPhoto(): Promise<void> {
    const token = ++this.displayToken;
    while (this.currentPhotoIndex < this.photoList.length) {
      const filename = this.photoList[this.currentPhotoIndex];
      const fullPath = joinPath(this.sourceFolder, filename);
      try {
        const entry = await this.loadPhotoUrl(fullPath);
        if (token !== this.displayToken) return;
        this.currentPhotoDimensions = [entry.width, entry.height];
        this.currentPhotoBadgeTags = entry.badgeTags;
        this.currentPhotoSidecars = entry.sidecars;
        this.el.stageImg.src = entry.url;
        this.el.stageImg.classList.remove('hidden');
        this.el.emptyState.classList.add('hidden');
        this.renderChrome();
        this.schedulePreload();
        return;
      } catch {
        this.currentPhotoIndex += 1;
        if (this.currentPhotoIndex >= this.photoList.length) {
          this.currentPhotoDimensions = null;
          this.currentPhotoBadgeTags = '';
          this.currentPhotoSidecars = [];
          this.stateMachine.setSorting(false);
          this.showEmptyStage(!this.sourceFolder);
          this.renderChrome();
          await this.modals.openNotice('오류', '유효한 이미지 파일을 찾을 수 없습니다.');
          return;
        }
      }
    }

    this.currentPhotoDimensions = null;
    this.currentPhotoBadgeTags = '';
    this.currentPhotoSidecars = [];
    this.showEmptyStage(!this.sourceFolder);
    this.renderChrome();
  }

  private schedulePreload(): void {
    const candidates: string[] = [];
    for (const offset of [1, 2]) {
      const idx = this.currentPhotoIndex + offset;
      if (idx >= 0 && idx < this.photoList.length && this.sourceFolder) {
        candidates.push(joinPath(this.sourceFolder, this.photoList[idx]));
      }
    }
    if (this.lastMovedRecord?.dest_path) {
      candidates.push(this.lastMovedRecord.dest_path);
    }
    if (candidates.length > 0) {
      void api.preloadPhotos(candidates);
    }
  }

  private async reloadPhotos(notifyEmpty: boolean, preserveFilename?: string | null): Promise<void> {
    await this.endPeek(false);
    if (!this.sourceFolder) {
      this.photoList = [];
      this.currentPhotoIndex = 0;
      await this.displayCurrentPhoto();
      return;
    }
    try {
      const scan = await api.scanFolder(this.sourceFolder, this.selectedSortOption, preserveFilename);
      this.photoList = scan.photos;
      this.currentPhotoIndex = scan.initial_index;
      await this.displayCurrentPhoto();
      if (this.photoList.length > 0) {
        this.setFeedback(`${this.photoList.length}장의 사진을 불러왔습니다`, 'info');
      } else {
        this.setFeedback('선택한 원본 폴더에 사진이 없습니다', 'secondary');
        if (notifyEmpty) {
          await this.modals.openNotice('사진이 없습니다', '선택한 원본 폴더에 사진이 없습니다.');
        }
      }
    } catch (err) {
      this.photoList = [];
      this.currentPhotoIndex = 0;
      this.stateMachine.setSorting(false);
      await this.displayCurrentPhoto();
      this.setFeedback('원본 폴더를 읽지 못했습니다', 'err');
      await this.modals.openNotice('폴더 읽기 오류', String(err));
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

    await this.endPeek(false);
    this.stateMachine.setSorting(false);
    this.urlCache.clear();
    void api.clearPhotoCache();
    this.sourceFolder = folder;
    const cleared = await this.clearDestinationOverlaps(folder);
    await this.reloadPhotos(true);
    await this.persistSettings();
    if (cleared.length > 0) {
      this.setFeedback(`새 원본 폴더와 겹치는 분류 폴더 [${cleared.join(', ')}] 연결을 해제했습니다`, 'info');
    }
  }

  private async onSortChanged(): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.notifyBusy();
      return;
    }
    this.selectedSortOption = this.el.sortSelect.value;
    this.el.sortSelect.blur();
    if (this.sourceFolder) {
      const preserve = this.photoList[this.currentPhotoIndex] ?? null;
      await this.reloadPhotos(false, preserve);
    }
    await this.persistSettings();
  }

  private async onSlotLeftClick(slot: number): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.notifyBusy();
      return;
    }
    if (this.stateMachine.mode === 'peeking') {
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
      this.destinationFolders[String(slot)] = picked;
      this.renderChrome();
      await this.persistSettings();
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
        delete this.destinationFolders[String(slot)];
        if (Object.keys(this.destinationFolders).length === 0 && this.stateMachine.isSorting) {
          this.stateMachine.setSorting(false);
        }
        this.renderChrome();
        await this.persistSettings();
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

  private async movePhoto(slot: number): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.notifyBusy();
      return;
    }
    await this.endPeek(false);
    if (this.currentPhotoIndex >= this.photoList.length) {
      this.stateMachine.setSorting(false);
      this.renderChrome();
      await this.modals.openNotice('사진이 없습니다', '더 이상 분류할 사진이 없습니다.');
      return;
    }
    const destFolder = this.destinationFolders[String(slot)];
    if (!destFolder) return;

    const filename = this.photoList[this.currentPhotoIndex];
    const destName = baseName(destFolder);
    this.stateMachine.startBusy('move');
    this.renderChrome();
    this.setFeedback(`이동 중: ${filename} → [${slot}] ${destName}`, 'info');

    try {
      const record = await api.movePhoto(this.sourceFolder, destFolder, filename);
      this.stateMachine.endBusy();
      this.lastMovedRecord = record;
      this.moveHistoryCount += 1;
      this.photoList.splice(this.currentPhotoIndex, 1);

      const finished = this.currentPhotoIndex >= this.photoList.length;
      if (finished) {
        this.stateMachine.setSorting(false);
      }
      const sidecarSuffix = this.formatSidecarSuffix(record.sidecar_names);
      await this.displayCurrentPhoto();
      this.setFeedback(`이동됨: ${filename}${sidecarSuffix} → [${slot}] ${destName}`, 'ok');
      if (finished) {
        await this.modals.openNotice('완료', '모든 사진이 분류되었습니다.');
      }
    } catch (err) {
      this.stateMachine.endBusy();
      this.renderChrome();
      this.setFeedback(`이동 실패: ${filename}`, 'err');
      await this.modals.openNotice('이동 오류', String(err));
    }
  }

  private async undoMove(): Promise<void> {
    if (this.stateMachine.isBusy) {
      this.notifyBusy();
      return;
    }
    await this.endPeek(false);
    if (this.moveHistoryCount === 0) {
      this.setFeedback('실행 취소할 이동 기록이 없습니다', 'info');
      await this.modals.openNotice('실행 취소 불가', '실행 취소할 작업이 없습니다.');
      return;
    }

    this.stateMachine.startBusy('undo');
    this.renderChrome();
    this.setFeedback('직전 이동 복원 중...', 'info');

    try {
      const restored = await api.undoMove();
      this.stateMachine.endBusy();
      this.moveHistoryCount = Math.max(0, this.moveHistoryCount - 1);
      this.lastMovedRecord = await api.getLastMoved().catch(() => null);

      if (
        this.sourceFolder &&
        (await api.checkSamePath(joinPath(this.sourceFolder, restored.filename), restored.source_path)) &&
        !this.photoList.includes(restored.filename)
      ) {
        const insertAt = Math.min(this.currentPhotoIndex, this.photoList.length);
        this.currentPhotoIndex = insertAt;
        this.photoList.splice(insertAt, 0, restored.filename);
        await this.displayCurrentPhoto();
      } else {
        this.renderChrome();
      }
      const sidecarSuffix = this.formatSidecarSuffix(restored.sidecar_names);
      this.setFeedback(`실행 취소됨: ${restored.filename}${sidecarSuffix} 복원`, 'info');
    } catch (err) {
      this.stateMachine.endBusy();
      this.renderChrome();
      this.setFeedback('실행 취소 실패', 'err');
      await this.modals.openNotice('실행 취소 오류', String(err));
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
    await this.reloadPhotos(false, preserve);
    this.setFeedback(`폴더를 새로고침했습니다 (${this.photoList.length}장)`, 'info');
  }

  private async startPeek(kind: PeekKind, triggerCode: string): Promise<void> {
    if (!this.stateMachine.canPeek() || this.stateMachine.activePeek === kind) return;

    if (kind === 'prev') {
      const last = this.lastMovedRecord ?? (await api.getLastMoved().catch(() => null));
      if (!last) {
        this.setFeedback('비교할 직전 분류 사진이 없습니다', 'info');
        return;
      }
      try {
        const entry = await this.loadPhotoUrl(last.dest_path);
        if (!this.stateMachine.startPeek('prev')) return;
        let folderLabel = baseName(last.dest_folder);
        for (const k of Object.keys(this.destinationFolders)) {
          if (await api.checkSamePath(this.destinationFolders[k], last.dest_folder)) {
            folderLabel = `[${k}] ${folderLabel}`;
            break;
          }
        }
        this.prePeekFeedback = [...this.lastFeedback];
        this.peekTriggerCode = triggerCode;
        this.peekInfo = {
          mode: 'prev',
          path: last.dest_path,
          name: last.filename,
          badgeTags: entry.badgeTags,
          dimensions: [entry.width, entry.height],
          folderLabel,
        };
        this.el.stageImg.src = entry.url;
        this.el.stageImg.classList.remove('hidden');
        this.el.emptyState.classList.add('hidden');
        this.renderChrome();
        this.setFeedback('직전 분류 사진 비교 중 · 키를 떼면 현재 사진으로 돌아옵니다', 'info');
      } catch {
        this.setFeedback('직전 분류 사진을 불러올 수 없습니다', 'err');
      }
      return;
    }

    if (!this.sourceFolder || this.currentPhotoIndex + 1 >= this.photoList.length) {
      this.setFeedback('비교할 다음 사진이 없습니다', 'info');
      return;
    }
    for (let idx = this.currentPhotoIndex + 1; idx < this.photoList.length; idx += 1) {
      const nextName = this.photoList[idx];
      const nextPath = joinPath(this.sourceFolder, nextName);
      try {
        const entry = await this.loadPhotoUrl(nextPath);
        if (!this.stateMachine.startPeek('next')) return;
        this.prePeekFeedback = [...this.lastFeedback];
        this.peekTriggerCode = triggerCode;
        this.peekInfo = {
          mode: 'next',
          path: nextPath,
          name: nextName,
          badgeTags: entry.badgeTags,
          dimensions: [entry.width, entry.height],
          index: idx,
        };
        this.el.stageImg.src = entry.url;
        this.el.stageImg.classList.remove('hidden');
        this.el.emptyState.classList.add('hidden');
        this.renderChrome();
        this.setFeedback('다음 예정 사진 비교 중 · 키를 떼면 현재 사진으로 돌아옵니다', 'info');
        return;
      } catch {
        continue;
      }
    }
    this.setFeedback('비교할 다음 사진이 없습니다', 'info');
  }

  private async endPeek(restoreDisplay: boolean): Promise<void> {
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
    if (!this.sourceFolder) {
      await this.modals.openNotice('원본 폴더 없음', '프리셋을 적용할 원본 폴더를 먼저 선택하세요.');
      return;
    }
    try {
      const res = await api.applyPreset(this.sourceFolder, preset.folders);
      this.destinationFolders = res.slots;
      this.renderChrome();
      await this.persistSettings();
      this.setFeedback(
        `프리셋 적용: ${preset.name} (신규 생성 ${res.created_count}개, 기존 연결 ${res.reused_count}개)`,
        'ok',
      );
    } catch (err) {
      this.setFeedback('프리셋 적용 실패', 'err');
      await this.modals.openNotice('프리셋 오류', String(err));
    }
  }

  private async performResortTransition(
    targetFolder: string,
    mode: 'keep' | 'reset_preset' | 'reset_settings',
  ): Promise<void> {
    await this.endPeek(false);
    this.urlCache.clear();
    void api.clearPhotoCache();
    this.previousWorkspace = {
      source_folder: this.sourceFolder,
      destination_folders: { ...this.destinationFolders },
    };
    this.stateMachine.setSorting(false);
    this.sourceFolder = targetFolder;
    const folderName = baseName(targetFolder);

    if (mode === 'keep') {
      const cleared = await this.clearDestinationOverlaps(targetFolder);
      await this.reloadPhotos(true);
      await this.persistSettings();
      this.setFeedback(
        cleared.length > 0
          ? `재분류 전환: ${folderName} (겹치는 [${cleared.join(', ')}] 해제됨)`
          : `재분류 전환: ${folderName}`,
        'info',
      );
    } else if (mode === 'reset_preset') {
      this.destinationFolders = {};
      await this.reloadPhotos(false);
      await this.persistSettings();
      this.setFeedback(`재분류 전환: ${folderName} · 적용할 프리셋을 선택하세요`, 'info');
      this.modals.openPresets(true);
    } else {
      this.destinationFolders = {};
      await this.reloadPhotos(false);
      await this.persistSettings();
      this.setFeedback(`재분류 전환: ${folderName} · 분류 폴더를 새로 지정하세요`, 'info');
      this.modals.openDestSettings();
    }
  }

  private async restorePreviousWorkspace(): Promise<void> {
    if (!this.previousWorkspace) {
      this.setFeedback('되돌아갈 직전 작업 폴더 기록이 없습니다', 'info');
      return;
    }
    const prev = this.previousWorkspace;
    this.previousWorkspace = {
      source_folder: this.sourceFolder,
      destination_folders: { ...this.destinationFolders },
    };
    await this.endPeek(false);
    this.urlCache.clear();
    void api.clearPhotoCache();
    this.stateMachine.setSorting(false);
    this.sourceFolder = prev.source_folder;
    this.destinationFolders = { ...prev.destination_folders };
    await this.clearDestinationOverlaps(this.sourceFolder);
    await this.reloadPhotos(false);
    await this.persistSettings();
    this.setFeedback(`직전 작업 폴더로 복귀됨: ${baseName(this.sourceFolder)}`, 'info');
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

    if ((e.ctrlKey || e.metaKey) && !e.altKey) {
      const code = resolveCaptureCode(e);
      if (code === 'KeyZ' || e.key.toLowerCase() === 'z' || e.keyCode === 90) {
        e.preventDefault();
        await this.undoMove();
      }
      return;
    }
    if (e.altKey) return;

    if (e.code === 'Escape' || e.key === 'Escape') {
      if (this.stateMachine.mode === 'peeking') {
        e.preventDefault();
        await this.endPeek(true);
        return;
      }
      if (this.stateMachine.isSorting) {
        e.preventDefault();
        this.stateMachine.setSorting(false);
        this.renderChrome();
        this.setFeedback('분류 대기 상태로 전환했습니다 (Esc)', 'secondary');
        return;
      }
    }

    if (e.code === 'F5' && !Object.values(this.shortcuts).includes('F5')) {
      e.preventDefault();
      await this.refreshCurrentFolder();
      return;
    }

    const peekMatch = resolvePeekActionFromEvent(e, this.shortcuts);
    if (peekMatch) {
      e.preventDefault();
      if (!e.repeat) {
        await this.startPeek(peekMatch.kind, peekMatch.triggerCode);
      }
      return;
    }

    const digit = resolveDigitFromEvent(e);
    if (this.stateMachine.isSorting && digit !== null) {
      if (!this.stateMachine.canClassify()) {
        e.preventDefault();
        this.setFeedback('비교 미리보기 키를 뗀 뒤 분류하세요', 'info');
        return;
      }
      if (this.destinationFolders[String(digit)]) {
        e.preventDefault();
        await this.movePhoto(digit);
        return;
      }
    }

    const code = resolveCaptureCode(e);
    if (!code || !this.stateMachine.canExecuteGlobalShortcut()) return;
    const matchedAction = (Object.keys(this.shortcuts) as ShortcutAction[]).find(
      (act) => act !== 'peek_prev' && act !== 'peek_next' && this.shortcuts[act] === code,
    );
    if (matchedAction) {
      e.preventDefault();
      await this.executeAction(matchedAction);
    }
  }

  private async handleKeyUp(e: KeyboardEvent): Promise<void> {
    if (this.stateMachine.activePeek === null) return;
    const peekMatch = resolvePeekActionFromEvent(e, this.shortcuts);
    const code = resolveCaptureCode(e);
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
