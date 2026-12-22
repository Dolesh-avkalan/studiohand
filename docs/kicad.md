# KiCad 10: live PCB adapter

Studiohand uses the official KiCad IPC API (KiPy), not a custom listener or the deprecated
SWIG pcbnew scripting interface. The person can watch the open PCB Editor while agents
inspect and modify a board. Manufacturing checks, 3D renders and exports use KiCad's own CLI.
KiCad 10 does **not** support live schematic IPC. Schematic workflows are file-based;
KiCad 11 changes API coverage but this adapter is targeted and tested against KiCad 10.

## Connect

1. Install KiCad 10.x and update Studiohand.
2. Source/dev installs: from the Studiohand folder, run
   `./.venv/Scripts/python.exe -m pip install -r requirements.txt` (Windows). The packaged build
   includes the pinned official `kicad-python` dependency.
3. In Studiohand **Programs**, add KiCad PCB Editor, usually
   `C:\Program Files\KiCad\10.0\bin\pcbnew.exe`. Name it `pcbnew`. Studiohand discovers
   the sibling `kicad-cli.exe` automatically. Adding the CLI itself also works for saved-file jobs.
4. Open or save a named PCB in KiCad. In PCB Editor open **Preferences → Plugins → Enable IPC API** (enable the
   API server), restart the PCB Editor if necessary. On Windows restore the intended PCB
   Editor and minimize any other PCB Editor windows.
5. Studiohand shows live connection status. For custom agent Python scripts, enable
   **Allow scripts** on the PCB Editor program row and confirm. The typed PCB tools don't
   need full Python permission.

The IPC API runs on KiCad's local named pipe (Windows) or local socket (Linux/macOS).
No network service, credentials or extra plugin installation is needed. An off or busy
editor can refuse a command; inspect the current board before retrying. Never close or
discard an existing board to make the API connect.

### Windows editor selection

Studiohand checks the actual Windows PCB Editor titles and process IDs before connecting.
It selects the foreground PCB Editor, or the only restored PCB Editor if another app
(such as chat) is in the foreground. It tries the selected process's official
`api-PID.sock` endpoint first and accepts the default endpoint only when the reported
board name matches the chosen window unambiguously. The status response lists detected
PCB Editor windows, the selected window and endpoint type. If the visible editor is untitled,
all editors are minimized, multiple restored editors are ambiguous, or the IPC reports a
different PCB, live commands refuse rather than touching the wrong board. Open/save a named
board in the intended window and minimize other editors. English PCB Editor window titles
are currently required for Windows verification. Saved-file CLI jobs are unchanged.

Some KiCad 10 Windows builds share the default named pipe across instances. If the
selected editor has no distinct reachable endpoint, save your work and manually close
other editors, then restart the intended editor. Studiohand never closes or switches
your documents automatically. Run `kicad status` after switching boards before editing.

## Agent commands

Use the configured command name (`studiohand-cli` or `python client/client.py`) and
the project's `--project SLUG`. `ID` below is the full board_id from `kicad status`,
which identifies the current board and editor session. All changes need `--why`.

| Need | Example |
|---|---|
| Connection, active board, ID | `kicad status` |
| Board inventory | `kicad inspect` |
| Pad positions and nets on a footprint | `kicad inspect --ref R1` |
| Page nets or tracks | `kicad inspect --kind tracks --limit 100 --offset 100` |
| 3D snapshot render returned as PNG | `kicad shot --board-id ID` |
| Create a blank board on disk | `kicad new @/final/Example.kicad_pcb --why "new board"` |
| Create a blank schematic on disk | `kicad new @/final/Example.kicad_sch --why "new schematic"` |
| Add rectangular board outline | `kicad outline --start 100 100 --end 140 130 --board-id ID --why "40x30 mm outline"` |
| Move/rotate existing footprint | `kicad move R1 --at 112 118 --rotation 90 --board-id ID --why "place R1"` |
| Route explicit track segments | `kicad route --net GND --points "112,118;120,118;120,130" --layer F.Cu --width 0.25 --board-id ID --why "route GND"` |
| Through via | `kicad via --net GND --at 120 130 --diameter 0.6 --drill 0.3 --board-id ID --why "GND via"` |
| Select footprints | `kicad select --refs R1,C1 --board-id ID --why "selection"` |
| Refill zones | `kicad refill --board-id ID --why "update pours"` |
| Custom PCB script | `kicad exec --code @pcb.py --board-id ID --why "add items"` |
| Save editable board version | `kicad save @/final/Example_v2.kicad_pcb --include-project --board-id ID --why "save version"` |

New-file commands create native files but do not open or close the editor for you.
Use the KiCad GUI to open those files or imported boards; KiCad 10 IPC cannot open,
create or close live documents. Use the existing KiCad schematic-to-PCB update workflow
to populate board footprints and nets before routing. Native design files can also be
transferred with Studiohand `put` and `get`.

Typed positioning and routing coordinates are mm. Routes use existing net names and
enabled copper layers; they are explicit segment creation rather than obstacle-aware
autorouting. Check connectivity and clearances, and use DRC. The board outline tool
refuses a board that already has Edge.Cuts graphics. Edits use KiCad's grouped commit
API and verify created item IDs; use KiCad Undo in the GUI if necessary.

### Full KiPy scripting

`board`, `kicad`, `Vector2`, `Angle` and `board_types` are provided. Full Python and
additional official KiPy classes can be imported after opting into Allow scripts. Use
`board.create_items`, `board.update_items`, etc. The wrapper opens and pushes or drops
one commit; don't start a nested commit or switch boards inside the script.
KiPy distances are nanometres (e.g. `Vector2.from_xy_mm(100, 100)`), and angles are
`Angle.from_degrees(90)`. Set `result` to JSON-friendly data for the agent.
Scripts run in a separate local Studiohand Python process, not inside the editor,
and are full trusted Python, not a sandbox. A timeout can leave a pending commit;
inspect the board and KiCad's undo history before retrying.

Example: add two silk-screen line segments to the live board:

```python
from kipy.board_types import BoardSegment, BoardLayer
segments = []
for a, b in [((105, 105), (115, 105)), ((115, 105), (115, 108))]:
    segment = BoardSegment()
    segment.layer = BoardLayer.BL_F_SilkS
    segment.start = Vector2.from_xy_mm(*a)
    segment.end = Vector2.from_xy_mm(*b)
    segment.attributes.stroke.width = 150_000
    segments.append(segment)
created = board.create_items(segments)
if len(created) != len(segments) or any(not x.id.value for x in created):
    raise RuntimeError("Some items were not created")
result = [x.id.value for x in created]
```

Available item types and limitations depend on KiCad version; e.g. KiCad 10 does not
have the KiCad 11 library-loading IPC APIs. Use existing footprint library tools
in KiCad rather than pretending a library ID lookup has worked.

## Checks and exports

Use `--input PATH` on a versioned saved native file, or (PCB only) use
`--live --board-id ID` to snapshot the in-memory board and project settings temporarily.
No live board is overwritten during these jobs. For projects referencing relative external
models or schematic sheets, use a saved source with the assets at their usual paths
if a temporary PCB snapshot cannot resolve them. For full project rule context save your
project settings and schematic; exported files are not an engineering safety certification.

| Need | Example (append --why) |
|---|---|
| PCB design rules | `kicad drc --live --board-id ID --output @/final/drc.json` |
| Schematic electrical rules | `kicad erc --input @/final/Example.kicad_sch --output @/final/erc.json` |
| Gerbers | `kicad export gerbers --live --board-id ID --layers F.Cu,B.Cu,F.Silkscreen,B.Silkscreen,F.Mask,B.Mask,F.Paste,B.Paste,Edge.Cuts --output @/final/gerbers` |
| Drill files | `kicad export drill --live --board-id ID --output @/final/drill` |
| 3D CAD / FreeCAD | `kicad export step --live --board-id ID --output @/final/Example.step` |
| Blender / Omniverse | `kicad export glb --live --board-id ID --output @/final/Example.glb` |
| Mesh | `kicad export stl --live --board-id ID --output @/final/Example.stl` |
| Placement CSV | `kicad export pos --live --board-id ID --output @/final/position.csv` |
| PCB PDF | `kicad export pcb-pdf --live --board-id ID --layers F.Cu,Edge.Cuts --output @/final/pcb.pdf` |
| Schematic PDF | `kicad export sch-pdf --input @/final/Example.kicad_sch --output @/final/schematic.pdf` |
| BOM | `kicad export bom --input @/final/Example.kicad_sch --output @/final/bom.csv` |
| Netlist | `kicad export netlist --input @/final/Example.kicad_sch --output @/final/board.net` |
| 3D PNG | `kicad render --live --board-id ID --output @/final/board.png` |

Use `--board-only` on 3D exports if component models are unavailable. Include all relevant
layers in Gerbers (the sample is two-layer; add inner copper for multilayer boards). Review
files in a Gerber viewer and confirm fabrication settings before sending them anywhere.
For DRC/ERC, `status: ok` means the report was generated; inspect `check_passed`, violation counts
and the JSON report. Missing external libraries/models can affect 3D and schematic outputs.
Outputs are staged, then copied to new version destinations; existing files/directories
are refused, and project/folder permissions apply. The preview is KiCad's native 3D render,
not a literal screenshot of the currently visible PCB canvas.

References: [KiCad IPC API](https://dev-docs.kicad.org/en/apis-and-binding/ipc-api/for-addon-developers/),
[KiCad Python API](https://docs.kicad.org/kicad-python-0.7.1/board.html),
[KiCad 10 CLI](https://docs.kicad.org/10.0/en/cli/cli.html).
