"""FreePicker dedicated clean Editor Type, native Blender Left Toolbox (T), N-Panel sidebar (N), top-center Zoom/Reset, and unlimited lightweight canvas."""
import sys
import ctypes
import json
import bpy
import blf
import gpu
import math
import time
from gpu_extras.batch import batch_for_shader
from .core import *
from .operators import *
from .alignment import snap_translation
from .rotation import (rotate_point, inside_rotated_rect, rotation_from_drag,
                       normalize_degrees, group_rotation_pivot, mouse_arc_delta,
                       rotation_handle_points)
from .resize import CORNERS, resize_rotated_box

ACCENT = (90, 170, 255)
DANGER = (230, 90, 90)
OK_GREEN = (110, 200, 120)
EDIT_YELLOW = (235, 195, 60)

EDITOR_TREE_ID = "FREEPICKER_NT_Editor"
EDITOR_WIN_TITLE = "FreePicker"

_active_windows = set()
_picker_win_ptrs = set()
_picker_hwnd = None
_last_window_rect = None
_orig_node_header_draw = None
_orig_node_tools_draw = None
_editor_draw_handle = None
_header_draw_handle = None
_initialized_areas = set()
_tab_initialized_areas = set()


# ---------------------------------------------------------------------------
# Windows OS window helpers
# ---------------------------------------------------------------------------

class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def configure_new_os_window(target_w, target_h, target_x=None, target_y=None, title=EDITOR_WIN_TITLE):
    global _picker_hwnd
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetActiveWindow()
        if not hwnd:
            return
        _picker_hwnd = hwnd

        user32.SetWindowTextW(hwnd, title)

        rect = _RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        curr_w = rect.right - rect.left
        curr_h = rect.bottom - rect.top

        new_x = target_x if target_x is not None else rect.left + (curr_w - target_w) // 2
        new_y = target_y if target_y is not None else rect.top + (curr_h - target_h) // 2

        user32.SetWindowPos(hwnd, 0, int(new_x), int(new_y), int(target_w), int(target_h), 0x0004 | 0x0040)
        panel = _active_panel.get("instance")
        if panel is not None:
            try:
                panel._needs_initial_view = True
            except ReferenceError:
                pass
        _tag_all_areas(bpy.context)
    except Exception:
        pass


def _auto_reset_picker_view():
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return None
    panel = _active_panel.get("instance")
    if panel is None:
        return None
    for win in wm.windows:
        if win.as_pointer() in _picker_win_ptrs and _has_freepicker_editor(win):
            area, region = _find_freepicker_region(win)
            if area is not None and region is not None and region.width > 10 and region.height > 10:
                try:
                    with bpy.context.temp_override(
                        window=win,
                        screen=win.screen,
                        area=area,
                        region=region,
                    ):
                        panel._sync_region_bounds(bpy.context, region, area=area)
                        panel.rebuild_rows(bpy.context)
                        bpy.ops.freepicker.reset_view('EXEC_DEFAULT')
                except Exception:
                    pass
            break
    return None


def restore_picker_window():
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        hwnd = _picker_hwnd if (_picker_hwnd and user32.IsWindow(_picker_hwnd)) else 0
        if not hwnd:
            hwnd = user32.FindWindowW(None, EDITOR_WIN_TITLE)
        if not hwnd:
            return
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        else:
            user32.ShowWindow(hwnd, 5)  # SW_SHOW
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def record_active_picker_window_rect():
    global _last_window_rect
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetActiveWindow()
        if not hwnd:
            return

        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if buf.value != EDITOR_WIN_TITLE:
            return

        rect = _RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w >= 200 and h >= 200 and rect.left > -10000:
                _last_window_rect = {
                    "x": rect.left,
                    "y": rect.top,
                    "w": w,
                    "h": h,
                }
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Custom NodeTree Editor Type & Clean Region Patching
# ---------------------------------------------------------------------------

def _push_undo_step(message="FreePicker Edit"):
    try:
        bpy.ops.ed.undo_push(message=message)
    except Exception:
        pass


def _is_cursor_tool_active(context):
    ws = getattr(context, "workspace", None)
    if ws is None:
        return False
    tools = getattr(ws, "tools", None)
    if tools is None:
        return False
    fn = getattr(tools, "from_space_node", None)
    if fn is not None:
        try:
            t = fn(create=False)
            if t is not None:
                return t.idname == "freepicker.cursor_tool"
        except Exception:
            pass
    for t in tools:
        if getattr(t, "space_type", None) == 'NODE_EDITOR':
            if getattr(t, "idname", None) == "freepicker.cursor_tool":
                return True
    return False


class FREEPICKER_NT_Editor(bpy.types.NodeTree):
    bl_idname = EDITOR_TREE_ID
    bl_label = "FreePicker"
    bl_icon = 'RESTRICT_SELECT_OFF'


def patched_node_header_draw(self, context):
    space = context.space_data
    if space and space.type == "NODE_EDITOR" and space.tree_type == EDITOR_TREE_ID:
        layout = self.layout
        layout.template_header()
        scene = getattr(context, "scene", None)
        if scene is not None and hasattr(scene, "freepicker_pivot"):
            layout.separator(factor=0.5)
            layout.prop(scene, "freepicker_pivot", text="", icon_only=True)
        panel = _active_panel.get("instance")
        is_edit = bool(getattr(panel, "edit_mode", True)) if panel is not None else True
        zoom_pct = f"{int(round(float(getattr(panel, 'canvas_zoom', 1.0)) * 100))}%" if panel is not None else "100%"

        layout.separator_spacer()
        if not is_edit:
            sub = layout.row(align=True)
            sub.enabled = False
            sub.label(text="Click Mode")
            layout.separator_spacer()
        row = layout.row(align=True)
        row.label(text=zoom_pct)
        row.operator("freepicker.reset_view", text="Reset", icon='HOME')
        return
    if _orig_node_header_draw:
        _orig_node_header_draw(self, context)


def patched_node_tools_draw(self, context):
    space = getattr(context, "space_data", None)
    if space and space.type == "NODE_EDITOR" and getattr(space, "tree_type", None) == EDITOR_TREE_ID:
        layout = self.layout
        panel = _active_panel.get("instance")
        active_tool = getattr(panel, "active_tool", "BOX") if panel is not None else "BOX"
        region = getattr(context, "region", None)
        show_text = (region is not None and region.width > dpi(90, context))

        col = layout.column(align=False)
        col.scale_y = 1.5
        op_box = col.operator(
            "freepicker.set_tool",
            text="Select Box" if show_text else "",
            icon='SELECT_SET',
            depress=(active_tool == 'BOX'),
        )
        op_box.tool = 'BOX'
        op_cur = col.operator(
            "freepicker.set_tool",
            text="2D Cursor" if show_text else "",
            icon='CURSOR',
            depress=(active_tool == 'CURSOR'),
        )
        op_cur.tool = 'CURSOR'
        return
    if _orig_node_tools_draw:
        _orig_node_tools_draw(self, context)


def enforce_clean_regions(area):
    space = area.spaces.active
    if not space or space.type != "NODE_EDITOR" or space.tree_type != EDITOR_TREE_ID:
        return
    area_ptr = area.as_pointer()
    if area_ptr not in _initialized_areas:
        _initialized_areas.add(area_ptr)
        if not space.show_region_toolbar:
            space.show_region_toolbar = True
        if not space.show_region_ui:
            space.show_region_ui = True
    if area_ptr not in _tab_initialized_areas:
        for region in area.regions:
            if region.type == 'UI' and region.width > 1:
                try:
                    if region.active_panel_category != "FreePicker":
                        region.active_panel_category = "FreePicker"
                    if region.active_panel_category == "FreePicker":
                        _tab_initialized_areas.add(area_ptr)
                        area.tag_redraw()
                except Exception:
                    pass
                break
    if hasattr(space, "overlay") and space.overlay.show_overlays:
        space.overlay.show_overlays = False


def _has_freepicker_editor(win):
    if win is None or win.screen is None:
        return False
    for area in win.screen.areas:
        if area.type == "NODE_EDITOR" and getattr(area.spaces.active, "tree_type", None) == EDITOR_TREE_ID:
            return True
    return False


def _find_freepicker_region(win, lx=None, ly=None):
    if win is None or win.screen is None:
        return None, None
    fallback = (None, None)
    for area in win.screen.areas:
        if area.type != "NODE_EDITOR":
            continue
        if getattr(area.spaces.active, "tree_type", None) != EDITOR_TREE_ID:
            continue
        enforce_clean_regions(area)
        for region in area.regions:
            if region.type != "WINDOW":
                continue
            if fallback[0] is None:
                fallback = (area, region)
            if lx is not None and ly is not None:
                if (region.x <= lx <= region.x + region.width and
                        region.y <= ly <= region.y + region.height):
                    return area, region
    return fallback


def _point_in_ui_or_header_region(win, mx, my):
    """Return True if the mouse is over actual N-Panel (UI), Toolbox (TOOLS), or Header widgets,
    ignoring transparent empty space below the panels so canvas buttons remain clickable."""
    if win is None or win.screen is None:
        return False
    panel = _active_panel.get("instance")
    for area in win.screen.areas:
        if area.type != "NODE_EDITOR":
            continue
        if getattr(area.spaces.active, "tree_type", None) != EDITOR_TREE_ID:
            continue
        for region in area.regions:
            if region.width <= 1 or region.height <= 1:
                continue
            if not (region.x <= mx <= region.x + region.width and
                    region.y <= my <= region.y + region.height):
                continue
            if region.type == 'HEADER':
                return True
            if region.type == 'TOOLS':
                tools_h = dpi(105)
                if my < region.y + region.height - tools_h:
                    return False
                return True
            if region.type == 'UI':
                # Keep the vertical category tab strip on the right clickable
                tab_w = dpi(26)
                if mx >= region.x + region.width - tab_w:
                    return True
                if getattr(region, "active_panel_category", "FreePicker") == "FreePicker" and panel is not None:
                    try:
                        if not getattr(panel, "edit_mode", True):
                            # Normal Mode: header(26) + mode switch(28) + info(22) + Layout File(54) + pad(16)
                            panel_h = dpi(146)
                        else:
                            # Edit Mode: compute height of visible N-Panel sections including Blender box margins
                            panel_h = dpi(390)
                            selected = set(getattr(panel, "edit_selected", ()))
                            active_idx = getattr(panel, "edit_active_index", None)
                            idx = active_idx if (active_idx in selected) else (min(selected) if selected else None)
                            entry = get_layout_entry(bpy.context, idx) if idx is not None else None
                            if entry is None:
                                panel_h += dpi(235)
                            else:
                                panel_h += dpi(120)
                                if len(selected) > 1:
                                    panel_h += dpi(24)
                                if getattr(entry, "control_type", 'SELECTION') == 'SELECTION':
                                    panel_h += dpi(125)
                            bg_owner = get_bg_owner(bpy.context)
                            has_bg = (bg_owner is not None and
                                      getattr(bg_owner, "freepicker_bg_image", None) is not None)
                            panel_h += dpi(165) if has_bg else dpi(70)
                        if my < region.y + region.height - panel_h:
                            return False
                    except ReferenceError:
                        pass
                return True
    return False


def _get_visible_viewport_x_span(area, window_region):
    """Compute the unobstructed horizontal span [left_x, right_x] inside window_region
    after subtracting overlapping Left Toolbox (TOOLS) and Right N-Panel (UI) regions."""
    left_inset = 0.0
    right_inset = 0.0
    if area is not None and window_region is not None:
        wx0 = float(window_region.x)
        wx1 = wx0 + float(window_region.width)
        for r in area.regions:
            if r.width <= 1 or r.height <= 1:
                continue
            if r.type == 'TOOLS':
                overlap = (float(r.x) + float(r.width)) - wx0
                if overlap > 0:
                    left_inset = max(left_inset, overlap)
            elif r.type == 'UI':
                overlap = wx1 - float(r.x)
                if overlap > 0:
                    right_inset = max(right_inset, overlap)
    vis_left = left_inset
    vis_right = max(vis_left + 80.0, float(window_region.width) - right_inset)
    return vis_left, vis_right


def _tag_all_areas(context):
    wm = getattr(context, "window_manager", None) or getattr(bpy.context, "window_manager", None)
    if wm is not None:
        for win in wm.windows:
            if win.screen is not None:
                for a in win.screen.areas:
                    a.tag_redraw()


def reset_floating_panel_state():
    global _picker_hwnd
    _active_windows.clear()
    _picker_win_ptrs.clear()
    _picker_hwnd = None
    _initialized_areas.clear()
    _tab_initialized_areas.clear()
    _active_panel["instance"] = None
    FREEPICKER_OT_floating_panel._is_open = False


def _draw_hazard_stripes(x, y, w, h, stripe_w, col_black, col_yellow):
    if w <= 1 or h <= 1:
        return
    draw_rounded_rect(x, y, w, h, 0, col_black)
    verts = []
    step = stripe_w * 2.0
    cur = x - h - step
    end = x + w + h + step
    while cur < end:
        x0, x1 = cur, cur + stripe_w
        dx = h * 0.85
        verts.extend([
            (x0, y), (x1, y), (x1 + dx, y + h),
            (x0, y), (x1 + dx, y + h), (x0 + dx, y + h),
        ])
        cur += step
    if verts:
        gpu.state.scissor_test_set(True)
        gpu.state.scissor_set(int(x), int(y), max(1, int(w)), max(1, int(h)))
        try:
            gpu.state.blend_set("ALPHA")
            UNIFORM_SHADER.bind()
            UNIFORM_SHADER.uniform_float("color", col_yellow)
            batch_for_shader(UNIFORM_SHADER, "TRIS", {"pos": verts}).draw(UNIFORM_SHADER)
        finally:
            gpu.state.scissor_test_set(False)


def _draw_header_callback():
    context = bpy.context
    space = getattr(context, "space_data", None)
    region = getattr(context, "region", None)
    if not space or space.type != "NODE_EDITOR" or space.tree_type != EDITOR_TREE_ID:
        return
    if not region or region.type != "HEADER" or region.width < dpi(180, context):
        return
    panel = _active_panel.get("instance")
    if panel is None or not getattr(panel, "edit_mode", True):
        return

    rw = float(region.width)
    rh = float(region.height)
    col_black = (0.07, 0.07, 0.08, 0.96)
    col_yellow = (0.95, 0.78, 0.12, 0.95)

    # Bottom black & yellow hazard stripe bar across header
    bar_h = max(2.0, dpi(3, context))
    _draw_hazard_stripes(0.0, 0.0, rw, bar_h, dpi(6, context), col_black, col_yellow)

    # Centered EDIT MODE badge with hazard stripe side accents
    fs = max(9, dpi(10, context))
    blf.size(0, fs)
    label = "EDIT MODE"
    tw, _ = blf.dimensions(0, label)
    accent_w = dpi(10, context)
    pad_x = dpi(8, context)
    badge_w = tw + 2.0 * (accent_w + pad_x)
    badge_h = min(rh - dpi(6, context), dpi(18, context))
    if rw < badge_w + dpi(160, context) or badge_h < dpi(12, context):
        return
    bx = (rw - badge_w) * 0.5
    by = (rh - badge_h) * 0.5
    draw_rounded_rect(bx, by, badge_w, badge_h, dpi(3, context), col_black)
    _draw_hazard_stripes(bx + 1.0, by + 1.0, accent_w, badge_h - 2.0, dpi(4, context), col_black, col_yellow)
    _draw_hazard_stripes(bx + badge_w - accent_w - 1.0, by + 1.0, accent_w, badge_h - 2.0, dpi(4, context), col_black, col_yellow)
    draw_rounded_rect_outline(bx, by, badge_w, badge_h, dpi(3, context), col_yellow, width=1.2)
    draw_text_vcenter(bx + accent_w + pad_x, by, badge_h, label, fs, (1.0, 0.85, 0.22, 1.0), align_center_width=tw)


def _draw_editor_callback():
    context = bpy.context
    space = context.space_data
    region = context.region
    if not space or space.type != "NODE_EDITOR" or space.tree_type != EDITOR_TREE_ID:
        return
    if not region or region.type != "WINDOW":
        return

    panel = _active_panel.get("instance")
    if panel is not None:
        try:
            panel.draw_in_editor_region(context, region)
            return
        except ReferenceError:
            _active_panel["instance"] = None
        except Exception as exc:
            print("FreePicker: editor draw error:", exc)
            return
    if not bpy.app.timers.is_registered(_ensure_editor_modal_timer):
        bpy.app.timers.register(_ensure_editor_modal_timer, first_interval=0.01, persistent=True)



def _ensure_editor_modal_timer():
    wm = bpy.context.window_manager
    if not wm:
        return 0.4

    current_ptrs = {w.as_pointer() for w in wm.windows}
    _active_windows.intersection_update(current_ptrs)
    _picker_win_ptrs.intersection_update(current_ptrs)

    if _picker_win_ptrs:
        record_active_picker_window_rect()

    for win in wm.windows:
        if _has_freepicker_editor(win):
            area, region = _find_freepicker_region(win)
            wptr = win.as_pointer()
            if wptr not in _active_windows and area is not None and region is not None:
                try:
                    with bpy.context.temp_override(
                        window=win,
                        screen=win.screen,
                        area=area,
                        region=region,
                    ):
                        bpy.ops.freepicker.floating_panel('INVOKE_DEFAULT')
                except Exception as exc:
                    print("FreePicker: failed to auto-start editor modal:", exc)
    return 0.4


def register_editor_hooks():
    global _orig_node_header_draw, _orig_node_tools_draw, _editor_draw_handle, _header_draw_handle
    if _orig_node_header_draw is None:
        _orig_node_header_draw = bpy.types.NODE_HT_header.draw
        bpy.types.NODE_HT_header.draw = patched_node_header_draw
    if _orig_node_tools_draw is None and hasattr(bpy.types, "NODE_PT_tools_active"):
        _orig_node_tools_draw = bpy.types.NODE_PT_tools_active.draw
        bpy.types.NODE_PT_tools_active.draw = patched_node_tools_draw
    if _editor_draw_handle is None:
        _editor_draw_handle = bpy.types.SpaceNodeEditor.draw_handler_add(
            _draw_editor_callback, (), "WINDOW", "POST_PIXEL"
        )
    if _header_draw_handle is None:
        _header_draw_handle = bpy.types.SpaceNodeEditor.draw_handler_add(
            _draw_header_callback, (), "HEADER", "POST_PIXEL"
        )
    if not bpy.app.timers.is_registered(_ensure_editor_modal_timer):
        bpy.app.timers.register(_ensure_editor_modal_timer, first_interval=0.1, persistent=True)


def unregister_editor_hooks():
    global _orig_node_header_draw, _orig_node_tools_draw, _editor_draw_handle, _header_draw_handle
    if bpy.app.timers.is_registered(_ensure_editor_modal_timer):
        bpy.app.timers.unregister(_ensure_editor_modal_timer)
    if _orig_node_header_draw is not None:
        bpy.types.NODE_HT_header.draw = _orig_node_header_draw
        _orig_node_header_draw = None
    if _orig_node_tools_draw is not None and hasattr(bpy.types, "NODE_PT_tools_active"):
        bpy.types.NODE_PT_tools_active.draw = _orig_node_tools_draw
        _orig_node_tools_draw = None
    if _editor_draw_handle is not None:
        try:
            bpy.types.SpaceNodeEditor.draw_handler_remove(_editor_draw_handle, "WINDOW")
        except Exception:
            pass
        _editor_draw_handle = None
    if _header_draw_handle is not None:
        try:
            bpy.types.SpaceNodeEditor.draw_handler_remove(_header_draw_handle, "HEADER")
        except Exception:
            pass
        _header_draw_handle = None


# ---------------------------------------------------------------------------
# Pop-out Window Operator (from 3D Viewport Header)
# ---------------------------------------------------------------------------

class FREEPICKER_OT_open_window(bpy.types.Operator):
    """Open FreePicker in a dedicated clean editor window"""
    bl_idname = "freepicker.open_window"
    bl_label = "Open FreePicker Window"

    @classmethod
    def poll(cls, context):
        return context.mode in {'OBJECT', 'POSE'}

    def execute(self, context):
        wm = context.window_manager
        main_win = context.window

        for win in wm.windows:
            if win.as_pointer() in _picker_win_ptrs and _has_freepicker_editor(win):
                restore_picker_window()
                _auto_reset_picker_view()
                bpy.app.timers.register(_auto_reset_picker_view, first_interval=0.08)
                _tag_all_areas(context)
                return {'FINISHED'}

        existing_ptrs = {w.as_pointer() for w in wm.windows}

        if _last_window_rect is not None:
            target_w = _last_window_rect["w"]
            target_h = _last_window_rect["h"]
            target_x = _last_window_rect["x"]
            target_y = _last_window_rect["y"]
        else:
            target_w = max(460, int(main_win.width * 0.42)) if main_win else 520
            target_h = max(460, int(main_win.height * 0.65)) if main_win else 560
            target_x = None
            target_y = None

        bpy.ops.wm.window_new()

        new_win = None
        for win in wm.windows:
            if win.as_pointer() not in existing_ptrs:
                new_win = win
                break
        if not new_win and wm.windows:
            new_win = wm.windows[-1]

        if new_win:
            win_ptr = new_win.as_pointer()
            _picker_win_ptrs.add(win_ptr)

            for area in new_win.screen.areas:
                area.type = "NODE_EDITOR"
                area.spaces.active.tree_type = EDITOR_TREE_ID
                enforce_clean_regions(area)
                break

            bpy.app.timers.register(
                lambda: configure_new_os_window(
                    target_w, target_h, target_x, target_y, EDITOR_WIN_TITLE
                ) or None,
                first_interval=0.05,
            )
            bpy.app.timers.register(_auto_reset_picker_view, first_interval=0.15)

            if win_ptr not in _active_windows:
                with bpy.context.temp_override(window=new_win):
                    bpy.ops.freepicker.floating_panel('INVOKE_DEFAULT')

        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Modal Controller & Full-Region Unlimited FreePicker Canvas
# ---------------------------------------------------------------------------

class FREEPICKER_OT_floating_panel(bpy.types.Operator):
    """Modal controller for the FreePicker Editor"""
    bl_idname = "freepicker.floating_panel"
    bl_label = "FreePicker"
    bl_options = {'REGISTER'}

    _is_open = False

    def invoke(self, context, event):
        try:
            return self._invoke_impl(context, event)
        except Exception as exc:
            print("FreePicker: failed to initialize editor modal:", exc)
            reset_floating_panel_state()
            return {'CANCELLED'}

    def _invoke_impl(self, context, event):
        win = context.window
        if win is None:
            return {'CANCELLED'}
        win_ptr = win.as_pointer()
        if win_ptr in _active_windows:
            return {'CANCELLED'}

        existing = _active_panel.get("instance")
        if existing is not None:
            try:
                _ = existing.width
                self._is_secondary = True
                self._win_ptr = win_ptr
                _active_windows.add(win_ptr)
                context.window_manager.modal_handler_add(self)
                return {'RUNNING_MODAL'}
            except ReferenceError:
                _active_panel["instance"] = None

        self._is_secondary = False
        self._win_ptr = win_ptr
        _active_windows.add(win_ptr)
        FREEPICKER_OT_floating_panel._is_open = True

        self.width = dpi(520, context)
        self.height = dpi(560, context)
        self.pad = dpi(8, context)
        self.header_h = dpi(34, context)
        self.row_h = dpi(30, context)
        self.canvas_zoom = 1.0
        self.zoom_min = 0.15
        self.zoom_max = 4.0
        self.pan_x = 0.0
        self.panning = False
        self.pan_origin = (0, 0)
        self._pan_orig = (0.0, 0.0)
        self.footer_h = dpi(20, context)
        self._vis_left = 0.0
        self._vis_right = self.width

        self.panel_x = 0.0
        self.panel_y = 0.0

        self.drag_origin = (0, 0)
        self.scroll_offset = 0.0
        self.closed = False
        self.rows = []
        self.mode_cached = None
        mark_active_tab_dirty(context)
        self.editing_index = None
        self.edit_text = ""
        self.edit_cursor = 0
        self.edit_select_start = None
        self.edit_dragging_select = False
        self._last_click_time = {}

        # Tool & mode states
        self.edit_mode = True
        self.active_tool = 'BOX'      # Exclusive: 'BOX' (Select Box) or 'CURSOR' (2D Cursor)
        self.cursor_2d = (0.0, 0.0)
        self._needs_initial_view = True

        # Active slider drag state in Normal Mode
        self._sliding_index = None

        self.grip_size = dpi(14, context)
        self.dragging_row_index = None
        self.resizing_row_index = None
        self._drag_orig_pos = (0.0, 0.0)
        self._resize_orig_size = (0.0, 0.0)
        self._resize_orig_pos = (0.0, 0.0)
        self._resize_corner = 'BR'
        self._resize_zoom = 1.0

        self.marquee_start = None
        self.marquee_end = None
        self.marquee_dragging = False
        self.marquee_press_row = None
        self.marquee_shift = False
        self.drag_threshold = dpi(4, context)

        self._mouse_x = -100000.0
        self._mouse_y = -100000.0

        self.edit_selected = set()
        self.edit_active_index = None
        self._drag_group_orig = {}
        self._drag_group_boxes = {}
        self._drag_static_boxes = {}
        self._drag_axis_lock = None
        self._snap_guides = ()
        self._snap_mode = 'FREE'
        self._pending_shift_row = None
        self._pending_shift_start = None
        self._pending_tab_close = None
        self._pending_dropdown_row = None
        self._rotating = False
        self._rotation_originals = {}
        self._rotate_active_index = None
        self._rotate_pivot_mode = 'CENTER'
        self._rotate_mouse_x = 0.0
        self._rotate_delta = 0.0
        self._rotate_input_mode = 'KEYBOARD'
        self._rotate_mouse_y = 0.0
        self._rotate_previous_mouse = (0.0, 0.0)
        self._rotate_raw_delta = 0.0
        self._grabbing = False
        self._scaling = False
        self._scale_originals = {}
        self._scale_center = (0.0, 0.0)
        self._scale_start_dist = 1.0
        self._scale_factor = 1.0

        self.rebuild_rows(context)
        self._timer = context.window_manager.event_timer_add(0.2, window=context.window)
        context.window_manager.modal_handler_add(self)
        _active_panel["instance"] = self
        _tag_all_areas(context)
        return {'RUNNING_MODAL'}

    # -- geometry / state -----------------------------------------------

    def _sync_region_bounds(self, context, region, area=None):
        self.panel_x = 0.0
        self.panel_y = 0.0
        self.width = max(dpi(160, context), float(region.width))
        self.height = max(dpi(140, context), float(region.height))
        self.header_h = dpi(34, context)
        self.list_view_h = max(dpi(24, context), self.height - self.header_h - self.pad - self.footer_h)
        if area is None:
            area = getattr(context, "area", None)
        self._vis_left, self._vis_right = _get_visible_viewport_x_span(area, region)

    def _canvas_geom(self):
        list_x = self.pad
        list_y = self.pad + self.footer_h
        list_w = max(40.0, self.width - 2 * self.pad)
        list_h = self.list_view_h
        canvas_top = list_y + list_h
        return list_x, list_y, list_w, list_h, canvas_top

    def reset_view(self, context):
        """Fit zoom and pan to the bounding box of all existing picker buttons
        centered inside the unobstructed viewport area."""
        list_x, list_y, list_w, list_h, _ = self._canvas_geom()
        vis_center_x = (self._vis_left + self._vis_right) * 0.5
        vis_w = max(60.0, self._vis_right - self._vis_left - 2 * self.pad)

        if not self.rows:
            cx, cy = getattr(self, "cursor_2d", (0.0, 0.0))
            self.canvas_zoom = 1.0
            self.pan_x = (vis_center_x - list_x) - float(cx)
            self.scroll_offset = float(cy) - (list_h * 0.5)
            return

        min_x = float('inf')
        min_y = float('inf')
        max_x = float('-inf')
        max_y = float('-inf')
        for r in self.rows:
            px, py = self.effective_pos(r)
            bw, bh = self.effective_box(list_w, r)
            min_x = min(min_x, px)
            min_y = min(min_y, py)
            max_x = max(max_x, px + bw)
            max_y = max(max_y, py + bh)

        span_w = max(20.0, max_x - min_x)
        span_h = max(20.0, max_y - min_y)
        margin = dpi(24, context)
        avail_w = max(40.0, vis_w - 2 * margin)
        avail_h = max(40.0, list_h - 2 * margin)

        zoom = min(avail_w / span_w, avail_h / span_h)
        zoom = max(self.zoom_min, min(1.5, zoom))
        self.canvas_zoom = zoom

        center_lx = (min_x + max_x) * 0.5
        center_ly = (min_y + max_y) * 0.5
        self.pan_x = (vis_center_x - list_x) - center_lx * zoom
        self.scroll_offset = center_ly * zoom - (list_h * 0.5)

    def rebuild_rows(self, context):
        mode, obj = _resolve_target_context(context)
        self.rows = []
        if mode == 'POSE':
            arm = obj
            if arm and arm.type == 'ARMATURE':
                pose_owner = get_pose_sets_owner(context, arm)
                bone_sets = pose_owner.freepicker_bone_sets if pose_owner is not None else ()
                for i, sel_set in enumerate(bone_sets):
                    self.rows.append({
                        "index": i,
                        "name": sel_set.name,
                        "color": sel_set.color[:],
                        "active": pose_set_is_active(context, sel_set),
                        "count": len(sel_set.members),
                        "pos_x": sel_set.pos_x,
                        "pos_y": sel_set.pos_y,
                        "box_w": sel_set.box_w,
                        "box_h": sel_set.box_h,
                        "shape": sel_set.shape,
                        "show_name": sel_set.show_name,
                        "rotation_deg": sel_set.rotation_deg,
                        "control_type": sel_set.control_type,
                        "ctrl_state": get_control_display_state(context, sel_set)
                        if sel_set.control_type != 'SELECTION' else None,
                    })
        elif mode == 'OBJECT':
            scene = context.scene
            for i, sel_set in enumerate(scene.freepicker_sets):
                self.rows.append({
                    "index": i,
                    "name": sel_set.name,
                    "color": sel_set.color[:],
                    "active": object_set_is_active(context, sel_set),
                    "count": len(sel_set.members),
                    "pos_x": sel_set.pos_x,
                    "pos_y": sel_set.pos_y,
                    "box_w": sel_set.box_w,
                    "box_h": sel_set.box_h,
                    "shape": sel_set.shape,
                    "show_name": sel_set.show_name,
                    "rotation_deg": sel_set.rotation_deg,
                    "control_type": sel_set.control_type,
                    "ctrl_state": get_control_display_state(context, sel_set)
                    if sel_set.control_type != 'SELECTION' else None,
                })
        self.mode_cached = mode

    def recompute_height(self, context):
        self.header_h = dpi(34, context)
        self.list_view_h = max(dpi(24, context), self.height - self.header_h - self.pad - self.footer_h)

    def effective_box(self, list_w, row_data):
        box_w = row_data["box_w"] if row_data["box_w"] and row_data["box_w"] > 0 else list_w
        box_h = row_data["box_h"] if row_data["box_h"] and row_data["box_h"] > 0 else self.row_h
        return box_w, box_h

    def effective_pos(self, row_data):
        pos_x = row_data["pos_x"] if (row_data["pos_x"] is not None and row_data["pos_x"] > -999990.0) else 0.0
        if row_data["pos_y"] is not None and row_data["pos_y"] > -999990.0:
            pos_y = row_data["pos_y"]
        else:
            pos_y = row_data["index"] * self.row_h
        return pos_x, pos_y

    def row_screen_rect(self, list_x, canvas_top, list_w, row_data):
        box_w, box_h = self.effective_box(list_w, row_data)
        pos_x, pos_y = self.effective_pos(row_data)
        z = self.canvas_zoom
        x = list_x + pos_x * z + self.pan_x
        top = canvas_top - pos_y * z + self.scroll_offset
        y = top - box_h * z
        return x, y, box_w * z, box_h * z

    def _screen_to_canvas(self, lx, ly):
        list_x, list_y, list_w, list_h, canvas_top = self._canvas_geom()
        z = max(0.001, self.canvas_zoom)
        cx = (lx - list_x - self.pan_x) / z
        cy = (canvas_top + self.scroll_offset - ly) / z
        return cx, cy

    def _canvas_to_screen(self, cx, cy):
        list_x, list_y, list_w, list_h, canvas_top = self._canvas_geom()
        z = self.canvas_zoom
        sx = list_x + cx * z + self.pan_x
        sy = canvas_top - cy * z + self.scroll_offset
        return sx, sy

    # -- UI Rects: Top-Center Zoom % + Reset ----------------------------

    def _tab_bar_rects(self, context):
        """Compute Chrome-style tab rectangles and '+' button rectangle on Row 2."""
        owner, _ = get_tab_owner(context)
        tabs = getattr(owner, "freepicker_tabs", None) if owner is not None else None
        pad = self.pad
        bar_y = self.height - pad - dpi(22, context)
        bar_h = dpi(22, context)
        left_x = self._vis_left + pad
        right_x = self._vis_right - pad
        avail_w = max(60.0, right_x - left_x)
        plus_w = dpi(22, context)
        gap = dpi(4, context)

        if tabs is None or len(tabs) == 0:
            tab_w = min(dpi(110, context), max(40.0, avail_w - plus_w - gap))
            tab_rects = [{
                "index": 0,
                "name": "Untitled",
                "active": True,
                "rect": (left_x, bar_y, tab_w, bar_h),
                "close_rect": None,
            }]
            plus_rect = (left_x + tab_w + gap, bar_y, plus_w, bar_h)
            return tab_rects, plus_rect, 0

        count = len(tabs)
        active_idx = max(0, min(owner.freepicker_active_tab, count - 1))
        max_tabs_w = max(40.0, avail_w - plus_w - gap)
        tab_w = min(dpi(130, context), max(dpi(48, context), (max_tabs_w - gap * (count - 1)) / count))
        close_sz = dpi(14, context)
        tab_rects = []
        cx = left_x
        for i, tab in enumerate(tabs):
            if cx + tab_w > right_x - plus_w - gap:
                break
            t_rect = (cx, bar_y, tab_w, bar_h)
            c_rect = None
            if count > 1 and tab_w >= dpi(56, context):
                c_rect = (cx + tab_w - close_sz - dpi(4, context),
                          bar_y + (bar_h - close_sz) * 0.5,
                          close_sz, close_sz)
            tab_rects.append({
                "index": i,
                "name": ((tab.name or "Untitled") + (" *" if getattr(tab, "is_dirty", False) else "")),
                "active": (i == active_idx),
                "rect": t_rect,
                "close_rect": c_rect,
            })
            cx += tab_w + gap
        plus_rect = (min(cx, right_x - plus_w), bar_y, plus_w, bar_h)
        return tab_rects, plus_rect, active_idx

    def _ui_rects(self, context):
        pad = self.pad
        top = self.height
        rects = {}

        # Top-center of the unobstructed viewport (never covered by N-Panel or Left Toolbox)
        reset_w = dpi(48, context)
        reset_h = dpi(20, context)
        zoom_text = f"{int(round(self.canvas_zoom * 100))}%"
        z_font = max(8, dpi(10, context))
        blf.size(0, z_font)
        zw = blf.dimensions(0, zoom_text)[0]
        gap = dpi(8, context)
        total_w = zw + gap + reset_w

        vis_mid_x = (self._vis_left + self._vis_right) * 0.5
        group_x = max(self._vis_left + pad, vis_mid_x - total_w * 0.5)
        bar_y = top - pad - reset_h + dpi(2, context)

        rects["zoom_label"] = (group_x, bar_y, zw, reset_h)
        rects["reset_view"] = (group_x + zw + gap, bar_y, reset_w, reset_h)
        return rects

    # -- drawing -----------------------------------------------------------

    def draw_in_editor_region(self, context, region):
        area = getattr(context, "area", None)
        self._sync_region_bounds(context, region, area=area)
        eff_mode, _ = _resolve_target_context(context)
        if self.mode_cached != eff_mode:
            self.rebuild_rows(context)
            self.recompute_height(context)
        if getattr(self, "_needs_initial_view", False):
            self._needs_initial_view = False
            self.reset_view(context)

        x, y, w, h = 0.0, 0.0, self.width, self.height

        mouse_x, mouse_y = self._mouse_x, self._mouse_y
        hover_tip = None
        rects = self._ui_rects(context)

        # Chrome-style Tab Bar (top of canvas)
        ensure_default_tab(context, self)
        tab_rects, plus_rect, _ = self._tab_bar_rects(context)
        tab_font = max(8, dpi(10, context))
        for tr in tab_rects:
            tx, ty, tw, th = tr["rect"]
            is_act = tr["active"]
            hovered_tab = self.point_in(mouse_x, mouse_y, tr["rect"])
            if is_act:
                t_bg = (0.31, 0.33, 0.38, 1.0)
                t_fg = (1.0, 1.0, 1.0, 1.0)
                t_border = (0.55, 0.62, 0.75, 0.65)
            elif hovered_tab:
                t_bg = (0.25, 0.27, 0.31, 0.98)
                t_fg = (0.92, 0.94, 0.98, 0.98)
                t_border = (0.42, 0.45, 0.52, 0.55)
            else:
                t_bg = (0.20, 0.215, 0.24, 0.95)
                t_fg = (0.80, 0.82, 0.87, 0.95)
                t_border = (0.34, 0.36, 0.42, 0.45)
            draw_rounded_rect(tx, ty, tw, th, dpi(5, context), t_bg)
            draw_rounded_rect_outline(tx, ty, tw, th, dpi(5, context), t_border, width=1.0)
            if is_act:
                draw_rounded_rect(tx + dpi(4, context), ty + th - dpi(2, context),
                                  max(4.0, tw - dpi(8, context)), dpi(2, context),
                                  dpi(1, context), rgb01(ACCENT, 0.95))
            c_rect = tr["close_rect"]
            text_max_w = max(8.0, tw - dpi(12, context) - (dpi(16, context) if c_rect else 0.0))
            t_label = clip_text(tr["name"], tab_font, text_max_w)
            draw_text_vcenter(tx + dpi(7, context), ty, th, t_label, tab_font, t_fg)
            if c_rect is not None:
                cx0, cy0, cw0, ch0 = c_rect
                c_hot = self.point_in(mouse_x, mouse_y, c_rect)
                if c_hot:
                    draw_rounded_rect(cx0, cy0, cw0, ch0, dpi(3, context), (0.85, 0.30, 0.30, 0.85))
                    hover_tip = f"Close tab '{tr['name']}'"
                draw_text_vcenter(cx0, cy0, ch0, "x", max(8, dpi(9, context)),
                                  (1, 1, 1, 0.95) if c_hot else (0.75, 0.75, 0.78, 0.85),
                                  align_center_width=cw0)
            elif hovered_tab:
                hover_tip = f"Switch to '{tr['name']}'"

        px, py, pw, ph = plus_rect
        p_hot = self.point_in(mouse_x, mouse_y, plus_rect)
        draw_rounded_rect(px, py, pw, ph, dpi(5, context),
                          (0.30, 0.32, 0.37, 1.0) if p_hot else (0.21, 0.225, 0.255, 0.96))
        draw_rounded_rect_outline(px, py, pw, ph, dpi(5, context),
                                  (0.45, 0.48, 0.56, 0.55), width=1.0)
        draw_text_vcenter(px, py, ph, "+", max(10, dpi(12, context)),
                          (1, 1, 1, 1.0) if p_hot else (0.8, 0.82, 0.86, 0.95),
                          align_center_width=pw)
        if p_hot:
            hover_tip = "New Tab"

        # -- unlimited lightweight canvas area --
        list_x, list_y, list_w, list_h, canvas_top = self._canvas_geom()

        sc_x = int(list_x)
        sc_y = int(list_y)
        gpu.state.scissor_test_set(True)
        gpu.state.scissor_set(sc_x, sc_y, max(1, int(list_w)), max(1, int(list_h)))
        try:
            bg_owner = get_bg_owner(context)
            bg_img = getattr(bg_owner, "freepicker_bg_image", None) if bg_owner is not None else None
            if bg_img is not None and bg_img.size[0] > 0 and bg_img.size[1] > 0:
                bg_scale = float(getattr(bg_owner, "freepicker_bg_scale", 1.0))
                bg_cx = float(getattr(bg_owner, "freepicker_bg_x", 0.0))
                bg_cy = float(getattr(bg_owner, "freepicker_bg_y", 0.0))
                bg_alpha = float(getattr(bg_owner, "freepicker_bg_opacity", 0.85))
                bw = float(bg_img.size[0]) * bg_scale
                bh = float(bg_img.size[1]) * bg_scale
                sx0, sy_top = self._canvas_to_screen(bg_cx - bw * 0.5, bg_cy - bh * 0.5)
                sx1, sy_bot = self._canvas_to_screen(bg_cx + bw * 0.5, bg_cy + bh * 0.5)
                draw_bg_image(sx0, sy_bot, sx1, sy_top, bg_img, bg_alpha)

            if not self.rows:
                msg = ("Press N to open FreePicker panel  •  + Selection / + Control / + Batch"
                       if self.edit_mode else
                       "Press N to switch to Edit Mode and create buttons")
                vis_w = max(60.0, self._vis_right - self._vis_left - 2 * self.pad)
                draw_text(self._vis_left + dpi(12, context), list_y + list_h / 2.0,
                          clip_text(msg, max(8, dpi(11, context)), vis_w),
                          max(8, dpi(11, context)), (0.6, 0.6, 0.6, 1.0))
            else:
                # Lightweight frustum culling: only draw buttons visible in current viewport
                for row_data in self.rows:
                    rx, ry, rw, rh = self.row_screen_rect(list_x, canvas_top, list_w, row_data)
                    if (ry + rh < list_y - 32.0 or ry > list_y + list_h + 32.0 or
                            rx + rw < list_x - 32.0 or rx > list_x + list_w + 32.0):
                        continue
                    self.draw_row(context, rx, ry, rw, rh, row_data)
                    ctype = row_data.get("control_type", 'SELECTION')
                    angle = float(row_data.get('rotation_deg', 0.0)) if ctype == 'SELECTION' else 0.0
                    hovered = (inside_rotated_rect(mouse_x, mouse_y,
                                                   rx, ry, rw, rh, angle)
                               or (self.edit_mode and self._hit_resize_handle(
                                   context, mouse_x, mouse_y, row_data,
                                   (rx, ry, rw, rh)) is not None))
                    if hovered:
                        if abs(angle) < 1e-6:
                            draw_rounded_rect_outline(rx - 1.5, ry - 1.5, rw + 3.0, rh + 3.0,
                                                      dpi(5, context), (1, 1, 1, 0.9), width=1.5)
                        if ctype == 'SELECTION':
                            shown_name = row_data["name"] if row_data.get("show_name") else "(unnamed)"
                            count_label = "bone" if eff_mode == 'POSE' else "object"
                            n = row_data["count"]
                            hover_tip = f"{shown_name} -- {n} {count_label}{'s' if n != 1 else ''}"
                        else:
                            cstate = row_data.get("ctrl_state") or {}
                            hover_tip = cstate.get("label", row_data["name"])
                    if self.edit_mode:
                        is_sel = row_data['index'] in self.edit_selected
                        if is_sel:
                            self._draw_rotated_edit_outline(context, rx, ry, rw, rh, row_data)
                        if is_sel or hovered:
                            self._draw_corner_handles(context, rx, ry, rw, rh,
                                                      angle, selected=is_sel, hovered=hovered)
                        if is_sel and ctype == 'SELECTION':
                            self._draw_rotation_handle(context, rx, ry, rw, rh, angle)
                        if self.resizing_row_index == row_data['index']:
                            r_w, r_h = self.effective_box(list_w, row_data)
                            hover_tip = f"Resize: {r_w:.0f} x {r_h:.0f}  |  Shift: ratio  Ctrl: snap  Alt: center"
                        elif is_sel and ctype == 'SELECTION' and self._hit_rotation_handle(
                                context, mouse_x, mouse_y, (rx, ry, rw, rh), angle):
                            hover_tip = "Drag circle to rotate  |  Ctrl: 15 deg  Shift: fine"
                        elif hovered and self._hit_resize_handle(
                                context, mouse_x, mouse_y, row_data, (rx, ry, rw, rh)):
                            hover_tip = "Drag corner to resize"

            # 2D Cursor crosshair -- always visible in Edit Mode, hidden in Normal Mode
            if self.edit_mode:
                csx, csy = self._canvas_to_screen(*self.cursor_2d)
                arm = dpi(10, context)
                ring_r = dpi(6, context)
                draw_circle_outline(csx, csy, ring_r, (1.0, 0.35, 0.35, 0.95), width=1.6)
                draw_lines([
                    ((csx - arm, csy), (csx + arm, csy)),
                    ((csx, csy - arm), (csx, csy + arm)),
                ], (1.0, 1.0, 1.0, 0.95), width=1.3)

            if self.edit_mode and self._rotating and self._rotation_originals:
                if self._rotate_pivot_mode == 'INDIVIDUAL':
                    for (ox, oy, ow, oh, _) in self._rotation_originals.values():
                        screen_x = list_x + (ox + ow * 0.5) * self.canvas_zoom + self.pan_x
                        screen_y = canvas_top - (oy + oh * 0.5) * self.canvas_zoom + self.scroll_offset
                        draw_circle_outline(screen_x, screen_y, dpi(5, context),
                                            (1.0, 0.78, 0.35, 0.95), width=1.5)
                        draw_circle(screen_x, screen_y, dpi(2, context),
                                    (1.0, 0.78, 0.35, 0.95))
                else:
                    pivot = group_rotation_pivot(self._rotation_originals,
                                                 mode=self._rotate_pivot_mode,
                                                 active_index=self._rotate_active_index,
                                                 cursor_pos=self.cursor_2d)
                    screen_x = list_x + pivot[0] * self.canvas_zoom + self.pan_x
                    screen_y = canvas_top - pivot[1] * self.canvas_zoom + self.scroll_offset
                    draw_circle_outline(screen_x, screen_y, dpi(6, context),
                                        (1.0, 0.78, 0.35, 0.95), width=1.5)
                    draw_circle(screen_x, screen_y, dpi(2, context),
                                (1.0, 0.78, 0.35, 0.95))

            if self.marquee_dragging and self.marquee_start is not None and self.marquee_end is not None:
                mx, my, mw, mh = self._normalize_rect(self.marquee_start, self.marquee_end)
                draw_rounded_rect(mx, my, mw, mh, 0, rgb01((90, 170, 255), 0.15))
                draw_rounded_rect_outline(mx, my, mw, mh, 0, rgb01((90, 170, 255), 0.9), width=1.2)
            if self.edit_mode and self.dragging_row_index is not None:
                guide_color = ((0.34, 0.95, 0.94, 0.92) if self._snap_mode == 'SMART'
                               else (1.0, 0.76, 0.30, 0.85))
                for axis, logical_coord, kind in self._snap_guides:
                    if axis == 'X':
                        gx = list_x + logical_coord * self.canvas_zoom + self.pan_x
                        draw_rounded_rect(gx - 0.75, list_y, 1.5, list_h, 0, guide_color)
                    elif axis == 'Y':
                        gy = canvas_top - logical_coord * self.canvas_zoom + self.scroll_offset
                        draw_rounded_rect(list_x, gy - 0.75, list_w, 1.5, 0, guide_color)
        finally:
            gpu.state.scissor_test_set(False)

        # Bottom status strip
        if self.edit_mode and self._rotating:
            _piv_labels = {
                'BOUNDBOX': 'Bounding Box',
                'MEDIAN': 'Median Point',
                'CURSOR': '2D Cursor',
                'INDIVIDUAL': 'Individual Origins',
                'ACTIVE': 'Active',
                'CENTER': 'Group center',
            }
            pivot_label = _piv_labels.get(self._rotate_pivot_mode, 'Median Point')
            hint = f"ROTATE {self._rotate_delta:+.1f} deg ({pivot_label})  |  Ctrl: 15 deg  Shift: fine  Esc: cancel"
            hint_color = (1.0, 0.85, 0.5, 1.0)
        elif self.edit_mode and self.resizing_row_index is not None:
            row = next((a for a in self.rows if a['index'] == self.resizing_row_index), None)
            btn_w, btn_h = self.effective_box(list_w, row) if row else self._resize_orig_size
            hint = f"RESIZE {btn_w:.0f} x {btn_h:.0f}  |  Shift: ratio  Ctrl: snap  Alt: center"
            hint_color = (0.50, 0.91, 1.0, 1.0)
        elif self.edit_mode and self._scaling:
            hint = f"SCALE {self._scale_factor:.2f}x  |  Ctrl: snap 0.1  Shift: fine  Esc: cancel"
            hint_color = (0.50, 0.91, 1.0, 1.0)
        elif self.edit_mode and self.dragging_row_index is not None:
            hint = "Grab / Drag  |  Ctrl: smart align  |  Shift: axis  |  Alt: grid  |  Esc: cancel"
            hint_color = (0.8, 0.85, 0.94, 1.0)
        elif hover_tip is not None:
            hint = hover_tip
            hint_color = (0.85, 0.85, 0.75, 1.0)
        elif self.edit_mode:
            if self.active_tool == 'CURSOR':
                hint = f"2D Cursor ({self.cursor_2d[0]:.0f}, {self.cursor_2d[1]:.0f})  |  G: Grab  R: Rotate  S: Scale  |  T: Tools  |  N: Sidebar"
            else:
                hint = "Select Box  |  G: Grab  R: Rotate  S: Scale  |  Middle-Drag: Pan  |  T: Tools  |  N: Sidebar"
            hint_color = (0.65, 0.7, 0.73, 0.9)
        else:
            hint = "Normal Mode  |  Scroll: Zoom  |  Middle-Drag: Pan  |  N: Sidebar"
            hint_color = (0.55, 0.55, 0.55, 0.85)
        font_size = max(8, dpi(10, context))
        max_hint_w = max(20.0, (self._vis_right - self._vis_left) - 2 * self.pad)
        hint = clip_text(hint, font_size, max_hint_w)
        draw_text(self._vis_left + self.pad, y + dpi(4, context), hint, font_size, hint_color)

    def draw_row(self, context, x, y, w, h, row_data):
        pad_in = dpi(3, context)
        rects = self.row_rects(x, y, w, h)
        bx, by, bw, bh = rects["box"]
        ctype = row_data.get("control_type", 'SELECTION')
        def _lin2srgb(c):
            c = max(0.0, min(1.0, float(c)))
            return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055

        base_rgb = tuple(int(round(_lin2srgb(c) * 255.0)) for c in row_data["color"][:3])
        radius = dpi(5, context)

        if ctype in {'SLIDER', 'TOGGLE', 'DROPDOWN', 'TRIGGER'}:
            cstate = row_data.get("ctrl_state") or {}
            valid = cstate.get("valid", False)
            label_text = cstate.get("label", row_data.get("name", "Control"))
            font_size = max(8, min(dpi(11, context), int(bh * 0.42)))

            if ctype == 'SLIDER':
                is_sliding = (self._sliding_index == row_data["index"])
                hovered = (bx <= self._mouse_x <= bx + bw and by <= self._mouse_y <= by + bh)
                ratio = max(0.0, min(1.0, float(cstate.get("ratio", 0.0))))
                track_pad = min(dpi(8, context), bw * 0.12)
                track_x = bx + track_pad
                track_w = max(8.0, bw - 2.0 * track_pad)
                track_h = max(3.5, min(dpi(4.5, context), bh * 0.16))
                track_r = track_h * 0.5
                track_cy = by + bh * 0.42
                track_y = track_cy - track_h * 0.5

                # Subtle shadow + clean horizontal track line (visible on dark or bright backgrounds)
                draw_rounded_rect(track_x - 1.0, track_y - 1.0, track_w + 2.0, track_h + 2.0,
                                  track_r + 1.0, (0.05, 0.06, 0.08, 0.65))
                draw_rounded_rect(track_x, track_y, track_w, track_h, track_r, (0.42, 0.45, 0.52, 0.92))

                # Active filled track up to knob
                fill_w = track_w * ratio
                accent_col = rgb01(base_rgb, 1.0) if valid else (0.75, 0.30, 0.30, 0.95)
                if fill_w > 1.0:
                    draw_rounded_rect(track_x, track_y, max(track_h, fill_w), track_h, track_r, accent_col)

                # Colored circular knob
                knob_x = track_x + fill_w
                knob_r = max(6.0, min(dpi(8.5, context), bh * 0.28))
                if is_sliding or hovered:
                    knob_r += dpi(1.2, context)
                draw_circle(knob_x, track_cy, knob_r + 1.8, (0.0, 0.0, 0.0, 0.45))
                draw_circle(knob_x, track_cy, knob_r, accent_col)
                if is_sliding or hovered:
                    draw_circle_outline(knob_x, track_cy, knob_r, (1.0, 1.0, 1.0, 0.95), width=1.6)
                else:
                    draw_circle_outline(knob_x, track_cy, knob_r, (0.95, 0.97, 1.0, 0.45), width=1.0)

                if self.editing_index != row_data["index"]:
                    # Value centered directly above the knob
                    val_txt = cstate.get("val_txt")
                    if val_txt is None:
                        val_txt = "!" if not valid else str(round(ratio * 100))
                    val_fs = max(9, min(dpi(11, context), int(bh * 0.36)))
                    blf.size(0, val_fs)
                    vw, vh = blf.dimensions(0, val_txt)
                    vx = max(bx, min(bx + bw - vw, knob_x - vw * 0.5))
                    vy = track_cy + knob_r + dpi(3, context)
                    # Subtle dark pill behind value for crisp contrast
                    pad_px = dpi(4, context)
                    pad_py = dpi(1.5, context)
                    draw_rounded_rect(
                        vx - pad_px, vy - pad_py, vw + 2 * pad_px, vh + 2 * pad_py,
                        dpi(3, context), (0.08, 0.09, 0.11, 0.72),
                    )
                    draw_text(vx, vy, val_txt, val_fs, (0.98, 0.99, 1.0, 1.0))

                    # Optional control name neatly below the track
                    if row_data.get("show_name", True) and row_data.get("name"):
                        name_fs = max(8, min(dpi(9.5, context), int(bh * 0.28)))
                        clipped_name = clip_text(row_data["name"], name_fs, max(8.0, bw - 8.0))
                        blf.size(0, name_fs)
                        nw, _ = blf.dimensions(0, clipped_name)
                        nx = bx + (bw - nw) * 0.5
                        ny = track_cy - knob_r - name_fs - dpi(2, context)
                        draw_text(nx, ny, clipped_name, name_fs, (0.85, 0.88, 0.92, 0.88))

            elif ctype == 'TOGGLE':
                is_on = bool(cstate.get("value", False))
                pill_r = min(dpi(6, context), bh * 0.42)
                right_w = min(bw * 0.44, max(dpi(42, context), bw * 0.34))
                left_w = max(8.0, bw - right_w)
                split_x = bx + left_w

                # Fixed dark/black right status area
                draw_rounded_rect(bx, by, bw, bh, pill_r, (0.12, 0.12, 0.13, 0.98))

                # User-colored left label area (rounded left, flat right at split_x)
                left_col = rgb01(base_rgb, 0.98)
                if left_w > pill_r * 2.0:
                    draw_rounded_rect(bx, by, pill_r * 2.2, bh, pill_r, left_col)
                    draw_rounded_rect(bx + pill_r, by, left_w - pill_r, bh, 0, left_col)
                else:
                    draw_rounded_rect(bx, by, left_w, bh, pill_r, left_col)

                # Divider & outer border
                draw_lines([((split_x, by + 1.0), (split_x, by + bh - 1.0))],
                           (0.06, 0.06, 0.07, 0.95), width=1.0)
                draw_rounded_rect_outline(bx, by, bw, bh, pill_r, (0.48, 0.50, 0.54, 0.45), width=1.2)

                if self.editing_index != row_data["index"]:
                    if row_data.get("show_name", True) and row_data.get("name"):
                        left_txt = clip_text(row_data["name"], font_size, max(8.0, left_w - dpi(10, context)))
                        draw_text_vcenter(bx, by, bh, left_txt, font_size, (0.94, 0.95, 0.97, 0.98),
                                          align_center_width=left_w)
                    if not valid:
                        val_str = "!"
                        val_col = (0.95, 0.45, 0.45, 0.98)
                    elif is_on:
                        val_str = "ON"
                        val_col = (0.48, 0.95, 0.58, 1.0)
                    else:
                        val_str = "OFF"
                        val_col = (0.62, 0.65, 0.70, 0.95)
                    right_txt = clip_text(val_str, font_size, max(8.0, right_w - dpi(8, context)))
                    draw_text_vcenter(split_x, by, bh, right_txt, font_size, val_col,
                                      align_center_width=right_w)

            elif ctype == 'DROPDOWN':
                pill_r = min(dpi(6, context), bh * 0.42)
                right_w = min(bw * 0.48, max(dpi(54, context), bw * 0.38))
                left_w = max(8.0, bw - right_w)
                split_x = bx + left_w

                # Fixed dark/black right value area
                draw_rounded_rect(bx, by, bw, bh, pill_r, (0.12, 0.12, 0.13, 0.98))

                # User-colored left label area (rounded left, flat right at split_x)
                left_col = rgb01(base_rgb, 0.98)
                if left_w > pill_r * 2.0:
                    draw_rounded_rect(bx, by, pill_r * 2.2, bh, pill_r, left_col)
                    draw_rounded_rect(bx + pill_r, by, left_w - pill_r, bh, 0, left_col)
                else:
                    draw_rounded_rect(bx, by, left_w, bh, pill_r, left_col)

                # Crisp divider & outer border
                draw_lines([((split_x, by + 1.0), (split_x, by + bh - 1.0))],
                           (0.06, 0.06, 0.07, 0.95), width=1.0)
                draw_rounded_rect_outline(bx, by, bw, bh, pill_r, (0.48, 0.50, 0.54, 0.45), width=1.2)

                if self.editing_index != row_data["index"]:
                    if row_data.get("show_name", True) and row_data.get("name"):
                        left_txt = clip_text(row_data["name"], font_size, max(8.0, left_w - dpi(10, context)))
                        draw_text_vcenter(bx, by, bh, left_txt, font_size, (0.94, 0.95, 0.97, 0.98),
                                          align_center_width=left_w)
                    val_str = str(cstate.get("val_txt", "")) if valid else "!"
                    arrow_pad = min(dpi(22, context), right_w * 0.38)
                    right_txt = clip_text(val_str, font_size, max(8.0, right_w - arrow_pad - dpi(8, context)))
                    draw_text_vcenter(split_x + dpi(6, context), by, bh, right_txt, font_size,
                                      (0.95, 0.96, 0.98, 0.98))

                ax = bx + bw - min(dpi(11, context), right_w * 0.22)
                ay = by + bh * 0.5
                cw = min(dpi(4.6, context), bh * 0.19, right_w * 0.14)
                ch = cw * 0.58
                ct = max(1.5, cw * 0.36)
                iy = ay - ch + ct * 1.32
                chev_verts = [
                    (ax - cw, ay + ch), (ax - cw + ct, ay + ch), (ax, iy),
                    (ax - cw, ay + ch), (ax, iy), (ax, ay - ch),
                    (ax + cw - ct, ay + ch), (ax + cw, ay + ch), (ax, ay - ch),
                    (ax + cw - ct, ay + ch), (ax, ay - ch), (ax, iy),
                ]
                gpu.state.blend_set("ALPHA")
                UNIFORM_SHADER.bind()
                UNIFORM_SHADER.uniform_float("color", (0.86, 0.88, 0.92, 0.96))
                batch_for_shader(UNIFORM_SHADER, "TRIS", {"pos": chev_verts}).draw(UNIFORM_SHADER)

            elif ctype == 'TRIGGER':
                draw_rounded_rect(bx, by, bw, bh, radius, rgb01(base_rgb, 0.94))
                draw_rounded_rect_outline(bx, by, bw, bh, radius, (1.0, 0.85, 0.65, 0.92), width=1.4)
                if self.editing_index != row_data["index"]:
                    clipped = clip_text(label_text, font_size, max(8.0, bw - 8.0))
                    draw_text_vcenter(bx, by, bh, clipped, font_size, (1, 1, 1, 0.98), align_center_width=bw)

            if self.editing_index == row_data["index"]:
                self._draw_inline_rename_box(context, bx, by, bw, bh, pad_in)
            return

        shape = row_data.get("shape", 'SQUARE')
        color = rgb01(base_rgb, 0.95)
        angle = float(row_data.get('rotation_deg', 0.0))
        center = (bx + bw * 0.5, by + bh * 0.5)

        def tri_points(px, py, pw, ph):
            return (px + pw / 2.0, py + ph), (px, py), (px + pw, py)

        if shape == 'CIRCLE':
            cx, cy = bx + bw / 2.0, by + bh / 2.0
            r = min(bw, bh) / 2.0
            draw_circle(cx, cy, r, color)
            if row_data["active"]:
                draw_circle_outline(cx, cy, r + 2.0, (0.0, 0.0, 0.0, 0.55), width=3.5)
                draw_circle_outline(cx, cy, r, (1.0, 1.0, 1.0, 1.0), width=1.8)

        elif shape == 'TRIANGLE':
            p1, p2, p3 = tri_points(bx, by, bw, bh)
            if angle:
                p1, p2, p3 = (rotate_point(p, center, angle) for p in (p1, p2, p3))
            draw_triangle(p1, p2, p3, color)
            if row_data["active"]:
                pad = 2.0
                p1o, p2o, p3o = tri_points(bx - pad, by - pad, bw + 2 * pad, bh + 2 * pad)
                if angle:
                    p1o, p2o, p3o = (rotate_point(p, center, angle) for p in (p1o, p2o, p3o))
                draw_triangle_outline(p1o, p2o, p3o, (0.0, 0.0, 0.0, 0.55), width=3.5)
                draw_triangle_outline(p1, p2, p3, (1.0, 1.0, 1.0, 1.0), width=1.8)

        elif shape == 'STAR':
            draw_star(bx, by, bw, bh, color, degrees=angle)
            if row_data["active"]:
                pad = 2.5
                draw_star_outline(bx - pad, by - pad, bw + 2 * pad, bh + 2 * pad,
                                  (0.0, 0.0, 0.0, 0.55), width=3.5, degrees=angle)
                draw_star_outline(bx, by, bw, bh,
                                  (1.0, 1.0, 1.0, 1.0), width=1.8, degrees=angle)

        else:  # SQUARE
            if angle:
                draw_rotated_rounded_rect(bx, by, bw, bh, radius, color, angle)
                if row_data['active']:
                    draw_rotated_rounded_rect(bx - 2, by - 2, bw + 4, bh + 4,
                                              dpi(7, context), (0, 0, 0, 0.55), angle,
                                              outline=True, line_width=3.5)
                    draw_rotated_rounded_rect(bx, by, bw, bh, radius,
                                              (1, 1, 1, 1), angle,
                                              outline=True, line_width=1.8)
            else:
                draw_rounded_rect(bx, by, bw, bh, radius, color)
                if row_data["active"]:
                    draw_rounded_rect_outline(bx - 2.0, by - 2.0, bw + 4, bh + 4,
                                               dpi(7, context), (0.0, 0.0, 0.0, 0.55), width=3.5)
                    draw_rounded_rect_outline(bx, by, bw, bh, radius,
                                               (1.0, 1.0, 1.0, 1.0), width=1.8)

        if row_data.get("show_name") and row_data.get("name") and self.editing_index != row_data["index"]:
            font_size = max(7, int(min(bw, bh) * 0.28))
            label = clip_text(row_data["name"], font_size, max(4, bw - 6))
            blf.size(0, font_size)
            _lw, _ = blf.dimensions(0, label)
            _, _lh = blf.dimensions(0, "Hy")
            blf.color(0, 1, 1, 1, 0.95)
            if abs(angle) > 1e-6:
                offset_x, offset_y = rotate_point((_lw * .5, _lh * .5),
                                                  (0.0, 0.0), angle)
                origin_x = center[0] - offset_x
                origin_y = center[1] - offset_y
                blf.enable(0, blf.ROTATION)
                try:
                    blf.rotation(0, math.radians(angle))
                    blf.position(0, origin_x, origin_y, 0)
                    blf.draw(0, label)
                finally:
                    blf.rotation(0, 0.0)
                    blf.disable(0, blf.ROTATION)
            else:
                blf.position(0, bx + (bw - _lw) / 2.0, by + (bh - _lh) / 2.0, 0)
                blf.draw(0, label)

        if self.editing_index == row_data["index"]:
            self._draw_inline_rename_box(context, bx, by, bw, bh, pad_in)

    def _draw_inline_rename_box(self, context, bx, by, bw, bh, pad_in):
        font_size = max(7, int(min(bw, bh) * 0.28))
        nx, ny, nw, nh = bx + pad_in, by, bw - 2 * pad_in, bh
        box_x, box_y, box_w2, box_h2 = nx - 4, ny + 2, nw + 8, nh - 4
        draw_rounded_rect(box_x, box_y, box_w2, box_h2, dpi(4, context), (0.05, 0.05, 0.05, 0.95))
        draw_rounded_rect_outline(box_x, box_y, box_w2, box_h2, dpi(4, context),
                                   rgb01(ACCENT, 0.9), width=1.2)

        text = self.edit_text
        blf.size(0, font_size)
        _, text_h = blf.dimensions(0, "Hy")
        text_y = by + (bh - text_h) / 2.0
        text_x = bx + (bw - blf.dimensions(0, text)[0]) / 2.0
        if self.edit_select_start is not None and self.edit_select_start != self.edit_cursor:
            a, b = sorted((self.edit_select_start, self.edit_cursor))
            xa = text_x + blf.dimensions(0, text[:a])[0]
            xb = text_x + blf.dimensions(0, text[:b])[0]
            draw_rounded_rect(xa, text_y, max(2.0, xb - xa), text_h, 0, rgb01(ACCENT, 0.45))

        blf.color(0, 1, 1, 1, 1)
        blf.position(0, text_x, text_y, 0)
        blf.draw(0, text)

        if int(time.time() * 2) % 2 == 0:
            cxpos = text_x + blf.dimensions(0, text[:self.edit_cursor])[0]
            draw_rounded_rect(cxpos, text_y, max(1.0, dpi(1, context)), text_h, 0, (1, 1, 1, 0.9))

    def _rotate_handle_geom(self, context, rect, degrees):
        x, y, w, h = rect
        offset = dpi(25, context)
        anchor, knob = rotation_handle_points(
            x, y, w, h, degrees, offset=offset)
        list_x, list_y, list_w, list_h, _ = self._canvas_geom()
        margin = dpi(12, context)

        def inside(point):
            return (list_x + margin <= point[0] <= list_x + list_w - margin
                    and list_y + margin <= point[1] <= list_y + list_h - margin)

        if not inside(knob):
            anchor_alt, knob_alt = rotation_handle_points(
                x, y, w, h, degrees, offset=offset, side='BOTTOM')
            if inside(knob_alt):
                anchor, knob = anchor_alt, knob_alt
        return anchor, knob

    def _hit_rotation_handle(self, context, lx, ly, rect, degrees):
        if not self.edit_mode or self._rotating or self._grabbing or self._scaling or self.resizing_row_index is not None:
            return False
        _, (cx, cy) = self._rotate_handle_geom(context, rect, degrees)
        radius = dpi(11, context)
        return (lx - cx) ** 2 + (ly - cy) ** 2 <= radius * radius

    def _draw_rotation_handle(self, context, rx, ry, rw, rh, degrees):
        if (self._rotating or self._grabbing or self._scaling
                or self.dragging_row_index is not None
                or self.resizing_row_index is not None):
            return
        anchor, knob = self._rotate_handle_geom(context, (rx, ry, rw, rh), degrees)
        cx, cy = knob
        hot = self._hit_rotation_handle(context, self._mouse_x, self._mouse_y,
                                        (rx, ry, rw, rh), degrees)
        batch = batch_for_shader(UNIFORM_SHADER, 'LINES',
                                 {"pos": [anchor, knob]})
        UNIFORM_SHADER.bind()
        UNIFORM_SHADER.uniform_float('color', (0.65, 0.85, 1.0, 0.90))
        gpu.state.blend_set('ALPHA')
        gpu.state.line_width_set(1.3)
        batch.draw(UNIFORM_SHADER)
        gpu.state.line_width_set(1.0)
        gpu.state.blend_set('NONE')
        outer = dpi(8 if hot else 7, context)
        draw_circle(cx, cy, outer, (0.10, 0.13, 0.20, 0.98))
        draw_circle_outline(cx, cy, outer,
                            (0.40, 0.88, 1.0, 1.0) if hot else
                            (0.87, 0.91, 1.0, .98), width=1.4)
        glyph = dpi(3.8, context)
        draw_circle_outline(cx, cy, glyph, (0.94, 0.97, 1.0, .97), width=1.2)
        draw_triangle((cx + glyph + dpi(2.0, context), cy + dpi(1.1, context)),
                      (cx + glyph - dpi(1.3, context), cy + dpi(2.0, context)),
                      (cx + glyph, cy - dpi(1.4, context)),
                      (0.94, 0.97, 1.0, .97))

    def _corner_grip_rect(self, rx, ry, rw, rh, degrees, corner, context):
        sx = -1 if corner.endswith('L') else 1
        sy = 1 if corner.startswith('T') else -1
        center = (rx + rw * .5, ry + rh * .5)
        gx, gy = rotate_point((center[0] + sx * rw * .5,
                               center[1] + sy * rh * .5), center, degrees)
        size = min(dpi(23, context), max(dpi(15, context), min(rw, rh) * .42))
        return gx - size * .5, gy - size * .5, size, size

    def _draw_corner_handles(self, context, rx, ry, rw, rh, degrees,
                             *, selected, hovered):
        if self._rotating or self.dragging_row_index is not None:
            return
        corners = CORNERS if selected else ('BR',)
        for corner in corners:
            gx, gy, gw, gh = self._corner_grip_rect(
                rx, ry, rw, rh, degrees, corner, context)
            hot = self.point_in(self._mouse_x, self._mouse_y, (gx, gy, gw, gh))
            active = (self.resizing_row_index is not None
                      and getattr(self, '_resize_corner', None) == corner)
            cx, cy = gx + gw * .5, gy + gh * .5
            radius = dpi(6 if hot or active else 4.2, context)
            draw_circle(cx, cy, radius + dpi(2, context), (0.10, 0.12, 0.15, .95))
            draw_circle(cx, cy, radius, ((0.98, 0.79, 0.29, 1.0)
                                         if active else
                                         (0.44, 0.86, 1.0, 1.0) if hot else
                                         (0.94, 0.95, 0.99, .95)))
            if hot:
                draw_circle_outline(cx, cy, radius + dpi(3, context),
                                    (0.45, 0.85, 1.0, .65), width=1.0)

    def _hit_resize_handle(self, context, lx, ly, row_data, rect):
        if not self.edit_mode:
            return None
        rx, ry, rw, rh = rect
        ctype = row_data.get('control_type', 'SELECTION')
        angle = float(row_data.get('rotation_deg', 0.0)) if ctype == 'SELECTION' else 0.0
        corners = CORNERS if row_data['index'] in self.edit_selected else ('BR',)
        for corner in corners:
            if self.point_in(lx, ly, self._corner_grip_rect(
                    rx, ry, rw, rh, angle, corner, context)):
                return corner
        return None

    def _begin_corner_resize(self, context, row_data, corner, lx, ly):
        idx = row_data['index']
        self.resizing_row_index = idx
        self._resize_corner = corner
        ctype = row_data.get('control_type', 'SELECTION')
        self._resize_start_angle = float(row_data.get('rotation_deg', 0.0)) if ctype == 'SELECTION' else 0.0
        self._resize_orig_pos = tuple(map(float, self.effective_pos(row_data)))
        _, _, list_w, _, _ = self._canvas_geom()
        self._resize_orig_size = tuple(map(float,
            self.effective_box(list_w, row_data)))
        rows_by_idx = {r['index']: r for r in self.rows}
        group = _get_broadcast_group(self, idx)
        self._resize_group_orig = {}
        for g_idx in group:
            r = rows_by_idx.get(g_idx)
            if r is not None:
                gx, gy = self.effective_pos(r)
                gw, gh = self.effective_box(list_w, r)
                self._resize_group_orig[g_idx] = (float(gx), float(gy), float(gw), float(gh))
        self._resize_zoom = max(.001, self.canvas_zoom)
        self.drag_origin = (lx, ly)

    def _update_corner_resize(self, context, lx, ly, *, shift=False, ctrl=False, alt=False):
        idx = self.resizing_row_index
        if idx is None:
            return
        ox, oy = self._resize_orig_pos
        ow, oh = self._resize_orig_size
        min_sz = dpi(20, context)
        nx, ny, nw, nh = resize_rotated_box(
            ox, oy, ow, oh, self._resize_start_angle, self._resize_corner,
            lx - self.drag_origin[0], ly - self.drag_origin[1],
            zoom=self._resize_zoom, minimum=min_sz,
            keep_ratio=shift, from_center=alt, snap=(10.0 if ctrl else 0.0))
        dw = nw - ow
        dh = nh - oh
        group_orig = getattr(self, "_resize_group_orig", None) or {idx: (ox, oy, ow, oh)}
        for g_idx, (gox, goy, gow, goh) in group_orig.items():
            entry = get_layout_entry(context, g_idx)
            if entry is None:
                continue
            if g_idx == idx:
                entry.pos_x = nx
                entry.pos_y = ny
                entry.box_w, entry.box_h = nw, nh
            else:
                gnw = nw
                gnh = nh
                if alt:
                    gnx = gox - (gnw - gow) * 0.5
                    gny = goy - (gnh - goh) * 0.5
                else:
                    gnx = gox - (gnw - gow) if self._resize_corner.endswith('L') else gox
                    gny = goy - (gnh - goh) if self._resize_corner.startswith('T') else goy
                entry.pos_x = gnx
                entry.pos_y = gny
                entry.box_w, entry.box_h = gnw, gnh
        self.rebuild_rows(context)

    def _end_corner_resize(self, context, *, cancel=False):
        if self.resizing_row_index is None:
            return
        if cancel:
            group_orig = getattr(self, "_resize_group_orig", None)
            if group_orig:
                for g_idx, (gox, goy, gow, goh) in group_orig.items():
                    entry = get_layout_entry(context, g_idx)
                    if entry is not None:
                        entry.pos_x, entry.pos_y = gox, goy
                        entry.box_w, entry.box_h = gow, goh
            else:
                entry = get_layout_entry(context, self.resizing_row_index)
                if entry is not None:
                    entry.pos_x, entry.pos_y = self._resize_orig_pos
                    entry.box_w, entry.box_h = self._resize_orig_size
            self.rebuild_rows(context)
        if not cancel:
            mark_active_tab_dirty(context)
            _push_undo_step("FreePicker Resize")
        self._resize_group_orig = {}
        self.resizing_row_index = None

    def _draw_rotated_edit_outline(self, context, rx, ry, rw, rh, row_data):
        ctype = row_data.get('control_type', 'SELECTION')
        color = (0.35, 0.67, 1.0, 0.95)
        bx, by, bw, bh = self.row_rects(rx, ry, rw, rh)['box']
        if ctype != 'SELECTION':
            draw_rounded_rect_outline(bx - 1.5, by - 1.5, bw + 3.0, bh + 3.0,
                                      dpi(6, context), color, width=1.6)
            return
        angle = float(row_data.get('rotation_deg', 0.0))
        shape = row_data.get('shape', 'SQUARE')
        if shape == 'CIRCLE':
            draw_circle_outline(bx + bw * 0.5, by + bh * 0.5,
                                min(bw, bh) * 0.5, color, width=1.4)
        elif shape == 'TRIANGLE':
            cx, cy = bx + bw * 0.5, by + bh * 0.5
            verts = [(cx, by + bh), (bx, by), (bx + bw, by)]
            if angle:
                verts = [rotate_point(p, (cx, cy), angle) for p in verts]
            draw_triangle_outline(*verts, color, width=1.4)
        elif shape == 'STAR':
            draw_star_outline(bx, by, bw, bh, color, width=1.4, degrees=angle)
        else:
            draw_rotated_rounded_rect(bx, by, bw, bh, dpi(5, context),
                                      color, angle, outline=True, line_width=1.5)

    def row_rects(self, x, y, w, h=None):
        h = h if h is not None else self.row_h
        pad_in = 2
        box_rect = (x + pad_in, y + pad_in, max(4, w - 2 * pad_in), max(4, h - 2 * pad_in))
        return {
            "swatch": box_rect, "name": box_rect, "box": box_rect,
        }

    # -- hit testing & realtime control interaction ----------------------

    def point_in(self, px, py, rect):
        rx, ry, rw, rh = rect
        return rx <= px <= rx + rw and ry <= py <= ry + rh

    def _update_slider_from_mouse(self, context, idx, lx):
        row = next((r for r in self.rows if r["index"] == idx), None)
        entry = get_layout_entry(context, idx)
        if row is None or entry is None:
            return
        rx, _, rw, _ = self._row_screen_rect_now(row)
        bx, _, bw, _ = self.row_rects(rx, 0, rw, 10)["box"]
        if bw <= 1.0:
            return
        ctx = bpy.context
        track_pad = min(dpi(8, ctx), bw * 0.12)
        track_x = bx + track_pad
        track_w = max(8.0, bw - 2.0 * track_pad)
        ratio = max(0.0, min(1.0, (lx - track_x) / track_w))
        lo = float(entry.prop_min)
        hi = float(entry.prop_max)
        new_val = lo + ratio * (hi - lo)
        write_control_value(context, entry, new_val)
        self.rebuild_rows(context)
        _tag_all_areas(context)

    def _activate_control_click(self, context, row_data, lx):
        idx = row_data["index"]
        entry = get_layout_entry(context, idx)
        if entry is None:
            return
        ctype = entry.control_type
        if ctype == 'SLIDER':
            self._sliding_index = idx
            self._update_slider_from_mouse(context, idx, lx)
        elif ctype == 'TOGGLE':
            _, _, cur = resolve_control_target(context, entry)
            write_control_value(context, entry, not bool(cur))
            self.rebuild_rows(context)
            _tag_all_areas(context)
        elif ctype == 'TRIGGER':
            execute_trigger_operator(context, entry)
            self.rebuild_rows(context)
            _tag_all_areas(context)
        elif ctype == 'DROPDOWN':
            choices = parse_dropdown_items(entry.enum_items_json)
            if not choices:
                _, _, cur = resolve_control_target(context, entry)
                next_v = 0 if int(cur or 0) != 0 else 1
                write_control_value(context, entry, next_v)
                self.rebuild_rows(context)
                _tag_all_areas(context)
                return

            _, _, cur_val = resolve_control_target(context, entry)

            def draw_dropdown_menu(menu, _ctx):
                ml = menu.layout
                ml.label(text=entry.name)
                ml.separator()
                for item_val, item_label in choices:
                    is_cur = (item_val == cur_val or str(item_val) == str(cur_val))
                    op = ml.operator(
                        "freepicker.dropdown_choice",
                        text=item_label,
                        icon='CHECKMARK' if is_cur else 'NONE',
                    )
                    op.index = idx
                    op.value_json = json.dumps(item_val)

            context.window_manager.popup_menu(draw_dropdown_menu, title=entry.name)

    def _begin_shape_drag(self, context, row_index, mouse_x, mouse_y):
        rows = {row['index']: row for row in self.rows}
        _, _, list_width, _, _ = self._canvas_geom()
        drivers = set(self.edit_selected)
        moving, stationary = {}, {}
        for idx, row in rows.items():
            x, y = self.effective_pos(row)
            w, h = self.effective_box(list_width, row)
            box = (float(x), float(y), float(w), float(h))
            if idx in drivers:
                moving[idx] = box
            else:
                stationary[idx] = box
        self._drag_group_boxes = moving
        self._drag_static_boxes = stationary
        self._drag_group_orig = {idx: (box[0], box[1]) for idx, box in moving.items()}
        self._drag_axis_lock = None
        self._snap_guides = ()
        self._snap_mode = 'FREE'
        self._drag_has_moved = False
        self.drag_origin = (mouse_x, mouse_y)
        self.dragging_row_index = row_index

    def _update_shape_drag(self, context, mouse_x, mouse_y, shift, ctrl, alt):
        if not self._drag_group_boxes:
            return
        z = max(0.001, self.canvas_zoom)
        pixel_dx = mouse_x - self.drag_origin[0]
        pixel_dy = mouse_y - self.drag_origin[1]
        if not self._drag_has_moved:
            if max(abs(pixel_dx), abs(pixel_dy)) < dpi(3, context):
                return
            self._drag_has_moved = True
        dx = pixel_dx / z
        dy = (self.drag_origin[1] - mouse_y) / z

        if shift:
            if self._drag_axis_lock is None:
                if max(abs(dx), abs(dy)) >= self.drag_threshold / z:
                    self._drag_axis_lock = 'X' if abs(dx) >= abs(dy) else 'Y'
        else:
            self._drag_axis_lock = None

        mode = 'SMART' if ctrl else ('GRID' if alt else 'FREE')
        dx, dy, self._snap_guides = snap_translation(
            self._drag_group_boxes, self._drag_static_boxes, dx, dy,
            mode=mode, zoom=z, threshold_px=dpi(10, context),
            grid=10.0, lock_axis=self._drag_axis_lock)
        self._snap_mode = mode
        for idx, (x, y, _, _) in self._drag_group_boxes.items():
            entry = get_layout_entry(context, idx)
            if entry is not None:
                entry.pos_x = x + dx
                entry.pos_y = y + dy
        self.rebuild_rows(context)

    def _clear_shape_drag(self):
        self.dragging_row_index = None
        self._drag_group_orig = {}
        self._drag_group_boxes = {}
        self._drag_static_boxes = {}
        self._drag_axis_lock = None
        self._snap_guides = ()
        self._snap_mode = 'FREE'
        self._drag_has_moved = False
        self._pending_shift_row = None
        self._pending_shift_start = None

    def _begin_shape_rotation(self, context, mouse_x, mouse_y=0.0, *, via_handle=False):
        drivers = {idx for idx in self.edit_selected
                   if any(r['index'] == idx and r.get('control_type', 'SELECTION') == 'SELECTION'
                          for r in self.rows)}
        self._rotation_originals = capture_rotation_layout(context, self, drivers)
        self._rotate_active_index = (self.edit_active_index
                                     if self.edit_active_index in self._rotation_originals
                                     else min(self._rotation_originals, default=None))
        self._rotate_pivot_mode = getattr(getattr(context, "scene", None), "freepicker_pivot", "MEDIAN")
        self._rotating = bool(self._rotation_originals)
        self._rotate_mouse_x = mouse_x
        self._rotate_mouse_y = mouse_y
        self._rotate_input_mode = 'HANDLE' if via_handle else 'KEYBOARD'
        self._rotate_previous_mouse = (mouse_x, mouse_y)
        self._rotate_raw_delta = 0.0
        self._rotate_delta = 0.0

    def _update_shape_rotation(self, context, mouse_x, mouse_y=0.0,
                               shift=False, ctrl=False, alt=False):
        if not self._rotating:
            return
        base_pivot = getattr(getattr(context, "scene", None), "freepicker_pivot", "MEDIAN")
        self._rotate_pivot_mode = 'ACTIVE' if alt else base_pivot
        list_x, list_y, list_w, list_h, canvas_top = self._canvas_geom()
        pivot = group_rotation_pivot(self._rotation_originals,
                                     mode=self._rotate_pivot_mode,
                                     active_index=self._rotate_active_index,
                                     cursor_pos=self.cursor_2d)
        center_screen = (list_x + pivot[0] * self.canvas_zoom + self.pan_x,
                         canvas_top - pivot[1] * self.canvas_zoom + self.scroll_offset)
        current = (mouse_x, mouse_y)
        self._rotate_raw_delta += mouse_arc_delta(
            center_screen, self._rotate_previous_mouse, current)
        self._rotate_previous_mouse = current
        delta = self._rotate_raw_delta * (0.2 if shift else 1.0)
        if ctrl:
            delta = round(delta / 15.0) * 15.0
        self._rotate_delta = delta
        apply_rotation_layout(context, self._rotation_originals, delta,
                              mode=self._rotate_pivot_mode,
                              active_index=self._rotate_active_index,
                              cursor_pos=self.cursor_2d)
        self.rebuild_rows(context)

    def _end_shape_rotation(self, context, cancel=False):
        if not self._rotating:
            return
        if cancel:
            apply_rotation_layout(context, self._rotation_originals, 0)
        elif abs(self._rotate_delta) > 1e-6:
            mark_active_tab_dirty(context)
            _push_undo_step("FreePicker Rotate")
        self._rotating = False
        self._rotation_originals = {}
        self._rotate_active_index = None
        self._rotate_input_mode = 'KEYBOARD'
        self._rotate_raw_delta = 0.0
        self._rotate_delta = 0.0
        self.rebuild_rows(context)
        _tag_all_areas(context)

    def _begin_shape_scale(self, context, mouse_x, mouse_y):
        rows = {row['index']: row for row in self.rows}
        _, _, list_width, _, _ = self._canvas_geom()
        originals = {}
        for idx in sorted(self.edit_selected):
            row = rows.get(idx)
            if row is None:
                continue
            ox, oy = self.effective_pos(row)
            ow, oh = self.effective_box(list_width, row)
            originals[idx] = (float(ox), float(oy), float(ow), float(oh))
        if not originals:
            return
        pivot_mode = getattr(getattr(context, "scene", None), "freepicker_pivot", "MEDIAN")
        active_idx = (self.edit_active_index
                      if self.edit_active_index in originals
                      else min(originals))
        cx, cy = group_rotation_pivot(
            originals, mode=pivot_mode, active_index=active_idx, cursor_pos=self.cursor_2d
        )
        scx, scy = self._canvas_to_screen(cx, cy)
        dist = math.hypot(mouse_x - scx, mouse_y - scy)
        self._scale_originals = originals
        self._scale_center = (cx, cy)
        self._scale_start_dist = max(dpi(20, context), dist)
        self._scale_factor = 1.0
        self._scaling = True

    def _update_shape_scale(self, context, mouse_x, mouse_y, shift=False, ctrl=False):
        if not self._scaling or not self._scale_originals:
            return
        pivot_mode = getattr(getattr(context, "scene", None), "freepicker_pivot", "MEDIAN")
        cx, cy = self._scale_center
        scx, scy = self._canvas_to_screen(cx, cy)
        dist = math.hypot(mouse_x - scx, mouse_y - scy)
        factor = dist / max(1.0, self._scale_start_dist)
        if shift:
            factor = 1.0 + (factor - 1.0) * 0.25
        if ctrl:
            factor = max(0.1, round(factor * 10.0) / 10.0)
        factor = max(0.1, min(10.0, factor))
        self._scale_factor = factor
        for idx, (ox, oy, ow, oh) in self._scale_originals.items():
            entry = get_layout_entry(context, idx)
            if entry is None:
                continue
            nw = max(12.0, ow * factor)
            nh = max(12.0, oh * factor)
            ocx = ox + ow * 0.5
            ocy = oy + oh * 0.5
            if pivot_mode == 'INDIVIDUAL':
                ncx, ncy = ocx, ocy
            else:
                ncx = cx + (ocx - cx) * factor
                ncy = cy + (ocy - cy) * factor
            entry.pos_x = ncx - nw * 0.5
            entry.pos_y = ncy - nh * 0.5
            entry.box_w = nw
            entry.box_h = nh
        self.rebuild_rows(context)

    def _end_shape_scale(self, context, cancel=False):
        if not self._scaling:
            return
        if cancel:
            for idx, (ox, oy, ow, oh) in self._scale_originals.items():
                entry = get_layout_entry(context, idx)
                if entry is not None:
                    entry.pos_x = ox
                    entry.pos_y = oy
                    entry.box_w = ow
                    entry.box_h = oh
        elif abs(self._scale_factor - 1.0) > 1e-4:
            mark_active_tab_dirty(context)
            _push_undo_step("FreePicker Scale")
        self._scaling = False
        self._scale_originals = {}
        self._scale_factor = 1.0
        self.rebuild_rows(context)
        _tag_all_areas(context)

    def _row_screen_rect_now(self, row_data):
        list_x, list_y, list_w, list_h, canvas_top = self._canvas_geom()
        return self.row_screen_rect(list_x, canvas_top, list_w, row_data)

    @staticmethod
    def _normalize_rect(p1, p2):
        x = min(p1[0], p2[0])
        y = min(p1[1], p2[1])
        w = abs(p2[0] - p1[0])
        h = abs(p2[1] - p1[1])
        return (x, y, w, h)

    @staticmethod
    def _rects_intersect(a, b):
        ax, ay, aw, ah = a
        bx, by, bw, bh = b
        return ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by

    def hit_row_at(self, lx, ly, context=None):
        list_x, list_y, list_w, list_h, canvas_top = self._canvas_geom()
        if not (list_x <= lx <= list_x + list_w and list_y <= ly <= list_y + list_h):
            return None, None, None
        if context is not None and self.edit_mode:
            for row_data in reversed(self.rows):
                if row_data['index'] not in self.edit_selected:
                    continue
                if row_data.get('control_type', 'SELECTION') != 'SELECTION':
                    continue
                rect = self.row_screen_rect(list_x, canvas_top, list_w, row_data)
                if self._hit_rotation_handle(context, lx, ly, rect,
                                             float(row_data.get('rotation_deg', 0.0))):
                    return row_data, self.row_rects(*rect), rect
            for row_data in reversed(self.rows):
                rect = self.row_screen_rect(list_x, canvas_top, list_w, row_data)
                if self._hit_resize_handle(context, lx, ly, row_data, rect):
                    return row_data, self.row_rects(*rect), rect
        for row_data in reversed(self.rows):
            rx, ry, rw, rh = self.row_screen_rect(list_x, canvas_top, list_w, row_data)
            ctype = row_data.get('control_type', 'SELECTION')
            angle = row_data.get('rotation_deg', 0.0) if ctype == 'SELECTION' else 0.0
            hit = (inside_rotated_rect(lx, ly, rx, ry, rw, rh, angle)
                   if abs(angle) > 1e-8 else
                   rx <= lx <= rx + rw and ry <= ly <= ry + rh)
            if hit:
                rects = self.row_rects(rx, ry, rw, rh)
                return row_data, rects, (rx, ry, rw, rh)
        return None, None, None

    def _editing_row_rect(self, context):
        if self.editing_index is None:
            return None
        list_x, list_y, list_w, list_h, canvas_top = self._canvas_geom()
        row_data = next((r for r in self.rows if r["index"] == self.editing_index), None)
        if row_data is None:
            return None
        rx, ry, rw, rh = self.row_screen_rect(list_x, canvas_top, list_w, row_data)
        rects = self.row_rects(rx, ry, rw, rh)
        return rects["name"]

    def _edit_char_index(self, rect, mouse_x):
        font_size = max(7, int(min(rect[2], rect[3]) * 0.28))
        blf.size(0, font_size)
        text_x = rect[0] + (rect[2] - blf.dimensions(0, self.edit_text)[0]) / 2.0
        return char_index_at_x(self.edit_text, font_size, text_x, mouse_x)

    def confirm_edit(self, context):
        if self.editing_index is None:
            return
        i = self.editing_index
        new_name = self.edit_text.strip()
        entry = get_layout_entry(context, i)
        if entry is not None:
            if new_name:
                entry.name = new_name
                entry.show_name = True
            else:
                entry.show_name = False
        self.editing_index = None
        self.edit_text = ""
        self.edit_cursor = 0
        self.edit_select_start = None
        self.edit_dragging_select = False
        self.rebuild_rows(context)

    def delete_selection(self):
        if self.edit_select_start is None or self.edit_select_start == self.edit_cursor:
            return False
        a, b = sorted((self.edit_select_start, self.edit_cursor))
        self.edit_text = self.edit_text[:a] + self.edit_text[b:]
        self.edit_cursor = a
        self.edit_select_start = None
        return True

    def cancel_edit(self):
        self.editing_index = None
        self.edit_text = ""
        self.edit_cursor = 0
        self.edit_select_start = None
        self.edit_dragging_select = False

    def finish(self, context):
        _active_windows.discard(getattr(self, "_win_ptr", None))
        _picker_win_ptrs.discard(getattr(self, "_win_ptr", None))
        if not getattr(self, "_is_secondary", False):
            FREEPICKER_OT_floating_panel._is_open = False
            if _active_panel.get("instance") is self:
                _active_panel["instance"] = None
            try:
                context.window_manager.event_timer_remove(self._timer)
            except Exception:
                pass
        _tag_all_areas(context)
        return {'FINISHED'}

    # -- modal -------------------------------------------------------------

    def modal(self, context, event):
        try:
            return self._modal_impl(context, event)
        except Exception as exc:
            print("FreePicker: modal error, closing controller cleanly:", exc)
            try:
                return self.finish(context)
            except Exception:
                reset_floating_panel_state()
                return {'CANCELLED'}

    def _modal_impl(self, context, event):
        win = context.window
        if not win or win.as_pointer() != self._win_ptr or self._win_ptr not in _active_windows:
            return self.finish(context)

        primary = _active_panel.get("instance")
        if primary is None:
            return self.finish(context)
        if primary is not self:
            try:
                return primary._handle_window_event(context, event, win)
            except ReferenceError:
                _active_panel["instance"] = None
                return self.finish(context)

        return self._handle_window_event(context, event, win)

    def _handle_window_event(self, context, event, win):
        if self.closed:
            return self.finish(context)

        if win.as_pointer() in _picker_win_ptrs:
            record_active_picker_window_rect()

        # Pass through events over N-Panel (UI), Left Toolbox (TOOLS), or Header
        # unless an active canvas drag/resize/rotate/pan/marquee/slider is in progress
        active_interaction = (
            self.dragging_row_index is not None
            or self.resizing_row_index is not None
            or self._rotating
            or self._grabbing
            or self._scaling
            or self.panning
            or self.marquee_start is not None
            or self._sliding_index is not None
            or self._pending_shift_row is not None
        )
        if not active_interaction and _point_in_ui_or_header_region(win, event.mouse_x, event.mouse_y):
            if event.type == 'TIMER' and self._sliding_index is None:
                self.rebuild_rows(context)
            elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                self._sliding_index = None
            return {'PASS_THROUGH'}

        area, region = _find_freepicker_region(win, event.mouse_x, event.mouse_y)
        if area is None or region is None:
            if event.type == 'TIMER':
                if not _has_freepicker_editor(win):
                    return self.finish(context)
                self.rebuild_rows(context)
            return {'PASS_THROUGH'}

        self._sync_region_bounds(context, region, area=area)
        lx = event.mouse_x - region.x
        ly = event.mouse_y - region.y
        inside_region = (0 <= lx <= region.width and 0 <= ly <= region.height)

        if inside_region:
            self._mouse_x, self._mouse_y = lx, ly
        elif not (self.dragging_row_index is not None or self.resizing_row_index is not None
                  or self._rotating or self._grabbing or self._scaling or self.panning or self.marquee_start is not None
                  or self._sliding_index is not None):
            self._mouse_x, self._mouse_y = -100000.0, -100000.0

        area.tag_redraw()

        # Cursor feedback
        if inside_region or self.dragging_row_index is not None or self.resizing_row_index is not None or self._rotating or self._grabbing or self._scaling or self._sliding_index is not None:
            cursor = 'DEFAULT'
            if self._sliding_index is not None:
                cursor = 'MOVE_X'
            elif (self.edit_mode and not self._rotating and not self._grabbing and not self._scaling and
                    self.resizing_row_index is None and self.dragging_row_index is None and inside_region):
                row, _, rect = self.hit_row_at(lx, ly, context)
                if (row is not None and row.get('control_type', 'SELECTION') == 'SELECTION'
                        and row['index'] in self.edit_selected
                        and self._hit_rotation_handle(context, lx, ly, rect,
                                                      float(row.get('rotation_deg', 0.0)))):
                    cursor = 'CROSSHAIR'
                elif row is not None and self._hit_resize_handle(context, lx, ly, row, rect):
                    cursor = 'SCROLL_XY'
            elif not self.edit_mode and inside_region:
                row, _, _ = self.hit_row_at(lx, ly, context)
                if row is not None and row.get('control_type') == 'SLIDER':
                    cursor = 'MOVE_X'
            win.cursor_set(cursor)

        if self._rotating:
            if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
                self._end_shape_rotation(context, cancel=True)
                return {'RUNNING_MODAL'}
            if (self._rotate_input_mode == 'HANDLE'
                    and event.type == 'LEFTMOUSE' and event.value == 'RELEASE'):
                self._end_shape_rotation(context, cancel=False)
                return {'RUNNING_MODAL'}
            if (self._rotate_input_mode == 'KEYBOARD'
                    and event.type in {'RET', 'NUMPAD_ENTER', 'LEFTMOUSE'}
                    and event.value == 'PRESS'):
                self._end_shape_rotation(context, cancel=False)
                return {'RUNNING_MODAL'}
            if event.type == 'MOUSEMOVE' or (
                event.type in {'LEFT_CTRL', 'RIGHT_CTRL', 'LEFT_SHIFT', 'RIGHT_SHIFT',
                               'LEFT_ALT', 'RIGHT_ALT'}
                and event.value in {'PRESS', 'RELEASE'}
            ):
                self._update_shape_rotation(context, lx, ly, shift=event.shift,
                                            ctrl=event.ctrl, alt=event.alt)
                return {'RUNNING_MODAL'}
            return {'RUNNING_MODAL'}

        if self._grabbing:
            if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
                for idx, (px, py) in self._drag_group_orig.items():
                    entry = get_layout_entry(context, idx)
                    if entry is not None:
                        entry.pos_x, entry.pos_y = px, py
                self.rebuild_rows(context)
                self._clear_shape_drag()
                self._grabbing = False
                return {'RUNNING_MODAL'}
            if (event.type in {'RET', 'NUMPAD_ENTER', 'LEFTMOUSE'}
                    and event.value == 'PRESS'):
                if self._drag_has_moved:
                    mark_active_tab_dirty(context)
                    _push_undo_step("FreePicker Move")
                self._clear_shape_drag()
                self._grabbing = False
                return {'RUNNING_MODAL'}
            if event.type == 'MOUSEMOVE' or (
                event.type in {'LEFT_CTRL', 'RIGHT_CTRL', 'LEFT_SHIFT', 'RIGHT_SHIFT',
                               'LEFT_ALT', 'RIGHT_ALT'}
                and event.value in {'PRESS', 'RELEASE'}
            ):
                self._update_shape_drag(context, lx, ly, event.shift, event.ctrl, event.alt)
                return {'RUNNING_MODAL'}
            return {'RUNNING_MODAL'}

        if self._scaling:
            if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
                self._end_shape_scale(context, cancel=True)
                return {'RUNNING_MODAL'}
            if (event.type in {'RET', 'NUMPAD_ENTER', 'LEFTMOUSE'}
                    and event.value == 'PRESS'):
                self._end_shape_scale(context, cancel=False)
                return {'RUNNING_MODAL'}
            if event.type == 'MOUSEMOVE' or (
                event.type in {'LEFT_CTRL', 'RIGHT_CTRL', 'LEFT_SHIFT', 'RIGHT_SHIFT'}
                and event.value in {'PRESS', 'RELEASE'}
            ):
                self._update_shape_scale(context, lx, ly, shift=event.shift, ctrl=event.ctrl)
                return {'RUNNING_MODAL'}
            return {'RUNNING_MODAL'}

        if event.type == 'ESC' and event.value == 'PRESS':
            if self.resizing_row_index is not None:
                self._end_corner_resize(context, cancel=True)
                return {'RUNNING_MODAL'}
            if self.dragging_row_index is not None:
                for idx, (px, py) in self._drag_group_orig.items():
                    entry = get_layout_entry(context, idx)
                    if entry is not None:
                        entry.pos_x, entry.pos_y = px, py
                self.rebuild_rows(context)
                self._clear_shape_drag()
                return {'RUNNING_MODAL'}

        if event.type == 'TIMER':
            if self._sliding_index is None:
                self.rebuild_rows(context)
            return {'RUNNING_MODAL'}

        if self.editing_index is not None:
            if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
                rect = self._editing_row_rect(context)
                box_hit = rect is not None and self.point_in(
                    lx, ly, (rect[0] - 6, rect[1], rect[2] + 12, rect[3]))
                if box_hit:
                    idx = self._edit_char_index(rect, lx)
                    self.edit_cursor = idx
                    self.edit_select_start = idx
                    self.edit_dragging_select = True
                else:
                    self.confirm_edit(context)
                return {'RUNNING_MODAL'}
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                self.edit_dragging_select = False
                return {'RUNNING_MODAL'}
            if event.type == 'MOUSEMOVE' and self.edit_dragging_select:
                rect = self._editing_row_rect(context)
                if rect:
                    self.edit_cursor = self._edit_char_index(rect, lx)
                return {'RUNNING_MODAL'}

            if event.type == 'LEFT_ARROW' and event.value == 'PRESS':
                if event.shift:
                    if self.edit_select_start is None:
                        self.edit_select_start = self.edit_cursor
                    self.edit_cursor = max(0, self.edit_cursor - 1)
                else:
                    if self.edit_select_start is not None and self.edit_select_start != self.edit_cursor:
                        self.edit_cursor = min(self.edit_select_start, self.edit_cursor)
                    else:
                        self.edit_cursor = max(0, self.edit_cursor - 1)
                    self.edit_select_start = None
                return {'RUNNING_MODAL'}
            if event.type == 'RIGHT_ARROW' and event.value == 'PRESS':
                if event.shift:
                    if self.edit_select_start is None:
                        self.edit_select_start = self.edit_cursor
                    self.edit_cursor = min(len(self.edit_text), self.edit_cursor + 1)
                else:
                    if self.edit_select_start is not None and self.edit_select_start != self.edit_cursor:
                        self.edit_cursor = max(self.edit_select_start, self.edit_cursor)
                    else:
                        self.edit_cursor = min(len(self.edit_text), self.edit_cursor + 1)
                    self.edit_select_start = None
                return {'RUNNING_MODAL'}
            if event.type == 'HOME' and event.value == 'PRESS':
                if event.shift and self.edit_select_start is None:
                    self.edit_select_start = self.edit_cursor
                elif not event.shift:
                    self.edit_select_start = None
                self.edit_cursor = 0
                return {'RUNNING_MODAL'}
            if event.type == 'END' and event.value == 'PRESS':
                if event.shift and self.edit_select_start is None:
                    self.edit_select_start = self.edit_cursor
                elif not event.shift:
                    self.edit_select_start = None
                self.edit_cursor = len(self.edit_text)
                return {'RUNNING_MODAL'}

            if event.type == 'DEL' and event.value == 'PRESS':
                if not self.delete_selection() and self.edit_cursor < len(self.edit_text):
                    self.edit_text = self.edit_text[:self.edit_cursor] + self.edit_text[self.edit_cursor + 1:]
                return {'RUNNING_MODAL'}
            if event.type == 'BACK_SPACE' and event.value == 'PRESS':
                if not self.delete_selection() and self.edit_cursor > 0:
                    self.edit_text = self.edit_text[:self.edit_cursor - 1] + self.edit_text[self.edit_cursor:]
                    self.edit_cursor -= 1
                return {'RUNNING_MODAL'}
            if event.type in {'RET', 'NUMPAD_ENTER'} and event.value == 'PRESS':
                self.confirm_edit(context)
                return {'RUNNING_MODAL'}
            if event.type == 'ESC' and event.value == 'PRESS':
                self.cancel_edit()
                return {'RUNNING_MODAL'}
            if event.type == 'A' and event.value == 'PRESS' and event.ctrl:
                self.edit_select_start = 0
                self.edit_cursor = len(self.edit_text)
                return {'RUNNING_MODAL'}
            if event.value == 'PRESS' and event.unicode and event.unicode.isprintable() \
                    and not event.ctrl and not event.oskey:
                self.delete_selection()
                self.edit_text = self.edit_text[:self.edit_cursor] + event.unicode + self.edit_text[self.edit_cursor:]
                self.edit_cursor += 1
                return {'RUNNING_MODAL'}
            if event.type == 'TEXTINPUT':
                if event.unicode and event.unicode.isprintable():
                    self.delete_selection()
                    self.edit_text = self.edit_text[:self.edit_cursor] + event.unicode + self.edit_text[self.edit_cursor:]
                    self.edit_cursor += 1
                return {'RUNNING_MODAL'}
            return {'RUNNING_MODAL'}

        # Keyboard shortcuts inside FreePicker region:
        if inside_region and event.value == 'PRESS':
            if event.type == 'HOME' and not event.ctrl and not event.alt:
                self.reset_view(context)
                return {'RUNNING_MODAL'}
            if event.type == 'A' and event.shift and not event.ctrl and not event.alt:
                return {'RUNNING_MODAL'}

        if (self.edit_mode and inside_region and self.edit_selected
                and event.type == 'G' and event.value == 'PRESS'
                and not event.ctrl and not event.alt and not event.shift and not event.oskey
                and self.dragging_row_index is None
                and self.resizing_row_index is None
                and not self._rotating and not self._grabbing and not self._scaling):
            idx = (self.edit_active_index
                   if self.edit_active_index in self.edit_selected
                   else min(self.edit_selected))
            self._begin_shape_drag(context, idx, lx, ly)
            self._drag_has_moved = True
            self._grabbing = True
            return {'RUNNING_MODAL'}

        if (self.edit_mode and inside_region and self.edit_selected
                and event.type == 'R' and event.value == 'PRESS'
                and not event.ctrl and not event.alt and not event.shift and not event.oskey
                and self.dragging_row_index is None
                and self.resizing_row_index is None
                and not self._rotating and not self._grabbing and not self._scaling):
            self._begin_shape_rotation(context, lx, ly)
            if self._rotating:
                return {'RUNNING_MODAL'}

        if (self.edit_mode and inside_region and self.edit_selected
                and event.type == 'S' and event.value == 'PRESS'
                and not event.ctrl and not event.alt and not event.shift and not event.oskey
                and self.dragging_row_index is None
                and self.resizing_row_index is None
                and not self._rotating and not self._grabbing and not self._scaling):
            self._begin_shape_scale(context, lx, ly)
            if self._scaling:
                return {'RUNNING_MODAL'}

        if (self.edit_mode and inside_region and event.type == 'D'
                and event.value == 'PRESS' and event.shift
                and not event.ctrl and not event.alt
                and self.edit_selected):
            idx = min(self.edit_selected)
            bpy.ops.freepicker.duplicate_set(index=idx)
            return {'RUNNING_MODAL'}

        if (self.edit_mode and inside_region and self.edit_selected
                and event.type in {'X', 'DEL', 'BACK_SPACE'} and event.value == 'PRESS'
                and not event.ctrl and not event.alt and not event.shift and not event.oskey
                and self.dragging_row_index is None
                and self.resizing_row_index is None
                and not self._rotating and not self._grabbing and not self._scaling):
            idx = (self.edit_active_index
                   if self.edit_active_index in self.edit_selected
                   else min(self.edit_selected))
            bpy.ops.freepicker.remove_set('EXEC_DEFAULT', True, index=idx)
            self.edit_active_index = None
            return {'RUNNING_MODAL'}

        if (event.type in {'LEFT_CTRL', 'RIGHT_CTRL', 'LEFT_SHIFT',
                            'RIGHT_SHIFT', 'LEFT_ALT', 'RIGHT_ALT'}
                and event.value in {'PRESS', 'RELEASE'}):
            if self.dragging_row_index is not None:
                self._update_shape_drag(context, lx, ly, event.shift, event.ctrl, event.alt)
                return {'RUNNING_MODAL'}
            if self.resizing_row_index is not None:
                self._update_corner_resize(context, lx, ly, shift=event.shift,
                                           ctrl=event.ctrl, alt=event.alt)
                return {'RUNNING_MODAL'}

        if event.type == 'MOUSEMOVE':
            if self._sliding_index is not None:
                self._update_slider_from_mouse(context, self._sliding_index, lx)
                return {'RUNNING_MODAL'}
            if self.panning:
                dx = lx - self.pan_origin[0]
                dy = ly - self.pan_origin[1]
                self.pan_x = self._pan_orig[0] + dx
                self.scroll_offset = self._pan_orig[1] + dy
                return {'RUNNING_MODAL'}
            if self.marquee_start is not None:
                dx = lx - self.marquee_start[0]
                dy = ly - self.marquee_start[1]
                if not self.marquee_dragging and (abs(dx) > self.drag_threshold or abs(dy) > self.drag_threshold):
                    self.marquee_dragging = True
                if self.marquee_dragging:
                    self.marquee_end = (lx, ly)
                return {'RUNNING_MODAL'}
            if self._pending_shift_row is not None:
                px, py = self._pending_shift_start
                if max(abs(lx - px), abs(ly - py)) >= self.drag_threshold:
                    idx = self._pending_shift_row
                    self._pending_shift_row = None
                    self._pending_shift_start = None
                    if idx not in self.edit_selected:
                        self.edit_selected = {idx}
                    self._begin_shape_drag(context, idx, px, py)
                    self._update_shape_drag(context, lx, ly, event.shift, event.ctrl, event.alt)
                return {'RUNNING_MODAL'}
            if self.dragging_row_index is not None:
                self._update_shape_drag(context, lx, ly, event.shift, event.ctrl, event.alt)
                return {'RUNNING_MODAL'}
            if self.resizing_row_index is not None:
                self._update_corner_resize(context, lx, ly, shift=event.shift,
                                           ctrl=event.ctrl, alt=event.alt)
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}

        if event.type == 'MIDDLEMOUSE' and event.value == 'PRESS':
            if inside_region:
                self.panning = True
                self.pan_origin = (lx, ly)
                self._pan_orig = (self.pan_x, self.scroll_offset)
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}

        if event.type == 'MIDDLEMOUSE' and event.value == 'RELEASE':
            if self.panning:
                self.panning = False
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}

        if event.type == 'RIGHTMOUSE' and event.value == 'PRESS':
            if inside_region:
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}

        if event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            if inside_region:
                list_x, list_y, list_w, list_h, canvas_top = self._canvas_geom()
                if list_x <= lx <= list_x + list_w and list_y <= ly <= list_y + list_h:
                    old_zoom = self.canvas_zoom
                    factor = 1.12 if event.type == 'WHEELUPMOUSE' else (1.0 / 1.12)
                    new_zoom = max(self.zoom_min, min(self.zoom_max, old_zoom * factor))
                    if new_zoom != old_zoom:
                        rel_y = (canvas_top + self.scroll_offset) - ly
                        rel_y_new = rel_y * (new_zoom / old_zoom)
                        self.scroll_offset = (ly + rel_y_new) - canvas_top
                        rel_x = lx - (list_x + self.pan_x)
                        rel_x_new = rel_x * (new_zoom / old_zoom)
                        self.pan_x = lx - rel_x_new - list_x
                        self.canvas_zoom = new_zoom
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if not inside_region:
                return {'PASS_THROUGH'}

            rects = self._ui_rects(context)

            # Chrome-style Tab Bar clicks
            tab_rects, plus_rect, _ = self._tab_bar_rects(context)
            if self.point_in(lx, ly, plus_rect):
                create_new_tab(context, name="", panel=self, switch=True)
                _tag_all_areas(context)
                return {'RUNNING_MODAL'}
            for tr in tab_rects:
                if tr["close_rect"] is not None and self.point_in(lx, ly, tr["close_rect"]):
                    self._pending_tab_close = tr["index"]
                    return {'RUNNING_MODAL'}
                if self.point_in(lx, ly, tr["rect"]):
                    switch_to_tab(context, tr["index"], panel=self)
                    _tag_all_areas(context)
                    return {'RUNNING_MODAL'}

            row_data, _, row_rect = self.hit_row_at(lx, ly, context)

            if self.edit_mode:
                if row_data is not None:
                    i = row_data["index"]
                    ctype = row_data.get('control_type', 'SELECTION')
                    if (i in self.edit_selected and ctype == 'SELECTION' and
                            self._hit_rotation_handle(context, lx, ly, row_rect,
                                                      float(row_data.get('rotation_deg', 0.0)))):
                        self.edit_active_index = i
                        self._begin_shape_rotation(context, lx, ly, via_handle=True)
                        return {'RUNNING_MODAL'}
                    handle = self._hit_resize_handle(context, lx, ly, row_data, row_rect)
                    if handle:
                        self.edit_active_index = i
                        self._begin_corner_resize(context, row_data, handle, lx, ly)
                        return {'RUNNING_MODAL'}
                    now = time.time()
                    last = self._last_click_time.get(i, 0.0)
                    self._last_click_time[i] = now
                    if now - last < DOUBLE_CLICK_THRESHOLD:
                        self._last_click_time.pop(i, None)
                        self.editing_index = i
                        _entry = get_layout_entry(context, i)
                        self.edit_text = _entry.name if (_entry is not None and (_entry.show_name or _entry.control_type != 'SELECTION')) else ""
                        self.edit_cursor = len(self.edit_text)
                        self.edit_select_start = None
                        self.edit_dragging_select = False
                        return {'RUNNING_MODAL'}

                    if event.shift:
                        self._pending_shift_row = i
                        self._pending_shift_start = (lx, ly)
                        return {'RUNNING_MODAL'}

                    if i not in self.edit_selected:
                        self.edit_selected = {i}
                    self.edit_active_index = i
                    self._begin_shape_drag(context, i, lx, ly)
                    return {'RUNNING_MODAL'}

                # Clicked empty canvas in Edit Mode
                list_x, list_y, list_w, list_h, _ = self._canvas_geom()
                if list_x <= lx <= list_x + list_w and list_y <= ly <= list_y + list_h:
                    if self.active_tool == 'CURSOR':
                        cx, cy = self._screen_to_canvas(lx, ly)
                        self.cursor_2d = (cx, cy)
                        if not event.shift:
                            self.edit_selected = set()
                            self.edit_active_index = None
                        return {'RUNNING_MODAL'}
                    else:
                        self.marquee_start = (lx, ly)
                        self.marquee_end = (lx, ly)
                        self.marquee_dragging = False
                        self.marquee_press_row = None
                        self.marquee_shift = event.shift
                        return {'RUNNING_MODAL'}

            else:
                # Normal Mode (Locked)
                if row_data is not None and row_data.get('control_type', 'SELECTION') != 'SELECTION':
                    if row_data.get('control_type') == 'DROPDOWN':
                        self._pending_dropdown_row = row_data
                    else:
                        self._activate_control_click(context, row_data, lx)
                    return {'RUNNING_MODAL'}

                list_x, list_y, list_w, list_h, _ = self._canvas_geom()
                if list_x <= lx <= list_x + list_w and list_y <= ly <= list_y + list_h:
                    self.marquee_start = (lx, ly)
                    self.marquee_end = (lx, ly)
                    self.marquee_dragging = False
                    self.marquee_press_row = row_data["index"] if row_data is not None else None
                    self.marquee_shift = event.shift
                    return {'RUNNING_MODAL'}

        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            if getattr(self, "_pending_tab_close", None) is not None:
                tab_idx = self._pending_tab_close
                self._pending_tab_close = None
                tab_rects, _, _ = self._tab_bar_rects(context)
                for tr in tab_rects:
                    if (tr["index"] == tab_idx and tr["close_rect"] is not None
                            and self.point_in(lx, ly, tr["close_rect"])):
                        bpy.ops.freepicker.tab_close('INVOKE_DEFAULT', index=tab_idx)
                        _tag_all_areas(context)
                        break
                return {'RUNNING_MODAL'}
            if getattr(self, "_pending_dropdown_row", None) is not None:
                dd_row = self._pending_dropdown_row
                self._pending_dropdown_row = None
                hit_row, _, _ = self.hit_row_at(lx, ly, context)
                if hit_row is not None and hit_row.get("index") == dd_row.get("index"):
                    self._activate_control_click(context, dd_row, lx)
                return {'RUNNING_MODAL'}
            if self._sliding_index is not None:
                self._sliding_index = None
                _tag_all_areas(context)
                return {'RUNNING_MODAL'}
            if self._pending_shift_row is not None:
                idx = self._pending_shift_row
                self._pending_shift_row = None
                self._pending_shift_start = None
                if idx in self.edit_selected:
                    self.edit_selected.discard(idx)
                    if self.edit_active_index == idx:
                        self.edit_active_index = min(self.edit_selected, default=None)
                else:
                    self.edit_selected.add(idx)
                    self.edit_active_index = idx
                return {'RUNNING_MODAL'}
            if self.marquee_start is not None:
                if self.edit_mode:
                    if self.marquee_dragging:
                        rect = self._normalize_rect(self.marquee_start, self.marquee_end)
                        hits = {row["index"] for row in self.rows
                                if self._rects_intersect(self._row_screen_rect_now(row), rect)}
                        if self.marquee_shift:
                            self.edit_selected |= hits
                        else:
                            self.edit_selected = hits
                        if self.edit_active_index not in self.edit_selected:
                            self.edit_active_index = min(self.edit_selected, default=None)
                    elif not self.marquee_shift:
                        self.edit_selected = set()
                        self.edit_active_index = None
                else:
                    if self.marquee_dragging:
                        rect = self._normalize_rect(self.marquee_start, self.marquee_end)
                        hits = [row["index"] for row in self.rows
                                if row.get("control_type", 'SELECTION') == 'SELECTION'
                                and self._rects_intersect(self._row_screen_rect_now(row), rect)]
                        apply_picker_selection(context, hits, extend=self.marquee_shift)
                        self.rebuild_rows(context)
                    else:
                        if self.marquee_press_row is not None:
                            apply_picker_selection(context, [self.marquee_press_row], extend=self.marquee_shift)
                            self.rebuild_rows(context)
                        elif not self.marquee_shift:
                            apply_picker_selection(context, [], extend=False)
                            self.rebuild_rows(context)
                self.marquee_start = None
                self.marquee_end = None
                self.marquee_dragging = False
                self.marquee_press_row = None
                return {'RUNNING_MODAL'}
            if self.resizing_row_index is not None:
                self._end_corner_resize(context)
                return {'RUNNING_MODAL'}
            if self.dragging_row_index is not None:
                if getattr(self, '_drag_has_moved', False):
                    mark_active_tab_dirty(context)
                    _push_undo_step("FreePicker Move")
                self._clear_shape_drag()
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}

        return {'PASS_THROUGH'}
