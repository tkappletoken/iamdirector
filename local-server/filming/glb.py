"""glTF 2.0 二進位檔（.glb）的寫入與檢查（plan 3d-forma-blender_03503c A2／A4）。只用標準庫。

    build(parts)     [{"name", "color": "#rrggbb", "positions": [(x,y,z)…], "normals": [...], "indices": [...]}]
                     → bytes。一個零件一個 node＋mesh（一個 primitive）；同色共用一個材質
    inspect(data)    → {"nodes", "meshes", "materials", "triangles", "bounds": [[min], [max]]}；格式不對拋 GlbError
                     （檢查 header、兩個 chunk、4 位元組對齊、每個 accessor 都落在 bufferView 裡、
                      POSITION 的 min／max 跟實際資料一致、index 不超過頂點數）

座標照 glTF：y 朝上、公尺——跟 3D 預演同一套，不用換軸。顏色照 glTF 規定轉成線性（baseColorFactor）。
"""
import json
import math
import struct

MAGIC, VERSION = 0x46546C67, 2
JSON_T, BIN_T = 0x4E4F534A, 0x004E4942
FLOAT, USHORT, UINT = 5126, 5123, 5125
ARRAY_BUFFER, ELEMENT_ARRAY_BUFFER = 34962, 34963
GENERATOR = "iamdirector previs"


class GlbError(ValueError):
    pass


def srgb_to_linear(hexv):
    h = str(hexv or "#a7acb3").lstrip("#")
    if len(h) != 6:
        h = "a7acb3"
    out = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255
        out.append(round(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4, 6))
    return out + [1.0]


def _pad(b, fill):
    return b + fill * ((4 - len(b) % 4) % 4)


def build(parts, name="prop"):
    if not parts:
        raise GlbError("沒有零件")
    blob = bytearray()
    views, accs, meshes, nodes, mats, mat_of = [], [], [], [], [], {}

    def view(data, target):
        while len(blob) % 4:
            blob.append(0)
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(data), "target": target})
        blob.extend(data)
        return len(views) - 1

    for i, p in enumerate(parts):
        pos, nor, idx = p["positions"], p["normals"], p["indices"]
        if len(pos) != len(nor) or not idx or len(idx) % 3:
            raise GlbError("零件 %d 的頂點或三角形不完整" % i)
        mn = [min(v[k] for v in pos) for k in range(3)]
        mx = [max(v[k] for v in pos) for k in range(3)]
        a_pos = len(accs)
        accs.append({"bufferView": view(struct.pack("<%df" % (3 * len(pos)), *[c for v in pos for c in v]), ARRAY_BUFFER),
                     "componentType": FLOAT, "count": len(pos), "type": "VEC3",
                     "min": [struct.unpack("<f", struct.pack("<f", c))[0] for c in mn],
                     "max": [struct.unpack("<f", struct.pack("<f", c))[0] for c in mx]})
        accs.append({"bufferView": view(struct.pack("<%df" % (3 * len(nor)), *[c for v in nor for c in v]), ARRAY_BUFFER),
                     "componentType": FLOAT, "count": len(nor), "type": "VEC3"})
        ct, fmt = (USHORT, "H") if len(pos) < 65536 else (UINT, "I")
        accs.append({"bufferView": view(struct.pack("<%d%s" % (len(idx), fmt), *idx), ELEMENT_ARRAY_BUFFER),
                     "componentType": ct, "count": len(idx), "type": "SCALAR"})
        col = str(p.get("color") or "#a7acb3").lower()
        if col not in mat_of:
            mat_of[col] = len(mats)
            mats.append({"name": col, "pbrMetallicRoughness": {"baseColorFactor": srgb_to_linear(col), "metallicFactor": 0.0,
                                                               "roughnessFactor": 0.85}})
        meshes.append({"name": p.get("name") or "part%d" % i,
                       "primitives": [{"attributes": {"POSITION": a_pos, "NORMAL": a_pos + 1}, "indices": a_pos + 2,
                                       "material": mat_of[col], "mode": 4}]})
        nodes.append({"name": p.get("name") or "part%d" % i, "mesh": i})
    while len(blob) % 4:
        blob.append(0)
    doc = {"asset": {"version": "2.0", "generator": GENERATOR},
           "scene": 0, "scenes": [{"name": name, "nodes": list(range(len(nodes)))}],
           "nodes": nodes, "meshes": meshes, "materials": mats, "accessors": accs, "bufferViews": views,
           "buffers": [{"byteLength": len(blob)}]}
    js = _pad(json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), b" ")
    bn = bytes(blob)
    total = 12 + 8 + len(js) + 8 + len(bn)
    return (struct.pack("<III", MAGIC, VERSION, total) + struct.pack("<II", len(js), JSON_T) + js +
            struct.pack("<II", len(bn), BIN_T) + bn)


class Writer:
    """通用寫入器（A4 整個場景匯出用）：累積 bufferView／accessor，最後跟 JSON 一起打包。"""

    def __init__(self):
        self.blob = bytearray()
        self.views, self.accs = [], []

    def accessor(self, values, ctype, typ, target=None, minmax=False):
        n = SIZE[typ]
        fmt = CFMT[ctype]
        flat = [c for v in values for c in (v if n > 1 else (v,))]
        while len(self.blob) % 4:
            self.blob.append(0)
        data = struct.pack("<%d%s" % (len(flat), fmt), *flat)
        view = {"buffer": 0, "byteOffset": len(self.blob), "byteLength": len(data)}
        if target:
            view["target"] = target
        self.views.append(view)
        self.blob.extend(data)
        acc = {"bufferView": len(self.views) - 1, "componentType": ctype, "count": len(values), "type": typ}
        if minmax:
            rt = [struct.unpack("<f", struct.pack("<f", c))[0] for c in flat]
            acc["min"] = [min(rt[k::n]) for k in range(n)]
            acc["max"] = [max(rt[k::n]) for k in range(n)]
        self.accs.append(acc)
        return len(self.accs) - 1

    def pack(self, doc):
        while len(self.blob) % 4:
            self.blob.append(0)
        doc = dict(doc, accessors=self.accs, bufferViews=self.views, buffers=[{"byteLength": len(self.blob)}])
        js = _pad(json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), b" ")
        bn = bytes(self.blob)
        total = 12 + 8 + len(js) + 8 + len(bn)
        return (struct.pack("<III", MAGIC, VERSION, total) + struct.pack("<II", len(js), JSON_T) + js +
                struct.pack("<II", len(bn), BIN_T) + bn)


SIZE = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}
CSIZE = {FLOAT: 4, USHORT: 2, UINT: 4, 5121: 1}
CFMT = {FLOAT: "f", USHORT: "H", UINT: "I", 5121: "B"}


def inspect(data):
    if len(data) < 28:
        raise GlbError("檔案太短")
    magic, ver, total = struct.unpack_from("<III", data, 0)
    if magic != MAGIC or ver != VERSION:
        raise GlbError("不是 glTF 2.0 二進位檔")
    if total != len(data) or total % 4:
        raise GlbError("header 的長度 %d 跟實際 %d 不符或沒對齊" % (total, len(data)))
    jl, jt = struct.unpack_from("<II", data, 12)
    if jt != JSON_T or jl % 4 or 20 + jl > total:
        raise GlbError("第一個 chunk 要是 JSON 而且 4 位元組對齊")
    try:
        doc = json.loads(data[20:20 + jl].decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise GlbError("JSON chunk 讀不出來") from None
    bin_ = b""
    off = 20 + jl
    if off < total:
        bl, bt = struct.unpack_from("<II", data, off)
        if bt != BIN_T or bl % 4 or off + 8 + bl != total:
            raise GlbError("第二個 chunk 要是 BIN、對齊、而且剛好到檔尾")
        bin_ = data[off + 8:off + 8 + bl]
    if (doc.get("asset") or {}).get("version") != "2.0":
        raise GlbError("asset.version 要是 2.0")
    bufs = doc.get("buffers") or []
    if bufs and bufs[0].get("byteLength", 0) > len(bin_):
        raise GlbError("buffers[0] 比 BIN chunk 長")
    views = doc.get("bufferViews") or []
    for i, v in enumerate(views):
        if v.get("byteOffset", 0) + v["byteLength"] > len(bin_):
            raise GlbError("bufferViews[%d] 超出 BIN" % i)
    accs = doc.get("accessors") or []

    def read(ai):
        a = accs[ai]
        v = views[a["bufferView"]]
        n = SIZE[a["type"]] * a["count"]
        start = v.get("byteOffset", 0) + a.get("byteOffset", 0)
        if a.get("byteOffset", 0) + n * CSIZE[a["componentType"]] > v["byteLength"]:
            raise GlbError("accessors[%d] 超出它的 bufferView" % ai)
        return struct.unpack_from("<%d%s" % (n, CFMT[a["componentType"]]), bin_, start)

    tris, lo, hi = 0, [math.inf] * 3, [-math.inf] * 3
    for mi, m in enumerate(doc.get("meshes") or []):
        for pr in m["primitives"]:
            ap = pr["attributes"]["POSITION"]
            a = accs[ap]
            vals = read(ap)
            pts = [vals[k:k + 3] for k in range(0, len(vals), 3)]
            mn = [min(p[k] for p in pts) for k in range(3)]
            mx = [max(p[k] for p in pts) for k in range(3)]
            if a.get("min") is None or a.get("max") is None:
                raise GlbError("meshes[%d] 的 POSITION 沒有 min／max" % mi)
            if any(abs(x - y) > 1e-6 for x, y in zip(mn + mx, list(a["min"]) + list(a["max"]))):
                raise GlbError("meshes[%d] 的 POSITION min／max 跟資料不符" % mi)
            if "NORMAL" in pr["attributes"] and accs[pr["attributes"]["NORMAL"]]["count"] != a["count"]:
                raise GlbError("meshes[%d] 的 NORMAL 數量跟頂點不同" % mi)
            if "indices" in pr:
                ix = read(pr["indices"])
                if len(ix) % 3 or (ix and max(ix) >= a["count"]):
                    raise GlbError("meshes[%d] 的 indices 不是三角形或超過頂點數" % mi)
                tris += len(ix) // 3
            else:
                tris += a["count"] // 3
            lo = [min(x, y) for x, y in zip(lo, mn)]
            hi = [max(x, y) for x, y in zip(hi, mx)]
    nodes = doc.get("nodes") or []
    for ni, n in enumerate(nodes):
        if "mesh" in n and not 0 <= n["mesh"] < len(doc.get("meshes") or []):
            raise GlbError("nodes[%d] 指到不存在的 mesh" % ni)
        if "camera" in n and not 0 <= n["camera"] < len(doc.get("cameras") or []):
            raise GlbError("nodes[%d] 指到不存在的 camera" % ni)
        for c in n.get("children") or []:
            if not 0 <= c < len(nodes) or c == ni:
                raise GlbError("nodes[%d] 的 children 不合法" % ni)
    dur, chans = 0.0, 0
    for ai, an in enumerate(doc.get("animations") or []):
        for ch in an["channels"]:
            sm = an["samplers"][ch["sampler"]]
            t_in, t_out = accs[sm["input"]], accs[sm["output"]]
            if t_in["count"] != t_out["count"]:
                raise GlbError("animations[%d] 的時間與數值數量不同" % ai)
            if not 0 <= ch["target"]["node"] < len(nodes):
                raise GlbError("animations[%d] 指到不存在的 node" % ai)
            ts = read(sm["input"])
            if any(b < a for a, b in zip(ts, ts[1:])):
                raise GlbError("animations[%d] 的時間沒有遞增" % ai)
            dur = max(dur, ts[-1])
            chans += 1
            read(sm["output"])
    return {"nodes": len(nodes), "meshes": len(doc.get("meshes") or []),
            "materials": len(doc.get("materials") or []), "triangles": tris,
            "cameras": len(doc.get("cameras") or []), "channels": chans, "duration": round(dur, 4),
            "bounds": [[round(v, 4) for v in lo], [round(v, 4) for v in hi]] if tris else None}
