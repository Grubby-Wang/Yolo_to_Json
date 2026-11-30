"""
YOLO Annotation Tool window (Toplevel).

Full box editing on the shared viewer base: draw / select / move / 8-handle
resize / delete / reassign class, undo-redo per image, a synchronized box
list, wheel zoom + middle-drag pan, and per-image YOLO .txt persistence
with optional auto-save on navigation.
"""

import os
import queue
import shutil
import threading
import tkinter as tk
from functools import partial
from tkinter import ttk, filedialog, messagebox

import lang
from viewer_base import ImageViewerBase
from ui_theme import (BOX_PALETTE, BG_MAIN, FG_ACCENT, FG_SUCCESS, FG_WARN,
                      FG_ERROR, FG_HINT, FG_DIM, DRAG_COLOR, FONT_TITLE)
from yolo_annotation import (parse_yolo_txt, write_yolo_txt,
                             load_classes_txt, save_classes_txt,
                             label_path_for, summarize_boxes, SHAPE_TYPES)
from class_manager import ClassManagerFrame
from image_cropper import Region
from ui_kit import ModalDialog, focus_window

HANDLE = 6          # half-size of resize handles, canvas px
MIN_BOX_PX = 3      # minimum box size, image px
SCAN_CHUNK = 200    # label files parsed between UI updates while scanning


def _copy_boxes(boxes):
    return [Region(b.x, b.y, b.w, b.h, b.label) for b in boxes]


def _boxes_sig(boxes):
    return tuple((b.x, b.y, b.w, b.h, b.label) for b in boxes)


class AnnotatorViewer(ImageViewerBase):
    """Canvas with full rectangle-annotation editing (image-px math)."""

    def __init__(self, parent, **kw):
        super().__init__(parent, enable_zoom_pan=True, **kw)
        self.boxes = []                # list[Region], label = class_id str
        self.selected = None           # index into boxes
        self.current_class_id = 0
        self.get_class_names = lambda: []   # injected by the window
        self.on_boxes_changed = None   # callable()
        self.on_selection_changed = None    # callable()
        self.on_class_assigned = None  # callable(cid) after a box got class cid

        self._mode = None              # 'draw' | 'move' | 'resize'
        self._drag_start = None        # image-px anchor
        self._drag_rect = None         # preview while drawing
        self._drag_idx = None
        self._handle = None
        self._move_orig = None         # box px snapshot at move-gesture start
        self._gesture_orig = None      # undo snapshot taken at gesture start
        self._undo_stack = []
        self._redo_stack = []

        self.canvas.bind("<ButtonPress-3>", self._on_right_press)

    # ── Public API ──

    def set_boxes(self, boxes):
        self.boxes = _copy_boxes(boxes)
        self.selected = None
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._cancel_gesture()
        self._render_overlay_only()
        self._notify_selection()

    def get_boxes(self):
        return _copy_boxes(self.boxes)

    def undo(self):
        if not self._undo_stack:
            return
        self._redo_stack.append(_copy_boxes(self.boxes))
        self.boxes = self._undo_stack.pop()
        self.selected = None
        self._render_overlay_only()
        self._notify_change()
        self._notify_selection()

    def redo(self):
        if not self._redo_stack:
            return
        self._undo_stack.append(_copy_boxes(self.boxes))
        self.boxes = self._redo_stack.pop()
        self.selected = None
        self._render_overlay_only()
        self._notify_change()
        self._notify_selection()

    @property
    def can_undo(self):
        return bool(self._undo_stack)

    @property
    def can_redo(self):
        return bool(self._redo_stack)

    def delete_selected(self):
        if self.selected is None or not (0 <= self.selected < len(self.boxes)):
            return
        self._begin_gesture()
        del self.boxes[self.selected]
        self.selected = None
        self._commit_gesture()

    def set_class_of_selected(self, cid):
        if self.selected is None or not (0 <= self.selected < len(self.boxes)):
            return
        b = self.boxes[self.selected]
        if b.label == str(cid):
            return
        self._begin_gesture()
        b.label = str(cid)
        self._commit_gesture()
        # the class just used becomes the current one: the next drawn box
        # keeps it ("change 1→2" must make the NEXT box 2 as well)
        if self.on_class_assigned:
            self.on_class_assigned(cid)

    def set_class_of_box(self, index, cid):
        """Give one box (by index) a new class, as an undoable edit.

        Used by the box list, where the edited row is not necessarily the
        one that was last selected on the canvas. Returns True when the box
        actually changed.
        """
        if not (0 <= index < len(self.boxes)):
            return False
        box = self.boxes[index]
        if str(box.label) == str(cid):
            return False
        self._begin_gesture()
        box.label = str(cid)
        self.selected = index
        self._commit_gesture()
        self._notify_selection()
        return True

    # ── Gesture plumbing ──

    def _begin_gesture(self):
        self._gesture_orig = _copy_boxes(self.boxes)

    def _commit_gesture(self):
        orig = self._gesture_orig
        self._gesture_orig = None
        self._cancel_gesture()
        if orig is not None and _boxes_sig(orig) != _boxes_sig(self.boxes):
            self._undo_stack.append(orig)
            if len(self._undo_stack) > 100:
                self._undo_stack.pop(0)
            self._redo_stack.clear()
            self._render_overlay_only()
            self._notify_change()
        else:
            self._render_overlay_only()

    def _cancel_gesture(self):
        self._mode = None
        self._drag_start = None
        self._drag_rect = None
        self._drag_idx = None
        self._handle = None
        self._move_orig = None
        self._gesture_orig = None

    def _notify_change(self):
        if self.on_boxes_changed:
            self.on_boxes_changed()

    def _notify_selection(self):
        if self.on_selection_changed:
            self.on_selection_changed(self.selected)

    # ── Hit testing (image px) ──

    def _box_px(self, i):
        iw, ih = self.image_size()
        return self.boxes[i].to_pixels(iw, ih)  # (px, py, pw, ph)

    def _handle_points(self, x0, y0, x1, y1):
        """The 8 resize-handle anchor points, from box corners in image px."""
        mx, my = (x0 + x1) / 2, (y0 + y1) / 2
        return {'nw': (x0, y0), 'n': (mx, y0), 'ne': (x1, y0), 'e': (x1, my),
                'se': (x1, y1), 's': (mx, y1), 'sw': (x0, y1), 'w': (x0, my)}

    def _handle_at(self, ix, iy):
        if self.selected is None:
            return None
        r = HANDLE / self._scale + 2 / self._scale
        px = self._box_px(self.selected)
        x0, y0, x1, y1 = px[0], px[1], px[0] + px[2], px[1] + px[3]
        for name, (hx, hy) in self._handle_points(x0, y0, x1, y1).items():
            # edge handles only meaningful when the edge can move
            if abs(ix - hx) <= r and abs(iy - hy) <= r:
                if name == 'n' and (y1 - y0) < 4 * r:
                    continue
                if name == 's' and (y1 - y0) < 4 * r:
                    continue
                if name == 'e' and (x1 - x0) < 4 * r:
                    continue
                if name == 'w' and (x1 - x0) < 4 * r:
                    continue
                return name
        return None

    def _box_at(self, ix, iy):
        r = 2 / self._scale
        for i in range(len(self.boxes) - 1, -1, -1):
            bx0, by0, bw, bh = self._box_px(i)
            bx1, by1 = bx0 + bw, by0 + bh
            if bx0 - r <= ix <= bx1 + r and by0 - r <= iy <= by1 + r:
                return i
        return None

    # ── Left-button editing ──

    def _clamp_pt(self, ix, iy):
        iw, ih = self.image_size()
        return max(0, min(ix, iw)), max(0, min(iy, ih))

    def on_draw_start(self, ix, iy):
        if self._pil is None:
            return
        ix, iy = self._clamp_pt(ix, iy)
        h = self._handle_at(ix, iy)
        if h:
            self._mode = 'resize'
            self._handle = h
            self._drag_idx = self.selected
            self._begin_gesture()
            return
        b = self._box_at(ix, iy)
        if b is not None:
            self._mode = 'move'
            self._drag_idx = b
            self.selected = b
            self._drag_start = (ix, iy)
            iw, ih = self.image_size()
            self._move_orig = self.boxes[b].to_pixels(iw, ih)
            self._begin_gesture()
            self._render_overlay_only()
            self._notify_selection()
            return
        self._mode = 'draw'
        self._drag_start = (ix, iy)
        self._drag_rect = (ix, iy, ix, iy)
        if self.selected is not None:
            self.selected = None
            self._notify_selection()
        self._begin_gesture()

    def on_draw_move(self, ix, iy):
        if not self._mode:
            return
        ix, iy = self._clamp_pt(ix, iy)
        if self._mode == 'draw':
            x0, y0 = self._drag_start
            self._drag_rect = (min(x0, ix), min(y0, iy), max(x0, ix), max(y0, iy))
        elif self._mode == 'move':
            # anchor on the gesture-start snapshot: reading the live box
            # here compounded the displacement frame over frame (box ran away)
            iw, ih = self.image_size()
            bx0, by0, bw, bh = self._move_orig
            dx = ix - self._drag_start[0]
            dy = iy - self._drag_start[1]
            dx = max(-bx0, min(dx, iw - (bx0 + bw)))
            dy = max(-by0, min(dy, ih - (by0 + bh)))
            self.boxes[self._drag_idx] = Region.from_pixels(
                bx0 + dx, by0 + dy, bw, bh, iw, ih,
                self.boxes[self._drag_idx].label)
        elif self._mode == 'resize':
            self._resize_to(ix, iy)
        self._render_overlay_only()

    def _resize_to(self, ix, iy):
        iw, ih = self.image_size()
        b = self.boxes[self._drag_idx]
        x0, y0, bw, bh = b.to_pixels(iw, ih)
        x1, y1 = x0 + bw, y0 + bh
        h = self._handle
        if 'w' in h:
            x0 = max(0, min(ix, x1 - MIN_BOX_PX))
        if 'e' in h:
            x1 = max(x0 + MIN_BOX_PX, min(ix, iw))
        if 'n' in h:
            y0 = max(0, min(iy, y1 - MIN_BOX_PX))
        if 's' in h:
            y1 = max(y0 + MIN_BOX_PX, min(iy, ih))
        self.boxes[self._drag_idx] = Region.from_pixels(
            x0, y0, x1 - x0, y1 - y0, iw, ih, b.label)

    def on_draw_end(self, ix, iy):
        if not self._mode:
            return
        ix, iy = self._clamp_pt(ix, iy)
        if self._mode == 'draw':
            # derive from start+end, not _drag_rect: the latter is only
            # updated by move events, so press+release without any motion
            # would otherwise be misread as a zero-size click
            x0, y0 = self._drag_start
            rect = (min(x0, ix), min(y0, iy), max(x0, ix), max(y0, iy))
            pw = rect[2] - rect[0]
            ph = rect[3] - rect[1]
            if pw >= MIN_BOX_PX and ph >= MIN_BOX_PX:
                iw, ih = self.image_size()
                self.boxes.append(Region.from_pixels(
                    rect[0], rect[1], pw, ph, iw, ih, str(self.current_class_id)))
                self.selected = len(self.boxes) - 1
                self._commit_gesture()
                self._notify_selection()
            else:
                # Accidental click: nothing was appended, so dropping the
                # gesture is enough — no second rollback path needed.
                self._cancel_gesture()
                self._render_overlay_only()
        elif self._mode == 'move':
            self._commit_gesture()
        elif self._mode == 'resize':
            self._commit_gesture()

    # ── Right-click menu ──

    def _on_right_press(self, event):
        if self._pil is None:
            return
        ix, iy = self.canvas_to_image(event.x, event.y)
        idx = self._box_at(ix, iy)
        if idx is None:
            return
        self.selected = idx
        self._render_overlay_only()
        self._notify_selection()

        menu = tk.Menu(self, tearoff=0)
        class_menu = tk.Menu(menu, tearoff=0)
        for cid, name in enumerate(self.get_class_names()):
            class_menu.add_command(
                label=f"{cid}  {name}",
                command=lambda c=cid: self.set_class_of_selected(c))
        menu.add_cascade(label=lang.tr('annot_change_class'), menu=class_menu)
        menu.add_command(label=lang.tr('annot_delete_box'),
                         command=self.delete_selected)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    # ── Overlay rendering ──

    def _render_overlay(self):
        names = self.get_class_names()
        for i, b in enumerate(self.boxes):
            try:
                cid = int(b.label)
            except (TypeError, ValueError):
                cid = -1
            color = BOX_PALETTE[cid % len(BOX_PALETTE)] if cid >= 0 else FG_DIM
            px, py, pw, ph = self._box_px(i)
            x0, y0 = self.image_to_canvas(px, py)
            x1, y1 = self.image_to_canvas(px + pw, py + ph)
            sel = (i == self.selected)
            self.canvas.create_rectangle(
                x0, y0, x1, y1, outline=color,
                width=3 if sel else 2, tags=("overlay",))
            label = f"{cid} {names[cid]}" if 0 <= cid < len(names) else str(cid)
            if y0 >= 16:
                self.canvas.create_text(
                    x0 + 1, y0 - 3, text=label, fill=color,
                    anchor="sw", font=("Segoe UI", 9, "bold"), tags=("overlay",))
            else:
                self.canvas.create_text(
                    x0 + 1, y0 + 3, text=label, fill=color,
                    anchor="nw", font=("Segoe UI", 9, "bold"), tags=("overlay",))
            if sel:
                for hx, hy in self._handle_points(px, py, px + pw, py + ph).values():
                    cx, cy = self.image_to_canvas(hx, hy)
                    self.canvas.create_rectangle(
                        cx - HANDLE, cy - HANDLE, cx + HANDLE, cy + HANDLE,
                        fill="white", outline=color, width=1, tags=("overlay",))
        if self._drag_rect:
            x0, y0 = self.image_to_canvas(self._drag_rect[0], self._drag_rect[1])
            x1, y1 = self.image_to_canvas(self._drag_rect[2], self._drag_rect[3])
            self.canvas.create_rectangle(
                x0, y0, x1, y1, outline=DRAG_COLOR, width=1,
                dash=(4, 3), tags=("overlay",))


class ClassListShim:
    """Minimal settings-like object for ClassManagerFrame inside dialogs."""

    def __init__(self, mapping):
        self.class_names = dict(mapping)


class ClassEditorDialog(ModalDialog):
    """ClassManagerFrame in a modal dialog; result: list of names or None."""

    def __init__(self, parent, mapping):
        super().__init__(parent, lang.tr('annot_edit_classes'))
        self._frame = ClassManagerFrame(self, ClassListShim(mapping))
        self._frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=(8, 0))
        btns = ttk.Frame(self, padding=(8, 6, 8, 8))
        btns.pack(fill=tk.X)
        ttk.Button(btns, text=lang.tr('crop_confirm_btn_save'),
                   command=self._apply).pack(side=tk.RIGHT)
        # Closing with the window button keeps the old behaviour (apply);
        # Esc means cancel.
        self.protocol("WM_DELETE_WINDOW", self._apply)
        self.geometry("420x460")

    def _apply(self):
        self._finish(self._frame.get_class_list())


class DeleteConfirmDialog(ModalDialog):
    """Modal yes/no dialog with a remember-my-choice checkbox.

    result: (yes: bool, remember: bool), or None when dismissed.
    """

    def __init__(self, parent, message, title):
        super().__init__(parent, title)

        ttk.Label(self, text=message, justify=tk.LEFT, padding=12).pack()
        self._remember = tk.BooleanVar(value=False)
        ttk.Checkbutton(self, text=lang.tr('annot_delete_remember'),
                        variable=self._remember).pack(anchor=tk.W, padx=12)

        btns = ttk.Frame(self, padding=(12, 6, 12, 12))
        btns.pack(fill=tk.X)
        ttk.Button(btns, text=lang.tr('annot_delete_yes'), command=lambda: self._done(True)
                   ).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text=lang.tr('annot_delete_no'), command=lambda: self._done(False)
                   ).pack(side=tk.LEFT, padx=2)

    def _done(self, yes):
        self._finish((yes, self._remember.get()))


class AnnotationStatsDialog(ModalDialog):
    """Read-only table: one row per label, one column per shape type.

    Mirrors the LabelMe "statistics overview": per-label counts and a Total
    row. Shape names stay in English because they are format vocabulary.
    """

    HEADINGS = ("Label",) + SHAPE_TYPES + ("Total",)
    TOTAL_ROW_LABEL = "Total"

    def __init__(self, parent, rows, total):
        super().__init__(parent, lang.tr('annot_stats'))
        self.resizable(True, True)

        columns = ("label",) + SHAPE_TYPES + ("all",)
        body = ttk.Frame(self)
        body.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10, 4))
        self._tree = ttk.Treeview(body, columns=columns, show="headings",
                                  height=max(3, min(24, len(rows) + 1)))
        for col, heading in zip(columns, self.HEADINGS):
            self._tree.heading(col, text=heading)
            if col == "label":
                self._tree.column(col, width=170, minwidth=110, anchor=tk.W,
                                  stretch=True)
            elif col == "all":
                self._tree.column(col, width=70, minwidth=60, anchor=tk.CENTER,
                                  stretch=False)
            else:
                self._tree.column(col, width=88, minwidth=70, anchor=tk.CENTER,
                                  stretch=False)
        for name, counts in rows:
            self._tree.insert("", tk.END, values=(
                (name,) + tuple(counts[shape] for shape in SHAPE_TYPES)
                + (sum(counts[shape] for shape in SHAPE_TYPES),)))
        self._tree.insert("", tk.END, tags=("total",), values=(
            (self.TOTAL_ROW_LABEL,)
            + tuple(total[shape] for shape in SHAPE_TYPES) + (total['all'],)))
        self._tree.tag_configure("total", font=FONT_TITLE)

        scroll = ttk.Scrollbar(body, orient=tk.VERTICAL, command=self._tree.yview)
        self._tree.configure(yscrollcommand=scroll.set)
        self._tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        btns = ttk.Frame(self, padding=(10, 4, 10, 10))
        btns.pack(fill=tk.X)
        ttk.Button(btns, text=lang.tr('btn_close'),
                   command=self._cancel).pack(side=tk.RIGHT)


class AnnotatorWindow(tk.Toplevel):
    def __init__(self, parent, settings):
        super().__init__(parent)
        self._settings = settings
        self._dirty = False
        self._classes_dirty = False
        self._class_names = []
        self._current_class = 0  # restored from settings once classes load
        # path → parsed boxes (saved state); drives ✓ marks, filters, jumps
        self._annot_cache = {}
        # Background label scan: parsing every .txt on the UI thread stalls
        # large folders, so it runs in a worker and reports through a queue.
        self._scan_queue = queue.Queue()
        self._scan_token = 0
        self._scanning = False
        self._syncing_list = False      # programmatic tree selection in progress
        self._filter_state_key = 'all'      # all | annotated | unannotated
        self._filter_label_key = 'all'      # all | class-id string
        self._filter_state_keys = ['all', 'annotated', 'unannotated']
        self._filter_label_keys = ['all']
        # Inline class editor in the box list (created on double-click)
        self._class_editor = None
        self._class_edit_index = -1
        self._class_edit_done = True
        self._class_editor_job = None      # pending "focus really left?" check
        self._stats_pending = False        # waiting for the scan, then open stats
        self._stats_job = None             # id of the pending "wait for scan" tick

        self.title(f"{lang.tr('annot_tool')} — YoloToJson")
        self.geometry(settings.annot_window_geometry)
        self.minsize(960, 600)
        self.configure(bg=BG_MAIN)

        self._i18n = []          # (widget, lang key) pairs retranslated in place
        self._build_ui()
        self._bind_keys()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── UI construction ──

    def _build_ui(self):
        self._build_toolbar()           # open / navigate / undo / save
        self._build_class_bar()         # current class + edit classes
        self._build_shortcuts_bar()     # keyboard + mouse cheat sheet
        self._build_body()              # canvas + box list + image list
        self._build_status_bar()

    def _build_toolbar(self):
        bar1 = ttk.Frame(self)
        bar1.pack(fill=tk.X, padx=8, pady=(8, 2))
        self._bind_text(ttk.Button(bar1, command=self._open_folder),
                        'crop_open_folder').pack(side=tk.LEFT, padx=2)
        ttk.Separator(bar1, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8)
        self._bind_text(ttk.Button(bar1, width=7, command=self._nav_prev),
                        'crop_prev').pack(side=tk.LEFT, padx=2)
        self._lbl_counter = ttk.Label(bar1, text="-", foreground=FG_ACCENT)
        self._lbl_counter.pack(side=tk.LEFT, padx=6)
        self._bind_text(ttk.Button(bar1, width=7, command=self._nav_next),
                        'crop_next').pack(side=tk.LEFT, padx=2)
        self._bind_text(ttk.Label(bar1), 'crop_goto').pack(side=tk.LEFT, padx=(10, 2))
        self._spin_goto = ttk.Spinbox(bar1, from_=1, to=1, width=5)
        self._spin_goto.pack(side=tk.LEFT)
        self._spin_goto.bind("<Return>", self._on_goto)

        ttk.Separator(bar1, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8)
        self._btn_undo = self._bind_text(
            ttk.Button(bar1, width=6, command=self._undo, state="disabled"),
            'annot_undo')
        self._btn_undo.pack(side=tk.LEFT, padx=2)
        self._btn_redo = self._bind_text(
            ttk.Button(bar1, width=6, command=self._redo, state="disabled"),
            'annot_redo')
        self._btn_redo.pack(side=tk.LEFT, padx=2)
        self._bind_text(ttk.Button(bar1, command=self._copy_prev),
                        'annot_copy_prev').pack(side=tk.LEFT, padx=2)
        self._stats_btn = self._bind_text(
            ttk.Button(bar1, command=self._show_stats), 'annot_stats')
        self._stats_btn.pack(side=tk.LEFT, padx=2)

        self._auto_save_var = tk.BooleanVar(value=self._settings.annot_auto_save)
        self._bind_text(
            ttk.Checkbutton(bar1, variable=self._auto_save_var,
                            command=self._persist_auto_save),
            'crop_auto_save').pack(side=tk.RIGHT, padx=4)
        self._btn_save = self._bind_text(
            ttk.Button(bar1, command=self._save, state="disabled"), 'annot_save')
        self._btn_save.pack(side=tk.RIGHT, padx=2)

    def _build_class_bar(self):
        bar2 = ttk.Frame(self)
        bar2.pack(fill=tk.X, padx=8, pady=(2, 4))
        self._bind_text(ttk.Label(bar2), 'annot_current_class').pack(
            side=tk.LEFT, padx=2)
        self._cmb_class = ttk.Combobox(bar2, state="readonly", width=24)
        self._cmb_class.pack(side=tk.LEFT, padx=4)
        self._cmb_class.bind("<<ComboboxSelected>>", self._on_class_selected)
        self._bind_text(ttk.Button(bar2, command=self._edit_classes),
                        'annot_edit_classes').pack(side=tk.LEFT, padx=2)

    def _build_shortcuts_bar(self):
        # Two lines (keyboard / mouse) so a long Chinese sentence does not
        # wrap into an orphan fragment.
        bar3 = ttk.Frame(self)
        bar3.pack(fill=tk.X, padx=8, pady=(0, 2))
        self._lbl_shortcuts = self._bind_text(
            ttk.Label(bar3, foreground=FG_HINT, justify=tk.LEFT),
            'annot_shortcuts_keys')
        self._lbl_shortcuts.pack(fill=tk.X, anchor=tk.W)
        self._lbl_shortcuts_mouse = self._bind_text(
            ttk.Label(bar3, foreground=FG_HINT, justify=tk.LEFT),
            'annot_shortcuts_mouse')
        self._lbl_shortcuts_mouse.pack(fill=tk.X, anchor=tk.W)
        self.bind("<Configure>", self._on_window_configure)

    def _build_body(self):
        body = ttk.Frame(self)
        body.pack(fill=tk.BOTH, expand=True, padx=8)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)

        self._viewer = AnnotatorViewer(body)
        self._viewer.grid(row=0, column=0, sticky="nsew")
        self._viewer.on_boxes_changed = self._on_boxes_changed
        self._viewer.on_selection_changed = self._on_selection_changed
        self._viewer.on_image_changed = self._on_image_changed
        self._viewer.get_class_names = lambda: self._class_names
        self._viewer.on_class_assigned = self._on_class_assigned

        side = ttk.Frame(body)
        side.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        side.columnconfigure(0, weight=1)
        side.rowconfigure(0, weight=1)     # box list ≈ 1/4 of the height
        side.rowconfigure(1, weight=3)     # image list ≈ 3/4
        self._build_box_panel(side)
        self._build_image_panel(side)

    def _build_box_panel(self, parent):
        self._box_panel = self._bind_text(ttk.LabelFrame(parent), 'annot_box_list')
        self._box_panel.grid(row=0, column=0, sticky="nsew")
        self._tree = ttk.Treeview(self._box_panel, columns=("num", "cls", "geo"),
                                  show="headings", selectmode="browse")
        self._tree.heading("num", text="#")
        self._tree.heading("cls", text=lang.tr('class_col_name'))
        self._tree.heading("geo", text=lang.tr('annot_col_geo'))
        self._tree.column("num", width=36, anchor="center", stretch=False)
        self._tree.column("cls", width=90)
        self._tree.column("geo", width=120)
        self._tree.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
        self._tree.bind("<<TreeviewSelect>>", self._on_list_select)
        self._tree.bind("<Double-1>", self._on_tree_double_click)
        self._bind_text(ttk.Button(self._box_panel, command=self._delete_selected),
                        'annot_delete_box').pack(fill=tk.X, padx=4, pady=(0, 4))

    def _build_image_panel(self, parent):
        self._img_panel = self._bind_text(ttk.LabelFrame(parent), 'annot_img_list')
        self._img_panel.grid(row=1, column=0, sticky="nsew", pady=(6, 0))

        filt = ttk.Frame(self._img_panel)
        filt.pack(fill=tk.X, padx=4, pady=(4, 0))
        self._bind_text(ttk.Label(filt), 'annot_filter_status').pack(side=tk.LEFT)
        self._cmb_filter_state = ttk.Combobox(filt, state="readonly", width=9)
        self._cmb_filter_state['values'] = [lang.tr('annot_filter_all'),
                                            lang.tr('annot_filter_annotated'),
                                            lang.tr('annot_filter_unannotated')]
        self._cmb_filter_state.current(0)
        self._cmb_filter_state.pack(side=tk.LEFT, padx=(2, 8))
        self._cmb_filter_state.bind("<<ComboboxSelected>>", self._on_filter_state_changed)
        self._bind_text(ttk.Label(filt), 'annot_filter_label').pack(side=tk.LEFT)
        self._cmb_filter_label = ttk.Combobox(filt, state="readonly", width=12)
        self._cmb_filter_label.pack(side=tk.LEFT, padx=2)
        self._cmb_filter_label.bind("<<ComboboxSelected>>", self._on_filter_label_changed)

        self._img_tree = ttk.Treeview(self._img_panel, columns=("chk", "name"),
                                      show="headings", selectmode="browse")
        self._img_tree.heading("chk", text=lang.tr('annot_col_annotated'))
        self._img_tree.heading("name", text=lang.tr('crop_select_col'))
        self._img_tree.column("chk", width=44, anchor="center", stretch=False)
        self._img_tree.column("name", width=190)
        self._img_tree.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
        self._img_tree.bind("<<TreeviewSelect>>", self._on_img_select)

    def _build_status_bar(self):
        self._status_var = tk.StringVar(value=lang.tr('status_ready'))
        self._status_lbl = ttk.Label(self, textvariable=self._status_var,
                                     foreground=FG_ACCENT, anchor=tk.W)
        self._status_lbl.pack(fill=tk.X, padx=8, pady=(2, 4))

    def _bind_text(self, widget, key):
        """Register a widget's text so a live language switch can retranslate it."""
        self._i18n.append((widget, key))
        widget.configure(text=lang.tr(key))
        return widget

    def _on_window_configure(self, event):
        """Keep both shortcut lines inside the window when it gets narrow."""
        if event.widget is not self:
            return
        width = max(400, event.width - 40)
        for label in getattr(self, "_lbl_shortcuts", None), getattr(self, "_lbl_shortcuts_mouse", None):
            if label is not None:
                label.configure(wraplength=width)

    def _refresh_texts(self):
        """Re-apply every localized string after lang.set_language()."""
        self.title(f"{lang.tr('annot_tool')} — YoloToJson")
        for widget, key in self._i18n:
            try:
                widget.configure(text=lang.tr(key))
            except tk.TclError:
                pass                    # widget already destroyed
        self._tree.heading("cls", text=lang.tr('class_col_name'))
        self._tree.heading("geo", text=lang.tr('annot_col_geo'))
        self._img_tree.heading("chk", text=lang.tr('annot_col_annotated'))
        self._img_tree.heading("name", text=lang.tr('crop_select_col'))
        # Filters keep internal keys ('all'/'annotated'/class id); only the
        # visible labels change, so the active filter survives the switch.
        self._cmb_filter_state['values'] = [
            lang.tr('annot_filter_all'), lang.tr('annot_filter_annotated'),
            lang.tr('annot_filter_unannotated')]
        self._cmb_filter_state.current(
            self._filter_state_keys.index(self._filter_state_key))
        self._fill_label_filter()
        self._update_img_panel_title()
        self._update_status()

    def _bind_keys(self):
        """Bind every shortcut from one table, on the window AND the canvas.

        Focus sits on the canvas most of the time and a Toplevel binding does
        not fire for keys the canvas consumes, so both targets get the same
        sequence → action mapping. Adding a shortcut is one list entry.
        """
        bindings = [
            ("<Left>", self._nav_prev),
            ("<Right>", self._nav_next),
            ("<Escape>", self._deselect),
            ("<Delete>", self._delete_selected),
            ("<Control-z>", self._undo),
            ("<Control-y>", self._redo),
            ("<Control-s>", self._save),
            # A/D one-hand navigation; Shift+D deletes the current image
            ("a", self._nav_prev),
            ("A", self._nav_prev),
            ("d", self._nav_next),
            ("D", self._delete_image),
            # Ctrl+Shift+A/D jump to prev/next unannotated (full-list search)
            ("<Control-Shift-KeyPress-A>", partial(self._goto_unannotated, -1)),
            ("<Control-Shift-KeyPress-a>", partial(self._goto_unannotated, -1)),
            ("<Control-Shift-KeyPress-D>", partial(self._goto_unannotated, +1)),
            ("<Control-Shift-KeyPress-d>", partial(self._goto_unannotated, +1)),
        ]
        bindings += [(digit, partial(self._on_digit, int(digit)))
                     for digit in "0123456789"]
        self._shortcuts = dict(bindings)    # introspectable: tests / help

        for sequence, action in bindings:
            callback = lambda event, call=action: call()
            self.bind(sequence, callback)
            self._viewer.canvas.bind(sequence, callback)

    # ── Class management ──

    def _set_class_names(self, names):
        self._class_names = [n for n in names if n]
        if not self._class_names:
            self._class_names = [lang.tr('class_default_name', n=0)]
        values = [f"{i}  {n}" for i, n in enumerate(self._class_names)]
        self._cmb_class.configure(values=values)
        # default to the last class the user drew with (clamped to range)
        self._current_class = min(max(0, self._settings.annot_last_class),
                                  len(self._class_names) - 1)
        self._cmb_class.current(self._current_class)
        self._viewer.current_class_id = self._current_class
        # rebuild the label filter, preserving the selection when still valid
        self._fill_label_filter()
        self._refresh_box_list()     # class ids may resolve to different names
        self._refresh_img_list()

    def _fill_label_filter(self):
        """(Re)populate the label filter combo, keeping the selected class key."""
        values = [f"{i}  {n}" for i, n in enumerate(self._class_names)]
        self._filter_label_keys = ['all'] + [str(i) for i in range(len(self._class_names))]
        self._cmb_filter_label.configure(
            values=[lang.tr('annot_filter_all_labels')] + values)
        if self._filter_label_key not in self._filter_label_keys:
            self._filter_label_key = 'all'
        self._cmb_filter_label.current(
            self._filter_label_keys.index(self._filter_label_key))

    def _on_class_selected(self, event=None):
        idx = self._cmb_class.current()
        if idx >= 0:
            self._current_class = idx
            self._viewer.current_class_id = idx
            self._settings.annot_last_class = idx

    def _on_class_assigned(self, cid):
        """A box was (re)assigned class cid (right-click menu / digit key):
        make cid the current class so the NEXT drawn box uses it too."""
        if not (0 <= cid < len(self._class_names)):
            return
        self._current_class = cid
        self._cmb_class.current(cid)
        self._viewer.current_class_id = cid
        self._settings.annot_last_class = cid

    def _on_digit(self, n):
        if n < len(self._class_names):
            self._current_class = n
            self._cmb_class.current(n)
            self._viewer.current_class_id = n
            self._settings.annot_last_class = n
            self._viewer.set_class_of_selected(n)

    def _edit_classes(self):
        mapping = {str(i): n for i, n in enumerate(self._class_names)}
        names = ClassEditorDialog(self, mapping).show()
        if names is not None and names != self._class_names:
            self._set_class_names(names)
            self._classes_dirty = True
            self._refresh_box_list()

    # ── Folder open / navigation ──

    def _open_folder(self):
        # parent=self: without it the dialog attaches to the main window,
        # which then gets raised over this one when the dialog closes
        path = filedialog.askdirectory(title=lang.tr('select_folder_title'),
                                       parent=self)
        if not path:
            self._refocus()
            return
        classes_path = os.path.join(path, "classes.txt")
        if os.path.exists(classes_path):
            self._set_class_names(load_classes_txt(classes_path))
            self._classes_dirty = False
        else:
            mapping = self._settings.class_names
            self._set_class_names([mapping[str(i)] for i in sorted(
                (int(k) for k in mapping if str(k).isdigit()))] or [])
        self._annot_cache.clear()
        self._folder = path
        self._viewer.load_folder(path)      # re-lists the folder every time
        # Scan first, then build the rows: _passes_filter() then leaves the
        # list unfiltered until the scan finishes, so opening a big folder
        # never parses label files on the UI thread.
        self._start_annotation_scan()
        self._refresh_img_list()
        if not self._viewer.count:
            messagebox.showwarning(lang.tr('annot_tool'),
                                   lang.tr('log_no_txt', path=path), parent=self)
        self._btn_save.configure(state="normal")
        self._refocus()

    def _refocus(self):
        """Bring this tool window back to front after a native dialog."""
        focus_window(self)

    def _check_dirty_before_nav(self):
        """True = proceed; False = stay. Auto-saves or asks first."""
        if not self._dirty:
            return True
        if self._auto_save_var.get():
            self._save(silent=True)
            return True
        ans = messagebox.askyesnocancel(
            lang.tr('annot_tool'), lang.tr('annot_unsaved_prompt'), parent=self)
        if ans is None:
            return False
        if ans:
            self._save(silent=True)
        else:
            self._dirty = False
        return True

    def _nav_prev(self):
        self._nav_in_filter(-1)

    def _nav_next(self):
        self._nav_in_filter(+1)

    def _nav_in_filter(self, step):
        """Prev/next inside the filtered image set — stops at both ends.

        Wrapping made "next" jump from the last image back to the first, which
        reads as an endless loop; the edges now just report that they are the
        edges.
        """
        paths = self._filtered_paths()
        if not paths or not self._viewer.current_path:
            return
        cur = self._viewer.current_path
        if cur in paths:
            i = paths.index(cur)
            j = i + step
            if not (0 <= j < len(paths)):
                self._status_var.set(lang.tr('annot_edge_next' if step > 0 else 'annot_edge_prev'))
                return
            target = paths[j]
        else:
            # current image is filtered out: step to its neighbor in full order
            ci = self._viewer.index
            if step > 0:
                target = next((p for p in paths if self._viewer.index_of(p) > ci), None)
            else:
                before = [p for p in paths if self._viewer.index_of(p) < ci]
                target = before[-1] if before else None
            if target is None:
                self._status_var.set(lang.tr('annot_edge_next' if step > 0 else 'annot_edge_prev'))
                return
        if target != cur and self._check_dirty_before_nav():
            self._viewer.goto_index(self._viewer.index_of(target))

    def _goto_unannotated(self, step):
        """Ctrl+Shift+A/D: scan the FULL list (wrapping) for an unannotated image."""
        files = self._viewer.files
        n = len(files)
        if not n:
            return
        cur = self._viewer.index
        for k in range(1, n + 1):
            i = (cur + step * k) % n
            if not self._annot_for(files[i]):
                if self._check_dirty_before_nav():
                    self._viewer.goto_index(i)
                    self._status_var.set(lang.tr('annot_jump_unannotated',
                                                 name=os.path.basename(files[i])))
                return
        self._status_var.set(lang.tr('annot_no_unannotated'))

    # ── Annotation-state cache / filters / image list ──

    def _annot_for(self, path):
        boxes = self._annot_cache.get(path)
        if boxes is None:
            if self._scanning:
                return []          # unknown yet: the worker will fill it in
            boxes = parse_yolo_txt(label_path_for(path))
            self._annot_cache[path] = boxes
        return boxes

    def _passes_filter(self, path):
        if self._scanning:
            # Annotation state is still being collected: showing every row
            # beats showing a half-filtered list that keeps reshuffling.
            return True
        boxes = self._annot_for(path)
        if self._filter_state_key == 'annotated' and not boxes:
            return False
        if self._filter_state_key == 'unannotated' and boxes:
            return False
        if self._filter_label_key != 'all' and \
                not any(b.label == self._filter_label_key for b in boxes):
            return False
        return True

    def _filtered_paths(self):
        return [p for p in self._viewer.files if self._passes_filter(p)]

    def _on_filter_state_changed(self, event=None):
        idx = self._cmb_filter_state.current()
        if 0 <= idx < len(self._filter_state_keys):
            self._filter_state_key = self._filter_state_keys[idx]
            self._refresh_img_list()

    def _on_filter_label_changed(self, event=None):
        idx = self._cmb_filter_label.current()
        if 0 <= idx < len(self._filter_label_keys):
            self._filter_label_key = self._filter_label_keys[idx]
            self._refresh_img_list()

    def _refresh_img_list(self):
        """Rebuild the image rows: filter change, scan finished, deletion.

        Navigation must NOT call this — see _sync_img_list_selection().
        """
        if getattr(self, "_img_tree", None) is None:
            return
        self._syncing_list = True
        try:
            self._img_tree.delete(*self._img_tree.get_children())
            for p in self._viewer.files:
                if not self._passes_filter(p):
                    continue
                self._img_tree.insert(
                    "", tk.END, iid=p,
                    values=("✓" if self._annot_for(p) else "", os.path.basename(p)))
            self._highlight_current_in_list()
        finally:
            self._syncing_list = False
        self._update_img_panel_title()

    def _sync_img_list_selection(self):
        """Cheap navigation update: move the highlight, no row rebuild."""
        if getattr(self, "_img_tree", None) is None:
            return
        self._syncing_list = True
        try:
            self._highlight_current_in_list()
        finally:
            self._syncing_list = False
        self._update_img_panel_title()

    def _update_img_row(self, path):
        """Refresh one row's ✓ mark instead of rebuilding the whole list."""
        if getattr(self, "_img_tree", None) is None:
            return
        if self._img_tree.exists(path):
            self._img_tree.set(path, "chk", "✓" if self._annot_for(path) else "")
        elif self._passes_filter(path):
            self._refresh_img_list()        # the row has to appear now
            return
        self._update_img_panel_title()

    def _update_img_panel_title(self):
        shown = len(self._img_tree.get_children())
        text = f"{lang.tr('annot_img_list')} ({shown}/{self._viewer.count})"
        if self._scanning:
            text += " · " + lang.tr('annot_scanning',
                                    done=self._scan_done,
                                    total=self._scan_total)
        self._img_panel.configure(text=text)

    def _highlight_current_in_list(self):
        cur = self._viewer.current_path
        if cur and self._img_tree.exists(cur):
            self._img_tree.selection_set(cur)
            self._img_tree.see(cur)
        else:
            self._img_tree.selection_remove(self._img_tree.selection())

    # ── Background annotation scan ──

    def _start_annotation_scan(self):
        """Parse every label file off the UI thread and mark the rows.

        Parsing all .txt files synchronously is what makes a large folder feel
        frozen: the list now appears at once and the ✓ marks fill in.
        """
        self._scan_token += 1
        token = self._scan_token
        self._scan_queue = queue.Queue()
        pending = [p for p in self._viewer.files if p not in self._annot_cache]
        if not pending:
            self._scanning = False
            self._update_img_panel_title()
            return
        self._scanning = True
        self._scan_total = len(pending)
        self._scan_done = 0
        self._update_img_panel_title()

        def work():
            found = {}
            for i, path in enumerate(pending):
                if token != self._scan_token:
                    return
                try:
                    found[path] = parse_yolo_txt(label_path_for(path))
                except Exception:
                    found[path] = []
                if (i + 1) % SCAN_CHUNK == 0:
                    self._scan_queue.put((token, found))
                    found = {}
            self._scan_queue.put((token, found))
            self._scan_queue.put((token, None))      # done marker

        threading.Thread(target=work, daemon=True).start()
        self.after(60, self._poll_scan)

    def _poll_scan(self):
        merged = finished = False
        while True:
            try:
                token, chunk = self._scan_queue.get_nowait()
            except queue.Empty:
                break
            if token != self._scan_token:
                continue
            if chunk is None:
                finished = True
                continue
            if chunk:
                self._annot_cache.update(chunk)
                self._scan_done += len(chunk)
                merged = True
        if merged:
            self._apply_scan_progress()
        if finished:
            self._scanning = False
            self._refresh_img_list()
            return
        if self._scanning:
            self.after(120, self._poll_scan)

    def _apply_scan_progress(self):
        """Fill in ✓ marks in place — never rebuild while a scan is running."""
        for path in self._img_tree.get_children():
            self._img_tree.set(path, "chk", "✓" if self._annot_for(path) else "")
        self._update_img_panel_title()

    def _on_img_select(self, event=None):
        if self._syncing_list:          # our own selection_set(), not a click
            return
        sel = self._img_tree.selection()
        if not sel:
            return
        path = sel[0]
        if path == self._viewer.current_path:
            return
        if self._check_dirty_before_nav():
            self._viewer.goto_index(self._viewer.index_of(path))

    # ── Image deletion (Shift+D) ──

    def _delete_dir_for(self, path):
        return os.path.join(os.path.dirname(os.path.dirname(path)), "_delete")

    def _delete_image(self):
        path = self._viewer.current_path
        if not path:
            return
        if self._settings.delete_remember:
            if not self._settings.delete_default_yes:
                self._status_var.set(lang.tr('annot_delete_skip'))
                return
        else:
            txt = label_path_for(path)
            dlg = DeleteConfirmDialog(
                self,
                lang.tr('annot_delete_msg',
                        img=os.path.basename(path),
                        txt=os.path.basename(txt) if os.path.exists(txt) else "—",
                        dest=self._delete_dir_for(path)),
                lang.tr('annot_delete_title'))
            result = dlg.show()
            if result is None:
                return
            yes, remember = result
            if remember:
                self._settings.delete_remember = True
                self._settings.delete_default_yes = yes
            if not yes:
                return
        self._do_delete(path)

    def _do_delete(self, path):
        dest_dir = self._delete_dir_for(path)
        # Release the decoded image first: a still-open handle is the classic
        # reason a file cannot be moved on Windows, and it also keeps the
        # canvas showing a file that no longer exists.
        self._viewer.release_image()
        try:
            os.makedirs(dest_dir, exist_ok=True)
            for src in (path, label_path_for(path)):
                if not os.path.exists(src):
                    continue
                dst = os.path.join(dest_dir, os.path.basename(src))
                if os.path.exists(dst):
                    os.remove(dst)
                shutil.move(src, dst)
        except OSError as exc:
            messagebox.showerror(
                lang.tr('annot_delete_title'),
                lang.tr('annot_delete_failed', name=os.path.basename(path),
                        err=str(exc)),
                parent=self)
            self._viewer.goto_index(self._viewer.index)   # restore the view
            return

        self._annot_cache.pop(path, None)
        self._dirty = False              # the label file just went with it
        idx_removed = self._viewer.index
        new_index = self._viewer.remove_path(path)
        self._status_var.set(lang.tr('annot_deleted',
                                     img=os.path.basename(path), dest=dest_dir))
        if new_index is None:
            self._refresh_img_list()
            self._update_status()
            return
        # The next file in folder order may be hidden by the active filter:
        # move to the nearest visible one so the window really shows a new
        # image instead of staying on the deleted one.
        if not self._passes_filter(self._viewer.current_path):
            self._jump_to_visible_after(idx_removed)
        self._refresh_img_list()

    def _jump_to_visible_after(self, idx_removed):
        """Show the nearest image that passes the filter (forward, else back)."""
        files = self._viewer.files
        for j in range(max(0, idx_removed), len(files)):
            if self._passes_filter(files[j]):
                self._viewer.goto_index(j)
                return
        for j in range(min(idx_removed, len(files)) - 1, -1, -1):
            if self._passes_filter(files[j]):
                self._viewer.goto_index(j)
                return
        # Nothing matches the filter any more: blank the canvas, keep the list.
        self._viewer._clear_image()
        self._update_status()

    def _on_goto(self, event=None):
        try:
            i = int(self._spin_goto.get())
        except ValueError:
            return
        if self._check_dirty_before_nav():
            self._viewer.goto_index(i - 1)

    def _on_image_changed(self, index, path):
        if path is None:                 # last image was deleted → empty list
            self._lbl_counter.configure(text="0/0")
            self._spin_goto.configure(to=1)
            self._spin_goto.set("1")
            self._viewer.set_boxes([])
            self._dirty = False
            self._refresh_box_list()
            self._refresh_img_list()
            self._update_status()
            return
        total = self._viewer.count
        self._lbl_counter.configure(text=f"{index + 1}/{total}")
        self._spin_goto.configure(to=max(1, total))
        self._spin_goto.set(str(index + 1))
        boxes = parse_yolo_txt(label_path_for(path))
        if not boxes:
            self._ensure_empty_label(path)
        self._annot_cache[path] = boxes  # keep the shared state cache fresh
        self._viewer.set_boxes(boxes)
        self._dirty = False
        self._refresh_box_list()
        self._sync_img_list_selection()  # navigation must not rebuild the list
        self._update_status()

    def _ensure_empty_label(self, path):
        """Create an empty .txt for a browsed image that has no label file.

        Browsing counts as reviewing the image, so an image without
        annotations gets its (empty) label file right away instead of
        requiring a manual save. Only a *missing* file is created: an
        existing label file — annotated or empty — is never touched, and a
        read-only folder simply leaves it missing.
        """
        label_path = label_path_for(path)
        if os.path.exists(label_path):
            return False
        return write_yolo_txt(label_path, [])

    # ── Box edits / list sync ──

    def _on_boxes_changed(self):
        self._dirty = True
        self._refresh_box_list()
        self._update_status()
        self._update_undo_buttons()

    def _on_selection_changed(self, idx):
        if idx is None:
            self._tree.selection_remove(self._tree.selection())
        else:
            iid = str(idx)
            if self._tree.exists(iid):
                self._tree.selection_set(iid)
                self._tree.see(iid)
        self._update_status()

    def _on_list_select(self, event=None):
        sel = self._tree.selection()
        if sel and sel[0].isdigit():
            idx = int(sel[0])
            if 0 <= idx < len(self._viewer.boxes):
                self._viewer.selected = idx
                self._viewer._render_overlay_only()

    # ── Inline class editing in the box list ──

    CLASS_COLUMN_NUMBER = "#2"       # columns are ("num", "cls", "geo")

    def _on_tree_double_click(self, event):
        """Double-clicking a class cell turns it into an editable combo box."""
        if self._tree.identify_region(event.x, event.y) != "cell":
            return
        if self._tree.identify_column(event.x) != self.CLASS_COLUMN_NUMBER:
            return
        iid = self._tree.identify_row(event.y)
        if not iid.isdigit():
            return
        self._open_class_editor(int(iid))

    def _open_class_editor(self, index):
        """Place an editable combo over the class cell of row `index`."""
        if not (0 <= index < len(self._viewer.boxes)):
            return
        bbox = self._tree.bbox(str(index), "cls")
        if not bbox:
            return
        self._close_class_editor()
        x, y, width, height = bbox

        editor = ttk.Combobox(self._tree, values=list(self._class_names),
                              state="normal")   # editable: type a new label
        # widen for typing, but never spill outside the list panel
        room = max(width, self._tree.winfo_width() - x - 6)
        editor.place(x=x, y=y, width=min(max(width, 180), room), height=height)
        editor.set(self._class_name_of(self._viewer.boxes[index]))
        editor.bind("<Return>", lambda event: self._finish_class_edit())
        editor.bind("<KP_Enter>", lambda event: self._finish_class_edit())
        editor.bind("<<ComboboxSelected>>", lambda event: self._finish_class_edit())
        editor.bind("<Escape>", lambda event: self._close_class_editor())
        editor.bind("<FocusOut>", lambda event: self._on_class_editor_focus_out())

        self._class_editor = editor
        self._class_edit_index = index
        self._class_edit_done = False

        # Focus only after the Treeview's own double-click binding has run: it
        # takes the keyboard focus for itself and would otherwise steal ours
        # a moment later, leaving the editor looking dead on the first click.
        editor.after_idle(self._focus_class_editor)

    def _focus_class_editor(self):
        editor = self._class_editor
        if editor is None:
            return
        try:
            editor.focus_set()
            editor.select_range(0, tk.END)
            editor.icursor(tk.END)
        except tk.TclError:
            pass

    def _on_class_editor_focus_out(self):
        """Focus briefly leaves the combo when its dropdown opens.

        The popdown is a separate toplevel, so opening the list fires
        <FocusOut> on the combobox. Treating that as "the user moved on"
        destroyed the editor before a label could be picked — which is why the
        first double-click seemed to do nothing. Check again a moment later
        instead, and only commit when the list is closed and focus is really
        gone.
        """
        if self._class_editor is None:
            return
        if self._class_editor_job is not None:
            self.after_cancel(self._class_editor_job)
        self._class_editor_job = self.after(80, self._finish_if_abandoned)

    def _finish_if_abandoned(self):
        self._class_editor_job = None
        editor = self._class_editor
        if editor is None:
            return
        if self._class_dropdown_open(editor):
            return                      # the user is picking from the list
        try:
            focused = self.focus_get()
        except (KeyError, tk.TclError):
            focused = None
        if focused is editor:
            return                      # focus came back to the entry
        if focused is None:
            # The dropdown had the focus and has just closed: hand it back so
            # the user can keep typing instead of losing the caret.
            self._focus_class_editor()
            return
        self._finish_class_edit()

    @staticmethod
    def _class_dropdown_open(editor):
        """True while the combobox popdown list is mapped."""
        try:
            popdown = editor.tk.call("ttk::combobox::PopdownWindow", editor)
            return bool(int(editor.tk.call("winfo", "ismapped", popdown)))
        except (tk.TclError, ValueError):
            return False

    def _finish_class_edit(self):
        """Apply the typed/picked label: existing class or a brand-new one."""
        if self._class_editor is None or getattr(self, "_class_edit_done", True):
            return
        self._class_edit_done = True
        name = self._class_editor.get().strip()
        index = self._class_edit_index
        self._close_class_editor()
        if not name:
            return

        cid = self._class_id_for_name(name)
        added = cid is None
        if added:
            cid = self._append_class(name)
        if self._viewer.set_class_of_box(index, cid):
            self._on_class_assigned(cid)     # next drawn box uses it too
        self._refresh_box_list()
        if added:
            # after the refresh: _update_status would overwrite it otherwise
            self._status_var.set(lang.tr('annot_class_added', name=name))

    def _close_class_editor(self):
        if self._class_editor_job is not None:
            try:
                self.after_cancel(self._class_editor_job)
            except tk.TclError:
                pass
            self._class_editor_job = None
        editor = self._class_editor
        self._class_editor = None
        if editor is not None:
            try:
                editor.destroy()
            except tk.TclError:
                pass

    def _class_id_for_name(self, name):
        """Id of an existing class by name (exact first, then ignoring case)."""
        for cid, existing in enumerate(self._class_names):
            if existing == name:
                return cid
        lowered = name.lower()
        for cid, existing in enumerate(self._class_names):
            if existing.lower() == lowered:
                return cid
        return None

    def _class_name_of(self, box):
        try:
            cid = int(box.label)
        except (TypeError, ValueError):
            return str(box.label)
        if 0 <= cid < len(self._class_names):
            return self._class_names[cid]
        return str(cid)

    def _append_class(self, name):
        """Add a class at the end of the list; returns its id."""
        self._class_names.append(name)
        self._classes_dirty = True       # written to classes.txt on next save
        self._refresh_class_widgets()
        return len(self._class_names) - 1

    def _refresh_class_widgets(self):
        """Update the current-class combo and the label filter after a change."""
        values = [f"{i}  {n}" for i, n in enumerate(self._class_names)]
        self._cmb_class.configure(values=values)
        self._cmb_class.current(min(self._current_class, len(self._class_names) - 1))
        self._fill_label_filter()

    def _refresh_box_list(self):
        self._close_class_editor()
        self._tree.delete(*self._tree.get_children())
        for i, b in enumerate(self._viewer.boxes):
            try:
                cid = int(b.label)
                name = self._class_names[cid] if cid < len(self._class_names) else str(cid)
            except (TypeError, ValueError):
                name = str(b.label)
            self._tree.insert("", tk.END, iid=str(i),
                              values=(i + 1, name,
                                      f"{b.x:.3f},{b.y:.3f} {b.w:.3f}×{b.h:.3f}"))

    def _delete_selected(self):
        self._viewer.delete_selected()

    def _deselect(self, event=None):
        self._viewer.selected = None
        self._viewer._render_overlay_only()
        self._viewer._notify_selection()

    def _undo(self):
        self._viewer.undo()

    def _redo(self):
        self._viewer.redo()

    def _update_undo_buttons(self):
        self._btn_undo.configure(state="normal" if self._viewer.can_undo else "disabled")
        self._btn_redo.configure(state="normal" if self._viewer.can_redo else "disabled")

    def _copy_prev(self):
        idx = self._viewer.index
        if idx <= 0 or not self._viewer.count:
            return
        prev_boxes = parse_yolo_txt(
            label_path_for(self._viewer.files[idx - 1]))
        self._viewer.set_boxes(prev_boxes)
        self._dirty = True
        self._refresh_box_list()
        self._update_status()

    def _show_stats(self):
        """Count every label of the open folder and show the overview table.

        The numbers come from the scan cache, so they must not be computed
        while the background scan is still running: wait for it instead of
        showing half a folder. Unsaved edits of the current image count too.
        """
        if not self._viewer.count:
            self._status_var.set(lang.tr('annot_stats_empty'))
            return
        if self._scanning:
            if not self._stats_pending:
                self._stats_pending = True
                self._stats_job = self.after(120, self._open_stats_when_scanned)
            else:
                self._status_var.set(lang.tr('annot_scanning',
                                             done=self._scan_done,
                                             total=self._scan_total))
            return
        self._stats_pending = False
        current = self._viewer.current_path
        boxes = []
        for path in self._viewer.files:
            if self._dirty and path == current:
                boxes.extend(self._viewer.get_boxes())
            else:
                boxes.extend(self._annot_cache.get(path, ()))
        rows, total = summarize_boxes(self._class_names, boxes)
        AnnotationStatsDialog(self, rows, total).show()
        self._update_status()

    def _open_stats_when_scanned(self):
        if not self.winfo_exists():
            return
        self._stats_job = None
        if self._scanning:
            self._stats_job = self.after(120, self._open_stats_when_scanned)
            return
        self._stats_pending = False
        self._show_stats()

    # ── Save / status ──

    def _save(self, silent=False):
        path = self._viewer.current_path
        if not path:
            return
        if not os.path.exists(path):
            # The image was deleted (or moved) behind our back: never recreate
            # its label file, which would resurrect a deleted sample.
            self._dirty = False
            return
        if not write_yolo_txt(label_path_for(path), self._viewer.boxes):
            if not silent:
                messagebox.showerror(lang.tr('annot_tool'),
                                     lang.tr('crop_failed', base=os.path.basename(path)),
                                     parent=self)
            return
        self._annot_cache[path] = self._viewer.get_boxes()  # ✓ mark up to date
        self._update_img_row(path)
        if self._classes_dirty:
            folder = os.path.dirname(path)
            save_classes_txt(os.path.join(folder, "classes.txt"), self._class_names)
            self._classes_dirty = False
        self._dirty = False
        self._update_status()
        if not silent:
            self._status_var.set(lang.tr('crop_status_save',
                                 path=label_path_for(path)))

    def _update_status(self):
        path = self._viewer.current_path
        if not path:
            self._status_var.set(lang.tr('status_ready'))
            return
        iw, ih = self._viewer.image_size()
        n = len(self._viewer.boxes)
        zoom = self._viewer.zoom_level
        state = lang.tr('annot_unsaved') if self._dirty else lang.tr('annot_saved')
        color = FG_WARN if self._dirty else FG_SUCCESS
        self._status_var.set(
            lang.tr('annot_status', w=iw, h=ih, zoom=f"{zoom * 100:.0f}",
                    n=n, state=state))
        self._status_lbl.configure(foreground=color)

    # ── Persistence / close ──

    def _persist_auto_save(self):
        self._settings.annot_auto_save = self._auto_save_var.get()

    def _on_close(self):
        if self._dirty and not self._auto_save_var.get():
            ans = messagebox.askyesnocancel(
                lang.tr('annot_tool'), lang.tr('annot_unsaved_prompt'), parent=self)
            if ans is None:
                return
            if ans:
                self._save(silent=True)
        elif self._dirty:
            self._save(silent=True)
        self._settings.annot_window_geometry = self.winfo_geometry()
        self._persist_auto_save()
        self.destroy()
