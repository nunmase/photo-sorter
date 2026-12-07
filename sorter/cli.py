from dataclasses import dataclass
import os


@dataclass(frozen=True)
class StartupSource:
    """Resolved CLI startup target (folder or file inside a folder)."""

    folder: str | None = None
    initial_filename: str | None = None
    raw_arg: str | None = None
    error: str | None = None


def normalize_cli_path(raw):
    """Clean Windows Explorer quotes/trailing-backslash escapes and normalize a path."""
    if isinstance(raw, os.PathLike):
        raw = os.fspath(raw)
    text = str(raw).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()
    elif text.endswith('"') or text.endswith("'"):
        # Handle Windows Explorer `"D:\"` escaping into `D:"` when splitting argv
        if len(text) >= 3 and text[1] == ':' and text[0].isalpha():
            text = text[:-1].rstrip()
            if len(text) == 2 and text[1] == ':':
                text += os.sep
    if not text:
        return ''
    text = os.path.expandvars(os.path.expanduser(text))
    if len(text) == 2 and text[1] == ':' and text[0].isalpha():
        text += os.sep
    return os.path.abspath(text)


def resolve_startup_source(argv):
    """Parse startup CLI arguments into a validated StartupSource."""
    if argv is None:
        return StartupSource()
    if isinstance(argv, StartupSource):
        return argv
    if isinstance(argv, (str, os.PathLike)):
        candidates = [argv]
    else:
        candidates = list(argv)

    raw_selected = None
    for item in candidates:
        if isinstance(item, os.PathLike):
            item_str = os.fspath(item)
        else:
            item_str = str(item) if item is not None else ''
        if item_str.strip():
            raw_selected = item_str.strip()
            break

    if not raw_selected:
        return StartupSource()

    normalized = normalize_cli_path(raw_selected)
    if not normalized:
        return StartupSource()

    if os.path.isdir(normalized):
        return StartupSource(folder=normalized, raw_arg=raw_selected)

    if os.path.isfile(normalized):
        parent_dir = os.path.dirname(normalized)
        if parent_dir and os.path.isdir(parent_dir):
            return StartupSource(
                folder=parent_dir,
                initial_filename=os.path.basename(normalized),
                raw_arg=raw_selected,
            )

    return StartupSource(
        raw_arg=raw_selected,
        error=f"전달된 경로를 찾을 수 없습니다: {raw_selected}",
    )
