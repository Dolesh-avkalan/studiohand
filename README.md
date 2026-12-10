# Studiohand

**Let your AI agent work in your production programs, with you in charge.**

Studiohand is a small Windows app. It connects an AI agent (Claude Code, Codex, or anything
that can run a command line) to the programs on your PC: Blender, ComfyUI, and any other program
you add, such as DaVinci Resolve, Nuke, Houdini, After Effects or FFmpeg. You see what is connected,
and what the agent did, and you can pause it at any time. The agent can run on the same PC, or on another
computer or in the cloud.

```
 your agent ──> studiohand-cli ──encrypted──> Studiohand app ──> Blender (open, or in the background)
                                              checks and logs    ──> ComfyUI
                                                                 ──> any program with a command line
                                                                 ──> files in the folders you opened
```

## Start

1. Download `Studiohand-Setup.exe` from the [releases page](https://github.com/Dolesh-avkalan/studiohand/releases/latest) and open it. No administrator rights.
   (Windows may warn about a new, unsigned program: **More info > Run anyway**. The checksum is next to the file.)
2. Press **Set up**. It finds your programs and connects them.
3. Press **Connect an agent**:
   - **Codex, Claude or Cursor on this PC:** press **Add to ...**, then restart that app.
   - **Another agent on this PC:** copy the text and paste it to the agent.
   - **An agent somewhere else:** **Somewhere else > Turn on remote access** puts a small broker into your own Cloudflare
     account. You give the agent an address, it asks to connect, and you give it the one-time code from the window.
     No keys go through the chat. [Step by step, with pictures](docs/remote-access.md).

Then ask it for something: *"Look at my open scene and tell me why the render is dark."*

## What the agent can do

| | |
|---|---|
| **See** | the viewport, a render, a node graph, the timeline; the scene, animation and sound as numbers |
| **Change** | run scripts in the open scene, each as one undo step; read and edit ComfyUI graphs |
| **Render** | in your Blender or in a second one in the background, while you keep working |
| **Generate** | run ComfyUI workflows with results in the project folder; find and download models |
| **Use other programs** | open them with a file, or run their command line and read the output |
| **Remember** | every project keeps its goal, decisions, notes and the scripts that rebuild it |

How deep this goes depends on the program. Blender has an add-on with more than 20 commands, and ComfyUI
is reached through its own interface. Any other program is opened, closed and run from its command line:
the agent can't click inside its windows.

The full list: [docs/capabilities.md](docs/capabilities.md).

## What stays in your hands

- **Three levels.** Looking is free. For the rest, the agent asks in your chat when it matters, and follows what you tell it there. Want a hard stop? Let the window ask before scene changes, or before files and programs.
- **Folders are off until you open them**: off, read only, or read and edit, per drive or folder.
- **Pause** stops everything at once. **Undo** takes back the agent's last change in Blender.
- **Deleting means moving to a trash folder** in the project.
- **Nothing leaves your PC** unless you set up the optional cloud broker, and then it carries only
  encrypted messages.

It is a guard rail, not a prison: read [docs/safety.md](docs/safety.md) before you connect an agent you don't trust.

## Run it from source

Windows, Python 3.10 or newer:

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python app\main.py
```

Tests: `python scripts/run_tests.py`. Build the .exe: [docs/setup.md](docs/setup.md#build-the-exe).

## More

- [Remote access](docs/remote-access.md): set up Cloudflare, step by step
- [Setup](docs/setup.md): a second PC, an agent on another computer, the background Blender, problems
- [How it works](docs/design.md): the parts, and why it is built this way
- [Safety](docs/safety.md): what is checked, and what is not
- [Add a tool](docs/add-a-tool.md): teach it a new program or command
- [ComfyUI](docs/comfy.md) · [Blender add-on](docs/blender-addon.md) · [Project folders](docs/project-format.md)

## State

Version 0.5, tested on Windows 11 with Blender 5.2 and ComfyUI 0.46. The app is for Windows; the
command line is plain Python and is meant to run on Linux and macOS too.

| | |
|---|---|
| **Add to Codex** | used with the Codex desktop app |
| **Add to Claude**, **Add to Cursor** | new, not tested with those apps yet |
| **Turn on remote access** | used with a real Cloudflare account |

Something doesn't work? Please open an issue with what `studiohand-cli doctor` says.

Made by Dolesh Sao, with AI coding agents writing code under direction and review.
Licence: [GPL-3.0-or-later](LICENSE).
