# Capabilities

Generated from `client/capabilities.py` by `client.py capabilities --markdown`.
Don't edit by hand: change the registry and regenerate (tests/test_capabilities.py checks this file is current).

## Session card

- see the shot / several frames -> shot --mode render --frames 1-90:15 --scale 25
- small detail unreadable -> shot --focus "Armature:J_Bip_L_Hand+" --frame N
- see a movement in one picture -> shot --frames a-b:s --onion [--focus ...]
- check an editor (nodes, graph, sequencer) -> shot --mode editor --editor X (node graphs readable: --target G --tiles)
- judge motion / timing / keys -> motion --targets "Arm:Bone@tail" --frames a-b
- what's open / changed -> status (every response also carries _session.notice)
- sequencer / edit -> strips (data, works with the screen locked)
- sound -> audio --scene / --path X / --strip S [--against MUSIC]; mixdown
- a script replaces an earlier one -> exec ... --supersedes OLD_ID
- your change went wrong -> undo [--steps N] (--list first; --redo)
- need another .blend open -> open NAME.blend [--save] (don't ask the user)
- render frames / mp4 to disk -> render --frames A-B --out DIR\prefix_ [--mp4] --wait; stop any render: cancel-render
- where project files go -> folder --project P; then @/blend/.. @/renders/.. paths
- move files to/from the PC -> put LOCAL --dest //Audio/ / get //path
- keyframes in exec -> agent.fcurves / agent.keys / agent.clear_keys
- setup looks off -> doctor (versions); update-addon
- rebuild a project in a fresh scene -> project rerun --name P [--dry-run]
- not listed here -> capabilities --search WORD

## All capabilities

| capability | use when | example | since |
|---|---|---|---|
| `omniverse` (omniverse) | inspect and capture the live Omniverse Kit stage, build/edit a managed digital twin, simulate telemetry and physics, undo or export USD | `omniverse scene --limit 20` | 0.1 |
| `shot-render` (shot) | see what the camera sees, at one or several frames, in one call; or the viewport / window as the user sees it | `shot --mode render --frames 1-90:15 --scale 25 [--camera C]` | 0.1 |
| `shot-focus` (shot) | a small detail (hand, finger, face, prop) is a few pixels in the camera render; look at it close up before judging it | `shot --focus "Armature:J_Bip_L_Hand+" --frame 30 [--view front] [--size 800]` | 0.1 |
| `shot-onion` (shot) | judge a movement's path or smoothness in one image | `shot --frames 120-150:5 --onion [--focus "Armature:J_Bip_R_Hand+"]` | 0.1 |
| `shot-editor` (shot) | see a node graph, the sequencer, graph editor, dope sheet ... as the user sees it (opened temporarily if it isn't in the layout) | `shot --mode editor --editor geonodes --target GN_Card` | 0.1 |
| `shot-nodes` (shot) | a whole-graph capture is too small to read: see each frame of a node graph close up, as the user will read it, before calling it understandable. The node editor is maximised for the close-ups and the user's layout put back after; refused while the user drags / pans (retry in a few seconds) | `shot --mode editor --editor geonodes --target IR_InkTrail --tiles [--zoom "Record,Curve*"] [--readable 1.2]` | 0.1 |
| `motion` (motion) | you can't watch playback: measure how things move (speed per frame, pops, jitter, where it settles) and read keyframes as data | `motion --targets "Armature:J_Bip_R_Index3@tail" --frames 70-95 --relative-to Laptop [--keys Armature --match Press]` | 0.1 |
| `status` (status, ping) | what is open right now: file, unsaved changes, camera, frame, fps, engine, override, missing materials, busy rendering; is Blender there | `status   \|   ping` | 0.1 |
| `ls` (ls) | list a folder on the PC read-only (render output, audio), image sequences grouped with missing frames | `ls --path //Renders --pattern exr$` | 0.1 |
| `inspect` (inspect, inspect_shot, scene) | the scene as data in one shot: objects, modifiers, GN summaries, diagnostics; materials or a node tree as exact JSON | `inspect \| scene --detail node_tree --target MyMaterial` | 0.1 |
| `gn` (gn, attrs) | Geometry Nodes: a node group as data with diagnostics; attribute statistics of the evaluated mesh per frame | `gn --group GN_Card \| attrs --object Card --attributes pop --frames 1,30,60` | 0.1 |
| `verify` (verify) | run code, then walk frames measuring attributes and take shots, in one round trip (recorded like exec) | `verify --code @f.py --frames 1,60 --attributes pop --shots 60` | 0.1 |
| `batch` (batch) | several read-only commands (status, inspect, shot, strips, ...) in one round trip | `batch --file reqs.json   # [{"cmd": "status"}, {"cmd": "shot", "args": {...}}]` | 0.1 |
| `strips` (strips) | the sequencer as data: strips, channels, frames, sources, volumes, keys | `strips` | 0.1 |
| `audio` (audio, mixdown) | you can't hear: loudness per frame, hits, pitched or not, key, clash with music; one verified mixdown file | `audio --scene --marks 363,381 \| audio --path //a.wav --against //music.mp3` | 0.1 |
| `exec` (exec) | change the scene with bpy code; successful scripts become the project's replayable build | `exec --code @step.py --why "..." [--no-record for probes] [--supersedes OLD_ID]` | 0.1 |
| `undo` (undo) | one of your changes went wrong: take back your last N changes exactly (up to 32), redo them, or list them; refuses if the user's edits are in between | `undo --list \| undo --steps 2 \| undo --redo` | 0.1 |
| `save` (save, export) | save the user's file as a new version next to it, or export | `save --name 08 --beside [--overwrite]` | 0.1 |
| `open` (open) | work in another .blend (storyboard <-> edit file) without asking the user to open it | `open edit_v15.blend [--save \| --discard]` | 0.1 |
| `render` (render) | render a frame range or an mp4 to disk (final frames, a re-render of part of a sequence, a motion video) without exec, and get the scene settings back automatically | `render --frames 540-720 --out 'D:\R\seq\sigh_' --hide SUN_Marker --wait` | 0.1 |
| `cancel-render` (cancel-render, render_cancel) | a render is running (busy_rendering in status, or commands answer 'Blender is rendering') and the user wants Blender free again: an agent render or one the user started with F12 / Ctrl+F12 and can't stop themselves | `cancel-render --project P   (then status: busy_rendering false)` | 0.1 |
| `restart-blender` (restart-blender, restart_blender) | Blender does not answer (a blocking render or a script froze it, or it crashed) and the user is away: the gateway on the PC ends Blender and starts it again. Unsaved changes in the old Blender are lost | `restart-blender @/blend/x_v3.blend   (then status)` | 0.1 |
| `job` (job, job_status) | work that needs the PC itself rather than Blender: ffmpeg, GPU tools, batches. Only scripts in the PC's jobs folder run, and only the person can put one there | `job encode_mp4 --detach --wait --args "--frames @/renders/f_%04d.png --start 1 --end 48 --out @/final/clip.mp4"` | 0.1 |
| `worker` (worker, worker_list, worker_submit, worker_status, worker_result, worker_cancel, worker_history, worker_tools, worker_transcript, worker_approve, worker_reject) | delegate asynchronous text, JSON, script generation or actual software tasks to Magnitude on this PC. Grant tool commands, review exact pending actions and inspect execution transcripts. | `worker submit --model MODEL --prompt "Review this file" --input @/ai/draft.py --why "Check draft"` | 0.1 |
| `app` (app) | the work needs another program on the PC: run it from its command line on project files (a Nuke or After Effects render, a Houdini script, an ffmpeg convert) and read its output, or open and close its window. Only programs the person added in the Studiohand window. It can't click inside a window | `app list   then   app run ffmpeg --args "-i @/renders/a.mov @/final/a.mp4" --wait` | 0.1 |
| `feature` (feature) | before working out a program's command line: look for a saved feature. And after: when a command worked and will be needed again, or the person asks for a new feature of a program, save it, so every agent on this PC can use it in one line | `feature run ffmpeg preview --set input=@/renders/a.mov --set output=@/final/a.mp4 --wait` | 0.6 |
| `blenders` (blenders) | the user works in their Blender and wants you in a separate one: a headless worker the gateway runs on the same PC. Start it with `restart-blender --blender worker [FILE]`, then every command with `--blender worker`. One .blend can be open in only one Blender: work on a copy (save --dest @/blend/NAME_worker.blend) and hand results back as files, renders or a saved version | `export STUDIOHAND_BLENDER=worker; restart-blender @/blend/shot_worker.blend; status; exec --code @step.py; render --frames 1-48 --out @/renders/w/f_ --wait` | 0.1 |
| `folder` (folder) | keep a project's files together on the PC in the folder the agent manages: blends, renders, edit, AI outputs, references, audio, finals | `folder --project P   then   save --dest @/blend/P_v1.blend \| render --out @/renders/clip2/f_ \| put x.png --dest @/ai/ \| ls --path @/` | 0.1 |
| `rm` (rm) | clean up: test renders, old versions, safety copies — in the managed folder (never the user's own folders) | `rm '@/renders/_test' --recursive --dry-run   then without --dry-run; rm --purge (after the user agrees)` | 0.1 |
| `files` (put, get) | move files between you and the PC | `put music.mp3 --dest //Audio/ \| get //Renders/f001.png \| get //Renders/f_####.png --frames 1-90:10` | 0.1 |
| `pair` (pair, mcp) | the person gave you an address and this computer is not connected yet, or your key was refused | `pair https://broker.example --name "Claude Code" \| pair --code ABCD-EFGH-JKMN` | 0.2 |
| `pcs` (xfer, pcs) | there is more than one PC (each runs Studiohand and is connected to the same cloud broker): see which are online, run a command on one of them, or copy a file (render, asset, .blend) from one to another | `pcs \| xfer @/renders/teaser.mp4 --from studio --to laptop --dest @/final/ \| ls --path @/ --pc laptop` | 0.1 |
| `kicad` (kicad, kicad_edit, kicad_file) | design or inspect PCBs in the live KiCad 10 PCB Editor, position footprints, route traces and vias, run DRC/ERC, produce Gerbers/drill/BOM/netlist/STEP/GLB/STL and 3D board images | `kicad status \| kicad inspect --kind footprints \| kicad drc --live --board-id ID --output @/final/drc.json --why "check"` | 0.8.0 |
| `freecad` (freecad, freecad_edit, freecad_file) | live FreeCAD CAD: inspect and validate parametric solids, sketches, assemblies and meshes, build with full CAD Python, import/export CAD geometry and exchange files with other apps | `freecad formats \| freecad import @/input/part.step \| freecad inspect \| freecad exec --code @model.py --why "edit" \| freecad validate \| freecad export @/final/part.stl --all` | 0.8.0 |
| `comfy` (comfy, comfy_edit, comfy_run, comfy_download) | generate or process images / video with ComfyUI on the PC (local models, no credits): run any workflow, build one node by node, or edit the graph the user has open, like exec does in Blender. Paid cloud nodes are refused | `comfy run krea2-t2i --set prompt="a glass pen on slate" --set width=1024 --wait \| comfy canvas edit '[{"op":"set","node":8,"widget":"steps","value":12}]'` | 0.1 |
| `agent-keys` (agent.fcurves, agent.keys, agent.clear_keys, agent.scene) | keyframes in Blender 5 layered actions: list, read, delete (whole curves or a frame range) | `agent.fcurves(obj); agent.keys(obj, 'Press'); agent.clear_keys(obj, r'CTRL_Hand.*location', start=72)` | 0.1 |
| `agent-nodes` (agent.arrange_nodes, agent.node_report) | after building or changing a node graph, or to clean up spaghetti: lay it out and wire it like an electrician (frames left to right by data flow, columns, wires in their own lanes through reroutes, never behind a node, local copies of input nodes per frame, a Group Input per frame) so the user and any agent can read it frame by frame from screenshots; then list what still makes it hard to read | `result = agent.arrange_nodes('IR_InkTrail'); result['report'] = agent.node_report('IR_InkTrail')` | 0.1 |
| `agent-strips` (agent.strip_keys, agent.clear_strip_keys, agent.shift_strips, agent.color_strip) | sequencer strips in exec: their keys, moving strips (keys follow once), full-frame colour strips (5.2 makes Python ones 1x1) | `agent.shift_strips(12, ['Title']); agent.color_strip('Black', (0,0,0), 5, 1, 48)` | 0.1 |
| `agent-retime` (agent.retime, agent.speed_strip) | change timing: warp the animation in the .blend (slow a walk, tighten a beat) or play a rendered sequence at varying speed in an edit | `agent.retime([(338, 338), (444, 465)]); agent.speed_strip('CLIP2', 'D:\\R\\seq\\', 'sigh_%04d.png', (486, 720), speed=[(486, 1), (650, 1.3)], start=401, hold=73)` | 0.1 |
| `setup` (doctor, update-addon) | something about the connection or versions is off; bring the add-on up to date | `doctor \| update-addon` | 0.1 |
| `project` (project, project_read, project_write, project_list) | project memory: create, show, annotate, replay the build, retire replaced scripts | `project rerun --name P --dry-run \| project note --name P --kind decision --text ... \| project retire --name P --ids ID` | 0.1 |
| `session` (session) | start: connection, projects, context and this card; end: the handoff note (and the workarounds caught) | `session start --project P \| session end --project P --summary S --next N` | 0.1 |
| `capabilities` (capabilities) | before building a workaround: is there a command for this? | `capabilities --search undo` | 0.1 |

## Options

### omniverse

- `status | scene | inspect | shot | sim_status`: read live stage, list prims, inspect attributes, capture the viewport and monitor simulation (tier A)
- `preview | build | edit | tick | undo | frame`: create a session-layer preview, build a manufacturing cell, apply structured operations, simulate telemetry, undo one managed transaction or frame an existing prim (tier B)
- `physics_setup`: add isolated collision tray and three rigid body crates to the managed twin (tier B)
- `sim_start | sim_pause | sim_resume | sim_step | sim_stop | sim_reset`: run or control fixed-step physics and simulated telemetry (tier B)
- `--engine physx|basic`: sim_start: native PhysX by default; basic is explicit limited gravity/plane collision
- `--duration N`: sim_start: maximum simulated seconds (1–120, default 30)
- `--count N`: sim_step: number of fixed steps while paused (1–60, default 1)
- `export`: export the managed layer as a new USDA file (tier C)
- `--limit N`: scene: 1–200 prims
- `--prim PATH`: inspect: absolute USD prim path
- `--stage-id ID`: stage ID from status for all mutations; refuses if the user switched stages
- `--name NAME`: preview: unique USD identifier; /StudiohandPreview_NAME must not exist
- `--shape cube|sphere`: preview primitive (cube or sphere)
- `--position X Y Z`: preview: position in stage units
- `--size N`: preview: cube side length / sphere diameter in stage units
- `--ops @FILE`: edit: JSON list of create/update operations under /StudiohandTwin; local meters and Z-up
- `--step N`: tick: simulated telemetry step (0–100000)
- `--dest PATH`: export: new .usda destination in an approved folder
- `--why TEXT`: reason shown in Studiohand for edits or export

### shot-render

- `--mode viewport|opengl|render|editor|window`: viewport = the user's 3D view as is; opengl = fast viewport render; render = the real renderer through the camera; editor / window: see shot-editor
- `--frame N`: show or render that frame (the user's frame is restored after)
- `--frames 1,20,40 | 1-75:15`: render mode: several frames in ONE call, one contact sheet
- `--camera C`: through that camera (opengl renders from it too)
- `--scene S`: render mode: another scene
- `--scale 25`: render mode: preview resolution %
- `--samples 32`: render mode: preview samples
- `--each`: with --frames: every frame also as its own PNG
- `--views 4pack`: viewport: four angles stitched into one image
- `--full`: send full resolution (default: downscaled to --max-width 1280)

### shot-focus

- `--focus TARGETS`: Obj, Armature:Bone, globs (Armature:J_Bip_L_*), Bone+ = the bone and all below it; comma list
- `--view camera|front|back|left|right|top|bottom`: look from the scene camera's side (default) or a fixed side
- `--size 800`: image size in px
- `--margin 1.25`: framing margin around the target
- `--lens 50`: lens of the temporary camera (mm)
- `--no-clip`: keep what's in front of the target (default: clipped away)
- `--mode opengl`: faster viewport-shaded close-up instead of a render

### shot-onion

- `--onion`: with --frames: also one image with the frames overlaid, last frame solid, ghosts blue (early) to orange (late)

### shot-editor

- `--editor shader|geonodes|compositor|sequencer|graph|dopesheet|timeline|image|outliner|properties|view3d|text`: which editor to capture
- `--target NAME`: material or node group to pin and show
- `--maximize`: bring the editor up maximised for the capture (switching the largest area to it if the layout has none, leaving the user's own maximised view first), then put the user's layout back exactly. Done in safe steps, one screen change per command. Automatic for --tiles / --zoom and whenever the editor is not on screen
- `--restore-layout`: put the user's layout back after an interrupted --maximize (nothing is captured)
- `--no-open`: fail when the layout has no such editor, instead of bringing it up for the capture
- `--mode window`: the whole Blender window

### shot-nodes

- `--tiles`: node editors: the overview plus one close-up per top-level frame, left to right; a frame too big for one readable view is split into tiles (at most 16 images; data.tiles says what each shows)
- `--zoom LIST`: node editors: close-ups of these frames / nodes only: labels, names or globs, case-insensitive, comma list
- `--readable 1.0`: text size in the PNG, 1.0 = like Blender's UI at 100 %; higher = bigger text, more tiles (data.tiles[].text_scale = what you got)

### motion

- `--targets LIST`: Obj, Armature:Bone, globs, Bone+; @head/@tail/@both
- `--frames a-b[:step]`: range to sample (default: the scene range)
- `--relative-to OBJ`: measure in that object's space (e.g. the laptop)
- `--positions`: also the positions (mm) per sample
- `--keys OBJ`: dump that object's keyframes [frame, value, interpolation]
- `--match REGEX`: with --keys: only matching data paths

### status

- `ping`: is Blender reachable; add-on and gateway versions
- `_session.notice (every response)`: file switched, user edits, strips/keys/objects changed since your last command

### ls

- `--path //Renders`: // = the open .blend's folder; any folder the person opened too
- `--pattern REGEX`: filter file names
- `--limit 200`: max entries

### inspect

- `inspect --max-objects 60`: cap on listed objects
- `inspect --no-mesh-stats`: skip vertex/face counts (faster on big scenes)
- `inspect_shot --shot-mode viewport|opengl|window`: inspect plus one capture
- `scene --detail objects|materials|node_tree`: what to dump (scene lists every object: prefer status/inspect on big scenes)
- `scene --target NAME`: the material / node group for --detail node_tree

### gn

- `gn --group NAME`: node group (default: picked automatically)
- `gn --no-links`: leave the links out (smaller)
- `attrs --object OBJ`: object to measure (default: picked automatically)
- `attrs --attributes a,b`: which attributes (default: all)
- `attrs --frames 1,30,60`: frames to measure
- `gn_screenshot (add-on)`: same as shot --mode editor --editor geonodes --target G (reachable through batch)

### verify

- `--code @f.py`: the change (same gate as exec)
- `--why TEXT`: one-line intent, as for exec
- `--frames 1,60`: stop frames to measure
- `--attributes a,b`: attributes to measure
- `--object OBJ`: object to measure
- `--shots 60`: frames to capture
- `--shot-mode viewport|opengl|render`: how to capture
- `--no-record / --supersedes ID`: as for exec

### batch

- `--file reqs.json`: up to 20 read-only requests

### strips

- `--scene S`: another scene
- `--limit 500`: max strips

### audio

- `audio --path //a.wav`: a sound file on the PC
- `audio --strip NAME`: one sound strip of the edit
- `audio --scene`: a mixdown of the whole edit as it plays now
- `audio --in-scene S`: which scene (default: the window's)
- `audio --against //music.mp3`: key and chroma comparison: clash risk
- `audio --marks 363,381`: mark frames in the waveform, loudness there
- `audio --fps 30`: fps for a --path file (default: the scene's)
- `audio --start-frame N`: --path: the edit frame the file starts on
- `audio --no-per-frame`: drop the per-frame loudness list
- `mixdown --dest //Audio/mix.wav`: render the edit's sound to a WAV (tier C)
- `mixdown --name N`: file name in the project's folder when --dest is not given
- `mixdown --overwrite`: replace an existing file
- `mixdown --analyze`: also run the audio analysis on it
- `mixdown --marks 363,381`: frames to mark in that analysis

### exec

- `--code @f.py`: bpy code (allowlisted imports: bpy, mathutils, bmesh, math, json, re, random, time, numpy, itertools, functools, collections, statistics); `agent.*` helpers are predefined
- `--why TEXT`: one-line intent (logged, names the undo step)
- `--no-record`: a probe: not saved to scripts/ (still an undoable change)
- `--supersedes ID,ID`: move the scripts this one replaces to scripts/retired/

### undo

- `--steps N`: how many agent changes (1-32; probes after them go too)
- `--redo`: put undone changes back (gone after any new change)
- `--list`: history newest first, can_undo/can_redo, auto snapshot paths
- `--force`: also take back the user's own edits in between (ask them first)
- `--keep-scripts`: don't move the undone changes' scripts to scripts/retired/
- `--raw`: old behaviour: N plain Blender undo steps

### save

- `save --name N`: file name without .blend
- `save --dest @/blend/x.blend`: save as that file and switch to it (@/ = the project's managed folder; or an absolute path in the write roots)
- `save --beside`: next to the open file, and switch to it (File > Save As)
- `save --copy`: with --beside/--dest: write a copy, keep working in the current file
- `save --overwrite`: with --beside/--dest: replace an existing file
- `(no --beside)`: a copy in the project's folder
- `export --name N --format glb|gltf|fbx|obj`: export into the project's folder

### open

- `open PATH`: a bare name = next to the open file; //sub/x.blend; or an absolute path inside the folders the person opened. Waits until it is open and prints its file / scenes / frame range
- `--save`: the open file has unsaved changes: save it first (not needed when the only changes are your --no-record probes; status -> since_load)
- `--discard`: drop the unsaved changes (a copy is kept in the project's folder)
- `--wait 90`: seconds to wait for the load

### render

- `--frames A-B`: frame range (the scene's own range is restored after)
- `--out DIR\ | DIR\prefix_`: output folder (+ name prefix); // = the open .blend's folder; must be inside the write roots
- `--format png|jpg|exr|mp4 / --mp4`: image sequence (default png) or H.264 mp4
- `--quality HIGH`: mp4 constant_rate_factor
- `--audio`: mp4 with sound
- `--hide A,B`: objects/collections hidden for this render only
- `--camera C / --scene S / --scale 50`: for this render only
- `--wait [SECONDS]`: block until done, printing progress (status shows agent_render meanwhile)
- `--why TEXT`: reason, for the log

### cancel-render

- `--reload`: the render shows inside the main window (Render In: Keep User Interface / Image Editor / Maximized): stop it by reloading the file; the file as it was (unsaved changes too) is saved to a copy first (copy in the reply)
- `--force`: also stop a render another agent started for a different project
- `--wait [SECONDS]`: wait until Blender is free (default 60; 0 = don't wait)
- `--why TEXT`: reason, for the log

### restart-blender

- `NAME.blend`: file to open after the restart (default: an empty scene)
- `--force`: restart even though Blender still answers; without it that is refused (use cancel-render for a stuck background render)
- `--stop`: with --blender WORKER: stop that headless Blender instead of restarting it
- `--why TEXT`: reason, for the log

### job

- `NAME`: the job (jobs/NAME.py); `--list` shows the jobs and which are approved
- `--args "..."`: the job's arguments as one quoted line; @/ = the project's folder on the PC; paths must stay inside it
- `--args-json JSON`: the arguments as a JSON list of strings
- `--job-timeout S`: seconds the job may run (default: its manifest value; capped by the gateway)
- `--detach`: return a job id at once; a foreground job may run ~100 s at most
- `--wait [SECONDS]`: detach, then wait until it ends, printing progress
- `--status ID`: state, exit code, output tail
- `--log ID`: the last 200 KB of output (all of it is in @/_jobs/ID.out.log)
- `--kill ID`: stop a running job. Different programs run side by side, up to 4; the same one runs once at a time
- `--list`: the PC's scripts, approved or not (with fingerprints), and recent runs
- `--why TEXT`: reason, for the log

### worker

- `list | history`: test connectivity and list model IDs, or show recent project jobs
- `submit --prompt TEXT`: start a job, or use --prompt @FILE with MCP files
- `--model ID`: override the locally configured model
- `--input @/PATH`: UTF-8 project input (repeatable)
- `--output NAME`: new draft filename under @/ai/workers/ID/
- `--context-length N / --max-tokens N / --job-timeout S`: lower local context, generation and time limits
- `--format text|json / --schema @FILE`: request text, JSON object or strict object schema
- `status ID | result ID [--offset N] | cancel ID`: check log, read draft by character offset or stop
- `tools | transcript ID`: discover gateway command types or read the paginated action log
- `--reasoning-effort LEVEL`: model-supported reasoning mode; none for fast tool tasks on Gemma
- `--tools @FILE`: job-specific JSON grants for iterative software commands
- `--cad`: bounded unattended FreeCADCmd design, validation and native file delivery
- `--accept @FILE`: independent senior geometry criteria (parts, checks and probes)
- `--max-steps N`: maximum delegated tool actions (1-24, default 8)
- `approve ID --action-id ACTION | reject ID --action-id ACTION`: decide the exact pending command
- `--why TEXT`: intent for the Studiohand window

### app

- `list | open NAME | close NAME | run NAME`: what to do; `list` shows the programs and whether each is open
- `--args "..."`: the program's arguments as one quoted line; @/ = the project's folder; paths must be inside the allowed folders
- `--args-json JSON`: the arguments as a JSON list of strings
- `--script @FILE`: run: a script you wrote for this program; put {file:NAME} into the arguments where its path belongs. Only where the person allowed scripts (`app list`: own_scripts)
- `--stdin @FILE`: run: text the program reads as its input (same rule)
- `--cwd DIR`: working folder (default: the program's folder)
- `--force`: close: end it even if it asks to save (unsaved work is lost; ask the user first)
- `--detach`: run: return an id at once; then `job --status ID`, `job --log ID`
- `--wait [SECONDS]`: run: wait until it ends, printing its output
- `--job-timeout S`: run: seconds it may take (default 900)
- `--why TEXT`: reason, for the log

### feature

- `list | show PROGRAM [NAME] | run PROGRAM NAME | save PROGRAM | remove PROGRAM NAME`: what to do
- `--set INPUT=VALUE`: run: one input (repeatable); `feature show` lists them
- `--dry-run`: run: only show the command it would send
- `--from @FILE`: save: JSON {"features": {NAME: {about, args, inputs}}}; see docs/add-a-tool.md
- `--replace`: save: overwrite features of the same name
- `--detach`: run: return an id at once; then `job --status ID`
- `--wait [SECONDS]`: run: wait until it ends, printing its output
- `--job-timeout S`: run: seconds it may take
- `--why TEXT`: reason, for the log

### blenders

- `--blender NAME`: which Blender: main (the user's, default) or a worker
- `restart-blender --blender NAME [FILE]`: start / restart the worker on a file
- `restart-blender --blender NAME --stop`: stop the worker

### folder

- `folder`: create <workspace>/<project>/{blend,renders,edit,ai,reference,audio,final} if missing and list it (tier C)
- `--sub a,b`: create these subfolders instead
- `--list`: only list, create nothing
- `@/sub/file (any path)`: = <workspace>/<project>/sub/file in open, save --dest, render --out, put --dest, get, ls, audio, mixdown --dest

### rm

- `rm PATH...`: move to <root>/_trash/<time>/ (recoverable); @/ paths and globs in the last part ok; refuses project/layout folders and anything outside the managed folder 
- `--recursive`: allow removing folders
- `--dry-run`: list what would move (and sizes), change nothing
- `--purge`: empty the trash for good (ask the user first)
- `(auto)`: safety copies (_auto/before-*.blend) are capped at the newest auto_snapshot_keep (default 8) per project

### files

- `put LOCAL --dest //Audio/`: upload (tier C, sha256-checked)
- `put --name N`: remote file name
- `put --overwrite`: replace an existing file
- `get //path [-o out]`: download
- `get 'DIR\sigh_####.png' --frames 700-740:5 [-o folder]`: many frames of a numbered sequence in one call (#### or %04d)

### pair

- `pair ADDRESS --name NAME`: ask to connect; the person's window shows a code for this request
- `mcp`: not for you: apps like Codex start this to have Studiohand as a connected tool
- `pair --code CODE`: finish with that code: saves this agent's own key in your home folder

### pcs

- `pcs`: PCs connected right now (name, primary)
- `xfer PATH --from A --to B --dest DIR/`: copy PC A -> PC B in encrypted parts, sha256-checked (tier C on B)
- `xfer --name N`: file name on the target PC
- `xfer --overwrite`: replace an existing file on the target PC
- `--pc NAME (any command)`: run it on that PC; default STUDIOHAND_PC, else the primary PC. @/ paths use that PC's workspace

### kicad

- `status`: live KiCad IPC version, board name, board_id, CLI availability and verified Windows editor/window selection
- `inspect`: page footprints (with --ref for pads), nets, tracks, vias, shapes, zones or selection
- `--kind KIND / --limit / --offset`: bounded inspection paging
- `shot --board-id ID [--out PATH]`: 3D PNG of an ephemeral live-board snapshot, not the GUI viewport
- `outline --start X Y --end X Y`: create a rectangle on Edge.Cuts if none exists (coordinates in mm)
- `move REF --at X Y [--rotation DEG]`: position an existing unlocked footprint
- `route --net NAME --points 'X,Y;X,Y' --layer F.Cu --width MM`: add explicit traces on an enabled copper layer; no auto-router
- `via --net NAME --at X Y --diameter MM --drill MM`: add a through via on an existing net
- `select --refs REF,REF / refill`: select footprints or refill copper zones
- `exec --code @FILE`: official kipy PCB API in a dedicated Python process; one commit, full Python with owner opt-in
- `--board-id ID --why REASON`: required on live edits/snapshots; protects against changed/restarted boards
- `new PATH`: create a blank .kicad_pcb or .kicad_sch on disk; open it in KiCad manually
- `save PATH [--include-project]`: save a versioned copy of the live PCB; optionally include project settings
- `drc / erc --input PATH --output PATH.json`: native KiCad checks on a saved PCB/schematic; check_passed distinguishes violations from CLI errors
- `export FORMAT --input PATH --output DEST`: gerbers, drill, step, glb, stl, pos, pcb-pdf, sch-pdf, netlist, bom; output must be new
- `--live --board-id ID`: for PCB DRC/exports/render, use a temporary copy of current in-memory PCB and project settings instead of saved input
- `--layers F.Cu,B.Cu,Edge.Cuts`: required for gerbers/PCB PDF; list all relevant layers explicitly
- `--board-only`: STEP/GLB/STL: exclude component 3D models
- `render --input PATH --output PATH.png`: native KiCad 3D render from saved PCB or --live snapshot

### freecad

- `status`: live FreeCAD version, active document and open documents
- `formats`: discover installed import/export suffixes and handler choices; optional handlers require Allow scripts
- `inspect [NAME]`: object tree, dimensions, validity, solids, meshes, sketch constraints, state and selection; NAME includes properties
- `validate`: report invalid objects and shape/mesh/sketch diagnostics (not an engineering safety certification)
- `shot [-o PATH]`: PNG of the current 3D viewport
- `new [NAME]`: create a new live document without closing existing documents
- `activate NAME`: switch to an already-open document by internal Name
- `exec --code @FILE --why REASON`: full FreeCAD Python in the active document; requires the owner's Allow scripts permission
- `--document NAME`: guard: refuse if a different document is active (for operations on a document)
- `view --view iso|front|rear|top|bottom|left|right --fit`: orient or frame the live viewport
- `select NAME,NAME`: select by internal object names; no names clear selection
- `recompute`: recompute the active document
- `undo / redo`: undo or redo the active document transaction; inspect before use
- `open PATH.FCStd`: open a saved native document without closing other documents
- `import PATH`: insert geometry or merge a native FCStd into the active document; see formats
- `save PATH.FCStd`: save native editable parametric history; explicit --overwrite required for an existing file
- `export PATH --objects NAME,NAME`: export exact named objects or current selection; STEP, BREP, IGES, STL, OBJ, PLY, OFF plus installed handlers
- `export PATH --all`: export visible root objects (avoiding duplicate history features)
- `--handler MODULE`: choose a registered importer/exporter shown by formats (optional handlers require Allow scripts)
- `--overwrite`: replace an existing primary output with owner's permission; existing sidecars are never overwritten
- `--out PATH`: shot: local PNG destination

### comfy

- `status`: online, VRAM, queue, and which workflow the user has open
- `models [FOLDER]`: installed model files
- `nodes [NAME] --search WORDS`: find node types; one NAME: its inputs, options, outputs
- `api PATH`: read-only GET of ComfyUI's own API (/object_info/NODE, /history/ID, ...)
- `workflows`: the ready-made ones in workflows/ with their settings
- `run NAME|@file.json|canvas`: start a run; files land in @/ai/comfy/NAME_ID/
- `job ID / jobs`: state, error and files of a run / this project's runs
- `find WORDS|OWNER/REPO`: search Hugging Face; a repo's model files with sizes and links
- `download LINK --folder F`: fetch a model (Hugging Face, Civitai; .safetensors / .gguf) into ComfyUI's folder F; checksum-checked, goes on after a drop
- `--folder F`: download: loras, diffusion_models, vae, text_encoders, checkpoints, ...
- `--sha256 HEX`: download: the checksum the site shows (Hugging Face's is used by itself)
- `cancel ID`: stop a run or download this project started (never the user's own)
- `free`: unload ComfyUI's models from the GPU
- `canvas get|edit|load|undo|shot|api`: the open graph: read, change, open a workflow in a new tab, undo, picture, API format
- `--set KEY=VALUE`: a workflow setting, or NODE.input=value (node id, title or type)
- `--input KEY=PATH`: a file on the PC for a setting or NODE.input
- `--name N`: run: name of the result folder; canvas load: name of the new tab
- `--wait [S]`: wait until it's finished (default up to 1800 s) and download the results
- `--no-get`: with --wait: don't download
- `--nodes 6,8`: canvas shot: zoom to these nodes
- `--full`: canvas get: the complete workflow file
- `--force`: run while Blender renders (they share the GPU; ask the user)
- `--why TEXT`: reason, for the log

### agent-keys

- `agent.scene(name=None)`: a scene (default: the window's)

### agent-nodes

- `agent.arrange_nodes(tree, split_inputs=True, hide_unused=True, local_sources=True, route=True)`: tree = node tree, node-group / material name, material or GN modifier. Frames go left to right in data-flow order (ties keep the current order: drag a frame and re-run to reorder), columns by data flow, crossings minimised, nodes slid toward what they connect to. split_inputs: a Group Input per frame (unused sockets hidden). local_sources: cheap input nodes (Self Object -> Object Info, Scene Time, Position, Named Attribute ...) used in another frame get a copy there; originals left unused are removed. route: wires that skip columns run through reroutes in their own lanes (one trunk per output; through other frames on a bus below everything); unlabeled reroutes are redone (label one to keep it). Multi-input sockets (Join) are re-plugged in their join order. Runs on a hidden copy first: a failure leaves the graph unchanged. Returns before / after crossings, wires behind nodes, overlaps; measured False = sizes estimated: show the tree once (`shot --mode editor --target G`) and run again
- `agent.node_report(tree)`: read-only: wire crossings, wires passing behind nodes, overlaps, links running right-to-left, nodes outside frames, math/compare/switch nodes without a label, unlabeled frames, links longer than 2000 units; readable = nothing to fix

### agent-retime

- `agent.retime(knots, ids=None, dry_run=False)`: knots [(old, new), ...] increasing; keys + handles of every action (layered too) or only of `ids`; outside the knots: shifted
- `agent.speed_strip(name, directory, pattern, source, speed=None, start=1, channel=1, hold=0, scene=None)`: image strip from a numbered sequence; speed [(source_frame, x), ...] (linear between); hold = repeat the last frame; returns source_frames

### setup

- `update-addon --wait 120`: seconds to wait until Blender runs the new version (tier C, tell the user first)

### project

- `project start --name P --desc D [--title T]`: new project from templates/
- `project show --name P`: PROJECT.md, scripts, sessions, recent activity
- `project list`: all projects with status
- `project note --name P --text T --kind note|decision|milestone|todo|issue`: append to the Log
- `project status --name P --set active|paused|done|archived`: change status
- `project rerun --name P [--from ID] [--to ID] [--dry-run]`: replay scripts/ into Blender, stop at the first error
- `project retire --name P --ids ID,ID [--restore]`: move scripts to scripts/retired/ (or back)

### session

- `session start [--json]`: briefing; --json: machine-readable
- `session end --summary S [--next N] [--notes X] [--author A]`: writes sessions/<ts>.md, logs a milestone

### capabilities

- `--search WORDS`: matching entries in full
- `--card`: only the problem -> command card
- `--sheet`: the cheat sheet: every capability as one 'need -> command' line, by job (also in AGENTS.md)
- `--markdown / --write`: print / regenerate docs/capabilities.md (--write also refreshes the cheat sheet in AGENTS.md)

## Workarounds the client recognises

When exec code or an error matches, the response carries `hints` (once per session each) and `session end` lists what was caught.

| capability | on | hint |
|---|---|---|
| `shot-render` | code | a blocking render inside exec can hit the 120 s limit and returns no image to you. For previews use `shot --mode render --frames ... --scale 25`; for final renders start them with 'INVOKE_DEFAULT' and watch `status`. |
| `shot-render` | code | `shot --mode opengl [--camera C]` does a viewport render and brings the PNG back to you (with --camera it renders from that camera). |
| `shot-render` | code | `shot --mode window` / `--mode editor --editor ...` capture the screen and return the PNG. |
| `shot-focus` | code | if this camera is only for looking closer, `shot --focus "Obj"` or `--focus "Armature:Bone+"` frames a temporary camera, clips what's in front, renders, and deletes it again. |
| `shot-editor` | error | add-on 0.7.6+ opens the editor itself for the capture; run `update-addon` if Blender still runs an older add-on. |
| `shot-editor` | error | the screen is locked or minimised. `strips` (sequencer as data), `audio`, `motion` and `shot --mode render` still work. |
| `shot-nodes` | code | to look at part of a node graph close up, `shot --mode editor --editor geonodes --target G --zoom "Frame label"` (or --tiles for every frame) zooms, captures and restores the user's view and selection. |
| `motion` | code | stepping frames to print positions? `motion --targets ... --frames a-b` does that read-only and adds speed per frame, pops, jitter and the settle frame (`--positions` for the raw numbers, `--relative-to OBJ`). |
| `motion` | code | to read keyframes, `motion --keys OBJ --match REGEX` (read-only) or `agent.keys(obj, match)` in exec. |
| `status` | error | a timed-out command usually keeps running in Blender and succeeds. Don't resend it; check with `status` when it's done. |
| `status` | error | wait for the render: `status` shows busy_rendering, `ls` shows the frames. |
| `strips` | code | `strips` returns the whole sequencer as data (strips, sources, volumes, keys) without writing a probe. |
| `exec` | error | files on the PC: `ls` to list, `get` to download, `put` to upload, `save --beside` for .blend files. |
| `undo` | code | reading values back from an auto snapshot? `undo --steps N` returns to exactly before your change (`undo --list` shows the history and the snapshot paths). |
| `undo` | code | don't undo from inside exec (it frees the data your code holds). Use `undo --steps N` / `undo --redo`. |
| `undo` | error | older states are in the auto snapshots (`undo --list`); read data out of one with bpy.data.libraries.load(path, link=True). |
| `save` | code | `save --name X --beside` saves next to the user's file (tier C, path checked by the gateway); an auto snapshot is already taken before your first change to an unsaved file. |
| `open` | code | `open NAME.blend [--save]` switches files (tier C, path checked by the gateway) and waits until the new file is loaded. |
| `render` | code | `render --frames A-B --out DIR\prefix_ [--mp4] [--hide X] --wait` does the render and puts frame range, output, format, camera and hidden objects back afterwards. |
| `render` | code | changing range/output just to render? `render --frames A-B --out ...` restores them for you. |
| `cancel-render` | error | a render is running. Wait for it (`status`), or, if the user wants Blender free, `cancel-render` stops it (frames already written stay). |
| `cancel-render` | error | Blender runs an add-on older than 0.12: `update-addon` (tell the user first; not while another agent is working). |
| `restart-blender` | error | Blender was not found on this PC: the person installs it or runs Set up in the Studiohand window. |
| `job` | error | the person has to approve this script once, in the Studiohand window: tell them its name and what it does. Don't try another way to run it. |
| `job` | error | jobs use Blender's own Python: Blender was not found on this PC. |
| `app` | error | that program isn't listed: ask the person to add it in the Studiohand window (Programs, Add program). |
| `app` | error | only the person can allow your scripts for a program: tell them what you want to run and that the switch is in the Studiohand window (Programs, Allow scripts). |
| `feature` | error | work it out with `app run`, then keep it with `feature save`. |
| `blenders` | error | that file is open in the other Blender: save a copy for yourself (save --dest @/blend/NAME_worker.blend) and open that. |
| `blenders` | error | the background Blender is off: the person switches it on in the Studiohand window (Settings); its name is `worker`. |
| `blenders` | error | the worker has no screen: use `shot --mode render` (camera renders) and data commands there. |
| `folder` | error | the workspace folder is missing: the person picks one in the window. |
| `files` | code | a range of frames: `get 'DIR\name_####.png' --frames A-B[:step]` in one call. |
| `pcs` | error | the command reached the wrong PC: pass `--pc NAME` (see `pcs`). |
| `comfy` | error | ComfyUI is closed: `app open comfy` if the user listed it under apps, else ask them to open it. |
| `comfy` | error | `comfy canvas load @file.json`, then `comfy run canvas --wait`. |
| `agent-keys` | code | the Blender 5 layered-action walk is built in: `agent.fcurves(obj)`, `agent.keys(obj, match)`, `agent.clear_keys(obj, match, start, end)`. |
| `agent-keys` | code | Blender 5 actions have no .fcurves; use `agent.fcurves(obj)`. |
| `agent-keys` | error | Blender 5 layered actions: use `agent.fcurves(obj)` (and agent.keys / agent.clear_keys) in exec. |
| `agent-nodes` | code | node layout is built in: `agent.arrange_nodes(tree)` (frames left to right, columns, no overlaps, a Group Input per frame), then `agent.node_report(tree)` for what is still hard to read. |
| `agent-strips` | code | Python-created colour strips are 1x1 px in 5.2; `agent.color_strip(name, rgb, channel, start, end)` makes a full-frame one. |
| `agent-strips` | code | moving strips: `agent.shift_strips(frames, names)` (their keys follow once; don't shift keys yourself too). |
| `agent-retime` | code | moving key times by a mapping: `agent.retime([(old, new), ...])` warps every action (layered included) with handles. |
| `agent-retime` | code | variable-speed image strip: `agent.speed_strip(name, dir, 'x_%04d.png', (first, last), speed=[(f, x), ...], start=S, hold=N)`. |
| `setup` | error | Blender or the gateway runs an older version: `doctor` compares them; `update-addon` updates the add-on. |
