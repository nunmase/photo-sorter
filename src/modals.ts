import { api, pickFolderDialog } from './api';
import {
  formatShortcutLabel,
  isBindableShortcutCode,
  isImeOrModifierOnlyEvent,
  RESERVED_CLASSIFICATION_CODES,
  RESERVED_PEEK_DEFAULT_CODES,
  resolveCaptureCode,
  SHORTCUT_DEFINITIONS,
} from './shortcuts';
import type { AppStateMachine } from './state';
import type { FolderPreset, ModalKind, PresetMutation, PresetSaveResult, ShortcutAction } from './types';

export type { PresetMutation, PresetSaveResult };

export type ApplyPresetMutationResult =
  | { ok: true; presets: FolderPreset[] }
  | { ok: false; reason: 'duplicate_name' | 'limit_reached'; message: string };

export function applyPresetMutation(
  presets: FolderPreset[],
  mutation: PresetMutation,
): ApplyPresetMutationResult {
  const next = presets.map((p) => ({ name: p.name, folders: [...p.folders] }));
  if (mutation.kind === 'delete') {
    const idx =
      mutation.index >= 0 &&
      mutation.index < next.length &&
      next[mutation.index].name === mutation.name
        ? mutation.index
        : next.findIndex((p) => p.name === mutation.name);
    return {
      ok: true,
      presets: idx >= 0 ? next.filter((_, i) => i !== idx) : next,
    };
  }
  const cloned: FolderPreset = {
    name: mutation.preset.name.trim(),
    folders: [...mutation.preset.folders],
  };
  const normNew = cloned.name.toLowerCase();
  if (mutation.kind === 'update') {
    const idx =
      mutation.index >= 0 &&
      mutation.index < next.length &&
      next[mutation.index].name === mutation.previousName
        ? mutation.index
        : next.findIndex((p) => p.name === mutation.previousName);
    if (next.some((p, i) => i !== idx && p.name.trim().toLowerCase() === normNew)) {
      return {
        ok: false,
        reason: 'duplicate_name',
        message: `'${cloned.name}' 이름의 프리셋이 이미 존재합니다.`,
      };
    }
    if (idx >= 0) {
      next[idx] = cloned;
      return { ok: true, presets: next.slice(0, 9) };
    }
    if (next.length >= 9) {
      return {
        ok: false,
        reason: 'limit_reached',
        message: '프리셋은 최대 9개까지 등록할 수 있습니다.',
      };
    }
    next.push(cloned);
    return { ok: true, presets: next };
  }
  if (next.some((p) => p.name.trim().toLowerCase() === normNew)) {
    return {
      ok: false,
      reason: 'duplicate_name',
      message: `'${cloned.name}' 이름의 프리셋이 이미 존재합니다.`,
    };
  }
  if (next.length >= 9) {
    return {
      ok: false,
      reason: 'limit_reached',
      message: '프리셋은 최대 9개까지 등록할 수 있습니다.',
    };
  }
  next.push(cloned);
  return { ok: true, presets: next };
}

export interface ModalContext {
  modalRoot: HTMLElement;
  stateMachine: AppStateMachine;
  getSourceFolder: () => string;
  getDestinationFolders: () => Record<string, string>;
  getFolderPresets: () => FolderPreset[];
  getShortcuts: () => Record<ShortcutAction, string | null>;
  hasPreviousWorkspace: () => boolean;
  onBeforeOpenModal?: (kind: ModalKind) => void;
  onAssignDestSlot: (slot: number, folder: string) => Promise<void>;
  onClearDestSlot: (slot: number) => Promise<void>;
  onClearAllDestSlots: () => Promise<void>;
  onBatchAssignDestSlots: (slots: Record<string, string>) => Promise<void>;
  onSavePresets: (mutation: PresetMutation) => Promise<PresetSaveResult>;
  onApplyPresetToCurrent: (preset: FolderPreset) => Promise<void>;
  onAssignShortcut: (action: ShortcutAction, code: string | null) => Promise<void>;
  onPerformResort: (targetFolder: string, mode: 'keep' | 'reset_preset' | 'reset_settings') => Promise<void>;
  onRestorePreviousWorkspace: () => Promise<void>;
  onFeedback: (msg: string, tone: 'ok' | 'info' | 'err' | 'secondary') => void;
}

interface ModalFrame {
  kind: ModalKind;
  card: HTMLElement;
  restoreFocus: HTMLElement | null;
  onEscape: () => void;
  onKeyDown?: (e: KeyboardEvent) => boolean;
}

export class ModalController {
  private readonly ctx: ModalContext;
  private frames: ModalFrame[] = [];

  constructor(ctx: ModalContext) {
    this.ctx = ctx;
  }

  isOpen(): boolean {
    return this.frames.length > 0;
  }

  getFrameKinds(): ModalKind[] {
    return this.frames.map((f) => f.kind);
  }

  handleKeyDown(e: KeyboardEvent): boolean {
    if (this.frames.length === 0) return false;
    const top = this.frames[this.frames.length - 1];
    if (top.onKeyDown && top.onKeyDown(e)) {
      e.preventDefault();
      e.stopPropagation();
      return true;
    }
    if (e.code === 'Escape' || e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      top.onEscape();
      return true;
    }
    return true;
  }

  private renderFrame(
    kind: ModalKind,
    card: HTMLElement,
    onEscape: () => void,
    onKeyDown?: (e: KeyboardEvent) => boolean,
  ): void {
    this.ctx.onBeforeOpenModal?.(kind);
    const prevTop = this.frames[this.frames.length - 1];
    if (prevTop && prevTop.kind !== kind) {
      const active = document.activeElement;
      prevTop.restoreFocus =
        active instanceof HTMLElement && prevTop.card.contains(active) ? active : null;
    }
    this.ctx.stateMachine.pushModal(kind);
    this.frames = this.frames.filter((f) => f.kind !== kind);
    this.frames.push({ kind, card, restoreFocus: null, onEscape, onKeyDown });
    this.ctx.modalRoot.innerHTML = '';
    this.ctx.modalRoot.appendChild(card);
    this.ctx.modalRoot.classList.remove('hidden');
  }

  closeCurrent(rerender?: () => void): void {
    const popped = this.frames.pop();
    if (popped) {
      this.ctx.stateMachine.popModal(popped.kind);
    }
    if (this.frames.length === 0) {
      this.ctx.stateMachine.clearModals();
      this.ctx.modalRoot.innerHTML = '';
      this.ctx.modalRoot.classList.add('hidden');
      return;
    }
    if (rerender) {
      rerender();
      return;
    }
    const parent = this.frames[this.frames.length - 1];
    this.ctx.modalRoot.innerHTML = '';
    this.ctx.modalRoot.appendChild(parent.card);
    this.ctx.modalRoot.classList.remove('hidden');
    parent.restoreFocus?.focus();
  }

  closeAll(): void {
    this.frames = [];
    this.ctx.stateMachine.clearModals();
    this.ctx.modalRoot.innerHTML = '';
    this.ctx.modalRoot.classList.add('hidden');
  }

  openNotice(title: string, message: string): Promise<void> {
    return new Promise((resolve) => {
      const done = () => {
        this.closeAll();
        resolve();
      };
      const card = buildCard(title, '', true);
      const body = card.querySelector('.modal-body')!;
      const p = document.createElement('p');
      p.className = 'confirm-msg';
      p.textContent = message;
      body.appendChild(p);

      const okBtn = makeBtn('확인', 'btn-primary', done);
      const footer = card.querySelector('.modal-footer-right')!;
      footer.appendChild(okBtn);

      this.renderFrame('warning_confirm', card, done, (e) => {
        if (e.code === 'Enter' || e.code === 'NumpadEnter' || e.code === 'Space') {
          done();
          return true;
        }
        return false;
      });
      okBtn.focus();
    });
  }

  openWarningConfirm(
    title: string,
    message: string,
    confirmText: string,
    onConfirm: () => Promise<void> | void,
    rerenderParent?: () => void,
  ): void {
    const cancel = () => this.closeCurrent(rerenderParent);
    const confirm = async () => {
      this.closeCurrent();
      await onConfirm();
      if (rerenderParent && this.frames.length > 0) {
        rerenderParent();
      }
    };

    const card = buildCard(title, '', true);
    const body = card.querySelector('.modal-body')!;
    const p = document.createElement('p');
    p.className = 'confirm-msg';
    p.textContent = message;
    body.appendChild(p);

    const cancelBtn = makeBtn('취소 (Esc)', 'btn-secondary', cancel);
    const okBtn = makeBtn(confirmText, 'btn-danger', confirm);
    const right = card.querySelector('.modal-footer-right')!;
    right.append(cancelBtn, okBtn);

    this.renderFrame('warning_confirm', card, cancel, (e) => {
      if (e.code === 'Enter' || e.code === 'NumpadEnter') {
        if (document.activeElement === okBtn) {
          void confirm();
          return true;
        }
        if (document.activeElement === cancelBtn) {
          cancel();
          return true;
        }
        return !(document.activeElement instanceof HTMLButtonElement);
      }
      return false;
    });
    cancelBtn.focus();
  }

  openWarningConfirmAsync(
    title: string,
    message: string,
    confirmText: string,
  ): Promise<boolean> {
    return new Promise((resolve) => {
      let settled = false;
      const settle = (accepted: boolean) => {
        if (settled) return;
        settled = true;
        this.closeCurrent();
        resolve(accepted);
      };

      const card = buildCard(title, '', true);
      const body = card.querySelector('.modal-body')!;
      const p = document.createElement('p');
      p.className = 'confirm-msg';
      p.textContent = message;
      body.appendChild(p);

      const cancelBtn = makeBtn('취소 (Esc)', 'btn-secondary', () => settle(false));
      const okBtn = makeBtn(confirmText, 'btn-danger', () => settle(true));
      const right = card.querySelector('.modal-footer-right')!;
      right.append(cancelBtn, okBtn);

      this.renderFrame('warning_confirm', card, () => settle(false), (e) => {
        if (e.code === 'Enter' || e.code === 'NumpadEnter') {
          if (document.activeElement === okBtn) {
            settle(true);
            return true;
          }
          if (document.activeElement === cancelBtn) {
            settle(false);
            return true;
          }
          return !(document.activeElement instanceof HTMLButtonElement);
        }
        return false;
      });
      cancelBtn.focus();
    });
  }

  openDestSettings(): void {
    const draw = () => {
      const srcFolder = this.ctx.getSourceFolder();
      const dests = this.ctx.getDestinationFolders();
      const card = buildCard(
        '분류 폴더 설정',
        '숫자 키(1~9)에 대응하는 분류 폴더를 지정하거나 프리셋으로 한 번에 구성합니다.',
      );
      const body = card.querySelector('.modal-body')!;

      for (let slot = 1; slot <= 9; slot += 1) {
        const key = String(slot);
        const path = dests[key];
        const row = document.createElement('div');
        row.className = 'modal-row';

        const keycap = document.createElement('span');
        keycap.className = 'slot-keycap';
        keycap.textContent = key;

        const pathSpan = document.createElement('span');
        pathSpan.className = `modal-path${path ? ' mapped' : ''}`;
        pathSpan.textContent = path || '미지정';
        if (path) pathSpan.title = path;

        const pickBtn = makeBtn('선택', 'btn-secondary', async () => {
          const picked = await pickFolderDialog(`분류 폴더 ${slot} 선택`, srcFolder || null);
          if (!picked) return;
          if (srcFolder && (await api.checkSamePath(picked, srcFolder))) {
            this.openNotice(
              '분류 폴더 지정 불가',
              '원본 폴더와 같은 폴더는 분류 폴더로 지정할 수 없습니다.',
            );
            return;
          }
          await this.ctx.onAssignDestSlot(slot, picked);
          if (this.frames.some((f) => f.kind === 'dest_settings')) draw();
        });

        const clearBtn = makeBtn('비우기', 'btn-secondary', async () => {
          await this.ctx.onClearDestSlot(slot);
          if (this.frames.some((f) => f.kind === 'dest_settings')) draw();
        });
        clearBtn.disabled = !path;

        row.append(keycap, pathSpan, pickBtn, clearBtn);
        body.appendChild(row);
      }

      const left = card.querySelector('.modal-footer-left')!;
      const right = card.querySelector('.modal-footer-right')!;
      const presetBtn = makeBtn('프리셋', 'btn-secondary', () => {
        this.openPresets(false, draw);
      });
      const batchBtn = makeBtn('순서대로 일괄 선택', 'btn-secondary', async () => {
        const picked: Record<string, string> = {};
        let currentBase: string | null = srcFolder || null;
        for (let slot = 1; slot <= 9; slot += 1) {
          const folder = await pickFolderDialog(
            `분류 폴더 ${slot} 선택 (취소 시 중단)`,
            currentBase,
          );
          if (!folder) break;
          if (srcFolder && (await api.checkSamePath(folder, srcFolder))) {
            this.ctx.onFeedback('원본 폴더와 같은 폴더는 건너뛰었습니다', 'info');
            continue;
          }
          picked[String(slot)] = folder;
          currentBase = (await api.getParentDir(folder)) || currentBase;
        }
        if (Object.keys(picked).length > 0) {
          await this.ctx.onBatchAssignDestSlots(picked);
        }
        if (this.frames.some((f) => f.kind === 'dest_settings')) draw();
      });
      const resetBtn = makeBtn('모두 초기화', 'btn-danger', () => {
        if (Object.keys(this.ctx.getDestinationFolders()).length === 0) {
          this.ctx.onFeedback('초기화할 분류 폴더가 없습니다', 'secondary');
          return;
        }
        this.openWarningConfirm(
          '모든 분류 폴더 초기화',
          '연결된 1~9 분류 폴더 설정을 모두 해제할까요?\n(실제 폴더나 사진 파일은 삭제되지 않습니다.)',
          '모두 해제',
          async () => {
            await this.ctx.onClearAllDestSlots();
          },
          draw,
        );
      });
      const closeBtn = makeBtn('닫기 (Esc)', 'btn-primary', () => this.closeCurrent());

      left.append(presetBtn, batchBtn, resetBtn);
      right.append(closeBtn);

      this.renderFrame('dest_settings', card, () => this.closeCurrent());
      closeBtn.focus();
    };
    draw();
  }

  openPresets(selectMode: boolean, rerenderParent?: () => void): void {
    const draw = () => {
      const presets = this.ctx.getFolderPresets();
      const subtitle = selectMode
        ? '재분류할 폴더 안에 생성·연결할 하위 폴더 프리셋을 선택하세요.'
        : '자주 쓰는 1~9 분류 폴더 이름을 최대 9개 세트로 저장해 두고 바로 적용할 수 있습니다.';
      const card = buildCard('하위 폴더 프리셋', subtitle);
      const body = card.querySelector('.modal-body')!;

      if (presets.length === 0) {
        const empty = document.createElement('p');
        empty.className = 'confirm-msg';
        empty.textContent = '등록된 프리셋이 없습니다. 아래 [새 프리셋 추가]로 세트를 만드세요.';
        body.appendChild(empty);
      } else {
        presets.forEach((preset, idx) => {
          const row = document.createElement('div');
          row.className = 'modal-row modal-row-wide';

          const label = document.createElement('span');
          label.className = 'modal-path mapped';
          label.textContent = `[${idx + 1}] ${preset.name} (${preset.folders.length}개: ${preset.folders.join(', ')})`;
          label.title = preset.folders.join(', ');

          const applyBtn = makeBtn(
            selectMode ? '적용하기' : '현재 원본에 적용',
            'btn-primary',
            async () => {
              this.closeAll();
              await this.ctx.onApplyPresetToCurrent(preset);
            },
          );

          const actionsWrap = document.createElement('div');
          actionsWrap.style.display = 'flex';
          actionsWrap.style.gap = '6px';
          const editBtn = makeBtn('수정', 'btn-secondary', () => {
            this.openPresetEditor(idx, draw);
          });
          const delBtn = makeBtn('삭제', 'btn-danger', () => {
            this.openWarningConfirm(
              '프리셋 삭제',
              `'${preset.name}' 프리셋을 삭제할까요?`,
              '삭제',
              async () => {
                const res = await this.ctx.onSavePresets({
                  kind: 'delete',
                  name: preset.name,
                  index: idx,
                });
                if (res.ok) {
                  this.ctx.onFeedback(`프리셋 삭제됨: ${preset.name}`, 'info');
                }
              },
              draw,
            );
          });
          actionsWrap.append(editBtn, delBtn);

          row.append(label, applyBtn, actionsWrap);
          body.appendChild(row);
        });
      }

      const left = card.querySelector('.modal-footer-left')!;
      const right = card.querySelector('.modal-footer-right')!;
      const addBtn = makeBtn('새 프리셋 추가', 'btn-secondary', () => {
        if (presets.length >= 9) {
          this.ctx.onFeedback('프리셋은 최대 9개까지 등록할 수 있습니다', 'info');
          return;
        }
        this.openPresetEditor(null, draw);
      });
      const closeBtn = makeBtn('닫기 (Esc)', 'btn-secondary', () => this.closeCurrent(rerenderParent));
      left.append(addBtn);
      right.append(closeBtn);

      this.renderFrame('presets', card, () => this.closeCurrent(rerenderParent));
    };
    draw();
  }

  private openPresetEditor(editIndex: number | null, rerenderPresets: () => void): void {
    const presets = this.ctx.getFolderPresets();
    const existing = editIndex !== null ? presets[editIndex] : null;

    const card = buildCard(
      existing ? '프리셋 수정' : '새 프리셋 추가',
      '1~9번 슬롯에 매핑할 하위 폴더 이름을 쉼표 또는 줄바꿈으로 최대 9개 입력하세요.',
      true,
    );
    const body = card.querySelector('.modal-body')!;

    const nameLbl = document.createElement('label');
    nameLbl.className = 'field-label';
    nameLbl.textContent = '프리셋 이름';
    const nameInput = document.createElement('input');
    nameInput.className = 'input-field';
    nameInput.value = existing ? existing.name : '';
    nameInput.placeholder = '예: 행사 기본 분류';

    const listLbl = document.createElement('label');
    listLbl.className = 'field-label';
    listLbl.textContent = '하위 폴더 목록 (1~9개)';
    const listArea = document.createElement('textarea');
    listArea.className = 'textarea-field';
    listArea.value = existing ? existing.folders.join(', ') : '';
    listArea.placeholder = '예: 베스트, 보류, 삭제후보';

    const errMsg = document.createElement('div');
    errMsg.className = 'confirm-msg';
    errMsg.style.color = 'var(--status-err)';
    errMsg.textContent = '';

    body.append(nameLbl, nameInput, listLbl, listArea, errMsg);

    const cancel = () => this.closeCurrent(rerenderPresets);
    const save = async () => {
      const presetName = nameInput.value.trim();
      if (!presetName) {
        errMsg.textContent = '프리셋 이름을 입력하세요.';
        nameInput.focus();
        return;
      }
      try {
        const folders = await api.validatePresetText(listArea.value);
        const item = { name: presetName, folders };
        const mutation: PresetMutation =
          editIndex !== null
            ? {
                kind: 'update',
                previousName: presets[editIndex]?.name ?? presetName,
                index: editIndex,
                preset: item,
              }
            : { kind: 'add', preset: item };
        const res = await this.ctx.onSavePresets(mutation);
        if (!res.ok) {
          errMsg.textContent = res.error || '설정을 저장하지 못했습니다.';
          return;
        }
        this.ctx.onFeedback(`프리셋 저장됨: ${presetName}`, 'ok');
        this.closeCurrent(rerenderPresets);
      } catch (err) {
        errMsg.textContent = String(err);
      }
    };

    const right = card.querySelector('.modal-footer-right')!;
    const cancelBtn = makeBtn('취소 (Esc)', 'btn-secondary', cancel);
    const saveBtn = makeBtn('저장 (Ctrl+Enter)', 'btn-primary', save);
    right.append(cancelBtn, saveBtn);

    nameInput.addEventListener('keydown', (e) => {
      if ((e.code === 'Enter' || e.code === 'NumpadEnter') && !e.ctrlKey) {
        e.preventDefault();
        listArea.focus();
      }
    });

    this.renderFrame('preset_editor', card, cancel, (e) => {
      if ((e.ctrlKey || e.metaKey) && (e.code === 'Enter' || e.code === 'NumpadEnter')) {
        void save();
        return true;
      }
      return false;
    });
    nameInput.focus();
  }

  openShortcuts(): void {
    let capturingAction: ShortcutAction | null = null;
    const exitCapture = () => {
      capturingAction = null;
      this.frames = this.frames.filter((f) => f.kind !== 'capturing_key');
      this.ctx.stateMachine.popModal('capturing_key');
    };

    const draw = () => {
      const shortcuts = this.ctx.getShortcuts();
      const card = buildCard(
        '단축키 설정',
        '숫자 1~9(분류)와 ←/→(기본 비교)는 예약되어 있으며, 지정 대기 중 Esc로 취소할 수 있습니다.',
      );
      const body = card.querySelector('.modal-body')!;

      if (capturingAction) {
        const def = SHORTCUT_DEFINITIONS.find((d) => d.action === capturingAction);
        const banner = document.createElement('div');
        banner.className = 'modal-banner';
        banner.textContent = `'${def?.label ?? capturingAction}' 단축키 입력 대기 중 · 원하는 키를 누르세요 (Esc: 취소)`;
        body.appendChild(banner);
      }

      for (const item of SHORTCUT_DEFINITIONS) {
        const row = document.createElement('div');
        row.className = 'modal-row';
        row.style.gridTemplateColumns = 'minmax(160px, 1fr) auto auto auto';

        const label = document.createElement('span');
        label.className = 'modal-path mapped';
        label.textContent = item.label;

        const badge = document.createElement('span');
        badge.className = 'shortcut-badge';
        const isWaiting = capturingAction === item.action;
        badge.textContent = isWaiting ? '입력 대기' : formatShortcutLabel(shortcuts[item.action]);

        const assignBtn = makeBtn('지정', 'btn-secondary', () => {
          capturingAction = item.action;
          draw();
        });

        const clearBtn = makeBtn('비우기', 'btn-secondary', async () => {
          exitCapture();
          await this.ctx.onAssignShortcut(item.action, null);
          if (this.frames.some((f) => f.kind === 'shortcuts')) {
            draw();
          }
        });
        clearBtn.disabled = !shortcuts[item.action];

        row.append(label, badge, assignBtn, clearBtn);
        body.appendChild(row);
      }

      const right = card.querySelector('.modal-footer-right')!;
      const closeBtn = makeBtn('닫기 (Esc)', 'btn-primary', () => {
        exitCapture();
        this.closeCurrent();
      });
      right.append(closeBtn);

      this.renderFrame(
        capturingAction ? 'capturing_key' : 'shortcuts',
        card,
        () => {
          if (capturingAction) {
            exitCapture();
            draw();
          } else {
            this.closeCurrent();
          }
        },
        (e) => {
          if (!capturingAction) return false;
          if (e.code === 'Escape' || e.key === 'Escape') {
            exitCapture();
            this.ctx.onFeedback('단축키 지정을 취소했습니다', 'info');
            draw();
            return true;
          }
          if (isImeOrModifierOnlyEvent(e)) {
            return true;
          }
          const code = resolveCaptureCode(e);
          if (!code || RESERVED_CLASSIFICATION_CODES.has(code)) {
            this.ctx.onFeedback('숫자 1~9는 사진 분류 전용이라 단축키로 지정할 수 없습니다', 'err');
            exitCapture();
            draw();
            return true;
          }
          if (RESERVED_PEEK_DEFAULT_CODES.has(code)) {
            this.ctx.onFeedback('← / → 방향키는 비교 미리보기 기본 키라 지정할 수 없습니다', 'err');
            exitCapture();
            draw();
            return true;
          }
          if (!isBindableShortcutCode(code)) {
            this.ctx.onFeedback(`사용할 수 없는 시스템 키입니다: ${code}`, 'err');
            exitCapture();
            draw();
            return true;
          }
          const targetAction = capturingAction;
          exitCapture();
          void this.ctx.onAssignShortcut(targetAction, code).then(() => {
            if (this.frames.some((f) => f.kind === 'shortcuts')) {
              draw();
            }
          });
          return true;
        },
      );
    };
    draw();
  }

  async openResortPicker(): Promise<void> {
    const dests = this.ctx.getDestinationFolders();
    const mappedSlots = Object.keys(dests)
      .map((k) => Number(k))
      .filter((n) => n >= 1 && n <= 9)
      .sort((a, b) => a - b);

    if (mappedSlots.length === 0) {
      if (this.ctx.hasPreviousWorkspace()) {
        await this.ctx.onRestorePreviousWorkspace();
      } else {
        this.ctx.onFeedback('재분류할 연결된 분류 폴더가 없습니다', 'info');
      }
      return;
    }

    let counts: Record<string, number> | null = null;
    const labels = new Map<number, HTMLElement>();
    const updateLabel = (label: HTMLElement, slot: number) => {
      const count = counts ? counts[slot] ?? '?' : '…';
      label.textContent = `${baseName(dests[slot])} (${count}장)`;
    };
    let selectedIdx = 0;

    const draw = () => {
      const card = buildCard(
        '분류 폴더 재분류 대상 선택',
        '←/→/↑/↓ + Enter 또는 숫자 키(1~9)로 폴더를 선택하세요. 0: 직전 폴더 복귀 · Esc: 취소',
      );
      const body = card.querySelector('.modal-body')!;

      mappedSlots.forEach((slotNum, idx) => {
        const folderPath = dests[String(slotNum)];
        const row = document.createElement('div');
        row.className = `modal-row${idx === selectedIdx ? ' selected' : ''}`;
        row.style.cursor = 'pointer';
        row.style.gridTemplateColumns = 'auto minmax(140px, 1fr) auto';
        row.onclick = () => this.openResortConfirm(slotNum, draw);

        const cap = document.createElement('span');
        cap.className = 'slot-keycap';
        cap.textContent = String(slotNum);

        const label = document.createElement('span');
        label.className = 'modal-path mapped';
        labels.set(slotNum, label);
        updateLabel(label, slotNum);
        label.title = folderPath;

        const goBtn = makeBtn('열기', 'btn-secondary', () => {
          this.openResortConfirm(slotNum, draw);
        });
        row.append(cap, label, goBtn);
        body.appendChild(row);
      });

      const left = card.querySelector('.modal-footer-left')!;
      const right = card.querySelector('.modal-footer-right')!;
      if (this.ctx.hasPreviousWorkspace()) {
        const restoreBtn = makeBtn('[0] 직전 폴더로 복귀', 'btn-secondary', async () => {
          this.closeAll();
          await this.ctx.onRestorePreviousWorkspace();
        });
        left.append(restoreBtn);
      }
      const closeBtn = makeBtn('닫기 (Esc)', 'btn-secondary', () => this.closeCurrent());
      right.append(closeBtn);

      this.renderFrame(
        'resort_picker',
        card,
        () => this.closeCurrent(),
        (e) => {
          if (e.code === 'ArrowUp' || e.code === 'ArrowLeft') {
            selectedIdx = (selectedIdx - 1 + mappedSlots.length) % mappedSlots.length;
            draw();
            return true;
          }
          if (e.code === 'ArrowDown' || e.code === 'ArrowRight') {
            selectedIdx = (selectedIdx + 1) % mappedSlots.length;
            draw();
            return true;
          }
          if (e.code === 'Enter' || e.code === 'NumpadEnter' || e.code === 'Space') {
            this.openResortConfirm(mappedSlots[selectedIdx], draw);
            return true;
          }
          if (e.code === 'Digit0' || e.code === 'Numpad0') {
            if (this.ctx.hasPreviousWorkspace()) {
              this.closeAll();
              void this.ctx.onRestorePreviousWorkspace();
            }
            return true;
          }
          const digitMatch = /^(?:Digit|Numpad)([1-9])$/.exec(e.code);
          if (digitMatch) {
            const target = Number(digitMatch[1]);
            if (mappedSlots.includes(target)) {
              this.openResortConfirm(target, draw);
            }
            return true;
          }
          return false;
        },
      );
    };
    // Claim keyboard input before IPC. A late count must never reopen a dismissed picker.
    draw();
    counts = await api.countPhotos(dests).catch(() => ({}));
    labels.forEach(updateLabel);
  }

  openResortConfirm(slotNum: number, rerenderPicker?: () => void): void {
    const destPath = this.ctx.getDestinationFolders()[String(slotNum)];
    if (!destPath) return;

    const run = async (mode: 'keep' | 'reset_preset' | 'reset_settings') => {
      this.closeAll();
      await this.ctx.onPerformResort(destPath, mode);
    };

    const card = buildCard(
      `[${slotNum}] ${baseName(destPath)} 재분류`,
      '이 폴더를 새 원본 폴더로 전환할 때 1~9 분류 폴더 구성을 어떻게 할지 선택하세요.',
      true,
    );
    const body = card.querySelector('.modal-body')!;
    const pathP = document.createElement('div');
    pathP.className = 'modal-path';
    pathP.textContent = destPath;
    body.appendChild(pathP);

    const opts = document.createElement('div');
    opts.className = 'resort-options';
    const b1 = makeBtn('[1] 현재 1~9 분류 폴더 유지', 'btn-secondary resort-opt-btn', () => run('keep'));
    const b2 = makeBtn(
      '[2] 초기화 후 프리셋으로 하위 폴더 적용',
      'btn-primary resort-opt-btn',
      () => run('reset_preset'),
    );
    const b3 = makeBtn(
      '[3] 초기화 후 분류 폴더 설정창 열기',
      'btn-secondary resort-opt-btn',
      () => run('reset_settings'),
    );
    opts.append(b1, b2, b3);
    body.appendChild(opts);

    const cancel = () => this.closeCurrent(rerenderPicker);
    const right = card.querySelector('.modal-footer-right')!;
    right.append(makeBtn('취소 (Esc)', 'btn-secondary', cancel));

    this.renderFrame('resort_confirm', card, cancel, (e) => {
      if (e.code === 'Digit1' || e.code === 'Numpad1') {
        void run('keep');
        return true;
      }
      if (e.code === 'Digit2' || e.code === 'Numpad2') {
        void run('reset_preset');
        return true;
      }
      if (e.code === 'Digit3' || e.code === 'Numpad3') {
        void run('reset_settings');
        return true;
      }
      return false;
    });
    b1.focus();
  }
}

export function baseName(folderPath: string): string {
  const trimmed = folderPath.replace(/[\\/]+$/, '');
  const parts = trimmed.split(/[\\/]/);
  return parts[parts.length - 1] || folderPath;
}

function buildCard(title: string, subtitle: string, narrow = false): HTMLElement {
  const card = document.createElement('div');
  card.className = `modal-card${narrow ? ' modal-narrow' : ''}`;

  const header = document.createElement('div');
  header.className = 'modal-header';
  const h = document.createElement('h2');
  h.className = 'modal-title';
  h.textContent = title;
  header.appendChild(h);
  if (subtitle) {
    const sub = document.createElement('p');
    sub.className = 'modal-subtitle';
    sub.textContent = subtitle;
    header.appendChild(sub);
  }

  const body = document.createElement('div');
  body.className = 'modal-body';

  const footer = document.createElement('div');
  footer.className = 'modal-footer';
  const left = document.createElement('div');
  left.className = 'modal-footer-left';
  const right = document.createElement('div');
  right.className = 'modal-footer-right';
  footer.append(left, right);

  card.append(header, body, footer);
  return card;
}

function makeBtn(
  label: string,
  cls: string,
  onClick: () => void | Promise<void>,
): HTMLButtonElement {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = `btn ${cls}`;
  btn.textContent = label;
  btn.addEventListener('click', () => {
    void onClick();
  });
  return btn;
}
