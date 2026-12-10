# Add a tool

Take the smallest step that does the job.

## 1. A program with a command line: no code

Add it in the window. The agent can use it right away:

```
studiohand-cli app run ffmpeg --args "-i @/renders/a.mov @/final/a.mp4" --wait
```

To have Set up find it on every PC, add a line to `PROGRAMS` in [`gateway/probe.py`](../gateway/probe.py), and to `NO_WINDOW` if it has no window.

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
