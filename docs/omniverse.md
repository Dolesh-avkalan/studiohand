# Omniverse (experimental)

This first native adapter talks to **the currently open Kit application's USD stage**, not a separate headless process. It is intended for evaluating Kit 111.1 EA2 (Base Editor) and compatible Kit builds exposing `omni.usd`. SDK compatibility is not yet certified; validate on the intended machine.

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

The same arguments work with the MCP tools. The first three are read-only. Preview is a tier B command and goes through the existing Studiohand permission and approval settings.

Preview creates a *new*, uniquely named root prim in the current stage's session layer (not the user's root layer). It refuses to overwrite an existing prim or edit a different stage, and never explicitly saves anything to disk. The size is cube side length or sphere diameter; placement is in stage units. Preview is **not** a full Kit undo integration: remove unwanted previews in Kit or discard the session. Open a blank unsaved stage for the first test. No generic remote Python, file opens, payload/reference imports, deletion, sensor control, physics authoring or file saves are exposed in this version.

## Troubleshoot

- `unknown command type` or an unrecognized CLI command: update both the gateway and the agent's client/MCP.
- Bridge offline: check the extension is enabled, the same user and settings directory are used, and port 9892 is free. Do not expose that port externally.
- No stage: open or create a USD stage in Kit.
- No reply / stage changed: inspect before retrying; a timed-out mutation may have completed. The stage ID prevents stale stage edits.
- Kit preview versions: if activation reports an import or dependency error, check Kit's extension log; not all extensions from previous Kit SDKs are supported on EA2.
- Windows batch launching: launch manually as above if Studiohand's generic program launcher cannot start Kit.

## Design and safety

The existing paired/encrypted Studiohand connection transports the command to its gateway, where normal tier checks, pause/approval controls, and event logging apply. The gateway uses a fixed loopback port only, with a per-start random token stored in its protected configuration directory. The Kit extension has a bounded JSON request queue; it performs all USD work on Kit's update thread, not on a transport thread. The endpoint implements only the four documented operations. No agent-supplied host, URL, path to a file, code, or executable is accepted. The token protects against arbitrary local callers, not against programs already running as the same user that can read the settings directory.

Next: validate on real Kit, improve the inspection API (transforms, attributes, materials), integrate proper undo/transactions before general authoring, then add simulation control, telemetry and digital-twin asset schemas.
