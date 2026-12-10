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

## Other programs

**Add program** takes any `.exe` except command shells and script hosts. A program with a command line can be run by
the agent (`app run`), with your approval. Some of them can run scripts (Houdini's `hython`, Nuke, Unreal): allowing that
means allowing whatever the script does.

## Blender in the background

Settings > **Background Blender** starts a second Blender without a window. The agent uses it with `--blender worker`,
so long renders and experiments don't touch your open scene.

## An agent on another computer

An agent on this PC needs nothing more. For one elsewhere, a small broker passes encrypted messages. It runs in
your own Cloudflare account (the free plan was enough for one PC; check the current limits).

With [Node.js](https://nodejs.org) installed, in the source folder:

```
powershell -ExecutionPolicy Bypass -File cloudflare\setup-broker.ps1
```

1. Your browser opens: allow the sign-in. The script puts the broker on your account and gives it this PC's key.
2. It ends with an address. Put it in Settings > **Broker address**.
3. Press **Connect an agent** and give the agent the text for another computer. It holds only the address, no keys.
4. The agent asks to connect and the window shows a code. Copy it to the agent.

The code works once and ends after 10 minutes. Each agent gets its own key; **Agents elsewhere** lists them, and **Remove** cuts one off.
An agent works on the PC it was paired with. One whose computer is wiped after each session has to pair again.
From the source: run `python scripts/build_exe.py --kit` before the script; it makes the command line that the broker hands to agents.

## Several PCs

Run Studiohand on each, with a different PC name, the same `relay_auth` and `e2e_key`, and the same broker. Set
`"primary": false` in the settings file on all but one. Commands go to the primary PC, or to `--pc NAME`.
`Studiohand.exe --headless` runs without a window; whatever would ask a person is refused there, unless you
switched asking off for that level. Background scripts ask always, so allow each one once in the window.

## Build the .exe

```
pip install -r requirements.txt -r requirements-build.txt
python scripts/build_exe.py
```

The setup file, a portable zip and their checksums land in `dist`.

## Problems

| | |
|---|---|
| "Reopen Blender" stays | press **Set up** again, then close and open Blender. Still there: Edit > Preferences > Add-ons, tick Studiohand |
| "port 9870 is in use" | another program has it: change `local_port` in the settings file |
| ComfyUI "Not open", but it is | it uses another port: change the address in Settings |
| "nobody answered the approval request" | requests wait 110 seconds; ask the agent to try again |
| Git Bash changes paths like `@/renders` | `export MSYS_NO_PATHCONV=1`, or use PowerShell |
| Sound export fails in the background Blender | Blender 5.2 without a window exports sound once per start: use the open Blender, or restart the background one |
