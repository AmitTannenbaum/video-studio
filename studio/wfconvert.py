"""Turn a ComfyUI workflow as saved by the editor (the "UI" format, with
subgraphs, reroutes and widget values in a list) into the API "prompt"
format that POST /prompt accepts - the same thing the editor's
"Export (API)" does, done here so nobody has to export by hand.

Widget names and their order come from the running server's /object_info,
so the conversion follows whatever ComfyUI and node versions are installed.
"""
from __future__ import annotations

CONTROL = {"fixed", "increment", "decrement", "randomize"}
WIDGET_TYPES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"}
VIRTUAL = {"Note", "MarkdownNote", "Reroute", "PrimitiveNode", "SetNode", "GetNode", "Label (rgthree)",
           "Fast Groups Muter (rgthree)", "Fast Groups Bypasser (rgthree)", "Bookmark (rgthree)"}
SUB_IN, SUB_OUT = -10, -20


class ConvertError(RuntimeError):
    pass


def is_ui(wf) -> bool:
    return isinstance(wf, dict) and isinstance(wf.get("nodes"), list) and "links" in wf


# ---- what the server says about a node's inputs ---------------------------
def _ordered(info: dict) -> list[tuple[str, list, bool]]:
    """[(name, spec, required)] in the order the editor lays out widgets."""
    inp = info.get("input") or {}
    order = info.get("input_order") or {}
    out = []
    for kind in ("required", "optional"):
        group = inp.get(kind) or {}
        names = order.get(kind) or list(group.keys())
        for n in names:
            if n in group:
                out.append((n, group[n], kind == "required"))
    return out


def _kind(spec) -> str:
    """'combo' | 'dynamic' | 'widget' | 'socket'."""
    t = spec[0] if isinstance(spec, (list, tuple)) and spec else spec
    opts = spec[1] if isinstance(spec, (list, tuple)) and len(spec) > 1 and isinstance(spec[1], dict) else {}
    if isinstance(t, list) or t == "COMBO":
        return "combo"
    if t == "COMFY_DYNAMICCOMBO_V3":
        return "dynamic"
    if t in WIDGET_TYPES and not opts.get("forceInput"):
        return "widget"
    return "socket"


def _opts(spec) -> dict:
    return spec[1] if isinstance(spec, (list, tuple)) and len(spec) > 1 and isinstance(spec[1], dict) else {}


def _combo_values(spec) -> list:
    t = spec[0] if isinstance(spec, (list, tuple)) and spec else spec
    if isinstance(t, list):
        return t
    return list(_opts(spec).get("options") or [])


def _default(spec):
    o = _opts(spec)
    if "default" in o:
        return o["default"]
    k = _kind(spec)
    if k == "combo":
        vals = _combo_values(spec)
        return vals[0] if vals else None
    if k == "dynamic":
        opts = o.get("options") or []
        return opts[0]["key"] if opts else None
    t = spec[0] if isinstance(spec, (list, tuple)) else spec
    return {"INT": 0, "FLOAT": 0.0, "STRING": "", "BOOLEAN": False}.get(t)


def _dyn_children(spec, key) -> list[tuple[str, list, bool]]:
    for o in _opts(spec).get("options") or []:
        if o.get("key") == key:
            return _ordered({"input": o.get("inputs") or {}})
    return []


def _upload(spec) -> bool:
    o = _opts(spec)
    return bool(o.get("upload") or any(k.endswith("_upload") for k in o))


def map_widgets(info: dict, values) -> dict:
    """widgets_values (list, or dict for some node packs) -> {input: value}."""
    out: dict = {}
    if isinstance(values, dict):
        for name, spec, _ in _ordered(info):
            if name in values and _kind(spec) != "socket":
                out[name] = values[name]
        return out
    vals = list(values or [])
    i = 0

    def take(items, prefix=""):
        nonlocal i
        for name, spec, _ in items:
            k = _kind(spec)
            if k == "socket":
                continue
            if i >= len(vals):
                return
            v = vals[i]
            i += 1
            out[prefix + name] = v
            if k == "dynamic":
                take(_dyn_children(spec, v), prefix + name + ".")
                continue
            nxt = vals[i] if i < len(vals) else None
            if isinstance(nxt, str) and nxt in CONTROL and (
                    _opts(spec).get("control_after_generate") or k in ("widget", "combo")
                    and nxt not in _combo_values(spec)):
                i += 1          # the editor's "control after generate" companion widget
            elif k == "combo" and _upload(spec) and isinstance(nxt, str) and nxt in ("image", "video", "audio", "upload"):
                i += 1          # the editor's upload button keeps a value too

    take(_ordered(info))
    return out


def fill_defaults(info: dict, inputs: dict) -> None:
    """Add every required widget the node still lacks, with its default."""
    def walk(items, prefix=""):
        for name, spec, req in items:
            k = _kind(spec)
            key = prefix + name
            if k == "socket":
                continue
            if key not in inputs and req:
                inputs[key] = _default(spec)
            if k == "dynamic" and key in inputs:
                walk(_dyn_children(spec, inputs[key]), key + ".")
    walk(_ordered(info))


# ---- the graph ------------------------------------------------------------
class _Scope:
    def __init__(self, prefix, nodes, links, sub=None, bindings=None, parent=None):
        self.prefix = prefix
        self.nodes = {int(n["id"]): n for n in nodes}
        self.links = {}
        for l in links or []:
            if isinstance(l, dict):
                self.links[int(l["id"])] = (int(l["origin_id"]), int(l["origin_slot"]),
                                            int(l["target_id"]), int(l["target_slot"]))
            else:
                self.links[int(l[0])] = (int(l[1]), int(l[2]), int(l[3]), int(l[4]))
        self.sub = sub
        self.bindings = bindings or {}      # subgraph input name -> ("link", key, slot) | ("value", v)
        self.parent = parent


def convert(ui: dict, object_info: dict) -> dict:
    subs = {s["id"]: s for s in ((ui.get("definitions") or {}).get("subgraphs") or [])}
    prompt: dict = {}
    setters: dict = {}
    for n in ui["nodes"]:
        if n.get("type") == "SetNode" and n.get("widgets_values"):
            setters[str(n["widgets_values"][0])] = n

    def resolve(scope: _Scope, link_id, depth=0):
        """Where a link's value comes from: ("link", key, slot) | ("value", v) | None."""
        if depth > 200:
            raise ConvertError("מעגל בחיבורי ה-workflow")
        if link_id is None or int(link_id) not in scope.links:
            return None
        oid, oslot, _, _ = scope.links[int(link_id)]
        if oid == SUB_IN:
            name = scope.sub["inputs"][oslot]["name"]
            return scope.bindings.get(name)
        return source(scope, oid, oslot, depth + 1)

    def source(scope: _Scope, nid: int, slot: int, depth=0):
        n = scope.nodes.get(nid)
        if n is None:
            return None
        t, mode = n.get("type"), n.get("mode", 0)
        if mode == 2:                       # muted: provides nothing
            return None
        if t == "Reroute":
            ins = n.get("inputs") or []
            return resolve(scope, ins[0].get("link"), depth) if ins else None
        if t == "PrimitiveNode":
            wv = n.get("widgets_values") or []
            return ("value", wv[0]) if wv else None
        if t == "GetNode":
            s = setters.get(str((n.get("widgets_values") or [""])[0]))
            if s is None:
                return None
            top = root
            ins = s.get("inputs") or []
            return resolve(top, ins[0].get("link"), depth) if ins else None
        if mode == 4:                       # bypassed: hand through the first input of the same type
            outs = n.get("outputs") or []
            otype = (outs[slot] or {}).get("type") if slot < len(outs) else None
            for i in n.get("inputs") or []:
                if i.get("link") is not None and (i.get("type") == otype or otype in (None, "*")):
                    return resolve(scope, i["link"], depth)
            return None
        if t in subs:
            outs = subs[t].get("outputs") or []
            if slot >= len(outs) or not outs[slot].get("linkIds"):
                return None
            inner = expand_instance(scope, n)
            return resolve(inner, outs[slot]["linkIds"][0], depth)
        emit(scope, n)
        return ("link", scope.prefix + str(nid), slot)

    instances: dict = {}

    def expand_instance(scope: _Scope, n: dict) -> _Scope:
        key = scope.prefix + str(n["id"])
        if key in instances:
            return instances[key]
        sub = subs[n["type"]]
        bindings = {}
        for i in n.get("inputs") or []:
            if i.get("link") is not None:
                r = resolve(scope, i["link"])
                if r is not None:
                    bindings[i["name"]] = r
        proxies = ((n.get("properties") or {}).get("proxyWidgets") or [])
        wv = n.get("widgets_values")
        overrides: dict = {}
        if isinstance(wv, list):
            for (pid, pname), v in zip(proxies, wv):
                if str(pid) == "-1":
                    bindings.setdefault(pname, ("value", v))
                else:
                    overrides.setdefault(int(pid), {})[pname] = v
        inner = _Scope(key + ":", sub.get("nodes") or [], sub.get("links") or [], sub, bindings, scope)
        inner.overrides = overrides
        instances[key] = inner
        for c in sub.get("nodes") or []:      # output nodes inside the subgraph run too
            if c.get("mode", 0) != 0:
                continue
            if c.get("type") in subs:
                expand_instance(inner, c)
            elif (object_info.get(c.get("type")) or {}).get("output_node"):
                emit(inner, c)
        return inner

    def emit(scope: _Scope, n: dict) -> None:
        key = scope.prefix + str(n["id"])
        if key in prompt:
            return
        t = n.get("type")
        info = object_info.get(t)
        if info is None:
            raise ConvertError(f"הצומת '{t}' לא מותקן ב-ComfyUI (חסר תוסף)")
        prompt[key] = None                   # placeholder against cycles
        inputs = map_widgets(info, n.get("widgets_values"))
        for name, v in (getattr(scope, "overrides", {}) or {}).get(int(n["id"]), {}).items():
            inputs[name] = v
        for i in n.get("inputs") or []:
            if i.get("link") is None:
                continue
            r = resolve(scope, i["link"])
            name = (i.get("widget") or {}).get("name") or i.get("name")
            if r is None:
                continue                     # unbound subgraph input: keep the widget's own value
            inputs[name] = [r[1], r[2]] if r[0] == "link" else r[1]
        fill_defaults(info, inputs)
        prompt[key] = {"class_type": t, "inputs": inputs,
                       "_meta": {"title": n.get("title") or info.get("display_name") or t}}

    root = _Scope("", ui["nodes"], ui.get("links") or [])
    for n in ui["nodes"]:
        t, mode = n.get("type"), n.get("mode", 0)
        if mode != 0 or t in VIRTUAL:
            continue
        if t in subs:
            expand_instance(root, n)
        elif (object_info.get(t) or {}).get("output_node"):
            emit(root, n)
    out = {k: v for k, v in prompt.items() if v is not None}
    if not any((object_info.get(v["class_type"]) or {}).get("output_node") for v in out.values()):
        raise ConvertError("ב-workflow אין צומת פלט (כמו Save Video)")
    return out
