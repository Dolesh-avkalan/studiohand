# Studiohand

**Give your AI agent the software on your PC. From anywhere.**

Studiohand is a small Windows app that connects an AI agent, such as ChatGPT, Claude Code or Codex, to **any program on your PC that has a
command line**. Type *"make a small preview of every video in my project"* in a chat, and FFmpeg does it on your machine. You
choose the programs and folders, you see what happens, and you can pause it at any time.

[**Download for Windows**](https://github.com/Dolesh-avkalan/studiohand/releases/latest) · [Start](#start) · [Teams](#one-agent-or-ten-one-pc-or-many) · [Cautions](#cautions) · [Guide with pictures](docs/remote-access.md)

![The Studiohand window, with example data](docs/images/window.png)

> [!WARNING]
> **Studiohand is an open door to your PC. Use it carefully.** Encryption and one-time codes protect the way in. They don't control what a
> connected agent does once it is inside. Read the [cautions](#cautions) before you connect one.

## How it works

```mermaid
flowchart LR
  A["Agent on this PC"] --> S
  B["Agent somewhere else"] -- encrypted --> C["Broker in your own<br>Cloudflare account"]
  D["App that takes a link<br>such as ChatGPT"] -- "MCP link, optional" --> C
  C --> S["<b>Studiohand</b><br>your list, your folders,<br>log, pause"]
  S --> P["Any program you add:<br>FFmpeg, PowerShell, Nuke, Houdini, ..."]
  S --> E["Blender and ComfyUI,<br>in depth"]
```

## Benefits

- **Delegate to a local model.** [Magnitude workers](docs/worker.md) generate project drafts that your agent can review.
- **Use the software you already have.** Any program with a command line works. No plugin has to exist for it.
- **Work from anywhere.** The agent can be on the same PC, on another computer, or in a chat app in your browser. The work runs on your PC,
  with your files and your graphics card.
- **Ask for what's missing.** *"Add a feature to ffmpeg that puts my logo in the corner."* The agent works out the command, tries it and saves it.
  From then on, every agent on this PC can use it in one line. [How that works](docs/add-a-tool.md#ask-your-agent-for-a-feature).
- **Not tied to one AI.** Connect several agents and change them when you like. Each agent outside this PC gets its own access, and **Remove** ends it.
- **No service in the middle.** There is no Studiohand account and no Studiohand server. For remote use, a small broker runs in
  your own Cloudflare account, and the free plan was enough for one PC.
- **Easy to start.** One installer, no administrator rights, no keys to paste into a chat.
- **Projects remember.** Goals, decisions and notes stay with the project, so the next agent knows where things stand.
- **Open source**, so you can check what it does and change it.

## One agent or ten, one PC or many

- **Many agents, one PC.** One agent works in Blender, another cuts video with FFmpeg, a third makes images in ComfyUI. Different programs
  run side by side, up to four at once; a second job for the same program is asked to wait.
- **One agent, many PCs.** Run Studiohand on each PC. From one chat, the agent picks a PC for each job and copies files between them.
- **Agents that talk to each other.** Every project has a shared log. Agents leave messages, decisions and results there, and the others pick
  them up, also from another PC.
- **A shared drive for the team.** Open the same network folder on each PC. What an agent makes on one is there for the agents on the others.

This is where Studiohand comes from: an earlier version connected about eight PCs and a shared drive for my team.

**Ten agents, one film.** We gave ten AI agents two Studiohands, a shared folder and a brief. Eight made a shot each, one was the editor, one the
director. They agreed on heights and colours in the log, so that the yellow square leaves one shot where it enters the next. The director
looked at the first cut, found three shots too similar and asked agent 3 for a new background. The second cut was approved.

![The eight shots of the film, each with the agent that made it and the PC it was made on](docs/images/ten-agents.png)

Not everything went right: two agents wrote to the log in the same second, and one message was lost, so we had to ask for it again. That is fixed in 0.8, and tested with twelve
agents writing at once. Both Studiohands ran on one computer in this test.

Several PCs are [set up by hand](docs/setup.md#several-pcs) for now.

## Cautions

**What can go wrong**

- **Agents make mistakes.** They can misread you, overwrite a file or start the wrong job. Keep backups of work that matters.
- **Agents can be misled.** Text in a file, a scene or a web page can contain instructions meant to trick them.
- **Allow scripts means everything.** A script in PowerShell, Python, Nuke or Houdini can do whatever you can do on this PC, also outside the
  folders you opened. It is off until you allow it, for each program.
- **The MCP link is less private.** Your own broker has to open those messages to pass them on. Whoever gets into your Cloudflare account could
  read them and use your PC. Agents paired with a code stay encrypted from end to end.
- **The AI company sees what its agent sees**: the commands, the answers and the pictures it asks for. Think of this before you use it on
  client work under a confidentiality agreement.
- **The program is unsigned, and nobody independent has audited it.** Windows will warn you when you install it.

**What to do**

1. Connect only agents you trust, and give a code only to one you are connecting yourself.
2. Open only the folders and programs the work needs. **Read only** is often enough.
3. Leave **Allow scripts** and the MCP link off until you need them.
4. Turn on two-factor sign-in for your Cloudflare account.
5. Press **Pause** when you are done, and **Remove** agents you no longer use.
6. Want a hard stop? In Settings, let the window ask you before scene changes, or before files and programs.

**What protects you**

| | |
|---|---|
| Folders | only the project folder is open. Others are off until you open them, read only or read and edit |
| Programs | only the ones in your list |
| New agents | need a one-time code from your window |
| Deleting | Studiohand's own delete moves files to a trash folder in the project |
| Mistakes in Blender | each change by an agent is one undo step |
| Everything | **Pause** stops new commands at once, and the window shows what agents changed |

It is a guard rail, not a prison. [Everything that is checked, and what is not](docs/safety.md).

## Start

1. Download `Studiohand-Setup.exe` from the [releases page](https://github.com/Dolesh-avkalan/studiohand/releases/latest) and open it.
   Windows may warn about an unknown publisher: **More info > Run anyway**. The checksum is next to the file.
2. Press **Set up**. It looks for your programs and connects them. Add others with **Add program**.
3. Press **Connect an agent** and pick yours:

| Your agent | What to do |
|---|---|
| Codex, Claude or Cursor on this PC | **On this PC** > **Add to ...**, then restart that app |
| Another agent on this PC | **On this PC**, copy the text and paste it to the agent |
| An agent on another computer or in the cloud | **Somewhere else** > **Turn on remote access**. Give the agent the address, then the code from the window. [Step by step](docs/remote-access.md) |
| An app that takes a link, such as ChatGPT | The same place, **Turn on the link**. Add the address in the app, then type in the code. [Step by step](docs/remote-access.md#or-use-an-mcp-link) |

Then ask for something: *"Use Studiohand and tell me which programs you can use."*

## What the agent can do

**With any program you add**

| | |
|---|---|
| **Run it** | from its command line, with the output back, for seconds or hours |
| **Script it** | with its own Python, PowerShell, Nuke or Houdini script, where you allowed that |
| **Extend it** | save what worked as a feature, and share it as one small file |
| **Handle files** | send, fetch and organise them in the folders you opened |

It can't click inside a program's windows.

**The cherry on top: Blender and ComfyUI**

| | |
|---|---|
| **See** | the viewport, a render, a node graph, the timeline; the scene, animation and sound as numbers |
| **Change** | run scripts in the open scene; read and edit ComfyUI graphs |
| **Render** | in your Blender, or in a second one in the background while you keep working |
| **Generate** | run ComfyUI workflows with results in the project folder; find and download models |

The full list: [docs/capabilities.md](docs/capabilities.md).

## What is tested

Versions 0.7 and 0.8 on Windows 11, with Blender 5.2 and ComfyUI 0.46.

| | |
|---|---|
| Codex desktop app on this PC | works |
| Remote access through a real Cloudflare account | works |
| MCP link with ChatGPT | works |
| FFmpeg and PowerShell as added programs | works |
| Ten agents at once, one agent on two PCs, a shared network folder | works, with two Studiohands on one computer |
| **Add to Claude**, **Add to Cursor**, MCP link with Claude | not tried with those apps yet |
| Scripts in Nuke, Houdini or Maya | not tried yet |

The app is for Windows. The command line is plain Python and is meant to run on Linux and macOS too.
Something doesn't work? Please open an [issue](https://github.com/Dolesh-avkalan/studiohand/issues) with what `studiohand-cli doctor` says.

## Build on it

Studiohand is a door. What goes through it is up to you. A render night that fixes itself. An agent on every PC in the studio, and one that
hands out the work. A tool for a program nobody has written a plugin for.

Some doors that are still open:

- **Team setup in the window**: add a PC with a code, as agents are added today
- **A smarter shared drive**: who is working on which file, so that two agents never edit the same one
- **A render queue** that gives each job to whichever PC is free
- **Ready-made features** for Nuke, Houdini, Maya, DaVinci Resolve and whatever you use
- **Studiohand on Linux and macOS**

You don't need to write code to take part. If your agent worked out something useful, save it as a [feature](docs/add-a-tool.md#ask-your-agent-for-a-feature)
and share the small file. Have an idea, or built something with it? [Tell us in an issue](https://github.com/Dolesh-avkalan/studiohand/issues).
Pull requests are welcome, and so are forks.

## More

- [Remote access](docs/remote-access.md): Cloudflare and the MCP link, with pictures
- [Setup](docs/setup.md): a second PC, the background Blender, updates, removing it
- [KiCad](docs/kicad.md): live PCB editor, design checks, fabrication files and 3D CAD exchange
- [Live FreeCAD](docs/freecad.md): connect the visible CAD window, model parametrically, validate, import/export geometry and save native documents
- [Safety](docs/safety.md): what is checked, and what is not
- [Add a tool](docs/add-a-tool.md): any program, and how agents add features to it
- [How it works](docs/design.md): the parts, and why it is built this way
- [ComfyUI](docs/comfy.md) · [Omniverse (experimental)](docs/omniverse.md) · [Blender add-on](docs/blender-addon.md) · [Project folders](docs/project-format.md)

**Run it from source** (Windows, Python 3.10 or newer):

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python app\main.py
```

Tests: `python scripts/run_tests.py`. Build the .exe: [docs/setup.md](docs/setup.md#build-the-exe).

Made by Dolesh Sao, with AI coding agents writing code under direction and review.
Licence: [GPL-3.0-or-later](LICENSE).
