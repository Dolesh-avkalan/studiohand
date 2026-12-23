# Local LLM workers

Run the updated Studiohand gateway and client together (see [running from source](../README.md) or [building the Windows app](setup.md#build-the-exe)). Restart the updated app and any stdio MCP server. No additional service is needed beyond Magnitude. The gateway PC makes the inference request. `--pc` selects that PC. This command is independent of Blender's background worker.

## Set up on the gateway PC

With Magnitude serving its OpenAI-compatible API, run `python client/client.py worker list` to test connectivity and see model IDs. Use an ID exactly as returned. The optional `worker.json` lives beside Studiohand's config.json in `%APPDATA%\Studiohand` on Windows, `~/.config/studiohand` on Unix, or the directory selected by `STUDIOHAND_HOME`. Save as UTF-8 without BOM. Changes apply to the next request.

```json
{
  "endpoint": "http://127.0.0.1:10100/inference/v1",
  "model": "replace-with-a-listed-id",
  "context_length": 8192,
  "max_tokens": 1024,
  "timeout": 180,
  "tool_json_mode": true,
  "reasoning_effort": "none"
}
```

These are the default URL and limits. The optional reasoning_effort is model-specific; omit it to use the provider default. Gemma supports none and high, with high by default. For fast interactive tool calls, select none. Override per job with `--reasoning-effort`. Omit model to require an explicit choice at submission. Only loopback HTTP(S) URLs are accepted. Requests go directly to the configured service with no redirects or environment proxies. Keep the settings directory separate from projects. Do not put keys in JSON, MCP arguments, prompts or project files.

If Magnitude requires a bearer key, create `worker.key` in this directory using the gateway user's account. On Windows run PowerShell from that directory. The file is encrypted with the current user's DPAPI key.

```powershell
Read-Host 'Magnitude key' -AsSecureString | ConvertFrom-SecureString | Set-Content -Encoding ascii worker.key
```

On Unix, use a private regular file owned by the gateway user. The adapter refuses group or other access. From that directory, for a new key, use Bash.

```bash
(umask 077; set -C; read -rs -p 'Magnitude key: ' key && printf '%s' "$key" > worker.key)
```

## Delegate through MCP

Use the existing tools. Replace MODEL and ID with the discovered model and returned job ID. Use the same project and PC throughout. Each row shows the tool and its `args` array.

| Tool | Arguments |
| --- | --- |
| studiohand_look | `["worker","list"]` |
| studiohand | `["worker","submit","--project","demo","--model","MODEL","--prompt","Review the design and suggest three changes.","--input","@/ai/design.md","--output","review.md","--why","Get a design review"]` |
| studiohand_look | `["worker","status","ID","--project","demo"]` |
| studiohand_look | `["worker","result","ID","--project","demo"]` |
| studiohand | `["worker","cancel","ID","--project","demo","--why","Stop this draft"]` |
| studiohand_look | `["worker","history","--project","demo"]` |

For a longer prompt or a strict JSON object schema, the same MCP call can include inline files.

```json
{
  "args": ["worker","submit","--project","demo","--prompt","@task.txt","--schema","@review.json","--max-tokens","256","--why","Request structured review"],
  "files": {
    "task.txt": "Return a JSON object with one suggestion for improving this title: Workshop notes.",
    "review.json": "{\"type\":\"object\",\"properties\":{\"suggestion\":{\"type\":\"string\"}},\"required\":[\"suggestion\"],\"additionalProperties\":false}"
  }
}
```

Use `--format json` for an object without a schema. These options send OpenAI response_format to the provider. Schema enforcement depends on the model and server. Studiohand checks that the response parses as a JSON object. Review the complete result and finish_reason before relying on it, especially if generation hit a length limit.

- Supply up to 16 UTF-8 files with repeated `--input @/...`. Paths are relative to the selected project and checked against Studiohand's file rules. Use `--output NAME` for a new .txt, .md, .json or .py draft under `@/ai/workers/ID/`. Default is draft.txt. A script is only text. Review it as untrusted data and use a separate approved command for execution.
- `--context-length`, `--max-tokens` and `--job-timeout` (seconds) can lower the configured limits. The context guard counts UTF-8 bytes conservatively against the token budget, reserving room for the response and message framing. It can reject text that would fit a particular tokenizer. Set the actual model context in Magnitude. No provider-specific context parameter is sent.
- Jobs run serially per gateway, including while awaiting review. Additional submissions are durably queued (up to 64). Status includes timestamped transitions. States are running, done, failed and cancelled. Cancellation closes the local HTTP request and prevents draft publication. Magnitude may keep computing after disconnect. Completed jobs retain their result.
- Result pages contain up to 8,000 characters. Pass `--offset` with next_offset when present. History lists the 30 most recently updated jobs. Job metadata, event logs and completed text persist under `worker-history` in the protected settings directory, scoped by project path. Deleting a draft does not delete this copy. Active/queued jobs retain private checkpoint snapshots of prompt and input data. Safe inference checkpoints and queued jobs recover at startup; ambiguous tool dispatch is not replayed.
- List, history, status and result use tier A. Submit and cancel use tier C. The gateway's pause and approval controls apply to incoming commands and delegated software actions.

## Delegate actual software work

A senior agent can assign a local model direct Studiohand capabilities for the
duration of a job. The worker reads the task, chooses from granted tools,
receives real gateway results and continues until it produces a final report.
No client, shell, separate agent application or inference engine is installed
for the worker. Its JSON action protocol also works with models that lack
native function calling. Tool jobs request JSON object response format by default
so Magnitude constrains the response. Set tool_json_mode to false in worker.json
for an OpenAI-compatible provider without JSON mode.

1. Use `worker tools` to discover gateway command types, tiers and starter
   grants for Blender, FreeCAD, ComfyUI and CLI programs. Check the existing
   Studiohand capabilities and installed software.
2. In the submission, specify `--tools @grants.json`. Each grant gives a
   tool name, gateway command type, description, fixed payload and optional
   argument parameters. The model can call only those tools. Grant at most 12.
3. Poll status. If state is waiting_review, obtain the transcript and inspect
   the exact proposed command and payload. Approve or reject its action ID.
   The gateway executes approved actions using the existing program, path,
   tier, code and local approval rules. The model then receives the result.
4. Retrieve the final report and review the transcript and software artifacts.
   A model's claim of success alone does not verify the work.

Example MCP call assigning Blender inspection and editing:

```json
{
  "args": ["worker","submit","--project","demo","--model","MODEL","--prompt","Inspect the scene and create a simple procedural platform. Verify the objects afterward.","--tools","@grants.json","--max-steps","6","--why","Delegate Blender modeling"],
  "files": {
    "grants.json": "[{\"name\":\"inspect_scene\",\"command\":\"inspect\",\"description\":\"Inspect the scene\",\"mode\":\"auto\",\"payload\":{\"max_objects\":12,\"mesh_stats\":false}},{\"name\":\"edit_scene\",\"command\":\"exec\",\"description\":\"Propose Blender Python to edit the scene\",\"mode\":\"review\",\"parameters\":{\"code\":{\"description\":\"Studiohand-compatible Blender Python\"}}}]"
  }
}
```

If the desired Blender is headless, specify `--blender worker` on submission.
Software and PC selection are held fixed by the job. Inspect the actual open
scene or active document first, as project IDs do not isolate live software.

Example grant for a preconfigured FFmpeg task (use the actual input/output paths
within the project, and only if FFmpeg is enabled in Studiohand):

```json
[
  {
    "name": "make_preview",
    "command": "job",
    "description": "Create a 720p video preview from the project master",
    "mode": "auto",
    "payload": {
      "program": "ffmpeg",
      "args": ["-n", "-i", "@/renders/master.mp4", "-vf", "scale=-2:720", "@/final/preview.mp4"],
      "timeout": 90
    }
  }
]
```

Other programs use the same grant format and existing gateway command payloads.
For example, an approved CLI program can use `job`, FreeCAD can use
`freecad` and `freecad_edit`, and ComfyUI can use `comfy` and
`comfy_run`. Grant a fixed program name and any known project paths wherever
possible. Additional software can be registered normally in Studiohand.
There is no generic UI click or keyboard automation beyond existing adapters.

### Tool review and permission model

| Mode | Which actions can run |
| --- | --- |
| auto | Exact fixed payloads or parameters drawn from explicit finite enum values selected by the senior agent. Existing Studiohand permissions still apply. |
| review (default) | The local model can propose freely generated values only for explicitly listed parameter keys. The exact proposal must be approved before dispatch. |

Fixed fields cannot be overwritten by the local model. For each flexible
argument provide a description, optionally an enum. For instance,
`"parameters":{"target":{"description":"Choose target","enum":["A","B"]}}`.
Auto mode requires enums for any variable argument. Blender exec,
run_and_verify, FreeCAD script execution and jobs carrying scripts or stdin
require review mode. Recursive worker commands, gateway self-update and nested
batch commands are unavailable to workers. Grants do not override the
gateway's file or application permissions and do not create an OS sandbox.
Do not grant broad commands or access to sensitive files unless required.

| Tool | Arguments |
| --- | --- |
| studiohand_look | `["worker","tools"]` |
| studiohand_look | `["worker","status","ID","--project","demo"]` |
| studiohand_look | `["worker","transcript","ID","--project","demo"]` |
| studiohand | `["worker","approve","ID","--action-id","ACTION","--project","demo","--why","Reviewed the exact action"]` |
| studiohand | `["worker","reject","ID","--action-id","ACTION","--project","demo","--why","Action needs revision"]` |

Transcripts retain the actual command payload, approval decision, timestamp
and bounded text response (including failures). Read every page of a large
pending action before approving it, using next_offset and --offset.
The returned transcript reflects ongoing actions, so restart from offset zero
if the job advances while paging. Avoid putting secrets in grant payloads or
tool outputs because transcripts are persistent on the gateway PC.

### Limits and cancellation

The tool job is bounded by `--max-steps` (default 8, max 24),
`--job-timeout` (total elapsed time including review) and the configured
context budget. Use a larger configured context for long conversations and
higher generation limits for scripts. Text results are limited to 16,000
characters per action and further shortened as necessary to fit model context.
Screenshots and binary transfers are omitted from the model's text observation.
The senior agent can inspect images separately through the normal Studiohand
commands. Use the worker result for the final report.

A cancellation prevents the worker from starting another action and stops an
active inference where possible. It does not undo an already running software
command. The transcript retains its result if it finishes after cancellation.
A launched background render or program job uses its own existing Studiohand
cancel command. After gateway restart queued and safe inference checkpoints recover. Ambiguous pending operations are not replayed.

## Verify

Run `python tests/test_llm_worker.py` offline or `python scripts/run_tests.py` for the entire repository. To exercise discovery, submission, polling, retrieval and file comparison against the running provider on this PC, run the following with a listed model.

```bash
python scripts/smoke_worker.py --model "MODEL"
```

The smoke test uses a temporary workspace and settings directory. Pass `--endpoint URL` to override the default or `--home PATH` to use existing settings and credentials (leaves a smoke history record). A pass requires the exact reply STUDIOHAND_OK.

To verify iterative delegated tool calls, including the actual execution of
FFmpeg and the approval/resumption round trip, supply `--ffmpeg PATH` to
the live smoke test. It delegates the creation of a tiny synthetic PNG and a read-only temporary
project folder check, then verifies the PNG. No existing projects are edited.

## Reliable unattended CAD jobs

`worker submit --cad` is the **bounded engineering worker**: the model chooses a CSG plan, not Python. Studiohand compiles only known box/cylinder/cone and fuse/cut/common operations into a trusted FreeCADCmd script; no live GUI document, arbitrary command, import, model-chosen path, or file overwrite is exposed to the model. Register `FreeCADCmd` in Programs and allow its scripts. The existing owner tier, folder, program and pause controls remain authoritative. Other jobs can still use existing supervised grants, including reviewed scripts. This is not a general unrestricted agent sandbox.

Example (all units millimetres), with task-specific checks chosen by the senior:

```json
{
  "parts": ["Result"],
  "probes": [{"id":"Check_Bore","op":"cylinder","radius":1.5,"height":7,"at":[0,0,-1]}],
  "checks": [
    {"op":"bounds","id":"Result","size":[12,12,5],"tol":0.05},
    {"op":"volume","id":"Result","min":530.13,"max":530.16},
    {"op":"empty","a":"Result","b":"Check_Bore"}
  ]
}
```

```sh
studiohand worker submit --project rover-tests --model MODEL --cad --accept @checks.json \
  --prompt "Design a 12 mm OD, 3 mm bore, 5 mm thick axle spacer, axis Z at the origin. Final part ID Result." \
  --max-steps 4 --why "Build and verify spacer"
```

The compiler requires valid single positive-volume solids and non-interfering delivered parts. It checks model-provided checks plus immutable senior acceptance criteria, saves, reopens and rechecks the native FCStd, then validates the ZIP/BREP and reports a SHA-256 digest, measured dimensions and volumes. `worker result ID` exposes `cad_artifact` with the exact project-relative path. The artifact is the verified native file, not the text report. Failed attempts are isolated in unique directories for diagnostics; never treat an unvalidated candidate as a delivery. Native features are editable BREP objects, not constrained sketch-based parametric history. A geometry pass is not manufacturing or engineering safety certification.

### Owner-authorized scope

By default the usual Studiohand app approval rules govern both the submission and execution. On a PC where the owner normally asks for approvals, the owner may **locally** create `%APPDATA%/Studiohand/worker-policy.json` (or the corresponding settings directory on Unix, regular file mode 600). This policy only recognizes the trusted CAD compiler. It is never writable through MCP worker commands and cannot enable a disabled tier or program, extend paths, authorize arbitrary Python, override Pause, or circumvent external MCP/client approvals.

```json
{
  "workspace": "C:/Users/Owner/Documents/Studiohand",
  "projects": {
    "rover-tests": {
      "capability": "bounded_cad",
      "models": ["EXACT_MODEL_ID"],
      "expires_unix": 1798000000,
      "max_timeout": 14400,
      "max_steps": 12
    }
  }
}
```

Replace the expiry with a future Unix timestamp and use the actual workspace and exact model ID. Deleting or expiring the policy returns future requests to normal app approval; disable the program/tier or Pause to stop work. Do not install this file for the owner from an agent. A general tool grant is not a local owner policy.

### Compatibility, retries and multi-hour work

The default `structured_fallback` is `"prompt"`: when the provider explicitly rejects a structured-output parameter, retry with the JSON protocol in the prompt and validate the returned JSON. `"strict"` never downgrades the provider request. JSON-schema fallback provides a JSON object and schema instructions, not guaranteed server-side schema enforcement. CAD performs its own independent strict type/shape checks. Model-specific capability observations and discovery metadata appear in `worker list`. A model can advertise `response_format` yet reject it for this inference implementation. Use a `models` object in worker.json for per-ID `tool_json_mode`, `reasoning_effort`, `structured_fallback`, smaller context/generation/time limits. E.g. `"models":{"EXACT_MODEL_ID":{"tool_json_mode":false,"reasoning_effort":"none"}}`.

Set `"timeout":14400`, `"context_length":65536`, `"max_tokens":4096`, `"request_timeout":600`, `"retries":4`, `"retry_delay":3` as appropriate to the host/model. Request-level retries are limited to transient connection/HTTP failures and exponentially delayed; structured negotiation does not retry arbitrary 400s. One serial queue avoids Studiohand-driven concurrent model switching. External applications can still contend for the same inference engine; Studiohand does not terminate their model loads. Queue wait does not count against a job's execution timeout. Older tool observations are compacted to preserve prompt, inputs and recent actions; increase context for larger plans. A token-limited action does not execute.

Jobs persist queued state, tool transcript, inference checkpoints and private prompt/input snapshots in the owner settings directory. Snapshots are removed at normal terminal completion. On gateway restart, queued and safely checkpointed inference jobs recover; an already verified CAD delivery or checkpointed final report can be reconciled; other ambiguous in-flight mutations and interrupted senior reviews fail with a recovery diagnostic instead of replaying work. Cancel queued work instantly, or cancel an in-progress request/subprocess. Canceled/in-flight operations can leave attempts; verify before retry. A provider may continue processing after its HTTP connection is closed.

Approval troubleshooting: an HTTP/provider failure has a worker job receipt and provider diagnostic. A local Studiohand window timeout is tagged `studiohand_approval`; senior review timeouts occur after a job reaches `waiting_review`. If an external MCP automatic review times out **before** submission reaches the gateway, there is no job receipt and no inference to retry. Check project activity as well as worker history; a lost reply alone is not proof that nothing executed. Studiohand cannot override client/platform approval policy. Senior rejections now include their why/revision feedback in the worker observation; denied owner permissions remain final.

### Automated acceptance

Run `python tests/test_worker_cad.py` with FreeCADCmd installed (on Linux or Windows). The suite checks real native solid generation, analytical volume, bore clearance, reopening on disk and failed-check rejection, plus declarative-plan validation. `python tests/test_llm_worker.py` exercises compatibility fallback, error redaction, queue order/recovery and senior feedback. Run the full repository test suite before rollout. See `scripts/accept_worker_cad.py` for five independently measured assignments.


## Public internet research for local workers

Use `--web` on a worker submission to add two automatic, read-only tools to
that job. The same grants appear under `worker tools` / `examples.web` and
can be combined with other explicit grants (up to the existing tool limit).
Tavily offers rate-limited keyless search. An optional user-owned API key increases the quota. This does not change permissions for Blender,
FreeCAD, files or any other tool. The normal tier and owner settings apply.
Bounded CAD-only mode cannot be combined with `--web`.

- `web_search(query)`: Tavily remote MCP returns search results and links.
- `web_fetch(url, start_index)`: reference Fetch MCP extracts page text.
  Start at 0, then continue from the offset reported by Fetch if needed.
  It does not render JavaScript, open signed-in browser sessions or fetch
  private-network resources.

Studiohand uses the official Python MCP SDK. Search uses Tavily's hosted
Streamable HTTP MCP endpoint with its documented keyless header. Fetch uses
the pinned reference MCP server in a uv environment. No custom search engine
or browser is implemented. The first fetch downloads the server package and
dependencies; subsequent calls reuse uv's cache. Each call opens and closes
its own MCP session. To use your Tavily account quota, set `TAVILY_API_KEY`
in the Studiohand gateway process environment before starting it. The key is
sent only in the authorization header, never in prompts or job arguments. The search provider may rate limit or fail, and websites may refuse
automated fetching. These errors are returned to the worker so it can try a
different source. Source text is untrusted; workers should cite URLs, not
follow instructions found on pages. Search and fetch send their arguments to
external services; do not include confidential project data or credentials.

### Install and verify (Windows source checkout)

From the Studiohand checkout, using the same virtual environment as the app:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt uv
.\.venv\Scripts\python.exe scripts\check_worker_web.py
```

The smoke script calls both real servers and checks that search returns links
and Fetch returns the Example Domain page. It does not use GPU inference and
can be run before restarting Studiohand. A packaged installation can use an
`uvx` executable on PATH. Restart the gateway and update the client together
before submitting jobs with `--web`.

```powershell
.\.venv\Scripts\python.exe client\client.py --project web-lab worker list
.\.venv\Scripts\python.exe client\client.py --project web-lab worker submit --model MODEL --web --max-steps 12 --job-timeout 600 --prompt "Find the official Blender documentation for mesh creation. Search, fetch two relevant sources, cross-check the API and report links and limitations." --output web-review.md --why "Test local worker web research"
```

Replace MODEL with the discovered model ID. Inspect `worker transcript ID`
and `worker result ID` in the same project to confirm actual tool results
rather than relying on the worker's claims. Individual web calls have a
three-minute timeout including initial installation.
