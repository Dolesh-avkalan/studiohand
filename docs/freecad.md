# FreeCAD: work in the open window

Studiohand connects to the GUI process the person is using. FreeCADCmd is not needed for this bridge.
There is no second/headless document: commands operate on the active document and the person can keep
watching the view. The first implementation connects one FreeCAD process per PC.

## Connect once (Windows or a development build)

1. Update Studiohand and open FreeCAD.
2. In Studiohand **Programs**, add the GUI executable, typically
   `C:\Program Files\FreeCAD <version>\bin\FreeCAD.exe`. Name it `freecad`. If setup found it already, use its row.
3. Press **Install bridge** beside FreeCAD. Copy the displayed command.
4. In FreeCAD, open **View → Panels → Python console**, paste the command and press Enter. The installer uses
   FreeCAD's own user data directory to add a small startup module. It starts the bridge in the current window.
5. Studiohand's FreeCAD row should change to **Listening** / show the active document. For trusted agents to run
   CAD Python scripts, click **Allow scripts** and confirm the warning. Read-only status, inspection and shots
   do not require this option.

The next time FreeCAD opens, the bridge starts on its own. **After updating Studiohand, restart Studiohand and then FreeCAD** (save your work first) to load the new bridge protocol. FreeCAD uses local port 9893; Omniverse uses 9892. If you previously installed the FreeCAD bridge from main, restart Studiohand then FreeCAD to refresh the old listener. Studiohand refreshes its bridge source when Studiohand restarts;
restart FreeCAD to load a new bridge version. To uninstall it, remove `StudiohandBridge` from the user `Mod` directory
(see `App.getUserAppDataDir()` in FreeCAD's console), close FreeCAD and reopen it. Removing FreeCAD from Studiohand's
program list also prevents its FreeCAD commands from being dispatched.

## Agent workflow

Use your configured command (`studiohand-cli` or `python client/client.py`) and include `--project PROJECT`
and `--pc NAME` if needed.

| Action | Example |
|---|---|
| Connection and open documents | `freecad status` |
| Inspect object names, types, shape bounds and selection | `freecad inspect` |
| Inspect individual properties | `freecad inspect Body` |
| Discover installed format handlers | `freecad formats` |
| Check shape validity and sketch/mesh diagnostics | `freecad validate` |
| See the current viewport | `freecad shot` |
| Start a new document without closing others | `freecad new Bracket` |
| Run a modeling script | `freecad exec --code @model.py --why "Create parametric bracket" --document Bracket` |
| Orient or frame the live view | `freecad view --view iso --fit` |
| Select objects by internal name | `freecad select Body,ImportedPart` |
| Recompute | `freecad recompute --document Bracket` |
| Undo / redo the last document transaction | `freecad undo --document Bracket` / `freecad redo --document Bracket` |
| Save a version | `freecad save @/final/Bracket_v1.FCStd` |
| Open an existing document | `freecad open @/final/Bracket_v1.FCStd` |
| Switch to an already-open document | `freecad activate Bracket` |
| Import geometry into the active document | `freecad import @/input/Imported.step --document Bracket` |
| Merge another editable native document | `freecad import @/input/Other.FCStd --document Bracket` |
| Export named objects to STEP | `freecad export @/final/Bracket.step --objects Body` |
| Export to STL | `freecad export @/final/Bracket.stl --objects Body` |
| Export all visible root objects | `freecad export @/final/Bracket.obj --all` |
| Choose a registered optional exporter | `freecad export @/final/Drawing.dxf --objects Page --handler TechDrawGui` |

Use internal document/object Names from status/inspect, not their editable labels. Exports default to the current
selection if no names are passed. Save and export refuse an existing destination unless `--overwrite` is explicit.
Incoming files can be transferred with Studiohand `put LOCAL --dest @/input/model.step`; outgoing files can
be retrieved with `get @/final/model.step`. Imports do not close other documents; for predictable behavior start
with `freecad new` for an isolated import or use the active-document guard. Exports stage files before publishing;
sidecars (for example OBJ materials) are reported with each filename and byte count and will never overwrite
existing sidecars. The primary output can be replaced only with explicit `--overwrite`; pick a fresh destination
for multi-file exports. `--all` uses visible root objects rather than every intermediate PartDesign feature.

Paths use Studiohand project and opened-folder permissions; `//` refers to the saved active FreeCAD document's directory.
The CLI returns a local PNG for shots, including over the connected MCP tool.

## Format support

- Native **FCStd**: `open` opens an editable document, `import` merges objects into the active
  document, and `save` preserves the full feature history.
- Native geometry exchange: **STEP/STP**, **IGES/IGS**, **BREP/BRP**. IGES may represent surfaces
  rather than a solid, depending on source geometry.
- Mesh exchange: **STL**, **OBJ**, **PLY**, **OFF**. These are meshes, not native parametric feature trees.
- Additional formats are discovered from the installed FreeCAD build/workbenches using `freecad formats`.
  Depending on installation these can include 3MF, DXF, SVG, GLB/glTF, IFC, DAE, point clouds, FEM meshes
  and TechDraw exports. Multiple handlers for the same suffix are selectable via `--handler`.
  Registration is not proof that the handler can process every object type; optional dependencies, settings,
  GUI dialogs, sidecar inputs and unusual assets can affect results. Optional handlers need Allow scripts.
  The core handlers above have automated export/import round-trip tests with real FreeCAD Python modules.
- **Full CAD Python** remains available with Allow scripts: use FreeCAD's native workbench APIs,
  Part/PartDesign, Sketcher, Mesh, Assembly, TechDraw, FEM or installed extensions as appropriate.
  Macro/script inputs are not executed by file import. For custom exporters that create nested asset trees,
  a trusted script can handle the layout deliberately.

Inspect imported object names, shape bounds, validity, solid count, sketch constraints and mesh facet counts;
use `freecad validate` before export and `freecad shot` for a visual check. Valid topology does not establish
load-bearing fitness or manufacturability. Imported/exported neutral geometry does not retain FCStd history.
Long-running scripts and converters can exceed the live-request timeout; inspect before retrying.
The bridge retries brief busy rejections only when the command was not queued, never an ambiguous timeout.

### Example modeling script

Start with a new test document (`freecad new Bracket`). Save this Python as `model.py` on the agent side:

```python
body = doc.addObject("PartDesign::Body", "Body")
sketch = doc.addObject("Sketcher::SketchObject", "BaseSketch")
body.addObject(sketch)
points = [App.Vector(0, 0, 0), App.Vector(60, 0, 0),
          App.Vector(60, 40, 0), App.Vector(0, 40, 0)]
for i in range(4):
    sketch.addGeometry(Part.LineSegment(points[i], points[(i + 1) % 4]), False)
# The geometry is initially unconstrained; add design constraints as appropriate.
doc.recompute()
pad = body.newObject("PartDesign::Pad", "Pad")
pad.Profile = sketch
pad.Length = 8
doc.recompute()
sketch.Visibility = False
Gui.activeDocument().activeView().viewAxonometric()
Gui.activeDocument().activeView().fitAll()
result = {"pad": pad.Name, "volume_mm3": pad.Shape.Volume}
```

Run the script with the command above, then inspect and take a screenshot. FreeCAD's API supplies sketches,
constraints, expressions, PartDesign features and assemblies directly; this bridge does not duplicate every
FreeCAD tool as a CLI action.

## What is protected

The existing Studiohand pairing, encryption, tier approvals, Pause and activity logging apply. The local FreeCAD
listener accepts only authenticated loopback requests; scripts and GUI operations are queued on the FreeCAD
main thread. Read, edit and file commands are separate tiers. **Allow scripts means the trusted agent can run
full Python as your Windows account**, including filesystem and network access; turn it off when you don't need it.
Use the dedicated file commands to keep outputs inside approved folders. Normal edits are wrapped in a FreeCAD
transaction, but arbitrary scripts that change multiple documents, save files or manage their own transactions
cannot be guaranteed reversible. Undo also includes edits the person made: inspect first.

A long FreeCAD operation may block its GUI temporarily, and Pause does not interrupt an operation already running.
If a timeout occurs, inspect the document before retrying. No queued edit is started after its server-side wait expires.
The bridge assumes a single active FreeCAD GUI process, not multiple independent instances.
