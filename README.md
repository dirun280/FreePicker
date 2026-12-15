# FreePicker

A dedicated, self-contained 2D Rig Picker Editor for Blender's **Pose Mode** (bones) and **Object Mode** (objects).
FreePicker stores its own data (`freepicker_bone_sets` / `freepicker_sets`) and never touches Blender's native selection sets, ensuring zero conflicts with other add-ons. Works with local rigs as well as **Linked** and **Library Override** armatures.

## Install (Blender Extensions)

1. Zip the contents of the `FreePicker` folder so that `blender_manifest.toml` sits at the root of the zip.

2. In Blender: `Edit > Preferences > Get Extensions > (top-right dropdown) Install from Disk...` and select the zip file.

3. Enable **FreePicker**.

## Requirements

* **Blender 5.0+** (uses `PoseBone.select`, tested on Blender 5.3).

## How to Open

* **Pop-Out Window**: Click **FreePicker** in the 3D Viewport header (in Object or Pose Mode). Clicking it again restores the window if minimized and auto-fits the view.

* **Docked Editor**: Switch any Blender area to **Editor Type > FreePicker**.

## Quick Usage

### Modes

* **Edit Mode**: Design your layout. Indicated by the black-and-yellow `EDIT MODE` bar in the header.

* **Click Mode (Normal Mode)**: Locked animation mode (`Click Mode` in the header). Click or marquee-drag to select bones/objects, and interact directly with Sliders, Toggles, Dropdowns, and Triggers.

### Navigation & Tabs

* `Scroll` to zoom, `Middle-Mouse Drag` to pan, `Home` (or **Reset** in the header) to frame all buttons—or center on the **2D Cursor** when the canvas is empty.

* **Multi-Tab Bar**: Click `+` to create a new tab, click a tab to switch, or `x` to close (prompts to Save or Discard if the tab has unsaved buttons).

### Creating Buttons & Rig Controls (`N` Sidebar > Create)

* **Add Button**: Select bones or objects in the 3D Viewport and click **Add Button**.

* **Multi Button**: Batch-generate multiple buttons from the current selection.

* **Rig Control**: Hover any rig property or operator in Blender's N-Panel, press `Ctrl+C` (or *Copy Python Command*), then click **Rig Control** to auto-create:

  * **Slider** (floating track + knob + value)

  * **On/Off Toggle**

  * **Dropdown** (Enum & custom property selector)

  * **Trigger Button** (one-click operator, e.g., Snap IK/FK)

### Editing, Tools & Shortcuts (Edit Mode)

* **Left Toolbox (`T`)**: Switch between **Select Box** and **2D Cursor** (new buttons and controls spawn at the 2D Cursor).

* **Pivot Point (Header)**: Choose **Bounding Box**, **Median Point**, **2D Cursor**, or **Individual Origins** for rotation and scaling.

* **Transforms & Handles**:

  * Drag buttons to move (`Ctrl`: smart alignment guides, `Shift`: axis lock, `Alt`: grid snap)

  * Drag corners to resize (`Shift`: keep aspect ratio, `Ctrl`: snap, `Alt`: resize from center)

  * Drag the rotation handle or press `R` to rotate (`Ctrl`: 15° snap, `Shift`: fine)

  * `G` Grab, `S` Scale, `Shift+D` Duplicate, `X` / `Delete` / `Backspace` Delete, Double-click to rename

* **Shapes, Align & Mirror (`N` Sidebar)**:

  * Shapes: **Square**, **Circle**, **Triangle**, **Star**

  * Align & Distribute tools for selected buttons

  * **Mirror Left / Right**: Mirrors selected buttons across the pivot and automatically flips `.L` / `.R` bone names and labels

* **Background Image**: Load a character/rig reference image onto the canvas with Scale, Offset X/Y, and Opacity controls.

### Save, Export & Import (JSON)

* **Save**: Quickly saves the active tab to its linked `.json` file.

* **Export / Import**: Save or load layouts (including positions, sizes, shapes, rotations, colors, rig controls, and background image settings) with **Replace** or **Append** options and fuzzy name matching.


## ❤️ Support & Donate (USDT) ❤️

If FreePicker helps your animation or rigging workflow and you'd like to support further development, donations via **USDT** are greatly appreciated!
🪙🪙🪙🪙🪙🪙🪙🪙🪙🪙
* **USDT (ERC20)**: `0x2d4B195A16158A53f3362b5e4D9f06Ba1286b16F`
* **USDT (OPBNB)**: `0xb26dcdade4cb58d454b1c9418f93698af5eb2ad8`

Thank you for using FreePicker!
