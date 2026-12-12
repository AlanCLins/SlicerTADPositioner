# TAD Positioner

English | [Português](README.pt-BR.md)

3D Slicer extension to position mini-implants (TADs, temporary anchorage devices) and other 3D models (STL, PLY, OBJ) on CT scans. Other models can be, for example, an orthodontic button to show the surgeon where to bond it, or a guide.

Tested on 3D Slicer 5.12.3 (macOS).

![TAD Positioner in 3D Slicer](Screenshots/1.png)

## Modules

- **TAD Positioner** (Orthodontics): moves mini-implants (TADs) and other 3D models with handles in the 3D view (rings to rotate, arrows to move) and in the slice views (drag point, rotation circle, Shift + click), measures distances and saves the planning without the CT scan.

## Install

From the Extensions Manager (after publication): search for **TAD Positioner**.

Source code: https://github.com/AlanCLins/SlicerTADPositioner

Manually:

1. In Slicer, open **Edit > Application Settings > Modules**.
2. In **Additional module paths**, add the `TADPositioner` folder (the one that contains `TADPositioner.py`).
3. Restart Slicer.
4. The module is in **Orthodontics > TAD Positioner**.

## Models

- **Add STL...** accepts STL, PLY and OBJ, several at once. The dialog opens in the last folder used.
- The model is placed **at the position saved in the file**, so arches and guides stay aligned with the CT scan. Models over 30 mm arrive **locked**, so they are not dragged by accident; clear **Locked** to move them. If it is far away, use **Bring to slice center**, which moves it to the middle of the axial slice.
- The list shows **every model in the scene**, including those loaded with Add Data or dropped onto the window. The name is the file name.
- The model selected in the list is the one that moves.
- **Locked:** a locked model shows no handles and does not move. Models that enter the scene without the **Add STL...** button arrive locked; uncheck to move them.
- The module does not change model colors. The selected model has a thicker outline in the slice views.
- **Remove** asks for confirmation and does not delete the original file.
- **Eyes in the list:** each model has three eyes, clicked to show or hide it:
  - **3D:** the model in the 3D view;
  - **Slices:** its outline in the slice views;
  - **Margin:** a **safety margin of 0.75 mm**, drawn in the slice views as a transparent orange band around the model. The distance is measured in 3D, so it also holds near the tip and the head.
- **Create mini-implant...** generates a mini-implant with its own design (estimated shape, not a commercial product) from the thread length (4–20 mm), transmucosal height (0–6 mm) and diameter (1.2–2.5 mm). It appears in the list as, for example, `Ø1.5 × L8 × T2` (diameter × thread length × transmucosal) and starts where the three slices cross; a drawing in the window shows what each measurement means. Generating it takes from 15 seconds to 1 minute, depending on the computer. The head has a hexagon and a rectangular slot with rounded corners that fits a 0.019 × 0.025" wire.
- **Change size...** changes the measurements of a created mini-implant. It stays in the same place and at the same angle: the point where the thread meets the transmucosal part does not move.
- **CT scan in 3D** shows the CT scan in the 3D view, with the same **Preset** and **Shift** bar as the Volume Rendering module (Shift makes the bone more or less visible), so there is no need to switch modules. The first time, it uses the CT-Bone preset.

## Moving

### 3D view

| Handle | What it does |
| --- | --- |
| Rings | Rotate the model in each of the three planes |
| Arrows | Move the model along the axis |
| Shift + arrow | Moves only the lines (the rotation center) |
| Shift + ring | Rotates only the lines, without rotating the model; the **↺** button puts them back |
| The model itself | Drag to move it in the screen plane |

One axis (blue) follows the long axis of the model.

### Slice views

| Handle | What it does |
| --- | --- |
| Center point or the model itself | Drag to move the model in the slice plane |
| Blue circle | Drag to rotate the model in the slice plane |
| Shift + click | Brings the model to the clicked point without changing its angle; the rotation center lands on the point |

### Any view

- **Option** (Mac) or **Alt** (Windows) makes the movement slower.
- Clicking and dragging another unlocked model selects and moves it at once. In 3D, clicking a locked model in front (such as the maxilla) still rotates the camera.
- Turning **Adjust** off prevents any movement.

## Slices, measurements and planning

- **Colors:** each new mini-implant (created, added or duplicated) gets its own color: gray, cyan, orange, purple, pink, then green, blue, red, navy blue and mint green. Large models keep their color. Click the color square in the list to pick another one, or choose **Other color...** for any color. The color is the same in 3D and in the slices, is saved with the planning and can be undone.
- **Undo and redo:** the **↶ ↷** buttons, or Cmd + Z / Shift + Cmd + Z on Mac and Ctrl + Z / Shift + Ctrl + Z on Windows. It covers adding, creating, moving, rotating, bringing to the slice center, changing size, locking, duplicating and removing. A whole drag is one step. The history is cleared when the scene is closed.
- **Slices:** choose whether the slices stay still (default), follow the model or align to its long axis.
- **Measurements:** click two points to measure a distance.
- **Save planning:** saves the models, positions, names, locks and margins in a folder, without the CT scan. The dialog suggests a subfolder of the CT scan folder with date and time (for example `Planning 2026-11-21 14h30`); if that is not possible, it opens in the last folder used.
- **Resume:** open the CT scan and drag the `planning.mrml` file from the folder into Slicer.

## Language

The panel follows the Slicer language (Edit > Application Settings > Internationalization). If internationalization is off, it follows the preferred languages of the operating system. Available: English and Brazilian Portuguese.

To update the translation after changing module texts, run `python3 Utilities/update_translations.py`.

## Tests

In Slicer, with the module open, expand **Reload & Test** (developer mode) and click **Reload and Test**.

## Disclaimer

Planning support tool. It does not replace the clinician's review and it is not an approved medical device.

## Author and license

Alan Camara Lins (Brazil) – Instagram [@alancamaralins](https://www.instagram.com/alancamaralins/). MIT License (see `LICENSE.txt`).
