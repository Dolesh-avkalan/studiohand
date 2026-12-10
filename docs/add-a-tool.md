# Add a tool

Take the smallest step that does the job.

## 1. Any program with a command line: no code

Press **Add program** in the window and pick its `.exe`, `.bat` or `.cmd`. The agent can use it right away:

```
studiohand-cli app run ffmpeg --args "-i @/renders/a.mov @/final/a.mp4" --wait
```

Some programs need a script to do anything useful: Nuke, Houdini, Maya, PowerShell, Python. For those, the person presses
**Allow scripts** once. Then the agent can send along a script it wrote:

```
studiohand-cli app run hython --script @build.py --args "{file:build.py} @/blend/out.hip" --wait
```

That is a big yes: the script can do whatever the person can do on the PC ([safety](safety.md)).

To have Set up find a program on every PC, add a line to `PROGRAMS` in [`gateway/probe.py`](../gateway/probe.py), and to
`NO_WINDOW` if it has no window.

## Ask your agent for a feature

Tell it in your own words: *"Add a feature to ffmpeg that puts my logo in the corner."* It works out the command, tries it, and saves
it. From then on every agent on this PC can use it in one line, and the window shows how many features a program has.

```
studiohand-cli feature list
studiohand-cli feature run ffmpeg gif --set input=@/renders/a.mp4 --set output=@/final/a.gif
```

For the agent: a feature is a small JSON file, saved with `feature save ffmpeg --from @logo.json`:

```json
{"program": "ffmpeg", "features": {"logo": {
  "about": "put a picture into the corner of a video",
  "args": ["-y", "-i", "{video}", "-i", "{logo}", "-filter_complex", "overlay=W-w-{gap}:{gap}", ["-t", "{seconds}"], "{output}"],
  "inputs": {
    "video": {"about": "the video"}, "logo": {"about": "a PNG"}, "output": {"about": "the new video"},
    "gap": {"about": "distance to the edge in pixels", "default": "40"},
    "seconds": {"about": "only the first seconds", "optional": true}
  }}}}
```

- `{name}` is replaced by an input. A list inside `args` is left out when its optional input is missing.
- `choices` limits an input to some values. `timeout` is in seconds.
- `files` (name to text, used as `{file:name}`) and `stdin` carry a script. They need **Allow scripts**.
- Try it with `--dry-run`, then once for real, before you save it.

A feature runs through the same checks as `app run`, so it can't do more. To share one, send the JSON file. Good ones
are welcome in [`features/`](../features).

## 2. A repeatable task: a job

A job is a Python script that runs outside Blender, after the person approved its exact text.

1. Put `resize.py` into the jobs folder (`%APPDATA%\Studiohand\jobs`; shipped ones live in [`jobs/`](../jobs)).
2. Add it to `manifest.json` there:
   ```json
   "resize": {"sha256": "<of the file, with \n line ends>", "desc": "resize the frames in a folder", "timeout": 600}
   ```
3. `studiohand-cli job resize --args "--in @/renders/a --width 1920" --detach --wait`

`desc` is what the person reads when asked, so say what it does and where it writes.

## 3. A ComfyUI workflow: a JSON file

Export it from ComfyUI in API format and put it into [`workflows/`](../workflows) with a description and the settings it offers:
[comfy.md](comfy.md#your-own-workflows).

## 4. A new command in Blender

1. Write `_cmd_name(args)` in [`addon/studiohand_addon.py`](../addon/studiohand_addon.py) and add it to the command table. Return data, not prose.
2. Give it a level in `TIERS` in [`gateway/gateway.py`](../gateway/gateway.py): **A** only looks, **B** changes the scene, **C** touches files or
   programs. Anything that takes a path must go through `resolve_file`.
3. Add the subcommand to [`client/client.py`](../client/client.py).
4. Describe it in [`client/capabilities.py`](../client/capabilities.py), then run `python client/client.py capabilities --write`.
5. Add a test. `python scripts/run_tests.py` also fails when a step above is missing.

## 5. A new program with its own interface

Look at [`gateway/comfy_adapter.py`](../gateway/comfy_adapter.py): one `run()` behind a few commands, each with a level. Use the program's
official interface on `127.0.0.1`, check every path, and give what it can't do a clear error message.
