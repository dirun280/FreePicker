"""FreePicker core data structures, N-Panel control parsing/execution, selection helpers, and GPU primitives."""
import bpy
import blf
import gpu
import math
import json
import re
from gpu_extras.batch import batch_for_shader
from .rotation import rotate_point, normalize_degrees, group_rotation_pivot

DOUBLE_CLICK_THRESHOLD = 0.35

UNIFORM_SHADER = gpu.shader.from_builtin("UNIFORM_COLOR")
IMAGE_SHADER = gpu.shader.from_builtin("IMAGE_COLOR")

SHAPE_ITEMS = (
    ('SQUARE', "Square", "Rounded rectangle"),
    ('CIRCLE', "Circle", "Circle"),
    ('TRIANGLE', "Triangle", "Triangle"),
    ('STAR', "Star", "5-point star"),
)

CONTROL_TYPE_ITEMS = (
    ('SELECTION', "Selection", "Select bones or objects"),
    ('SLIDER', "Slider", "Bind a float/int property slider from N-Panel"),
    ('TOGGLE', "On/Off Toggle", "Bind a boolean On/Off property from N-Panel"),
    ('DROPDOWN', "Dropdown", "Bind an Enum or discrete preset selector from N-Panel"),
    ('TRIGGER', "Trigger Button", "Bind an N-Panel action button / operator (e.g., Snap IK/FK)"),
)

PROP_OWNER_ITEMS = (
    ('ARMATURE_OBJ', "Armature Object", "Property on the Armature Object"),
    ('ARMATURE_DATA', "Armature Data", "Property on Armature Data (bpy.data.armatures)"),
    ('OBJECT', "Object", "Property on a named Object"),
    ('SCENE', "Scene", "Property on the active Scene"),
)

_active_panel = {"instance": None}
_color_sync_guard = {"active": False}
_rotation_sync_guard = {"active": False}


def _effective_mode_and_obj(context):
    """Resolve active object and effective mode ('POSE' or 'OBJECT') consistently
    even when called from a separate FreePicker editor window or N-Panel."""
    obj = getattr(context, "object", None) or getattr(context, "active_object", None)
    if obj is None and getattr(context, "view_layer", None) is not None:
        obj = context.view_layer.objects.active
    mode = getattr(context, "mode", 'OBJECT')
    if obj is not None and obj.type == 'ARMATURE' and obj.mode == 'POSE':
        mode = 'POSE'
    elif mode not in {'POSE', 'OBJECT'}:
        mode = 'OBJECT'
    return mode, obj


def _get_broadcast_group(panel, index):
    if panel is not None:
        try:
            selected = set(panel.edit_selected)
        except ReferenceError:
            _active_panel["instance"] = None
            selected = set()
        if index in selected and len(selected) > 1:
            return selected
    return {index}


def get_pose_sets_owner(context, arm):
    """Return writable owner for POSE mode bone sets (falls back to Scene for linked/override rigs)."""
    if arm is not None and getattr(arm, "library", None) is None and getattr(arm, "override_library", None) is None:
        return arm
    scene = getattr(context, "scene", None)
    if (arm is not None and getattr(arm, "library", None) is None
            and len(getattr(arm, "freepicker_bone_sets", ())) > 0
            and (scene is None or len(getattr(scene, "freepicker_bone_sets", ())) == 0)):
        return arm
    return scene if scene is not None else arm


def get_layout_entry(context, index):
    mode, obj = _effective_mode_and_obj(context)
    if mode == 'POSE':
        owner = get_pose_sets_owner(context, obj) if (obj and obj.type == 'ARMATURE') else None
        if owner is not None and 0 <= index < len(owner.freepicker_bone_sets):
            return owner.freepicker_bone_sets[index]
    elif mode == 'OBJECT':
        scene = context.scene
        if 0 <= index < len(scene.freepicker_sets):
            return scene.freepicker_sets[index]
    return None


def get_active_collection(context):
    mode, obj = _effective_mode_and_obj(context)
    if mode == 'POSE':
        if obj and obj.type == 'ARMATURE':
            owner = get_pose_sets_owner(context, obj)
            if owner is not None:
                return owner.freepicker_bone_sets, 'bone_name'
    elif mode == 'OBJECT':
        return context.scene.freepicker_sets, 'obj_name'
    return None, None


def get_spawn_position(panel, fallback_y=0.0):
    """Return spawn position: uses 2D Cursor if Cursor tool is active in Edit Mode,
    otherwise falls back to default (0.0, fallback_y)."""
    if panel is not None:
        try:
            if getattr(panel, "edit_mode", True) and getattr(panel, "active_tool", 'BOX') == 'CURSOR':
                cx, cy = getattr(panel, "cursor_2d", (0.0, fallback_y))
                return float(cx), float(cy)
        except ReferenceError:
            _active_panel["instance"] = None
    return 0.0, float(fallback_y)


# ---------------------------------------------------------------------------
# N-Panel Control Binding Helpers (Slider / Toggle / Dropdown / Trigger)
# ---------------------------------------------------------------------------

def _split_top_level_args(arg_str):
    parts = []
    depth = 0
    quote = None
    cur = []
    for ch in arg_str:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
        else:
            if ch in ('"', "'"):
                quote = ch
                cur.append(ch)
            elif ch in "([{":
                depth += 1
                cur.append(ch)
            elif ch in ")]}":
                depth = max(0, depth - 1)
                cur.append(ch)
            elif ch == "," and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
    if cur:
        parts.append("".join(cur).strip())
    return [p for p in parts if p]


def _extract_attr_or_sub(tail):
    """Extract property name and clean data path from a Blender copied data path."""
    tail = tail.strip()
    if tail.startswith("."):
        tail = tail[1:]
    m_id = re.search(r'\["([^"]+)"\]\s*$', tail)
    if m_id:
        return m_id.group(1), tail
    m_sq = re.search(r"\['([^']+)'\]\s*$", tail)
    if m_sq:
        return m_sq.group(1), tail
    m_attr = re.search(r'([A-Za-z_][A-Za-z0-9_]*)\s*$', tail)
    if m_attr:
        return m_attr.group(1), tail
    return "Control", tail


def _resolve_owner(context, owner_kind, owner_name):
    mode, active_obj = _effective_mode_and_obj(context)
    if owner_kind == 'ARMATURE_OBJ':
        if owner_name and owner_name in bpy.data.objects:
            return bpy.data.objects[owner_name]
        if active_obj and active_obj.type == 'ARMATURE':
            return active_obj
        return None
    if owner_kind == 'ARMATURE_DATA':
        if owner_name and owner_name in bpy.data.armatures:
            return bpy.data.armatures[owner_name]
        if active_obj and active_obj.type == 'ARMATURE' and active_obj.data:
            return active_obj.data
        return None
    if owner_kind == 'OBJECT':
        if owner_name and owner_name in bpy.data.objects:
            return bpy.data.objects[owner_name]
        return active_obj
    if owner_kind == 'SCENE':
        return context.scene
    return None


def _eval_subpath(owner, data_path):
    """Traverse a Blender data path like pose.bones["ik_fk"].ik_stretch or ["IK_FK"]."""
    if owner is None or not data_path:
        return None, None
    path = data_path.strip()
    if path.startswith("."):
        path = path[1:]

    tokens = re.findall(r'\["([^"]+)"\]|\[\'([^\']+)\'\]|\[(\d+)\]|([A-Za-z_][A-Za-z0-9_]*)', path)
    if not tokens:
        return None, None

    curr = owner
    for i, tok in enumerate(tokens):
        is_last = (i == len(tokens) - 1)
        dq, sq, idx_s, attr = tok
        if dq or sq:
            key = dq or sq
            if is_last:
                return curr, ("ITEM", key)
            try:
                curr = curr[key]
            except Exception:
                return None, None
        elif idx_s:
            idx = int(idx_s)
            if is_last:
                return curr, ("INDEX", idx)
            try:
                curr = curr[idx]
            except Exception:
                return None, None
        elif attr:
            if is_last:
                return curr, ("ATTR", attr)
            try:
                curr = getattr(curr, attr)
            except Exception:
                return None, None
    return None, None


def resolve_control_target(context, sel_set):
    """Resolve (target_container, accessor_tuple, current_value) for a bound control."""
    owner = _resolve_owner(context, sel_set.prop_owner_kind, sel_set.prop_owner_name)
    container, accessor = _eval_subpath(owner, sel_set.prop_data_path)
    if container is None or accessor is None:
        return None, None, None
    kind, key = accessor
    try:
        if kind == "ITEM":
            val = container[key]
        elif kind == "INDEX":
            val = container[key]
        else:
            val = getattr(container, key)
        return container, accessor, val
    except Exception:
        return None, None, None


def write_control_value(context, sel_set, new_value):
    """Write value back to the bound property and trigger depsgraph/viewport updates."""
    container, accessor, cur = resolve_control_target(context, sel_set)
    if container is None or accessor is None:
        return False
    kind, key = accessor
    try:
        if isinstance(cur, bool):
            coerced = bool(new_value)
        elif isinstance(cur, int) and not isinstance(cur, bool):
            coerced = int(round(float(new_value)))
        elif isinstance(cur, float):
            coerced = float(new_value)
        else:
            coerced = new_value

        if kind in {"ITEM", "INDEX"}:
            container[key] = coerced
        else:
            setattr(container, key, coerced)

        if hasattr(container, "update_tag"):
            container.update_tag()
        _, obj = _effective_mode_and_obj(context)
        if obj is not None:
            obj.update_tag()
        if context.scene:
            context.scene.update_tag()
        if context.view_layer:
            context.view_layer.update()
        return True
    except Exception:
        return False


def execute_trigger_operator(context, sel_set):
    """Invoke/execute a bound Blender operator (e.g. Rigify IK/FK snap)."""
    op_id = (sel_set.op_idname or "").strip()
    if not op_id or "." not in op_id:
        return False
    mod_name, func_name = op_id.split(".", 1)
    op_mod = getattr(bpy.ops, mod_name, None)
    if op_mod is None:
        return False
    op_fn = getattr(op_mod, func_name, None)
    if op_fn is None:
        return False
    try:
        kwargs = json.loads(sel_set.op_kwargs_json) if sel_set.op_kwargs_json else {}
        if not isinstance(kwargs, dict):
            kwargs = {}
    except Exception:
        kwargs = {}
    try:
        op_fn('EXEC_DEFAULT', **kwargs)
        return True
    except Exception:
        try:
            op_fn('INVOKE_DEFAULT', **kwargs)
            return True
        except Exception:
            return False


def parse_dropdown_items(enum_items_json):
    if not enum_items_json:
        return []
    try:
        raw = json.loads(enum_items_json)
        out = []
        for item in raw:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                out.append((item[0], str(item[1])))
        return out
    except Exception:
        return []


def get_control_display_state(context, sel_set):
    """Return UI rendering metadata for Slider / Toggle / Dropdown / Trigger."""
    ctype = sel_set.control_type
    if ctype == 'TRIGGER':
        return {"valid": bool(sel_set.op_idname), "label": sel_set.name}

    container, accessor, val = resolve_control_target(context, sel_set)
    if container is None or accessor is None:
        return {"valid": False, "label": f"{sel_set.name} (!)", "ratio": 0.0, "value": None}

    if ctype == 'SLIDER':
        lo = float(sel_set.prop_min)
        hi = float(sel_set.prop_max)
        span = (hi - lo) if abs(hi - lo) > 1e-6 else 1.0
        try:
            fval = float(val)
        except Exception:
            fval = lo
        ratio = max(0.0, min(1.0, (fval - lo) / span))
        val_txt = f"{int(round(fval))}" if isinstance(val, int) else f"{fval:.2f}"
        return {
            "valid": True,
            "label": f"{sel_set.name}: {val_txt}",
            "val_txt": val_txt,
            "ratio": ratio,
            "value": fval,
        }

    if ctype == 'TOGGLE':
        bval = bool(val)
        return {
            "valid": True,
            "label": f"{sel_set.name}: {'ON' if bval else 'OFF'}",
            "value": bval,
        }

    if ctype == 'DROPDOWN':
        items = parse_dropdown_items(sel_set.enum_items_json)
        disp = str(val)
        for item_val, item_label in items:
            if item_val == val or str(item_val) == str(val):
                disp = item_label
                break
        lbl = f"{sel_set.name}: {disp}" if getattr(sel_set, "show_name", True) and sel_set.name else disp
        return {
            "valid": True,
            "label": lbl,
            "val_txt": disp,
            "value": val,
            "items": items,
        }

    return {"valid": True, "label": sel_set.name}


def parse_clipboard_for_control(context, raw_text):
    """Parse Blender's Ctrl+C (Copy Data Path / Copy Full Data Path / Copy Python Command)
    into a structured binding dictionary."""
    text = (raw_text or "").strip()
    if not text:
        return None

    # 1. Operator command: bpy.ops.some_cat.some_op(arg=1, ...)
    m_op = re.match(r'^bpy\.ops\.([a-zA-Z0-9_]+\.[a-zA-Z0-9_]+)\((.*)\)\s*$', text)
    if m_op:
        op_idname = m_op.group(1)
        arg_str = m_op.group(2).strip()
        kwargs = {}
        for part in _split_top_level_args(arg_str):
            if "=" in part:
                k, v = part.split("=", 1)
                k = k.strip()
                v = v.strip()
                try:
                    kwargs[k] = eval(v, {"__builtins__": None}, {"True": True, "False": False, "None": None})
                except Exception:
                    kwargs[k] = v.strip("\"'")
        nice_name = op_idname.split(".")[-1].replace("_", " ").title()
        return {
            "control_type": 'TRIGGER',
            "name": nice_name,
            "op_idname": op_idname,
            "op_kwargs_json": json.dumps(kwargs),
        }

    # 2. Full data path: bpy.data.objects["Rig"]... / bpy.data.armatures["Rig"]... / bpy.context...
    owner_kind = 'ARMATURE_OBJ'
    owner_name = ""
    sub_path = text

    m_obj = re.match(r'^bpy\.data\.objects\[(?:"([^"]+)"|\'([^\']+)\')\](.+)$', text)
    m_arm = re.match(r'^bpy\.data\.armatures\[(?:"([^"]+)"|\'([^\']+)\')\](.+)$', text)
    m_scn = re.match(r'^bpy\.data\.scenes\[(?:"([^"]+)"|\'([^\']+)\')\](.+)$', text)
    m_ctx_obj = re.match(r'^bpy\.context\.(?:active_object|object)(.+)$', text)
    m_ctx_bone = re.match(r'^bpy\.context\.active_pose_bone(.+)$', text)

    _, active_obj = _effective_mode_and_obj(context)

    if m_obj:
        owner_name = m_obj.group(1) or m_obj.group(2) or ""
        sub_path = m_obj.group(3)
        obj = bpy.data.objects.get(owner_name)
        owner_kind = 'ARMATURE_OBJ' if (obj and obj.type == 'ARMATURE') else 'OBJECT'
    elif m_arm:
        owner_kind = 'ARMATURE_DATA'
        owner_name = m_arm.group(1) or m_arm.group(2) or ""
        sub_path = m_arm.group(3)
    elif m_scn:
        owner_kind = 'SCENE'
        owner_name = m_scn.group(1) or m_scn.group(2) or ""
        sub_path = m_scn.group(3)
    elif m_ctx_obj:
        sub_path = m_ctx_obj.group(1)
        if active_obj:
            owner_name = active_obj.name
            owner_kind = 'ARMATURE_OBJ' if active_obj.type == 'ARMATURE' else 'OBJECT'
    elif m_ctx_bone:
        tail = m_ctx_bone.group(1)
        if active_obj and active_obj.type == 'ARMATURE':
            owner_kind = 'ARMATURE_OBJ'
            owner_name = active_obj.name
            pb = getattr(context, "active_pose_bone", None)
            if pb is None:
                selected_pbs = [b for b in active_obj.pose.bones if b.select]
                pb = selected_pbs[0] if selected_pbs else None
            if pb is not None:
                sub_path = f'pose.bones["{pb.name}"]{tail}'
            else:
                sub_path = tail
    else:
        if active_obj:
            owner_name = active_obj.name
            owner_kind = 'ARMATURE_OBJ' if active_obj.type == 'ARMATURE' else 'OBJECT'

    prop_label, clean_path = _extract_attr_or_sub(sub_path)
    owner = _resolve_owner(context, owner_kind, owner_name)
    container, accessor = _eval_subpath(owner, clean_path)
    if container is None or accessor is None:
        return None

    kind, key = accessor
    try:
        val = container[key] if kind in {"ITEM", "INDEX"} else getattr(container, key)
    except Exception:
        return None

    prop_min = 0.0
    prop_max = 1.0
    enum_items = []
    detected_type = 'SLIDER'

    # Inspect RNA property metadata if available
    rna_prop = None
    if kind == "ATTR" and hasattr(container, "bl_rna"):
        rna_prop = container.bl_rna.properties.get(key)
    elif kind == "ITEM" and hasattr(container, "id_properties_ui"):
        try:
            ui_data = container.id_properties_ui(key).as_dict()
            prop_min = float(ui_data.get("min", 0.0))
            prop_max = float(ui_data.get("max", 1.0))
            ui_items = ui_data.get("items")
            if ui_items:
                detected_type = 'DROPDOWN'
                for idx_it, it in enumerate(ui_items):
                    if isinstance(it, (list, tuple)):
                        ident = it[4] if len(it) > 4 else (it[0] if len(it) > 0 else idx_it)
                        lbl = it[1] if len(it) > 1 else str(ident)
                        enum_items.append([ident, str(lbl)])
                    else:
                        enum_items.append([idx_it, str(it)])
        except Exception:
            pass

    if rna_prop is not None:
        ptype = rna_prop.type
        if ptype == 'BOOLEAN':
            detected_type = 'TOGGLE'
        elif ptype == 'ENUM':
            detected_type = 'DROPDOWN'
            enum_items = [[it.identifier, it.name] for it in rna_prop.enum_items]
        elif ptype in {'FLOAT', 'INT'}:
            detected_type = 'SLIDER'
            prop_min = float(getattr(rna_prop, "soft_min", getattr(rna_prop, "hard_min", 0.0)))
            prop_max = float(getattr(rna_prop, "soft_max", getattr(rna_prop, "hard_max", 1.0)))
            if abs(prop_max - prop_min) < 1e-6:
                prop_max = prop_min + 1.0
    else:
        if isinstance(val, bool):
            detected_type = 'TOGGLE'
        elif isinstance(val, str):
            detected_type = 'DROPDOWN'
            enum_items = [[val, val]]
        elif enum_items:
            detected_type = 'DROPDOWN'
        elif isinstance(val, int):
            detected_type = 'SLIDER'
            if val > 1:
                prop_max = float(val)
        elif isinstance(val, float):
            detected_type = 'SLIDER'
            if val > 1.0:
                prop_max = float(val)
            elif val < 0.0:
                prop_min = float(val)

    return {
        "control_type": detected_type,
        "name": prop_label,
        "prop_owner_kind": owner_kind,
        "prop_owner_name": owner_name,
        "prop_data_path": clean_path,
        "prop_min": prop_min,
        "prop_max": prop_max,
        "enum_items_json": json.dumps(enum_items),
    }


# ---------------------------------------------------------------------------
# Property Group Callbacks
# ---------------------------------------------------------------------------

def _on_name_update(self, context):
    mark_active_tab_dirty(context)
    panel = _active_panel.get("instance")
    if panel is not None:
        try:
            panel.rebuild_rows(context)
        except ReferenceError:
            _active_panel["instance"] = None
    if getattr(context, "area", None) is not None:
        context.area.tag_redraw()


def _on_color_update(self, context):
    if _color_sync_guard["active"]:
        return
    mark_active_tab_dirty(context)
    panel = _active_panel["instance"]
    if panel is None:
        return
    try:
        selected = set(panel.edit_selected)
    except ReferenceError:
        _active_panel["instance"] = None
        return
    if len(selected) <= 1:
        try:
            panel.rebuild_rows(context)
        except ReferenceError:
            _active_panel["instance"] = None
        if getattr(context, "area", None) is not None:
            context.area.tag_redraw()
        return
    mode, obj = _effective_mode_and_obj(context)
    if mode == 'POSE':
        if not obj or obj.type != 'ARMATURE':
            return
        owner = get_pose_sets_owner(context, obj)
        sets = owner.freepicker_bone_sets if owner is not None else ()
    elif mode == 'OBJECT':
        sets = context.scene.freepicker_sets
    else:
        return
    my_index = next((i for i, item in enumerate(sets) if item == self), None)
    if my_index is None or my_index not in selected:
        return
    new_color = tuple(self.color)
    _color_sync_guard["active"] = True
    try:
        for idx in selected:
            if idx != my_index and 0 <= idx < len(sets):
                sets[idx].color = new_color
    finally:
        _color_sync_guard["active"] = False
    try:
        panel.rebuild_rows(context)
    except ReferenceError:
        _active_panel["instance"] = None
    if getattr(context, "area", None) is not None:
        context.area.tag_redraw()


def _on_rotation_update(self, context):
    if _rotation_sync_guard['active']:
        return
    mark_active_tab_dirty(context)
    panel = _active_panel['instance']
    if panel is None:
        return
    try:
        selected = set(panel.edit_selected)
    except ReferenceError:
        _active_panel['instance'] = None
        return
    mode, obj = _effective_mode_and_obj(context)
    if mode == 'POSE':
        if not obj or obj.type != 'ARMATURE':
            return
        owner = get_pose_sets_owner(context, obj)
        sets = owner.freepicker_bone_sets if owner is not None else ()
    elif mode == 'OBJECT':
        sets = context.scene.freepicker_sets
    else:
        return
    my_index = next((i for i, item in enumerate(sets) if item == self), None)
    if my_index is None or my_index not in selected:
        return
    target = normalize_degrees(self.rotation_deg)
    _rotation_sync_guard['active'] = True
    try:
        for idx in selected:
            if idx != my_index and 0 <= idx < len(sets):
                sets[idx].rotation_deg = target
        self.rotation_deg = target
    finally:
        _rotation_sync_guard['active'] = False
    try:
        panel.rebuild_rows(context)
    except ReferenceError:
        _active_panel['instance'] = None
    if getattr(context, "area", None) is not None:
        context.area.tag_redraw()


# ---------------------------------------------------------------------------
# Data Structures
# ---------------------------------------------------------------------------

class FREEPICKER_PG_BoneMember(bpy.types.PropertyGroup):
    bone_name: bpy.props.StringProperty(name="Bone Name")


class FREEPICKER_PG_BoneSelectionSet(bpy.types.PropertyGroup):
    name: bpy.props.StringProperty(name="Name", default="", update=_on_name_update)
    members: bpy.props.CollectionProperty(type=FREEPICKER_PG_BoneMember)
    color: bpy.props.FloatVectorProperty(
        name="Color", subtype='COLOR', size=4,
        min=0.0, max=1.0, default=(0.35, 0.65, 1.0, 1.0),
        update=_on_color_update,
    )
    pos_x: bpy.props.FloatProperty(name="Pos X", default=-1.0)
    pos_y: bpy.props.FloatProperty(name="Pos Y", default=-1.0)
    box_w: bpy.props.FloatProperty(name="Box Width", default=-1.0)
    box_h: bpy.props.FloatProperty(name="Box Height", default=-1.0)
    shape: bpy.props.EnumProperty(name="Shape", items=SHAPE_ITEMS, default='SQUARE')
    show_name: bpy.props.BoolProperty(name="Show Name", default=True, update=_on_name_update)
    rotation_deg: bpy.props.FloatProperty(
        name="Rotate",
        description="Button rotation angle in degrees",
        default=0.0,
        min=-360.0,
        max=360.0,
        soft_min=-180.0,
        soft_max=180.0,
        step=100,
        precision=1,
        update=_on_rotation_update,
    )

    control_type: bpy.props.EnumProperty(
        name="Control Type", items=CONTROL_TYPE_ITEMS, default='SELECTION'
    )
    prop_owner_kind: bpy.props.EnumProperty(
        name="Owner Kind", items=PROP_OWNER_ITEMS, default='ARMATURE_OBJ'
    )
    prop_owner_name: bpy.props.StringProperty(name="Owner Name", default="")
    prop_data_path: bpy.props.StringProperty(name="Data Path", default="")
    prop_min: bpy.props.FloatProperty(name="Min", default=0.0)
    prop_max: bpy.props.FloatProperty(name="Max", default=1.0)
    enum_items_json: bpy.props.StringProperty(name="Enum Items JSON", default="")
    op_idname: bpy.props.StringProperty(name="Operator ID", default="")
    op_kwargs_json: bpy.props.StringProperty(name="Operator Args JSON", default="{}")


class FREEPICKER_PG_ObjectMember(bpy.types.PropertyGroup):
    obj_name: bpy.props.StringProperty(name="Object Name")


class FREEPICKER_PG_ObjectSelectionSet(bpy.types.PropertyGroup):
    name: bpy.props.StringProperty(name="Name", default="", update=_on_name_update)
    members: bpy.props.CollectionProperty(type=FREEPICKER_PG_ObjectMember)
    color: bpy.props.FloatVectorProperty(
        name="Color", subtype='COLOR', size=4,
        min=0.0, max=1.0, default=(0.35, 0.85, 0.55, 1.0),
        update=_on_color_update,
    )
    pos_x: bpy.props.FloatProperty(name="Pos X", default=-1.0)
    pos_y: bpy.props.FloatProperty(name="Pos Y", default=-1.0)
    box_w: bpy.props.FloatProperty(name="Box Width", default=-1.0)
    box_h: bpy.props.FloatProperty(name="Box Height", default=-1.0)
    shape: bpy.props.EnumProperty(name="Shape", items=SHAPE_ITEMS, default='SQUARE')
    show_name: bpy.props.BoolProperty(name="Show Name", default=True, update=_on_name_update)
    rotation_deg: bpy.props.FloatProperty(
        name='Rotate', default=0.0,
        min=-360.0, max=360.0, soft_min=-180.0, soft_max=180.0,
        step=100, precision=1, update=_on_rotation_update)

    control_type: bpy.props.EnumProperty(
        name="Control Type", items=CONTROL_TYPE_ITEMS, default='SELECTION'
    )
    prop_owner_kind: bpy.props.EnumProperty(
        name="Owner Kind", items=PROP_OWNER_ITEMS, default='OBJECT'
    )
    prop_owner_name: bpy.props.StringProperty(name="Owner Name", default="")
    prop_data_path: bpy.props.StringProperty(name="Data Path", default="")
    prop_min: bpy.props.FloatProperty(name="Min", default=0.0)
    prop_max: bpy.props.FloatProperty(name="Max", default=1.0)
    enum_items_json: bpy.props.StringProperty(name="Enum Items JSON", default="")
    op_idname: bpy.props.StringProperty(name="Operator ID", default="")
    op_kwargs_json: bpy.props.StringProperty(name="Operator Args JSON", default="{}")




class FREEPICKER_PG_Tab(bpy.types.PropertyGroup):
    name: bpy.props.StringProperty(name="Tab Name", default="Untitled")
    json_filepath: bpy.props.StringProperty(name="JSON Filepath", default="")
    is_dirty: bpy.props.BoolProperty(name="Unsaved Changes", default=False)
    bone_sets: bpy.props.CollectionProperty(type=FREEPICKER_PG_BoneSelectionSet)
    obj_sets: bpy.props.CollectionProperty(type=FREEPICKER_PG_ObjectSelectionSet)
    bg_image: bpy.props.PointerProperty(name="Background Image", type=bpy.types.Image)
    bg_scale: bpy.props.FloatProperty(name="Size", default=1.0, min=0.05, max=20.0)
    bg_x: bpy.props.FloatProperty(name="Offset X", default=0.0)
    bg_y: bpy.props.FloatProperty(name="Offset Y", default=0.0)
    bg_opacity: bpy.props.FloatProperty(name="Opacity", default=0.85, min=0.0, max=1.0)
    pan_x: bpy.props.FloatProperty(name="Pan X", default=0.0)
    scroll_offset: bpy.props.FloatProperty(name="Scroll Offset", default=0.0)
    canvas_zoom: bpy.props.FloatProperty(name="Canvas Zoom", default=1.0)


# ---------------------------------------------------------------------------
# Selection Helpers
# ---------------------------------------------------------------------------

def pose_set_is_active(context, sel_set):
    if sel_set.control_type != 'SELECTION':
        return False
    _, arm = _effective_mode_and_obj(context)
    if not arm or arm.type != 'ARMATURE' or not sel_set.members:
        return False
    selected = {pb.name for pb in arm.pose.bones if pb.select}
    for m in sel_set.members:
        if m.bone_name in arm.pose.bones and m.bone_name not in selected:
            return False
    return True


def object_set_is_active(context, sel_set):
    if sel_set.control_type != 'SELECTION':
        return False
    if not sel_set.members:
        return False
    view_layer = getattr(context, "view_layer", None)
    if view_layer is None:
        return False
    selected = {o.name for o in view_layer.objects if o.select_get()}
    for m in sel_set.members:
        obj = bpy.data.objects.get(m.obj_name)
        if obj and obj.name in view_layer.objects and obj.name not in selected:
            return False
    return True


def apply_picker_selection(context, indices, extend=False):
    mode, obj = _effective_mode_and_obj(context)
    view_layer = getattr(context, "view_layer", None)

    if mode == 'POSE':
        arm = obj
        if not arm or arm.type != 'ARMATURE':
            return
        if not extend:
            for pb in arm.pose.bones:
                pb.select = False
            if arm.data:
                arm.data.bones.active = None

        last_bone = None
        for idx in indices:
            owner = get_pose_sets_owner(context, arm)
            if owner is None or not (0 <= idx < len(owner.freepicker_bone_sets)):
                continue
            sel_set = owner.freepicker_bone_sets[idx]
            if sel_set.control_type != 'SELECTION':
                continue
            for m in sel_set.members:
                pb = arm.pose.bones.get(m.bone_name)
                if pb:
                    pb.select = True
                    last_bone = pb.bone
        if last_bone and arm.data:
            arm.data.bones.active = last_bone

    elif mode == 'OBJECT':
        scene = context.scene
        if view_layer is None:
            return
        if not extend:
            for o in view_layer.objects:
                o.select_set(False)
            view_layer.objects.active = None

        last_obj = None
        for idx in indices:
            if not (0 <= idx < len(scene.freepicker_sets)):
                continue
            sel_set = scene.freepicker_sets[idx]
            if sel_set.control_type != 'SELECTION':
                continue
            for m in sel_set.members:
                o = bpy.data.objects.get(m.obj_name)
                if o and o.name in view_layer.objects:
                    o.select_set(True)
                    last_obj = o
        if last_obj:
            view_layer.objects.active = last_obj

    wm = getattr(context, "window_manager", None) or getattr(bpy.context, "window_manager", None)
    if wm is not None:
        for win in wm.windows:
            if win.screen is not None:
                for a in win.screen.areas:
                    a.tag_redraw()


# ---------------------------------------------------------------------------
# GPU Drawing Helpers
# ---------------------------------------------------------------------------

def dpi(value, context=None):
    ctx = context or bpy.context
    return value * ctx.preferences.system.ui_scale


def rgb01(rgb, alpha=1.0):
    return (rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0, alpha)


def rounded_rect_verts(x, y, w, h, radius, segments=6):
    r = max(0.0, min(radius, w / 2.0, h / 2.0))
    if r <= 0.5:
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]

    corners = [
        (x + w - r, y + h - r, 0.0, math.pi * 0.5),
        (x + r, y + h - r, math.pi * 0.5, math.pi),
        (x + r, y + r, math.pi, math.pi * 1.5),
        (x + w - r, y + r, math.pi * 1.5, math.pi * 2.0),
    ]
    verts = []
    for cx, cy, a0, a1 in corners:
        for i in range(segments + 1):
            a = a0 + (a1 - a0) * (i / segments)
            verts.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
    return verts


def draw_rounded_rect(x, y, w, h, radius, color):
    if w <= 0 or h <= 0:
        return
    verts = rounded_rect_verts(x, y, w, h, radius)
    cx, cy = x + w / 2.0, y + h / 2.0
    fan = [(cx, cy)] + verts
    indices = [(0, i + 1, i + 2) for i in range(len(verts) - 1)]
    indices.append((0, len(verts), 1))

    batch = batch_for_shader(UNIFORM_SHADER, "TRIS", {"pos": fan}, indices=indices)
    UNIFORM_SHADER.bind()
    UNIFORM_SHADER.uniform_float("color", color)
    gpu.state.blend_set("ALPHA")
    batch.draw(UNIFORM_SHADER)
    gpu.state.blend_set("NONE")


def draw_rounded_rect_outline(x, y, w, h, radius, color, width=1.0):
    if w <= 0 or h <= 0:
        return
    verts = rounded_rect_verts(x, y, w, h, radius)
    loop = verts + [verts[0]]
    batch = batch_for_shader(UNIFORM_SHADER, "LINE_STRIP", {"pos": loop})
    UNIFORM_SHADER.bind()
    UNIFORM_SHADER.uniform_float("color", color)
    gpu.state.blend_set("ALPHA")
    gpu.state.line_width_set(width)
    batch.draw(UNIFORM_SHADER)
    gpu.state.line_width_set(1.0)
    gpu.state.blend_set("NONE")


def draw_rotated_rounded_rect(x, y, w, h, radius, color, degrees,
                              *, outline=False, line_width=1.0):
    if w <= 0 or h <= 0:
        return
    verts = rounded_rect_verts(x, y, w, h, radius)
    center = (x + w * 0.5, y + h * 0.5)
    if degrees:
        verts = [rotate_point(p, center, degrees) for p in verts]
    UNIFORM_SHADER.bind()
    UNIFORM_SHADER.uniform_float("color", color)
    gpu.state.blend_set("ALPHA")
    if outline:
        gpu.state.line_width_set(line_width)
        batch = batch_for_shader(UNIFORM_SHADER, "LINE_STRIP",
                                 {"pos": verts + [verts[0]]})
        batch.draw(UNIFORM_SHADER)
        gpu.state.line_width_set(1.0)
    else:
        fan = [center] + verts
        indices = [(0, i + 1, i + 2) for i in range(len(verts) - 1)]
        indices.append((0, len(verts), 1))
        batch = batch_for_shader(UNIFORM_SHADER, "TRIS", {"pos": fan}, indices=indices)
        batch.draw(UNIFORM_SHADER)
    gpu.state.blend_set("NONE")


def draw_circle(cx, cy, radius, color, segments=32):
    if radius <= 0:
        return
    verts = [(cx + math.cos(2 * math.pi * i / segments) * radius,
              cy + math.sin(2 * math.pi * i / segments) * radius)
             for i in range(segments)]
    fan = [(cx, cy)] + verts
    indices = [(0, i + 1, i + 2) for i in range(segments - 1)]
    indices.append((0, segments, 1))
    batch = batch_for_shader(UNIFORM_SHADER, "TRIS", {"pos": fan}, indices=indices)
    UNIFORM_SHADER.bind()
    UNIFORM_SHADER.uniform_float("color", color)
    gpu.state.blend_set("ALPHA")
    batch.draw(UNIFORM_SHADER)
    gpu.state.blend_set("NONE")


def draw_circle_outline(cx, cy, radius, color, width=1.0, segments=32):
    if radius <= 0:
        return
    verts = [(cx + math.cos(2 * math.pi * i / segments) * radius,
              cy + math.sin(2 * math.pi * i / segments) * radius)
             for i in range(segments)]
    verts.append(verts[0])
    batch = batch_for_shader(UNIFORM_SHADER, "LINE_STRIP", {"pos": verts})
    UNIFORM_SHADER.bind()
    UNIFORM_SHADER.uniform_float("color", color)
    gpu.state.blend_set("ALPHA")
    gpu.state.line_width_set(width)
    batch.draw(UNIFORM_SHADER)
    gpu.state.line_width_set(1.0)
    gpu.state.blend_set("NONE")


def draw_triangle(p1, p2, p3, color):
    batch = batch_for_shader(UNIFORM_SHADER, "TRIS", {"pos": [p1, p2, p3]}, indices=[(0, 1, 2)])
    UNIFORM_SHADER.bind()
    UNIFORM_SHADER.uniform_float("color", color)
    gpu.state.blend_set("ALPHA")
    batch.draw(UNIFORM_SHADER)
    gpu.state.blend_set("NONE")


def draw_triangle_outline(p1, p2, p3, color, width=1.0):
    batch = batch_for_shader(UNIFORM_SHADER, "LINE_STRIP", {"pos": [p1, p2, p3, p1]})
    UNIFORM_SHADER.bind()
    UNIFORM_SHADER.uniform_float("color", color)
    gpu.state.blend_set("ALPHA")
    gpu.state.line_width_set(width)
    batch.draw(UNIFORM_SHADER)
    gpu.state.line_width_set(1.0)
    gpu.state.blend_set("NONE")


def _star_points(x, y, w, h, degrees=0.0):
    cx, cy = x + w / 2.0, y + h / 2.0
    outer_r = min(w, h) / 2.0
    inner_r = outer_r * 0.42
    pts = []
    for i in range(10):
        angle = math.pi / 2.0 + i * math.pi / 5.0
        r = outer_r if i % 2 == 0 else inner_r
        pts.append((cx + math.cos(angle) * r, cy + math.sin(angle) * r))
    if degrees:
        pts = [rotate_point(p, (cx, cy), degrees) for p in pts]
    return cx, cy, pts


def draw_star(x, y, w, h, color, degrees=0.0):
    cx, cy, pts = _star_points(x, y, w, h, degrees=degrees)
    fan = [(cx, cy)] + pts
    indices = [(0, i + 1, i + 2) for i in range(len(pts) - 1)]
    indices.append((0, len(pts), 1))
    batch = batch_for_shader(UNIFORM_SHADER, "TRIS", {"pos": fan}, indices=indices)
    UNIFORM_SHADER.bind()
    UNIFORM_SHADER.uniform_float("color", color)
    gpu.state.blend_set("ALPHA")
    batch.draw(UNIFORM_SHADER)
    gpu.state.blend_set("NONE")


def draw_star_outline(x, y, w, h, color, width=1.0, degrees=0.0):
    _, _, pts = _star_points(x, y, w, h, degrees=degrees)
    pts.append(pts[0])
    batch = batch_for_shader(UNIFORM_SHADER, "LINE_STRIP", {"pos": pts})
    UNIFORM_SHADER.bind()
    UNIFORM_SHADER.uniform_float("color", color)
    gpu.state.blend_set("ALPHA")
    gpu.state.line_width_set(width)
    batch.draw(UNIFORM_SHADER)
    gpu.state.line_width_set(1.0)
    gpu.state.blend_set("NONE")


def draw_lines(segments, color, width=1.2):
    verts = []
    for a, b in segments:
        verts.append(a)
        verts.append(b)
    batch = batch_for_shader(UNIFORM_SHADER, "LINES", {"pos": verts})
    UNIFORM_SHADER.bind()
    UNIFORM_SHADER.uniform_float("color", color)
    gpu.state.blend_set("ALPHA")
    gpu.state.line_width_set(width)
    batch.draw(UNIFORM_SHADER)
    gpu.state.line_width_set(1.0)
    gpu.state.blend_set("NONE")


def clip_text(text, font_size, max_width):
    if max_width <= 6:
        return ""
    blf.size(0, font_size)
    if blf.dimensions(0, text)[0] <= max_width:
        return text
    ellipsis = "..."
    ell_w = blf.dimensions(0, ellipsis)[0]
    if ell_w >= max_width:
        return ""
    out = ""
    for ch in text:
        if blf.dimensions(0, out + ch)[0] + ell_w > max_width:
            break
        out += ch
    return out + ellipsis


def char_index_at_x(text, font_size, text_x, mouse_x):
    blf.size(0, font_size)
    rel = mouse_x - text_x
    if rel <= 0:
        return 0
    best = 0
    for i in range(1, len(text) + 1):
        w = blf.dimensions(0, text[:i])[0]
        prev = blf.dimensions(0, text[:i - 1])[0]
        if rel < (prev + w) / 2.0:
            return i - 1
        best = i
    return best


def draw_text(x, y, text, font_size, color):
    blf.size(0, font_size)
    blf.color(0, *color)
    blf.position(0, x, y, 0)
    blf.draw(0, text)


def draw_text_vcenter(x, y, h, text, font_size, color, align_center_width=None):
    blf.size(0, font_size)
    _, text_h = blf.dimensions(0, "Hy")
    ty = y + (h - text_h) / 2.0
    tx = x
    if align_center_width is not None:
        tw, _ = blf.dimensions(0, text)
        tx = x + (align_center_width - tw) / 2.0
    draw_text(tx, ty, text, font_size, color)


def capture_rotation_layout(context, panel, group):
    _, _, canvas_width, _, _ = panel._canvas_geom()
    rows = {row['index']: row for row in panel.rows}
    originals = {}
    for index in sorted(group):
        entry = get_layout_entry(context, index)
        row = rows.get(index)
        if entry is None or row is None:
            continue
        x, y = panel.effective_pos(row)
        w, h = panel.effective_box(canvas_width, row)
        originals[index] = (float(x), float(y), float(w), float(h),
                            float(entry.rotation_deg))
    return originals


def apply_rotation_layout(context, originals, delta_degrees,
                          mode='CENTER', active_index=None, cursor_pos=None):
    if not originals:
        return 0
    pivot = group_rotation_pivot(
        originals, mode=mode, active_index=active_index, cursor_pos=cursor_pos
    )
    _rotation_sync_guard['active'] = True
    changed = 0
    try:
        for index, (x, y, w, h, start_angle) in originals.items():
            entry = get_layout_entry(context, index)
            if entry is None:
                continue
            if mode == 'INDIVIDUAL':
                entry.pos_x = x
                entry.pos_y = y
            else:
                cx, cy = x + w * 0.5, y + h * 0.5
                ncx, ncy = rotate_point((cx, cy), pivot, -delta_degrees)
                entry.pos_x = ncx - w * 0.5
                entry.pos_y = ncy - h * 0.5
            entry.rotation_deg = normalize_degrees(start_angle + delta_degrees)
            changed += 1
    finally:
        _rotation_sync_guard['active'] = False
    return changed




def _on_bg_update(self, context):
    mark_active_tab_dirty(context)
    wm = getattr(context, "window_manager", None) or getattr(bpy.context, "window_manager", None)
    if wm is not None:
        for win in wm.windows:
            if win.screen is not None:
                for a in win.screen.areas:
                    a.tag_redraw()


def register_bg_properties():
    bpy.types.Scene.freepicker_pivot = bpy.props.EnumProperty(
        name="Pivot",
        description="Pivot point for rotation and scaling in Edit Mode",
        items=(
            ('BOUNDBOX', "Bounding Box Center", "Pivot around bounding box center of selection", 'PIVOT_BOUNDBOX', 0),
            ('MEDIAN', "Median Point", "Pivot around average center of selected buttons", 'PIVOT_MEDIAN', 1),
            ('CURSOR', "2D Cursor", "Pivot around the 2D Cursor", 'PIVOT_CURSOR', 2),
            ('INDIVIDUAL', "Individual Origins", "Transform each button around its own center", 'PIVOT_INDIVIDUAL', 3),
        ),
        default='MEDIAN',
    )
    for cls in (bpy.types.Object, bpy.types.Scene):
        cls.freepicker_tabs = bpy.props.CollectionProperty(type=FREEPICKER_PG_Tab)
        cls.freepicker_active_tab = bpy.props.IntProperty(name="Active Tab", default=0, min=0)
        cls.freepicker_bg_image = bpy.props.PointerProperty(
            name="Background Image",
            type=bpy.types.Image,
            update=_on_bg_update,
        )
        cls.freepicker_bg_scale = bpy.props.FloatProperty(
            name="Size",
            default=1.0,
            min=0.05,
            max=20.0,
            soft_min=0.1,
            soft_max=5.0,
            step=5,
            precision=2,
            update=_on_bg_update,
        )
        cls.freepicker_bg_x = bpy.props.FloatProperty(
            name="Offset X",
            default=0.0,
            step=100,
            precision=1,
            update=_on_bg_update,
        )
        cls.freepicker_bg_y = bpy.props.FloatProperty(
            name="Offset Y",
            default=0.0,
            step=100,
            precision=1,
            update=_on_bg_update,
        )
        cls.freepicker_bg_opacity = bpy.props.FloatProperty(
            name="Opacity",
            default=0.85,
            min=0.0,
            max=1.0,
            subtype='FACTOR',
            update=_on_bg_update,
        )


def unregister_bg_properties():
    if hasattr(bpy.types.Scene, "freepicker_pivot"):
        delattr(bpy.types.Scene, "freepicker_pivot")
    for cls in (bpy.types.Object, bpy.types.Scene):
        for attr in (
            "freepicker_tabs",
            "freepicker_active_tab",
            "freepicker_bg_image",
            "freepicker_bg_scale",
            "freepicker_bg_x",
            "freepicker_bg_y",
            "freepicker_bg_opacity",
        ):
            if hasattr(cls, attr):
                delattr(cls, attr)


def get_bg_owner(context):
    mode, obj = _effective_mode_and_obj(context)
    if mode == 'POSE' and obj is not None and obj.type == 'ARMATURE':
        return get_pose_sets_owner(context, obj)
    return getattr(context, "scene", None)


def draw_bg_image(sx0, sy_bot, sx1, sy_top, img, opacity=0.85):
    if img is None or opacity <= 0.0:
        return
    try:
        tex = gpu.texture.from_image(img)
    except Exception:
        return
    if tex is None:
        return
    verts = ((sx0, sy_bot), (sx1, sy_bot), (sx1, sy_top), (sx0, sy_top))
    uvs = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
    indices = ((0, 1, 2), (2, 3, 0))
    batch = batch_for_shader(
        IMAGE_SHADER, "TRIS",
        {"pos": verts, "texCoord": uvs},
        indices=indices,
    )
    IMAGE_SHADER.bind()
    IMAGE_SHADER.uniform_sampler("image", tex)
    IMAGE_SHADER.uniform_float("color", (1.0, 1.0, 1.0, float(opacity)))
    gpu.state.blend_set("ALPHA")
    batch.draw(IMAGE_SHADER)
    gpu.state.blend_set("NONE")




def get_tab_owner(context):
    mode, obj = _effective_mode_and_obj(context)
    if mode == 'POSE' and obj is not None and obj.type == 'ARMATURE':
        return obj, 'POSE'
    return getattr(context, "scene", None), 'OBJECT'


def mark_active_tab_dirty(context):
    owner, _ = get_tab_owner(context)
    if owner is None or len(owner.freepicker_tabs) == 0:
        return
    idx = max(0, min(owner.freepicker_active_tab, len(owner.freepicker_tabs) - 1))
    try:
        owner.freepicker_tabs[idx].is_dirty = True
    except Exception:
        pass


def _copy_set_entry(src, dst, is_pose):
    dst.name = src.name
    _color_sync_guard["active"] = True
    try:
        dst.color = tuple(src.color)
    finally:
        _color_sync_guard["active"] = False
    dst.pos_x = src.pos_x
    dst.pos_y = src.pos_y
    dst.box_w = src.box_w
    dst.box_h = src.box_h
    dst.shape = src.shape
    dst.show_name = src.show_name
    _rotation_sync_guard["active"] = True
    try:
        dst.rotation_deg = src.rotation_deg
    finally:
        _rotation_sync_guard["active"] = False
    dst.control_type = src.control_type
    dst.prop_owner_kind = src.prop_owner_kind
    dst.prop_owner_name = src.prop_owner_name
    dst.prop_data_path = src.prop_data_path
    dst.prop_min = src.prop_min
    dst.prop_max = src.prop_max
    dst.enum_items_json = src.enum_items_json
    dst.op_idname = src.op_idname
    dst.op_kwargs_json = src.op_kwargs_json
    dst.members.clear()
    attr = 'bone_name' if is_pose else 'obj_name'
    for m in src.members:
        nm = dst.members.add()
        setattr(nm, attr, getattr(m, attr))


def sync_active_tab_from_live(context, panel=None):
    owner, mode = get_tab_owner(context)
    if owner is None or len(owner.freepicker_tabs) == 0:
        return
    idx = max(0, min(owner.freepicker_active_tab, len(owner.freepicker_tabs) - 1))
    tab = owner.freepicker_tabs[idx]
    is_pose = (mode == 'POSE')
    live_sets = owner.freepicker_bone_sets if is_pose else owner.freepicker_sets
    tab_sets = tab.bone_sets if is_pose else tab.obj_sets

    tab_sets.clear()
    for s in live_sets:
        dst = tab_sets.add()
        _copy_set_entry(s, dst, is_pose)

    tab.bg_image = getattr(owner, "freepicker_bg_image", None)
    tab.bg_scale = float(getattr(owner, "freepicker_bg_scale", 1.0))
    tab.bg_x = float(getattr(owner, "freepicker_bg_x", 0.0))
    tab.bg_y = float(getattr(owner, "freepicker_bg_y", 0.0))
    tab.bg_opacity = float(getattr(owner, "freepicker_bg_opacity", 0.85))
    if panel is not None:
        try:
            tab.pan_x = float(panel.pan_x)
            tab.scroll_offset = float(panel.scroll_offset)
            tab.canvas_zoom = float(panel.canvas_zoom)
        except ReferenceError:
            pass


def _load_tab_to_live(context, tab, panel=None):
    owner, mode = get_tab_owner(context)
    if owner is None or tab is None:
        return
    is_pose = (mode == 'POSE')
    live_sets = owner.freepicker_bone_sets if is_pose else owner.freepicker_sets
    tab_sets = tab.bone_sets if is_pose else tab.obj_sets

    live_sets.clear()
    for s in tab_sets:
        dst = live_sets.add()
        _copy_set_entry(s, dst, is_pose)

    owner.freepicker_bg_image = tab.bg_image
    owner.freepicker_bg_scale = float(tab.bg_scale)
    owner.freepicker_bg_x = float(tab.bg_x)
    owner.freepicker_bg_y = float(tab.bg_y)
    owner.freepicker_bg_opacity = float(tab.bg_opacity)
    if panel is not None:
        try:
            panel.pan_x = float(tab.pan_x)
            panel.scroll_offset = float(tab.scroll_offset)
            panel.canvas_zoom = max(panel.zoom_min, min(panel.zoom_max, float(tab.canvas_zoom)))
            panel.edit_selected = set()
            panel.edit_active_index = None
            panel.editing_index = None
            panel.rebuild_rows(context)
        except ReferenceError:
            pass


def ensure_default_tab(context, panel=None):
    owner, _ = get_tab_owner(context)
    if owner is None:
        return None
    if len(owner.freepicker_tabs) == 0:
        try:
            tab = owner.freepicker_tabs.add()
        except TypeError:
            return None
        tab.name = "Untitled"
        _, mode = get_tab_owner(context)
        live_sets = owner.freepicker_bone_sets if mode == 'POSE' else owner.freepicker_sets
        has_content = (len(live_sets) > 0) or (getattr(owner, "freepicker_bg_image", None) is not None)
        tab.is_dirty = bool(has_content)
        owner.freepicker_active_tab = 0
        sync_active_tab_from_live(context, panel)
    return owner


def switch_to_tab(context, new_index, panel=None):
    owner = ensure_default_tab(context, panel)
    if owner is None or len(owner.freepicker_tabs) == 0:
        return False
    new_index = max(0, min(int(new_index), len(owner.freepicker_tabs) - 1))
    if new_index == owner.freepicker_active_tab:
        return True
    sync_active_tab_from_live(context, panel)
    owner.freepicker_active_tab = new_index
    _load_tab_to_live(context, owner.freepicker_tabs[new_index], panel)
    return True


def create_new_tab(context, name="", panel=None, switch=True):
    owner = ensure_default_tab(context, panel)
    if owner is None:
        return None
    if switch:
        sync_active_tab_from_live(context, panel)
    try:
        tab = owner.freepicker_tabs.add()
    except TypeError:
        return None
    tab.name = name or "Untitled"
    tab.is_dirty = False
    tab.bg_scale = 1.0
    tab.bg_opacity = 0.85
    tab.canvas_zoom = 1.0
    new_idx = len(owner.freepicker_tabs) - 1
    if switch:
        owner.freepicker_active_tab = new_idx
        _load_tab_to_live(context, tab, panel)
        if panel is not None:
            try:
                panel.reset_view(context)
            except ReferenceError:
                pass
    return new_idx


def close_tab(context, tab_index, panel=None):
    owner = ensure_default_tab(context, panel)
    if owner is None or len(owner.freepicker_tabs) <= 1:
        return False
    if not (0 <= tab_index < len(owner.freepicker_tabs)):
        return False
    sync_active_tab_from_live(context, panel)
    cur = owner.freepicker_active_tab
    owner.freepicker_tabs.remove(tab_index)
    if cur == tab_index:
        next_idx = max(0, min(tab_index, len(owner.freepicker_tabs) - 1))
        owner.freepicker_active_tab = next_idx
        _load_tab_to_live(context, owner.freepicker_tabs[next_idx], panel)
    elif cur > tab_index:
        owner.freepicker_active_tab = cur - 1
    return True


__all__ = [name for name in globals() if not name.startswith("__")]
