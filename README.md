# FreePicker

A floating, hand-drawn bone/object picker for Blender's Pose Mode (bones) and Object Mode.
Fully self-contained -- it keeps its own data (`freepicker_bone_sets` /
`freepicker_sets`) and never touches Blender's native "Bone Selection Sets"
feature, so it won't conflict with other addons built on that.

## Install (Blender 5.3+, Extensions Platform)

1. Zip this whole folder's **contents** (not the folder itself) so that
   `blender_manifest.toml` sits at the root of the zip.
2. In Blender: `Edit > Preferences > Get Extensions > (dropdown, top-right)
   Install from Disk...`, pick the provided ZIP.
3. Enable it, then open a 3D Viewport in Object or Pose Mode -- a **FreePicker**
   button appears in the viewport header.

## Requirements

Requires **Blender 5.3+**.

## Quick usage

- Click **FreePicker** in the viewport header to open the floating panel.
- Select bones/objects, click **+ Add From Selection** to create a button.
- **Edit Mode** (yellow toggle): drag buttons to move them, drag any corner
  handle to resize, double-click to rename, box-select several buttons to move
  or rotate them together.
- **Locked**: click a button to select its members; click-drag on empty
  canvas to box-select several buttons at once.
- Right-click any button: add/remove members, rename, change its color or
  shape (square / circle / triangle / star), rotate, or **Duplicate**.
- `Ctrl + Scroll` zooms the canvas, `MMB drag` pans it, plain `Scroll`
  moves the list.
- **Export/Import** save/load your layout (including position, size, shape, rotation
  and color) as a `.json` file.

## Duplicate multiple shapes

1. Switch to **Edit Mode** (yellow toggle).
2. Drag a selection rectangle across several picker buttons, or **Shift-click** to select multiple buttons.
3. **Right-click one of the selected buttons** and choose **Duplicate (N)**; alternatively press **Shift+D** while the cursor is over the FreePicker panel.
4. All copied buttons keep their original names, bone/object member assignments, colors, shapes, sizes and relative spacing.

## Smart Align / Magnetic Snapping

Use **Edit Mode**, then drag a shape (or a multi-selected shape group):

- **Ctrl + drag**: smart/magnetic snapping to other picker shapes (left/right/top/bottom edges, centers, and edge-to-edge adjacency).
- **Shift + drag**: locks to horizontal or vertical axis.
- **Alt + drag**: snaps the selection's top-left corner to a **10-unit grid**.

## Shape Rotation

- **Edit Mode**: select one or more picker shapes, then **drag the circular-arrow handle above any selected button** or press **R** to rotate.
- **Ctrl** snaps to 15-degree intervals; **Shift** enables fine rotation; **Alt** pivots around the active button instead of the group center.
- Right-click any button for numeric **Angle** input and quick **-90 / -15 / +15 / +90 / Reset** controls.
