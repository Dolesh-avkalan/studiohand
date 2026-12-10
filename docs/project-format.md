# Project folders

Everything about a project sits in `<workspace>/<name>/`. Names use `a-z`, `0-9` and `-`.

| | |
|---|---|
| `PROJECT.md` | the goal, the brief, decisions, next steps and a short log. For people and agents |
| `project.json` | title, status (`active`, `paused`, `done`, `archived`), dates |
| `sessions/<time>.md` | what was done and what comes next, written at the end of a session |
| `scripts/<id>.py` | every successful script, in order. `project rerun` plays them again. Undone ones move to `scripts/retired/` |
| `events.jsonl` | what was changed or refused: time, command, reason, result |
| `blend/` `renders/` `ai/` `audio/` `final/` `edit/` `reference/` | the work. In commands, `@/` means the project folder: `@/renders/shot_01/f_` |
| `_trash/` | what the agent removed |
| `_jobs/` | the output of programs and background scripts |

These are plain files: read them, edit them, put them under version control. Tools that change `project.json` keep the keys
they don't know. `project note` adds lines like this under `## Log`:

```
- 2026-12-10 [decision] Brass finish for the shade
```
