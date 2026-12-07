import { describe, expect, it } from 'vitest';
import { isVideoFilename, ObjectUrlCache } from '../api';
import {
  emptyShortcuts,
  formatShortcutLabel,
  isBindableShortcutCode,
  isImeOrModifierOnlyEvent,
  normalizeStoredShortcut,
  resolveDigitFromEvent,
  resolvePeekActionFromEvent,
} from '../shortcuts';
import { AppStateMachine } from '../state';
import { computeRestoredWindowRect, parseGeometryString } from '../windowGeometry';
import {
  clampZoomOffsets,
  computeOneToOneScale,
  FIT_ZOOM_STATE,
  formatZoomLabel,
  zoomAroundPoint,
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
  });
});

describe('ObjectUrlCache', () => {
  it('evicts oldest entries and revokes their object URLs cleanly', () => {
    const revoked: string[] = [];
    const cache = new ObjectUrlCache(2, (u) => revoked.push(u));
    cache.set('a.jpg', { mediaKind: 'image', url: 'blob:1', width: 10, height: 10, badgeTags: '', sidecars: [] });
    cache.set('b.jpg', { mediaKind: 'image', url: 'blob:2', width: 20, height: 20, badgeTags: '', sidecars: [] });
    cache.get('a.jpg'); // Touch a.jpg so b.jpg becomes LRU oldest
    cache.set('c.jpg', { mediaKind: 'image', url: 'blob:3', width: 30, height: 30, badgeTags: '', sidecars: [] });
    cache.set('clip.mp4', { mediaKind: 'video', url: 'http://video.localhost/clip.mp4', width: 0, height: 0, badgeTags: ' [VIDEO]', sidecars: [] });
    expect(cache.size).toBe(2);
    // Only blob: URLs are passed to URL.revokeObjectURL; video protocol URLs are skipped.
    expect(revoked).toEqual(['blob:2', 'blob:1']);
    cache.clear();
    expect(revoked).toEqual(['blob:2', 'blob:1', 'blob:3']);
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
  });
});
