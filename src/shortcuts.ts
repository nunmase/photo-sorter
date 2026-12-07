import type { PeekKind, ShortcutAction } from './types';

export const HOLD_ACTION_KEYS = new Set<ShortcutAction>(['peek_prev', 'peek_next']);

export const RESERVED_CLASSIFICATION_CODES = new Set<string>([
  'Digit1', 'Digit2', 'Digit3', 'Digit4', 'Digit5', 'Digit6', 'Digit7', 'Digit8', 'Digit9',
  'Numpad1', 'Numpad2', 'Numpad3', 'Numpad4', 'Numpad5', 'Numpad6', 'Numpad7', 'Numpad8', 'Numpad9',
]);

export const RESERVED_PEEK_DEFAULT_CODES = new Set<string>(['ArrowLeft', 'ArrowRight']);

export const IGNORED_MODIFIER_CODES = new Set<string>([
  'ShiftLeft', 'ShiftRight',
  'ControlLeft', 'ControlRight',
  'AltLeft', 'AltRight',
  'MetaLeft', 'MetaRight',
]);

export const IME_TOGGLE_CODES = new Set<string>([
  'Lang1', 'Lang2', 'HangulMode', 'HanjaMode', 'KanaMode', 'Convert', 'NonConvert',
]);

export const IME_TOGGLE_KEYS = new Set<string>([
  'HangulMode', 'HanjaMode', 'JunjaMode', 'KanjiMode', 'KanaMode', 'Convert', 'NonConvert',
]);

export const NON_BINDABLE_SYSTEM_CODES = new Set<string>([
  'CapsLock', 'NumLock', 'ScrollLock', 'Escape', 'Tab', 'PrintScreen', 'Pause', 'ContextMenu',
]);

export const PEEK_CODE_ALIASES: Record<string, ReadonlySet<string>> = {
  Digit0: new Set(['Digit0', 'Numpad0']),
  Numpad0: new Set(['Digit0', 'Numpad0']),
  Period: new Set(['Period', 'NumpadDecimal']),
  NumpadDecimal: new Set(['Period', 'NumpadDecimal']),
  Insert: new Set(['Insert']),
  Delete: new Set(['Delete']),
};

export interface ShortcutItemDef {
  action: ShortcutAction;
  label: string;
  isHold?: boolean;
}

export const SHORTCUT_DEFINITIONS: ShortcutItemDef[] = [
  { action: 'select_source_folder', label: '원본 폴더 선택' },
  { action: 'select_specific_destination_folders', label: '분류 폴더 설정' },
  { action: 'select_all_destination_folders', label: '분류 폴더 일괄 선택' },
  { action: 'resort_folder', label: '분류 폴더 재분류' },
  { action: 'set_shortcuts', label: '단축키 설정 열기' },
  { action: 'toggle_sorting_mode', label: '분류 시작 / 중지' },
  { action: 'undo_move', label: '실행 취소' },
  { action: 'peek_prev', label: '직전 사진 비교 보조 (기본: ←)', isHold: true },
  { action: 'peek_next', label: '다음 사진 비교 보조 (기본: →)', isHold: true },
];

export function emptyShortcuts(): Record<ShortcutAction, string | null> {
  return {
    select_source_folder: null,
    select_all_destination_folders: null,
    select_specific_destination_folders: null,
    resort_folder: null,
    set_shortcuts: null,
    toggle_sorting_mode: null,
    undo_move: null,
    peek_prev: null,
    peek_next: null,
  };
}

const LEGACY_KEYSYM_TO_CODE: Record<string, string> = {
  Left: 'ArrowLeft',
  Right: 'ArrowRight',
  Up: 'ArrowUp',
  Down: 'ArrowDown',
  Return: 'Enter',
  KP_Enter: 'NumpadEnter',
  space: 'Space',
  BackSpace: 'Backspace',
  period: 'Period',
  KP_Decimal: 'NumpadDecimal',
  KP_0: 'Numpad0',
  '0': 'Digit0',
  comma: 'Comma',
  slash: 'Slash',
  minus: 'Minus',
  equal: 'Equal',
  plus: 'NumpadAdd',
  KP_Add: 'NumpadAdd',
  KP_Subtract: 'NumpadSubtract',
  KP_Multiply: 'NumpadMultiply',
  KP_Divide: 'NumpadDivide',
  KP_Insert: 'Insert',
  KP_Delete: 'Delete',
  Insert: 'Insert',
  Delete: 'Delete',
  Home: 'Home',
  End: 'End',
  Prior: 'PageUp',
  Next: 'PageDown',
};

export function normalizeStoredShortcut(raw: string | null | undefined): string | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed || trimmed === '??') return null;
  if (trimmed.length === 1 && /^[a-zA-Z]$/.test(trimmed)) {
    const code = `Key${trimmed.toUpperCase()}`;
    return isBindableShortcutCode(code) ? code : null;
  }
  const mapped = LEGACY_KEYSYM_TO_CODE[trimmed] ?? trimmed;
  return isBindableShortcutCode(mapped) ? mapped : null;
}

export function isBindableShortcutCode(code: string): boolean {
  if (!code || code === 'Unidentified') return false;
  if (
    RESERVED_CLASSIFICATION_CODES.has(code) ||
    RESERVED_PEEK_DEFAULT_CODES.has(code) ||
    IGNORED_MODIFIER_CODES.has(code) ||
    IME_TOGGLE_CODES.has(code) ||
    NON_BINDABLE_SYSTEM_CODES.has(code)
  ) {
    return false;
  }
  return (
    /^Key[A-Z]$/.test(code) ||
    /^F([1-9]|1[0-2])$/.test(code) ||
    code === 'Digit0' ||
    code === 'Numpad0' ||
    code === 'NumpadDecimal' ||
    code === 'Period' ||
    code === 'Comma' ||
    code === 'Slash' ||
    code === 'Backslash' ||
    code === 'BracketLeft' ||
    code === 'BracketRight' ||
    code === 'Semicolon' ||
    code === 'Quote' ||
    code === 'Backquote' ||
    code === 'Minus' ||
    code === 'Equal' ||
    code === 'Space' ||
    code === 'Enter' ||
    code === 'NumpadEnter' ||
    code === 'Backspace' ||
    code === 'Insert' ||
    code === 'Delete' ||
    code === 'Home' ||
    code === 'End' ||
    code === 'PageUp' ||
    code === 'PageDown' ||
    code === 'ArrowUp' ||
    code === 'ArrowDown' ||
    code === 'NumpadAdd' ||
    code === 'NumpadSubtract' ||
    code === 'NumpadMultiply' ||
    code === 'NumpadDivide'
  );
}

export interface KeyEventLike {
  code: string;
  key: string;
  ctrlKey?: boolean;
  altKey?: boolean;
  metaKey?: boolean;
  keyCode?: number;
  repeat?: boolean;
}

export function isImeOrModifierOnlyEvent(e: KeyEventLike): boolean {
  if (IGNORED_MODIFIER_CODES.has(e.code)) return true;
  if (IME_TOGGLE_CODES.has(e.code) || IME_TOGGLE_KEYS.has(e.key)) return true;
  if (e.keyCode === 21 || e.keyCode === 25) return true;
  if ((e.code === '' || e.code === 'Unidentified') && (e.key === 'Process' || e.keyCode === 229)) {
    return true;
  }
  return false;
}

export function resolveCaptureCode(e: KeyEventLike): string | null {
  if (e.code && e.code !== 'Unidentified') {
    return e.code;
  }
  if (e.key && e.key.length === 1 && /^[a-zA-Z]$/.test(e.key)) {
    return `Key${e.key.toUpperCase()}`;
  }
  if (e.keyCode === 96) return 'Numpad0';
  if (e.keyCode === 110) return 'NumpadDecimal';
  if (e.keyCode === 190) return 'Period';
  if (e.keyCode === 13) return 'Enter';
  if (e.keyCode === 32) return 'Space';
  return null;
}

export function resolveDigitFromEvent(e: KeyEventLike): number | null {
  const m = /^(?:Digit|Numpad)([1-9])$/.exec(e.code);
  if (m) return Number(m[1]);
  if (e.key && /^[1-9]$/.test(e.key)) return Number(e.key);
  if (typeof e.keyCode === 'number') {
    if (e.keyCode >= 49 && e.keyCode <= 57) return e.keyCode - 48;
    if (e.keyCode >= 97 && e.keyCode <= 105) return e.keyCode - 96;
  }
  return null;
}

export function resolvePeekActionFromEvent(
  e: KeyEventLike,
  shortcuts: Record<ShortcutAction, string | null>,
): { kind: PeekKind; triggerCode: string } | null {
  const code = resolveCaptureCode(e);
  if (code) {
    if (code === 'ArrowLeft') {
      return { kind: 'prev', triggerCode: 'ArrowLeft' };
    }
    if (code === 'ArrowRight') {
      return { kind: 'next', triggerCode: 'ArrowRight' };
    }
    if (matchesPeekCode(shortcuts.peek_prev, code)) {
      return { kind: 'prev', triggerCode: code };
    }
    if (matchesPeekCode(shortcuts.peek_next, code)) {
      return { kind: 'next', triggerCode: code };
    }
    return null;
  }
  if (e.key === 'ArrowLeft' || e.keyCode === 37) {
    return { kind: 'prev', triggerCode: 'ArrowLeft' };
  }
  if (e.key === 'ArrowRight' || e.keyCode === 39) {
    return { kind: 'next', triggerCode: 'ArrowRight' };
  }
  return null;
}

export function matchesPeekCode(configured: string | null, eventCode: string): boolean {
  if (!configured) return false;
  const aliases = PEEK_CODE_ALIASES[configured];
  if (aliases) {
    return aliases.has(eventCode);
  }
  return configured === eventCode;
}

function aliasSetForActionCode(action: ShortcutAction, code: string): ReadonlySet<string> {
  if (HOLD_ACTION_KEYS.has(action)) {
    return PEEK_CODE_ALIASES[code] ?? new Set([code]);
  }
  return new Set([code]);
}

export function codesConflictForActions(
  actionA: ShortcutAction,
  codeA: string | null | undefined,
  actionB: ShortcutAction,
  codeB: string | null | undefined,
): boolean {
  if (!codeA || !codeB) return false;
  if (codeA === codeB) return true;
  const setA = aliasSetForActionCode(actionA, codeA);
  const setB = aliasSetForActionCode(actionB, codeB);
  for (const item of setA) {
    if (setB.has(item)) return true;
  }
  return false;
}

const SHORTCUT_SANITIZE_PRIORITY: ShortcutAction[] = [
  'peek_prev',
  'peek_next',
  'select_source_folder',
  'select_specific_destination_folders',
  'select_all_destination_folders',
  'resort_folder',
  'set_shortcuts',
  'toggle_sorting_mode',
  'undo_move',
];

export function sanitizeShortcutsMap(
  raw: Partial<Record<ShortcutAction, string | null>> | null | undefined,
): Record<ShortcutAction, string | null> {
  const result = emptyShortcuts();
  const accepted: ShortcutAction[] = [];
  for (const action of SHORTCUT_SANITIZE_PRIORITY) {
    const norm = normalizeStoredShortcut(raw?.[action] ?? null);
    if (!norm) continue;
    const conflicts = accepted.some((other) =>
      codesConflictForActions(action, norm, other, result[other]),
    );
    if (!conflicts) {
      result[action] = norm;
      accepted.push(action);
    }
  }
  return result;
}

const DISPLAY_LABEL_MAP: Record<string, string> = {
  Numpad0: 'Num0',
  NumpadDecimal: 'Num.',
  NumpadEnter: 'NumEnter',
  NumpadAdd: 'Num+',
  NumpadSubtract: 'Num-',
  NumpadMultiply: 'Num*',
  NumpadDivide: 'Num/',
  Period: '.',
  Comma: ',',
  Slash: '/',
  Backslash: '\\',
  BracketLeft: '[',
  BracketRight: ']',
  Semicolon: ';',
  Quote: "'",
  Backquote: '`',
  Minus: '-',
  Equal: '=',
  Digit0: '0',
  ArrowUp: '↑',
  ArrowDown: '↓',
  ArrowLeft: '←',
  ArrowRight: '→',
};

export function formatShortcutLabel(code: string | null | undefined): string {
  if (!code) return '없음';
  if (code.startsWith('Key') && code.length === 4) {
    return code.slice(3);
  }
  return DISPLAY_LABEL_MAP[code] ?? code;
}
