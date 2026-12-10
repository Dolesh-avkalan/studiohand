# The Blender add-on

`addon/studiohand_addon.py` listens on `127.0.0.1:9890`: one JSON request per line, one JSON answer. Only the gateway
should talk to it, because levels, paths and approvals are checked there. The sections below follow the order in which
the commands were added. Their options, as the agent sees them, are in [capabilities.md](capabilities.md).

## Framing

- Listen on `127.0.0.1:9890` (configurable). One request per connection.
- Request: one JSON object terminated by `\n`:

```json
{"id": "20260921T051927-4a9d9a", "cmd": "scene", "args": {"detail": "objects"}}
```

- Response: one JSON object terminated by `\n`, then close:

```json
{"id": "...", "status": "ok", "data": {...}}
{"id": "...", "status": "error", "error": "Traceback ..."}
```

Screenshots are returned as `"screenshot_b64": "<base64 PNG>"` alongside `data`.

## Threading model

Socket handling runs on background threads, but **all `bpy` work must happen on
Blender's main thread**. Enqueue each request; drain the queue from a timer
registered with `bpy.app.timers` (fires between UI frames). This is the pattern
proven by blender-mcp and similar projects.

## Commands

| cmd | args | returns |
|---|---|---|
| `ping` | — | `{"blender": true, "version": "4.x.y"}` |
| `scene` | `detail`: objects / materials / node_tree; `target` | structured dump of the scene |
| `exec` | `code`, `why` | result of running the snippet (gateway has already AST-checked it) |
| `shot` | `mode`: viewport / opengl / render / **editor** / **window**; `views`: single / 4pack; `editor`: shader / geonodes / compositor; `target`: material or node-group name | `screenshot_b64` PNG |
| `save` | `path` (chosen by the gateway — write exactly there) | `{"path": ..., "bytes": ...}` |
| `export` | `path`, `format` | `{"path": ..., "bytes": ...}` |
| `undo` | `action`: undo / redo / list; `steps` (agent changes, 1-32); `force`; `raw` | `{"action", "changes": [{id, why, probe}], "user_steps", "blender_steps", "can_undo", "can_redo"}`; list: `history`, `marker`, `snapshots` |
| `shot` (0.8) | `focus`, `view`, `size`, `margin`, `lens`, `no_clip`; `onion` with `frames` | close-up / `onion` label in `screenshots_b64` |
| `inspect` (0.8) | `motion`: {`targets`, `start`, `end`, `step`, `relative_to`, `positions`, `keys`, `match`} | per-target speed stats; `keys` |

## Implementation notes

- The `scene` node_tree dump is the PRIMARY way the agent reads node graphs —
  nodes with input values, linked flags, enum params (Math.operation,
  Mix.blend_type, ColorRamp stops, group references) and all links, as exact
  JSON. Screenshots are only for visual checks.

- **viewport mode** — `bpy.ops.screen.screenshot(filepath)`: captures exactly
  what the user sees (overlays, selection). Requires GUI mode with GPU context.
- **editor mode** — captures a specific node editor (Shader Nodes, Geometry
  Nodes, Compositor). The add-on finds the editor, optionally pins it to a
  target material or node group (`target`), zooms to fit the whole graph
  (`node.view_all`), maximizes the area (`screen_full_area`), screenshots, and
  then restores the previous layout and pin state. This is how the agent
  "sees" a GeoNodes or shader setup.
- **window mode** — screenshots the entire Blender window with every editor
  exactly as laid out (viewport + node editors + properties at once).
- **opengl mode** — `bpy.ops.render.opengl(write_still=True)`: clean viewport
  render without UI overlays.
- **render mode** — full render for ground-truth material/lighting checks.
- **4pack** — set viewport to Top / Front / Right / Perspective in turn, capture
  each, stitch 2×2 (one image, four angles — cheaper for the agent to evaluate).
- `--background` mode has no viewport: degrade to render-only and say so in
  `ping` data (`"headless": true`).
- Keep commands idempotent where possible; the gateway deduplicates by command
  id, but a crashed add-on mid-command is retried by the agent at most once.

# Reading and checking

Priority: **useful information per round trip > raw socket speed**. `exec` stays as the low-level escape hatch.

## New commands

| cmd | tier | purpose |
|---|---|---|
| `inspect` | A | dense one-shot snapshot: blender state, objects (+mesh stats), GN modifiers (zones, named attributes, interface values, node/link counts), materials, diagnostics |
| `inspect_and_shot` | A | `inspect` + screenshot in one response |
| `gn_inspect` | A | deep GN report: every node with location/label/frame/sockets, links, sim zones, named attributes, node-type histogram, diagnostics |
| `gn_attributes` | A | evaluated attribute statistics: domain, type, count, min/max/mean, unique, INT histograms. Optional `frames` list → sequential walk (sim-cache-correct) |
| `gn_screenshot` | A | pin node group, zoom-to-fit, capture, restore |
| `batch` | A | up to 20 READ-ONLY commands in one request (whitelist: ping/scene/inspect/gn_*/shot) |
| `run_and_verify` | B | execute code → scene diff (created/removed objects+groups) → sequential frame walk → attribute stats per stop → screenshots per requested frame → auto-checks (attrs found, values change over time) |
| `self_update` | C | replace this add-on file from source the gateway sends, backup `.bak`, reload after 1s |

## exec error diagnostics (no reasoning inside Blender)

On failure, `exec` returns:
```json
{"status": "error",
 "error": "TypeError: ...",
 "diagnostics": {"error_type": "...", "message": "...",
                 "line": 42, "line_text": "n.outputs['Result']",
                 "node_context": {"group": "...", "node": "Switch.003",
                                   "node_type": "GeometryNodeSwitch",
                                   "available_inputs": [...],
                                   "available_outputs": [...]}}}
```
`node_context` appears when the exception message mentions a node — the add-on
resolves it in the node groups and reports its factual socket inventory.

## Determinism policy

Verification is data-first: attribute histograms, min/max/mean, vertex counts,
bounds. Screenshots complement, never replace, numbers. Frame stops are walked
sequentially (frame_start → target) because simulation zones need frame-by-frame
evaluation; jumping gives stale caches.

---

# Awareness and previews

| cmd | tier | purpose |
|---|---|---|
| `status` | A | file, unsaved flag, scene(s), camera(s), frame/range/fps, resolution + output size, engine/samples, colour management, output media/format/path, view-layer material override, lights on/off, objects without material, sequencer strips, active/selected, editors open, `busy_rendering`, `render_owner` (`agent` / `user`) |
| `ls` | A | read-only listing of `path` (`//` = open .blend's folder); allowed inside the .blend's folder or `roots` passed by the gateway; numbered image sequences grouped (`pattern`, `count`, `first`, `last`, `missing`) |

`shot` new args (all optional, everything restored afterwards):
`frame`, `frames` (render mode, list → contact sheet PNG labelled `sheet`,
`each: true` adds every frame), `camera`, `scene`, `scale` (resolution %),
`samples`, `cols`, `cell_width`. Render/opengl modes switch a VIDEO output
(Blender 5 `media_type`) to PNG for the capture and back. Sequencer-only
scenes render without a camera. `editor` mode also captures `sequencer`,
`graph`, `dopesheet`, `timeline`, `image`, `outliner`, `properties`,
`view3d`, `text`.

Every response: `data._session = {file, dirty, dirty_after, notice?, snapshot?}`.
`notice` is computed at the start of each command from a fingerprint taken at
the end of the previous one (file/scene/camera/fps/frame) plus two handlers:
`load_post` (files opened) and `depsgraph_update_post` outside agent commands
(user edits; echoes of the agent's own changes within 1s are ignored).

Busy guard: while `bpy.app.is_job_running("RENDER")`, every command except
`ping`/`status`/`ls` returns `status: error, busy: true`.

`exec` / `run_and_verify`: `ed.undo_push` before and after, with the marker
`scene["_agent_undo"]` = `pre:<id>` / `post:<id>` in those two steps (0.8:
agent undo walks `ed.undo`/`ed.redo` until the marker matches); if the file has unsaved changes and the gateway passed
`snapshot_path`, `save_as_mainfile(copy=True)` there once per opened file.

# Sound and the sequencer

| cmd | tier | purpose |
|---|---|---|
| `strips` | A | every strip of `scene` (default: window scene) with type, channel, final frames, `frame_start`, offsets, mute, blend + alpha, transform (if not identity), source (sound file + volume, image dir, movie file, scene, colour + size, text) and `keys` = `{property: [[frame, value], …]}` read from Blender 5 layered actions. Allowed while rendering. |
| `audio` | A | analyse `path` (vetted by the gateway), `strip` (the trimmed part of a sound strip, on edit frames) or `mix: true` (a mixdown of the edit to the gateway's `tmp_path`, deleted afterwards). Optional `against` (second file), `marks` (frames), `fps`, `start_frame`, `per_frame`. Returns `duration_s`, `peak_dbfs`, `rms_dbfs`, `clipping`, `loudness_db_per_frame`, `hits` (≥ 9 dB rises near the top of the range, with edit frames), `silences`, `bands_pct`, `centroid_hz`, `flatness`, `pitched`, `harshness`, `key` (Krumhansl estimate + fit + margin + `reliable`), `pitch_classes`, `against` (key, `chroma_match`, `key_distance` on the circle of fifths, `clash_risk`), `marks`; plus a waveform PNG as `screenshot_b64`. Samples come from `aud.Sound(path).data()`, so any format Blender plays works (mp3, wav, flac…). |
| `mixdown` | C | `bpy.ops.sound.mixdown` of `scene` to the gateway-chosen `path` (.wav PCM S16 / .flac, 48 kHz), then re-reads it and fails unless it is ≥ 97 % of the scene length (Blender 5.2 with a UI writes mixdowns in a background job: the operator returns in milliseconds and the file keeps growing, so a second mixdown started right away cancels the first. The add-on waits until the file is full length and has stopped growing.). `analyze: true` adds the `audio` result. |
| `render_cancel` | C | stop the running render, the agent's (`render`) or one the user started (F12 / Ctrl+F12), and free Blender. Allowed while rendering. Blender has no Python call that stops a render job; closing the window Blender opened to show the render kills it (like Esc), so that is what it does (`method: closed render window`). A render shown inside the main window (Preferences > Interface > Render In: Keep User Interface / Image Editor / Maximized Area) can only be stopped by loading a file: with `reload: true` the open file is first saved to the gateway's `snapshot_path` (`copy` in the reply, unsaved changes included), then reloaded from disk; without a copy it refuses. An agent render started for another `project` needs `force`. Agent renders always open their own render window (the user's Render In preference is switched for the start only and put back), so they are always stopped the clean way. `status` shows `render_owner` (`agent` / `user`). |
| (headless) | — | `blender -b FILE --python-expr "...headless_serve()"` with `STUDIOHAND_PORT=N`: a worker Blender the gateway starts. The port comes from the environment (else the preference). `headless_serve()` runs the command queue, scheduled calls (`open`, reload) and a render one frame per step (`render` there saves numbered frames; status / `render_cancel` between frames; mp4 is one blocking step). Viewport / editor captures refuse; `shot --mode render` works. |

Every response: `_session.notice.edits` compares a content snapshot taken at the
end of the previous agent command with the current state (same file and
scene only): `strips_added/removed/moved/muted/unmuted`, `keys_changed` (strip
names or data paths), `objects_added/removed`, `scenes_added/removed`
(lists capped at 20).

`shot` editor/window: a capture whose RGB maximum is < 0.02 is refused with
`black_capture: true` (minimised window or locked screen give black frames).

`save`: `copy` (default `true`); the gateway sends `copy: false` for
`save --beside`, so Blender continues in the new file.

`exec`: the namespace has `agent` (`_AgentHelpers`): `scene(name)`,
`fcurves(id)`, `strip_keys(name)`, `clear_strip_keys(name, prop=None)`,
`shift_strips(frames, names=None)` (verifies keys followed their strips,
shifts only those that didn't), `color_strip(name, rgb, channel, start, end)`
(sets width/height to the render size where the strip has them).
