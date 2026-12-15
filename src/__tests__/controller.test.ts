import { afterEach, expect, it, vi } from 'vitest';

// Use the real DOMContentLoaded, key, button and Tauri close handlers in Node.
// Only the DOM surface used by these flows and the native IPC boundary are faked.
class ElementStub extends EventTarget {
  children: ElementStub[] = [];
  textContent = '';
  className = '';
  value = '';
  style = {};
  classList = { add() {}, remove() {}, contains: () => false };
  set innerHTML(_html: string) { this.children = []; }
  append(...nodes: ElementStub[]) { this.children.push(...nodes); }
  appendChild(node: ElementStub) { this.append(node); }
  click() { this.dispatchEvent(new Event('click')); }
  focus() {}
  blur() {}
  pause() {}
  load() {}
  removeAttribute() {}

  tree(): ElementStub[] {
    return [this, ...this.children.flatMap(child => child.tree())];
  }

  querySelector(selector: string) {
    return this.tree().find(el => el.className.split(' ').includes(selector.slice(1)));
  }
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (err: Error) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

const tick = () => new Promise<void>(resolve => setTimeout(resolve, 0));
const record = {
  filename: 'a.jpg', source_path: 'source\\a.jpg', dest_path: 'old\\a.jpg', dest_folder: 'old',
};
const preset = { slots: { 1: 'new' }, created_count: 1, reused_count: 0 };

async function start() {
  vi.resetModules();
  const nodes = new Map<string, ElementStub>();
  const el = (id: string) => {
    if (!nodes.has(id)) nodes.set(id, new ElementStub());
    return nodes.get(id)!;
  };
  for (const className of ['empty-title', 'empty-body']) {
    el('empty-state').append(Object.assign(new ElementStub(), { className }));
  }
  const modal = () => el('modal-root').tree();
  const title = () => el('modal-root').querySelector('.modal-title')?.textContent;
  const click = (label: string) => modal().find(node => node.textContent === label)!.click();
  const events = new EventTarget();
  const key = (code: string) => {
    events.dispatchEvent(Object.assign(new Event('keydown', { cancelable: true }), { code, key: code }));
  };
  vi.stubGlobal('window', events);
  vi.stubGlobal('document', { getElementById: el, createElement: () => new ElementStub() });
  vi.stubGlobal('HTMLElement', ElementStub);
  vi.stubGlobal('HTMLSelectElement', class {});
  vi.stubGlobal('Image', class { complete = true; naturalWidth = 1; });

  let onClose!: (event: Event) => Promise<void>;
  const win = {
    onDragDropEvent() {},
    onCloseRequested(handler: typeof onClose) { onClose = handler; },
    isMaximized: vi.fn(async () => true),
    destroy: vi.fn(async () => {}),
    async close() {
      const event = new Event('close', { cancelable: true });
      await onClose(event);
      // Tauri destroys the window itself if the handler did not prevent the request.
      if (!event.defaultPrevented) await win.destroy();
    },
  };
  const ipc = {
    init_app: () => ({
      startup: {}, photos: ['a.jpg', 'b.jpg'],
      settings: {
        source_folder: 'source', destination_folders: { 1: 'old' },
        folder_presets: [{ name: 'set', folders: ['new'] }], shortcuts: { resort_folder: 'KeyR' },
      },
    }),
    get_photo_meta: () => ({ preview_token: 'preview', width: 1, height: 1 }),
    get_photo_bytes: () => [0],
    preload_photos() {},
    clear_photo_cache() {},
    get_parent_dir: () => null,
    check_same_path: () => false,
    scan_folder: vi.fn(() => ({ photos: ['a.jpg', 'b.jpg'], initial_index: 0 })),
    get_move_history_count: () => 1,
    get_last_moved: () => ({ ...record, has_manual_recovery: true }),
    count_photos: vi.fn(async () => ({ 1: 2 })),
    apply_preset: vi.fn(async () => preset),
    save_settings: vi.fn(async () => {}),
    move_photo: vi.fn(async (_args: unknown) => record),
    undo_move: vi.fn(async () => record),
    acknowledge_manual_recovery: vi.fn(async () => 0),
  };
  vi.doMock('@tauri-apps/api/window', () => ({ getCurrentWindow: () => win }));
  vi.doMock('@tauri-apps/api/core', () => ({
    invoke: async (command: keyof typeof ipc, args: unknown) => ipc[command](args),
  }));
  vi.doMock('@tauri-apps/plugin-dialog', () => ({ open: async () => 'picked' }));
  await import('../main');
  events.dispatchEvent(new Event('DOMContentLoaded'));
  await tick();
  el('btn-sort').click();
  expect(el('mode-badge').textContent).toBe('분류 중');
  return { ipc, win, el, modal, title, click, key };
}

afterEach(async () => {
  await tick(); // Let any in-flight UI event finish before removing the DOM.
  vi.unstubAllGlobals();
});

it('routes digits to the picker immediately and ignores counts arriving after Escape', async () => {
  const { ipc, key, title } = await start();
  const counts = deferred<{ 1: number }>();
  ipc.count_photos.mockReturnValueOnce(counts.promise);
  key('KeyR');
  expect(ipc.count_photos).toHaveBeenCalledOnce();
  key('Digit1');
  expect(ipc.move_photo).not.toHaveBeenCalled();
  expect(title()).toBe('[1] old 재분류');
  key('Escape');
  key('Escape');
  counts.resolve({ 1: 27 });
  await tick();
  expect(title()).toBeUndefined();
  key('Numpad1');
  expect(ipc.move_photo).toHaveBeenCalledWith(expect.objectContaining({ destFolder: 'old' }));
});

it('updates the picker count without replacing an open confirmation', async () => {
  const { ipc, key, title, modal } = await start();
  const counts = deferred<{ 1: number }>();
  ipc.count_photos.mockReturnValueOnce(counts.promise);
  key('KeyR');
  key('Numpad1');
  counts.resolve({ 1: 27 });
  await tick();
  expect(title()).toBe('[1] old 재분류');
  key('Escape');
  expect(modal().some(node => node.textContent === 'old (27장)')).toBe(true);
});

it.each([true, false])('blocks digits through preset creation and save (saved=%s)', async saved => {
  const { ipc, el, click, key } = await start();
  const apply = deferred<typeof preset>();
  const save = deferred<void>();
  ipc.apply_preset.mockReturnValueOnce(apply.promise);
  ipc.save_settings.mockReturnValueOnce(save.promise);
  el('btn-dest').click();
  click('프리셋');
  click('현재 원본에 적용');
  expect(ipc.apply_preset).toHaveBeenCalledOnce();
  key('Digit1');
  expect(ipc.move_photo).not.toHaveBeenCalled();
  apply.resolve(preset);
  await tick();
  expect(ipc.save_settings).toHaveBeenCalledOnce();
  key('Numpad1');
  expect(ipc.move_photo).not.toHaveBeenCalled();
  if (saved) save.resolve();
  else save.reject(new Error('save failed'));
  await tick();
  key('Digit1');
  expect(ipc.move_photo).toHaveBeenCalledWith(expect.objectContaining({ destFolder: saved ? 'new' : 'old' }));
});

it.each(['move', 'undo'])('keeps the %s error or manual recovery open after a close request', async op => {
  const { ipc, win, el, title, key } = await start();
  const task = deferred<typeof record>();
  if (op === 'undo') {
    key('Digit1');
    await tick();
    ipc.undo_move.mockReturnValueOnce(task.promise);
    el('btn-undo').click();
    expect(ipc.undo_move).toHaveBeenCalledOnce();
  } else {
    ipc.move_photo.mockReturnValueOnce(task.promise);
    key('Digit1');
    expect(ipc.move_photo).toHaveBeenCalledOnce();
  }
  await win.close();
  task.reject(new Error('manual recovery'));
  await tick();
  expect(title()).toBe(op === 'undo' ? '수동 복구 항목 확인' : '이동 오류');
  await win.close();
  expect(win.destroy).not.toHaveBeenCalled();
  key('Escape');
  key('F5');
  await tick();
  expect(ipc.acknowledge_manual_recovery).not.toHaveBeenCalled();
  expect(win.destroy).not.toHaveBeenCalled();
  await win.close();
  expect(win.destroy).toHaveBeenCalledOnce();
});

it.each(['move', 'undo'])('closes once after a successful %s and final settings save', async op => {
  const { ipc, win, el, key } = await start();
  const task = deferred<typeof record>();
  const save = deferred<void>();
  ipc.save_settings.mockReturnValueOnce(save.promise);
  if (op === 'undo') {
    key('Digit1');
    await tick();
    ipc.undo_move.mockReturnValueOnce(task.promise);
    el('btn-undo').click();
  } else {
    ipc.move_photo.mockReturnValueOnce(task.promise);
    key('Digit1');
  }
  void win.close();
  expect(win.destroy).not.toHaveBeenCalled();
  task.resolve(record);
  await tick();
  expect(ipc.save_settings).toHaveBeenCalledOnce();
  key('Digit1');
  el('dest-bar').children[0].click();
  expect(ipc.move_photo).toHaveBeenCalledOnce();
  expect(win.destroy).not.toHaveBeenCalled();
  save.resolve();
  await tick();
  expect(win.destroy).toHaveBeenCalledOnce();
});

it('blocks new file operations and repeated close requests during geometry capture', async () => {
  const { ipc, win, el, key } = await start();
  const geometry = deferred<boolean>();
  win.isMaximized.mockReturnValueOnce(geometry.promise);
  const closing = win.close();
  void win.close();
  key('Digit1');
  el('dest-bar').children[0].click();
  await tick();
  expect(win.destroy).not.toHaveBeenCalled();
  expect(ipc.move_photo).not.toHaveBeenCalled();
  geometry.resolve(true);
  await closing;
  expect(win.destroy).toHaveBeenCalledOnce();
});

it('forgets a pending close when a sort settings save returns early', async () => {
  const { ipc, win, el, key } = await start();
  const save = deferred<void>();
  ipc.save_settings.mockReturnValueOnce(save.promise);
  const select = el('sort-select');
  select.value = '파일 이름 내림차순';
  select.dispatchEvent(new Event('change'));
  await tick();
  expect(ipc.save_settings).toHaveBeenCalledOnce();
  void win.close();
  save.reject(new Error('save failed'));
  await tick();
  key('F5');
  await tick();
  expect(ipc.scan_folder).toHaveBeenCalledTimes(2);
  expect(win.destroy).not.toHaveBeenCalled();
});

it('closes after a pending settings save even if the destination dialog redraws', async () => {
  const { ipc, win, el, click } = await start();
  const save = deferred<void>();
  ipc.save_settings.mockReturnValueOnce(save.promise);
  el('btn-dest').click();
  click('선택');
  await tick();
  expect(ipc.save_settings).toHaveBeenCalledOnce();
  const closing = win.close();
  expect(win.destroy).not.toHaveBeenCalled();
  save.resolve();
  await closing;
  expect(win.destroy).toHaveBeenCalledOnce();
});

it('does not retry a failed pending folder assignment as a closing save', async () => {
  const { ipc, win, el, key, click } = await start();
  const save = deferred<void>();
  ipc.save_settings.mockReturnValueOnce(save.promise);
  el('btn-dest').click();
  click('선택');
  await tick();
  expect(ipc.save_settings).toHaveBeenCalledOnce();
  key('Escape');
  void win.close();
  save.reject(new Error('save failed'));
  await tick();
  expect(ipc.save_settings).toHaveBeenCalledOnce();
  expect(win.destroy).not.toHaveBeenCalled();
  key('Digit1');
  expect(ipc.move_photo).toHaveBeenCalledWith(expect.objectContaining({ destFolder: 'old' }));
});

it('allows cancel and explicit exit without saving if closing settings cannot be saved', async () => {
  const { ipc, win, key, click, title } = await start();
  ipc.save_settings.mockRejectedValue(new Error('save failed'));
  void win.close();
  await tick();
  expect(win.destroy).not.toHaveBeenCalled();
  expect(title()).toBe('설정 저장 실패');
  key('Escape');
  await tick();
  key('Digit1');
  expect(ipc.move_photo).toHaveBeenCalledOnce();
  await tick();
  void win.close();
  await tick();
  click('저장하지 않고 종료');
  await tick();
  expect(win.destroy).toHaveBeenCalledOnce();
});

it('cancels a queued close on failed source change and permits a fresh explicit close', async () => {
  const { ipc, win, el, key } = await start();
  const save = deferred<void>();
  ipc.save_settings.mockReturnValueOnce(save.promise);
  el('btn-source').click();
  await tick();
  expect(ipc.save_settings).toHaveBeenCalledOnce();
  void win.close();
  save.reject(new Error('save failed'));
  await tick();
  key('F5');
  await tick();
  expect(ipc.scan_folder).toHaveBeenCalledTimes(2);
  expect(win.destroy).not.toHaveBeenCalled();
  await win.close();
  expect(win.destroy).toHaveBeenCalledOnce();
});

it('cancels a pending close and restores input if preset creation fails', async () => {
  const { ipc, win, el, click, title, key } = await start();
  const apply = deferred<typeof preset>();
  ipc.apply_preset.mockReturnValueOnce(apply.promise);
  el('btn-dest').click();
  click('프리셋');
  click('현재 원본에 적용');
  void win.close();
  apply.reject(new Error('preset failed'));
  await tick();
  expect(title()).toBe('프리셋 오류');
  key('Escape');
  await tick();
  expect(win.destroy).not.toHaveBeenCalled();
  key('Digit1');
  expect(ipc.move_photo).toHaveBeenCalledWith(expect.objectContaining({ destFolder: 'old' }));
});

it('keeps recovery visible if acknowledging a manual recovery fails during close', async () => {
  const { ipc, win, el, click, title, key } = await start();
  key('Digit1');
  await tick();
  ipc.undo_move.mockRejectedValueOnce(new Error('manual recovery'));
  el('btn-undo').click();
  await tick();
  const ack = deferred<number>();
  ipc.acknowledge_manual_recovery.mockReturnValueOnce(ack.promise);
  click('수동 복구 완료(기록 해제)');
  await tick();
  expect(ipc.acknowledge_manual_recovery).toHaveBeenCalledOnce();
  void win.close();
  ack.reject(new Error('ack failed'));
  await tick();
  expect(title()).toBe('수동 복구 해제 오류');
  expect(win.destroy).not.toHaveBeenCalled();
});
