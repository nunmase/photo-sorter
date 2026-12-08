import type { AppMode, ModalKind, PeekKind } from './types';

export class AppStateMachine {
  private baseMode: 'idle' | 'sorting' = 'idle';
  private busyOp: 'move' | 'undo' | 'transition' | null = null;
  private peekKind: PeekKind | null = null;
  private modalStack: ModalKind[] = [];

  get mode(): AppMode {
    if (this.modalStack.length > 0) return 'modal';
    if (this.busyOp !== null) return 'moving';
    if (this.peekKind !== null) return 'peeking';
    return this.baseMode;
  }

  get isSorting(): boolean {
    return this.baseMode === 'sorting';
  }

  get isBusy(): boolean {
    return this.busyOp !== null;
  }

  get activeBusyOp(): 'move' | 'undo' | 'transition' | null {
    return this.busyOp;
  }

  get activePeek(): PeekKind | null {
    return this.peekKind;
  }

  get activeModal(): ModalKind | null {
    return this.modalStack.length > 0 ? this.modalStack[this.modalStack.length - 1] : null;
  }

  setSorting(enabled: boolean): void {
    this.baseMode = enabled ? 'sorting' : 'idle';
  }

  startBusy(op: 'move' | 'undo' | 'transition'): void {
    this.peekKind = null;
    this.busyOp = op;
  }

  endBusy(): void {
    this.busyOp = null;
  }

  startPeek(kind: PeekKind): boolean {
    if (this.modalStack.length > 0 || this.busyOp !== null) {
      return false;
    }
    this.peekKind = kind;
    return true;
  }

  endPeek(): boolean {
    if (this.peekKind === null) return false;
    this.peekKind = null;
    return true;
  }

  pushModal(kind: ModalKind): void {
    this.peekKind = null;
    this.modalStack = this.modalStack.filter((k) => k !== kind);
    this.modalStack.push(kind);
  }

  popModal(kind?: ModalKind): ModalKind | null {
    if (this.modalStack.length === 0) return null;
    if (!kind) {
      return this.modalStack.pop() ?? null;
    }
    const idx = this.modalStack.lastIndexOf(kind);
    if (idx < 0) return null;
    const [removed] = this.modalStack.splice(idx, 1);
    return removed ?? null;
  }

  clearModals(): void {
    this.modalStack = [];
  }

  reset(): void {
    this.baseMode = 'idle';
    this.busyOp = null;
    this.peekKind = null;
    this.modalStack = [];
  }

  canClassify(): boolean {
    return this.mode === 'sorting';
  }

  canPeek(): boolean {
    return this.modalStack.length === 0 && this.busyOp === null;
  }

  canExecuteGlobalShortcut(): boolean {
    return this.modalStack.length === 0 && this.busyOp === null;
  }

  canCaptureKey(): boolean {
    return this.activeModal === 'capturing_key';
  }

  hasActiveModal(): boolean {
    return this.modalStack.length > 0;
  }
}

export class AsyncSerialQueue {
  private tail: Promise<void> = Promise.resolve();

  enqueue<T>(task: () => Promise<T>): Promise<T> {
    const run = this.tail.then(task, task);
    this.tail = run.then(
      () => undefined,
      () => undefined,
    );
    return run;
  }
}
