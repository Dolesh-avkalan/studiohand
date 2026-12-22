# Setup

## The normal way

Open `Studiohand-Setup.exe`, press **Set up**, copy the text to your agent. The app goes to
`%LOCALAPPDATA%\Programs\Studiohand`, its settings to `%APPDATA%\Studiohand`.

Set up does four things: makes the project folder (`Documents\Studiohand`), looks for production programs,
puts an add-on into Blender 4.2 or newer, and looks for ComfyUI. If Blender is open, close it and open it again
when it suits you: it then connects by itself.

**Windows warns about the file.** The program is not signed. Compare the checksum
(`Get-FileHash Studiohand-Setup.exe`) with the `.sha256` file from the releases page, or build it yourself.

**Update:** open the new setup file (it closes Studiohand for you), then close and open Blender once. The add-on is updated by itself.
**Remove:** delete the two folders above, the Start menu entry, and in `%APPDATA%\Blender Foundation\Blender\<version>\scripts`
the files `addons\studiohand_addon.py` and `startup\studiohand_start.py`.

## Let the agent check it

```
studiohand-cli doctor
```

names what is missing and how to fix it. The command's full path is in the text you copied.

## FreeCAD (live)

Add `FreeCAD.exe` in **Programs** (usually inside the installation's `bin` folder), press **Install bridge**, and
run the displayed command in FreeCAD's Python console. No headless process is needed. See [the FreeCAD guide](freecad.md)
for scripts, viewport shots and saving/exporting CAD models.

## Other programs

**Add program** takes any `.exe`, `.bat` or `.cmd`. If it has a command line, the agent can run it. **Allow scripts** also lets the agent
run scripts it wrote there, which means it can do whatever you can do on this PC: [safety](safety.md#what-is-not).

You can ask your agent for new features of any of them: [how](add-a-tool.md#ask-your-agent-for-a-feature).

## Blender in the background

Settings > **Background Blender** starts a second Blender without a window. The agent uses it with `--blender worker`,
so long renders and experiments don't touch your open scene.

## Codex, Claude or Cursor on this PC

Press **Connect an agent** > **On this PC** > **Add to Codex** (or Claude, Cursor), then restart that app. Studiohand becomes
a connected tool (MCP) there. This also works when the app keeps its agent's commands in a sandbox, as Codex does.

- The button writes one entry into the app's own settings file and keeps the old file next to it. **Remove** takes it out.
- In Codex the entry also says: don't ask for every Studiohand command. Change `default_tools_approval_mode` there if you want it to.
- Through this way the agent reaches Studiohand only. It can't read or write other files on the PC, or start other programs, beyond
  what Studiohand itself allows.
- Another app that takes MCP tools: command `studiohand-mcp.exe` in the install folder, argument `mcp`.

## An agent on another computer

An agent on this PC needs nothing more. For one elsewhere, a small broker passes encrypted messages. Apps that only take a link
can use an [MCP link](remote-access.md#or-use-an-mcp-link). It runs in
your own Cloudflare account (the free plan was enough for one PC; check the current limits).

**[Remote access, step by step](remote-access.md)**: the Cloudflare account, each step with pictures, what it costs, and how to remove it.

The code works once and ends after 10 minutes. Each agent gets its own key; **Agents elsewhere** lists them, and **Remove** cuts one off.
An agent works on the PC it was paired with. One whose computer is wiped after each session has to pair again.
The address also serves the instructions and the command line for agents: anyone who knows it can download those, they hold no keys.
**Make new keys** updates the broker by itself. **Turn off remote access** disconnects this PC; the broker stays on your
account until you delete `studiohand-broker` in Cloudflare.
From the source: run `python scripts/build_exe.py --kit` once first. Without the window, `cloudflare\setup-broker.ps1` does the same.

## Several PCs

Run Studiohand on each, with a different PC name, the same `relay_auth` and `e2e_key`, and the same broker. Set
`"primary": false` in the settings file on all but one. Commands go to the primary PC, or to `--pc NAME`.

- An agent that uses these shared keys reaches every PC. One paired with a code reaches only the PC that gave the code, unless you copy its
  entry under `agents` in the settings file to the other PCs.
- `xfer PATH --from A --to B --dest @/ai/` copies a file from one PC to another.
- **A shared drive:** in the window, open the same network folder on each PC, as **Read and edit**. Studiohand doesn't lock files: give each
  agent its own files to write.
- **Messages between agents:** a project's log lives on one PC. Agents on the others add `--pc NAME` to `project note` and `project show`.

`Studiohand.exe --headless` runs without a window; if asking in the window is on, those commands are refused there.

## Build the .exe

```
pip install -r requirements.txt -r requirements-build.txt
python scripts/build_exe.py
```

The setup file, a portable zip and their checksums land in `dist`.

## Problems

| | |
|---|---|
| Codex or another agent on this PC "can't reach" Studiohand | its sandbox blocks the network or Studiohand's files. Use **Connect an agent** > **Add to Codex** instead of the text |
| "Reopen Blender" stays | press **Set up** again, then close and open Blender. Still there: Edit > Preferences > Add-ons, tick Studiohand |
| "port 9870 is in use" | another program has it: change `local_port` in the settings file |
| ComfyUI "Not open", but it is | it uses another port: change the address in Settings |
| "nobody answered the approval request" | requests wait 110 seconds; ask the agent to try again |
| Git Bash changes paths like `@/renders` | `export MSYS_NO_PATHCONV=1`, or use PowerShell |
| Sound export fails in the background Blender | Blender 5.2 without a window exports sound once per start: use the open Blender, or restart the background one |
