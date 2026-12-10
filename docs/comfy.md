# ComfyUI

Studiohand talks to the ComfyUI on this PC through its own interface (`http://127.0.0.1:8188`; change it in Settings). Nothing has to
be installed for running workflows.

```
studiohand-cli comfy workflows                                  what is ready to use
studiohand-cli comfy run krea2-t2i --set prompt="a brass lamp" --wait
studiohand-cli comfy run @my_graph.json --input 5.image=@/renders/f_0001.png --wait
studiohand-cli comfy status | models | nodes --search upscale
studiohand-cli comfy download LINK --folder loras --wait        Hugging Face or Civitai
studiohand-cli comfy free                                       give Blender the graphics memory back
```

Results land in the project's `ai` folder. A run is refused while Blender renders, because both need the graphics card.

## Setup

To read and edit the graph that is open in your ComfyUI window, press **Install add-on** next to ComfyUI, pick its
`custom_nodes` folder and restart ComfyUI once. Then:

```
studiohand-cli comfy canvas get
studiohand-cli comfy canvas edit @changes.json      one undo step
studiohand-cli comfy canvas shot
studiohand-cli comfy run canvas --wait
```

## Your own workflows

Put a JSON file into `workflows/`: the graph in API format, what it makes, and which settings the agent may use by name:

```json
{"desc": "what it makes", "params": {"prompt": ["6.text"], "seed": ["3.seed"]}, "graph": { ... }}
```

The included workflows expect certain models; `comfy run` names the missing ones. Each model has its own licence: check it before
paid work.

## What is refused

Nodes that cost money, file paths outside the project, downloads from other sites, and model formats that can contain
code. Files that need a login: put `hf_token` or `civitai_token` into `%APPDATA%\Studiohand\config.json`. Never paste a token into a chat.
