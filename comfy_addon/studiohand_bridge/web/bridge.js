// studiohand_bridge, page side: runs Studiohand's operations on the open graph.
// Every edit or load is one undo step: the graph as it was is kept here, and
// `undo` refuses when the user changed something since.
import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const VERSION = "1.0";
const MODES = { normal: 0, mute: 2, bypass: 4 };
const history = []; // [{before, after, workflow}]
const HISTORY_MAX = 20;

const root = () => app.rootGraph ?? app.graph;
const workflow = () => app.extensionManager?.workflow?.activeWorkflow ?? null;
const copy = (x) => JSON.parse(JSON.stringify(x));

// the graph without what changes by itself (view position, counters, node sizes)
function fingerprint(data) {
  const strip = (g) => ({
    nodes: (g.nodes ?? []).map((n) => [n.id, n.type, n.pos && [...Object.values(n.pos)].map(Math.round),
      n.mode, n.title, n.widgets_values]).sort((a, b) => String(a[0]).localeCompare(String(b[0]))),
    links: (g.links ?? []).map((l) => (Array.isArray(l) ? l.slice(1, 5)
      : [l.origin_id, l.origin_slot, l.target_id, l.target_slot]).join(",")).sort(),
    groups: (g.groups ?? []).map((x) => [x.title, x.bounding]),
  });
  return JSON.stringify([strip(data), (data.definitions?.subgraphs ?? []).map(strip)]);
}

// "12" = a node on the canvas; "12:3" = node 3 inside subgraph node 12; "$a" = added in this batch
function findNode(ref, alias = {}) {
  const key = String(ref);
  if (key.startsWith("$")) {
    if (!alias[key]) throw new Error(`${key} was not added earlier in this batch`);
    return alias[key];
  }
  let graph = root(), node = null;
  for (const part of key.split(":")) {
    node = graph?.getNodeById(Number.isNaN(Number(part)) ? part : Number(part));
    if (!node) throw new Error(`no node ${key} on the canvas`);
    graph = node.subgraph;
  }
  return node;
}

function slot(list, ref, what, node) {
  const i = typeof ref === "number" ? ref : (list ?? []).findIndex((s) => s.name === ref);
  if (!list?.[i]) {
    throw new Error(`node ${node.id} (${node.type}) has no ${what} ${JSON.stringify(ref)}; it has: `
      + (list ?? []).map((s) => `${s.name} (${s.type})`).join(", "));
  }
  return i;
}

function setWidget(node, name, value) {
  const w = (node.widgets ?? []).find((x) => x.name === name);
  if (!w) {
    throw new Error(`node ${node.id} (${node.type}) has no widget ${JSON.stringify(name)}; it has: `
      + (node.widgets ?? []).map((x) => x.name).join(", "));
  }
  let options = w.options?.values;
  if (typeof options === "function") options = options(w, node);
  if (Array.isArray(options) && !options.includes(value)) {
    throw new Error(`${name}: ${JSON.stringify(value)} is not one of: ${options.slice(0, 40).join(", ")}`);
  }
  w.value = value;
  w.callback?.(value, app.canvas, node);
}

function bounds(nodes, pad) {
  const top = LiteGraph.NODE_TITLE_HEIGHT;
  return {
    x0: Math.min(...nodes.map((n) => n.pos[0])) - pad, y0: Math.min(...nodes.map((n) => n.pos[1])) - pad - top,
    x1: Math.max(...nodes.map((n) => n.pos[0] + n.size[0])) + pad,
    y1: Math.max(...nodes.map((n) => n.pos[1] + n.size[1])) + pad,
  };
}

function setMode(node, mode) {
  if (!(mode in MODES)) throw new Error(`mode: one of ${Object.keys(MODES).join(", ")}`);
  node.mode = MODES[mode];
}

const EDITS = {
  add(o, alias) {
    const node = LiteGraph.createNode(o.type);
    if (!node) throw new Error(`no node type ${JSON.stringify(o.type)}`);
    const graph = o.in === undefined ? root() : findNode(o.in, alias).subgraph;
    if (!graph) throw new Error(`node ${o.in} is not a subgraph`);
    if (o.pos) node.pos = [Number(o.pos[0]), Number(o.pos[1])];
    else {
      const right = Math.max(0, ...graph.nodes.map((n) => n.pos[0] + n.size[0]));
      node.pos = [right + 60, 100];
    }
    graph.add(node);
    if (o.title) node.title = String(o.title);
    for (const [k, v] of Object.entries(o.widgets ?? {})) setWidget(node, k, v);
    if (o.as) alias[String(o.as).startsWith("$") ? o.as : `$${o.as}`] = node;
    return { id: node.id };
  },
  remove(o, alias) {
    const node = findNode(o.node, alias);
    node.graph.remove(node);
  },
  set(o, alias) {
    const node = findNode(o.node, alias);
    const values = o.widgets ?? { [o.widget]: o.value };
    for (const [k, v] of Object.entries(values)) setWidget(node, k, v);
  },
  connect(o, alias) {
    const from = findNode(o.from[0], alias), to = findNode(o.to[0], alias);
    if (from.graph !== to.graph) throw new Error("the two nodes are in different (sub)graphs");
    const a = slot(from.outputs, o.from[1], "output", from), b = slot(to.inputs, o.to[1], "input", to);
    if (!LiteGraph.isValidConnection(from.outputs[a].type, to.inputs[b].type)) {
      throw new Error(`${from.outputs[a].name} (${from.outputs[a].type}) does not fit `
        + `${to.inputs[b].name} (${to.inputs[b].type})`);
    }
    if (!from.connect(a, to, b)) throw new Error("ComfyUI refused the connection");
  },
  disconnect(o, alias) {
    const node = findNode(o.node, alias);
    node.disconnectInput(slot(node.inputs, o.input, "input", node));
  },
  move(o, alias) { findNode(o.node, alias).pos = [Number(o.pos[0]), Number(o.pos[1])]; },
  title(o, alias) { findNode(o.node, alias).title = String(o.title); },
  mode(o, alias) { setMode(findNode(o.node, alias), o.mode); },
  color(o, alias) {
    const node = findNode(o.node, alias);
    node.color = o.color; node.bgcolor = o.bgcolor ?? o.color;
  },
  group(o, alias) {
    const nodes = o.nodes.map((n) => findNode(n, alias));
    const g = new LiteGraph.LGraphGroup(String(o.title ?? "Group"));
    nodes[0].graph.add(g);
    const b = bounds(nodes, 20); // (resizeTo needs nodes that were already drawn)
    g.pos = [b.x0, b.y0 - LiteGraph.NODE_TITLE_HEIGHT];
    g.size = [b.x1 - b.x0, b.y1 - b.y0 + LiteGraph.NODE_TITLE_HEIGHT];
  },
  arrange() { root().arrange(60); },
  clear() { root().clear(); },
};

function describe(node) {
  const inputs = {};
  for (const i of node.inputs ?? []) {
    const link = i.link == null ? null : (node.graph.getLink?.(i.link) ?? node.graph.links[i.link]);
    if (link) inputs[i.name] = [link.origin_id, link.origin_slot];
    else if (!i.widget) inputs[i.name] = null;
  }
  const widgets = {};
  for (const w of node.widgets ?? []) {
    if (w.name && ["string", "number", "boolean"].includes(typeof w.value)) widgets[w.name] = w.value;
  }
  const mode = Object.keys(MODES).find((k) => MODES[k] === node.mode);
  return {
    id: node.id, type: node.type, ...(node.title !== node.type ? { title: node.title } : {}),
    pos: [Math.round(node.pos[0]), Math.round(node.pos[1])],
    size: [Math.round(node.size[0]), Math.round(node.size[1])],
    ...(mode !== "normal" ? { mode: mode ?? node.mode } : {}), inputs, widgets,
    outputs: (node.outputs ?? []).map((s) => `${s.name}:${s.type}`),
    ...(node.subgraph ? { subgraph: node.subgraph.nodes.map(describe) } : {}),
  };
}

// the user's own Ctrl+Z and the "unsaved" mark know about the change too
function track() {
  const t = workflow()?.changeTracker;
  if (t?.captureCanvasState) t.captureCanvasState();
  else t?.checkState?.();
}

// One undo step around fn; a failure puts the graph back as it was.
async function step(fn) {
  const before = copy(root().serialize()), where = workflow();
  root().beforeChange?.();
  try {
    const result = await fn();
    history.push({ before, after: fingerprint(copy(root().serialize())), workflow: workflow() });
    if (history.length > HISTORY_MAX) history.shift();
    return result;
  } catch (e) {
    await app.loadGraphData(before, true, false, where);
    throw new Error(`${e.message} (nothing was changed)`);
  } finally {
    root().afterChange?.();
    app.canvas.setDirty(true, true);
    track();
  }
}

const OPS = {
  info() {
    const w = workflow();
    return { connected: true, bridge: VERSION, workflow: w?.filename ?? null, saved: w ? !w.isModified && w.isPersisted !== false : null,
      nodes: root().nodes.length, undo_steps: history.length };
  },
  get({ full }) {
    if (full) return { workflow: copy(root().serialize()) };
    return { ...OPS.info(), graph: root().nodes.map(describe),
      groups: (root().groups ?? []).map((g) => ({ title: g.title, pos: [...g.pos], size: [...g.size] })) };
  },
  // new model files show up in the nodes' lists
  async refresh() {
    await app.refreshComboInNodes();
    return { refreshed: true };
  },
  async to_api() {
    const p = await app.graphToPrompt();
    return { graph: p.output, sid: api.clientId };
  },
  async edit({ ops }) {
    const alias = {};
    const results = await step(() => ops.map((o, i) => {
      try {
        if (!Object.hasOwn(EDITS, o.op)) throw new Error(`unknown op (${Object.keys(EDITS).join(", ")})`);
        return EDITS[o.op](o, alias) ?? null;
      } catch (e) { throw new Error(`op ${i} (${o.op}): ${e.message}`); }
    }));
    return { applied: ops.length, added: Object.fromEntries(Object.entries(alias).map(([k, n]) => [k, n.id])),
      results, nodes: root().nodes.length };
  },
  // opens in a new tab: what the user had open stays as it is
  async load({ graph, name }) {
    const title = name ?? "studiohand";
    if (Array.isArray(graph.nodes)) await app.loadGraphData(graph, true, true, title);
    else await app.loadApiJson(graph, title);
    const missing = root().nodes.filter((n) => !n.subgraph && !LiteGraph.registered_node_types[n.type])
      .map((n) => n.type);
    return { nodes: root().nodes.length, workflow: workflow()?.filename ?? null,
      ...(missing.length ? { missing_types: [...new Set(missing)] } : {}) };
  },
  async undo() {
    const last = history.at(-1);
    if (!last) throw new Error("nothing to undo");
    if (last.workflow !== workflow()) throw new Error("another workflow tab is in front now");
    if (fingerprint(copy(root().serialize())) !== last.after) {
      throw new Error("the user changed the graph since: undo would lose their edits");
    }
    await app.loadGraphData(last.before, true, false, last.workflow);
    history.pop();
    track();
    return { undone: true, undo_steps: history.length, nodes: root().nodes.length };
  },
  async shot({ nodes }) {
    const c = app.canvas, el = c.canvas, ds = c.ds;
    const list = nodes?.length ? nodes.map((n) => findNode(n)) : (c.graph ?? root()).nodes;
    if (!list.length) throw new Error("the canvas is empty");
    const { x0, y0, x1, y1 } = bounds(list, 40);
    const keep = { scale: ds.scale, offset: [...ds.offset], vue: LiteGraph.vueNodesMode,
      lod: c.min_font_size_for_lod };
    const ratio = Math.max(window.devicePixelRatio || 1, 1), w = el.width / ratio, h = el.height / ratio;
    if (!w || !h) throw new Error("the ComfyUI window has no visible canvas right now");
    try {
      LiteGraph.vueNodesMode = false; // draw the nodes into the canvas, not as page elements
      c.min_font_size_for_lod = 0; // keep the text when zoomed out
      ds.scale = Math.min(w / (x1 - x0), h / (y1 - y0), 1.5);
      ds.offset[0] = w / ds.scale / 2 - (x0 + x1) / 2;
      ds.offset[1] = h / ds.scale / 2 - (y0 + y1) / 2;
      c.draw(true, true);
      return { png_b64: el.toDataURL("image/png").split(",")[1], width: el.width, height: el.height,
        nodes: list.length, scale: Number(ds.scale.toFixed(2)) };
    } finally {
      LiteGraph.vueNodesMode = keep.vue;
      c.min_font_size_for_lod = keep.lod;
      ds.scale = keep.scale; ds.offset[0] = keep.offset[0]; ds.offset[1] = keep.offset[1];
      c.draw(true, true);
    }
  },
};

const post = (path, body) => api.fetchApi(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const hello = () => post("/studiohand_bridge/hello", { sid: api.clientId, focused: document.hasFocus() }).catch(() => {});

let queue = Promise.resolve(); // one operation at a time
app.registerExtension({
  name: "studiohand.bridge",
  setup() {
    api.addEventListener("studiohand_bridge.call", ({ detail }) => {
      queue = queue.then(async () => {
        const out = { id: detail.id, sid: api.clientId };
        try { out.result = await OPS[detail.op](detail.args ?? {}); out.ok = true; }
        catch (e) { out.ok = false; out.error = String(e?.message ?? e); }
        await post("/studiohand_bridge/reply", out).catch(() => {});
      });
    });
    window.addEventListener("focus", hello);
    // the window gets its id with the first status message; a new one after a reconnect
    let known = null;
    api.addEventListener("status", () => {
      if (api.clientId && api.clientId !== known) { known = api.clientId; hello(); }
    });
    api.addEventListener("reconnected", hello);
    setInterval(hello, 10000);
    hello();
  },
});
