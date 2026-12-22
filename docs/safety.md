# Safety

**Studiohand is an open door to your PC, with a lock on it.** Encryption and pairing decide who comes in. What a connected agent does
inside depends on the agent, and on the programs and folders you open to it.

Studiohand gives a program that can be wrong, or be misled by text it reads, access to your work. This page says what
protects you and where that ends.

## What is checked

| | How |
|---|---|
| Who may send commands | a random key made on your PC, plus AES-256-GCM encryption of every message. An altered, old or repeated message is refused |
| Who may use the MCP link | off until you switch it on. Each app signs in with a one-time code from your window (OAuth with PKCE). Its access lasts an hour and is renewed; a copied old token removes the app. The page shows the address that really gets the sign-in, not the name an app gives itself |
| Web pages on your PC | the local address accepts no browser requests (any `Origin` is refused) and no foreign host names |
| What needs you | by default the agent decides when to ask you, in its chat. In Settings you can make the window ask before level B (scene) and C (files, programs); then nothing of that level runs without your click |
| Which files | only the project folder and folders or drives you opened. Transfers accept any ordinary file type and have no default total-size cap. Links are followed first, then checked. A folder set to Off wins over an open parent |
| Studiohand itself | its settings, keys, approvals and program files can't be read or changed by any command, even inside an open folder |
| Background scripts | only you can put them on the PC, listed with their SHA-256. With asking on, you see the whole text once per version |
| Scripts in Blender | the code is parsed and refused if it uses files, processes, the network, other modules or Python's inner parts |
| Programs | only those in your list. Paths given as arguments must be inside open folders. Scripts the agent wrote run only in programs where you pressed **Allow scripts**; command shells and interpreters can be added only with that yes |
| KiCad PCB adapter | uses KiCad's local IPC server only; the board_id guard binds edits/live snapshots to the current board and session. Full Python runs in a separate process only with Allow scripts, and is not a filesystem sandbox. Dedicated files use owner-controlled paths and new version destinations. CLI output is staged; reports with DRC/ERC violations are returned as failed checks rather than clean designs. |
| FreeCAD live bridge | loopback-only endpoint, authenticated with a per-session key stored privately beside Studiohand settings. Document scripts and optional registered format handlers require FreeCAD's Allow scripts permission. Dedicated file operations check owner-controlled paths, stage exports and refuse existing sidecars; native macro/script input is not a geometry import. The owner can pause future commands. Scripts run as full Python in the GUI, so they are not confined to open folders |
| Omniverse (experimental) | opt-in native Kit extension, authenticated loopback only; fixed commands and tier B approval settings for preview and isolated managed-layer edits and bounded simulation controls; private physics stage refuses existing simulation ownership; tier C exclusive-create USDA export to permitted paths; no arbitrary code |
| ComfyUI | only on this PC; nodes that cost money and file paths outside the project are refused |
| An AI app's connected tool (MCP) | it runs outside that app's sandbox, so each call is a child program that can open files in one temporary folder only and start no other programs. It connects only to the addresses in Studiohand's own settings; the agent can't give it another one |
| Your work | unsaved changes are kept before anything closes a file; each change is one undo step; deleting moves to a trash folder |

Requests show what will run, not only what the agent says about it.

Use **Drives and folders** in the Studiohand window to give a trusted agent read or edit access to an entire drive instead of adding each folder separately. An opened drive may contain private files, scripts, and other programs; use project folders for agents you do not fully trust. Transferred scripts and other executable formats are not checked for safety, and programs may execute them if asked to open them.

## What is not

- **An agent that asks in its chat is a habit, not a lock.** Studiohand can't check what you said there. The fixed limits (open
  folders, listed programs, trash instead of delete) hold either way. For an agent you don't trust, switch on asking in the window.
- **The script check is a filter, not a sandbox.** Python inside Blender is powerful, and a determined attacker may
  find a way we haven't. Known tricks are in [the tests](../tests/test_code_gate.py). Allowed scripts can also have
  Blender write its own files (an export or an image) wherever you can write.
  For an agent or scene you don't trust, set **Scene changes** to ask first.
- **Allow scripts means everything.** A script in Nuke, Houdini, PowerShell or Python can do what you can do on this PC: read and
  delete files outside the open folders, use the network, and read Studiohand's own keys. The other limits on this page don't hold
  for it. Allow it only for agents you trust, and stop it when you don't need it. A program that can run script files already on
  the PC may do so without this switch.
- **Saved features are written by agents.** Another agent may run one later without reading it. Look at them with `feature show`.
- **"Allow for this session" is broad**: it covers every request of that kind in that project until you close the app or press Pause.
- **An agent on this PC is your user account.** If the agent itself may run any command or edit any file, Studiohand can't hold
  it back outside of Studiohand, and it could read the key. Use the agent's own permission settings as well.
- **The cloud broker sees** your PC's name, when messages pass and how big they are. Not what is in them.
- **The MCP link is the exception.** Your broker has to open those messages to pass them on. It stores and logs none of them, but
  whoever controls your Cloudflare account could change that, read along and act as the app. Protect that account with two-factor
  sign-in, or leave the link off and pair agents instead.
- **The program is unsigned**, and nobody independent has audited it.

## If something goes wrong

Press **Pause**. Then Settings > **Make new keys**, which cuts off every agent on another computer. An agent on this PC finds the new keys by itself: keep it paused, or stop it. What happened is in each
project's `events.jsonl`.

Found a hole? Please report it privately through the repository's *Security* tab, not as a public issue.

## How an agent elsewhere gets its key

No key is ever shown or pasted. The agent and your PC each make a fresh key pair (X25519); the code from the window is
mixed into the shared key, so a broker that swaps the public keys can't finish. The agent's own key then travels encrypted.
The code is worthless once used or after 10 minutes, three wrong tries end a request, and your PC only listens for new
agents after you press **Connect an agent**. The agent keeps its key in a private file in its home folder: whoever can read
that file can act as that agent until you press **Remove**.
