# SPDX-License-Identifier: GPL-3.0-or-later
"""What Studiohand can do, in one place.

Every command and exec helper has one entry here. From this registry come:
  - `client.py capabilities [--search Q]`   (the details, on demand)
  - the card in `session start`             (problem -> command, a few lines)
  - hints on exec code and errors           (catch a workaround as it happens)
  - docs/capabilities.md                    (`capabilities --markdown`)
tests/test_capabilities.py fails when a command, flag, project/session action,
add-on command or `agent.*` helper is not described here (PLUMBING lists the
few output-only flags), or when docs/capabilities.md is out of date.

Entry fields:
  id        short name
  covers    client subcommands and agent.* helpers this entry documents
  use_when  the problem it solves, in the agent's words
  example   a working invocation
  since     version that added it
  card      one-line "problem -> command" for the session card ("" = not on it)
  group     cheat-sheet section: look | change | edit | files | sound | comfy | project
  sheet     its cheat-sheet line ("need -> `command`"), written into AGENTS.md
            by `capabilities --write`
  options   every flag / action of the covered commands: {"--flag VALUE": meaning}
  replaces  workarounds it makes unnecessary: {"on": "code"|"error",
            "all": [regex, ...] (every one must match), "hint": text}
"""
import json
import re
import sys
import tempfile
import time
from pathlib import Path

CAPABILITIES = [
    {
        "id": "omniverse",
        "group": "look",
        "sheet": 'live Omniverse USD stage -> `omniverse status` / `omniverse scene` / `omniverse shot` / `omniverse inspect --prim /World`',
        "covers": ["omniverse"],
        "use_when": "inspect and capture the live Omniverse Kit stage, build/edit a managed digital twin, simulate telemetry and physics, undo or export USD",
        "example": "omniverse scene --limit 20",
        "since": "0.1",
        "card": "",
        "options": {
            "status | scene | inspect | shot | sim_status": "read live stage, list prims, inspect attributes, capture the viewport and monitor simulation (tier A)",
            "preview | build | edit | tick | undo | frame": "create a session-layer preview, build a manufacturing cell, apply structured operations, simulate telemetry, undo one managed transaction or frame an existing prim (tier B)",
            "physics_setup": "add isolated collision tray and three rigid body crates to the managed twin (tier B)",
            "sim_start | sim_pause | sim_resume | sim_step | sim_stop | sim_reset": "run or control fixed-step physics and simulated telemetry (tier B)",
            "--engine physx|basic": "sim_start: native PhysX by default; basic is explicit limited gravity/plane collision",
            "--duration N": "sim_start: maximum simulated seconds (1–120, default 30)",
            "--count N": "sim_step: number of fixed steps while paused (1–60, default 1)",
            "export": "export the managed layer as a new USDA file (tier C)",
            "--limit N": "scene: 1–200 prims",
            "--prim PATH": "inspect: absolute USD prim path",
            "--stage-id ID": "stage ID from status for all mutations; refuses if the user switched stages",
            "--name NAME": "preview: unique USD identifier; /StudiohandPreview_NAME must not exist",
            "--shape cube|sphere": "preview primitive (cube or sphere)",
            "--position X Y Z": "preview: position in stage units",
            "--size N": "preview: cube side length / sphere diameter in stage units",
            "--ops @FILE": "edit: JSON list of create/update operations under /StudiohandTwin; local meters and Z-up",
            "--step N": "tick: simulated telemetry step (0–100000)",
            "--dest PATH": "export: new .usda destination in an approved folder",
            "--why TEXT": "reason shown in Studiohand for edits or export",
        },
        "replaces": [],
    },
    # ------------------------------------------------------------- looking
    {
        "id": "shot-render",
        "group": "look",
        "sheet": 'see through the camera, one or many frames -> `shot --mode render --frames 1-90:15 --scale 25 [--camera C]`',
        "covers": ["shot"],
        "use_when": "see what the camera sees, at one or several frames, in one call; or "
                    "the viewport / window as the user sees it",
        "example": "shot --mode render --frames 1-90:15 --scale 25 [--camera C]",
        "since": "0.1",
        "card": "see the shot / several frames -> shot --mode render --frames 1-90:15 --scale 25",
        "options": {
            "--mode viewport|opengl|render|editor|window":
                "viewport = the user's 3D view as is; opengl = fast viewport render; render = "
                "the real renderer through the camera; editor / window: see shot-editor",
            "--frame N": "show or render that frame (the user's frame is restored after)",
            "--frames 1,20,40 | 1-75:15": "render mode: several frames in ONE call, one contact sheet",
            "--camera C": "through that camera (opengl renders from it too)",
            "--scene S": "render mode: another scene",
            "--scale 25": "render mode: preview resolution %",
            "--samples 32": "render mode: preview samples",
            "--each": "with --frames: every frame also as its own PNG",
            "--views 4pack": "viewport: four angles stitched into one image",
            "--full": "send full resolution (default: downscaled to --max-width 1280)",
        },
        "replaces": [
            {"on": "code", "all": [r"bpy\.ops\.render\.render\((?![^)]*INVOKE_DEFAULT)"],
             "hint": "a blocking render inside exec can hit the 120 s limit and returns no "
                     "image to you. For previews use `shot --mode render --frames ... --scale 25`; "
                     "for final renders start them with 'INVOKE_DEFAULT' and watch `status`."},
            {"on": "code", "all": [r"render\.opengl\("],
             "hint": "`shot --mode opengl [--camera C]` does a viewport render and brings the "
                     "PNG back to you (with --camera it renders from that camera)."},
            {"on": "code", "all": [r"screen\.screenshot"],
             "hint": "`shot --mode window` / `--mode editor --editor ...` capture the screen "
                     "and return the PNG."},
        ],
    },
    {
        "id": "shot-focus",
        "group": "look",
        "sheet": 'small detail (hand, finger, face) -> `shot --focus "Armature:J_Bip_L_Hand+" --frame N`',
        "covers": ["shot"],
        "use_when": "a small detail (hand, finger, face, prop) is a few pixels in the "
                    "camera render; look at it close up before judging it",
        "example": 'shot --focus "Armature:J_Bip_L_Hand+" --frame 30 [--view front] [--size 800]',
        "since": "0.1",
        "card": "small detail unreadable -> shot --focus \"Armature:J_Bip_L_Hand+\" --frame N",
        "options": {
            "--focus TARGETS": "Obj, Armature:Bone, globs (Armature:J_Bip_L_*), Bone+ = the "
                               "bone and all below it; comma list",
            "--view camera|front|back|left|right|top|bottom":
                "look from the scene camera's side (default) or a fixed side",
            "--size 800": "image size in px",
            "--margin 1.25": "framing margin around the target",
            "--lens 50": "lens of the temporary camera (mm)",
            "--no-clip": "keep what's in front of the target (default: clipped away)",
            "--mode opengl": "faster viewport-shaded close-up instead of a render",
        },
        "replaces": [
            {"on": "code", "all": [r"cameras\.new\(", r"objects\.new\(",
                                   r"objects\.remove\(|render\.(render|opengl)\("],
             "hint": "if this camera is only for looking closer, `shot --focus \"Obj\"` or "
                     "`--focus \"Armature:Bone+\"` frames a temporary camera, clips what's in "
                     "front, renders, and deletes it again."},
        ],
    },
    {
        "id": "shot-onion",
        "group": "look",
        "sheet": 'a movement in one image -> `shot --mode render --frames a-b:s --onion`',
        "covers": ["shot"],
        "use_when": "judge a movement's path or smoothness in one image",
        "example": 'shot --frames 120-150:5 --onion [--focus "Armature:J_Bip_R_Hand+"]',
        "since": "0.1",
        "card": "see a movement in one picture -> shot --frames a-b:s --onion [--focus ...]",
        "options": {
            "--onion": "with --frames: also one image with the frames overlaid, last frame "
                       "solid, ghosts blue (early) to orange (late)",
        },
        "replaces": [],
    },
    {
        "id": "shot-editor",
        "group": "look",
        "sheet": 'what the user sees in an editor -> `shot --mode editor --editor sequencer|graph|shader|geonodes|...`',
        "covers": ["shot"],
        "use_when": "see a node graph, the sequencer, graph editor, dope sheet ... as the "
                    "user sees it (opened temporarily if it isn't in the layout)",
        "example": "shot --mode editor --editor geonodes --target GN_Card",
        "since": "0.1",
        "card": "check an editor (nodes, graph, sequencer) -> shot --mode editor --editor X "
                "(node graphs readable: --target G --tiles)",
        "options": {
            "--editor shader|geonodes|compositor|sequencer|graph|dopesheet|timeline|image|"
            "outliner|properties|view3d|text": "which editor to capture",
            "--target NAME": "material or node group to pin and show",
            "--maximize": "bring the editor up maximised for the capture (switching the largest "
                          "area to it if the layout has none, leaving the user's own maximised "
                          "view first), then put the user's layout back exactly. Done in safe "
                          "steps, one screen change per command. Automatic for --tiles / --zoom "
                          "and whenever the editor is not on screen",
            "--restore-layout": "put the user's layout back after an interrupted --maximize "
                                "(nothing is captured)",
            "--no-open": "fail when the layout has no such editor, instead of bringing it up "
                         "for the capture",
            "--mode window": "the whole Blender window",
        },
        "replaces": [
            {"on": "error", "all": [r"no \w+ editor open"],
             "hint": "add-on 0.7.6+ opens the editor itself for the capture; run "
                     "`update-addon` if Blender still runs an older add-on."},
            {"on": "error", "all": [r"came back black"],
             "hint": "the screen is locked or minimised. `strips` (sequencer as data), "
                     "`audio`, `motion` and `shot --mode render` still work."},
        ],
    },
    {
        "id": "shot-nodes",
        "group": "look",
        "sheet": 'read a node graph up close (every label and socket) -> `shot --mode editor --editor geonodes --target G --tiles` (or `--zoom "Frame label"`)',
        "covers": ["shot"],
        "use_when": "a whole-graph capture is too small to read: see each frame of a node "
                    "graph close up, as the user will read it, before calling it understandable. "
                    "The node editor is maximised for the close-ups and the user's layout put "
                    "back after; refused while the user drags / pans (retry in a few seconds)",
        "example": 'shot --mode editor --editor geonodes --target IR_InkTrail --tiles '
                   '[--zoom "Record,Curve*"] [--readable 1.2]',
        "since": "0.1",
        "card": "",
        "options": {
            "--tiles": "node editors: the overview plus one close-up per top-level frame, left "
                       "to right; a frame too big for one readable view is split into tiles "
                       "(at most 16 images; data.tiles says what each shows)",
            "--zoom LIST": "node editors: close-ups of these frames / nodes only: labels, names "
                           "or globs, case-insensitive, comma list",
            "--readable 1.0": "text size in the PNG, 1.0 = like Blender's UI at 100 %; higher = "
                              "bigger text, more tiles (data.tiles[].text_scale = what you got)",
        },
        "replaces": [
            {"on": "code", "all": [r"view_selected|view_all", r"node"],
             "hint": "to look at part of a node graph close up, `shot --mode editor --editor "
                     "geonodes --target G --zoom \"Frame label\"` (or --tiles for every frame) "
                     "zooms, captures and restores the user's view and selection."},
        ],
    },
    # ------------------------------------------------------------- measuring
    {
        "id": "motion",
        "group": "look",
        "sheet": 'judge motion (speed, pops, jitter, settle) -> `motion --targets "Arm:Bone@tail" --frames a-b`',
        "covers": ["motion"],
        "use_when": "you can't watch playback: measure how things move (speed per frame, "
                    "pops, jitter, where it settles) and read keyframes as data",
        "example": 'motion --targets "Armature:J_Bip_R_Index3@tail" --frames 70-95 '
                   '--relative-to Laptop [--keys Armature --match Press]',
        "since": "0.1",
        "card": "judge motion / timing / keys -> motion --targets \"Arm:Bone@tail\" --frames a-b",
        "options": {
            "--targets LIST": "Obj, Armature:Bone, globs, Bone+; @head/@tail/@both",
            "--frames a-b[:step]": "range to sample (default: the scene range)",
            "--relative-to OBJ": "measure in that object's space (e.g. the laptop)",
            "--positions": "also the positions (mm) per sample",
            "--keys OBJ": "dump that object's keyframes [frame, value, interpolation]",
            "--match REGEX": "with --keys: only matching data paths",
        },
        "replaces": [
            {"on": "code", "all": [r"for\s+\w+\s+in\s+range\(", r"frame_set\(",
                                   r"(matrix_world|\.head\b|\.tail\b|\.location\b)", r"print\("],
             "hint": "stepping frames to print positions? `motion --targets ... --frames a-b` "
                     "does that read-only and adds speed per frame, pops, jitter and the settle "
                     "frame (`--positions` for the raw numbers, `--relative-to OBJ`)."},
            {"on": "code", "all": [r"keyframe_points", r"print\(.*\.co\b"],
             "hint": "to read keyframes, `motion --keys OBJ --match REGEX` (read-only) or "
                     "`agent.keys(obj, match)` in exec."},
        ],
    },
    {
        "id": "status",
        "group": "look",
        "sheet": "what's open: file, unsaved, camera, range, rendering -> `status` (every reply also carries `_session.notice`)",
        "covers": ["status", "ping"],
        "use_when": "what is open right now: file, unsaved changes, camera, frame, fps, "
                    "engine, override, missing materials, busy rendering; is Blender there",
        "example": "status   |   ping",
        "since": "0.1",
        "card": "what's open / changed -> status (every response also carries _session.notice)",
        "options": {
            "ping": "is Blender reachable; add-on and gateway versions",
            "_session.notice (every response)": "file switched, user edits, strips/keys/objects "
                                              "changed since your last command",
        },
        "replaces": [
            {"on": "error", "all": [r"no response within|timed out"],
             "hint": "a timed-out command usually keeps running in Blender and succeeds. "
                     "Don't resend it; check with `status` when it's done."},
            {"on": "error", "all": [r"Blender is rendering"],
             "hint": "wait for the render: `status` shows busy_rendering, `ls` shows the frames."},
        ],
    },
    {
        "id": "ls",
        "group": "look",
        "sheet": 'list a folder (render output, files) -> `ls --path //Renders` or `ls --path @/renders`',
        "covers": ["ls"],
        "use_when": "list a folder on the PC read-only (render output, audio), image "
                    "sequences grouped with missing frames",
        "example": "ls --path //Renders --pattern exr$",
        "since": "0.1",
        "card": "",
        "options": {
            "--path //Renders": "// = the open .blend's folder; any folder the person opened too",
            "--pattern REGEX": "filter file names",
            "--limit 200": "max entries",
        },
        "replaces": [],
    },
    {
        "id": "inspect",
        "group": "look",
        "sheet": 'scene / objects as data -> `inspect` (or `scene --detail objects`)',
        "covers": ["inspect", "inspect_shot", "scene"],
        "use_when": "the scene as data in one shot: objects, modifiers, GN summaries, "
                    "diagnostics; materials or a node tree as exact JSON",
        "example": "inspect | scene --detail node_tree --target MyMaterial",
        "since": "0.1",
        "card": "",
        "options": {
            "inspect --max-objects 60": "cap on listed objects",
            "inspect --no-mesh-stats": "skip vertex/face counts (faster on big scenes)",
            "inspect_shot --shot-mode viewport|opengl|window": "inspect plus one capture",
            "scene --detail objects|materials|node_tree": "what to dump (scene lists every "
                                                          "object: prefer status/inspect on "
                                                          "big scenes)",
            "scene --target NAME": "the material / node group for --detail node_tree",
        },
        "replaces": [],
    },
    {
        "id": "gn",
        "group": "look",
        "sheet": 'Geometry Nodes report / attribute stats -> `gn --group G` / `attrs --object O --frames 1,60`',
        "covers": ["gn", "attrs"],
        "use_when": "Geometry Nodes: a node group as data with diagnostics; attribute "
                    "statistics of the evaluated mesh per frame",
        "example": "gn --group GN_Card | attrs --object Card --attributes pop --frames 1,30,60",
        "since": "0.1",
        "card": "",
        "options": {
            "gn --group NAME": "node group (default: picked automatically)",
            "gn --no-links": "leave the links out (smaller)",
            "attrs --object OBJ": "object to measure (default: picked automatically)",
            "attrs --attributes a,b": "which attributes (default: all)",
            "attrs --frames 1,30,60": "frames to measure",
            "gn_screenshot (add-on)": "same as shot --mode editor --editor geonodes --target G "
                                      "(reachable through batch)",
        },
        "replaces": [],
    },
    {
        "id": "verify",
        "group": "change",
        "sheet": 'change + measure + capture in one call -> `verify --code @f.py --frames 1,60 --shots 60`',
        "covers": ["verify"],
        "use_when": "run code, then walk frames measuring attributes and take shots, in "
                    "one round trip (recorded like exec)",
        "example": "verify --code @f.py --frames 1,60 --attributes pop --shots 60",
        "since": "0.1",
        "card": "",
        "options": {
            "--code @f.py": "the change (same gate as exec)",
            "--why TEXT": "one-line intent, as for exec",
            "--frames 1,60": "stop frames to measure",
            "--attributes a,b": "attributes to measure",
            "--object OBJ": "object to measure",
            "--shots 60": "frames to capture",
            "--shot-mode viewport|opengl|render": "how to capture",
            "--no-record / --supersedes ID": "as for exec",
        },
        "replaces": [],
    },
    {
        "id": "batch",
        "group": "look",
        "sheet": 'several read-only commands in one trip -> `batch --file reqs.json`',
        "covers": ["batch"],
        "use_when": "several read-only commands (status, inspect, shot, strips, ...) in one "
                    "round trip",
        "example": "batch --file reqs.json   # [{\"cmd\": \"status\"}, {\"cmd\": \"shot\", \"args\": {...}}]",
        "since": "0.1",
        "card": "",
        "options": {"--file reqs.json": "up to 20 read-only requests"},
        "replaces": [],
    },
    {
        "id": "strips",
        "group": "edit",
        "sheet": 'the edit (sequencer) as data -> `strips`',
        "covers": ["strips"],
        "use_when": "the sequencer as data: strips, channels, frames, sources, volumes, keys",
        "example": "strips",
        "since": "0.1",
        "card": "sequencer / edit -> strips (data, works with the screen locked)",
        "options": {"--scene S": "another scene", "--limit 500": "max strips"},
        "replaces": [
            {"on": "code", "all": [r"sequence_editor", r"(sequences|strips)(_all)?\b", r"print\("],
             "hint": "`strips` returns the whole sequencer as data (strips, sources, volumes, "
                     "keys) without writing a probe."},
        ],
    },
    {
        "id": "audio",
        "group": "sound",
        "sheet": "measure sound (you can't hear) -> `audio --scene` / `--path X --against MUSIC`; one audition file: `mixdown --dest @/audio/mix.wav`",
        "covers": ["audio", "mixdown"],
        "use_when": "you can't hear: loudness per frame, hits, pitched or not, key, clash "
                    "with music; one verified mixdown file",
        "example": "audio --scene --marks 363,381 | audio --path //a.wav --against //music.mp3",
        "since": "0.1",
        "card": "sound -> audio --scene / --path X / --strip S [--against MUSIC]; mixdown",
        "options": {
            "audio --path //a.wav": "a sound file on the PC",
            "audio --strip NAME": "one sound strip of the edit",
            "audio --scene": "a mixdown of the whole edit as it plays now",
            "audio --in-scene S": "which scene (default: the window's)",
            "audio --against //music.mp3": "key and chroma comparison: clash risk",
            "audio --marks 363,381": "mark frames in the waveform, loudness there",
            "audio --fps 30": "fps for a --path file (default: the scene's)",
            "audio --start-frame N": "--path: the edit frame the file starts on",
            "audio --no-per-frame": "drop the per-frame loudness list",
            "mixdown --dest //Audio/mix.wav": "render the edit's sound to a WAV (tier C)",
            "mixdown --name N": "file name in the project's folder when --dest is not given",
            "mixdown --overwrite": "replace an existing file",
            "mixdown --analyze": "also run the audio analysis on it",
            "mixdown --marks 363,381": "frames to mark in that analysis",
        },
        "replaces": [],
    },
    # ------------------------------------------------------------- changing
    {
        "id": "exec",
        "group": "change",
        "sheet": 'change the scene -> `exec --code @step.py --why "..."` (`--no-record` for probes; `--supersedes ID`)',
        "covers": ["exec"],
        "use_when": "change the scene with bpy code; successful scripts become the "
                    "project's replayable build",
        "example": 'exec --code @step.py --why "..." [--no-record for probes] '
                   '[--supersedes OLD_ID]',
        "since": "0.1",
        "card": "a script replaces an earlier one -> exec ... --supersedes OLD_ID",
        "options": {
            "--code @f.py": "bpy code (allowlisted imports: bpy, mathutils, bmesh, math, json, "
                            "re, random, time, numpy, itertools, functools, collections, "
                            "statistics); `agent.*` helpers are predefined",
            "--why TEXT": "one-line intent (logged, names the undo step)",
            "--no-record": "a probe: not saved to scripts/ (still an undoable change)",
            "--supersedes ID,ID": "move the scripts this one replaces to scripts/retired/",
        },
        "replaces": [
            {"on": "error", "all": [r"name not allowed: open|import not allowed: (os|pathlib|shutil|io)\b"],
             "hint": "files on the PC: `ls` to list, `get` to download, `put` to upload, "
                     "`save --beside` for .blend files."},
        ],
    },
    {
        "id": "undo",
        "group": "change",
        "sheet": 'your change went wrong -> `undo [--steps N]` (`undo --list` first; `--redo`)',
        "covers": ["undo"],
        "use_when": "one of your changes went wrong: take back your last N changes exactly "
                    "(up to 32), redo them, or list them; refuses if the user's edits are "
                    "in between",
        "example": "undo --list | undo --steps 2 | undo --redo",
        "since": "0.1",
        "card": "your change went wrong -> undo [--steps N] (--list first; --redo)",
        "options": {
            "--steps N": "how many agent changes (1-32; probes after them go too)",
            "--redo": "put undone changes back (gone after any new change)",
            "--list": "history newest first, can_undo/can_redo, auto snapshot paths",
            "--force": "also take back the user's own edits in between (ask them first)",
            "--keep-scripts": "don't move the undone changes' scripts to scripts/retired/",
            "--raw": "old behaviour: N plain Blender undo steps",
        },
        "replaces": [
            {"on": "code", "all": [r"libraries\.load\(", r"_auto|before-agent"],
             "hint": "reading values back from an auto snapshot? `undo --steps N` returns to "
                     "exactly before your change (`undo --list` shows the history and the "
                     "snapshot paths)."},
            {"on": "code", "all": [r"bpy\.ops\.ed\.(undo|redo)\b"],
             "hint": "don't undo from inside exec (it frees the data your code holds). Use "
                     "`undo --steps N` / `undo --redo`."},
            {"on": "error", "all": [r"no longer in Blender's undo history"],
             "hint": "older states are in the auto snapshots (`undo --list`); read data out of "
                     "one with bpy.data.libraries.load(path, link=True)."},
        ],
    },
    {
        "id": "save",
        "group": "files",
        "sheet": 'save a version -> `save --dest @/blend/x_v2.blend` or `save --name X --beside`',
        "covers": ["save", "export"],
        "use_when": "save the user's file as a new version next to it, or export",
        "example": "save --name 08 --beside [--overwrite]",
        "since": "0.1",
        "card": "",
        "options": {
            "save --name N": "file name without .blend",
            "save --dest @/blend/x.blend": "save as that file and switch to it (@/ = the "
                                          "project's managed folder; or an absolute path in "
                                          "the write roots)",
            "save --beside": "next to the open file, and switch to it (File > Save As)",
            "save --copy": "with --beside/--dest: write a copy, keep working in the current file",
            "save --overwrite": "with --beside/--dest: replace an existing file",
            "(no --beside)": "a copy in the project's folder",
            "export --name N --format glb|gltf|fbx|obj": "export into the project's folder",
        },
        "replaces": [
            {"on": "code", "all": [r"wm\.save_(as_)?mainfile"],
             "hint": "`save --name X --beside` saves next to the user's file (tier C, "
                     "path checked by the gateway); an auto snapshot is already taken before "
                     "your first change to an unsaved file."},
        ],
    },
    {
        "id": "open",
        "group": "files",
        "sheet": 'switch .blend (storyboard <-> edit) -> `open NAME.blend [--save]` (never ask the user to open it)',
        "covers": ["open"],
        "use_when": "work in another .blend (storyboard <-> edit file) without asking the "
                    "user to open it",
        "example": "open edit_v15.blend [--save | --discard]",
        "since": "0.1",
        "card": "need another .blend open -> open NAME.blend [--save] (don't ask the user)",
        "options": {
            "open PATH": "a bare name = next to the open file; //sub/x.blend; or an absolute "
                         "path inside the folders the person opened. Waits until it is open and prints "
                         "its file / scenes / frame range",
            "--save": "the open file has unsaved changes: save it first (not needed when the "
                      "only changes are your --no-record probes; status -> since_load)",
            "--discard": "drop the unsaved changes (a copy is kept in the project's folder)",
            "--wait 90": "seconds to wait for the load",
        },
        "replaces": [
            {"on": "code", "all": [r"wm\.open_mainfile"],
             "hint": "`open NAME.blend [--save]` switches files (tier C, path checked by the "
                     "gateway) and waits until the new file is loaded."},
        ],
    },
    {
        "id": "render",
        "group": "files",
        "sheet": 'render frames / mp4 to disk -> `render --frames A-B --out @/renders/x/f_ [--mp4] [--hide OBJ] --wait`',
        "covers": ["render"],
        "use_when": "render a frame range or an mp4 to disk (final frames, a re-render of "
                    "part of a sequence, a motion video) without exec, and get the scene "
                    "settings back automatically",
        "example": "render --frames 540-720 --out 'D:\\R\\seq\\sigh_' --hide SUN_Marker --wait",
        "since": "0.1",
        "card": "render frames / mp4 to disk -> render --frames A-B --out DIR\\prefix_ [--mp4] --wait; stop any render: cancel-render",
        "options": {
            "--frames A-B": "frame range (the scene's own range is restored after)",
            "--out DIR\\ | DIR\\prefix_": "output folder (+ name prefix); // = the open "
                                            ".blend's folder; must be inside the write roots",
            "--format png|jpg|exr|mp4 / --mp4": "image sequence (default png) or H.264 mp4",
            "--quality HIGH": "mp4 constant_rate_factor",
            "--audio": "mp4 with sound",
            "--hide A,B": "objects/collections hidden for this render only",
            "--camera C / --scene S / --scale 50": "for this render only",
            "--wait [SECONDS]": "block until done, printing progress (status shows "
                                "agent_render meanwhile)",
            "--why TEXT": "reason, for the log",
        },
        "replaces": [
            {"on": "code", "all": [r"render\.render\([^)]*INVOKE_DEFAULT[^)]*animation\s*=\s*True"],
             "hint": "`render --frames A-B --out DIR\\prefix_ [--mp4] [--hide X] --wait` does the "
                     "render and puts frame range, output, format, camera and hidden objects "
                     "back afterwards."},
            {"on": "code", "all": [r"frame_start\s*=", r"filepath\s*=", r"render"],
             "hint": "changing range/output just to render? `render --frames A-B --out ...` "
                     "restores them for you."},
        ],
    },
    {
        "id": "cancel-render",
        "group": "files",
        "sheet": "stop a running render (yours or the user's F12) and free Blender -> `cancel-render` (`--reload` if it shows in the main window)",
        "covers": ["cancel-render", "render_cancel"],
        "use_when": "a render is running (busy_rendering in status, or commands answer "
                    "'Blender is rendering') and the user wants Blender free again: an agent "
                    "render or one the user started with F12 / Ctrl+F12 and can't stop "
                    "themselves",
        "example": "cancel-render --project P   (then status: busy_rendering false)",
        "since": "0.1",
        "card": "",
        "options": {
            "--reload": "the render shows inside the main window (Render In: Keep User "
                        "Interface / Image Editor / Maximized): stop it by reloading the "
                        "file; the file as it was (unsaved changes too) is saved to a "
                        "copy first (copy in the reply)",
            "--force": "also stop a render another agent started for a different project",
            "--wait [SECONDS]": "wait until Blender is free (default 60; 0 = don't wait)",
            "--why TEXT": "reason, for the log",
        },
        "replaces": [
            {"on": "error", "all": [r"Blender is rendering"],
             "hint": "a render is running. Wait for it (`status`), or, if the user wants "
                     "Blender free, `cancel-render` stops it (frames already written stay)."},
            {"on": "error", "all": [r"unknown cmd: 'render_cancel'"],
             "hint": "Blender runs an add-on older than 0.12: `update-addon` (tell the "
                     "user first; not while another agent is working)."},
        ],
    },
    {
        "id": "restart-blender",
        "group": "project",
        "sheet": "Blender frozen or crashed (nothing answers) -> `restart-blender [NAME.blend]` (the gateway restarts it; `--force` if it still answers)",
        "covers": ["restart-blender", "restart_blender"],
        "use_when": "Blender does not answer (a blocking render or a script froze it, or it "
                    "crashed) and the user is away: the gateway on the PC ends Blender and "
                    "starts it again. Unsaved changes in the old Blender are lost",
        "example": "restart-blender @/blend/x_v3.blend   (then status)",
        "since": "0.1",
        "card": "",
        "options": {
            "NAME.blend": "file to open after the restart (default: an empty scene)",
            "--force": "restart even though Blender still answers; without it that is "
                       "refused (use cancel-render for a stuck background render)",
            "--stop": "with --blender WORKER: stop that headless Blender instead of "
                       "restarting it",
            "--why TEXT": "reason, for the log",
        },
        "replaces": [
            {"on": "error", "all": [r"Blender was not found on this PC"],
             "hint": "Blender was not found on this PC: the person installs it or runs Set up "
                     "in the Studiohand window."},
        ],
    },
    {
        "id": "job",
        "group": "files",
        "sheet": 'run an approved GPU / ffmpeg script on the PC, outside Blender -> `job NAME --args "..." --detach --wait` (`job --list`; only scripts the person put there)',
        "covers": ["job", "job_status"],
        "use_when": "work that needs the PC itself rather than Blender: ffmpeg, GPU tools, "
                    "batches. Only scripts in the PC's jobs folder run, and only "
                    "the person can put one there",
        "example": 'job encode_mp4 --detach --wait --args "--frames @/renders/f_%04d.png --start 1 --end 48 --out @/final/clip.mp4"',
        "since": "0.1",
        "card": "",
        "options": {
            "NAME": "the job (jobs/NAME.py); `--list` shows the jobs and which are approved",
            "--args \"...\"": "the job's arguments as one quoted line; @/ = the project's "
                              "folder on the PC; paths must stay inside it",
            "--args-json JSON": "the arguments as a JSON list of strings",
            "--job-timeout S": "seconds the job may run (default: its manifest value; capped "
                               "by the gateway)",
            "--detach": "return a job id at once; a foreground job may run ~100 s at most",
            "--wait [SECONDS]": "detach, then wait until it ends, printing progress",
            "--status ID": "state, exit code, output tail",
            "--log ID": "the last 200 KB of output (all of it is in @/_jobs/ID.out.log)",
            "--kill ID": "stop a running job. Different programs run side by side, up to 4; the same one runs once at a time",
            "--list": "the PC's scripts, approved or not (with fingerprints), and "
                      "recent runs",
            "--why TEXT": "reason, for the log",
        },
        "replaces": [
            {"on": "error", "all": [r"not approved on this PC|changed since it was approved"],
             "hint": "the person has to approve this script once, in the Studiohand window: tell "
                     "them its name and what it does. Don't try another way to run it."},
            {"on": "error", "all": [r"no Python for jobs"],
             "hint": "jobs use Blender's own Python: Blender was not found on this PC."},
        ],
    },
    {
        "id": "worker",
        "group": "files",
        "sheet": "delegate a draft to a local LLM -> `worker list`, `worker submit --prompt @task.txt`, `worker status ID`, `worker result ID`, `worker cancel ID`",
        "covers": ["worker", "worker_list", "worker_submit", "worker_status", "worker_result",
                   "worker_cancel", "worker_history", "worker_tools", "worker_transcript", "worker_approve", "worker_reject"],
        "use_when": "delegate asynchronous text, JSON, script generation or actual software tasks to Magnitude on this PC. "
                    "Grant tool commands, review exact pending actions and inspect execution transcripts.",
        "example": 'worker submit --model MODEL --prompt "Review this file" --input @/ai/draft.py --why "Check draft"',
        "since": "0.1", "card": "", "replaces": [],
        "options": {
            "list | history": "test connectivity and list model IDs, or show recent project jobs",
            "submit --prompt TEXT": "start a job, or use --prompt @FILE with MCP files",
            "--model ID": "override the locally configured model",
            "--input @/PATH": "UTF-8 project input (repeatable)",
            "--output NAME": "new draft filename under @/ai/workers/ID/",
            "--context-length N / --max-tokens N / --job-timeout S": "lower local context, generation and time limits",
            "--format text|json / --schema @FILE": "request text, JSON object or strict object schema",
            "status ID | result ID [--offset N] | cancel ID": "check log, read draft by character offset or stop",
            "tools | transcript ID": "discover gateway command types or read the paginated action log",
            "--reasoning-effort LEVEL": "model-supported reasoning mode; none for fast tool tasks on Gemma",
            "--tools @FILE": "job-specific JSON grants for iterative software commands",
            "--cad": "bounded unattended FreeCADCmd design, validation and native file delivery",
            "--accept @FILE": "independent senior geometry criteria (parts, checks and probes)",
            "--max-steps N": "maximum delegated tool actions (1-24, default 8)",
            "approve ID --action-id ACTION | reject ID --action-id ACTION": "decide the exact pending command",
            "--why TEXT": "intent for the Studiohand window",
        },
    },
    {
        "id": "app",
        "group": "files",
        "sheet": 'any other program on the PC (After Effects, Resolve, Nuke, Houdini, Reaper, ffmpeg, ...) -> `app list`; from its command line, with the output back: `app run NAME --args "..." --wait`; its window: `app open NAME --args "@/x.rpp"`, `app close NAME`',
        "covers": ["app"],
        "use_when": "the work needs another program on the PC: run it from its command line on "
                    "project files (a Nuke or After Effects render, a Houdini script, an ffmpeg "
                    "convert) and read its output, or open and close its window. Only programs "
                    "the person added in the Studiohand window. It can't click inside a window",
        "example": 'app list   then   app run ffmpeg --args "-i @/renders/a.mov @/final/a.mp4" --wait',
        "since": "0.1",
        "card": "",
        "options": {
            "list | open NAME | close NAME | run NAME": "what to do; `list` shows the programs and "
                                                        "whether each is open",
            "--args \"...\"": "the program's arguments as one quoted line; @/ = the "
                              "project's folder; paths must be inside the allowed folders",
            "--args-json JSON": "the arguments as a JSON list of strings",
            "--script @FILE": "run: a script you wrote for this program; put {file:NAME} into the arguments "
                              "where its path belongs. Only where the person allowed scripts (`app list`: own_scripts)",
            "--stdin @FILE": "run: text the program reads as its input (same rule)",
            "--cwd DIR": "working folder (default: the program's folder)",
            "--force": "close: end it even if it asks to save (unsaved work is lost; ask "
                       "the user first)",
            "--detach": "run: return an id at once; then `job --status ID`, `job --log ID`",
            "--wait [SECONDS]": "run: wait until it ends, printing its output",
            "--job-timeout S": "run: seconds it may take (default 900)",
            "--why TEXT": "reason, for the log",
        },
        "replaces": [
            {"on": "error", "all": [r"is not one of this PC's programs"],
             "hint": "that program isn't listed: ask the person to add it in the Studiohand "
                     "window (Programs, Add program)."},
            {"on": "error", "all": [r"own scripts are switched off"],
             "hint": "only the person can allow your scripts for a program: tell them what you want to "
                     "run and that the switch is in the Studiohand window (Programs, Allow scripts)."},
        ],
    },
    {
        "id": "feature",
        "group": "files",
        "sheet": "a ready-made feature of a program, or save what you worked out for next time -> `feature list`; `feature show NAME`; `feature run ffmpeg gif --set input=@/a.mp4 --set output=@/a.gif`; `feature save NAME --from @f.json`",
        "covers": ["feature"],
        "use_when": "before working out a program's command line: look for a saved feature. And after: when "
                    "a command worked and will be needed again, or the person asks for a new feature of a "
                    "program, save it, so every agent on this PC can use it in one line",
        "example": "feature run ffmpeg preview --set input=@/renders/a.mov --set output=@/final/a.mp4 --wait",
        "since": "0.6",
        "card": "",
        "options": {
            "list | show PROGRAM [NAME] | run PROGRAM NAME | save PROGRAM | remove PROGRAM NAME": "what to do",
            "--set INPUT=VALUE": "run: one input (repeatable); `feature show` lists them",
            "--dry-run": "run: only show the command it would send",
            "--from @FILE": "save: JSON {\"features\": {NAME: {about, args, inputs}}}; see docs/add-a-tool.md",
            "--replace": "save: overwrite features of the same name",
            "--detach": "run: return an id at once; then `job --status ID`",
            "--wait [SECONDS]": "run: wait until it ends, printing its output",
            "--job-timeout S": "run: seconds it may take",
            "--why TEXT": "reason, for the log",
        },
        "replaces": [
            {"on": "error", "all": [r"has no feature '"],
             "hint": "work it out with `app run`, then keep it with `feature save`."},
        ],
    },
    {
        "id": "blenders",
        "group": "project",
        "sheet": "work in the headless worker Blender instead of the user's -> `--blender worker` on any command (or STUDIOHAND_BLENDER=worker); `blenders` lists them",
        "covers": ["blenders"],
        "use_when": "the user works in their Blender and wants you in a separate one: a "
                    "headless worker the gateway runs on the same PC. Start it with "
                    "`restart-blender --blender worker [FILE]`, then every command with "
                    "`--blender worker`. One .blend can be open in only one Blender: work "
                    "on a copy (save --dest @/blend/NAME_worker.blend) and hand results back "
                    "as files, renders or a saved version",
        "example": "export STUDIOHAND_BLENDER=worker; restart-blender @/blend/shot_worker.blend; "
                   "status; exec --code @step.py; render --frames 1-48 --out @/renders/w/f_ --wait",
        "since": "0.1",
        "card": "",
        "options": {
            "--blender NAME": "which Blender: main (the user's, default) or a worker",
            "restart-blender --blender NAME [FILE]": "start / restart the worker on a file",
            "restart-blender --blender NAME --stop": "stop the worker",
        },
        "replaces": [
            {"on": "error", "all": [r"is open in the other Blender"],
             "hint": "that file is open in the other Blender: save a copy for yourself "
                     "(save --dest @/blend/NAME_worker.blend) and open that."},
            {"on": "error", "all": [r"no Blender '[a-z0-9_-]+' on this PC"],
             "hint": "the background Blender is off: the person switches it on in the "
                     "Studiohand window (Settings); its name is `worker`."},
            {"on": "error", "all": [r"no viewport in background mode|no editors in background mode|no window in background mode"],
             "hint": "the worker has no screen: use `shot --mode render` (camera renders) "
                     "and data commands there."},
        ],
    },
    {
        "id": "folder",
        "group": "files",
        "sheet": "the project's folder on the PC -> `folder`; then `@/blend/...`, `@/renders/...`, `@/ai/...` in any path",
        "covers": ["folder"],
        "use_when": "keep a project's files together on the PC in the folder the agent "
                    "manages: blends, renders, edit, AI outputs, references, audio, finals",
        "example": "folder --project P   then   save --dest @/blend/P_v1.blend | "
                   "render --out @/renders/clip2/f_ | put x.png --dest @/ai/ | ls --path @/",
        "since": "0.1",
        "card": "where project files go -> folder --project P; then @/blend/.. @/renders/.. paths",
        "options": {
            "folder": "create <workspace>/<project>/{blend,renders,edit,ai,reference,audio,"
                      "final} if missing and list it (tier C)",
            "--sub a,b": "create these subfolders instead",
            "--list": "only list, create nothing",
            "@/sub/file (any path)": "= <workspace>/<project>/sub/file in open, save --dest, "
                                     "render --out, put --dest, get, ls, audio, mixdown --dest",
        },
        "replaces": [
            {"on": "error", "all": [r"no managed folder"],
             "hint": "the workspace folder is missing: the person picks one in the window."},
        ],
    },
    {
        "id": "rm",
        "group": "files",
        "sheet": 'clean up -> `rm PATH --dry-run`, then `rm PATH` (goes to _trash); `rm --purge` only after the user agrees',
        "covers": ["rm"],
        "use_when": "clean up: test renders, old versions, safety copies — in the managed "
                    "folder (never the user's own folders)",
        "example": "rm '@/renders/_test' --recursive --dry-run   then without --dry-run; "
                   "rm --purge (after the user agrees)",
        "since": "0.1",
        "card": "",
        "options": {
            "rm PATH...": "move to <root>/_trash/<time>/ (recoverable); @/ paths and globs "
                          "in the last part ok; refuses project/layout folders and anything "
                          "outside the managed folder ",
            "--recursive": "allow removing folders",
            "--dry-run": "list what would move (and sizes), change nothing",
            "--purge": "empty the trash for good (ask the user first)",
            "(auto)": "safety copies (_auto/before-*.blend) are capped at the newest "
                      "auto_snapshot_keep (default 8) per project",
        },
        "replaces": [],
    },
    {
        "id": "files",
        "group": "files",
        "sheet": 'files to / from the PC -> `put LOCAL --dest @/ai/` / `get PATH [--frames A-B]`',
        "covers": ["put", "get"],
        "use_when": "move files between you and the PC",
        "example": "put music.mp3 --dest //Audio/ | get //Renders/f001.png | "
                   "get //Renders/f_####.png --frames 1-90:10",
        "since": "0.1",
        "card": "move files to/from the PC -> put LOCAL --dest //Audio/ / get //path",
        "options": {
            "put LOCAL --dest //Audio/": "upload (tier C, sha256-checked)",
            "put --name N": "remote file name",
            "put --overwrite": "replace an existing file",
            "get //path [-o out]": "download",
            "get 'DIR\\sigh_####.png' --frames 700-740:5 [-o folder]":
                "many frames of a numbered sequence in one call (#### or %04d)",
        },
        "replaces": [
            {"on": "code", "all": [r"for .* in .*:\n?.*get "],
             "hint": "a range of frames: `get 'DIR\\name_####.png' --frames A-B[:step]` in one call."},
        ],
    },
    {
        "id": "pair",
        "group": "project",
        "sheet": 'connect to a Studiohand on another computer -> `pair ADDRESS --name "Claude Code"`, ask the person for the code, `pair --code CODE`',
        "covers": ["pair", "mcp"],
        "use_when": "the person gave you an address and this computer is not connected yet, or your key was refused",
        "example": 'pair https://broker.example --name "Claude Code" | pair --code ABCD-EFGH-JKMN',
        "since": "0.2",
        "card": "",
        "options": {
            "pair ADDRESS --name NAME": "ask to connect; the person's window shows a code for this request",
            "mcp": "not for you: apps like Codex start this to have Studiohand as a connected tool",
            "pair --code CODE": "finish with that code: saves this agent's own key in your home folder",
        },
        "replaces": [],
    },
    {
        "id": "pcs",
        "group": "files",
        "sheet": 'copy a file between two PCs / pick the PC -> `pcs`; `xfer PATH --from A --to B --dest @/ai/`; `--pc B` on any command',
        "covers": ["xfer", "pcs"],
        "use_when": "there is more than one PC (each runs Studiohand and is connected to the "
                    "same cloud broker): see which are online, run a command on one of them, "
                    "or copy a file (render, asset, .blend) from one to another",
        "example": "pcs | xfer @/renders/teaser.mp4 --from studio --to laptop --dest @/final/ | "
                   "ls --path @/ --pc laptop",
        "since": "0.1",
        "card": "",
        "options": {
            "pcs": "PCs connected right now (name, primary)",
            "xfer PATH --from A --to B --dest DIR/": "copy PC A -> PC B in encrypted "
                                                    "parts, sha256-checked (tier C on B)",
            "xfer --name N": "file name on the target PC",
            "xfer --overwrite": "replace an existing file on the target PC",
            "--pc NAME (any command)": "run it on that PC; default STUDIOHAND_PC, else the "
                                       "primary PC. @/ paths use that PC's workspace",
        },
        "replaces": [
            {"on": "error", "all": [r"this is PC '"],
             "hint": "the command reached the wrong PC: pass `--pc NAME` (see `pcs`)."},
        ],
    },
    {
        "id": "kicad",
        "group": "electronics",
        "sheet": 'live PCB editor -> `kicad status`, `kicad inspect`, `kicad shot --board-id ID` (rendered snapshot)\n'
                 '- edit the live PCB -> `kicad outline --start 100 100 --end 140 130 --board-id ID --why "outline"`, `kicad move R1 --at 110 115 --board-id ID --why "place"`, `kicad route --net GND --points "110,115;120,115" --board-id ID --why "trace"`, `kicad via --net GND --at 120 115 --board-id ID --why "via"`\n'
                 '- full live PCB scripting -> `kicad exec --code @pcb.py --board-id ID --why "edit"` (Allow scripts)\n'
                 '- version/check/export -> `kicad new @/final/Board.kicad_pcb --why "create"`, `kicad save @/final/Board_v2.kicad_pcb --board-id ID --why "snapshot"`, `kicad drc --live --board-id ID --output @/final/drc.json --why "check"`, `kicad export step --live --board-id ID --output @/final/Board.step --why "CAD exchange"`',
        "covers": ["kicad", "kicad_edit", "kicad_file"],
        "use_when": "design or inspect PCBs in the live KiCad 10 PCB Editor, position footprints, route traces and vias, run DRC/ERC, produce Gerbers/drill/BOM/netlist/STEP/GLB/STL and 3D board images",
        "example": 'kicad status | kicad inspect --kind footprints | kicad drc --live --board-id ID --output @/final/drc.json --why "check"',
        "since": "0.8.0",
        "card": "",
        "options": {
            "status": "live KiCad IPC version, board name, board_id, CLI availability and verified Windows editor/window selection",
            "inspect": "page footprints (with --ref for pads), nets, tracks, vias, shapes, zones or selection",
            "--kind KIND / --limit / --offset": "bounded inspection paging",
            "shot --board-id ID [--out PATH]": "3D PNG of an ephemeral live-board snapshot, not the GUI viewport",
            "outline --start X Y --end X Y": "create a rectangle on Edge.Cuts if none exists (coordinates in mm)",
            "move REF --at X Y [--rotation DEG]": "position an existing unlocked footprint",
            "route --net NAME --points 'X,Y;X,Y' --layer F.Cu --width MM": "add explicit traces on an enabled copper layer; no auto-router",
            "via --net NAME --at X Y --diameter MM --drill MM": "add a through via on an existing net",
            "select --refs REF,REF / refill": "select footprints or refill copper zones",
            "exec --code @FILE": "official kipy PCB API in a dedicated Python process; one commit, full Python with owner opt-in",
            "--board-id ID --why REASON": "required on live edits/snapshots; protects against changed/restarted boards",
            "new PATH": "create a blank .kicad_pcb or .kicad_sch on disk; open it in KiCad manually",
            "save PATH [--include-project]": "save a versioned copy of the live PCB; optionally include project settings",
            "drc / erc --input PATH --output PATH.json": "native KiCad checks on a saved PCB/schematic; check_passed distinguishes violations from CLI errors",
            "export FORMAT --input PATH --output DEST": "gerbers, drill, step, glb, stl, pos, pcb-pdf, sch-pdf, netlist, bom; output must be new",
            "--live --board-id ID": "for PCB DRC/exports/render, use a temporary copy of current in-memory PCB and project settings instead of saved input",
            "--layers F.Cu,B.Cu,Edge.Cuts": "required for gerbers/PCB PDF; list all relevant layers explicitly",
            "--board-only": "STEP/GLB/STL: exclude component 3D models",
            "render --input PATH --output PATH.png": "native KiCad 3D render from saved PCB or --live snapshot",
        },
        "replaces": [],
    },
    {
        "id": "freecad",
        "group": "cad",
        "sheet": 'work in the live FreeCAD GUI -> `freecad status`, `freecad inspect`, `freecad validate`, `freecad shot`, `freecad exec --code @model.py --why "edit"`\n'
                 '- exchange geometry -> `freecad formats`, `freecad import PATH.step`, `freecad export @/final/model.stl --all` (or `--objects Body`)\n'
                 '- manage native documents -> `freecad new NAME`, `freecad open PATH.FCStd`, `freecad activate NAME`, `freecad save @/final/model.FCStd`\n'
                 '- select, recompute and frame the view -> `freecad select NAME,NAME`, `freecad recompute`, `freecad view --view iso --fit`, `freecad undo`, `freecad redo`',
        "covers": ["freecad", "freecad_edit", "freecad_file"],
        "use_when": "live FreeCAD CAD: inspect and validate parametric solids, sketches, assemblies and meshes, build with full CAD Python, import/export CAD geometry and exchange files with other apps",
        "example": 'freecad formats | freecad import @/input/part.step | freecad inspect | freecad exec --code @model.py --why "edit" | freecad validate | freecad export @/final/part.stl --all',
        "since": "0.8.0",
        "card": "",
        "options": {
            "status": "live FreeCAD version, active document and open documents",
            "formats": "discover installed import/export suffixes and handler choices; optional handlers require Allow scripts",
            "inspect [NAME]": "object tree, dimensions, validity, solids, meshes, sketch constraints, state and selection; NAME includes properties",
            "validate": "report invalid objects and shape/mesh/sketch diagnostics (not an engineering safety certification)",
            "shot [-o PATH]": "PNG of the current 3D viewport",
            "new [NAME]": "create a new live document without closing existing documents",
            "activate NAME": "switch to an already-open document by internal Name",
            "exec --code @FILE --why REASON": "full FreeCAD Python in the active document; requires the owner's Allow scripts permission",
            "--document NAME": "guard: refuse if a different document is active (for operations on a document)",
            "view --view iso|front|rear|top|bottom|left|right --fit": "orient or frame the live viewport",
            "select NAME,NAME": "select by internal object names; no names clear selection",
            "recompute": "recompute the active document",
            "undo / redo": "undo or redo the active document transaction; inspect before use",
            "open PATH.FCStd": "open a saved native document without closing other documents",
            "import PATH": "insert geometry or merge a native FCStd into the active document; see formats",
            "save PATH.FCStd": "save native editable parametric history; explicit --overwrite required for an existing file",
            "export PATH --objects NAME,NAME": "export exact named objects or current selection; STEP, BREP, IGES, STL, OBJ, PLY, OFF plus installed handlers",
            "export PATH --all": "export visible root objects (avoiding duplicate history features)",
            "--handler MODULE": "choose a registered importer/exporter shown by formats (optional handlers require Allow scripts)",
            "--overwrite": "replace an existing primary output with owner's permission; existing sidecars are never overwritten",
            "--out PATH": "shot: local PNG destination",
        },
        "replaces": [],
    },
    {
        "id": "comfy",
        "group": "comfy",
        "sheet": 'run a workflow -> `comfy run NAME --set prompt="..." --wait` (`comfy workflows`; any graph: `comfy run @graph.json`; a render as input: `--input 5.image=@/renders/f_0001.png`)\n'
                 '- read / change the graph open in the user\'s ComfyUI -> `comfy canvas get`, `comfy canvas edit @ops.json` (one undo step), `comfy canvas shot`, `comfy run canvas --wait`\n'
                 '- what is installed, what is running -> `comfy status`, `comfy models`, `comfy nodes --search WORD`, `comfy nodes NAME`; `comfy free` gives Blender the VRAM back\n'
                 '- a model is missing -> `comfy find "krea lora"`, `comfy find OWNER/REPO`, `comfy download LINK --folder loras --wait` (say what and how big; ask above 10 GB)',
        "covers": ["comfy", "comfy_edit", "comfy_run", "comfy_download"],
        "use_when": "generate or process images / video with ComfyUI on the PC (local models, no "
                    "credits): run any workflow, build one node by node, or edit the graph the "
                    "user has open, like exec does in Blender. Paid cloud nodes are refused",
        "example": 'comfy run krea2-t2i --set prompt="a glass pen on slate" --set width=1024 --wait | '
                   "comfy canvas edit '[{\"op\":\"set\",\"node\":8,\"widget\":\"steps\",\"value\":12}]'",
        "since": "0.1",
        "card": "",
        "options": {
            "status": "online, VRAM, queue, and which workflow the user has open",
            "models [FOLDER]": "installed model files",
            "nodes [NAME] --search WORDS": "find node types; one NAME: its inputs, options, outputs",
            "api PATH": "read-only GET of ComfyUI's own API (/object_info/NODE, /history/ID, ...)",
            "workflows": "the ready-made ones in workflows/ with their settings",
            "run NAME|@file.json|canvas": "start a run; files land in @/ai/comfy/NAME_ID/",
            "job ID / jobs": "state, error and files of a run / this project's runs",
            "find WORDS|OWNER/REPO": "search Hugging Face; a repo's model files with sizes and links",
            "download LINK --folder F": "fetch a model (Hugging Face, Civitai; .safetensors / .gguf) "
                                        "into ComfyUI's folder F; checksum-checked, goes on after a drop",
            "--folder F": "download: loras, diffusion_models, vae, text_encoders, checkpoints, ...",
            "--sha256 HEX": "download: the checksum the site shows (Hugging Face's is used by itself)",
            "cancel ID": "stop a run or download this project started (never the user's own)",
            "free": "unload ComfyUI's models from the GPU",
            "canvas get|edit|load|undo|shot|api": "the open graph: read, change, open a workflow in "
                                                  "a new tab, undo, picture, API format",
            "--set KEY=VALUE": "a workflow setting, or NODE.input=value (node id, title or type)",
            "--input KEY=PATH": "a file on the PC for a setting or NODE.input",
            "--name N": "run: name of the result folder; canvas load: name of the new tab",
            "--wait [S]": "wait until it's finished (default up to 1800 s) and download the results",
            "--no-get": "with --wait: don't download",
            "--nodes 6,8": "canvas shot: zoom to these nodes",
            "--full": "canvas get: the complete workflow file",
            "--force": "run while Blender renders (they share the GPU; ask the user)",
            "--why TEXT": "reason, for the log",
        },
        "replaces": [
            {"on": "error", "all": [r"ComfyUI does not answer"],
             "hint": "ComfyUI is closed: `app open comfy` if the user listed it under apps, "
                     "else ask them to open it."},
            {"on": "error", "all": [r"editor's format"],
             "hint": "`comfy canvas load @file.json`, then `comfy run canvas --wait`."},
        ],
    },
    # ------------------------------------------------------------- exec helpers
    {
        "id": "agent-keys",
        "group": "change",
        "sheet": 'keyframes in Blender 5 (layered actions) -> `agent.fcurves(obj)` / `agent.keys` / `agent.clear_keys` in exec',
        "covers": ["agent.fcurves", "agent.keys", "agent.clear_keys", "agent.scene"],
        "use_when": "keyframes in Blender 5 layered actions: list, read, delete (whole "
                    "curves or a frame range)",
        "example": "agent.fcurves(obj); agent.keys(obj, 'Press'); "
                   "agent.clear_keys(obj, r'CTRL_Hand.*location', start=72)",
        "since": "0.1",
        "card": "keyframes in exec -> agent.fcurves / agent.keys / agent.clear_keys",
        "options": {
            "agent.scene(name=None)": "a scene (default: the window's)",
        },
        "replaces": [
            {"on": "code", "all": [r"\.layers\[[^\]]*\]\.strips|\.channelbags?\b"],
             "hint": "the Blender 5 layered-action walk is built in: `agent.fcurves(obj)`, "
                     "`agent.keys(obj, match)`, `agent.clear_keys(obj, match, start, end)`."},
            {"on": "code", "all": [r"\.action\.fcurves\b|\bact\.fcurves\b"],
             "hint": "Blender 5 actions have no .fcurves; use `agent.fcurves(obj)`."},
            {"on": "error", "all": [r"'Action' object has no attribute 'fcurves'"],
             "hint": "Blender 5 layered actions: use `agent.fcurves(obj)` (and agent.keys / "
                     "agent.clear_keys) in exec."},
        ],
    },
    {
        "id": "agent-nodes",
        "group": "change",
        "sheet": 'clean a node graph (layout + wiring, readable from screenshots) -> `agent.arrange_nodes(tree)` in exec; check it with `agent.node_report(tree)`',
        "covers": ["agent.arrange_nodes", "agent.node_report"],
        "use_when": "after building or changing a node graph, or to clean up spaghetti: lay "
                    "it out and wire it like an electrician (frames left to right by data "
                    "flow, columns, wires in their own lanes through reroutes, never behind a "
                    "node, local copies of input nodes per frame, a Group Input per frame) so "
                    "the user and any agent can read it frame by frame from screenshots; then "
                    "list what still makes it hard to read",
        "example": "result = agent.arrange_nodes('IR_InkTrail'); "
                   "result['report'] = agent.node_report('IR_InkTrail')",
        "since": "0.1",
        "card": "",
        "options": {
            "agent.arrange_nodes(tree, split_inputs=True, hide_unused=True, "
            "local_sources=True, route=True)":
                "tree = node tree, node-group / material name, material or GN modifier. "
                "Frames go left to right in data-flow order (ties keep the current order: drag "
                "a frame and re-run to reorder), columns by data flow, crossings minimised, "
                "nodes slid toward what they connect to. split_inputs: a Group Input per frame "
                "(unused sockets hidden). local_sources: cheap input nodes (Self Object -> "
                "Object Info, Scene Time, Position, Named Attribute ...) used in another frame "
                "get a copy there; originals left unused are removed. route: wires that skip "
                "columns run through reroutes in their own lanes (one trunk per output; "
                "through other frames on a bus below everything); unlabeled reroutes are "
                "redone (label one to keep it). Multi-input sockets (Join) are re-plugged in "
                "their join order. Runs on a hidden copy first: a failure leaves the graph "
                "unchanged. Returns before / after crossings, wires behind nodes, overlaps; "
                "measured False = sizes estimated: show the tree once (`shot --mode editor "
                "--target G`) and run again",
            "agent.node_report(tree)":
                "read-only: wire crossings, wires passing behind nodes, overlaps, links running "
                "right-to-left, nodes outside frames, math/compare/switch nodes without a "
                "label, unlabeled frames, links longer than 2000 units; readable = nothing to fix",
        },
        "replaces": [
            {"on": "code", "all": [r"def\s+\w*(layout|arrange|tidy)\w*\s*\(", r"\.nodes\b"],
             "hint": "node layout is built in: `agent.arrange_nodes(tree)` (frames left to "
                     "right, columns, no overlaps, a Group Input per frame), then "
                     "`agent.node_report(tree)` for what is still hard to read."},
        ],
    },
    {
        "id": "agent-strips",
        "group": "edit",
        "sheet": 'move / key strips, full-frame colour strip -> `agent.shift_strips` / `agent.strip_keys` / `agent.color_strip` in exec',
        "covers": ["agent.strip_keys", "agent.clear_strip_keys", "agent.shift_strips",
                   "agent.color_strip"],
        "use_when": "sequencer strips in exec: their keys, moving strips (keys follow once), "
                    "full-frame colour strips (5.2 makes Python ones 1x1)",
        "example": "agent.shift_strips(12, ['Title']); agent.color_strip('Black', (0,0,0), 5, 1, 48)",
        "since": "0.1",
        "card": "",
        "options": {},
        "replaces": [
            {"on": "code", "all": [r"new_effect\([^)]*COLOR"],
             "hint": "Python-created colour strips are 1x1 px in 5.2; "
                     "`agent.color_strip(name, rgb, channel, start, end)` makes a full-frame one."},
            {"on": "code", "all": [r"\.frame_start\s*[+-]=", r"strip|sequence"],
             "hint": "moving strips: `agent.shift_strips(frames, names)` (their keys follow once; "
                     "don't shift keys yourself too)."},
        ],
    },
    {
        "id": "agent-retime",
        "group": "edit",
        "sheet": 'retime animation / speed-ramp a rendered sequence -> `agent.retime([(old, new), ...])` / `agent.speed_strip(...)` in exec',
        "covers": ["agent.retime", "agent.speed_strip"],
        "use_when": "change timing: warp the animation in the .blend (slow a walk, tighten "
                    "a beat) or play a rendered sequence at varying speed in an edit",
        "example": "agent.retime([(338, 338), (444, 465)]); "
                   "agent.speed_strip('CLIP2', 'D:\\\\R\\\\seq\\\\', 'sigh_%04d.png', (486, 720), "
                   "speed=[(486, 1), (650, 1.3)], start=401, hold=73)",
        "since": "0.1",
        "card": "",
        "options": {
            "agent.retime(knots, ids=None, dry_run=False)":
                "knots [(old, new), ...] increasing; keys + handles of every action "
                "(layered too) or only of `ids`; outside the knots: shifted",
            "agent.speed_strip(name, directory, pattern, source, speed=None, start=1, "
            "channel=1, hold=0, scene=None)":
                "image strip from a numbered sequence; speed [(source_frame, x), ...] "
                "(linear between); hold = repeat the last frame; returns source_frames",
        },
        "replaces": [
            {"on": "code", "all": [r"keyframe_points", r"co\[0\]\s*=|co\.x\s*="],
             "hint": "moving key times by a mapping: `agent.retime([(old, new), ...])` warps "
                     "every action (layered included) with handles."},
            {"on": "code", "all": [r"new_image\(", r"elements\.append"],
             "hint": "variable-speed image strip: `agent.speed_strip(name, dir, 'x_%04d.png', "
                     "(first, last), speed=[(f, x), ...], start=S, hold=N)`."},
        ],
    },
    # ------------------------------------------------------------- setup / project
    {
        "id": "setup",
        "group": "project",
        "sheet": 'setup looks off / after a Blender restart -> `doctor`; add-on behind -> `update-addon` (tell the user)',
        "covers": ["doctor", "update-addon"],
        "use_when": "something about the connection or versions is off; bring the add-on "
                    "up to date",
        "example": "doctor | update-addon",
        "since": "0.1",
        "card": "setup looks off -> doctor (versions); update-addon",
        "options": {
            "update-addon --wait 120": "seconds to wait until Blender runs the new version "
                                       "(tier C, tell the user first)",
        },
        "replaces": [
            {"on": "error", "all": [r"unknown (cmd|command type)"],
             "hint": "Blender or the gateway runs an older version: `doctor` compares them; "
                     "`update-addon` updates the add-on."},
        ],
    },
    {
        "id": "project",
        "group": "project",
        "sheet": 'projects: create / note / replay -> `project start|note|rerun --name P`',
        "covers": ["project", "project_read", "project_write", "project_list"],
        "use_when": "project memory: create, show, annotate, replay the build, retire "
                    "replaced scripts",
        "example": "project rerun --name P --dry-run | project note --name P --kind decision "
                   "--text ... | project retire --name P --ids ID",
        "since": "0.1",
        "card": "rebuild a project in a fresh scene -> project rerun --name P [--dry-run]",
        "options": {
            "project start --name P --desc D [--title T]": "new project from templates/",
            "project show --name P": "PROJECT.md, scripts, sessions, recent activity",
            "project list": "all projects with status",
            "project note --name P --text T --kind note|decision|milestone|todo|issue":
                "append to the Log",
            "project status --name P --set active|paused|done|archived": "change status",
            "project rerun --name P [--from ID] [--to ID] [--dry-run]":
                "replay scripts/ into Blender, stop at the first error",
            "project retire --name P --ids ID,ID [--restore]":
                "move scripts to scripts/retired/ (or back)",
        },
        "replaces": [],
    },
    {
        "id": "session",
        "group": "project",
        "sheet": 'start and end a session -> `session start --project P` ... `session end --project P --summary ... --next ...`',
        "covers": ["session"],
        "use_when": "start: connection, projects, context and this card; end: the handoff "
                    "note (and the workarounds caught)",
        "example": "session start --project P | session end --project P --summary S --next N",
        "since": "0.1",
        "card": "",
        "options": {
            "session start [--json]": "briefing; --json: machine-readable",
            "session end --summary S [--next N] [--notes X] [--author A]":
                "writes sessions/<ts>.md, logs a milestone",
        },
        "replaces": [],
    },
    {
        "id": "capabilities",
        "group": "project",
        "sheet": 'anything not listed -> `capabilities --search WORD`',
        "covers": ["capabilities"],
        "use_when": "before building a workaround: is there a command for this?",
        "example": "capabilities --search undo",
        "since": "0.1",
        "card": "not listed here -> capabilities --search WORD",
        "options": {
            "--search WORDS": "matching entries in full",
            "--card": "only the problem -> command card",
            "--sheet": "the cheat sheet: every capability as one 'need -> command' line, "
                       "by job (also in AGENTS.md)",
            "--markdown / --write": "print / regenerate docs/capabilities.md (--write also "
                                    "refreshes the cheat sheet in AGENTS.md)",
        },
        "replaces": [],
    },
]

# Add-on commands whose client command has another name (or none of its own).
HANDLER_ROUTES = {
    "inspect_and_shot": "inspect_shot",
    "gn_inspect": "gn",
    "gn_attributes": "attrs",
    "run_and_verify": "verify",
    "self_update": "update-addon",
    "render_cancel": "cancel-render",
    "gn_screenshot": "batch",      # = shot --mode editor --editor geonodes; via batch
}

# Flags that only shape output or transport, not what the agent can do.
PLUMBING = {"--out", "--max-width", "--cols", "--cell-width", "--out-prefix"}


# ------------------------------------------------------------------ queries

def _text(c):
    return " ".join([c["id"], c["use_when"], c["example"], c["card"], " ".join(c["covers"])]
                    + [f"{k} {v}" for k, v in c.get("options", {}).items()]
                    + [r["hint"] for r in c["replaces"]]).lower()


def search(query):
    words = [w for w in (query or "").lower().split() if w]
    if not words:
        return list(CAPABILITIES)
    scored = []
    for c in CAPABILITIES:
        t = _text(c)
        n = sum(t.count(w) for w in words)
        if all(w in t for w in words) or n >= 2:
            scored.append((-n, c["id"], c))
    return [c for _, _, c in sorted(scored)]


def card_lines():
    return [c["card"] for c in CAPABILITIES if c["card"]]


def format_card():
    return "\n".join(["## What Studiohand can do (details: capabilities --search WORD)", ""]
                     + [f"- {line}" for line in card_lines()])


def format_entry(c):
    out = [f"{c['id']}  ({c['since']})", f"  use when: {c['use_when']}",
           f"  example:  {c['example']}"]
    if c["covers"]:
        out.append(f"  covers:   {', '.join(c['covers'])}")
    for k, v in c.get("options", {}).items():
        out.append(f"    {k}: {v}")
    for r in c["replaces"]:
        out.append(f"  instead of a workaround ({r['on']}): {r['hint']}")
    return "\n".join(out)


# ------------------------------------------------------------------ hints

def match(text, on):
    """Hints whose patterns all match `text`. on: "code" or "error"."""
    if not text:
        return []
    out = []
    for c in CAPABILITIES:
        for i, r in enumerate(c["replaces"]):
            if r["on"] == on and all(re.search(p, text) for p in r["all"]):
                out.append({"id": f"{c['id']}#{on}{i}", "capability": c["id"],
                            "hint": r["hint"]})
    return out


def _state_path():
    return Path(tempfile.gettempdir()) / "studiohand-hints.json"


def load_state():
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"started": None, "seen": {}}


def save_state(st):
    try:
        _state_path().write_text(json.dumps(st), encoding="utf-8")
    except OSError:
        pass


def reset_state():
    save_state({"started": time.strftime("%Y-%m-%dT%H:%M:%S"), "seen": {}})


def fresh_hints(hints, state=None):
    """Count every hint in the session state; return the ones not shown yet."""
    st = state if state is not None else load_state()
    new = []
    for h in hints:
        n = st["seen"].get(h["id"], 0)
        st["seen"][h["id"]] = n + 1
        if n == 0:
            new.append(h)
    if state is None:
        save_state(st)
    return new


def session_summary(state=None):
    """Workarounds seen this session, for the handoff note."""
    st = state if state is not None else load_state()
    if not st.get("seen"):
        return ""
    by_id = {c["id"]: c for c in CAPABILITIES}
    lines = []
    for hid, n in sorted(st["seen"].items(), key=lambda kv: -kv[1]):
        cap = by_id.get(hid.split("#")[0])
        lines.append(f"- {hid} x{n}: {cap['use_when'] if cap else ''}".rstrip(": "))
    return ("Workarounds caught this session (each is a command the agent "
            "could have used; frequent ones may need a better card line or a new command):\n"
            + "\n".join(lines))


# ------------------------------------------------------------------ docs

SHEET_GROUPS = [("look", "Look and measure (read-only)"),
                ("change", "Change the scene"),
                ("edit", "Edit and timing"),
                ("files", "Files, versions, renders"),
                ("sound", "Sound"),
                ("comfy", "ComfyUI (images and video on the PC)"),
                ("cad", "FreeCAD (live CAD document)"),
                ("electronics", "KiCad (live PCB editor and manufacturing files)"),
                ("project", "Project, session, setup")]
SHEET_START = "<!-- studiohand-commands:start (generated by `client.py capabilities --write`; don't edit) -->"
SHEET_END = "<!-- studiohand-commands:end -->"
SHEET_FILES = [Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "AGENTS.md"]


def format_sheet():
    """Every capability as one 'need -> command' line, grouped by job."""
    out = ["## Commands: need -> command",
           "",
           "Write `studiohand` below as the command you were given (the installed "
           "`studiohand-cli.exe`, or `python client/client.py`), always with `--project SLUG`. Details of any line: `capabilities --search WORD`. "
           "`@/x` = the project's folder on the PC (`folder`); `//x` = next to the open .blend.",
           ""]
    for key, title in SHEET_GROUPS:
        lines = [c["sheet"] for c in CAPABILITIES if c.get("group") == key]
        if lines:
            out += [f"**{title}**", ""] + [f"- {ln}" for ln in lines] + [""]
    return "\n".join(out).rstrip() + "\n"


def sheet_block():
    return f"{SHEET_START}\n{format_sheet()}{SHEET_END}"


def write_sheet_blocks():
    """Replace the generated block in AGENTS.md (it must already hold the markers)."""
    done = []
    for f in SHEET_FILES:
        text = f.read_text(encoding="utf-8")
        a, b = text.find(SHEET_START), text.find(SHEET_END)
        if a < 0 or b < 0:
            raise SystemExit(f"{f.name}: cheat-sheet markers missing")
        new = text[:a] + sheet_block() + text[b + len(SHEET_END):]
        if new != text:
            f.write_text(new, encoding="utf-8")
            done.append(f.name)
    return done


def render_markdown():
    out = ["# Capabilities",
           "",
           "Generated from `client/capabilities.py` by `client.py capabilities --markdown`.",
           "Don't edit by hand: change the registry and regenerate "
           "(tests/test_capabilities.py checks this file is current).",
           "",
           "## Session card",
           ""]
    out += [f"- {line}" for line in card_lines()]
    out += ["", "## All capabilities", "",
            "| capability | use when | example | since |", "|---|---|---|---|"]
    for c in CAPABILITIES:
        cells = [f"`{c['id']}`" + (f" ({', '.join(c['covers'])})" if c["covers"] else ""),
                 c["use_when"], f"`{c['example']}`", c["since"]]
        out.append("| " + " | ".join(x.replace("|", "\\|") for x in cells) + " |")
    out += ["", "## Options", ""]
    for c in CAPABILITIES:
        if c.get("options"):
            out += [f"### {c['id']}", ""]
            out += [f"- `{k}`: {v}" for k, v in c["options"].items()]
            out.append("")
    out += ["## Workarounds the client recognises", "",
            "When exec code or an error matches, the response carries `hints` (once per "
            "session each) and `session end` lists what was caught.", "",
            "| capability | on | hint |", "|---|---|---|"]
    for c in CAPABILITIES:
        for r in c["replaces"]:
            out.append(f"| `{c['id']}` | {r['on']} | {r['hint'].replace('|', chr(92) + '|')} |")
    return "\n".join(out) + "\n"


DOCS_PATH = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "docs" / "capabilities.md"
