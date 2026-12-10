# Studiohand

**Give your AI agent the software on your PC. From anywhere.**

Studiohand is a small Windows app. It is the open door between an AI agent (Claude Code, Codex, or anything that can run a
command line or take an MCP link) and **any program on your PC that has a command line**. The agent can sit on the same PC, on another computer or
in the cloud. You choose the programs, you see what happens, and you can pause it at any time.

```
 your agent, anywhere  ──encrypted──>  Studiohand on your PC  ──>  any program you add: FFmpeg, Nuke, Houdini, PowerShell, ...
                                       your list, your folders  ──>  features your agent builds for them
                                       log, pause               ──>  Blender and ComfyUI, in depth
```

**Missing a feature? Ask your agent for it.** *"Add a feature to ffmpeg that puts my logo in the corner."* It works out the
command, tries it, and saves it. From then on every agent on this PC can use it in one line.
[How that works](docs/add-a-tool.md#ask-your-agent-for-a-feature).

> [!WARNING]
> **Studiohand is an open door to your PC. Use it carefully.**
> Messages are encrypted and only agents you connect can use it, but encryption protects the way in, not what a connected agent does.
> A connected agent can run the programs you add and change files in the folders you open. If you press **Allow scripts** for a
> program, it can do anything you can do on this PC. Connect only agents you trust, open only what they need, keep backups, and
> press **Pause** when you're done. With the optional MCP link, the broker in your own Cloudflare account can read the messages. [What is checked, and what is not](docs/safety.md).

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
   - **An app that takes a link**, such as Claude or ChatGPT: same place, **Turn on the link**. Copy the address into the app and type in
     the code from the window. [How, and what is different](docs/remote-access.md#or-use-an-mcp-link).

Then ask it for something: *"Make a small preview of every video in my project"* or *"Look at my open Blender scene and tell me
why the render is dark."*

## What the agent can do

**With any program you add**

| | |
|---|---|
| **Run it** | from its command line, with the output back, for seconds or hours |
| **Script it** | send along its own Python, PowerShell, Nuke or Houdini script, where you allowed that |
| **Extend it** | save what worked as a feature with a name and inputs, and share it as one small file |
| **Handle files** | send, fetch and organise them in the folders you opened |
| **Remember** | every project keeps its goal, decisions and notes |

It can't click inside a program's windows.

**The cherry on top: Blender and ComfyUI**

| | |
|---|---|
| **See** | the viewport, a render, a node graph, the timeline; the scene, animation and sound as numbers |
| **Change** | run scripts in the open scene, each as one undo step; read and edit ComfyUI graphs |
| **Render** | in your Blender or in a second one in the background, while you keep working |
| **Generate** | run ComfyUI workflows with results in the project folder; find and download models |

The full list: [docs/capabilities.md](docs/capabilities.md).

## What stays in your hands

- **Three levels.** Looking is free. For the rest, the agent asks in your chat when it matters, and follows what you tell it there. Want a hard stop? Let the window ask before scene changes, or before files and programs.
- **Programs are yours to add.** Letting an agent run its own scripts in one is a separate switch, off by default.
- **Folders are off until you open them**: off, read only, or read and edit, per drive or folder.
- **Pause** stops everything at once. **Undo** takes back the agent's last change in Blender.
- **Deleting means moving to a trash folder** in the project.
- **Nothing leaves your PC** unless you set up the optional cloud broker, and then it carries only
  encrypted messages. The optional MCP link is the exception: your own broker can read those.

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
- [Add a tool](docs/add-a-tool.md): any program, and how agents add features to it
- [ComfyUI](docs/comfy.md) · [Blender add-on](docs/blender-addon.md) · [Project folders](docs/project-format.md)

## State

Version 0.7, tested on Windows 11 with Blender 5.2 and ComfyUI 0.46. The app is for Windows; the
command line is plain Python and is meant to run on Linux and macOS too.

| | |
|---|---|
| **Add to Codex** | used with the Codex desktop app |
| **Add to Claude**, **Add to Cursor** | new, not tested with those apps yet |
| **Turn on remote access** | used with a real Cloudflare account |

Something doesn't work? Please open an issue with what `studiohand-cli doctor` says.

Made by Dolesh Sao, with AI coding agents writing code under direction and review.
Licence: [GPL-3.0-or-later](LICENSE).
