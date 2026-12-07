import { describe, expect, it } from 'vitest';
import { ObjectUrlCache } from '../api';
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
    cache.set('a.jpg', { url: 'blob:1', width: 10, height: 10, badgeTags: '', sidecars: [] });
    cache.set('b.jpg', { url: 'blob:2', width: 20, height: 20, badgeTags: '', sidecars: [] });
    cache.get('a.jpg'); // Touch a.jpg so b.jpg becomes LRU oldest
    cache.set('c.jpg', { url: 'blob:3', width: 30, height: 30, badgeTags: '', sidecars: [] });
    expect(cache.size).toBe(2);
    expect(revoked).toEqual(['blob:2']);
    cache.clear();
    expect(revoked).toEqual(['blob:2', 'blob:1', 'blob:3']);
  });
});
