import sys


RESERVED_CLASSIFICATION_KEYS = frozenset(
    {str(n) for n in range(1, 10)} | {f'KP_{n}' for n in range(1, 10)}
)
RESERVED_PEEK_DEFAULT_KEYS = frozenset({'Left', 'Right'})
HOLD_ACTION_KEYS = frozenset({'peek_prev', 'peek_next'})
PEEK_KEYSYM_ALIASES = {
    '0': frozenset({'0', 'KP_0'}),
    'KP_0': frozenset({'0', 'KP_0'}),
    'period': frozenset({'period', 'KP_Decimal'}),
    'KP_Decimal': frozenset({'period', 'KP_Decimal'}),
    'Insert': frozenset({'Insert', 'KP_Insert'}),
    'KP_Insert': frozenset({'Insert', 'KP_Insert'}),
    'Delete': frozenset({'Delete', 'KP_Delete'}),
    'KP_Delete': frozenset({'Delete', 'KP_Delete'}),
}
PEEK_KEYCODE_ALIASES = {
    '0': 96,
    'KP_0': 96,
    'period': 110,
    'KP_Decimal': 110,
    'Insert': 45,
    'KP_Insert': 45,
    'Delete': 46,
    'KP_Delete': 46,
}
IME_TOGGLE_KEYSYMS = frozenset({
    'Hangul', 'Hangul_Hanja', 'Kanji', 'Henkan', 'Muhenkan',
    'Mode_switch', 'Kana_Shift', 'Eisu_toggle',
    'ISO_Next_Group', 'ISO_Prev_Group',
})
IME_TOGGLE_KEYCODES = frozenset({21, 25})
IGNORED_MODIFIER_KEYSYMS = frozenset({
    'Shift_L', 'Shift_R',
    'Control_L', 'Control_R',
    'Alt_L', 'Alt_R',
    'Win_L', 'Win_R',
    'Super_L', 'Super_R',
    'Meta_L', 'Meta_R',
    'Hyper_L', 'Hyper_R',
})
IGNORED_MODIFIER_KEYCODES = frozenset({16, 17, 18, 91, 92})
NON_BINDABLE_SYSTEM_KEYSYMS = frozenset({
    'Caps_Lock', 'Num_Lock', 'Scroll_Lock',
    'Escape', 'Tab', 'ISO_Left_Tab', 'Return', 'KP_Enter',
    'Print', 'Pause', 'Break', 'Cancel', 'Sys_Req', 'Menu', 'App',
})
KOREAN_2BEOLSIK_TO_KEYSYM = {
    'ㅂ': 'q', 'ㅃ': 'q', 'ㅈ': 'w', 'ㅉ': 'w', 'ㄷ': 'e', 'ㄸ': 'e',
    'ㄱ': 'r', 'ㄲ': 'r', 'ㅅ': 't', 'ㅆ': 't', 'ㅛ': 'y', 'ㅕ': 'u',
    'ㅑ': 'i', 'ㅐ': 'o', 'ㅒ': 'o', 'ㅔ': 'p', 'ㅖ': 'p',
    'ㅁ': 'a', 'ㄴ': 's', 'ㅇ': 'd', 'ㄹ': 'f', 'ㅎ': 'g',
    'ㅗ': 'h', 'ㅓ': 'j', 'ㅏ': 'k', 'ㅣ': 'l',
    'ㅋ': 'z', 'ㅌ': 'x', 'ㅊ': 'c', 'ㅍ': 'v',
    'ㅠ': 'b', 'ㅜ': 'n', 'ㅡ': 'm',
}


def is_reserved_classification_key(key_sym, char=''):
    return (
        key_sym in RESERVED_CLASSIFICATION_KEYS
        or char in RESERVED_CLASSIFICATION_KEYS
    )


def is_reserved_peek_default_key(key_sym):
    return key_sym in RESERVED_PEEK_DEFAULT_KEYS


def is_ime_toggle_key(event):
    key_sym = getattr(event, 'keysym', '')
    keycode = getattr(event, 'keycode', None)
    char = getattr(event, 'char', '')
    if key_sym in IME_TOGGLE_KEYSYMS or keycode in IME_TOGGLE_KEYCODES:
        return True
    if keycode == 229 and not char and key_sym in ('', '??'):
        return True
    return False


def is_ignored_capture_key(event):
    if is_ime_toggle_key(event):
        return True
    key_sym = getattr(event, 'keysym', '')
    keycode = getattr(event, 'keycode', None)
    return (
        key_sym in IGNORED_MODIFIER_KEYSYMS
        or keycode in IGNORED_MODIFIER_KEYCODES
    )


def resolve_ime_fallback_keysym(event):
    if getattr(event, 'keysym', '') not in ('', '??'):
        return None
    keycode = getattr(event, 'keycode', None)
    if isinstance(keycode, int):
        if 65 <= keycode <= 90:
            return chr(keycode).lower()
        if 48 <= keycode <= 57:
            return chr(keycode)
        keycode_map = {
            37: 'Left',
            39: 'Right',
            45: 'Insert',
            46: 'Delete',
            96: '0',
            110: 'period',
            190: 'period',
        }
        if keycode in keycode_map:
            return keycode_map[keycode]
    char = getattr(event, 'char', '')
    if char == '.':
        return 'period'
    if char in KOREAN_2BEOLSIK_TO_KEYSYM:
        return KOREAN_2BEOLSIK_TO_KEYSYM[char]
    return None


def resolve_digit_from_event(event):
    char = getattr(event, 'char', '')
    if char and char.isascii() and char.isdigit():
        return char
    key_sym = getattr(event, 'keysym', '')
    if len(key_sym) == 1 and key_sym.isdigit():
        return key_sym
    if key_sym.startswith('KP_') and len(key_sym) == 4 and key_sym[3].isdigit():
        return key_sym[3]
    keycode = getattr(event, 'keycode', None)
    if isinstance(keycode, int):
        if 48 <= keycode <= 57:
            return chr(keycode)
        if 96 <= keycode <= 105:
            return chr(keycode - 48)
    return None


def event_state_bits(event):
    state = getattr(event, 'state', 0)
    return state if isinstance(state, int) else 0


def has_ctrl_modifier(event):
    return bool(event_state_bits(event) & 0x0004)


def has_alt_modifier(event):
    bits = event_state_bits(event)
    if sys.platform.startswith('win'):
        return bool(bits & 0x20000)  # Windows Tk에서는 0x0008이 NumLock이므로 Alt(0x20000)만 판별
    return bool(bits & 0x0008)


def matches_configured_peek_key(configured_key, effective_keysym, keycode, char):
    if not configured_key:
        return False
    aliases = PEEK_KEYSYM_ALIASES.get(configured_key)
    if aliases is not None:
        if effective_keysym in aliases:
            return True
        alias_keycode = PEEK_KEYCODE_ALIASES.get(configured_key)
        if alias_keycode is not None and keycode == alias_keycode:
            return True
        if configured_key in ('period', 'KP_Decimal') and char == '.':
            return True
        return False
    if len(configured_key) == 1 and configured_key.isalpha():
        return isinstance(effective_keysym, str) and effective_keysym.lower() == configured_key.lower()
    return effective_keysym == configured_key


def resolve_peek_action_from_event(event, shortcuts):
    key_sym = getattr(event, 'keysym', '')
    fallback = resolve_ime_fallback_keysym(event)
    effective = fallback or key_sym
    keycode = getattr(event, 'keycode', None)
    char = getattr(event, 'char', '')
    if effective == 'Left' or keycode == 37:
        return ('prev', 'Left')
    if effective == 'Right' or keycode == 39:
        return ('next', 'Right')
    if matches_configured_peek_key(shortcuts.get('peek_prev'), effective, keycode, char):
        return ('prev', shortcuts['peek_prev'])
    if matches_configured_peek_key(shortcuts.get('peek_next'), effective, keycode, char):
        return ('next', shortcuts['peek_next'])
    return None
