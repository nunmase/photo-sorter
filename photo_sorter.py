import sys
import tkinter as tk
from tkinter import filedialog, messagebox
from PIL import Image

from sorter.app import PhotoSorterApp
from sorter.cli import StartupSource, normalize_cli_path, resolve_startup_source
from sorter.fs_ops import (
    find_photo_sidecars,
    move_bundle_without_overwrite,
    move_without_overwrite,
    natural_sort_key,
)
from sorter.image_ops import HEIF_AVAILABLE, RAWPY_AVAILABLE, get_taken_date
from sorter.state import AppMode, AppStateMachine, ModalKind
from sorter.ui_theme import HoverTooltip, _HoverTooltip, get_virtual_screen_bounds as _get_virtual_screen_bounds


def main(argv=None):
    raw_args = sys.argv[1:] if argv is None else argv
    startup = resolve_startup_source(raw_args)
    root = tk.Tk()
    app = PhotoSorterApp(
        root,
        initial_source=startup,
        enable_preload=True,
        async_file_ops=True,
    )
    root.protocol("WM_DELETE_WINDOW", app.on_closing)
    root.mainloop()


if __name__ == "__main__":
    main()
