# -*- coding: utf-8 -*-
"""Regression tests for the v1.3.4 annotator fixes.

Covers: navigation stopping at the ends, deleting under a filter, the label
file never being resurrected after a delete, re-opening a folder, the
background label scan, and the bitmap cache used while dragging.
"""
import os
import time

import pytest

from PIL import Image


def make_folder(folder, names, annotated=()):
    """Create <name>.jpg for each name, plus a one-box .txt for `annotated`."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        Image.new("RGB", (64, 48), (30, 30, 30)).save(folder / f"{name}.jpg", "JPEG")
        if name in annotated:
            (folder / f"{name}.txt").write_text("0 0.5 0.5 0.4 0.4\n", encoding="utf-8")


def open_annotator(app):
    app._open_annotator()
    aw = app._annot_win
    aw._settings.delete_remember = True
    aw._settings.delete_default_yes = True
    aw._auto_save_var.set(True)
    return aw


def open_folder(aw, app, path, monkeypatch):
    """Drive the real 'open folder' button path with a preset dialog answer."""
    import annotator_window
    monkeypatch.setattr(annotator_window.filedialog, "askdirectory",
                        lambda **kw: str(path))
    aw._open_folder()
    app.root.update()
    pump_scan(aw, app)
    return aw


def pump_scan(aw, app, timeout=10.0):
    end = time.perf_counter() + timeout
    while aw._scanning and time.perf_counter() < end:
        app.root.update()
        time.sleep(0.005)
    app.root.update()
    assert not aw._scanning, "label scan did not finish"


def current_name(aw):
    path = aw._viewer.current_path
    return os.path.basename(path) if path else None


def rows(aw):
    return [aw._img_tree.set(i, "name") for i in aw._img_tree.get_children()]


# ── navigation must stop at the ends (was: wrapped around) ──

def test_next_stops_at_last_image(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    make_folder(tmp_path / "imgs", ["a", "b", "c"])
    open_folder(aw, tk_app, tmp_path / "imgs", monkeypatch)

    aw._viewer.goto_index(2)
    tk_app.root.update()
    assert current_name(aw) == "c.jpg"

    aw._nav_next()
    tk_app.root.update()
    assert current_name(aw) == "c.jpg", "next wrapped past the last image"


def test_prev_stops_at_first_image(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    make_folder(tmp_path / "imgs", ["a", "b", "c"])
    open_folder(aw, tk_app, tmp_path / "imgs", monkeypatch)

    aw._viewer.goto_index(0)
    tk_app.root.update()
    aw._nav_prev()
    tk_app.root.update()
    assert current_name(aw) == "a.jpg", "prev wrapped before the first image"


def test_next_stops_at_the_end_of_the_filtered_set(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    make_folder(tmp_path / "imgs", ["a", "b", "c"], annotated={"a", "c"})
    open_folder(aw, tk_app, tmp_path / "imgs", monkeypatch)
    aw._filter_state_key = "annotated"
    aw._refresh_img_list()
    assert rows(aw) == ["a.jpg", "c.jpg"]

    aw._viewer.goto_index(2)          # c, the last annotated one
    tk_app.root.update()
    aw._nav_next()
    tk_app.root.update()
    assert current_name(aw) == "c.jpg"


# ── navigation must not rebuild the list (it used to, ~O(n) per keypress) ──

def test_navigation_does_not_rebuild_the_image_list(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    make_folder(tmp_path / "imgs", [f"img{i}" for i in range(12)])
    open_folder(aw, tk_app, tmp_path / "imgs", monkeypatch)

    calls = []
    original = aw._refresh_img_list
    monkeypatch.setattr(aw, "_refresh_img_list",
                        lambda *a, **k: (calls.append(1), original(*a, **k))[1])
    aw._nav_next()
    aw._nav_next()
    tk_app.root.update()
    assert calls == [], "navigation still rebuilds the whole image list"


# ── deletion under a filter (reported: window stayed on the deleted image) ──

def test_delete_under_filter_shows_the_next_visible_image(tk_app, tmp_path, monkeypatch):
    """b and d are unannotated; the raw next image after b (c) is filtered out."""
    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a", "b", "c", "d"], annotated={"a", "c"})
    open_folder(aw, tk_app, folder, monkeypatch)
    aw._filter_state_key = "unannotated"
    aw._refresh_img_list()
    assert rows(aw) == ["b.jpg", "d.jpg"]

    aw._viewer.goto_index(aw._viewer.files.index(str(folder / "b.jpg")))
    tk_app.root.update()

    aw._delete_image()
    tk_app.root.update()

    assert not (folder / "b.jpg").exists()
    assert current_name(aw) == "d.jpg", "viewer stayed on a filtered-out image"
    assert rows(aw) == ["d.jpg"]
    assert aw._viewer.count == 3
    assert aw._viewer.current_path in aw._viewer.files


def test_delete_leaves_no_stale_label_file(tk_app, tmp_path, monkeypatch):
    """Reported: the label reappeared, so the image 'came back' as annotated."""
    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a", "b"], annotated={"a", "b"})
    open_folder(aw, tk_app, folder, monkeypatch)

    aw._viewer.goto_index(1)
    tk_app.root.update()
    aw._viewer.set_boxes([])              # user cleared the boxes → dirty
    aw._dirty = True

    aw._delete_image()
    tk_app.root.update()
    aw._save(silent=True)                 # an autosave must not resurrect it
    tk_app.root.update()

    assert not (folder / "b.jpg").exists()
    assert not (folder / "b.txt").exists(), "save() recreated the deleted label"
    assert current_name(aw) == "a.jpg"


def test_deleting_the_last_visible_image_clears_the_canvas(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a", "b"], annotated={"a"})
    open_folder(aw, tk_app, folder, monkeypatch)
    aw._filter_state_key = "unannotated"
    aw._refresh_img_list()
    assert rows(aw) == ["b.jpg"]

    aw._viewer.goto_index(1)
    tk_app.root.update()
    aw._delete_image()
    tk_app.root.update()

    assert aw._viewer.count == 1
    assert aw._viewer.current_path is None, "canvas kept showing a filtered-out image"
    assert rows(aw) == []
    assert "0/1" in aw._img_panel["text"]


def test_delete_failure_is_reported_and_keeps_the_image(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a", "b"])
    open_folder(aw, tk_app, folder, monkeypatch)
    aw._viewer.goto_index(0)
    tk_app.root.update()

    import annotator_window
    shown = []

    def boom(src, dst):
        raise OSError("locked by another program")

    monkeypatch.setattr(annotator_window.shutil, "move", boom)
    monkeypatch.setattr(annotator_window.messagebox, "showerror",
                        lambda *a, **k: shown.append(a))

    aw._delete_image()
    tk_app.root.update()

    assert shown, "the user got no error dialog"
    assert (folder / "a.jpg").exists()
    assert aw._viewer.current_path == str(folder / "a.jpg")
    assert current_name(aw) == "a.jpg"


# ── re-opening a folder must pick up added/removed files ──

def test_reopening_the_folder_refreshes_the_list(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a", "b", "c"])
    open_folder(aw, tk_app, folder, monkeypatch)
    assert rows(aw) == ["a.jpg", "b.jpg", "c.jpg"]

    (folder / "c.jpg").unlink()
    Image.new("RGB", (64, 48), (1, 2, 3)).save(folder / "d.jpg", "JPEG")

    open_folder(aw, tk_app, folder, monkeypatch)     # same path, re-opened
    assert rows(aw) == ["a.jpg", "b.jpg", "d.jpg"]
    assert aw._viewer.count == 3


def test_reopening_with_a_filter_applies_it_after_the_scan(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a", "b", "c"], annotated={"b"})
    open_folder(aw, tk_app, folder, monkeypatch)

    aw._filter_state_key = "unannotated"
    aw._refresh_img_list()
    assert rows(aw) == ["a.jpg", "c.jpg"]

    make_folder(folder, ["d"], annotated={"d"})      # a new annotated image
    open_folder(aw, tk_app, folder, monkeypatch)
    assert rows(aw) == ["a.jpg", "c.jpg"], "the filter was ignored after re-open"


# ── background label scan ──

def test_scan_fills_the_cache_and_the_check_marks(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a", "b", "c"], annotated={"a", "c"})
    open_folder(aw, tk_app, folder, monkeypatch)

    assert set(aw._annot_cache) == set(aw._viewer.files)
    marks = {aw._img_tree.set(i, "name"): aw._img_tree.set(i, "chk")
             for i in aw._img_tree.get_children()}
    assert marks == {"a.jpg": "✓", "b.jpg": "", "c.jpg": "✓"}


def test_filter_uses_the_scan_result(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a", "b", "c", "d"], annotated={"a", "d"})
    open_folder(aw, tk_app, folder, monkeypatch)

    aw._filter_state_key = "annotated"
    aw._refresh_img_list()
    assert rows(aw) == ["a.jpg", "d.jpg"]

    aw._filter_state_key = "unannotated"
    aw._refresh_img_list()
    assert rows(aw) == ["b.jpg", "c.jpg"]


# ── bitmap cache: dragging must not rebuild the scaled image ──

def test_drag_keeps_the_cached_bitmap(tk_app, tmp_path, monkeypatch):
    from image_cropper import Region

    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a"])
    open_folder(aw, tk_app, folder, monkeypatch)
    aw._viewer.set_boxes([Region(0.2, 0.2, 0.2, 0.2, "0")])
    aw._viewer.selected = 0
    tk_app.root.update()

    viewer = aw._viewer
    item_before = viewer._img_item
    photo_before = viewer._photo
    key_before = viewer._photo_key
    assert item_before is not None

    viewer.on_draw_start(30, 30)          # grab the box
    for i in range(10):
        viewer.on_draw_move(30 + i, 30 + i)
    viewer.on_draw_end(40, 40)
    tk_app.root.update()

    assert viewer._img_item == item_before, "the bitmap item was recreated"
    assert viewer._photo is photo_before, "the scaled bitmap was rebuilt"
    assert viewer._photo_key == key_before
    assert viewer._render_overlay_only.__doc__


def test_zoom_rebuilds_the_bitmap_once(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a"])
    open_folder(aw, tk_app, folder, monkeypatch)

    viewer = aw._viewer
    photo_fit = viewer._photo
    viewer.zoom_at(100, 100, 2.0)
    viewer._render()                      # same scale → cached
    assert viewer._photo is not photo_fit and viewer._photo is not None
    same = viewer._photo
    viewer._render()
    assert viewer._photo is same, "rendering at an unchanged scale rebuilt it"


# ── shortcuts are visible in the window ──

def test_shortcut_line_shows_every_binding(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    keys = aw._lbl_shortcuts["text"]
    mouse = aw._lbl_shortcuts_mouse["text"]
    for token in ("0-9", "A/D", "Shift+D", "Ctrl+Shift+A/D", "Ctrl+S",
                  "Ctrl+Z", "Ctrl+Y", "Delete", "Esc"):
        assert token in keys, f"missing keyboard shortcut hint: {token}"
    for token in ("拖拽", "右键", "滚轮", "中键", "双击"):
        assert token in mouse, f"missing mouse shortcut hint: {token}"

    tk_app._switch_language("en")
    tk_app.root.update()
    assert "Keyboard:" in aw._lbl_shortcuts["text"]
    for token in ("0-9", "Shift+D", "Ctrl+S"):
        assert token in aw._lbl_shortcuts["text"]
    assert "Mouse:" in aw._lbl_shortcuts_mouse["text"]
    for token in ("wheel", "middle-drag", "double-click"):
        assert token in aw._lbl_shortcuts_mouse["text"]


# ── browsing an unannotated image creates its (empty) label file ──

def test_browsing_creates_an_empty_label_file(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a", "b"])            # neither image has a label file
    open_folder(aw, tk_app, folder, monkeypatch)   # opens (browses) a.jpg

    first = folder / "a.txt"
    assert first.exists(), "browsing did not create the label file"
    assert first.read_text(encoding="utf-8") == "", "the label file is not empty"
    # it still counts as unannotated: no ✓ mark, filter unchanged
    assert aw._img_tree.set(str(folder / "a.jpg"), "chk") == ""
    maybe = folder / "b.txt"
    assert not maybe.exists(), "a label was created for an image never shown"


def test_navigating_creates_the_label_of_each_browsed_image(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a", "b", "c"])
    open_folder(aw, tk_app, folder, monkeypatch)

    assert (folder / "a.txt").exists()
    aw._nav_next()
    tk_app.root.update()
    assert (folder / "b.txt").exists()
    assert not (folder / "c.txt").exists(), "a label was created without browsing"
    aw._nav_next()
    tk_app.root.update()
    assert (folder / "c.txt").exists()


def test_browsing_leaves_annotated_labels_untouched(tk_app, tmp_path, monkeypatch):
    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a"], annotated={"a"})
    label = folder / "a.txt"
    before = label.read_text(encoding="utf-8")

    open_folder(aw, tk_app, folder, monkeypatch)

    assert label.read_text(encoding="utf-8") == before
    assert aw._img_tree.set(str(label.with_suffix(".jpg")), "chk") == "✓"


def test_browsing_leaves_an_existing_empty_label_alone(tk_app, tmp_path, monkeypatch):
    """A present-but-empty file may be hand-made: never rewrite it."""
    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a"])
    label = folder / "a.txt"
    label.write_text("\n\n", encoding="utf-8")

    open_folder(aw, tk_app, folder, monkeypatch)

    assert label.read_text(encoding="utf-8") == "\n\n"


def test_unwritable_label_folder_does_not_break_browsing(tk_app, tmp_path, monkeypatch):
    import annotator_window

    aw = open_annotator(tk_app)
    folder = tmp_path / "imgs"
    make_folder(folder, ["a", "b"])
    monkeypatch.setattr(annotator_window, "write_yolo_txt",
                        lambda *a, **k: False)      # read-only folder

    open_folder(aw, tk_app, folder, monkeypatch)
    aw._nav_next()                                  # must not raise
    tk_app.root.update()

    assert aw._viewer.current_path.endswith("b.jpg")
    assert not (folder / "a.txt").exists()
