# Omniverse (experimental)

This native adapter talks to **the currently open Kit application's USD stage**, not a separate headless process. It is intended for evaluating Kit 111.1 EA2 (Base Editor) and compatible Kit builds exposing `omni.usd`. SDK compatibility is not yet certified; validate on the intended machine.

## Install

1. Download and extract NVIDIA's [Kit SDK for Windows x86-64](https://github.com/NVIDIA-Omniverse/omniverse-kit#downloads) to a short writable directory, e.g. `C:\OmniverseKit`. Launch the editor once with `omni.app.editor.base.bat` and confirm it opens. EA2 has preview limitations; it is not a production migration target.
2. Update Studiohand's **gateway and client/MCP** to the revision containing this adapter. To test from source on Windows follow [Run it from source](../README.md#more) (exit the installed Studiohand first so the source instance can use the same local service port and settings). Don't move or replace the settings folder. Existing pairing and permissions remain in effect.
3. The Studiohand repository contains `omniverse_addon/studiohand.omniverse/`. Copy the **entire** folder to a directory dedicated to user-approved Kit extensions, for example `C:\OmniverseKit\studiohand-exts\studiohand.omniverse\`. It has `config/extension.toml` and `studiohand_omniverse/`. Do not copy it into `apps/` or replace NVIDIA's files.
4. Save open work first. Close Kit and start it from the installation directory in PowerShell with the approved extension path:

   ```powershell
   Set-Location C:\OmniverseKit
   .\omni.app.editor.base.bat --ext-folder "C:\OmniverseKit\studiohand-exts" --enable studiohand.omniverse
   ```

   Alternatively add the parent folder to Kit's Extension Manager search paths and enable **Studiohand Omniverse Bridge** there, if the build exposes that UI. Disable the extension to disconnect. The adapter is intentionally opt-in: Studiohand cannot silently enable it.
5. Use Studiohand's CLI or MCP. The SDK's batch launcher is not used by the live adapter once the extension is running.

Use the same Windows user account for Kit and Studiohand. If Studiohand's settings have a custom `STUDIOHAND_HOME`, launch Kit with the same environment variable. The bridge generates a fresh private descriptor in Studiohand's settings directory; never paste, transfer or commit it.

## Commands

```text
studiohand omniverse status
studiohand omniverse scene --limit 50
studiohand omniverse inspect --prim /World
studiohand omniverse preview --stage-id ID_FROM_STATUS --name DemoCube --shape cube --position 0 0 0 --size 1 --why "Test live session layer authoring"
studiohand omniverse inspect --prim /StudiohandPreview_DemoCube
```

The same arguments work with the MCP tools. Status, scene, inspect and shot are read-only. Preview is a tier B command and goes through the existing Studiohand permission and approval settings.

Preview creates a *new*, uniquely named root prim in the current stage's session layer (not the user's root layer). It refuses to overwrite an existing prim or edit a different stage, and never explicitly saves anything to disk. The size is cube side length or sphere diameter; placement is in stage units. Preview is **not** a full Kit undo integration: remove unwanted previews in Kit or discard the session. Open a blank unsaved stage for the first test. No generic remote Python, file opens, payload/reference imports, arbitrary deletion, real sensor control or physics authoring are exposed.

## Managed digital twin (v0.2)

Save any existing work and use an empty stage for the first run. Update both Studiohand and the extension to the same revision, then restart the two applications. On an existing source setup, with the apps closed:

```powershell
Set-Location C:\StudiohandDev
git pull --ff-only
Copy-Item -Recurse -Force .\omniverse_addon\studiohand.omniverse\* C:\OmniverseKit\studiohand-exts\studiohand.omniverse\
C:\StudiohandDev\.venv\Scripts\python.exe C:\StudiohandDev\app\main.py
```

Launch Kit as above in another PowerShell. Confirm `adapter_version` is `0.3.4` in status. Replace ID below with the current stage ID, and export only to an approved project location.

```text
studiohand omniverse build --stage-id ID --why "Build three-station manufacturing demo"
studiohand omniverse frame --prim /StudiohandTwin --stage-id ID --why "Frame the cell"
studiohand omniverse shot
studiohand omniverse tick --step 15 --stage-id ID --why "Simulate a vision-station alarm"
studiohand omniverse inspect --prim /StudiohandTwin/Machines/Vision
studiohand omniverse export --stage-id ID --dest @/final/FactoryTwin_v001.usda --why "Save a snapshot"
studiohand omniverse undo --stage-id ID --why "Restore the previous managed transaction"
```

The 13 x 8 m demo includes a conveyor, three machine stations, safety rails, parcels, physically scaled geometry, USD Preview Surface materials, and simulated temperature, vibration, throughput and status attributes. Tick is **deterministic simulated data** with parcel positions and color-coded indicators; it is not live sensor data, physical equipment control, or physics simulation. Step 0 is normal, and step 15 demonstrates an alarm.

For custom geometry, `edit --ops` accepts a JSON list (inline or `@operations.json`, read by the client). For example:

```json
[
  {"op":"create","path":"Fixtures","kind":"group"},
  {"op":"create","path":"Fixtures/Bench","kind":"cube","position":[0,2,0.5],"scale":[2,1,1],"color":[0.2,0.4,0.6]},
  {"op":"update","path":"Fixtures/Bench","color":[0.6,0.4,0.2]}
]
```

Paths are relative to /StudiohandTwin, with the Materials namespace reserved. Create parents before children. Kinds: group, cube, sphere, cylinder, cone, light. Sizes and positions are in meters, rotations in degrees, colors in linear RGB. A batch is prepared in a temporary USD stage and committed into an isolated anonymous session sublayer only if all operations succeed. The adapter retains up to 12 undo snapshots; it refuses a colliding root, stale stage or modified managed layer. This is adapter undo, not Kit's native undo. Export writes only that layer as a new USDA file (tier C), and never overwrites an existing destination. Restarting Kit loses unsaved anonymous session content and undo history, so export first. Viewport framing/capture depends on installed viewport utilities. v0.2.0 was verified live on Kit 111.1 EA2 for build, inspect, frame, telemetry, undo and export; capture returned an ambiguous missing/oversized PNG error. v0.2.1 improves capture completion, Windows path handling, optional resizing and error diagnostics; revalidate capture on Kit.

## Real-time simulation and physics (v0.3)

The v0.3 live Kit 111.1 EA2 smoke verified in-memory viewport capture, USD physics schema authoring, basic solver gravity/collision, continuous telemetry, pause/resume/single-step/stop/reset and export. Native PhysX was installed but the older ownership API was missing; v0.3.1 added a physics-core compatibility path, but the installed EA2 physics extension lacked that module. v0.3.2 additionally checks the legacy PhysX running state before acquiring its manual simulation interface; the live test identified the SDK restriction that only the exact Kit host document can be attached. v0.3.3 selects that exact stage ID on legacy-running-guard builds and requires native pose readback and non-authoring simulation steps, refusing stages that contain unrelated physics. The v0.3.3 live test revealed that the native pose getter is also absent in this SDK. v0.3.4 supports native USD output from fetch_results, validating that changes are limited to rigid-body transform/velocity attributes in the owned layer. Native simulation remains pending an end-to-end live test.

Viewport capture now prefers a bounded, LDR color-buffer callback instead of Kit's file writer. It encodes PNG in memory, downsamples if needed, and captures the viewport rather than the desktop. File capture remains a compatibility fallback for Kit versions without buffer capture.

For the simulation demo, build the managed twin first, leaving Kit's native timeline stopped. Use the stage ID from status:

```text
studiohand omniverse physics_setup --stage-id ID --why "Add physics scene, collision tray and dynamic crates"
studiohand omniverse sim_status
studiohand omniverse sim_start --stage-id ID --engine physx --duration 30 --why "Run bounded real-time PhysX simulation"
studiohand omniverse sim_pause --stage-id ID --why "Inspect the paused state"
studiohand omniverse sim_step --stage-id ID --count 15 --why "Advance a quarter second"
studiohand omniverse sim_resume --stage-id ID --why "Continue"
studiohand omniverse sim_stop --stage-id ID --why "Preserve final simulation state"
studiohand omniverse sim_reset --stage-id ID --why "Restore the pre-run layer"
```

Physics setup authors OpenUSD physics schemas with a static collision tray, three dynamic rigid bodies, mass, gravity and collision ownership. Native PhysX uses an independent in-memory meter-based Z-up stage where the API supports it. On the legacy-running-guard Kit build, v0.3.3 instead attaches the exact current host stage, refuses unrelated physics content, suppresses automatic USD output using a scoped setting or a non-authoring manual step API, and reads real world-space rigid-body poses back into the managed local meter-based layer. v0.3.4 also supports minimal legacy bindings without direct pose readback: native fetch_results writes owned USD rigid-body output, which is checked against the managed layer and read directly. It does not seize an already attached PhysX stage. If PhysX is not available, enable the approved `omni.physx` extension in Kit (e.g. add `--enable omni.physx` to the launch command; some SDK builds may require downloading the extension). Alternatively explicitly select `--engine basic`: this limited software solver models downward gravity and restitution against a flat tray, not native PhysX or general collision dynamics. No silent fallback occurs. The conveyor/telemetry animation is deterministic synthetic data, not physically simulated conveyor contacts or real equipment telemetry.

The physics clock advances in fixed 1/60-second steps, with bounded catch-up per Kit update. Crates are mirrored at roughly 10 Hz and telemetry at approximately 4 Hz; rendering and load may affect wall-clock speed. A run stops after at most 120 simulated seconds. Pause freezes the clock; single-step requires paused state. Stop releases the engine and retains the last pose; reset restores the snapshot taken before start. Changes are isolated in the existing managed layer; other authoring commands are refused during active/paused simulation, export requires pause or stop, and a stage change/native timeline playback stops the runtime. One run is one undoable transaction. Real-time simulation is currently a prototype and not a certified engineering solver.

## Troubleshoot

- `unknown command type` or an unrecognized CLI command: update both the gateway and the agent's client/MCP.
- Bridge offline: check the extension is enabled, the same user and settings directory are used, and port 9892 is free. Do not expose that port externally.
- No stage: open or create a USD stage in Kit.
- No reply / stage changed: inspect before retrying; a timed-out mutation may have completed. The stage ID prevents stale stage edits.
- Kit preview versions: if activation reports an import or dependency error, check Kit's extension log; not all extensions from previous Kit SDKs are supported on EA2.
- Windows batch launching: launch manually as above if Studiohand's generic program launcher cannot start Kit.

## Design and safety

The existing paired/encrypted Studiohand connection transports the command to its gateway, where normal tier checks, pause/approval controls, and event logging apply. The gateway uses a fixed loopback port only, with a per-start random token stored in its protected configuration directory. The Kit extension has a bounded JSON request queue; it performs all USD work on Kit's update thread, not on a transport thread. The endpoint implements only the documented operations. No agent-supplied host, URL, path to a file, code, or executable is accepted. The token protects against arbitrary local callers, not against programs already running as the same user that can read the settings directory.

Next: validate v0.2 in real Kit, then integrate native undo, asset import, richer camera/material controls, physics/timeline, and a read-only real telemetry connector.
