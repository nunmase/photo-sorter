import { describe, expect, it } from 'vitest';
import { isVideoFilename, ObjectUrlCache } from '../api';
import { applyPresetMutation } from '../modals';
import {
  codesConflictForActions,
  emptyShortcuts,
  formatShortcutLabel,
  isBindableShortcutCode,
  isImeOrModifierOnlyEvent,
  normalizeStoredShortcut,
  resolveDigitFromEvent,
  resolvePeekActionFromEvent,
  sanitizeShortcutsMap,
} from '../shortcuts';
import { AppStateMachine, AsyncSerialQueue } from '../state';
import { computeRestoredWindowRect, parseGeometryString } from '../windowGeometry';
import {
  clampZoomOffsets,
  computeOneToOneScale,
  FIT_ZOOM_STATE,
  formatZoomLabel,
  zoomAroundPoint,
  zoomToOneToOne,
} from '../zoom';

describe('AppStateMachine', () => {
  it('enforces priority MODAL > MOVING > PEEKING > SORTING > IDLE', () => {
    const sm = new AppStateMachine();
    expect(sm.mode).toBe('idle');
    expect(sm.canClassify()).toBe(false);

    sm.setSorting(true);
    expect(sm.mode).toBe('sorting');
    expect(sm.canClassify()).toBe(true);

    expect(sm.startPeek('prev')).toBe(true);
    expect(sm.mode).toBe('peeking');
    expect(sm.canClassify()).toBe(false);
    expect(sm.endPeek()).toBe(true);
    expect(sm.mode).toBe('sorting');

    sm.startBusy('move');
    expect(sm.mode).toBe('moving');
    expect(sm.canClassify()).toBe(false);
    expect(sm.canPeek()).toBe(false);
    expect(sm.canExecuteGlobalShortcut()).toBe(false);
    sm.endBusy();
    expect(sm.mode).toBe('sorting');

    sm.startPeek('next');
    sm.pushModal('shortcuts');
    sm.pushModal('capturing_key');
    expect(sm.mode).toBe('modal');
    expect(sm.activePeek).toBeNull();
    expect(sm.canCaptureKey()).toBe(true);

    sm.popModal('capturing_key');
    expect(sm.activeModal).toBe('shortcuts');
    sm.popModal('shortcuts');
    expect(sm.mode).toBe('sorting');

    sm.startBusy('transition');
    expect(sm.mode).toBe('moving');
    expect(sm.activeBusyOp).toBe('transition');
    expect(sm.canClassify()).toBe(false);
    expect(sm.canPeek()).toBe(false);
    expect(sm.canExecuteGlobalShortcut()).toBe(false);
    sm.endBusy();
    expect(sm.mode).toBe('sorting');
  });
});

describe('shortcuts & IME independence', () => {
  it('handles Korean IME Process events via physical code, legacy migration, and peek aliases', () => {
    // Korean IME typing 'ㅁ' produces key:'Process', code:'KeyA', keyCode:229 -> NOT blocked as IME toggle
    expect(
      isImeOrModifierOnlyEvent({ code: 'KeyA', key: 'Process', keyCode: 229 }),
    ).toBe(false);
    // Hangul key toggle IS ignored
    expect(
      isImeOrModifierOnlyEvent({ code: 'Lang1', key: 'HangulMode', keyCode: 21 }),
    ).toBe(true);

    expect(resolveDigitFromEvent({ code: 'Numpad4', key: 'Process', keyCode: 229 })).toBe(4);
    expect(resolveDigitFromEvent({ code: 'Digit9', key: '9', keyCode: 57 })).toBe(9);

    // Reserved keys rejected
    expect(isBindableShortcutCode('Digit1')).toBe(false);
    expect(isBindableShortcutCode('ArrowLeft')).toBe(false);
    expect(isBindableShortcutCode('Escape')).toBe(false);
    expect(isBindableShortcutCode('KeyZ')).toBe(true);
    expect(isBindableShortcutCode('Numpad0')).toBe(true);

    // Legacy settings.json migration + human-readable labels
    expect(normalizeStoredShortcut('a')).toBe('KeyA');
    expect(normalizeStoredShortcut('KP_0')).toBe('Numpad0');
    expect(normalizeStoredShortcut('period')).toBe('Period');
    expect(formatShortcutLabel('KeyZ')).toBe('Z');
    expect(formatShortcutLabel('Numpad0')).toBe('Num0');

    const sc = emptyShortcuts();
    sc.peek_prev = 'Numpad0';
    sc.peek_next = 'NumpadDecimal';
    expect(resolvePeekActionFromEvent({ code: 'Digit0', key: '0' }, sc)?.kind).toBe('prev');
    expect(resolvePeekActionFromEvent({ code: 'Period', key: '.' }, sc)?.kind).toBe('next');
    expect(resolvePeekActionFromEvent({ code: 'ArrowRight', key: 'ArrowRight' }, sc)?.kind).toBe('next');

    // NumLock-off Numpad4 emits key:'ArrowLeft' & keyCode:37, yet physical code Numpad4 MUST classify as 4, not peek
    const numlockOffEvent = { code: 'Numpad4', key: 'ArrowLeft', keyCode: 37 };
    expect(resolveDigitFromEvent(numlockOffEvent)).toBe(4);
    expect(resolvePeekActionFromEvent(numlockOffEvent, sc)).toBeNull();

    // Alias conflict detection across Digit0 <-> Numpad0 for peek actions
    expect(codesConflictForActions('peek_next', 'Digit0', 'peek_prev', 'Numpad0')).toBe(true);
    expect(codesConflictForActions('peek_next', 'Period', 'peek_prev', 'NumpadDecimal')).toBe(true);
    expect(codesConflictForActions('undo_move', 'Digit0', 'resort_folder', 'Numpad0')).toBe(false);

    // sanitizeShortcutsMap drops conflicting aliases on load
    const cleaned = sanitizeShortcutsMap({
      peek_prev: 'Digit0',
      undo_move: 'Numpad0',
      resort_folder: 'KeyR',
    });
    expect(cleaned.peek_prev).toBe('Digit0');
    expect(cleaned.undo_move).toBeNull();
    expect(cleaned.resort_folder).toBe('KeyR');

    const nonHold = sanitizeShortcutsMap({
      undo_move: 'Digit0',
      resort_folder: 'Numpad0',
    });
    expect(nonHold.undo_move).toBe('Digit0');
    expect(nonHold.resort_folder).toBe('Numpad0');
  });
});

describe('ObjectUrlCache', () => {
  it('evicts oldest entries and revokes their object URLs cleanly', () => {
    const revoked: string[] = [];
    const cache = new ObjectUrlCache(2, (u) => revoked.push(u));
    cache.set('a.jpg', { mediaKind: 'image', url: 'blob:1', width: 10, height: 10, badgeTags: '', sidecars: [], previewToken: 'pt-1' });
    cache.set('b.jpg', { mediaKind: 'image', url: 'blob:2', width: 20, height: 20, badgeTags: '', sidecars: [], previewToken: 'pt-2' });
    cache.get('a.jpg'); // Touch a.jpg so b.jpg becomes LRU oldest
    cache.set('c.jpg', { mediaKind: 'image', url: 'blob:3', width: 30, height: 30, badgeTags: '', sidecars: [], previewToken: 'pt-3' });
    cache.set('clip.mp4', { mediaKind: 'video', url: 'http://video.localhost/clip.mp4?pt=pt-4', width: 0, height: 0, badgeTags: ' [VIDEO]', sidecars: [], previewToken: 'pt-4' });
    expect(cache.size).toBe(2);
    // Only blob: URLs are passed to URL.revokeObjectURL; video protocol URLs are skipped.
    expect(revoked).toEqual(['blob:2', 'blob:1']);
    cache.clear();
    expect(revoked).toEqual(['blob:2', 'blob:1', 'blob:3']);

    // Stale generation writes are rejected and immediately revoked
    const gen0 = cache.getGeneration();
    cache.clear();
    const okStale = cache.setIfGeneration(
      'stale.jpg',
      { mediaKind: 'image', url: 'blob:stale', width: 10, height: 10, badgeTags: '', sidecars: [], previewToken: 'pt-5' },
      gen0,
    );
    expect(okStale).toBe(false);
    expect(cache.get('stale.jpg')).toBeUndefined();
    expect(revoked).toEqual(['blob:2', 'blob:1', 'blob:3', 'blob:stale']);
  });
});

describe('multi-monitor window geometry restore', () => {
  const monitors = [
    { x: -1920, y: 0, width: 1920, height: 1080 },
    { x: 0, y: 0, width: 2560, height: 1440 },
    { x: 0, y: -1080, width: 1920, height: 1080 },
  ];

  it('preserves negative coordinates on secondary left and upper displays', () => {
    expect(parseGeometryString('1200x800-1700+120')).toEqual({
      width: 1200,
      height: 800,
      x: -1700,
      y: 120,
    });

    const leftMonitor = computeRestoredWindowRect('1200x800-1700+120', monitors);
    expect(leftMonitor).toEqual({ width: 1200, height: 800, x: -1700, y: 120 });

    const upperMonitor = computeRestoredWindowRect('1200x800+200-960', monitors);
    expect(upperMonitor).toEqual({ width: 1200, height: 800, x: 200, y: -960 });
  });

  it('clamps oversized windows and falls back cleanly when monitor disconnects', () => {
    const oversized = computeRestoredWindowRect('2200x1300-1900+0', monitors);
    expect(oversized).toEqual({ width: 1900, height: 1040, x: -1900, y: 0 });

    const singlePrimary = [{ x: 0, y: 0, width: 1920, height: 1040 }];
    const disconnected = computeRestoredWindowRect('1200x800-1600+100', singlePrimary);
    expect(disconnected).toEqual({ width: 1200, height: 800, x: 360, y: 120 });
  });
});

describe('zoom & focus check helpers', () => {
  it('computes 1:1 scale, cursor-anchored offsets, clamping, and fit snap', () => {
    expect(isVideoFilename('CLIP_01.MOV')).toBe(true);
    expect(isVideoFilename('IMG_01.HEIC')).toBe(false);

    // 4000x3000 displayed inside 1000x750 box -> 1:1 pixel ratio is 4.0
    const oneToOne = computeOneToOneScale(4000, 3000, 1000, 750);
    expect(oneToOne).toBe(4);
    expect(formatZoomLabel(4, 4000, 1000)).toBe('100% (1:1)');

    // Cursor anchored zoom at +100px keeps point fixed within stage bounds
    const zoomed = zoomAroundPoint(FIT_ZOOM_STATE, 2, 100, 0, 1000, 750, 1000, 750);
    expect(zoomed.isFit).toBe(false);
    expect(zoomed.scale).toBe(2);
    expect(zoomed.offsetX).toBe(-100);
    expect(zoomed.offsetY).toBe(0);

    // Panning cannot push image edge inside stage center
    const clamped = clampZoomOffsets(2, 9999, -9999, 1000, 750, 1000, 750);
    expect(clamped).toEqual({ offsetX: 500, offsetY: -375 });

    // Scrolling back near 1.0 snaps cleanly to fit mode
    const snapped = zoomAroundPoint(zoomed, 1.02, 0, 0, 1000, 750, 1000, 750);
    expect(snapped).toEqual(FIT_ZOOM_STATE);

    // 1:1 scale allows true 1.1x and >20x without capping, and supports DPR 2 scale < 1.0
    expect(computeOneToOneScale(1100, 825, 1000, 750, 1)).toBeCloseTo(1.1, 4);
    expect(computeOneToOneScale(8000, 6000, 1000, 750, 1)).toBeCloseTo(8, 4);
    expect(computeOneToOneScale(25000, 18750, 1000, 750, 1)).toBeCloseTo(25, 4);
    expect(computeOneToOneScale(4000, 3000, 1000, 750, 2)).toBeCloseTo(2, 4);
    expect(formatZoomLabel(2, 4000, 1000, 2, false)).toBe('100% (1:1)');

    // DPR 2 on 500x375 rendered inside 500x375 CSS box has true physical 1:1 scale of 0.5
    const halfScale = computeOneToOneScale(500, 375, 500, 375, 2);
    expect(halfScale).toBeCloseTo(0.5, 4);
    const oneToOneDpr2 = zoomToOneToOne(FIT_ZOOM_STATE, halfScale, 0, 0, 500, 375, 500, 375);
    expect(oneToOneDpr2.isFit).toBe(false);
    expect(oneToOneDpr2.scale).toBeCloseTo(0.5, 4);
    expect(formatZoomLabel(oneToOneDpr2.scale, 500, 500, 2, oneToOneDpr2.isFit)).toBe('100% (1:1)');
    expect(formatZoomLabel(1, 500, 500, 2, true)).toBe('맞춤');
  });
});

describe('applyPresetMutation', () => {
  it('adds, updates across shifted indices, deletes cleanly, and rejects duplicates/cap overflow', () => {
    const initial = [
      { name: 'External', folders: ['X'] },
      { name: 'Events', folders: ['A', 'B'] },
      { name: 'Travel', folders: ['Trip'] },
    ];

    // Update targets Events even when its index shifted from 0 (UI snapshot) to 1 (reloaded disk)
    const updRes = applyPresetMutation(initial, {
      kind: 'update',
      previousName: 'Events',
      index: 0,
      preset: { name: 'Weddings', folders: ['A2'] },
    });
    expect(updRes.ok).toBe(true);
    if (!updRes.ok) throw new Error('expected ok');
    expect(updRes.presets.map((p) => p.name)).toEqual(['External', 'Weddings', 'Travel']);
    expect(updRes.presets[1].folders).toEqual(['A2']);
    expect(initial[1].name).toBe('Events');
    expect(Array.isArray(updRes.presets[1].folders)).toBe(true);

    // Reject duplicate name (case-insensitive) on add and update without overwriting existing presets
    const dupAdd = applyPresetMutation(updRes.presets, {
      kind: 'add',
      preset: { name: 'weddings', folders: ['OverrideAttempt'] },
    });
    expect(dupAdd).toEqual({
      ok: false,
      reason: 'duplicate_name',
      message: "'weddings' 이름의 프리셋이 이미 존재합니다.",
    });

    const dupUpd = applyPresetMutation(updRes.presets, {
      kind: 'update',
      previousName: 'Travel',
      index: 2,
      preset: { name: 'EXTERNAL', folders: ['Collision'] },
    });
    expect(dupUpd.ok).toBe(false);
    if (dupUpd.ok) throw new Error('expected duplicate_name');
    expect(dupUpd.reason).toBe('duplicate_name');

    // Delete targets Travel by name even when its index shifted
    const delRes = applyPresetMutation(updRes.presets, {
      kind: 'delete',
      name: 'Travel',
      index: 1,
    });
    expect(delRes.ok).toBe(true);
    if (!delRes.ok) throw new Error('expected ok');
    expect(delRes.presets.map((p) => p.name)).toEqual(['External', 'Weddings']);

    // Add preserves reloaded presets and rejects a 10th preset cleanly
    let list = delRes.presets;
    for (let i = 3; i <= 9; i += 1) {
      const res = applyPresetMutation(list, {
        kind: 'add',
        preset: { name: `Preset ${i}`, folders: [`F${i}`] },
      });
      expect(res.ok).toBe(true);
      if (!res.ok) throw new Error('expected ok');
      list = res.presets;
    }
    expect(list).toHaveLength(9);
    const overLimit = applyPresetMutation(list, {
      kind: 'add',
      preset: { name: 'Preset 10', folders: ['F10'] },
    });
    expect(overLimit).toEqual({
      ok: false,
      reason: 'limit_reached',
      message: '프리셋은 최대 9개까지 등록할 수 있습니다.',
    });
  });

  it('preserves filename case in lookup/store while evicting across case/slash variations', () => {
    const revoked: string[] = [];
    const cache = new ObjectUrlCache(4, (u) => revoked.push(u));
    const gen0 = cache.getGeneration();

    expect(
      cache.setIfGeneration(
        'C:\\Dir\\A.jpg',
        {
          mediaKind: 'image',
          url: 'blob:upper-A',
          width: 10,
          height: 10,
          badgeTags: '',
          sidecars: [],
          previewToken: 'tokA',
        },
        gen0,
      ),
    ).toBe(true);
    expect(
      cache.setIfGeneration(
        'C:\\Dir\\a.jpg',
        {
          mediaKind: 'image',
          url: 'blob:lower-a',
          width: 10,
          height: 10,
          badgeTags: '',
          sidecars: [],
          previewToken: 'tok-a',
        },
        gen0,
      ),
    ).toBe(true);
    expect(cache.get('C:\\Dir\\A.jpg')?.previewToken).toBe('tokA');
    expect(cache.get('C:\\Dir\\a.jpg')?.previewToken).toBe('tok-a');

    expect(
      cache.setIfGeneration(
        'C:\\Dst\\clip.mp4',
        {
          mediaKind: 'video',
          url: 'https://video.localhost/clip.mp4?pt=tok1',
          width: 0,
          height: 0,
          badgeTags: ' [VIDEO]',
          sidecars: [],
          previewToken: 'tok1',
        },
        gen0,
      ),
    ).toBe(true);
    expect(cache.get('C:/Dst/clip.mp4')?.previewToken).toBe('tok1');

    cache.delete('c:/dst/clip.mp4');
    expect(cache.get('C:\\Dst\\clip.mp4')).toBeUndefined();
    expect(cache.getGeneration()).toBeGreaterThan(gen0);

    expect(
      cache.setIfGeneration(
        'C:\\Dst\\img.jpg',
        {
          mediaKind: 'image',
          url: 'blob:stale',
          width: 10,
          height: 10,
          badgeTags: '',
          sidecars: [],
          previewToken: 'tok-stale',
        },
        gen0,
      ),
    ).toBe(false);
    expect(revoked).toEqual(['blob:stale']);
  });
});

describe('AsyncSerialQueue', () => {
  it('runs queued settings writes strictly in FIFO order even when a preceding task rejects', async () => {
    const queue = new AsyncSerialQueue();
    const events: string[] = [];

    const p1 = queue.enqueue(async () => {
      events.push('t1:start');
      await new Promise((r) => setTimeout(r, 20));
      events.push('t1:end');
      return 'first';
    });
    const p2 = queue
      .enqueue(async () => {
        events.push('t2:start');
        throw new Error('t2 boom');
      })
      .catch((err: Error) => `caught:${err.message}`);
    const p3 = queue.enqueue(async () => {
      events.push('t3:start');
      await new Promise((r) => setTimeout(r, 5));
      events.push('t3:end');
      return 'third';
    });

    const results = await Promise.all([p1, p2, p3]);
    expect(results).toEqual(['first', 'caught:t2 boom', 'third']);
    expect(events).toEqual(['t1:start', 't1:end', 't2:start', 't3:start', 't3:end']);
  });
});
