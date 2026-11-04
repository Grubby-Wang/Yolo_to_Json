# -*- coding: utf-8 -*-
"""Structural regressions: the shared pieces must stay shared.

These guard the phase-3 refactors so the duplication cannot creep back:
one extension list, one menu builder, one dialog base, one binding table.
"""
import os

from PIL import Image


def _make_image(folder, name="a.JPG"):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    Image.new("RGB", (32, 24), (10, 10, 10)).save(path, "JPEG")
    return path


def _annotator(tk_app):
    tk_app._open_annotator()
    return tk_app._annot_win


# ── one extension list ──

def test_image_extensions_have_a_single_source():
    import constants
    import image_cropper
    import main
    import viewer_base
    import yolo_to_json

    assert viewer_base.IMAGE_EXTENSIONS is constants.IMAGE_EXTENSIONS
    assert image_cropper.IMAGE_EXTENSIONS is constants.IMAGE_EXTENSIONS
    assert yolo_to_json.IMAGE_EXTENSIONS is constants.IMAGE_EXTENSIONS
    assert not hasattr(yolo_to_json, "DEFAULT_IMAGE_EXTENSIONS"), \
        "the duplicate constant came back"
    assert not hasattr(main, "DEFAULT_IMAGE_EXTENSIONS")


def test_load_folder_accepts_the_shared_list(tk_app, tmp_path):
    _make_image(tmp_path, "a.JPG")
    _make_image(tmp_path, "b.png")
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")

    viewer = _annotator(tk_app)._viewer
    viewer.load_folder(str(tmp_path))
    assert sorted(os.path.basename(p) for p in viewer.files) == ["a.JPG", "b.png"]


# ── case-insensitive path lookup ──

def test_index_of_ignores_path_case(tk_app, tmp_path):
    path = _make_image(tmp_path, "Photo.PNG")
    viewer = _annotator(tk_app)._viewer
    viewer.set_files([str(path)])

    assert viewer.index_of(str(path)) == 0
    assert viewer.index_of(str(tmp_path / "photo.png")) == 0
    assert viewer.index_of(str(tmp_path / "missing.png")) == -1


def test_remove_path_works_with_different_case(tk_app, tmp_path):
    path = _make_image(tmp_path, "Photo.PNG")
    viewer = _annotator(tk_app)._viewer
    viewer.set_files([str(path), str(_make_image(tmp_path, "other.png"))])

    assert viewer.remove_path(str(tmp_path / "photo.png")) is not None
    assert len(viewer.files) == 1


# ── one menu builder ──

def test_menu_labels_follow_language(tk_app):
    app = tk_app
    assert app._menubar.entrycget(0, "label") == "文件"

    app._switch_language("en")
    assert app._menubar.entrycget(0, "label") == "File"
    assert app._menubar.entrycget(1, "label") == "Tools"

    app._switch_language("zh")
    assert app._menubar.entrycget(0, "label") == "文件"


def test_menu_rebuild_does_not_duplicate_items(tk_app):
    app = tk_app
    for _ in range(3):
        app._switch_language("en")
        app._switch_language("zh")

    assert app._menubar.index("end") + 1 == 5, "cascades were duplicated"
    assert app._menu_tools.index("end") + 1 == 2, "tool items were duplicated"
    assert app._menu_lang.index("end") + 1 == 2


# ── one modal-dialog base ──

def test_modal_dialog_cancel_returns_none(tk_app):
    from ui_kit import ModalDialog

    dialog = ModalDialog(tk_app.root, "title")
    dialog._cancel()
    assert dialog.result is None


def test_modal_dialog_finish_returns_value(tk_app):
    from ui_kit import ModalDialog

    dialog = ModalDialog(tk_app.root, "title")
    dialog._finish(("save", "C:/out"))
    assert dialog.result == ("save", "C:/out")


def test_delete_confirm_dialog_returns_choice(tk_app):
    from annotator_window import DeleteConfirmDialog

    dialog = DeleteConfirmDialog(tk_app.root, "message", "title")
    dialog._remember.set(True)
    dialog._done(True)
    assert dialog.result == (True, True)


def test_crop_dialogs_are_modal_subclasses(tk_app):
    from cropper_window import SaveCropDialog, SelectImagesDialog
    from ui_kit import ModalDialog

    assert issubclass(SaveCropDialog, ModalDialog)
    assert issubclass(SelectImagesDialog, ModalDialog)

    save = SaveCropDialog(tk_app.root, "msg", "title")
    save._finish(("save", None))
    assert save.result == ("save", None)

    picker = SelectImagesDialog(tk_app.root, ["a.jpg", "b.jpg"])
    picker._sel("none")
    assert picker._tree.selection() == ()
    picker._sel("invert")
    assert len(picker._tree.selection()) == 2
    picker._apply()
    assert sorted(picker.result) == ["a.jpg", "b.jpg"]


# ── one binding table ──

EXPECTED_SEQUENCES = [
    "<Left>", "<Right>", "<Escape>", "<Delete>",
    "<Control-z>", "<Control-y>", "<Control-s>",
    "a", "A", "d", "D", "0",
    "<Control-Shift-KeyPress-A>", "<Control-Shift-KeyPress-d>",
]


def test_every_shortcut_is_bound_on_window_and_canvas(tk_app):
    aw = _annotator(tk_app)
    missing = []
    for sequence in EXPECTED_SEQUENCES:
        if not aw.bind(sequence):
            missing.append(f"window:{sequence}")
        if not aw._viewer.canvas.bind(sequence):
            missing.append(f"canvas:{sequence}")
    assert missing == []


def test_shortcut_action_still_reaches_the_handler(tk_app, tmp_path):
    """The table wraps handlers; make sure the wrapper calls the real method."""
    aw = _annotator(tk_app)
    folder = tmp_path / "imgs"
    folder.mkdir()
    for name in ("a", "b"):
        Image.new("RGB", (32, 24), (1, 1, 1)).save(folder / f"{name}.jpg", "JPEG")
    aw._viewer.load_folder(str(folder))
    tk_app.root.update()

    calls = []
    aw._nav_next = lambda: calls.append("next")
    aw._bind_keys()
    aw._shortcuts["<Right>"]()
    assert calls == ["next"]

    digits = []
    aw._on_digit = lambda n: digits.append(n)
    aw._bind_keys()
    aw._shortcuts["3"]()
    assert digits == [3]
