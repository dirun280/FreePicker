"""FreePicker — Clean dedicated 2D Rig Picker Editor with N-Panel controls, toolbox, and selection sets."""
bl_info = {
    "name": "FreePicker",
    "author": "FreePicker",
    "version": (1, 1, 0),
    "blender": (4, 0, 0),
    "location": "3D Viewport Header > FreePicker / Editor Type > FreePicker",
    "description": "Dedicated 2D Rig Picker editor with N-Panel sidebar, custom shapes, sliders, toggles, dropdowns, and triggers",
    "category": "Animation",
}

import bpy
from .core import (
    FREEPICKER_PG_BoneMember,
    FREEPICKER_PG_BoneSelectionSet,
    FREEPICKER_PG_ObjectMember,
    FREEPICKER_PG_ObjectSelectionSet,
    FREEPICKER_PG_Tab,
)
from .operators import (
    FREEPICKER_OT_toggle_edit_mode,
    FREEPICKER_OT_set_tool,
    FREEPICKER_OT_reset_view,
    FREEPICKER_OT_add,
    FREEPICKER_OT_add_control,
    FREEPICKER_OT_dropdown_choice,
    FREEPICKER_OT_batch_generate,
    FREEPICKER_OT_align_selected,
    FREEPICKER_OT_select,
    FREEPICKER_OT_update,
    FREEPICKER_OT_remove_members,
    FREEPICKER_OT_set_shape,
    FREEPICKER_OT_rotate,
    FREEPICKER_OT_duplicate,
    FREEPICKER_OT_mirror_selected,
    FREEPICKER_OT_remove,
    FREEPICKER_OT_save,
    FREEPICKER_OT_export,
    FREEPICKER_OT_import_choice,
    FREEPICKER_OT_import,
    FREEPICKER_OT_tab_select,
    FREEPICKER_OT_tab_new,
    FREEPICKER_OT_tab_close,
    FREEPICKER_OT_start_rename,
    FREEPICKER_MT_row_menu,
    FREEPICKER_TL_cursor,
    FREEPICKER_PT_sidebar,
)
from .panel import (
    FREEPICKER_NT_Editor,
    FREEPICKER_OT_open_window,
    FREEPICKER_OT_floating_panel,
    register_editor_hooks,
    unregister_editor_hooks,
    reset_floating_panel_state,
)


def _draw_viewport_header_button(self, context):
    if context.mode in {'OBJECT', 'POSE'}:
        row = self.layout.row(align=True)
        row.operator("freepicker.open_window", text="FreePicker", icon='RESTRICT_SELECT_OFF')


_CLASSES = (
    FREEPICKER_PG_BoneMember,
    FREEPICKER_PG_BoneSelectionSet,
    FREEPICKER_PG_ObjectMember,
    FREEPICKER_PG_ObjectSelectionSet,
    FREEPICKER_PG_Tab,
    FREEPICKER_NT_Editor,
    FREEPICKER_OT_open_window,
    FREEPICKER_OT_floating_panel,
    FREEPICKER_OT_toggle_edit_mode,
    FREEPICKER_OT_set_tool,
    FREEPICKER_OT_reset_view,
    FREEPICKER_OT_add,
    FREEPICKER_OT_add_control,
    FREEPICKER_OT_dropdown_choice,
    FREEPICKER_OT_batch_generate,
    FREEPICKER_OT_align_selected,
    FREEPICKER_OT_select,
    FREEPICKER_OT_update,
    FREEPICKER_OT_remove_members,
    FREEPICKER_OT_set_shape,
    FREEPICKER_OT_rotate,
    FREEPICKER_OT_duplicate,
    FREEPICKER_OT_mirror_selected,
    FREEPICKER_OT_remove,
    FREEPICKER_OT_save,
    FREEPICKER_OT_export,
    FREEPICKER_OT_import_choice,
    FREEPICKER_OT_import,
    FREEPICKER_OT_tab_select,
    FREEPICKER_OT_tab_new,
    FREEPICKER_OT_tab_close,
    FREEPICKER_OT_start_rename,
    FREEPICKER_MT_row_menu,
    FREEPICKER_PT_sidebar,
)


def register():
    for cls in _CLASSES:
        existing = getattr(bpy.types, cls.__name__, None)
        if existing is not None:
            try:
                bpy.utils.unregister_class(existing)
            except Exception:
                pass
        bpy.utils.register_class(cls)

    bpy.types.Object.freepicker_bone_sets = bpy.props.CollectionProperty(
        type=FREEPICKER_PG_BoneSelectionSet,
        override={'LIBRARY_OVERRIDABLE'},
    )
    bpy.types.Scene.freepicker_bone_sets = bpy.props.CollectionProperty(
        type=FREEPICKER_PG_BoneSelectionSet
    )
    bpy.types.Scene.freepicker_sets = bpy.props.CollectionProperty(
        type=FREEPICKER_PG_ObjectSelectionSet
    )
    from .core import register_bg_properties
    register_bg_properties()

    bpy.types.VIEW3D_HT_header.append(_draw_viewport_header_button)
    register_editor_hooks()
    try:
        bpy.utils.register_tool(FREEPICKER_TL_cursor, after={"builtin.select_box"}, separator=True)
    except Exception as exc:
        print('FreePicker: failed to register 2D Cursor tool:', exc)


def unregister():
    reset_floating_panel_state()
    try:
        bpy.utils.unregister_tool(FREEPICKER_TL_cursor)
    except Exception:
        pass
    unregister_editor_hooks()

    try:
        bpy.types.VIEW3D_HT_header.remove(_draw_viewport_header_button)
    except Exception:
        pass

    if hasattr(bpy.types.Object, "freepicker_bone_sets"):
        del bpy.types.Object.freepicker_bone_sets
    if hasattr(bpy.types.Scene, "freepicker_bone_sets"):
        del bpy.types.Scene.freepicker_bone_sets
    from .core import unregister_bg_properties
    unregister_bg_properties()
    if hasattr(bpy.types.Scene, "freepicker_sets"):
        del bpy.types.Scene.freepicker_sets

    for cls in reversed(_CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
