# How it works

```
agent ─> client/client.py ─┬─ 127.0.0.1:9870 ───────────────┐
                           └─ cloudflare broker (optional) ─┴─> gateway/service.py
                                                                 │  approvals.py  store.py  workspace.py
                                                                 ▼
                                                            gateway/gateway.py   levels, code check, paths
                                         ┌───────────────┬───────┴───────┬────────────────┐
                                         ▼               ▼               ▼                ▼
                                   Blender add-on   second Blender     ComfyUI     programs and jobs
                                       :9890            :9891        HTTP + canvas     processes
```

| Part | What it does |
|---|---|
| `client/` | the command line the agent uses. No state, one command per call, answers in JSON |
| `gateway/service.py` | joins settings, approvals, connections and status |
| `gateway/gateway.py` | decides if a command may run, then runs it |
| `addon/` | one file inside Blender: does, measures, reports. No decisions |
| `app/` | the window: shows `snapshot()` and calls the same service |

One command: the client encrypts it and sends it. The service opens it and drops repeats, the gateway checks level, code and paths, then
asks the person if needed. Only then does it take the run lock and talk to the program. The answer goes back the same way.

The experimental [Omniverse adapter](omniverse.md) follows the same gateway permission model, using an opt-in native Kit extension over a token-authenticated loopback socket.

## Decisions

**A command line, not a protocol server.** Every agent can run a command; not every one speaks the same tool protocol. `--help`
and a searchable list teach the commands, so the instructions an agent has to read stay at one page.

**One list of capabilities.** [`client/capabilities.py`](../client/capabilities.py) makes the agent's cheat sheet, the search, the document
and the hints after a mistake. A test fails when a command is missing from it. Agents ignored good commands
they didn't know about; this fixed it better than longer instructions.

**Data before pictures.** A node graph, animation or sound is sent as numbers, which are exact and small. Pictures are for judging
the look.

**Permission in the gateway, not in the programs.** The add-on stays simple, and one place decides. A new tool gets the
levels, path checks and log without doing anything.

**Ask outside the lock.** A waiting question blocks only its own command. The agent can keep looking around meanwhile.

**The same command never runs twice.** Connections break. The client sends the same id again and gets the first answer, so a retry can't
render or delete twice.

**Encryption end to end.** The broker is a convenience and must not be trusted. It can drop messages, not read or change them.
The one exception is the MCP link (`gateway/weblink.py`), off by default: chat apps speak plain HTTPS, which ends at the broker. Sign-in, tokens
and tools still live on the PC, so the broker only passes requests on.

**A second Blender for long work.** Blender does one thing at a time on its main thread. A background one keeps the artist's window free.

**Plain files for memory.** A project's notes are Markdown and JSON next to its renders: readable without Studiohand, and easy to hand over.

## Limits we accepted

- One command at a time changes things on a PC. Programs it starts run side by side, up to four, each once at a time. Simple and
  predictable; render farms have better tools.
- Programs without an adapter are only run from their command line. Clicking through windows is slow and breaks with every update.
- The gateway is one large file, grown in daily use. Splitting it is the next clean-up.
