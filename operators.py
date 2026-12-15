"""FreePicker operators, N-Panel sidebar, Left Toolbox (T), control binder, batch generator, non-overlapping alignment, and compact context menu."""
import bpy
import json
import os
import re
import shutil
from bpy_extras.io_utils import ExportHelper, ImportHelper
from .core import *

NEW_BUTTON_SIZE = 46.0


def _popup_warning(op, context, message):
    op.report({'WARNING'}, message)

    def draw(self, _context):
        self.layout.label(text=message)

    context.window_manager.popup_menu(draw, title="FreePicker", icon='ERROR')


def _redraw_all_screens(context):
    wm = getattr(context, "window_manager", None) or getattr(bpy.context, "window_manager", None)
    if wm is not None:
        for win in wm.windows:
            if win.screen is not None:
                for a in win.screen.areas:
                    a.tag_redraw()


def _resolve_target_context(context):
    """Resolve active object and effective mode ('POSE' or 'OBJECT') even when
    invoked from a separate FreePicker editor window or N-Panel region."""
    obj = getattr(context, "object", None) or getattr(context, "active_object", None)
    if obj is None and getattr(context, "view_layer", None) is not None:
        obj = context.view_layer.objects.active

    mode = getattr(context, "mode", 'OBJECT')
    if obj is not None and obj.type == 'ARMATURE' and obj.mode == 'POSE':
        mode = 'POSE'
    elif mode not in {'POSE', 'OBJECT'}:
        mode = 'OBJECT'

    return mode, obj


def _get_selected_pose_bones(context, arm):
    bones = list(getattr(context, "selected_pose_bones", None) or [])
    if not bones and arm is not None and arm.type == 'ARMATURE':
        bones = [pb for pb in arm.pose.bones if pb.select]
    return bones


def _get_selected_objects(context):
    objs = list(getattr(context, "selected_objects", None) or [])
    if not objs and getattr(context, "view_layer", None) is not None:
        objs = [o for o in context.view_layer.objects if o.select_get()]
    return objs


_ADD_REFUSED_MSG = (
    "Blender refused to add buttons to this rig because it's linked from "
    "another file. Make it a Library Override (Object > Library Override > "
    "Make), or set the picker up in the rig's own file."
)


def _linked_data_message(obj):
    return None


class FREEPICKER_OT_toggle_edit_mode(bpy.types.Operator):
    """Switch between Edit Mode and Normal Mode"""
    bl_idname = "freepicker.toggle_edit_mode"
    bl_label = "Toggle Edit Mode"

    def execute(self, context):
        panel = _active_panel.get("instance")
        if panel is None:
            return {'CANCELLED'}
        try:
            panel.edit_mode = not panel.edit_mode
            panel._clear_shape_drag()
            panel._sliding_index = None
            if panel.edit_mode:
                apply_picker_selection(context, [], extend=False)
            panel.rebuild_rows(context)
        except ReferenceError:
            _active_panel["instance"] = None
            return {'CANCELLED'}
        _redraw_all_screens(context)
        return {'FINISHED'}


class FREEPICKER_OT_set_tool(bpy.types.Operator):
    """Switch active canvas tool between Select Box and 2D Cursor"""
    bl_idname = "freepicker.set_tool"
    bl_label = "Set Canvas Tool"

    tool: bpy.props.EnumProperty(
        items=(
            ('BOX', "Select Box", "Select Box tool"),
            ('CURSOR', "2D Cursor", "2D Cursor spawn tool"),
        ),
        default='BOX',
    )

    def execute(self, context):
        panel = _active_panel.get("instance")
        if panel is None:
            return {'CANCELLED'}
        try:
            panel.active_tool = self.tool
        except ReferenceError:
            _active_panel["instance"] = None
            return {'CANCELLED'}
        _redraw_all_screens(context)
        return {'FINISHED'}


class FREEPICKER_OT_reset_view(bpy.types.Operator):
    """Reset canvas zoom and pan to fit all buttons"""
    bl_idname = "freepicker.reset_view"
    bl_label = "Reset View"

    def execute(self, context):
        panel = _active_panel.get("instance")
        if panel is None:
            return {'CANCELLED'}
        try:
            panel.reset_view(context)
        except ReferenceError:
            _active_panel["instance"] = None
            return {'CANCELLED'}
        _redraw_all_screens(context)
        return {'FINISHED'}


class FREEPICKER_OT_add(bpy.types.Operator):
    """Create a new selection button from the currently selected bones/objects"""
    bl_idname = "freepicker.add_set"
    bl_label = "Add Selection Set"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        mode, obj = _resolve_target_context(context)
        panel = _active_panel.get("instance")
        sx, sy = get_spawn_position(panel, 0.0)

        if mode == 'POSE':
            arm = obj
            if not arm or arm.type != 'ARMATURE':
                _popup_warning(self, context, "Active object is not an armature")
                return {'CANCELLED'}
            bones = _get_selected_pose_bones(context, arm)
            if not bones:
                _popup_warning(self, context, "Select at least one bone in Pose Mode first")
                return {'CANCELLED'}

            blocked = _linked_data_message(arm)
            if blocked:
                _popup_warning(self, context, blocked)
                return {'CANCELLED'}
            try:
                pose_owner = get_pose_sets_owner(context, arm)
                new_set = pose_owner.freepicker_bone_sets.add()
            except TypeError:
                _popup_warning(self, context, _ADD_REFUSED_MSG)
                return {'CANCELLED'}
            new_set.name = ""
            new_set.control_type = 'SELECTION'
            new_set.pos_x = sx
            new_set.pos_y = sy
            new_set.box_w = NEW_BUTTON_SIZE
            new_set.box_h = NEW_BUTTON_SIZE

            for pb in bones:
                m = new_set.members.add()
                m.bone_name = pb.name

            if panel is not None:
                try:
                    panel.rebuild_rows(context)
                except ReferenceError:
                    _active_panel["instance"] = None
            _redraw_all_screens(context)
            mark_active_tab_dirty(context)
            self.report({'INFO'}, f"Created '{new_set.name}' ({len(bones)} bones)")
            return {'FINISHED'}

        elif mode == 'OBJECT':
            scene = context.scene
            objs = _get_selected_objects(context)
            if not objs:
                _popup_warning(self, context, "Select at least one object in the 3D Viewport first")
                return {'CANCELLED'}

            new_set = scene.freepicker_sets.add()
            new_set.name = ""
            new_set.control_type = 'SELECTION'
            new_set.pos_x = sx
            new_set.pos_y = sy
            new_set.box_w = NEW_BUTTON_SIZE
            new_set.box_h = NEW_BUTTON_SIZE

            for o in objs:
                m = new_set.members.add()
                m.obj_name = o.name

            if panel is not None:
                try:
                    panel.rebuild_rows(context)
                except ReferenceError:
                    _active_panel["instance"] = None
            _redraw_all_screens(context)
            mark_active_tab_dirty(context)
            self.report({'INFO'}, f"Created '{new_set.name}' ({len(objs)} objects)")
            return {'FINISHED'}

        _popup_warning(self, context, "Only usable in Object Mode or Pose Mode")
        return {'CANCELLED'}


class FREEPICKER_OT_add_control(bpy.types.Operator):
    """Create a Slider, On/Off Toggle, Dropdown, or Trigger button from N-Panel clipboard (Ctrl+C / Copy Python Command)"""
    bl_idname = "freepicker.add_control"
    bl_label = "Add N-Panel Control"
    bl_options = {'REGISTER', 'UNDO'}

    control_type: bpy.props.EnumProperty(
        name="Type",
        items=(
            ('AUTO', "Auto-Detect from Clipboard", "Detect Slider / Toggle / Dropdown / Trigger from Ctrl+C"),
            ('SLIDER', "Slider (0..1)", "Slider control"),
            ('TOGGLE', "On/Off Toggle", "Boolean On/Off button"),
            ('DROPDOWN', "Dropdown", "Enum / Preset selector"),
            ('TRIGGER', "Trigger Button", "One-click operator button (e.g. Snap IK/FK)"),
        ),
        default='AUTO',
    )
    label: bpy.props.StringProperty(name="Label", default="")
    clipboard_input: bpy.props.StringProperty(name="Data Path / Command", default="")
    prop_min: bpy.props.FloatProperty(name="Min", default=0.0)
    prop_max: bpy.props.FloatProperty(name="Max", default=1.0)
    dropdown_choices: bpy.props.StringProperty(
        name="Dropdown Choices (val:Label, ...)",
        description="Optional comma-separated choices for integer custom properties, e.g. 0:Head, 1:Chest, 2:World",
        default="",
    )

    def invoke(self, context, event):
        clip = context.window_manager.clipboard or ""
        self.clipboard_input = clip
        self.control_type = 'AUTO'
        parsed = parse_clipboard_for_control(context, clip)
        if parsed is not None:
            self.label = parsed.get("name", "Control")
            self.prop_min = parsed.get("prop_min", 0.0)
            self.prop_max = parsed.get("prop_max", 1.0)
            items = parse_dropdown_items(parsed.get("enum_items_json", ""))
            self.dropdown_choices = ", ".join(f"{k}:{v}" for k, v in items) if items else ""
        else:
            self.label = "Rig Control"
            self.prop_min = 0.0
            self.prop_max = 1.0
            self.dropdown_choices = ""
        return context.window_manager.invoke_props_dialog(self, width=320)

    def draw(self, context):
        layout = self.layout
        layout.label(text="Hover any N-Panel item & press Ctrl+C first", icon='INFO')
        layout.prop(self, "control_type")
        layout.prop(self, "label")
        layout.prop(self, "clipboard_input")
        parsed = parse_clipboard_for_control(context, self.clipboard_input)
        eff_type = parsed["control_type"] if (self.control_type == 'AUTO' and parsed) else self.control_type
        if eff_type == 'SLIDER':
            row = layout.row(align=True)
            row.prop(self, "prop_min")
            row.prop(self, "prop_max")
        elif eff_type == 'DROPDOWN':
            layout.prop(self, "dropdown_choices")

    def execute(self, context):
        mode, obj = _resolve_target_context(context)
        if mode == 'POSE' and obj is not None and obj.type == 'ARMATURE':
            blocked = _linked_data_message(obj)
            if blocked:
                _popup_warning(self, context, blocked)
                return {'CANCELLED'}
            sets = get_pose_sets_owner(context, obj).freepicker_bone_sets
        else:
            sets = context.scene.freepicker_sets

        parsed = parse_clipboard_for_control(context, self.clipboard_input)
        if parsed is None:
            _popup_warning(
                self, context,
                "Could not resolve clipboard. Hover a property in N-Panel and press Ctrl+C (or Copy Python Command)."
            )
            return {'CANCELLED'}

        ctype = parsed["control_type"] if self.control_type == 'AUTO' else self.control_type
        if ctype == 'AUTO':
            ctype = parsed["control_type"]

        panel = _active_panel.get("instance")
        sx, sy = get_spawn_position(panel, 0.0)

        new_set = sets.add()
        new_set.name = self.label.strip() or parsed.get("name", "Control")
        new_set.show_name = True
        new_set.control_type = ctype
        new_set.pos_x = sx
        new_set.pos_y = sy

        if ctype == 'SLIDER':
            new_set.box_w = 136.0
            new_set.box_h = 30.0
            new_set.color = (0.28, 0.56, 0.88, 1.0)
        elif ctype == 'TOGGLE':
            new_set.box_w = 148.0
            new_set.box_h = 26.0
            new_set.color = (0.095, 0.095, 0.105, 1.0)
        elif ctype == 'DROPDOWN':
            new_set.box_w = 160.0
            new_set.box_h = 26.0
            new_set.color = (0.095, 0.095, 0.105, 1.0)
        elif ctype == 'TRIGGER':
            new_set.box_w = 116.0
            new_set.box_h = 30.0
            new_set.color = (0.85, 0.52, 0.24, 1.0)

        if ctype == 'TRIGGER':
            new_set.op_idname = parsed.get("op_idname", self.clipboard_input.strip())
            new_set.op_kwargs_json = parsed.get("op_kwargs_json", "{}")
        else:
            new_set.prop_owner_kind = parsed.get("prop_owner_kind", 'ARMATURE_OBJ')
            new_set.prop_owner_name = parsed.get("prop_owner_name", "")
            new_set.prop_data_path = parsed.get("prop_data_path", "")
            new_set.prop_min = float(self.prop_min)
            new_set.prop_max = float(self.prop_max)

            if ctype == 'DROPDOWN':
                if self.dropdown_choices.strip():
                    manual_items = []
                    for part in self.dropdown_choices.split(","):
                        part = part.strip()
                        if not part:
                            continue
                        if ":" in part:
                            k, v = part.split(":", 1)
                            k_str = k.strip()
                            try:
                                k_val = int(k_str)
                            except ValueError:
                                k_val = k_str
                            manual_items.append([k_val, v.strip()])
                        else:
                            manual_items.append([part, part])
                    new_set.enum_items_json = json.dumps(manual_items)
                else:
                    raw_enum = parsed.get("enum_items_json", "[]")
                    if (not raw_enum or raw_enum == "[]") and self.prop_max >= self.prop_min:
                        lo_i = int(round(self.prop_min))
                        hi_i = int(round(self.prop_max))
                        if 0 < (hi_i - lo_i) <= 32:
                            raw_enum = json.dumps([[v, str(v)] for v in range(lo_i, hi_i + 1)])
                    new_set.enum_items_json = raw_enum

        if panel is not None:
            try:
                panel.rebuild_rows(context)
            except ReferenceError:
                _active_panel["instance"] = None
        _redraw_all_screens(context)

        mark_active_tab_dirty(context)
        self.report({'INFO'}, f"Added {ctype} control '{new_set.name}'")
        return {'FINISHED'}


class FREEPICKER_OT_dropdown_choice(bpy.types.Operator):
    """Select an item from a bound Dropdown control"""
    bl_idname = "freepicker.dropdown_choice"
    bl_label = "Choose Preset"
    bl_options = {'UNDO'}

    index: bpy.props.IntProperty()
    value_json: bpy.props.StringProperty()

    def execute(self, context):
        entry = get_layout_entry(context, self.index)
        if entry is None:
            return {'CANCELLED'}
        try:
            val = json.loads(self.value_json)
        except Exception:
            val = self.value_json
        write_control_value(context, entry, val)
        panel = _active_panel.get("instance")
        if panel is not None:
            try:
                panel.rebuild_rows(context)
            except ReferenceError:
                _active_panel["instance"] = None
        _redraw_all_screens(context)
        return {'FINISHED'}


class FREEPICKER_OT_batch_generate(bpy.types.Operator):
    """Generate multiple picker buttons at once vertically or horizontally with a chosen shape"""
    bl_idname = "freepicker.batch_generate"
    bl_label = "Batch Generate Buttons"
    bl_options = {'REGISTER', 'UNDO'}

    source_mode: bpy.props.EnumProperty(
        name="Source",
        items=(
            ('SELECTION', "From Selected Bones/Objects", "Create one button per selected bone/object"),
            ('EMPTY', "Empty Template Buttons", "Create N blank buttons ready to assign later"),
        ),
        default='SELECTION',
    )
    count: bpy.props.IntProperty(name="Count", default=5, min=1, max=100)
    direction: bpy.props.EnumProperty(
        name="Direction",
        items=(
            ('DOWN', "Down (Vertical)", "Stack buttons downward"),
            ('RIGHT', "Right (Horizontal)", "Arrange buttons side-by-side to the right"),
        ),
        default='DOWN',
    )
    shape: bpy.props.EnumProperty(name="Shape", items=SHAPE_ITEMS, default='SQUARE')
    spacing: bpy.props.FloatProperty(name="Spacing (px)", default=8.0, min=0.0, max=200.0)
    btn_width: bpy.props.FloatProperty(name="Width", default=46.0, min=20.0, max=400.0)
    btn_height: bpy.props.FloatProperty(name="Height", default=46.0, min=20.0, max=400.0)
    show_names: bpy.props.BoolProperty(name="Show Names", default=True)

    def invoke(self, context, event):
        mode, obj = _resolve_target_context(context)
        if mode == 'POSE' and _get_selected_pose_bones(context, obj):
            bones = _get_selected_pose_bones(context, obj)
            self.source_mode = 'SELECTION'
            self.count = len(bones)
        elif mode == 'OBJECT' and _get_selected_objects(context):
            objs = _get_selected_objects(context)
            self.source_mode = 'SELECTION'
            self.count = len(objs)
        else:
            self.source_mode = 'EMPTY'
        return context.window_manager.invoke_props_dialog(self, width=300)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "source_mode")
        if self.source_mode == 'EMPTY':
            layout.prop(self, "count")
        layout.prop(self, "shape")
        layout.prop(self, "direction")
        row = layout.row(align=True)
        row.prop(self, "btn_width")
        row.prop(self, "btn_height")
        layout.prop(self, "spacing")
        layout.prop(self, "show_names")

    def execute(self, context):
        mode, obj = _resolve_target_context(context)
        if mode == 'POSE':
            if not obj or obj.type != 'ARMATURE':
                _popup_warning(self, context, "Active object is not an armature")
                return {'CANCELLED'}
            blocked = _linked_data_message(obj)
            if blocked:
                _popup_warning(self, context, blocked)
                return {'CANCELLED'}
            sets, member_attr = get_pose_sets_owner(context, obj).freepicker_bone_sets, 'bone_name'
        else:
            sets, member_attr = context.scene.freepicker_sets, 'obj_name'

        items = []
        if self.source_mode == 'SELECTION':
            if mode == 'POSE':
                selected = _get_selected_pose_bones(context, obj)
                if not selected:
                    _popup_warning(self, context, "No bones selected")
                    return {'CANCELLED'}
                items = [(pb.name, pb.name) for pb in selected]
            else:
                selected = _get_selected_objects(context)
                if not selected:
                    _popup_warning(self, context, "No objects selected")
                    return {'CANCELLED'}
                items = [(o.name, o.name) for o in selected]
        else:
            items = [("", None) for _ in range(self.count)]

        panel = _active_panel.get("instance")
        start_x, start_y = get_spawn_position(panel, 0.0)
        created = []

        for idx_i, (label, member_name) in enumerate(items):
            new_set = sets.add()
            new_set.name = label
            new_set.control_type = 'SELECTION'
            new_set.shape = self.shape
            new_set.show_name = self.show_names
            new_set.box_w = float(self.btn_width)
            new_set.box_h = float(self.btn_height)
            if self.direction == 'DOWN':
                new_set.pos_x = start_x
                new_set.pos_y = start_y + idx_i * (self.btn_height + self.spacing)
            else:
                new_set.pos_x = start_x + idx_i * (self.btn_width + self.spacing)
                new_set.pos_y = start_y
            if member_name:
                m = new_set.members.add()
                setattr(m, member_attr, member_name)
            created.append(len(sets) - 1)

        if panel is not None:
            try:
                panel.rebuild_rows(context)
                if panel.edit_mode:
                    panel.edit_selected = set(created)
            except ReferenceError:
                _active_panel["instance"] = None
        _redraw_all_screens(context)

        mark_active_tab_dirty(context)
        self.report({'INFO'}, f"Generated {len(created)} button(s)")
        return {'FINISHED'}


class FREEPICKER_OT_align_selected(bpy.types.Operator):
    """Align selected picker buttons horizontally (Left / Center / Right) without overlapping"""
    bl_idname = "freepicker.align_selected"
    bl_label = "Align Selected Buttons"
    bl_options = {'REGISTER', 'UNDO'}

    mode: bpy.props.EnumProperty(
        name="Align",
        items=(
            ('LEFT', "Align Left", "Align left edges"),
            ('CENTER', "Align Center", "Align horizontal centers"),
            ('RIGHT', "Align Right", "Align right edges"),
        ),
        default='CENTER',
    )

    def execute(self, context):
        panel = _active_panel.get("instance")
        if panel is None:
            return {'CANCELLED'}
        try:
            selected = sorted(panel.edit_selected)
            if len(selected) < 2:
                _popup_warning(self, context, "Select at least 2 buttons on the canvas first")
                return {'CANCELLED'}
            rows = {r["index"]: r for r in panel.rows}
            _, _, list_w, _, _ = panel._canvas_geom()
        except ReferenceError:
            _active_panel["instance"] = None
            return {'CANCELLED'}

        boxes = {}
        for idx in selected:
            r = rows.get(idx)
            if r is not None:
                px, py = panel.effective_pos(r)
                bw, bh = panel.effective_box(list_w, r)
                boxes[idx] = [float(px), float(py), float(bw), float(bh)]

        if len(boxes) < 2:
            return {'CANCELLED'}

        # 1. Compute horizontal aligned X for each selected button (unlimited canvas coordinates)
        if self.mode == 'LEFT':
            target_x = min(b[0] for b in boxes.values())
            for idx, b in boxes.items():
                b[0] = target_x
        elif self.mode == 'RIGHT':
            target_right = max(b[0] + b[2] for b in boxes.values())
            for idx, b in boxes.items():
                b[0] = target_right - b[2]
        else:  # CENTER
            min_x = min(b[0] for b in boxes.values())
            max_r = max(b[0] + b[2] for b in boxes.values())
            target_cx = (min_x + max_r) * 0.5
            for idx, b in boxes.items():
                b[0] = target_cx - b[2] * 0.5

        # 2. Prevent vertical overlap among aligned buttons:
        # Sort top-to-bottom (by current Y, then index) and push down if overlapping
        gap = 8.0
        ordered = sorted(boxes.items(), key=lambda kv: (kv[1][1], kv[0]))
        prev_bottom = None
        for idx, b in ordered:
            py = b[1]
            bh = b[3]
            if prev_bottom is not None and py < prev_bottom + gap:
                py = prev_bottom + gap
                b[1] = py
            prev_bottom = py + bh

        # 3. Apply updated non-overlapping positions
        for idx, (nx, ny, _, _) in boxes.items():
            entry = get_layout_entry(context, idx)
            if entry is not None:
                entry.pos_x = nx
                entry.pos_y = ny

        mark_active_tab_dirty(context)
        panel.rebuild_rows(context)
        _redraw_all_screens(context)
        return {'FINISHED'}


class FREEPICKER_OT_select(bpy.types.Operator):
    """Click = select. Shift+click = add to selection"""
    bl_idname = "freepicker.select_set"
    bl_label = "Select"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()
    extend: bpy.props.BoolProperty(default=False)

    def invoke(self, context, event):
        self.extend = event.shift
        return self.execute(context)

    def execute(self, context):
        mode, _ = _resolve_target_context(context)
        if mode not in {'POSE', 'OBJECT'}:
            self.report({'WARNING'}, "Only usable in Object Mode or Pose Mode")
            return {'CANCELLED'}
        apply_picker_selection(context, [self.index], self.extend)
        return {'FINISHED'}


class FREEPICKER_OT_update(bpy.types.Operator):
    """Add the currently selected bones/objects to this set"""
    bl_idname = "freepicker.update_set"
    bl_label = "Add Selected To Set"
    bl_options = {'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        mode, obj = _resolve_target_context(context)

        if mode == 'POSE':
            arm = obj
            if not arm or arm.type != 'ARMATURE':
                return {'CANCELLED'}
            pose_owner = get_pose_sets_owner(context, arm)
            if pose_owner is None or not (0 <= self.index < len(pose_owner.freepicker_bone_sets)):
                return {'CANCELLED'}
            bones = _get_selected_pose_bones(context, arm)
            if not bones:
                self.report({'WARNING'}, "No bones selected")
                return {'CANCELLED'}

            sel_set = pose_owner.freepicker_bone_sets[self.index]
            existing = {m.bone_name for m in sel_set.members}
            added = 0
            for pb in bones:
                if pb.name not in existing:
                    m = sel_set.members.add()
                    m.bone_name = pb.name
                    existing.add(pb.name)
                    added += 1
            self.report({'INFO'}, f"Added {added} bone(s) to '{sel_set.name}'")
            return {'FINISHED'}

        elif mode == 'OBJECT':
            scene = context.scene
            if not (0 <= self.index < len(scene.freepicker_sets)):
                return {'CANCELLED'}
            objs = _get_selected_objects(context)
            if not objs:
                self.report({'WARNING'}, "No objects selected")
                return {'CANCELLED'}

            sel_set = scene.freepicker_sets[self.index]
            existing = {m.obj_name for m in sel_set.members}
            added = 0
            for o in objs:
                if o.name not in existing:
                    m = sel_set.members.add()
                    m.obj_name = o.name
                    existing.add(o.name)
                    added += 1
            self.report({'INFO'}, f"Added {added} object(s) to '{sel_set.name}'")
            return {'FINISHED'}

        return {'CANCELLED'}


class FREEPICKER_OT_remove_members(bpy.types.Operator):
    """Remove the currently selected bones/objects from this set"""
    bl_idname = "freepicker.remove_members"
    bl_label = "Remove Selected From Set"
    bl_options = {'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        mode, obj = _resolve_target_context(context)

        if mode == 'POSE':
            arm = obj
            if not arm or arm.type != 'ARMATURE':
                return {'CANCELLED'}
            pose_owner = get_pose_sets_owner(context, arm)
            if pose_owner is None or not (0 <= self.index < len(pose_owner.freepicker_bone_sets)):
                return {'CANCELLED'}
            bones = _get_selected_pose_bones(context, arm)
            if not bones:
                self.report({'WARNING'}, "No bones selected")
                return {'CANCELLED'}

            names = {pb.name for pb in bones}
            sel_set = pose_owner.freepicker_bone_sets[self.index]
            removed = 0
            for i in reversed(range(len(sel_set.members))):
                if sel_set.members[i].bone_name in names:
                    sel_set.members.remove(i)
                    removed += 1
            self.report({'INFO'}, f"Removed {removed} bone(s) from '{sel_set.name}'")
            return {'FINISHED'}

        elif mode == 'OBJECT':
            scene = context.scene
            if not (0 <= self.index < len(scene.freepicker_sets)):
                return {'CANCELLED'}
            objs = _get_selected_objects(context)
            if not objs:
                self.report({'WARNING'}, "No objects selected")
                return {'CANCELLED'}

            names = {o.name for o in objs}
            sel_set = scene.freepicker_sets[self.index]
            removed = 0
            for i in reversed(range(len(sel_set.members))):
                if sel_set.members[i].obj_name in names:
                    sel_set.members.remove(i)
                    removed += 1
            self.report({'INFO'}, f"Removed {removed} object(s) from '{sel_set.name}'")
            return {'FINISHED'}

        return {'CANCELLED'}


class FREEPICKER_OT_set_shape(bpy.types.Operator):
    """Change this button's shape"""
    bl_idname = "freepicker.set_shape"
    bl_label = "Set Button Shape"
    bl_options = {'UNDO'}

    index: bpy.props.IntProperty()
    shape: bpy.props.EnumProperty(items=SHAPE_ITEMS, default='SQUARE')

    def execute(self, context):
        entry = get_layout_entry(context, self.index)
        if entry is None:
            return {'CANCELLED'}

        panel = _active_panel["instance"]
        group = _get_broadcast_group(panel, self.index)
        for idx in group:
            other = entry if idx == self.index else get_layout_entry(context, idx)
            if other is not None:
                other.shape = self.shape
        mark_active_tab_dirty(context)
        if panel is not None:
            try:
                panel.rebuild_rows(context)
            except ReferenceError:
                _active_panel["instance"] = None
        _redraw_all_screens(context)
        return {'FINISHED'}


class FREEPICKER_OT_rotate(bpy.types.Operator):
    """Rotate one or all selected picker shapes by a specified angle"""
    bl_idname = 'freepicker.rotate_set'
    bl_label = 'Rotate Picker Shape'
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()
    degrees: bpy.props.FloatProperty(default=15.0)
    reset: bpy.props.BoolProperty(default=False)

    def execute(self, context):
        panel = _active_panel['instance']
        group = _get_broadcast_group(panel, self.index)
        if self.reset:
            changed = 0
            _rotation_sync_guard['active'] = True
            try:
                for idx in sorted(group):
                    entry = get_layout_entry(context, idx)
                    if entry is not None:
                        entry.rotation_deg = 0.0
                        changed += 1
            finally:
                _rotation_sync_guard['active'] = False
        elif panel is not None:
            originals = capture_rotation_layout(context, panel, group)
            pivot_mode = getattr(context.scene, "freepicker_pivot", "MEDIAN")
            cursor_pos = getattr(panel, "cursor_2d", None)
            changed = apply_rotation_layout(
                context, originals, self.degrees,
                mode=pivot_mode, active_index=self.index, cursor_pos=cursor_pos,
            )
        else:
            entry = get_layout_entry(context, self.index)
            changed = int(entry is not None)
            if entry is not None:
                _rotation_sync_guard['active'] = True
                try:
                    entry.rotation_deg = normalize_degrees(entry.rotation_deg + self.degrees)
                finally:
                    _rotation_sync_guard['active'] = False
        if panel is not None:
            try:
                panel.rebuild_rows(context)
            except ReferenceError:
                _active_panel['instance'] = None
        _redraw_all_screens(context)
        return {'FINISHED'} if changed else {'CANCELLED'}


class FREEPICKER_OT_duplicate(bpy.types.Operator):
    """Duplicate a picker button or the whole selected group"""
    bl_idname = "freepicker.duplicate_set"
    bl_label = "Duplicate Selected Buttons"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        panel = _active_panel["instance"]
        mode, obj = _resolve_target_context(context)
        if mode == 'POSE':
            arm = obj
            if not arm or arm.type != 'ARMATURE':
                return {'CANCELLED'}
            blocked = _linked_data_message(arm)
            if blocked:
                self.report({'ERROR'}, blocked)
                return {'CANCELLED'}
            sets, member_attr = get_pose_sets_owner(context, arm).freepicker_bone_sets, 'bone_name'
        elif mode == 'OBJECT':
            sets, member_attr = context.scene.freepicker_sets, 'obj_name'
        else:
            return {'CANCELLED'}

        if panel is not None:
            try:
                panel.rebuild_rows(context)
                rows = {row['index']: row for row in panel.rows}
                _, _, canvas_width, _, _ = panel._canvas_geom()
                canvas_width = max(1.0, float(canvas_width))
            except ReferenceError:
                _active_panel["instance"] = None
                panel = None
                rows = {}
                canvas_width = 0.0
        else:
            rows = {}
            canvas_width = 0.0

        indices = sorted(i for i in _get_broadcast_group(panel, self.index)
                         if 0 <= i < len(sets))
        if not indices:
            return {'CANCELLED'}

        snapshots = []
        for idx in indices:
            src = sets[idx]
            row = rows.get(idx)
            if panel is not None and row is not None:
                x, y = panel.effective_pos(row)
                w, h = panel.effective_box(canvas_width, row)
            else:
                x = src.pos_x if src.pos_x > -999990.0 else 0.0
                y = src.pos_y if src.pos_y > -999990.0 else idx * 30.0
                w = src.box_w if src.box_w > 0 else NEW_BUTTON_SIZE
                h = src.box_h if src.box_h > 0 else 30.0
            snapshots.append({
                'name': src.name, 'color': tuple(src.color),
                'shape': src.shape, 'show_name': src.show_name,
                'rotation_deg': src.rotation_deg,
                'control_type': src.control_type,
                'prop_owner_kind': src.prop_owner_kind,
                'prop_owner_name': src.prop_owner_name,
                'prop_data_path': src.prop_data_path,
                'prop_min': src.prop_min,
                'prop_max': src.prop_max,
                'enum_items_json': src.enum_items_json,
                'op_idname': src.op_idname,
                'op_kwargs_json': src.op_kwargs_json,
                'x': x, 'y': y, 'w': w, 'h': h,
                'members': [getattr(m, member_attr) for m in src.members],
            })

        if len(snapshots) == 1:
            src = snapshots[0]
            dx = src['w'] + 8.0
            dy = 0.0
        else:
            dx = 24.0
            dy = 24.0

        created = []
        for src in mirror_snapshots:
            try:
                new_set = sets.add()
                new_index = len(sets) - 1
                new_set.name = src['name']
                _color_sync_guard['active'] = True
                try:
                    new_set.color = src['color']
                finally:
                    _color_sync_guard['active'] = False
                new_set.shape = src['shape']
                new_set.show_name = src['show_name']
                new_set.rotation_deg = src['rotation_deg']
                new_set.control_type = src['control_type']
                new_set.prop_owner_kind = src['prop_owner_kind']
                new_set.prop_owner_name = src['prop_owner_name']
                new_set.prop_data_path = src['prop_data_path']
                new_set.prop_min = src['prop_min']
                new_set.prop_max = src['prop_max']
                new_set.enum_items_json = src['enum_items_json']
                new_set.op_idname = src['op_idname']
                new_set.op_kwargs_json = src['op_kwargs_json']
                new_set.pos_x = src['x'] + dx
                new_set.pos_y = src['y'] + dy
                new_set.box_w = src['w']
                new_set.box_h = src['h']
                for name in src['members']:
                    member = new_set.members.add()
                    setattr(member, member_attr, name)
                created.append(new_index)
            except (TypeError, RuntimeError, AttributeError) as exc:
                self.report({'ERROR'}, f"Could not duplicate button: {exc}")
                if not created:
                    return {'CANCELLED'}
                break

        if panel is not None:
            try:
                panel.rebuild_rows(context)
                if panel.edit_mode:
                    panel.edit_selected = set(created)
            except ReferenceError:
                _active_panel["instance"] = None
        _redraw_all_screens(context)

        mark_active_tab_dirty(context)
        self.report({'INFO'}, f"Duplicated {len(created)} button(s)")
        return {'FINISHED'}


class FREEPICKER_OT_mirror_selected(bpy.types.Operator):
    """Mirror selected buttons left or right and auto-flip L/R bone names"""
    bl_idname = "freepicker.mirror_selected"
    bl_label = "Mirror Selected Buttons"
    bl_options = {'REGISTER', 'UNDO'}

    direction: bpy.props.EnumProperty(
        name="Direction",
        items=(
            ('LEFT', "Mirror Left", "Mirror selected buttons to the left of the leftmost button"),
            ('RIGHT', "Mirror Right", "Mirror selected buttons to the right of the rightmost button"),
        ),
        default='RIGHT',
    )
    gap: bpy.props.FloatProperty(
        name="Mirror Gap",
        description="Extra spacing between original and mirrored buttons",
        default=16.0,
        min=0.0,
        max=200.0,
    )

    def execute(self, context):
        panel = _active_panel.get("instance")
        selected = sorted(getattr(panel, "edit_selected", ()) or ()) if panel is not None else []
        if not selected:
            _popup_warning(self, context, "Select at least one button first")
            return {'CANCELLED'}

        mode, obj = _resolve_target_context(context)
        if mode == 'POSE' and obj is not None and obj.type == 'ARMATURE':
            blocked = _linked_data_message(obj)
            if blocked:
                _popup_warning(self, context, blocked)
                return {'CANCELLED'}
            sets = get_pose_sets_owner(context, obj).freepicker_bone_sets
            member_attr = "bone_name"
            valid_bones = set(obj.pose.bones.keys())
        else:
            sets = context.scene.freepicker_sets
            member_attr = "obj_name"
            valid_bones = None

        snapshots = []
        for idx in selected:
            if not (0 <= idx < len(sets)):
                continue
            src = sets[idx]
            x = src.pos_x if src.pos_x > -999990.0 else 0.0
            y = src.pos_y if src.pos_y > -999990.0 else idx * 30.0
            w = src.box_w if src.box_w > 0 else 28.0
            h = src.box_h if src.box_h > 0 else 28.0
            snapshots.append({
                "name": src.name,
                "color": tuple(src.color),
                "shape": src.shape,
                "show_name": bool(src.show_name),
                "rotation_deg": float(src.rotation_deg),
                "control_type": src.control_type,
                "prop_owner_kind": src.prop_owner_kind,
                "prop_owner_name": src.prop_owner_name,
                "prop_data_path": src.prop_data_path,
                "prop_min": float(src.prop_min),
                "prop_max": float(src.prop_max),
                "enum_items_json": src.enum_items_json,
                "op_idname": src.op_idname,
                "op_kwargs_json": src.op_kwargs_json,
                "x": float(x),
                "y": float(y),
                "w": float(w),
                "h": float(h),
                "members": [getattr(m, member_attr, "") for m in src.members if getattr(m, member_attr, "")],
            })

        if not snapshots:
            return {'CANCELLED'}

        # Separate L/R buttons (to mirror) from center buttons (torso/head/neck, used only as pivot)
        mirror_snapshots = []
        center_snapshots = []
        for s in snapshots:
            has_lr_member = any(bpy.utils.flip_name(m) != m for m in s["members"])
            has_lr_owner = (
                s["prop_owner_kind"] == 'POSE_BONE'
                and bool(s["prop_owner_name"])
                and bpy.utils.flip_name(s["prop_owner_name"]) != s["prop_owner_name"]
            )
            has_lr_label = bool(s["name"]) and bpy.utils.flip_name(s["name"]) != s["name"]
            is_lr = has_lr_member or has_lr_owner or (not s["members"] and (has_lr_label or not s["name"]))
            if is_lr:
                mirror_snapshots.append(s)
            else:
                center_snapshots.append(s)

        if not mirror_snapshots:
            self.report({'INFO'}, "No L/R buttons to mirror (center bones skipped)")
            return {'CANCELLED'}

        half_gap = float(self.gap) * 0.5
        center_ids = {id(s) for s in center_snapshots}
        if self.direction == 'LEFT':
            edge_btn = min(snapshots, key=lambda s: s["x"])
            if id(edge_btn) in center_ids:
                pivot_x = edge_btn["x"] + edge_btn["w"] * 0.5
            else:
                pivot_x = min(s["x"] for s in mirror_snapshots) - half_gap
        else:
            edge_btn = max(snapshots, key=lambda s: s["x"] + s["w"])
            if id(edge_btn) in center_ids:
                pivot_x = edge_btn["x"] + edge_btn["w"] * 0.5
            else:
                pivot_x = max(s["x"] + s["w"] for s in mirror_snapshots) + half_gap

        created = []
        flipped_bones_count = 0
        for src in snapshots:
            try:
                new_set = sets.add()
                new_index = len(sets) - 1
                new_set.name = bpy.utils.flip_name(src["name"]) if src["name"] else ""
                _color_sync_guard['active'] = True
                try:
                    new_set.color = src["color"]
                finally:
                    _color_sync_guard['active'] = False
                new_set.shape = src["shape"]
                new_set.show_name = src["show_name"]
                _rotation_sync_guard['active'] = True
                try:
                    new_set.rotation_deg = normalize_degrees(-src["rotation_deg"])
                finally:
                    _rotation_sync_guard['active'] = False
                new_set.control_type = src["control_type"]
                new_set.prop_owner_kind = src["prop_owner_kind"]
                if src["prop_owner_kind"] == 'POSE_BONE' and src["prop_owner_name"]:
                    flipped_owner = bpy.utils.flip_name(src["prop_owner_name"])
                    if valid_bones is None or flipped_owner in valid_bones:
                        new_set.prop_owner_name = flipped_owner
                    else:
                        new_set.prop_owner_name = src["prop_owner_name"]
                else:
                    new_set.prop_owner_name = src["prop_owner_name"]
                new_set.prop_data_path = src["prop_data_path"]
                new_set.prop_min = src["prop_min"]
                new_set.prop_max = src["prop_max"]
                new_set.enum_items_json = src["enum_items_json"]
                new_set.op_idname = src["op_idname"]
                new_set.op_kwargs_json = src["op_kwargs_json"]

                new_set.pos_x = 2.0 * pivot_x - (src["x"] + src["w"])
                new_set.pos_y = src["y"]
                new_set.box_w = src["w"]
                new_set.box_h = src["h"]

                for orig_name in src["members"]:
                    flipped_name = bpy.utils.flip_name(orig_name)
                    if valid_bones is not None:
                        if flipped_name in valid_bones:
                            target_name = flipped_name
                            if flipped_name != orig_name:
                                flipped_bones_count += 1
                        elif orig_name in valid_bones:
                            target_name = orig_name
                        else:
                            target_name = flipped_name
                    else:
                        target_name = flipped_name
                        if flipped_name != orig_name:
                            flipped_bones_count += 1
                    member = new_set.members.add()
                    setattr(member, member_attr, target_name)

                created.append(new_index)
            except (TypeError, RuntimeError, AttributeError) as exc:
                self.report({'ERROR'}, f"Could not mirror button: {exc}")
                if not created:
                    return {'CANCELLED'}
                break

        if panel is not None:
            try:
                panel.rebuild_rows(context)
                if panel.edit_mode and created:
                    panel.edit_selected = set(created)
                    panel.edit_active_index = created[0]
            except ReferenceError:
                _active_panel["instance"] = None
        _redraw_all_screens(context)

        mark_active_tab_dirty(context)
        dir_label = "Left" if self.direction == 'LEFT' else "Right"
        self.report({'INFO'}, f"Mirrored {len(created)} button(s) {dir_label} ({flipped_bones_count} bone(s) flipped)")
        return {'FINISHED'}


class FREEPICKER_OT_remove(bpy.types.Operator):
    """Delete this button entirely"""
    bl_idname = "freepicker.remove_set"
    bl_label = "Delete Button"
    bl_options = {'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        mode, obj = _resolve_target_context(context)
        panel = _active_panel["instance"]
        indices = _get_broadcast_group(panel, self.index)

        for idx in sorted(indices, reverse=True):
            if mode == 'POSE':
                arm = obj
                if not arm or arm.type != 'ARMATURE':
                    continue
                pose_owner = get_pose_sets_owner(context, arm)
                if pose_owner is not None and 0 <= idx < len(pose_owner.freepicker_bone_sets):
                    try:
                        pose_owner.freepicker_bone_sets.remove(idx)
                    except TypeError:
                        self.report({'ERROR'},
                                    "Can't delete buttons that come from the linked rig.")
                        return {'CANCELLED'}
            elif mode == 'OBJECT':
                scene = context.scene
                if 0 <= idx < len(scene.freepicker_sets):
                    scene.freepicker_sets.remove(idx)

        if panel is not None:
            try:
                panel.edit_selected = set()
                panel.rebuild_rows(context)
            except ReferenceError:
                _active_panel["instance"] = None
        _redraw_all_screens(context)

        mark_active_tab_dirty(context)
        self.report({'INFO'}, f"Deleted {len(indices)} button(s)" if len(indices) > 1
                    else "Button deleted")
        return {'FINISHED'}


def _serialize_bg_image(context, json_filepath):
    bg_owner = get_bg_owner(context)
    if bg_owner is None:
        return None
    img = getattr(bg_owner, "freepicker_bg_image", None)
    if img is None:
        return None

    json_dir = os.path.dirname(os.path.abspath(json_filepath))
    abs_path = ""
    if getattr(img, "filepath", ""):
        try:
            abs_path = bpy.path.abspath(img.filepath, library=img.library)
        except Exception:
            abs_path = img.filepath

    if abs_path:
        image_file = os.path.basename(abs_path)
    else:
        image_file = img.name
        if not os.path.splitext(image_file)[1]:
            image_file += ".png"

    dest_path = os.path.join(json_dir, image_file)

    if abs_path and os.path.isfile(abs_path):
        if os.path.abspath(abs_path) != os.path.abspath(dest_path):
            try:
                shutil.copy2(abs_path, dest_path)
            except OSError:
                pass
    elif getattr(img, "packed_file", None) is not None:
        try:
            with open(dest_path, "wb") as f:
                f.write(bytes(img.packed_file.data))
        except OSError:
            pass
    else:
        try:
            old_fp = img.filepath_raw
            img.filepath_raw = dest_path
            img.save()
            img.filepath_raw = old_fp
        except Exception:
            pass

    return {
        "image_file": image_file,
        "scale": float(getattr(bg_owner, "freepicker_bg_scale", 1.0)),
        "x": float(getattr(bg_owner, "freepicker_bg_x", 0.0)),
        "y": float(getattr(bg_owner, "freepicker_bg_y", 0.0)),
        "opacity": float(getattr(bg_owner, "freepicker_bg_opacity", 0.85)),
    }


def _clear_bg_image(context):
    bg_owner = get_bg_owner(context)
    if bg_owner is None:
        return
    bg_owner.freepicker_bg_image = None
    bg_owner.freepicker_bg_scale = 1.0
    bg_owner.freepicker_bg_x = 0.0
    bg_owner.freepicker_bg_y = 0.0
    bg_owner.freepicker_bg_opacity = 0.85


def _restore_bg_image(context, bg_data, json_filepath):
    bg_owner = get_bg_owner(context)
    if bg_owner is None:
        return
    if not isinstance(bg_data, dict):
        _clear_bg_image(context)
        return

    img = None
    image_file = str(bg_data.get("image_file", "") or bg_data.get("image_name", "") or "")
    json_dir = os.path.dirname(os.path.abspath(json_filepath))

    if image_file:
        candidate = os.path.join(json_dir, os.path.basename(image_file))
        if os.path.isfile(candidate):
            try:
                img = bpy.data.images.load(candidate, check_existing=True)
            except Exception:
                img = None
        if img is None and image_file in bpy.data.images:
            img = bpy.data.images[image_file]

    bg_owner.freepicker_bg_image = img
    bg_owner.freepicker_bg_scale = float(bg_data.get("scale", 1.0))
    bg_owner.freepicker_bg_x = float(bg_data.get("x", 0.0))
    bg_owner.freepicker_bg_y = float(bg_data.get("y", 0.0))
    bg_owner.freepicker_bg_opacity = float(bg_data.get("opacity", 0.85))


def _serialize_set_entry(sel_set, is_pose):
    d = {
        "name": sel_set.name,
        "color": list(sel_set.color),
        "pos_x": sel_set.pos_x,
        "pos_y": sel_set.pos_y,
        "box_w": sel_set.box_w,
        "box_h": sel_set.box_h,
        "shape": sel_set.shape,
        "show_name": sel_set.show_name,
        "rotation_deg": sel_set.rotation_deg,
        "control_type": sel_set.control_type,
        "prop_owner_kind": sel_set.prop_owner_kind,
        "prop_owner_name": sel_set.prop_owner_name,
        "prop_data_path": sel_set.prop_data_path,
        "prop_min": sel_set.prop_min,
        "prop_max": sel_set.prop_max,
        "enum_items_json": sel_set.enum_items_json,
        "op_idname": sel_set.op_idname,
        "op_kwargs_json": sel_set.op_kwargs_json,
    }
    if is_pose:
        d["bone_names"] = [m.bone_name for m in sel_set.members]
    else:
        d["object_names"] = [m.obj_name for m in sel_set.members]
    return d


class FREEPICKER_OT_save(bpy.types.Operator):
    """Save current tab directly to its linked JSON file (or open Export if unsaved)"""
    bl_idname = "freepicker.save_sets"
    bl_label = "Save Layout"
    bl_options = {'REGISTER'}

    def execute(self, context):
        panel = _active_panel.get("instance")
        ensure_default_tab(context, panel)
        owner, _ = get_tab_owner(context)
        target_path = ""
        if owner is not None and len(owner.freepicker_tabs) > 0:
            t_idx = max(0, min(owner.freepicker_active_tab, len(owner.freepicker_tabs) - 1))
            target_path = (owner.freepicker_tabs[t_idx].json_filepath or "").strip()

        if target_path:
            return bpy.ops.freepicker.export_sets('EXEC_DEFAULT', filepath=target_path)
        return bpy.ops.freepicker.export_sets('INVOKE_DEFAULT')


class FREEPICKER_OT_export(bpy.types.Operator, ExportHelper):
    """Export all selection sets and rig controls in the current mode to a JSON file"""
    bl_idname = "freepicker.export_sets"
    bl_label = "Export Selection Sets"
    bl_options = {'REGISTER'}

    filename_ext = ".json"
    filter_glob: bpy.props.StringProperty(default="*.json", options={'HIDDEN'})
    after_import_path: bpy.props.StringProperty(options={'HIDDEN'})
    after_close_tab: bpy.props.IntProperty(default=-1, options={'HIDDEN'})

    def invoke(self, context, event):
        mode, obj = _resolve_target_context(context)
        if mode == 'POSE':
            if not obj or obj.type != 'ARMATURE':
                _popup_warning(self, context, "Active object is not an armature")
                return {'CANCELLED'}
            pose_owner = get_pose_sets_owner(context, obj)
            empty = (pose_owner is None or len(pose_owner.freepicker_bone_sets) == 0)
        elif mode == 'OBJECT':
            empty = len(context.scene.freepicker_sets) == 0
        else:
            _popup_warning(self, context, "Only usable in Object Mode or Pose Mode")
            return {'CANCELLED'}
        if empty:
            _popup_warning(self, context,
                           "Picker is empty -- create some buttons before exporting")
            return {'CANCELLED'}
        return super().invoke(context, event)

    def execute(self, context):
        mode, obj = _resolve_target_context(context)
        data = {"mode": mode, "sets": []}

        if mode == 'POSE':
            if not obj or obj.type != 'ARMATURE':
                self.report({'WARNING'}, "Active object is not an armature")
                return {'CANCELLED'}
            pose_owner = get_pose_sets_owner(context, obj)
            for sel_set in (pose_owner.freepicker_bone_sets if pose_owner is not None else ()):
                data["sets"].append(_serialize_set_entry(sel_set, True))
        elif mode == 'OBJECT':
            for sel_set in context.scene.freepicker_sets:
                data["sets"].append(_serialize_set_entry(sel_set, False))
        else:
            self.report({'WARNING'}, "Only usable in Object Mode or Pose Mode")
            return {'CANCELLED'}

        bg_data = _serialize_bg_image(context, self.filepath)
        if bg_data is not None:
            data["background"] = bg_data

        with open(self.filepath, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)

        owner, _ = get_tab_owner(context)
        if owner is not None and len(owner.freepicker_tabs) > 0:
            t_idx = max(0, min(owner.freepicker_active_tab, len(owner.freepicker_tabs) - 1))
            tab_stem = os.path.splitext(os.path.basename(self.filepath))[0]
            if tab_stem:
                owner.freepicker_tabs[t_idx].name = tab_stem
            owner.freepicker_tabs[t_idx].json_filepath = self.filepath
            owner.freepicker_tabs[t_idx].is_dirty = False

        self.report({'INFO'}, f"Exported {len(data['sets'])} item(s) to {self.filepath}")

        if self.after_import_path:
            bpy.ops.freepicker.import_sets(
                'EXEC_DEFAULT',
                filepath=self.after_import_path,
                import_action='REPLACE',
            )
        if self.after_close_tab >= 0:
            close_tab(context, self.after_close_tab, panel=_active_panel.get("instance"))
            _redraw_all_screens(context)
        return {'FINISHED'}


_DUP_SUFFIX = re.compile(r"\.\d{3}$")


def _match_object_names(wanted, available):
    available = list(available)
    exact = set(available)
    by_base = {}
    for n in available:
        by_base.setdefault(_DUP_SUFFIX.sub("", n), []).append(n)
    resolved, seen, fuzzy = [], set(), 0
    for w in wanted:
        if w in exact:
            hit = w
        else:
            candidates = by_base.get(_DUP_SUFFIX.sub("", w), [])
            if len(candidates) != 1:
                continue
            hit = candidates[0]
            fuzzy += 1
        if hit not in seen:
            seen.add(hit)
            resolved.append(hit)
    return resolved, fuzzy


def _apply_layout_fields(new_set, entry_data):
    new_set.pos_x = entry_data.get("pos_x", 0.0)
    new_set.pos_y = entry_data.get("pos_y", 0.0)
    new_set.box_w = entry_data.get("box_w", -1.0)
    new_set.box_h = entry_data.get("box_h", -1.0)
    shape = entry_data.get("shape", 'SQUARE')
    if shape in {'SQUARE', 'CIRCLE', 'TRIANGLE', 'STAR'}:
        new_set.shape = shape
    new_set.show_name = bool(entry_data.get("show_name", False))
    try:
        new_set.rotation_deg = normalize_degrees(float(entry_data.get('rotation_deg', 0.0)))
    except (TypeError, ValueError, OverflowError):
        new_set.rotation_deg = 0.0

    ctype = entry_data.get("control_type", 'SELECTION')
    if ctype in {'SELECTION', 'SLIDER', 'TOGGLE', 'DROPDOWN', 'TRIGGER'}:
        new_set.control_type = ctype
    okind = entry_data.get("prop_owner_kind", 'ARMATURE_OBJ')
    if okind in {'ARMATURE_OBJ', 'ARMATURE_DATA', 'OBJECT', 'SCENE'}:
        new_set.prop_owner_kind = okind
    new_set.prop_owner_name = str(entry_data.get("prop_owner_name", ""))
    new_set.prop_data_path = str(entry_data.get("prop_data_path", ""))
    new_set.prop_min = float(entry_data.get("prop_min", 0.0))
    new_set.prop_max = float(entry_data.get("prop_max", 1.0))
    new_set.enum_items_json = str(entry_data.get("enum_items_json", ""))
    new_set.op_idname = str(entry_data.get("op_idname", ""))
    new_set.op_kwargs_json = str(entry_data.get("op_kwargs_json", "{}"))


class FREEPICKER_OT_import_choice(bpy.types.Operator):
    """Popup shown after choosing a JSON file when picker buttons already exist"""
    bl_idname = "freepicker.import_choice"
    bl_label = "Existing Picker Found"

    filepath: bpy.props.StringProperty(options={'HIDDEN'})
    action: bpy.props.EnumProperty(
        name="Action",
        items=(
            ('MENU', "Choose Action", "Show the import choices"),
            ('NEW_TAB', "Open in New Tab", "Open this JSON in a new tab"),
            ('SAVE', "Save", "Export the current picker, then import the new JSON"),
            ('REPLACE', "Replace", "Delete current picker buttons, then import the new JSON"),
            ('CANCEL', "Cancel", "Cancel this import"),
        ),
        default='MENU',
        options={'HIDDEN'},
    )

    def invoke(self, context, event):
        if self.action != 'MENU':
            return self.execute(context)

        filepath = self.filepath

        def draw_menu(menu, menu_context):
            layout = menu.layout
            layout.label(text="Picker buttons already exist.", icon='ERROR')
            ntab = layout.operator("freepicker.import_choice", text="Open in New Tab", icon='ADD')
            ntab.filepath = filepath
            ntab.action = 'NEW_TAB'
            save = layout.operator("freepicker.import_choice", text="Save", icon='EXPORT')
            save.filepath = filepath
            save.action = 'SAVE'
            replace = layout.operator("freepicker.import_choice", text="Replace", icon='TRASH')
            replace.filepath = filepath
            replace.action = 'REPLACE'
            cancel = layout.operator("freepicker.import_choice", text="Cancel Import", icon='CANCEL')
            cancel.filepath = filepath
            cancel.action = 'CANCEL'

        context.window_manager.popup_menu(
            draw_menu, title="Existing Picker Found", icon='ERROR'
        )
        return {'FINISHED'}

    def execute(self, context):
        if self.action == 'NEW_TAB':
            return bpy.ops.freepicker.import_sets(
                'EXEC_DEFAULT', filepath=self.filepath, import_action='NEW_TAB'
            )

        if self.action == 'SAVE':
            bpy.ops.freepicker.export_sets(
                'INVOKE_DEFAULT', after_import_path=self.filepath
            )
            return {'FINISHED'}

        if self.action == 'REPLACE':
            return bpy.ops.freepicker.import_sets(
                'EXEC_DEFAULT', filepath=self.filepath, import_action='REPLACE'
            )

        return {'CANCELLED'}


class FREEPICKER_OT_import(bpy.types.Operator, ImportHelper):
    """Import selection sets and rig controls from a JSON file"""
    bl_idname = "freepicker.import_sets"
    bl_label = "Import Selection Sets"
    bl_options = {'REGISTER', 'UNDO'}

    filename_ext = ".json"
    filter_glob: bpy.props.StringProperty(default="*.json", options={'HIDDEN'})
    files: bpy.props.CollectionProperty(type=bpy.types.OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'})
    directory: bpy.props.StringProperty(subtype='DIR_PATH', options={'HIDDEN', 'SKIP_SAVE'})
    import_action: bpy.props.EnumProperty(
        name="Import Action",
        items=(
            ('UNDECIDED', "Choose Action", "Choose how to handle the existing picker"),
            ('NEW_TAB', "Open in New Tab", "Open this JSON in a new tab"),
            ('SAVE', "Save Existing, Then Replace", "Export the current picker before replacing it"),
            ('REPLACE', "Replace", "Delete the current picker and import the new one"),
            ('CANCEL', "Cancel Import", "Do not import the file"),
        ),
        default='UNDECIDED',
    )

    def invoke(self, context, event):
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.label(text="This will replace your current picker.", icon='ERROR')
        layout.prop(self, "import_action", text="Action")

    def execute(self, context):
        panel = _active_panel.get("instance")
        ensure_default_tab(context, panel)

        if self.files and len(self.files) > 1 and self.directory:
            imported_tabs = 0
            for f_elem in self.files:
                fpath = os.path.join(self.directory, f_elem.name)
                if not os.path.isfile(fpath):
                    continue
                tab_stem = os.path.splitext(os.path.basename(fpath))[0]
                cur_col, _ = get_active_collection(context)
                has_items = (cur_col is not None and len(cur_col) > 0) or (
                    get_bg_owner(context) is not None and getattr(get_bg_owner(context), "freepicker_bg_image", None) is not None
                )
                if has_items:
                    create_new_tab(context, name=tab_stem, panel=panel, switch=True)
                res = bpy.ops.freepicker.import_sets(
                    'EXEC_DEFAULT', filepath=fpath, import_action='REPLACE'
                )
                if 'FINISHED' in res:
                    imported_tabs += 1
            if imported_tabs:
                self.report({'INFO'}, f"Opened {imported_tabs} JSON file(s) in tabs")
                return {'FINISHED'}
            return {'CANCELLED'}

        mode, obj = _resolve_target_context(context)

        try:
            with open(self.filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            self.report({'ERROR'}, f"Could not read file: {e}")
            return {'CANCELLED'}

        sets = data.get("sets", [])
        if not sets:
            self.report({'WARNING'}, "File contains no selection sets")
            return {'CANCELLED'}

        if mode == 'OBJECT':
            if (obj and obj.type == 'ARMATURE'
                    and any(entry.get("bone_names") for entry in sets)
                    and not any(entry.get("object_names") for entry in sets)):
                armature_bones = {pb.name for pb in obj.pose.bones}
                if any(n in armature_bones
                       for entry in sets for n in entry.get("bone_names", [])):
                    try:
                        bpy.ops.object.mode_set(mode='POSE')
                    except RuntimeError as e:
                        self.report({'ERROR'}, f"Could not switch to Pose Mode: {e}")
                        return {'CANCELLED'}
                    mode, obj = _resolve_target_context(context)

        if mode == 'POSE':
            arm = obj
            if not arm or arm.type != 'ARMATURE':
                self.report({'WARNING'}, "Active object is not an armature")
                return {'CANCELLED'}
            blocked = _linked_data_message(arm)
            if blocked:
                self.report({'ERROR'}, blocked)
                return {'CANCELLED'}
            pose_owner = get_pose_sets_owner(context, arm)
            collection = pose_owner.freepicker_bone_sets if pose_owner is not None else None
            pose_bone_names = {pb.name for pb in arm.pose.bones}
            can_import = any(
                entry.get("control_type", 'SELECTION') != 'SELECTION'
                or any(name in pose_bone_names for name in entry.get("bone_names", []))
                for entry in sets
            )
        elif mode == 'OBJECT':
            scene = context.scene
            collection = scene.freepicker_sets
            existing_names = set(bpy.data.objects.keys())
            can_import = any(
                entry.get("control_type", 'SELECTION') != 'SELECTION'
                or _match_object_names(entry.get("object_names", []), existing_names)[0]
                for entry in sets
            )
        else:
            self.report({'WARNING'}, "Only usable in Object Mode or Pose Mode")
            return {'CANCELLED'}

        if not can_import:
            self.report({'WARNING'}, "No sets could be imported -- no matching names found")
            return {'CANCELLED'}

        if len(collection) and self.import_action == 'UNDECIDED':
            bpy.ops.freepicker.import_choice(
                'INVOKE_DEFAULT', filepath=self.filepath, action='MENU'
            )
            return {'FINISHED'}

        if self.import_action == 'CANCEL':
            return {'CANCELLED'}

        if self.import_action == 'SAVE':
            bpy.ops.freepicker.export_sets(
                'INVOKE_DEFAULT', after_import_path=self.filepath
            )
            return {'FINISHED'}

        if self.import_action == 'NEW_TAB':
            tab_stem = os.path.splitext(os.path.basename(self.filepath))[0] or "Tab"
            create_new_tab(context, name=tab_stem, panel=panel, switch=True)

        replacing = self.import_action in {'REPLACE', 'NEW_TAB'}
        if replacing:
            panel = _active_panel.get("instance")
            if panel is not None:
                try:
                    panel.edit_selected = set()
                    for row in getattr(panel, "rows", []):
                        row["active"] = False
                except ReferenceError:
                    _active_panel["instance"] = None

            while len(collection):
                result = bpy.ops.freepicker.remove_set(
                    'EXEC_DEFAULT', index=len(collection) - 1
                )
                if 'CANCELLED' in result:
                    self.report({'ERROR'}, "Could not delete the existing picker buttons")
                    return {'CANCELLED'}

        missing_total = 0
        imported_count = 0

        if mode == 'POSE':
            for entry in sets:
                ctype = entry.get("control_type", 'SELECTION')
                bone_names = entry.get("bone_names", [])
                matched = [n for n in bone_names if n in pose_bone_names]
                missing_total += len(bone_names) - len(matched)
                if ctype == 'SELECTION' and not matched:
                    continue

                try:
                    new_set = collection.add()
                except TypeError:
                    self.report({'ERROR'}, _ADD_REFUSED_MSG)
                    return {'CANCELLED'}
                new_set.name = entry.get("name", "Imported Set")
                color = entry.get("color")
                if color and len(color) == 4:
                    new_set.color = color
                _apply_layout_fields(new_set, entry)
                if ctype != 'SELECTION' and arm.name:
                    if new_set.prop_owner_kind == 'ARMATURE_OBJ':
                        new_set.prop_owner_name = arm.name
                    elif new_set.prop_owner_kind == 'ARMATURE_DATA' and arm.data:
                        new_set.prop_owner_name = arm.data.name
                for name in matched:
                    member = new_set.members.add()
                    member.bone_name = name
                imported_count += 1

        else:
            fuzzy_total = 0
            for entry in sets:
                ctype = entry.get("control_type", 'SELECTION')
                object_names = entry.get("object_names", [])
                matched, fuzzy = _match_object_names(object_names, existing_names)
                fuzzy_total += fuzzy
                missing_total += len(object_names) - len(matched)
                if ctype == 'SELECTION' and not matched:
                    continue

                new_set = scene.freepicker_sets.add()
                new_set.name = entry.get("name", "Imported Set")
                color = entry.get("color")
                if color and len(color) == 4:
                    new_set.color = color
                _apply_layout_fields(new_set, entry)
                for name in matched:
                    member = new_set.members.add()
                    member.obj_name = name
                imported_count += 1

        if imported_count == 0:
            self.report({'WARNING'}, "No sets could be imported -- no matching names found")
            return {'CANCELLED'}

        if "background" in data:
            _restore_bg_image(context, data.get("background"), self.filepath)
        else:
            _clear_bg_image(context)

        owner, _ = get_tab_owner(context)
        if owner is not None and len(owner.freepicker_tabs) > 0:
            t_idx = max(0, min(owner.freepicker_active_tab, len(owner.freepicker_tabs) - 1))
            tab_stem = os.path.splitext(os.path.basename(self.filepath))[0]
            if tab_stem:
                owner.freepicker_tabs[t_idx].name = tab_stem
            owner.freepicker_tabs[t_idx].json_filepath = self.filepath
            owner.freepicker_tabs[t_idx].is_dirty = False
        sync_active_tab_from_live(context, panel)

        action_word = "Replaced with" if replacing else "Imported"
        msg = f"{action_word} {imported_count} item(s)"
        if missing_total:
            msg += f" ({missing_total} skipped)"
        self.report({'INFO'}, msg)
        panel = _active_panel.get("instance")
        if panel is not None:
            try:
                panel.rebuild_rows(context)
            except ReferenceError:
                _active_panel["instance"] = None
        _redraw_all_screens(context)
        return {'FINISHED'}


class FREEPICKER_OT_tab_select(bpy.types.Operator):
    """Switch to a FreePicker tab"""
    bl_idname = "freepicker.tab_select"
    bl_label = "Select Tab"

    index: bpy.props.IntProperty(default=0)

    def execute(self, context):
        panel = _active_panel.get("instance")
        if switch_to_tab(context, self.index, panel=panel):
            _redraw_all_screens(context)
            return {'FINISHED'}
        return {'CANCELLED'}


class FREEPICKER_OT_tab_new(bpy.types.Operator):
    """Create a new FreePicker tab"""
    bl_idname = "freepicker.tab_new"
    bl_label = "New Tab"

    def execute(self, context):
        panel = _active_panel.get("instance")
        idx = create_new_tab(context, name="", panel=panel, switch=True)
        if idx is not None:
            _redraw_all_screens(context)
            return {'FINISHED'}
        return {'CANCELLED'}


class FREEPICKER_OT_tab_close(bpy.types.Operator):
    """Close a FreePicker tab"""
    bl_idname = "freepicker.tab_close"
    bl_label = "Close Tab"

    index: bpy.props.IntProperty(default=0)
    action: bpy.props.EnumProperty(
        items=[
            ('ASK', "Ask", ""),
            ('DISCARD', "Discard", ""),
            ('SAVE_CLOSE', "Save & Close", ""),
        ],
        default='ASK',
        options={'HIDDEN'},
    )

    def invoke(self, context, event):
        panel = _active_panel.get("instance")
        owner = ensure_default_tab(context, panel)
        if owner is None or len(owner.freepicker_tabs) <= 1:
            return {'CANCELLED'}
        if not (0 <= self.index < len(owner.freepicker_tabs)):
            return {'CANCELLED'}
        tab = owner.freepicker_tabs[self.index]
        if self.index == owner.freepicker_active_tab:
            mode, obj = _resolve_target_context(context)
            if mode == 'POSE':
                pose_owner = get_pose_sets_owner(context, obj)
                has_buttons = (pose_owner is not None and len(pose_owner.freepicker_bone_sets) > 0)
            else:
                has_buttons = len(context.scene.freepicker_sets) > 0
        else:
            _, mode = get_tab_owner(context)
            has_buttons = (len(tab.bone_sets) > 0) if mode == 'POSE' else (len(tab.obj_sets) > 0)

        if not has_buttons or not getattr(tab, "is_dirty", False):
            self.action = 'DISCARD'
            return self.execute(context)

        tab_idx = self.index
        tab_name = tab.name or "Untitled"

        def draw_confirm(menu, _ctx):
            ml = menu.layout
            op_save = ml.operator("freepicker.tab_close", text="Save & Close", icon='FILE_TICK')
            op_save.index = tab_idx
            op_save.action = 'SAVE_CLOSE'
            op_disc = ml.operator("freepicker.tab_close", text="Discard & Close", icon='TRASH')
            op_disc.index = tab_idx
            op_disc.action = 'DISCARD'
            ml.separator()
            ml.label(text="Click outside to Cancel", icon='X')

        context.window_manager.popup_menu(
            draw_confirm,
            title=f"Unsaved changes in '{tab_name}'",
            icon='ERROR',
        )
        return {'FINISHED'}

    def execute(self, context):
        panel = _active_panel.get("instance")
        if self.action == 'SAVE_CLOSE':
            owner = ensure_default_tab(context, panel)
            if owner is None or not (0 <= self.index < len(owner.freepicker_tabs)):
                return {'CANCELLED'}
            if owner.freepicker_active_tab != self.index:
                switch_to_tab(context, self.index, panel=panel)
            target_path = (owner.freepicker_tabs[self.index].json_filepath or "").strip()
            if target_path:
                res = bpy.ops.freepicker.export_sets('EXEC_DEFAULT', filepath=target_path)
                if 'FINISHED' in res:
                    close_tab(context, self.index, panel=panel)
                    _redraw_all_screens(context)
                    return {'FINISHED'}
                return {'CANCELLED'}
            bpy.ops.freepicker.export_sets('INVOKE_DEFAULT', after_close_tab=self.index)
            return {'FINISHED'}

        if close_tab(context, self.index, panel=panel):
            _redraw_all_screens(context)
            return {'FINISHED'}
        return {'CANCELLED'}


_context_menu_index = {"value": -1}


def open_row_context_menu(context, index):
    _context_menu_index["value"] = index
    bpy.ops.wm.call_menu(name="FREEPICKER_MT_row_menu")


class FREEPICKER_OT_start_rename(bpy.types.Operator):
    """Rename this button in place"""
    bl_idname = "freepicker.start_rename"
    bl_label = "Rename Button"
    bl_options = {'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        panel = _active_panel["instance"]
        entry = get_layout_entry(context, self.index)
        if panel is None or entry is None:
            return {'CANCELLED'}
        try:
            panel.editing_index = self.index
            panel.edit_text = entry.name if (entry.show_name or entry.control_type != 'SELECTION') else ""
            panel.edit_cursor = len(panel.edit_text)
            panel.edit_select_start = None
            panel.edit_dragging_select = False
        except ReferenceError:
            _active_panel["instance"] = None
            return {'CANCELLED'}
        _redraw_all_screens(context)
        return {'FINISHED'}


class FREEPICKER_MT_row_menu(bpy.types.Menu):
    bl_idname = "FREEPICKER_MT_row_menu"
    bl_label = "Button"

    def draw(self, context):
        layout = self.layout
        layout.ui_units_x = 6.2
        idx = _context_menu_index["value"]
        mode, _ = _resolve_target_context(context)
        is_pose = (mode == 'POSE')
        add_label = "Add Bone" if is_pose else "Add Object"
        del_label = "Remove Bone" if is_pose else "Remove Object"

        panel = _active_panel["instance"]
        group = _get_broadcast_group(panel, idx)
        entry = get_layout_entry(context, idx)
        ctype = getattr(entry, "control_type", 'SELECTION') if entry is not None else 'SELECTION'

        if len(group) > 1:
            layout.label(text=f"{len(group)} selected", icon='INFO')
            layout.separator()

        if ctype == 'SELECTION':
            op = layout.operator("freepicker.update_set", text=add_label, icon='ADD')
            op.index = idx
            op2 = layout.operator("freepicker.remove_members", text=del_label, icon='TRASH')
            op2.index = idx

        if entry is not None:
            name_op = layout.operator("freepicker.start_rename", text="Rename", icon='EVENT_I')
            name_op.index = idx

        if ctype == 'SELECTION':
            layout.separator()
            shape_row = layout.row(align=True)
            current_shape = entry.shape if entry is not None else 'SQUARE'
            for shape_id, shape_icon in (
                ('SQUARE', 'MESH_PLANE'),
                ('CIRCLE', 'MESH_CIRCLE'),
                ('TRIANGLE', 'MESH_CONE'),
                ('STAR', 'SOLO_OFF'),
            ):
                sop = shape_row.operator("freepicker.set_shape", text="", icon=shape_icon,
                                          depress=(current_shape == shape_id))
                sop.index = idx
                sop.shape = shape_id

        if entry is not None:
            layout.separator()
            color_row = layout.row(align=True)
            color_row.label(text="", icon='COLOR')
            color_row.prop(entry, "color", text="")

        if len(group) > 1:
            layout.separator()
            al_row = layout.row(align=True)
            for al_mode, al_icon in (('LEFT', 'ALIGN_LEFT'), ('CENTER', 'ALIGN_CENTER'), ('RIGHT', 'ALIGN_RIGHT')):
                aop = al_row.operator("freepicker.align_selected", text="", icon=al_icon)
                aop.mode = al_mode

        if ctype == 'SELECTION':
            layout.separator()
            if entry is not None:
                layout.prop(entry, 'rotation_deg', text='Angle')
            angle_row = layout.row(align=True)
            for label, amount in (('-90', -90.0), ('-15', -15.0), ('+15', 15.0), ('+90', 90.0)):
                rop = angle_row.operator('freepicker.rotate_set', text=label)
                rop.index = idx
                rop.degrees = amount
            reset = layout.operator('freepicker.rotate_set', text='Reset', icon='LOOP_BACK')
            reset.index = idx
            reset.reset = True

        layout.separator()
        dupop = layout.operator("freepicker.duplicate_set",
                                text=(f"Duplicate ({len(group)})" if len(group) > 1
                                      else "Duplicate"), icon='DUPLICATE')
        dupop.index = idx

        delete_label = f"Delete ({len(group)})" if len(group) > 1 else "Delete"
        dop = layout.operator("freepicker.remove_set", text=delete_label, icon='X')
        dop.index = idx


# ---------------------------------------------------------------------------
# Left Toolbox (T) inside FreePicker Editor (Native Blender Icons)
# ---------------------------------------------------------------------------

class FREEPICKER_TL_cursor(bpy.types.WorkSpaceTool):
    bl_space_type = 'NODE_EDITOR'
    bl_idname = "freepicker.cursor_tool"
    bl_label = "2D Cursor"
    bl_description = "Click on canvas to place the 2D Cursor for spawning new buttons"
    bl_icon = "ops.generic.cursor"
    bl_widget = None
    bl_keymap = ()


# ---------------------------------------------------------------------------
# N-Panel Sidebar inside FreePicker Editor (Toggle with 'N')
# ---------------------------------------------------------------------------

class FREEPICKER_PT_sidebar(bpy.types.Panel):
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'UI'
    bl_category = "FreePicker"
    bl_label = "FreePicker"

    @classmethod
    def poll(cls, context):
        space = context.space_data
        return (space is not None and space.type == 'NODE_EDITOR'
                and getattr(space, "tree_type", None) == "FREEPICKER_NT_Editor")

    def draw(self, context):
        layout = self.layout
        panel = _active_panel.get("instance")
        is_edit = bool(getattr(panel, "edit_mode", True)) if panel is not None else True

        # Mode Switch
        row = layout.row(align=True)
        row.scale_y = 1.25
        row.operator(
            "freepicker.toggle_edit_mode",
            text="Edit Mode (Active)" if is_edit else "Normal Mode (Click to Edit)",
            icon='EDITMODE_HLT' if is_edit else 'LOCKED',
            depress=is_edit,
        )

        # In Normal Mode, show status + Layout File (Save / Export / Import)
        if not is_edit:
            col = layout.column(align=True)
            col.label(text="Normal Mode: Controls Active", icon='INFO')
            box_io = layout.box()
            box_io.label(text="Layout File", icon='FILE_FOLDER')
            io_row = box_io.row(align=True)
            io_row.operator("freepicker.save_sets", text="Save", icon='FILE_TICK')
            io_row.operator("freepicker.export_sets", text="Export", icon='EXPORT')
            io_row.operator("freepicker.import_sets", text="Import", icon='IMPORT')
            return

        # Creation section (Edit Mode only)
        box = layout.box()
        box.label(text="Create", icon='ADD')
        col = box.column(align=True)
        col.operator("freepicker.add_set", text="Add Button", icon='ADD')
        col.operator("freepicker.add_control", text="Add property", icon='OPTIONS')
        col.operator("freepicker.batch_generate", text="Multi Button", icon='MOD_ARRAY')

        # Selected Button section (Edit Mode only)
        box_sel = layout.box()
        box_sel.label(text="Selected Button", icon='HAND')
        selected = set(getattr(panel, "edit_selected", ())) if panel is not None else set()
        active_idx = getattr(panel, "edit_active_index", None) if panel is not None else None
        idx = active_idx if (active_idx in selected) else (min(selected) if selected else None)
        entry = get_layout_entry(context, idx) if idx is not None else None

        mode, _ = _resolve_target_context(context)
        is_pose = (mode == 'POSE')
        add_label = "Add Bone" if is_pose else "Add Object"
        del_label = "Remove Bone" if is_pose else "Remove Object"

        if entry is None:
            sub = box_sel.column()
            sub.enabled = False
            mem_row = sub.row(align=True)
            mem_row.operator("freepicker.update_set", text=add_label, icon='ADD')
            mem_row.operator("freepicker.remove_members", text=del_label, icon='TRASH')

            name_row = sub.row(align=True)
            name_row.label(text="Rename: (none)")

            shape_row = sub.row(align=True)
            for shape_id, shape_icon in (
                ('SQUARE', 'MESH_PLANE'),
                ('CIRCLE', 'MESH_CIRCLE'),
                ('TRIANGLE', 'MESH_CONE'),
                ('STAR', 'SOLO_OFF'),
            ):
                shape_row.operator("freepicker.set_shape", text="", icon=shape_icon)

            color_row = sub.row(align=True)
            color_row.label(text="Color", icon='COLOR')

            angle_row = sub.row(align=True)
            for label in ('-90', '-15', '+15', '+90'):
                angle_row.operator("freepicker.rotate_set", text=label)
            sub.operator("freepicker.rotate_set", text="Reset Rotate", icon='LOOP_BACK')

            act_row = sub.row(align=True)
            act_row.operator("freepicker.duplicate_set", text="Duplicate", icon='DUPLICATE')
            act_row.operator("freepicker.remove_set", text="Delete", icon='X')
        else:
            group = _get_broadcast_group(panel, idx)
            ctype = getattr(entry, "control_type", 'SELECTION')

            if len(group) > 1:
                box_sel.label(text=f"{len(group)} selected", icon='INFO')

            if ctype == 'SELECTION':
                mem_row = box_sel.row(align=True)
                op = mem_row.operator("freepicker.update_set", text=add_label, icon='ADD')
                op.index = idx
                op2 = mem_row.operator("freepicker.remove_members", text=del_label, icon='TRASH')
                op2.index = idx

            name_row = box_sel.row(align=True)
            name_row.prop(entry, "name", text="Rename")
            name_row.prop(
                entry, "show_name", text="",
                icon='HIDE_OFF' if entry.show_name else 'HIDE_ON',
            )

            if ctype == 'SELECTION':
                shape_row = box_sel.row(align=True)
                current_shape = entry.shape
                for shape_id, shape_icon in (
                    ('SQUARE', 'MESH_PLANE'),
                    ('CIRCLE', 'MESH_CIRCLE'),
                    ('TRIANGLE', 'MESH_CONE'),
                    ('STAR', 'SOLO_OFF'),
                ):
                    sop = shape_row.operator(
                        "freepicker.set_shape", text="", icon=shape_icon,
                        depress=(current_shape == shape_id),
                    )
                    sop.index = idx
                    sop.shape = shape_id

            color_row = box_sel.row(align=True)
            color_row.label(text="Color", icon='COLOR')
            color_row.prop(entry, "color", text="")

            if ctype == 'SELECTION':
                box_sel.prop(entry, "rotation_deg", text="Rotate")
                angle_row = box_sel.row(align=True)
                for label, amount in (('-90', -90.0), ('-15', -15.0), ('+15', 15.0), ('+90', 90.0)):
                    rop = angle_row.operator("freepicker.rotate_set", text=label)
                    rop.index = idx
                    rop.degrees = amount
                    rop.reset = False
                reset = box_sel.operator("freepicker.rotate_set", text="Reset Rotate", icon='LOOP_BACK')
                reset.index = idx
                reset.reset = True

            act_row = box_sel.row(align=True)
            dupop = act_row.operator(
                "freepicker.duplicate_set",
                text=(f"Duplicate ({len(group)})" if len(group) > 1 else "Duplicate"),
                icon='DUPLICATE',
            )
            dupop.index = idx
            dop = act_row.operator(
                "freepicker.remove_set",
                text=(f"Delete ({len(group)})" if len(group) > 1 else "Delete"),
                icon='X',
            )
            dop.index = idx

        # Alignment & Mirror section (Edit Mode only)
        box_al = layout.box()
        box_al.label(text="Align Selected", icon='ALIGN_CENTER')
        al_row = box_al.row(align=True)
        op_l = al_row.operator("freepicker.align_selected", text="Left", icon='ALIGN_LEFT')
        op_l.mode = 'LEFT'
        op_c = al_row.operator("freepicker.align_selected", text="Center", icon='ALIGN_CENTER')
        op_c.mode = 'CENTER'
        op_r = al_row.operator("freepicker.align_selected", text="Right", icon='ALIGN_RIGHT')
        op_r.mode = 'RIGHT'

        box_mir = layout.box()
        box_mir.label(text="Mirror Selected", icon='MOD_MIRROR')
        mir_row = box_mir.row(align=True)
        op_ml = mir_row.operator("freepicker.mirror_selected", text="Mirror Left", icon='BACK')
        op_ml.direction = 'LEFT'
        op_mr = mir_row.operator("freepicker.mirror_selected", text="Mirror Right", icon='FORWARD')
        op_mr.direction = 'RIGHT'

        # Background Image section (Edit Mode only)
        bg_owner = get_bg_owner(context)
        if bg_owner is not None:
            box_bg = layout.box()
            box_bg.label(text="Background Image", icon='IMAGE_DATA')
            box_bg.template_ID(bg_owner, "freepicker_bg_image", open="image.open")
            if getattr(bg_owner, "freepicker_bg_image", None) is not None:
                box_bg.prop(bg_owner, "freepicker_bg_scale", text="Size")
                row_xy = box_bg.row(align=True)
                row_xy.prop(bg_owner, "freepicker_bg_x", text="X")
                row_xy.prop(bg_owner, "freepicker_bg_y", text="Y")
                box_bg.prop(bg_owner, "freepicker_bg_opacity", text="Opacity", slider=True)

        # File Export / Import (Edit Mode only)
        box_io = layout.box()
        box_io.label(text="Layout File", icon='FILE_FOLDER')
        io_row = box_io.row(align=True)
        io_row.operator("freepicker.save_sets", text="Save", icon='FILE_TICK')
        io_row.operator("freepicker.export_sets", text="Export", icon='EXPORT')
        io_row.operator("freepicker.import_sets", text="Import", icon='IMPORT')


__all__ = [name for name in globals() if not name.startswith("__")]
