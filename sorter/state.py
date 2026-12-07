from enum import Enum


class AppMode(str, Enum):
    IDLE = 'idle'
    SORTING = 'sorting'
    MOVING = 'moving'
    PEEKING = 'peeking'
    MODAL = 'modal'


class ModalKind(str, Enum):
    DEST_SETTINGS = 'dest_settings'
    SHORTCUTS = 'shortcuts'
    CAPTURING_KEY = 'capturing_key'
    PRESETS = 'presets'
    PRESET_EDITOR = 'preset_editor'
    RESORT_PICKER = 'resort_picker'
    RESORT_CONFIRM = 'resort_confirm'
    WARNING_CONFIRM = 'warning_confirm'


_MODAL_ORDER = {
    ModalKind.DEST_SETTINGS: 1,
    ModalKind.SHORTCUTS: 1,
    ModalKind.PRESETS: 2,
    ModalKind.RESORT_PICKER: 2,
    ModalKind.PRESET_EDITOR: 3,
    ModalKind.RESORT_CONFIRM: 3,
    ModalKind.CAPTURING_KEY: 4,
    ModalKind.WARNING_CONFIRM: 5,
}


class AppStateMachine:
    """Explicit finite state machine shared across Python UI and future backends."""

    VALID_PEEK_KINDS = frozenset({'prev', 'next'})

    def __init__(self):
        self.base_mode = AppMode.IDLE
        self.busy_op = None
        self.peek_kind = None
        self.modal_stack = []

    @property
    def mode(self):
        if self.modal_stack:
            return AppMode.MODAL
        if self.busy_op is not None:
            return AppMode.MOVING
        if self.peek_kind is not None:
            return AppMode.PEEKING
        return self.base_mode

    @property
    def is_sorting(self):
        return self.base_mode == AppMode.SORTING

    @property
    def is_busy(self):
        return self.busy_op is not None

    @property
    def active_modal(self):
        return self.modal_stack[-1] if self.modal_stack else None

    def set_sorting(self, enabled):
        self.base_mode = AppMode.SORTING if enabled else AppMode.IDLE

    def enter_sorting(self):
        self.base_mode = AppMode.SORTING

    def exit_sorting(self):
        self.base_mode = AppMode.IDLE

    def start_busy(self, op_name='move'):
        self.peek_kind = None
        self.busy_op = op_name

    def end_busy(self):
        self.busy_op = None

    def start_peek(self, kind):
        if kind not in self.VALID_PEEK_KINDS or self.modal_stack or self.busy_op is not None:
            return False
        self.peek_kind = kind
        return True

    def end_peek(self):
        if self.peek_kind is None:
            return False
        self.peek_kind = None
        return True

    def push_modal(self, kind):
        if not isinstance(kind, ModalKind):
            kind = ModalKind(kind)
        self.peek_kind = None
        if kind in self.modal_stack:
            self.modal_stack.remove(kind)
        self.modal_stack.append(kind)

    def pop_modal(self, kind=None):
        if not self.modal_stack:
            return None
        if kind is None:
            return self.modal_stack.pop()
        if not isinstance(kind, ModalKind):
            kind = ModalKind(kind)
        for idx in range(len(self.modal_stack) - 1, -1, -1):
            if self.modal_stack[idx] == kind:
                return self.modal_stack.pop(idx)
        return None

    def reconcile_modals(self, live_kinds):
        live_set = set(live_kinds)
        self.modal_stack = [k for k in self.modal_stack if k in live_set]
        ordered = (
            list(live_kinds)
            if isinstance(live_kinds, (list, tuple))
            else sorted(live_set, key=lambda k: _MODAL_ORDER.get(k, 99))
        )
        for kind in ordered:
            if kind not in self.modal_stack:
                self.modal_stack.append(kind)
        if self.modal_stack:
            self.peek_kind = None

    def reset(self):
        self.base_mode = AppMode.IDLE
        self.busy_op = None
        self.peek_kind = None
        self.modal_stack.clear()

    def can_classify(self):
        return self.mode == AppMode.SORTING

    def can_peek(self):
        return not self.modal_stack and self.busy_op is None

    def can_execute_global_shortcut(self):
        return not self.modal_stack and self.busy_op is None

    def can_capture_key(self):
        return self.active_modal == ModalKind.CAPTURING_KEY

    def has_active_modal(self):
        return bool(self.modal_stack)
