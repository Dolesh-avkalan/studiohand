# {title}

> {description}

**Slug:** `{slug}` · **Status:** {status} · **Created:** {created_date}

## Goal

What we're making and why. What "done" looks like.

## Brief / requirements

- Dimensions, style, references, constraints, deliverables.

## Current state

What exists in the scene right now. Update this at the end of each session.

## Decisions

- {created_date}: Project started.

## Next steps

- [ ] First step

## Log

<!-- `client.py project note` appends here; newest at the bottom -->
- {created_date} [milestone] Project created.

## How to resume

`studiohand session start --project {slug}` prints this page, the last notes and what is open.
`studiohand project rerun --name {slug} --dry-run` lists the scripts that rebuild the Blender scene.

Work files are next to this page: `blend/`, `renders/`, `ai/`, `audio/`, `final/`.
Session notes are in `sessions/`, one script per change in `scripts/`.
