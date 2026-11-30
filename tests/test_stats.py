# -*- coding: utf-8 -*-
"""Statistics overview: per-label box counts and the toolbar button."""
import pytest

from image_cropper import Region
from yolo_annotation import SHAPE_TYPES, summarize_boxes

from test_annotator_flows import (make_folder, open_annotator, open_folder,
                                  pump_scan)


def box(label, shape=None):
    region = Region(0.1, 0.1, 0.2, 0.2, str(label))
    if shape:
        region.shape = shape
    return region


# ── summarize_boxes ──

def test_counts_lines_per_label_and_the_total():
    rows, total = summarize_boxes(["defect", "crack"],
                                  [box(0), box(0), box(1)])
    assert [name for name, _ in rows] == ["defect", "crack"]
    assert rows[0][1]["rectangle"] == 2
    assert rows[1][1]["rectangle"] == 1
    assert total["rectangle"] == 3
    assert total["all"] == 3
    assert total["polygon"] == 0


def test_every_class_keeps_a_row_even_without_boxes():
    rows, total = summarize_boxes(["a", "b", "c"], [box(2)])
    assert [name for name, _ in rows] == ["a", "b", "c"]
    assert rows[0][1]["rectangle"] == 0
    assert rows[2][1]["rectangle"] == 1
    assert total["all"] == 1


def test_label_outside_the_class_list_is_appended_by_its_default_name():
    rows, total = summarize_boxes(["defect"], [box(0), box(5)])
    assert [name for name, _ in rows] == ["defect", "类别_5"]
    assert total["all"] == 2


def test_shape_goes_into_its_own_column():
    rows, total = summarize_boxes(["defect"], [box(0, "polygon"), box(0)])
    counts = rows[0][1]
    assert counts["polygon"] == 1
    assert counts["rectangle"] == 1
    assert total["polygon"] == 1 and total["all"] == 2


def test_unknown_shape_falls_back_to_rectangle():
    rows, _ = summarize_boxes(["defect"], [box(0, "squiggle")])
    assert rows[0][1]["rectangle"] == 1


def test_non_numeric_label_is_used_as_is():
    rows, _ = summarize_boxes(["defect"], [box("fallback")])
    assert [name for name, _ in rows] == ["defect", "fallback"]


def test_empty_folder_still_lists_the_classes():
    rows, total = summarize_boxes(["defect", "crack"], [])
    assert len(rows) == 2
    assert total["all"] == 0


def test_duplicate_class_names_share_one_row():
    rows, _ = summarize_boxes(["defect", "defect"], [box(0), box(1)])
    assert [name for name, _ in rows] == ["defect"]
    assert rows[0][1]["rectangle"] == 2


# ── dialog ──

def test_dialog_lists_every_label_and_the_total_row(tk_app):
    import annotator_window
    rows, total = summarize_boxes(["defect", "crack"], [box(0), box(0), box(1)])
    dialog = annotator_window.AnnotationStatsDialog(tk_app.root, rows, total)
    try:
        values = [tuple(str(v) for v in dialog._tree.item(i, "values"))
                  for i in dialog._tree.get_children()]
        assert values[0] == ("defect", "0", "2", "0", "0", "0", "0", "0", "2")
        assert values[1] == ("crack", "0", "1", "0", "0", "0", "0", "0", "1")
        assert values[-1] == ("Total", "0", "3", "0", "0", "0", "0", "0", "3")
        assert dialog._tree.item(dialog._tree.get_children()[-1],
                                 "tags") == ("total",)
    finally:
        dialog.destroy()


def test_dialog_headers_match_the_reference_table(tk_app):
    import annotator_window
    rows, total = summarize_boxes(["defect"], [])
    dialog = annotator_window.AnnotationStatsDialog(tk_app.root, rows, total)
    try:
        headings = [dialog._tree.heading(c, "text")
                    for c in dialog._tree["columns"]]
        assert headings == ["Label"] + list(SHAPE_TYPES) + ["Total"]
    finally:
        dialog.destroy()


# ── toolbar entry point ──

class _SpyDialog:
    """Stands in for the modal dialog so tests never block."""

    calls = []

    def __init__(self, parent, rows, total):
        _SpyDialog.calls.append((rows, total))

    def show(self):
        return None


@pytest.fixture
def spy_dialog(monkeypatch):
    _SpyDialog.calls = []
    import annotator_window
    monkeypatch.setattr(annotator_window, "AnnotationStatsDialog", _SpyDialog)
    return _SpyDialog


def test_button_sits_next_to_copy_prev(tk_app):
    aw = open_annotator(tk_app)
    assert aw._stats_btn.cget("text") == "统计总览"
    info = aw._stats_btn.pack_info()
    assert info["side"] == "left"


def test_stats_without_a_folder_warns_instead_of_opening(tk_app, spy_dialog):
    aw = open_annotator(tk_app)
    aw._show_stats()
    assert spy_dialog.calls == []
    assert aw._status_var.get() == "请先打开图像文件夹。"


def test_stats_count_the_whole_folder(tk_app, tmp_path, monkeypatch, spy_dialog):
    aw = open_annotator(tk_app)
    make_folder(tmp_path / "imgs", ["a", "b", "c"], annotated=("a", "b"))
    open_folder(aw, tk_app, tmp_path / "imgs", monkeypatch)
    aw._class_names = ["defect", "crack"]

    aw._show_stats()

    assert len(spy_dialog.calls) == 1
    rows, total = spy_dialog.calls[0]
    assert total["all"] == 2
    assert [name for name, _ in rows] == ["defect", "crack"]


def test_stats_include_unsaved_edits_of_the_current_image(tk_app, tmp_path,
                                                         monkeypatch, spy_dialog):
    aw = open_annotator(tk_app)
    make_folder(tmp_path / "imgs", ["a"], annotated=())
    open_folder(aw, tk_app, tmp_path / "imgs", monkeypatch)

    aw._viewer.set_boxes([box(0), box(0)])
    aw._dirty = True
    aw._show_stats()

    rows, total = spy_dialog.calls[0]
    assert total["all"] == 2


def test_stats_wait_for_a_running_scan(tk_app, tmp_path, monkeypatch, spy_dialog):
    aw = open_annotator(tk_app)
    make_folder(tmp_path / "imgs", ["a", "b"])
    open_folder(aw, tk_app, tmp_path / "imgs", monkeypatch)

    aw._scanning = True          # pretend the background scan is in flight
    aw._show_stats()
    assert spy_dialog.calls == []       # no half-scanned table
    assert aw._stats_pending is True

    aw._scanning = False
    aw._open_stats_when_scanned()
    assert len(spy_dialog.calls) == 1
    assert aw._stats_pending is False
