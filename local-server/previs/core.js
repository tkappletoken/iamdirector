/* 3D 預演的純邏輯（計畫 897779 P5a／P5b／P5c，2026-11-03）
 *
 * 這支**不 import three、不碰 DOM**：場景資料的形狀、關鍵幀內插、從 r2-02 運鏡欄位
 * 產生攝影機路徑、秒數對齊、分色指派、匯出尺寸與編碼候選。editor.js 只負責畫與操作。
 * tests/previs_behavior.mjs 直接 import 這支在 Node 裡跑。
 *
 * 單位：公尺、度、秒。y 朝上；角色預設面向 +z（朝著預設攝影機）。
 *
 * 影片研究的三條規矩（897779 overview）落在這裡的地方：
 *   ① 做減法     角色只有頭、上身、下身三塊（FIG），不給手腳。
 *   ② 分色標記   角色與綁了素材表的道具用 R3 的分色（KEY_HEX 那八色之一）；
 *                 場景元件一律中性灰，不搶標記色。方塊正面亮、背面暗（旋轉鏡頭看得出正反）。
 *   ③ 動作外觀分家 預演只交代位置、機位、時機；motionNote() 那段提示詞明講外觀照參考圖。
 */

export const VERSION = 1;
export const FPS = 24;
export const MAX_OBJS = 40;
export const MAX_KEYS = 200;
export const DUR_MIN = 2;          // 上游參考影片的下限（Seedance 系列 2–15 秒）
export const DUR_MAX = 15;

/* R3 的分色（KEY_COLORS）。這裡只放色碼與英文名，順序跟 R3 一樣；中文名由 R3 那側顯示。 */
export const KEY_HEX = ['#8b5cf6', '#22c55e', '#f97316', '#3b82f6', '#ef4444', '#eab308', '#ec4899', '#14b8a6'];
export const NEUTRAL = { floor: '#b9bdc3', wall: '#c9ccd1', box: '#a7acb3', cyl: '#a7acb3', ramp: '#a7acb3', prop: '#9ea3aa' };

/* 角色三塊，比例是身高的倍數（1.72 m 時：下身 0.83、上身 0.62、頭 0.25）。
 * 塊與塊之間留 1% 身高的縫，模型才讀得出「三塊」而不是一根柱子。 */
export const FIG = {
  lower: { w: 0.22, h: 0.48, d: 0.13 },
  upper: { w: 0.27, h: 0.36, d: 0.15 },
  head: { w: 0.14, h: 0.14, d: 0.14 },
  gap: 0.01,
};
export function figureParts(height) {
  const H = Math.max(0.3, Number(height) || 1.72);
  const g = FIG.gap * H;
  const lo = { w: FIG.lower.w * H, h: FIG.lower.h * H, d: FIG.lower.d * H };
  const up = { w: FIG.upper.w * H, h: FIG.upper.h * H, d: FIG.upper.d * H };
  const hd = { w: FIG.head.w * H, h: FIG.head.h * H, d: FIG.head.d * H };
  lo.y = lo.h / 2;
  up.y = lo.h + g + up.h / 2;
  hd.y = lo.h + g + up.h + g + hd.h / 2;
  return { lower: lo, upper: up, head: hd, top: hd.y + hd.h / 2 };
}

/* 道具：真實尺寸（公分，寬×高×深）。入門者挑一個就有正確的比例；選了之後尺寸可以改。 */
export const PROP_PRESETS = [
  ['chair', '椅子', [45, 90, 48]], ['table', '桌子', [120, 75, 70]], ['cafe', '咖啡桌', [70, 75, 70]],
  ['cup', '杯子', [8, 10, 8]], ['phone', '手機', [7, 15, 1]], ['bag', '包包', [32, 26, 12]],
  ['door', '門', [90, 210, 6]], ['sofa', '沙發', [200, 85, 90]], ['bed', '床', [150, 50, 200]],
  ['car', '汽車', [180, 145, 450]], ['bike', '腳踏車', [60, 105, 175]], ['umbrella', '傘', [100, 90, 100]],
  ['box', '紙箱', [40, 30, 30]],
];
export const SET_PIECES = { floor: [1200, 2, 1200], wall: [400, 300, 12], box: [100, 100, 100], cyl: [60, 100, 60], ramp: [200, 60, 200] };

/* 景別 → 畫面高度（公尺）與預設焦距；角度 → 機位高度與滾轉 */
const SIZE_FRAME = { ews: [14, 24], ws: [5, 28], ms: [1.7, 35], mcu: [0.95, 50], cu: [0.5, 85], ecu: [0.24, 100] };
const SPEED_K = { slow: 0.6, steady: 1, fast: 1.6 };
export const FOCALS = [18, 24, 28, 35, 50, 85, 135];
export const SENSOR_H = 24;            // 35mm 全片幅，焦距對 FOV 的換算基準

export const vfov = mm => 2 * Math.atan(SENSOR_H / 2 / Math.max(6, Number(mm) || 35)) * 180 / Math.PI;
export const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const num = (v, d) => (Number.isFinite(Number(v)) ? Number(v) : d);
const r3 = v => Math.round(v * 1000) / 1000;
const v3 = (a, d) => (Array.isArray(a) && a.length === 3 ? a.map((x, i) => r3(num(x, d[i]))) : d.slice());
export const snap = (t, fps) => Math.round(Number(t) * (fps || FPS)) / (fps || FPS);

let _n = 0;
export const newId = p => (p || 'o') + Date.now().toString(36).slice(-4) + (++_n).toString(36) + Math.random().toString(36).slice(2, 5);

/* ───────────────────────── 場景資料 ───────────────────────── */
/** obj: {id, kind, name, who, color, size:[w,h,d] 公尺（角色只用 size[1] 身高）, base:{p,r,s}, keys:[{t,p,r,s,e}]}
 *  cam: {base:{p, look, mm, roll}, keys:[{t,p,look,mm,roll}], move}
 *  scene: {v, dur, fps, aspect, objs, cam, model} */
export function makeObj(kind, opt) {
  const o = opt || {};
  const KIND = ['char', 'prop', 'floor', 'wall', 'box', 'cyl', 'ramp'];
  const k = KIND.includes(kind) ? kind : 'box';
  let size;
  if (k === 'char') size = [0.5, num(o.height, 1.72), 0.3];
  else if (k === 'prop') size = (o.cm || [40, 40, 40]).map(c => num(c, 40) / 100);
  else size = (o.cm || SET_PIECES[k]).map(c => num(c, 100) / 100);
  return {
    id: o.id || newId(k[0]), kind: k, name: o.name || '', who: o.who || '', preset: o.preset || '',
    color: o.color || (k === 'char' ? KEY_HEX[0] : NEUTRAL[k]),
    size,
    base: { p: v3(o.p, [0, 0, 0]), r: v3(o.r, [0, 0, 0]), s: [1, 1, 1] },
    keys: [],
  };
}

/** KV 讀回來的東西不可信（舊版、別的分頁寫壞的、手改的）：整理成可用的形狀，數量有上限。 */
export function normalize(raw, fallback) {
  const s = raw && typeof raw === 'object' ? raw : {};
  const fb = fallback || {};
  const objs = (Array.isArray(s.objs) ? s.objs : []).slice(0, MAX_OBJS).map(o => {
    if (!o || typeof o !== 'object') return null;
    const base = makeObj(o.kind, {});
    const out = Object.assign(base, {
      id: typeof o.id === 'string' && o.id ? o.id.slice(0, 24) : base.id,
      name: String(o.name || '').slice(0, 40), who: String(o.who || '').slice(0, 40), preset: String(o.preset || '').slice(0, 16),
      color: /^#[0-9a-f]{6}$/i.test(o.color || '') ? o.color.toLowerCase() : base.color,
      size: v3(o.size, base.size).map(x => clamp(x, 0.01, 60)),
    });
    const b = o.base || {};
    out.base = { p: v3(b.p, [0, 0, 0]), r: v3(b.r, [0, 0, 0]), s: v3(b.s, [1, 1, 1]).map(x => clamp(x, 0.05, 40)) };
    out.keys = normKeys(o.keys, k => ({ t: k.t, p: v3(k.p, out.base.p), r: v3(k.r, out.base.r), s: v3(k.s, out.base.s), e: ['io', 'in', 'out'].includes(k.e) ? k.e : 'lin' }));
    // 基本形狀組成的道具（A2，STUDIO_TEXT_PROPS）：只有帶了 parts 的才留這個鍵（舊場景存回去一字不差）
    const parts = out.kind === 'prop' ? normParts(o.parts) : null;
    if (parts) out.parts = parts;
    // 人偶姿勢（A8，STUDIO_PREVIS_POSE）：只有帶了 pose 的角色才留（舊場景存回去一字不差）；hip＝坐下時髖關節高度
    if (out.kind === 'char' && POSES.includes(o.pose)) {
      out.pose = o.pose;
      if (o.pose === 'sit' && typeof o.hip === 'number' && o.hip >= 0.05 && o.hip <= 3) out.hip = r3(o.hip);
      if (o.pose === 'sit' && typeof o.rest === 'number' && o.rest >= 0.05 && o.rest <= 3) out.rest = r3(o.rest);   // B1b：面前桌面的高度
      if (typeof o.sit_on === 'string' && o.sit_on) out.sit_on = o.sit_on.slice(0, 24);
      // 姿勢隨時間切換（C1，STUDIO_PREVIS_POSE_KEYS）：只有帶了 pose_keys 的角色才留（舊場景存回去一字不差）
      const pk = normPoseKeys(o.pose_keys);
      if (pk) out.pose_keys = pk;
      if (typeof o.look === 'string' && o.look) out.look = o.look.slice(0, 24);   // C3 視線（STUDIO_PREVIS_LOOK_AT）：只有帶了才留
    }
    // 手持道具（C2，STUDIO_PREVIS_HOLD）：只有帶了 hold 的道具才留（舊場景存回去一字不差）
    if (out.kind === 'prop' && o.hold && typeof o.hold.id === 'string' && o.hold.id) out.hold = { id: o.hold.id.slice(0, 24), hand: o.hold.hand === 'l' ? 'l' : 'r' };
    return out;
  }).filter(Boolean);
  if (objs.some(o => o.hold)) bakeHolds({ dur: clamp(num(s.dur, num(fb.dur, 5)), 1, 30), objs });
  const c = s.cam || {};
  const cb = c.base || {};
  const cam = {
    move: String(c.move || '').slice(0, 20),
    base: { p: v3(cb.p, [0, 1.55, 5]), look: v3(cb.look, [0, 1.2, 0]), mm: clamp(num(cb.mm, 35), 8, 300), roll: clamp(num(cb.roll, 0), -180, 180) },
  };
  // 運鏡疊加微調：只有動過的才留著（camAdjust 回 null＝沒有這個鍵，舊場景存回去一字不差）
  const adj = camAdjust(c.adjust);
  if (adj) cam.adjust = adj;
  cam.keys = normKeys(c.keys, k => ({ t: k.t, p: v3(k.p, cam.base.p), look: v3(k.look, cam.base.look),
                                      mm: clamp(num(k.mm, cam.base.mm), 8, 300), roll: clamp(num(k.roll, 0), -400, 400) }));
  return {
    v: VERSION,
    dur: clamp(num(s.dur, num(fb.dur, 5)), 1, 30),
    fps: FPS,
    aspect: /^\d{1,2}:\d{1,2}$/.test(s.aspect || '') ? s.aspect : (fb.aspect || '16:9'),
    objs, cam,
    // 主角身高：只有存過的才留著；沒有就不加這個鍵（舊場景存回去一字不差）
    ...(typeof s.subject_height === 'number' && s.subject_height >= 0.05 && s.subject_height <= 3 ? { subject_height: r3(s.subject_height) } : {}),
    // 燈光（A9）：只有帶了合法 preset 的才留著（舊場景存回去一字不差）
    ...(normLights(s.lights) ? { lights: normLights(s.lights) } : {}),
  };
}
/* ── 燈光預設（plan 3d-forma-blender A9；＝filming/lights.py，tests/test_previs_lights.py 對照） ── */
export const LIGHT_PRESETS = {
  day: [[['key', -35, 55, '#fff4e0', 3.0]], ['#bcd0ee', 0.6]],
  window: [[['key', -80, 20, '#fff1d6', 2.6]], ['#7f8796', 0.22]],
  night: [[['key', 30, 40, '#9fb4ff', 0.6]], ['#1c2438', 0.08]],
  three_point: [[['key', -45, 35, '#ffffff', 2.6], ['fill', 50, 15, '#ffffff', 0.8], ['back', 180, 45, '#ffffff', 1.8]], ['#9aa0aa', 0.15]],
  silhouette: [[['back', 180, 12, '#ffe6c2', 4.0]], ['#2a2a30', 0.03]],
};
export function normLights(l) {
  if (!l || typeof l !== 'object' || !Object.prototype.hasOwnProperty.call(LIGHT_PRESETS, l.preset)) return null;
  const out = { preset: l.preset };
  if (typeof l.az === 'number' && l.az >= -360 && l.az <= 360) out.az = l.az;
  if (typeof l.intensity === 'number' && l.intensity >= 0 && l.intensity <= 3) out.intensity = l.intensity;
  return out;
}
const lr6 = v => Math.round(v * 1e6) / 1e6 + 0;
/** {preset, az, intensity} → {lights: [{name, dir（從主體指向燈）, color, energy}], ambient: {color, energy}} */
export function resolveLights(spec) {
  const [ls, [ac, ae]] = LIGHT_PRESETS[spec.preset];
  const rot = spec.az || 0, k = spec.intensity != null ? spec.intensity : 1;
  return {
    lights: ls.map(([name, az, el, color, e]) => {
      const a = rad(az + rot), b = rad(el);
      return { name, dir: [lr6(Math.sin(a) * Math.cos(b)), lr6(Math.sin(b)), lr6(Math.cos(a) * Math.cos(b))], color, energy: lr6(e * k) };
    }),
    ambient: { color: ac, energy: lr6(ae * k) },
  };
}
/* 基本形狀道具的零件（＝filming/prop_shapes.normalize 的輸出：公尺、底部貼地）。不合法的零件丟掉，一個都不剩就回 null。 */
// capsule／torus（A3，STUDIO_PREVIS_PRIMS）照實際尺寸生成（shapeMesh），其他照單位形狀縮放。
// 編輯器一律收得下（場景裡有，才是伺服器開著時建的）；沒用到這兩種的場景 normalize 輸出不變
export const PART_SHAPES = ['box', 'cyl', 'cone', 'sphere', 'wedge', 'capsule', 'torus'];
export const SIZED_SHAPES = ['capsule', 'torus'];
const SHAPE_SEG = 24, SHAPE_CAP = 6, SHAPE_TUBE = 12;
/** capsule／torus 的網格（公尺，零件自己的座標系）：{pos, nor, idx}。＝filming/prop_shapes.py _capsule／_torus 逐頂點相同 */
export function shapeMesh(shape, size) {
  const pos = [], nor = [], idx = [];
  if (shape === 'capsule') {
    const rx = size[0] / 2, h = size[1], rz = size[2] / 2;
    const ry = Math.min(Math.min(rx, rz), h / 2), hl = h / 2 - ry;
    const rings = [];
    for (const [half, y0] of [[0, hl], [1, -hl]]) {
      for (let i = 0; i <= SHAPE_CAP; i++) {
        const phi = (half + i / SHAPE_CAP) * Math.PI / 2;
        rings.push([y0 + ry * Math.cos(phi), Math.sin(phi), Math.cos(phi)]);
      }
    }
    rings.forEach(([y, sr, cr]) => {
      for (let x = 0; x <= SHAPE_SEG; x++) {
        const th = x / SHAPE_SEG * 2 * Math.PI;
        pos.push([rx * sr * Math.sin(th), y, rz * sr * Math.cos(th)]);
        nor.push([sr * Math.sin(th), cr, sr * Math.cos(th)]);
      }
    });
    const w = SHAPE_SEG + 1;
    for (let r = 0; r < rings.length - 1; r++) {
      for (let x = 0; x < SHAPE_SEG; x++) {
        const a = r * w + x, b = (r + 1) * w + x, c = (r + 1) * w + x + 1, d = r * w + x + 1;
        if (r !== 0) idx.push(a, b, d);
        if (r !== rings.length - 2) idx.push(b, c, d);
      }
    }
  } else if (shape === 'torus') {
    const r = size[1] / 2, ax = size[0] / 2 - r, az = size[2] / 2 - r;
    for (let i = 0; i <= SHAPE_SEG; i++) {
      const u = i / SHAPE_SEG * 2 * Math.PI, su = Math.sin(u), cu = Math.cos(u);
      for (let j = 0; j <= SHAPE_TUBE; j++) {
        const v = j / SHAPE_TUBE * 2 * Math.PI, sv = Math.sin(v), cv = Math.cos(v);
        pos.push([(ax + r * cv) * su, r * sv, (az + r * cv) * cu]);
        nor.push([cv * su, sv, cv * cu]);
      }
    }
    const w = SHAPE_TUBE + 1;
    for (let i = 0; i < SHAPE_SEG; i++) {
      for (let j = 0; j < SHAPE_TUBE; j++) {
        const a = i * w + j, b = (i + 1) * w + j, c = (i + 1) * w + j + 1, d = i * w + j + 1;
        idx.push(a, b, d, b, c, d);
      }
    }
  }
  return { pos, nor, idx };
}
export const MAX_PARTS = 24;
export function normParts(list) {
  if (!Array.isArray(list)) return null;
  const out = list.slice(0, MAX_PARTS).filter(p => p && PART_SHAPES.includes(p.shape)).map(p => ({
    shape: p.shape,
    size: v3(p.size, [0.1, 0.1, 0.1]).map(x => clamp(x, 0.005, 60)),
    at: v3(p.at, [0, 0, 0]).map(x => clamp(x, -60, 60)),
    rot: v3(p.rot, [0, 0, 0]).map(x => clamp(x, -360, 360)),
    color: /^#[0-9a-f]{6}$/i.test(p.color || '') ? p.color.toLowerCase() : NEUTRAL.prop,
  }));
  return out.length ? out : null;
}

/* 桌子＝桌面＋四腳（plan 3d-forma-blender B1）：＝filming/furniture.py parts()，逐項相同（tests/test_previs_table_legs.py 用 Node 對照）。
 * 不是桌類回 null。坐在桌邊時腿伸進桌面下方不再算穿模；手伸進桌面照樣會報。 */
export const FURNITURE_PRESETS = ['table', 'cafe', 'chair'];   // B5：椅子＝椅面＋四腳＋椅背（椅面高 45 公分）
export function furnitureParts(preset, size) {
  if (!FURNITURE_PRESETS.includes(preset)) return null;
  const r = v => Math.round(v * 1e4) / 1e4 + 0;
  const box = (sz, at) => ({ shape: 'box', size: sz.map(r), at: at.map(r), rot: [0, 0, 0], color: NEUTRAL.prop });
  const [w, h, d] = size.map(Number);
  const legs = (lh, leg) => {
    const ix = Math.min(0.04, w * 0.1) + leg / 2, iz = Math.min(0.04, d * 0.1) + leg / 2;
    return [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([sx, sz]) => box([leg, lh, leg], [sx * (w / 2 - ix), lh / 2, sz * (d / 2 - iz)]));
  };
  const leg = Math.min(0.05, w * 0.2, d * 0.2);
  if (preset === 'chair') {
    const s = Math.min(0.45, h), t = Math.min(0.04, s * 0.3);
    const out = [box([w, t, d], [0, s - t / 2, 0])].concat(legs(s - t, leg));
    if (h - s > 0.01) { const bd = Math.min(0.04, d * 0.2); out.push(box([w, h - s, bd], [0, s + (h - s) / 2, -(d / 2 - bd / 2)])); }
    return out;
  }
  const t = Math.min(0.04, h * 0.3);
  return [box([w, t, d], [0, h - t / 2, 0])].concat(legs(h - t, leg));
}

function normPoseKeys(list) {
  if (!Array.isArray(list)) return null;
  const ks = list.filter(k => k && Number.isFinite(Number(k.t)) && POSES.includes(k.pose)).slice(0, 40).map(k => {
    const q = { t: r3(clamp(Number(k.t), 0, 30)), pose: k.pose };
    if (k.pose === 'sit' && typeof k.hip === 'number' && k.hip >= 0.05 && k.hip <= 3) q.hip = r3(k.hip);
    if (k.pose === 'sit' && typeof k.rest === 'number' && k.rest >= 0.05 && k.rest <= 3) q.rest = r3(k.rest);
    if (k.pose === 'sit' && k.lock === true) q.lock = true;     // C8 鎖腳（STUDIO_PREVIS_FOOT_LOCK）：只有帶了才留
    return q;
  }).sort((a, b) => a.t - b.t).filter((k, i, a) => i === 0 || k.t - a[i - 1].t > 1e-4);
  return ks.length >= 2 ? ks : null;
}
function normKeys(list, fix) {
  return (Array.isArray(list) ? list : []).filter(k => k && Number.isFinite(Number(k.t)))
    .slice(0, MAX_KEYS).map(k => fix(Object.assign({}, k, { t: r3(clamp(Number(k.t), 0, 30)) })))
    .sort((a, b) => a.t - b.t)
    .filter((k, i, a) => i === 0 || k.t - a[i - 1].t > 1e-4);
}

/* ───────────────────────── 內插 ───────────────────────── */
const lerp = (a, b, u) => a + (b - a) * u;
const ease = u => u * u * (3 - 2 * u);
/** Catmull-Rom（均勻）。四點 p0..p3，u ∈ [0,1] 在 p1→p2 之間。 */
function cr(p0, p1, p2, p3, u) {
  const u2 = u * u, u3 = u2 * u;
  return 0.5 * ((2 * p1) + (-p0 + p2) * u + (2 * p0 - 5 * p1 + 4 * p2 - p3) * u2 + (-p0 + 3 * p1 - 3 * p2 + p3) * u3);
}
/** 在 keys 裡找 t 落在哪一段。回 {i, u}：i 是前一個 key 的索引，u ∈ [0,1]。 */
export function segment(keys, t) {
  if (!keys.length) return null;
  if (t <= keys[0].t) return { i: 0, u: 0 };
  const L = keys.length - 1;
  if (t >= keys[L].t) return { i: L, u: 0 };
  let i = 0;
  while (i < L && keys[i + 1].t <= t) i++;
  const span = keys[i + 1].t - keys[i].t;
  return { i, u: span > 0 ? (t - keys[i].t) / span : 0 };
}
function splineV(keys, f, i, u) {
  const L = keys.length - 1;
  const P = j => keys[clamp(j, 0, L)][f];
  if (u === 0 || i >= L) return P(i).slice();
  const a = P(i - 1), b = P(i), c = P(i + 1), d = P(i + 2);
  return [0, 1, 2].map(k => cr(a[k], b[k], c[k], d[k], u));
}
const linV = (a, b, u) => [0, 1, 2].map(k => lerp(a[k], b[k], u));

/** 物件在 t 的姿態 {p, r, s}。沒有關鍵幀 → base。位置走 Catmull-Rom（彎道自然），旋轉縮放線性。 */
export function sampleObj(o, t) {
  const ks = o.keys || [];
  if (!ks.length) return { p: o.base.p.slice(), r: o.base.r.slice(), s: o.base.s.slice() };
  const g = segment(ks, t);
  const L = ks.length - 1;
  if (g.i >= L || g.u === 0) { const k = ks[g.i]; return { p: k.p.slice(), r: k.r.slice(), s: k.s.slice() }; }
  const e = ks[g.i + 1].e;     // in／out（A10）：沒用到的場景跟以前逐格相同
  const u = e === 'io' ? ease(g.u) : e === 'in' ? g.u * g.u : e === 'out' ? g.u * (2 - g.u) : g.u;
  return { p: splineV(ks, 'p', g.i, u), r: linV(ks[g.i].r, ks[g.i + 1].r, u), s: linV(ks[g.i].s, ks[g.i + 1].s, u) };
}
/** 攝影機在 t：{p, look, mm, roll} */
export function sampleCam(cam, t) {
  const ks = cam.keys || [];
  if (!ks.length) return { p: cam.base.p.slice(), look: cam.base.look.slice(), mm: cam.base.mm, roll: cam.base.roll || 0 };
  const g = segment(ks, t);
  const L = ks.length - 1;
  if (g.i >= L || g.u === 0) { const k = ks[g.i]; return { p: k.p.slice(), look: k.look.slice(), mm: k.mm, roll: k.roll || 0 }; }
  const a = ks[g.i], b = ks[g.i + 1];
  return { p: splineV(ks, 'p', g.i, g.u), look: splineV(ks, 'look', g.i, g.u), mm: lerp(a.mm, b.mm, g.u), roll: lerp(a.roll || 0, b.roll || 0, g.u) };
}

/* 跟拍（B3，伺服器 STUDIO_PREVIS_FOLLOW）：攝影機位置照原本的運鏡走，每一格把注視點對到被跟的角色（Blender 的 Track To）。
 * plan.follow＝角色 id，plan.follow_smooth（0–0.9）越大轉得越慢；每秒 6 格、最多 120 段。＝camera_path.follow_path，逐格相同。 */
export function followPath(cam, scene, plan, poseAim) {
  const o = scene.objs.find(x => x.id === plan.follow);
  const sm = plan.follow_smooth || 0;
  const aim = AIM[plan.size] || 0.8;
  const dur = scene.dur;
  const n = Math.max(2, Math.min(120, Math.round(dur * 6)));
  const out = [];
  let L = null;
  for (let i = 0; i <= n; i++) {
    const t = r3(dur * i / n);
    const c = sampleCam(cam, t);
    const st = sampleObj(o, t);
    const q = poseAim && o.pose ? poseAimPt(o, st, aim, t) : [st.p[0], o.size[1] * aim + st.p[1], st.p[2]];
    L = L === null ? q : [0, 1, 2].map(j => L[j] + (1 - sm) * (q[j] - L[j]));
    out.push({ t, p: c.p.map(r3), look: L.map(r3), mm: r3(c.mm), roll: r3(c.roll) });
  }
  return out;
}

/** 在 t 打一個關鍵幀（同一幀已經有就覆蓋）。
 *  沒有任何關鍵幀、又不是在 0 秒 → 先在 0 秒把「原本的位置」記成一幀，再記這一幀：
 *  入門者最直覺的「從原本那裡走到這裡」。回傳新的 keys（不改原陣列）。 */
export function upsertKey(keys, t, val, before, fps) {
  const tt = r3(snap(t, fps));
  const out = (keys || []).filter(k => Math.abs(k.t - tt) > 1e-4).map(k => Object.assign({}, k));
  if (!out.length && !(keys || []).length && tt > 0 && before) out.push(Object.assign({ t: 0 }, before));
  out.push(Object.assign({}, val, { t: tt }));
  return out.sort((a, b) => a.t - b.t).slice(0, MAX_KEYS);
}
export function moveKey(keys, from, to, dur, fps) {
  const tt = r3(clamp(snap(to, fps), 0, dur));
  const k = keys.find(x => Math.abs(x.t - from) < 1e-4);
  if (!k) return keys;
  if (keys.some(x => x !== k && Math.abs(x.t - tt) < 1e-4)) return keys;   // 不疊在另一幀上
  return keys.map(x => (x === k ? Object.assign({}, x, { t: tt }) : x)).sort((a, b) => a.t - b.t);
}
/** 總長改短時，超出的關鍵幀收到最後一刻（不刪：拉長回來還在原位比較好，但超出的時間看不到，所以夾住） */
export function fitKeys(keys, dur) {
  const out = [];
  (keys || []).forEach(k => {
    const t = Math.min(k.t, dur);
    const i = out.findIndex(x => Math.abs(x.t - t) < 1e-4);
    if (i >= 0) out[i] = Object.assign({}, k, { t }); else out.push(Object.assign({}, k, { t }));
  });
  return out.sort((a, b) => a.t - b.t);
}

/* ───────────────────────── 運鏡 → 攝影機路徑 ───────────────────────── */
const rad = d => d * Math.PI / 180;
/** 環繞 T、距離 d、方位角 az（0＝在 +z 那側正對）、高度 y 的位置 */
const around = (T, d, az, y) => [T[0] + d * Math.sin(rad(az)), y, T[2] + d * Math.cos(rad(az))];

/** 預設機位：景別決定距離與焦距，角度決定高度。T 是被攝主體的注視點。 */
/** 主角身高（scene.subject_height，公尺）→ 景別的縮放＝身高÷1.7。沒給或不合法＝1（跟以前逐格相同）。
 *  跟後端 camera_path.subject_scale 同一個規則（tests/test_previs_rig.py 逐格對照）。 */
export const REF_HEIGHT = 1.7;
export function subjectScale(scene) {
  const h = scene && scene.subject_height;
  return typeof h === 'number' && h >= 0.05 && h <= 3 ? h / REF_HEIGHT : 1;
}
export function framing(cam, T, scale, dMin) {      // dMin（E9 照人數拉寬）：攝影機至少退到這個距離；沒帶＝跟以前逐位相同
  const c = cam || {};
  const s = scale || 1;
  const [hFrame0, mm0] = SIZE_FRAME[c.size] || SIZE_FRAME.ms;
  const hFrame = hFrame0 * s;
  const mm = mm0;
  const half = rad(vfov(mm) / 2);
  const d = Math.max(clamp(hFrame / 2 / Math.tan(half), 0.6 * s, 60), dMin || 0);
  let y = T[1] + 0.15 * s, roll = 0, top = false;
  if (c.angle === 'high') y = T[1] + d * 0.55;
  else if (c.angle === 'low') y = Math.max(0.25 * s, T[1] - d * 0.35);
  else if (c.angle === 'top') { y = T[1] + d; top = true; }
  else if (c.angle === 'dutch') roll = 14;
  return { d, mm, y, roll, top };
}

/** 從 r2-02 的運鏡欄位產生一條攝影機路徑（關鍵幀）。
 *  ctx: {target:[x,y,z], dur, follow(t)→[x,y,z]|null}
 *  回 {keys, note}：note 是這個運鏡在積木預演裡做不到或做法不同時的一句說明（畫面上顯示）。 */
export function camPath(cam, ctx) {
  const c = cam || {};
  const T = (ctx && ctx.target) || [0, 1.2, 0];
  const dur = clamp(num(ctx && ctx.dur, 5), 0.5, 30);
  const k = SPEED_K[c.speed] || 1;
  // 位移量照主角身高縮放（ctx.scale，預設 1：每個常數乘 1 不變，跟以前逐格相同；角度類不縮）
  const s = (ctx && ctx.scale) || 1;
  const [c24, c04, c11, c22, c7, c26, c008, c005, c006, c004] = [2.4, 0.4, 1.1, 2.2, 7, 2.6, 0.08, 0.05, 0.06, 0.04].map(v => v * s);
  const f = framing(c, T, s, (ctx && ctx.dMin) || 0);
  // 研究（sHs0_iZJxHk）：終點留白時最後 1 秒會晃，所以運鏡在最後 1 秒前停穩、最後一秒靜止
  const moveEnd = dur > 2.5 ? dur - 1 : dur;
  const N = 8;
  const out = [];
  let note = '';
  const at = (u, pose) => out.push(Object.assign({ t: r3(u * moveEnd) }, pose));
  const pose = (p, look, mm, roll) => ({ p: p.map(r3), look: look.map(r3), mm: r3(mm), roll: r3(roll || 0) });
  const base = (az, d, y, look, mm, roll) => pose(f.top ? [T[0], y, T[2] + 0.01] : around(T, d, az, y), look || T, mm || f.mm, roll != null ? roll : f.roll);
  // 運鏡的緩動（A10，c.ease：io 預設／in／out／lin）；沒帶 ease 時就是原本的 io
  const EZ = { io: ease, in: u => u * u, out: u => u * (2 - u), lin: u => u }[c.ease] || ease;
  const sweep = fn => { for (let i = 0; i <= N; i++) { const u = i / N; at(u, fn(EZ(u), u)); } };
  const mv = c.move || 'static';
  switch (mv) {
    case 'dolly_in': sweep(e => base(0, f.d * (1 + 0.5 * k) * (1 - e) + f.d * e, f.y)); break;
    case 'dolly_out': sweep(e => base(0, f.d + f.d * 0.6 * k * e, f.y)); break;
    case 'zoom_in': sweep(e => base(0, f.d * 1.6, f.y, null, f.mm * (1 + 0.9 * k * e) / 1)); note = '變焦：機位不動，只改焦距'; break;
    case 'zoom_out': sweep(e => base(0, f.d, f.y, null, f.mm * (1 + 0.9 * k) / (1 + 0.9 * k * e))); note = '變焦：機位不動，只改焦距'; break;
    case 'orbit_l': sweep(e => base(-60 * k * e, f.d, f.y)); break;
    case 'orbit_r': sweep(e => base(60 * k * e, f.d, f.y)); break;
    case 'arc': sweep(e => base(-45 * k + 90 * k * e, f.d, f.y)); break;
    case 'orbit_360': sweep(e => base(360 * e, f.d, f.y)); note = '360 度環繞：旋轉鏡頭要有正反面參考圖（方塊背面是暗色）'; break;
    case 'crane_up': sweep(e => base(0, f.d, f.y + c24 * k * e, [T[0], T[1] + c04 * e, T[2]])); break;
    case 'crane_down': sweep(e => base(0, f.d, f.y + c24 * k * (1 - e), [T[0], T[1] + c04 * (1 - e), T[2]])); break;
    case 'tilt_up': sweep(e => base(0, f.d, f.y, [T[0], T[1] - c11 * k + c22 * k * e, T[2]])); break;
    case 'tilt_down': sweep(e => base(0, f.d, f.y, [T[0], T[1] + c11 * k - c22 * k * e, T[2]])); break;
    case 'drone_rise': sweep(e => base(0, f.d * (1 + 1.5 * e * k), f.y + c7 * k * e, [T[0], T[1] * (1 - e * 0.6), T[2]])); break;
    case 'pan_l': case 'pan_r': {
      const sg = mv === 'pan_l' ? -1 : 1;
      const P = around(T, f.d, 0, f.y);
      const L = Math.hypot(T[0] - P[0], T[2] - P[2]);
      sweep(e => { const a = rad(sg * 40 * k * (e - 0.5)); return pose(P, [P[0] + L * Math.sin(a), T[1], P[2] - L * Math.cos(a)], f.mm, f.roll); });
      break;
    }
    case 'truck_l': case 'truck_r': {
      const sg = mv === 'truck_l' ? -1 : 1;
      sweep(e => { const dx = sg * c26 * k * (e - 0.5); const P = around(T, f.d, 0, f.y); return pose([P[0] + dx, P[1], P[2]], [T[0] + dx, T[1], T[2]], f.mm, f.roll); });
      break;
    }
    case 'track': {
      const fol = ctx && typeof ctx.follow === 'function' ? ctx.follow : null;
      const moving = fol && Math.hypot(...[0, 1, 2].map(i => fol(dur)[i] - fol(0)[i])) > c005;
      if (moving) {
        // 跟著主體在每個時刻的位置走（線性取樣，不加緩入緩出：跟拍要跟得住）
        for (let i = 0; i <= N; i++) {
          const t = r3(dur * i / N);
          const q = fol(t);
          out.push(Object.assign({ t }, pose(around(q, f.d, 0, f.y - T[1] + q[1]), q, f.mm, f.roll)));
        }
      } else {
        sweep(e => { const dz = -c22 * k * e; const P = around(T, f.d, 0, f.y); return pose([P[0], P[1], P[2] + dz], [T[0], T[1], T[2] + dz], f.mm, f.roll); });
        note = '跟拍：主體還沒有移動的關鍵幀，先做成往前推；角色打好走位之後再按一次「產生」';
      }
      break;
    }
    case 'handheld': {
      // c.seed／c.shake（A10）：同一個 seed 逐格相同；沒帶時 seed 7、幅度 1（跟以前逐格相同）
      let seed = Number.isInteger(c.seed) && c.seed >= 1 && c.seed < 2147483647 ? c.seed : 7;
      const amt = typeof c.shake === 'number' && c.shake >= 0 && c.shake <= 3 ? c.shake : 1;
      const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647 - 0.5; };
      const M = Math.max(4, Math.round(dur * 3));
      for (let i = 0; i <= M; i++) {
        const P = around(T, f.d, 0, f.y);
        out.push(Object.assign({ t: r3(dur * i / M) }, pose([P[0] + rnd() * c008 * amt, P[1] + rnd() * c005 * amt, P[2] + rnd() * c005 * amt],
          [T[0] + rnd() * c006 * amt, T[1] + rnd() * c004 * amt, T[2]], f.mm, f.roll + rnd() * 1.6 * amt)));
      }
      break;
    }
    case 'dolly_zoom': sweep(e => { const d = f.d * (1.8 - 0.9 * e); return base(0, d, f.y, null, f.mm * d / (f.d * 1.8)); }); note = '滑動變焦：往前推的同時焦距變廣，主體大小不變、背景拉開'; break;
    case 'whip': {
      const P = around(T, f.d, 0, f.y);
      const L = f.d;
      const hold = Math.max(0, dur - 0.6);
      out.push(Object.assign({ t: 0 }, pose(P, T, f.mm, f.roll)));
      out.push(Object.assign({ t: r3(hold) }, pose(P, T, f.mm, f.roll)));
      const a = rad(75);
      out.push(Object.assign({ t: r3(dur) }, pose(P, [P[0] + L * Math.sin(a), T[1], P[2] - L * Math.cos(a)], f.mm, f.roll)));
      note = '甩鏡：最後 0.6 秒快速橫甩（積木預演只表現方向，動態模糊交給模型）';
      break;
    }
    case 'roll': sweep(e => base(0, f.d, f.y, null, null, f.roll + 28 * k * e)); break;
    case 'rack': at(0, base(0, f.d, f.y)); note = '移焦在積木預演裡看不出來：機位固定，對焦變化寫在提示詞'; break;
    default: at(0, base(0, f.d, f.y));
  }
  const keys = out.filter((x, i, a) => i === 0 || x.t - a[i - 1].t > 1e-4);
  const adj = camAdjust(c.adjust);
  return { keys: adj ? keys.map(k => adjustKey(k, adj)) : keys, note };
}

/** 運鏡疊加微調（M7-2「可以疊加微調」；介面留給 editor.js）：cam.adjust＝{d_scale, y_off, az_off, mm_scale, roll_off}。
 *  疊在運鏡算好的每一個關鍵幀上，以「攝影機看的那一點」為中心：方位轉 az_off 度、距離乘 d_scale、機位升 y_off 公尺、
 *  焦距乘 mm_scale、滾轉加 roll_off 度。每一種運鏡都吃（包括不經過 base() 的搖、移、跟拍、手持、甩鏡）。
 *  沒帶、或每一項都是不動的值 → null：路徑逐格跟以前完全相同（tests/previs_behavior.mjs 守著）。 */
const ADJUST = { d_scale: [1, 0.5, 2], y_off: [0, -3, 3], az_off: [0, -180, 180], mm_scale: [1, 0.5, 2], roll_off: [0, -45, 45] };
export function camAdjust(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const out = {};
  let moved = false;
  for (const [k, [d, lo, hi]] of Object.entries(ADJUST)) {
    out[k] = raw[k] == null ? d : clamp(num(raw[k], d), lo, hi);
    if (out[k] !== d) moved = true;
  }
  return moved ? out : null;
}
function adjustKey(k, a) {
  const L = k.look, v = [k.p[0] - L[0], k.p[1] - L[1], k.p[2] - L[2]];
  const r = rad(a.az_off), cs = Math.cos(r), sn = Math.sin(r);
  const x = (v[0] * cs + v[2] * sn) * a.d_scale, z = (v[2] * cs - v[0] * sn) * a.d_scale;
  return Object.assign({}, k, { p: [L[0] + x, L[1] + v[1] * a.d_scale + a.y_off, L[2] + z].map(r3),
                                 mm: r3(k.mm * a.mm_scale), roll: r3((k.roll || 0) + a.roll_off) });
}

/** 主體注視點：角色在 0 秒的位置平均；高度看景別（特寫對頭、中景對胸口、遠景對腰）。沒有角色看道具，再沒有看原點。 */
const AIM = { ecu: 0.93, cu: 0.92, mcu: 0.88, ms: 0.74, ws: 0.55, ews: 0.5 };
/* opts.poseAim（B2，伺服器 STUDIO_PREVIS_POSE_AIM／編輯器勾了姿勢）：有姿勢的角色從腳下往頭中心走 aim÷0.93，
 * 坐著、躺著照人偶實際的頭；沒有姿勢的角色、沒帶 opts 時跟以前逐格相同。＝camera_path.subject_target。 */
function poseAimPt(o, sm, aim, t) {        // ＝camera_path._pose_aim
  const hd = posedAt(o, t || 0).find(q => q.name === 'head').at;      // C1：有 pose_keys 時照 t 的姿勢
  const k = aim / 0.93;
  const v = [0, 1, 2].map(i => hd[i] * k * sm.s[i]);
  const M = eulerM(sm.r);
  return [0, 1, 2].map(i => M[i][0] * v[0] + M[i][1] * v[1] + M[i][2] * v[2] + sm.p[i]);
}
/* E8（伺服器 STUDIO_PREVIS_FRAME_GROUP → manifest previs_frame_group → ctx.frameGroup）＝camera_path.main_group：
 * 照 t 秒的地面位置把角色串成群（距離 ≤GROUP_LINK 算同一群），人最多的那一群是主要的，一樣多時取有最前面那個角色的。
 * → { main, away: [[角色, 跟主要那一群最近的距離]] }；只有一群時 main 就是原本的陣列。 */
export const GROUP_LINK = 5.0;
export function mainGroup(chars, t) {
  const pos = chars.map(o => sampleObj(o, t || 0).p);
  const gid = chars.map((_, i) => i);
  const root = i => { while (gid[i] !== i) i = gid[i]; return i; };
  const dist = (i, j) => Math.hypot(pos[i][0] - pos[j][0], pos[i][2] - pos[j][2]);
  for (let i = 0; i < chars.length; i++)
    for (let j = i + 1; j < chars.length; j++)
      if (dist(i, j) <= GROUP_LINK) gid[root(j)] = root(i);
  const groups = new Map();
  for (let i = 0; i < chars.length; i++) {
    const r = root(i);
    if (!groups.has(r)) groups.set(r, []);
    groups.get(r).push(i);
  }
  if (groups.size <= 1) return { main: chars, away: [] };
  let best = null;
  for (const g of groups.values())
    if (!best || g.length > best.length || (g.length === best.length && g[0] < best[0])) best = g;
  const away = [];
  chars.forEach((o, i) => { if (!best.includes(i)) away.push([o, Math.min(...best.map(j => dist(i, j)))]); });
  return { main: best.map(i => chars[i]), away };
}

/* E9（伺服器 STUDIO_PREVIS_FRAME_FIT → manifest previs_frame_fit → ctx.frameFit）＝camera_path.fit_dist／frame_fit：
 * 主要那一群每個人都要在畫面左右留邊：照攝影機第一格的方向逐人算「深度＋(左右偏移＋邊距)÷tan(水平半視角)」（俯視時用最遠距離，偏保守）。
 * frameFit → { dMin, note }：2 人以上、照景別的距離裝不下時往後退（最多 2 倍），退到 2 倍還不夠給提醒；不用退時 dMin＝0。 */
export const FIT_NOTE = '人太散，這個景別裝不下，建議用 ws 或分鏡';
const aspectRatio = aspect => {
  const m = /^(\d+(?:\.\d+)?):(\d+(?:\.\d+)?)$/.exec(String(aspect || '16:9'));
  return m && Number(m[1]) > 0 && Number(m[2]) > 0 ? Number(m[1]) / Number(m[2]) : 16 / 9;
};
export function viewDir(key) {                       // ＝camera_path.view_dir：第一格 → { look, u }，俯視時 u＝null
  const dx = key.p[0] - key.look[0], dz = key.p[2] - key.look[2];
  const n = Math.hypot(dx, dz);
  return { look: key.look, u: n > 0.05 ? [dx / n, dz / n] : null };
}
export function fitDist(group, T, mm, aspect, t, scale, u) {
  const tn = Math.tan(Math.atan(Math.tan(rad(vfov(mm) / 2)) * aspectRatio(aspect)));
  const m = 0.3 * (scale || 1);
  let need = 0;
  for (const o of group) {
    const p = sampleObj(o, t || 0).p;
    const vx = p[0] - T[0], vz = p[2] - T[2];
    if (!u) { const r = Math.hypot(vx, vz); need = Math.max(need, r + (r + m) / tn); }
    else need = Math.max(need, vx * u[0] + vz * u[1] + (Math.abs(vx * u[1] - vz * u[0]) + m) / tn);
  }
  return need;
}
export function frameFit(cam, T, group, aspect, scale, u) {
  if (group.length < 2) return { dMin: 0, note: '' };
  const f0 = framing(cam, T, scale);
  const need = fitDist(group, T, f0.mm, aspect, 0, scale, u);
  if (need <= f0.d) return { dMin: 0, note: '' };
  return { dMin: Math.min(need, 2 * f0.d), note: need > 2 * f0.d ? FIT_NOTE : '' };
}

export function subjectTarget(scene, t, size, opts) {
  const tt = t || 0;
  const aim = AIM[size] || 0.8;
  let pick = scene.objs.filter(o => o.kind === 'char');
  if (opts && opts.frameGroup && pick.length > 1) pick = mainGroup(pick, tt).main;     // E8：離群的角色不算進瞄準點
  const list = pick.length ? pick : scene.objs.filter(o => o.kind === 'prop');
  if (!list.length) return [0, 1.2, 0];
  const acc = [0, 0, 0];
  const poseAim = !!(opts && opts.poseAim);
  list.forEach(o => {
    const sm = sampleObj(o, tt), p = sm.p;
    if (poseAim && o.kind === 'char' && o.pose) {
      const q = poseAimPt(o, sm, aim, tt);
      for (let i = 0; i < 3; i++) acc[i] += q[i];
      return;
    }
    acc[0] += p[0]; acc[2] += p[2];
    acc[1] += o.kind === 'char' ? o.size[1] * aim + p[1] : o.size[1] * 0.6 + p[1];
  });
  return acc.map(v => r3(v / list.length));
}

/* ───────────────────────── 站位 → 導演控制的 blocking（場面調度） ─────────────────────────
 * filming/dir_controls 的 to_scene／scene_desc 反過來：預演裡人偶擺在哪、面向哪、走到哪 → 一鏡的 blocking
 * （[{name, at:{x, depth}, facing?, to?}]，同 dir_controls 的形狀與詞彙）。用 t 秒（預設 0）時的攝影機實際投影：
 *   左中右   人偶投到畫面上，橫向落在三分線哪一邊（取攝影機看向點的高度、夾在腳底到頭頂之間：特寫對頭、遠景對腰，
 *            只看左右；在攝影機後面或左右超出畫面的不寫，note offscreen:名字）
 *   前中後   比主體平面（攝影機看向點所在的那一層）近或遠幾個「主體平面的畫面高」：門檻取 dir_controls DEPTH_K
 *            （front 0.3、mid 0、back −0.6）兩兩的中點。攝影機看著誰，誰就在主體平面上：單獨一個角色會是 mid
 *   面向     人偶的 yaw（r[1]，度；正面 (sinθ, cosθ)，同 dir_controls._face）：離哪個方向最近就是哪個——
 *            camera／right／away／left（以攝影機的水平方向為準），或 20° 以內對準的另一個角色
 *   走到哪   有關鍵幀、最後位置換算出來的左中右或前中後跟起點不同 → to（只寫變了的那一軸）
 * action（做什麼）換算不出來，不寫。純函式；tests/test_previs_blocking.py 用 Python 的 to_scene 做來回對照。 */
export const BLOCK_XS = ['left', 'center', 'right'];
export const BLOCK_DEPTHS = ['front', 'mid', 'back'];
export const BLOCK_FACINGS = ['camera', 'left', 'right', 'away'];
export const BLOCK_MAX = 8;                      // ＝dir_controls.MAX_ACTORS
const BLOCK_NAME_MAX = 40;                       // ＝dir_controls.MAX_NAME
const BLOCK_TEXT_MAX = 120;                      // ＝dir_controls.MAX_TEXT
const BLOCK_FRONT = 0.15, BLOCK_BACK = -0.3;     // DEPTH_K 中點（× 主體平面的畫面高）
const BLOCK_FACE_TOL = 20;                       // 對準另一個角色的容許角度（度）
const FACE_AXIS = { camera: 0, right: 90, away: 180, left: -90 };
const sub3 = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const dot3 = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const unit3 = a => { const l = Math.hypot(a[0], a[1], a[2]) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };
const angDiff = (a, b) => { const d = ((a - b) % 360 + 540) % 360 - 180; return Math.abs(d); };

export function blockingOf(scene, t) {
  const s = scene || {};
  const tt = num(t, 0);
  const notes = [];
  const cam = sampleCam(s.cam || { base: { p: [0, 1.55, 5], look: [0, 1.2, 0], mm: 35 } }, tt);
  const fwd = unit3(sub3(cam.look, cam.p));
  const right = unit3([-fwd[2], 0, fwd[0]]);     // 水平的畫面右方（攝影機看 −z 時＝+x）
  const [aw, ah] = String(s.aspect || '16:9').split(':').map(Number);
  const halfV = Math.tan(rad(vfov(cam.mm) / 2)), halfH = halfV * ((aw > 0 && ah > 0) ? aw / ah : 16 / 9);
  const dLook = dot3(sub3(cam.look, cam.p), fwd);
  const fh = 2 * Math.max(0.05, dLook) * halfV;
  const fwdH = unit3([fwd[0], 0, fwd[2]]);
  const where = (o, p) => {                       // 人偶在 p（腳底）→ {x, depth} 或 null（看不到）
    const c = [p[0], clamp(cam.look[1], p[1], p[1] + o.size[1]), p[2]];
    const v = sub3(c, cam.p);
    const zc = dot3(v, fwd);
    if (zc <= 0.05) return null;
    const xs = dot3(v, right) / (zc * halfH);
    if (Math.abs(xs) > 1) return null;
    const dz = (dLook - zc) / fh;
    return { x: xs < -1 / 3 ? 'left' : xs > 1 / 3 ? 'right' : 'center',
             depth: dz >= BLOCK_FRONT ? 'front' : dz <= BLOCK_BACK ? 'back' : 'mid' };
  };
  const chars = (s.objs || []).filter(o => o && o.kind === 'char');
  const seen = new Set(), list = [];
  chars.forEach(o => {
    const name = String(o.who || o.name || '').replace(/\s+/g, ' ').trim().slice(0, BLOCK_NAME_MAX);
    if (!name) { notes.push('unnamed'); return; }
    if (seen.has(name)) { notes.push('duplicate:' + name); return; }
    seen.add(name);
    list.push({ o, name, p: sampleObj(o, tt).p, yaw: sampleObj(o, tt).r[1] });
  });
  const out = [];
  list.forEach(a => {
    if (out.length >= BLOCK_MAX) { notes.push('too_many:' + a.name); return; }
    const at = where(a.o, a.p);
    if (!at) { notes.push('offscreen:' + a.name); return; }
    const one = { name: a.name, at };
    // 面向：攝影機座標裡的角度（0＝朝攝影機、90＝朝畫面右），跟四個方向與其他角色比，取最近的
    const f = [Math.sin(rad(a.yaw)), 0, Math.cos(rad(a.yaw))];
    const phi = Math.atan2(dot3(f, right), -dot3(f, fwdH)) * 180 / Math.PI;
    let best = null;
    Object.entries(FACE_AXIS).forEach(([k, deg]) => { const e = angDiff(phi, deg); if (!best || e < best.e) best = { k, e }; });
    list.forEach(b => {
      if (b === a) return;
      const d = sub3(b.p, a.p);
      if (Math.hypot(d[0], d[2]) < 1e-6) return;
      const e = angDiff(a.yaw, Math.atan2(d[0], d[2]) * 180 / Math.PI);
      if (e <= BLOCK_FACE_TOL && e < best.e) best = { k: b.name, e };
    });
    one.facing = best.k;
    const ks = a.o.keys || [];
    if (ks.length > 1) {
      const end = where(a.o, ks[ks.length - 1].p);
      if (end) {
        const to = {};
        if (end.x !== at.x) to.x = end.x;
        if (end.depth !== at.depth) to.depth = end.depth;
        if (Object.keys(to).length) one.to = to;
      } else notes.push('offscreen_end:' + a.name);
    }
    out.push(one);
  });
  // 面向另一個角色、但那個角色沒寫進來（畫面外）→ 改成最近的方向，免得 blocking 不合法
  const names = new Set(out.map(b => b.name));
  out.forEach(b => {
    if (BLOCK_FACINGS.includes(b.facing) || names.has(b.facing)) return;
    const a = list.find(x => x.name === b.name);
    const phi = Math.atan2(dot3([Math.sin(rad(a.yaw)), 0, Math.cos(rad(a.yaw))], right), -dot3([Math.sin(rad(a.yaw)), 0, Math.cos(rad(a.yaw))], fwdH)) * 180 / Math.PI;
    b.facing = Object.entries(FACE_AXIS).sort((x, y) => angDiff(phi, x[1]) - angDiff(phi, y[1]))[0][0];
  });
  return { blocking: out, notes };
}

/** blocking 合不合法：規則同 filming/dir_controls.check 的 blocking 那一段（tests/test_previs_blocking.py 逐筆對照）。
 *  回 '' 或第一個不合法的原因。畫面端把站位寫回分鏡之前跑這個；不合法就不寫。 */
export function blockingCheck(list) {
  if (!Array.isArray(list) || list.length > BLOCK_MAX) return 'blocking 要是最多 ' + BLOCK_MAX + ' 個角色的清單';
  const txt = v => String(v).replace(/[\x00-\x1f\x7f]/g, ' ').replace(/\s+/g, ' ').trim();
  const names = new Set(list.filter(b => b && typeof b === 'object').map(b => (typeof b.name === 'string' ? txt(b.name) : '')));
  const mark = (m, w, needX) => {
    if (!m || typeof m !== 'object' || Array.isArray(m)) return w + ' 要是物件';
    if (Object.keys(m).some(k => !['x', 'depth'].includes(k))) return w + ' 只收 x、depth';
    if ((m.x != null || needX) && !BLOCK_XS.includes(m.x)) return w + '.x 只能是 ' + BLOCK_XS.join('／');
    if (m.depth != null && !BLOCK_DEPTHS.includes(m.depth)) return w + '.depth 只能是 ' + BLOCK_DEPTHS.join('／');
    if (m.x == null && m.depth == null) return w + ' 至少要有 x 或 depth';
    return '';
  };
  const seen = new Set();
  for (let i = 0; i < list.length; i++) {
    const b = list[i], w = 'blocking[' + i + ']';
    if (!b || typeof b !== 'object' || Array.isArray(b)) return w + ' 要是物件';
    if (Object.keys(b).some(k => !['name', 'at', 'facing', 'to', 'action'].includes(k))) return w + ' 有不認得的欄位';
    if (typeof b.name !== 'string') return w + '.name 要是字串';
    const name = txt(b.name);
    if (!name) return w + '.name 不能是空的';
    if (name.length > BLOCK_NAME_MAX) return w + '.name 最多 ' + BLOCK_NAME_MAX + ' 字';
    if (seen.has(name)) return w + '.name 重複：' + name;
    seen.add(name);
    const e = mark(b.at, w + '.at', true);
    if (e) return e;
    if (b.facing != null && b.facing !== '') {
      if (typeof b.facing !== 'string') return w + '.facing 要是字串';
      const fc = txt(b.facing);
      if (fc.length > BLOCK_NAME_MAX) return w + '.facing 最多 ' + BLOCK_NAME_MAX + ' 字';
      if (!BLOCK_FACINGS.includes(fc) && !names.has(fc)) return w + '.facing 只能是 ' + BLOCK_FACINGS.join('／') + ' 或另一個角色的名字';
      if (fc === name) return w + '.facing 不能面向自己';
    }
    if (b.to != null) { const e2 = mark(b.to, w + '.to', false); if (e2) return e2; }
    if (b.action != null) {
      if (typeof b.action !== 'string') return w + '.action 要是字串';
      if (txt(b.action).length > BLOCK_TEXT_MAX) return w + '.action 最多 ' + BLOCK_TEXT_MAX + ' 字';
    }
  }
  return '';
}

/** dir_controls 的形狀（{name, at:{x, depth}, facing, to:{x, depth}, action}）⇄ 分鏡 shot.dc.blocking 存的扁平形狀
 *  （{name, x, depth, facing, tox, todepth, action}；＝ui2 STUDIO-DIRCTL 與 local/studio_local.py 的 DC_BLOCK_KEYS／dc_desc）。空值不寫。 */
export function blockingFlat(list) {
  return (list || []).map(b => {
    const f = { name: b.name };
    if (b.at && b.at.x) f.x = b.at.x;
    if (b.at && b.at.depth) f.depth = b.at.depth;
    if (b.facing) f.facing = b.facing;
    if (b.to && b.to.x) f.tox = b.to.x;
    if (b.to && b.to.depth) f.todepth = b.to.depth;
    if (b.action) f.action = b.action;
    return f;
  });
}
export function blockingNested(rows) {
  return (rows || []).map(r => {
    const b = r && typeof r === 'object' ? r : {};
    const one = { name: b.name, at: {} };
    if (b.x) one.at.x = b.x;
    if (b.depth) one.at.depth = b.depth;
    if (b.facing) one.facing = b.facing;
    const to = {};
    if (b.tox) to.x = b.tox;
    if (b.todepth) to.depth = b.todepth;
    if (Object.keys(to).length) one.to = to;
    if (b.action) one.action = b.action;
    return one;
  });
}

/** 站位寫回一鏡（扁平形狀）：同名角色換掉 x／depth／facing／tox／todepth（預演沒有走位就拿掉舊的 tox／todepth），留著 action；
 *  新角色加在後面；原本有、預演裡沒有的原樣留著。不改傳進來的。 */
export function mergeBlocking(prev, next) {
  const old = Array.isArray(prev) ? prev.filter(b => b && typeof b === 'object') : [];
  const nx = Array.isArray(next) ? next : [];
  const out = old.map(b => {
    const n = nx.find(x => x.name === b.name);
    if (!n) return Object.assign({}, b);
    const m = Object.assign({}, n);
    delete m.action;
    if (b.action) m.action = b.action;
    return m;
  });
  nx.forEach(n => { if (!old.some(b => b.name === n.name)) out.push(Object.assign({}, n)); });
  return out;
}

/* ───────────────────────── 秒數 ───────────────────────── */
/** 預演總長＝送件長度。帶參考影片時送件的 seconds 就是這支片的長度（上游要正數，2026-11-03 n12 ③）：
 *  align(n) 是核心的 __ALIGN_SECONDS__(model, n)，回 {seconds, max}。
 *  回 {dur, note}；再夾在上游參考影片收的 2–15 秒之內。 */
export function alignDur(want, align) {
  const w = clamp(num(want, 5), 0.5, 30);
  let a = {};
  try { a = (typeof align === 'function' && align(w)) || {}; } catch (e) { a = {}; }
  let dur = a.seconds != null ? Number(a.seconds) : (a.max != null ? Number(a.max) : Math.ceil(w));
  let note = '';
  if (a.seconds == null && a.max != null) note = '這個模型最長 ' + a.max + ' 秒';
  else if (Math.abs(dur - w) > 1e-6) note = '對齊這個模型收的秒數：' + r3(w) + ' → ' + dur;
  if (dur > DUR_MAX) { dur = DUR_MAX; note = '參考影片最長 ' + DUR_MAX + ' 秒'; }
  if (dur < DUR_MIN) { dur = DUR_MIN; note = '參考影片最短 ' + DUR_MIN + ' 秒'; }
  return { dur, note };
}

/* ───────────────────────── 分色 ───────────────────────── */
/** 角色（或綁了素材表的道具）用什麼顏色：分色對照裡已經有他 → 那一色；
 *  沒有 → 第一個「沒被別人用、也沒撞到參考圖主色」的顏色。clash(hex) → 撞到的清單。 */
export function pickColor(who, keys, clash, taken) {
  const list = (keys || []).filter(k => k && k.c);
  const mine = who && list.find(k => k.who === who);
  if (mine) return mine.c.toLowerCase();
  const used = new Set(list.filter(k => k.who && k.who !== who).map(k => k.c.toLowerCase()).concat(taken || []));
  const ok = KEY_HEX.filter(c => !used.has(c));
  const clean = ok.find(c => !(typeof clash === 'function' && (clash(c) || []).length));
  return clean || ok[0] || KEY_HEX[0];
}
/** 場景裡綁了素材表的物件 → 分色對照要補的條目，以及衝突（同一色被兩個人用、同一人兩個顏色）。
 *  回 {keys（合併後）, added:[{c, who}], conflicts:[文字]} */
export function mergeKeys(keys, objs) {
  const out = (keys || []).filter(k => k && k.c).map(k => ({ c: k.c.toLowerCase(), who: k.who || '' }));
  const added = [], conflicts = [];
  (objs || []).filter(o => o.who && (o.kind === 'char' || o.kind === 'prop')).forEach(o => {
    const c = o.color.toLowerCase();
    const same = out.find(k => k.who === o.who);
    if (same) { if (same.c !== c) conflicts.push(o.who + ' 在分色對照是另一個顏色'); return; }
    const owner = out.find(k => k.c === c && k.who && k.who !== o.who);
    if (owner) { conflicts.push(o.who + ' 跟 ' + owner.who + ' 用了同一色'); return; }
    const blank = out.find(k => k.c === c && !k.who);
    if (blank) blank.who = o.who; else out.push({ c, who: o.who });
    added.push({ c, who: o.who });
  });
  return { keys: out, added, conflicts };
}

/** 附在動作來源後面的那段提示詞（英文）。顏色↔人的對照由 R3 的 colorNote 組，這裡只講積木預演本身怎麼讀。 */
export function motionNote(scene) {
  const chars = (scene.objs || []).filter(o => o.kind === 'char').length;
  const parts = ['The motion source is a 3D blockout previs'];
  if (chars) parts.push('each coloured figure is three blocks (head, torso, legs) standing in for one character, the bright face of each block is its front and the dark face its back');
  parts.push('grey shapes are only set dressing and scale reference, replace them with the real location');
  parts.push('do not render blocks, grid or flat colours');
  return parts.join('; ') + '.';
}

/* ───────────────────────── 匯出 ───────────────────────── */
/** 比例 → 匯出尺寸（偶數、長邊 1280 上下；H.264 Main 4.0 收得下）。 */
export function exportSize(aspect) {
  const m = String(aspect || '16:9').match(/^(\d+):(\d+)$/);
  const a = m ? Number(m[1]) / Number(m[2]) : 16 / 9;
  const ev = x => Math.max(2, Math.round(x / 2) * 2);
  if (a >= 1) { const w = a >= 2 ? 1680 : a > 1.5 ? 1280 : 960; return { w, h: ev(w / a) }; }
  const h = a <= 0.5 ? 1680 : a < 0.67 ? 1280 : 960;
  return { w: ev(h * a), h };
}
export const frameCount = (dur, fps) => Math.max(1, Math.round(clamp(num(dur, 5), 0.1, 30) * (fps || FPS)));
/** WebCodecs 試的順序：High → Main → Baseline，都是 level 4.0（1280×720／720×1280 30fps 都在範圍內） */
export const AVC_CANDIDATES = ['avc1.640028', 'avc1.4d0028', 'avc1.42e028', 'avc1.42001f'];
export const bitrateFor = (w, h) => Math.round(clamp(w * h * FPS * 0.12, 1.5e6, 8e6));
export const MAX_UPLOAD = 20 * 1024 * 1024;   // 上游參考影片上限（跟 R3 動作來源一致）

export const fmtT = t => { const s = Math.max(0, Number(t) || 0); return s.toFixed(2).padStart(5, '0') + 's'; };
export const sceneBytes = s => new TextEncoder().encode(JSON.stringify(s)).length;

/* ───────────────────────── 碰撞與出畫（A1，STUDIO_PREVIS_CLEARANCE） ─────────────────────────
 * ＝filming/clearance.py check()，逐格相同（tests/test_previs_clearance.py 用 Node 對照）。
 * 每件物件在每個取樣時間組成直立稜柱：xz 凸包＋一段高度；角色拆成 figureParts 三塊。
 * 場景的 cam 要已經有路徑（編輯器裡的場景都有）；只帶 plan 的場景由後端先算路徑。 */
export const CLEAR_STEP = 1 / 12;
export const CLEAR_TOL = 0.02;
export const OCCL_MIN = 2;          // 遮擋（C4）：連續幾個取樣被擋才報（＝clearance.OCCL_MIN）
const CLEAR_PASS = ['floor', 'ramp'];
const CLEAR_SET = ['wall', 'box', 'cyl'];
const CLEAR_KIND = { wall: '牆', box: '方塊', cyl: '圓柱', prop: '道具', char: '角色' };
const jr = x => Math.floor(x + 0.5);
const r6 = x => Math.round(x * 1e6) / 1e6;

function eulerM(r) {
  const [a, b, c] = r.map(rad);
  const ca = Math.cos(a), sa = Math.sin(a), cb = Math.cos(b), sb = Math.sin(b), cc = Math.cos(c), sc = Math.sin(c);
  return [[cb * cc, -cb * sc, sb],
          [ca * sc + sa * sb * cc, ca * cc - sa * sb * sc, -sa * cb],
          [sa * sc - ca * sb * cc, sa * cc + ca * sb * sc, ca * cb]];
}
function hull2(pts) {
  const seen = new Set();
  const ps = [];
  for (const [x, z] of pts) { const q = [r6(x) + 0, r6(z) + 0]; const k = q.join(','); if (!seen.has(k)) { seen.add(k); ps.push(q); } }
  ps.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  if (ps.length <= 2) return ps;
  const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  const lo = [], hi = [];
  for (const p of ps) { while (lo.length >= 2 && cross(lo[lo.length - 2], lo[lo.length - 1], p) <= 0) lo.pop(); lo.push(p); }
  for (const p of ps.slice().reverse()) { while (hi.length >= 2 && cross(hi[hi.length - 2], hi[hi.length - 1], p) <= 0) hi.pop(); hi.push(p); }
  return lo.slice(0, -1).concat(hi.slice(0, -1));
}
const partBox = q => [q.size[0] / 2, q.size[1] / 2, q.size[2] / 2, q.at.slice(), (q.rot || [0, 0, 0]).some(v => v) ? q.rot.slice() : null];
function clearBoxes(o, t) {
  const [w, h, d] = o.size;
  if (o.kind === 'char' && o.pose) return posedAt(o, t || 0).map(partBox);      // A8：11 塊（C1：有 pose_keys 時照 t 的姿勢）
  if (o.kind === 'prop' && o.parts) return o.parts.map(partBox);                          // A2：照零件
  if (o.kind === 'char') {
    const f = figureParts(h);
    return [f.lower, f.upper, f.head].map(b => [b.w / 2, b.h / 2, b.d / 2, [0, b.y, 0], null]);
  }
  return [[w / 2, h / 2, d / 2, [0, h / 2, 0], null]];
}
function prism(box, pose) {
  const [hw, hh, hd, [cx, cy, cz], lr] = box;
  const s = pose.s, p = pose.p;
  if (lr === null && pose.r[0] === 0 && pose.r[2] === 0) {          // 只轉 y 軸：四個角就是凸包
    const b = rad(pose.r[1]), c = Math.cos(b), n = Math.sin(b);
    const poly = [[-hw, -hd], [hw, -hd], [hw, hd], [-hw, hd]].map(([dx, dz]) => {
      const vx = (cx + dx) * s[0], vz = (cz + dz) * s[2];
      return [c * vx + n * vz + p[0], -n * vx + c * vz + p[2]];
    });
    const xs = poly.map(q => q[0]), zs = poly.map(q => q[1]);
    return { poly, y: [p[1] + (cy - hh) * s[1], p[1] + (cy + hh) * s[1]],
             bb: [Math.min(...xs), Math.max(...xs), Math.min(...zs), Math.max(...zs)], box, pose, rot: false };
  }
  const R = eulerM(pose.r);
  const L = lr ? eulerM(lr) : null;
  const xz = [], ys = [];
  for (const dx of [-hw, hw]) for (const dy of [-hh, hh]) for (const dz of [-hd, hd]) {
    const q = L ? [0, 1, 2].map(i => L[i][0] * dx + L[i][1] * dy + L[i][2] * dz) : [dx, dy, dz];
    const v = [(cx + q[0]) * s[0], (cy + q[1]) * s[1], (cz + q[2]) * s[2]];
    const w = [0, 1, 2].map(i => R[i][0] * v[0] + R[i][1] * v[1] + R[i][2] * v[2] + p[i]);
    xz.push([w[0], w[2]]); ys.push(w[1]);
  }
  const poly = hull2(xz);
  const xs = poly.map(q => q[0]), zs = poly.map(q => q[1]);
  return { poly, y: [Math.min(...ys), Math.max(...ys)], bb: [Math.min(...xs), Math.max(...xs), Math.min(...zs), Math.max(...zs)], box, pose, rot: true };
}
/* C9（STUDIO_PREVIS_OBB／編輯器 #pvObb）：有轉角的零件用 3D 有向方盒算重疊。＝clearance._obb／_sat3 */
function obb3(pr) {
  if (!pr.obb) {
    const [hw, hh, hd, c, lr] = pr.box, { s, p, r } = pr.pose;
    const R = eulerM(r);
    let M = R;
    if (lr) { const L = eulerM(lr); M = [0, 1, 2].map(i => [0, 1, 2].map(j => R[i][0] * L[0][j] + R[i][1] * L[1][j] + R[i][2] * L[2][j])); }
    const v = [0, 1, 2].map(i => c[i] * s[i]);
    const C = [0, 1, 2].map(i => R[i][0] * v[0] + R[i][1] * v[1] + R[i][2] * v[2] + p[i]);
    pr.obb = [C, [0, 1, 2].map(j => [M[0][j], M[1][j], M[2][j]]), [hw * s[0], hh * s[1], hd * s[2]]];
  }
  return pr.obb;
}
function sat3([ca, aa, ha], [cb, ab, hb]) {
  const d = [0, 1, 2].map(i => cb[i] - ca[i]);
  const axes = aa.concat(ab);
  for (const x of aa) for (const y of ab) axes.push([x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]);
  let best = Infinity;
  for (let L of axes) {
    const n = Math.sqrt(L[0] * L[0] + L[1] * L[1] + L[2] * L[2]);
    if (n < 1e-9) continue;
    L = [L[0] / n, L[1] / n, L[2] / n];
    let ra = 0, rb = 0;
    for (let i = 0; i < 3; i++) {
      ra += ha[i] * Math.abs(aa[i][0] * L[0] + aa[i][1] * L[1] + aa[i][2] * L[2]);
      rb += hb[i] * Math.abs(ab[i][0] * L[0] + ab[i][1] * L[1] + ab[i][2] * L[2]);
    }
    const ov = ra + rb - Math.abs(d[0] * L[0] + d[1] * L[1] + d[2] * L[2]);
    if (ov <= 0) return 0;
    best = Math.min(best, ov);
  }
  return best === Infinity ? 0 : best;
}
function sat2(a, b) {
  let depth = Infinity;
  for (const poly of [a, b]) {
    const n = poly.length;
    for (let i = 0; i < n; i++) {
      const [x1, z1] = poly[i], [x2, z2] = poly[(i + 1) % n];
      let ax = z1 - z2, az = x2 - x1;
      const ln = Math.hypot(ax, az);
      if (ln < 1e-12) continue;
      ax /= ln; az /= ln;
      const pa = a.map(([x, z]) => x * ax + z * az), pb = b.map(([x, z]) => x * ax + z * az);
      const ov = Math.min(Math.max(...pa), Math.max(...pb)) - Math.max(Math.min(...pa), Math.min(...pb));
      if (ov <= 0) return 0;
      depth = Math.min(depth, ov);
    }
  }
  return depth === Infinity ? 0 : depth;
}
const clearUnion = P => [Math.min(...P.map(q => q.bb[0])), Math.max(...P.map(q => q.bb[1])),
                         Math.min(...P.map(q => q.bb[2])), Math.max(...P.map(q => q.bb[3]))];
const clearShape = (o, pose, t) => { const P = clearBoxes(o, t).map(b => prism(b, pose)); return [P, clearUnion(P)]; };
function clearDepth([A, ua], [B, ub], obb) {
  if (ua[1] <= ub[0] || ub[1] <= ua[0] || ua[3] <= ub[2] || ub[3] <= ua[2]) return 0;
  let best = 0;
  for (const a of A) for (const b of B) {
    if (a.bb[1] <= b.bb[0] || b.bb[1] <= a.bb[0] || a.bb[3] <= b.bb[2] || b.bb[3] <= a.bb[2]) continue;
    const dy = Math.min(a.y[1], b.y[1]) - Math.max(a.y[0], b.y[0]);
    if (dy <= 0) continue;
    best = Math.max(best, obb && (a.rot || b.rot) ? sat3(obb3(a), obb3(b)) : Math.min(dy, sat2(a.poly, b.poly)));
  }
  return best;
}
/* 遮擋（C4）：線段 a→a+d 穿過稜柱的那一段 [t0, t1]（＝clearance._clip，Cyrus-Beck）；起點在稜柱裡面不算 */
function clip3(a, d, pr) {
  const [y0, y1] = pr.y;
  let t0, t1;
  if (Math.abs(d[1]) < 1e-12) {
    if (!(y0 < a[1] && a[1] < y1)) return null;
    t0 = 0; t1 = 1;
  } else {
    const u = (y0 - a[1]) / d[1], v = (y1 - a[1]) / d[1];
    t0 = Math.max(0, Math.min(u, v)); t1 = Math.min(1, Math.max(u, v));
  }
  const poly = pr.poly, n = poly.length;
  if (n < 3) return null;
  let area = 0;
  for (let i = 0; i < n; i++) area += poly[i][0] * poly[(i + 1) % n][1] - poly[(i + 1) % n][0] * poly[i][1];
  const sg = area > 0 ? 1 : -1;
  let inside = y0 < a[1] && a[1] < y1;
  for (let i = 0; i < n; i++) {
    const [x1, z1] = poly[i], [x2, z2] = poly[(i + 1) % n];
    const ex = x2 - x1, ez = z2 - z1;
    const f0 = sg * (ex * (a[2] - z1) - ez * (a[0] - x1)), f1 = sg * (ex * d[2] - ez * d[0]);
    if (f0 <= 0) inside = false;
    if (Math.abs(f1) < 1e-12) { if (f0 < 0) return null; }
    else if (f1 > 0) t0 = Math.max(t0, -f0 / f1);
    else t1 = Math.min(t1, -f0 / f1);
  }
  if (inside || t1 <= t0) return null;
  return [t0, t1];
}
function segBB(a, d, bb) {                         // ＝clearance._seg_bb：xz 上線段碰不碰得到外框（先剔掉不可能的）
  let t0 = 0, t1 = 1;
  for (const [p0, dd, lo, hi] of [[a[0], d[0], bb[0], bb[1]], [a[2], d[2], bb[2], bb[3]]]) {
    if (Math.abs(dd) < 1e-12) { if (p0 < lo || p0 > hi) return false; continue; }
    let u = (lo - p0) / dd, v = (hi - p0) / dd;
    if (u > v) [u, v] = [v, u];
    t0 = Math.max(t0, u); t1 = Math.min(t1, v);
    if (t1 < t0) return false;
  }
  return true;
}
function occluder(c, q, me, objs, cur) {          // ＝clearance._blocker：離攝影機最近、穿過超過 CLEAR_TOL 的那件
  const a = c.p, d = [q[0] - a[0], q[1] - a[1], q[2] - a[2]];
  const ln = Math.sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]);
  const ylo = Math.min(a[1], q[1]), yhi = Math.max(a[1], q[1]);
  const x0 = Math.min(a[0], q[0]), x1 = Math.max(a[0], q[0]), z0 = Math.min(a[2], q[2]), z1 = Math.max(a[2], q[2]);
  let best = Infinity, who = null;
  for (const o of objs) {
    if (o.id === me) continue;
    const [P, u] = cur[o.id];
    if (u[1] < x0 || x1 < u[0] || u[3] < z0 || z1 < u[2] || !segBB(a, d, u)) continue;
    for (const pr of P) {
      if (pr.y[1] < ylo || pr.y[0] > yhi || !segBB(a, d, pr.bb)) continue;
      const seg = clip3(a, d, pr);
      if (seg && (seg[1] - seg[0]) * ln > CLEAR_TOL && seg[0] < best) { best = seg[0]; who = o.id; }
    }
  }
  return who;
}
export function projectPt(c, q, aspect) {          // ＝camera_rigs.project：世界座標 → 畫面 −1..1，在攝影機後面回 null
  const f = unit3(sub3(c.look, c.p));
  const rl = Math.hypot(-f[2], f[0]) || 1;
  const r = [-f[2] / rl, 0, f[0] / rl];
  const u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]];
  const d = sub3(q, c.p);
  const z = dot3(d, f);
  if (z <= 1e-6) return null;
  let x = dot3(d, r) / z, y = dot3(d, u) / z;
  const ro = rad(c.roll || 0);
  [x, y] = [x * Math.cos(ro) + y * Math.sin(ro), -x * Math.sin(ro) + y * Math.cos(ro)];
  const tv = Math.tan(rad(vfov(c.mm)) / 2);
  const m = /^(\d+):(\d+)$/.exec(String(aspect || '16:9'));
  const asp = m && Number(m[2]) ? Number(m[1]) / Number(m[2]) : 16 / 9;
  return [x / (tv * asp), y / tv];
}
const clearRank = o => (o.kind === 'char' ? 0 : o.kind === 'prop' ? 1 : 2);
function clearLabel(o) {
  const pr = PROP_PRESETS.find(p => p[0] === o.preset);
  return o.name || o.who || (pr && pr[1]) || CLEAR_KIND[o.kind] || o.id;
}
export function clearMessage(it) {
  const a = jr(it.from * 10) / 10, b = jr(it.to * 10) / 10;
  const span = b > a ? `${a.toFixed(1)}–${b.toFixed(1)} 秒` : `${a.toFixed(1)} 秒`;
  if (it.kind === 'off_frame') return `「${it.a_name}」在 ${span} 不在畫面裡`;
  if (it.kind === 'ui_zone') return `「${it.a_name}」在 ${span} 臉落在${it.b_name}，直式平台會蓋住`;
  if (it.kind === 'occluded') return `「${it.a_name}」在 ${span} 被「${it.b_name}」擋住臉`;
  return `「${it.a_name}」和「${it.b_name}」在 ${span} 重疊（最深 ${it.depth_cm} 公分）`;
}
/* 新道具擺在空位（B4，編輯器勾了「擺放」#pvPlace 才用）：從 start 開始，一圈一圈往外（每圈 0.3 公尺、最遠 4.5 公尺）找
 * 跟場景裡其他東西（地板、斜坡除外）都不重疊超過 CLEAR_TOL 的位置；會動的東西看它每一個關鍵幀的位置。
 * 用的就是 clearance() 的形狀與深度算法。整圈都找不到就回 start（跟沒開時一樣）。回新的 [x, y, z]。 */
export const FREE_STEP = 0.3, FREE_RINGS = 15;
export function freeSpot(scene, o, start) {
  const others = (scene.objs || []).filter(x => x !== o && x.id !== o.id && !CLEAR_PASS.includes(x.kind)
    && !(CLEAR_SET.includes(x.kind) && CLEAR_SET.includes(o.kind)));
  const shapes = [];
  for (const x of others) {
    const ts = [0].concat((x.keys || []).map(k => k.t));
    for (const t of ts) shapes.push(clearShape(x, sampleObj(x, t), t));
  }
  const fits = (px, pz) => {
    const me = clearShape(o, { p: [px, start[1], pz], r: o.base.r, s: o.base.s });
    return shapes.every(sh => clearDepth(me, sh) <= CLEAR_TOL);
  };
  const r2 = v => Math.round(v * 100) / 100 + 0;
  if (fits(start[0], start[2])) return start.slice();
  for (let k = 1; k <= FREE_RINGS; k++) {
    const n = 8 * k, rr = k * FREE_STEP;
    for (let i = 0; i < n; i++) {
      const a = 2 * Math.PI * i / n;
      const x = r2(start[0] + rr * Math.sin(a)), z = r2(start[2] + rr * Math.cos(a));
      if (fits(x, z)) return [x, start[1], z];
    }
  }
  return start.slice();
}

/* 直式安全框（C5，STUDIO_PREVIS_SAFE_ZONE／編輯器 #pvSafe）：9:16 平台會蓋住的地方（畫面座標 −1..1，y 往上）＝clearance.SAFE_ZONES */
export const SAFE_ZONES = [['bottom', '底部字幕區', -1, 1, -1, -0.6], ['right', '右側按鈕欄', 0.72, 1, -0.6, 0.4]];
export function zoneOf(xy) {
  const z = SAFE_ZONES.find(([, , x0, x1, y0, y1]) => xy[0] >= x0 && xy[0] <= x1 && xy[1] >= y0 && xy[1] <= y1);
  return z ? z[0] : null;
}
export function clearance(scene, opts) {
  const occl = !!(opts && opts.occlusion === true);       // 遮擋（C4，編輯器 #pvOccl）：沒帶時跟以前一樣
  const safe = !!(opts && opts.safe === true) && (scene.aspect || '16:9') === '9:16';   // C5：沒帶時跟以前一樣
  const obb = !!(opts && opts.obb === true);           // C9：沒帶時跟以前一樣
  const runs = new Map();
  const objs = (scene.objs || []).filter(o => !CLEAR_PASS.includes(o.kind));
  const pairs = [];
  objs.forEach((a, i) => objs.slice(i + 1).forEach(b => {
    if (CLEAR_SET.includes(a.kind) && CLEAR_SET.includes(b.kind)) return;
    for (const [x, y] of [[a, b], [b, a]]) if (x.kind === 'char' && x.sit_on === y.id && !y.parts) return;   // 坐在方盒代表的道具上
    for (const [x, y] of [[a, b], [b, a]]) if (y.hold && y.hold.id === x.id) return;   // C2：拿在手上的道具跟拿著它的人
    pairs.push(clearRank(b) < clearRank(a) ? [b, a] : [a, b]);
  }));
  const moving = new Set(objs.filter(o => (o.keys && o.keys.length) || o.pose_keys).map(o => o.id));
  const cam = scene.cam && scene.cam.base ? scene.cam : null;
  const aspect = scene.aspect || '16:9';
  const dur = Number(scene.dur || 5);
  const n = Math.max(1, jr(dur / CLEAR_STEP));
  const ts = [];
  for (let i = 0; i <= n; i++) ts.push(Math.round(Math.min(dur, i * CLEAR_STEP) * 1e4) / 1e4);
  const stat = {}, open = new Map(), issues = [];
  const close = (key, tEnd) => {
    const it = open.get(key); open.delete(key); it.to = tEnd;
    if (it.kind !== 'occluded' || (runs.get(key) || 0) >= OCCL_MIN) issues.push(it);
    runs.delete(key);
  };
  let prev = 0;
  for (const t of ts) {
    const cur = {};
    for (const o of objs) {
      if (moving.has(o.id)) cur[o.id] = clearShape(o, sampleObj(o, t), t);
      else cur[o.id] = stat[o.id] || (stat[o.id] = clearShape(o, sampleObj(o, 0)));
    }
    const hit = new Map();
    for (const [a, b] of pairs) {
      if (!moving.has(a.id) && !moving.has(b.id) && t > 0) continue;
      const d = clearDepth(cur[a.id], cur[b.id], obb);
      if (d > CLEAR_TOL) hit.set(`overlap|${a.id}|${b.id}`, d);
    }
    if (cam) {
      const c = sampleCam(cam, t);
      for (const o of objs) {
        if (o.kind !== 'char') continue;
        const s = sampleObj(o, t);
        const h = o.size[1] * s.s[1];
        let pts;
        if (o.pose) {                 // 有姿勢的角色：骨盆與頭的中心
          const ps = posedAt(o, t), R = eulerM(s.r);
          pts = ['pelvis', 'head'].map(nm => { const a = ps.find(q => q.name === nm).at;
            return [0, 1, 2].map(i => R[i][0] * (a[0] * s.s[0]) + R[i][1] * (a[1] * s.s[1]) + R[i][2] * (a[2] * s.s[2]) + s.p[i]); });
        } else pts = [[s.p[0], s.p[1] + h * 0.24, s.p[2]], [s.p[0], s.p[1] + h * 0.93, s.p[2]]];
        const xys = pts.map(q => projectPt(c, q, aspect));
        const ins = xys.map(xy => !!(xy && Math.abs(xy[0]) <= 1 && Math.abs(xy[1]) <= 1));
        if (safe && ins[1]) { const z = zoneOf(xys[1]); if (z) hit.set(`ui_zone|${o.id}|${z}`, 0); }
        if (!ins.some(v => v)) hit.set(`off_frame|${o.id}|`, 0);
        else if (occl) {
          if (ins[1]) {
            const who = occluder(c, pts[1], o.id, objs, cur);
            if (who !== null) hit.set(`occluded|${o.id}|${who}`, 0);
          }
        }
      }
    }
    for (const key of [...open.keys()]) {
      const [k, a, b] = key.split('|');
      if (!hit.has(key) && !(k === 'overlap' && !moving.has(a) && !moving.has(b))) close(key, prev);
    }
    for (const [key, d] of hit) {
      if (key.startsWith('occluded|')) runs.set(key, (runs.get(key) || 0) + 1);
      if (open.has(key)) { const it = open.get(key); it.depth_cm = Math.max(it.depth_cm, jr(d * 100)); }
      else { const [k, a, b] = key.split('|'); open.set(key, { kind: k, a, b, from: t, to: t, depth_cm: jr(d * 100) }); }
    }
    prev = t;
  }
  for (const key of [...open.keys()]) close(key, ts[ts.length - 1]);
  const byId = Object.fromEntries(objs.map(o => [o.id, o]));
  for (const it of issues) {
    it.a_name = clearLabel(byId[it.a]);
    it.b_name = it.kind === 'ui_zone' ? SAFE_ZONES.find(z => z[0] === it.b)[1] : it.b ? clearLabel(byId[it.b]) : '';
    if (it.kind === 'off_frame' || it.kind === 'occluded' || it.kind === 'ui_zone') delete it.depth_cm;
    it.text = clearMessage(it);
  }
  const cmp = (x, y) => (x < y ? -1 : x > y ? 1 : 0);
  issues.sort((x, y) => x.from - y.from || cmp(x.kind, y.kind) || cmp(x.a, y.a) || cmp(x.b, y.b));
  return { issues, frames: ts.length };
}

/* ───────────────────────── 人偶姿勢（A8，STUDIO_PREVIS_POSE） ─────────────────────────
 * ＝filming/pose.py parts()，逐塊相同（tests/test_previs_pose.py 用 Node 對照）。
 * 11 塊方盒（骨盆、胸、頭、左右上臂／前臂、左右大腿／小腿），零件格式跟基本形狀道具一樣 {name, shape, size, at, rot}。 */
export const POSES = ['stand', 'walk', 'run', 'sit', 'point', 'lie'];
const PSEG = { pelvis: [0.22, 0.10, 0.13], chest: [0.27, 0.26, 0.15], head: [0.14, 0.14, 0.14],
               uarm: [0.055, 0.17, 0.055], farm: [0.05, 0.16, 0.05], thigh: [0.085, 0.23, 0.09], shin: [0.07, 0.25, 0.075] };
const LEG_X = 0.055, ARM_X = 0.165, PGAP = 0.01;
const PANG = {
  stand: {},
  walk: { l_thigh: 25, l_shin: -5, r_thigh: -20, r_shin: -25, l_uarm: -20, l_farm: 10, r_uarm: 20, r_farm: 15 },
  run: { l_thigh: 50, l_shin: -70, r_thigh: -25, r_shin: -45, l_uarm: -40, l_farm: 80, r_uarm: 45, r_farm: 80, torso: 10 },
  sit: { l_thigh: 90, l_shin: -90, r_thigh: 90, r_shin: -90, l_uarm: 15, l_farm: 55, r_uarm: 15, r_farm: 55 },
  point: { r_uarm: 90 },
  lie: { root: -90 },
};
const r5 = v => v.map(x => Math.round(x * 1e5) / 1e5 + 0);
const prx = deg => { const a = rad(-deg), c = Math.cos(a), s = Math.sin(a); return [[1, 0, 0], [0, c, -s], [0, s, c]]; };
const pmul = (A, B) => [0, 1, 2].map(i => [0, 1, 2].map(j => A[i][0] * B[0][j] + A[i][1] * B[1][j] + A[i][2] * B[2][j]));
const papp = (R, v) => [0, 1, 2].map(i => R[i][0] * v[0] + R[i][1] * v[1] + R[i][2] * v[2]);
const peul = R => [Math.round(Math.atan2(-R[1][2], R[2][2]) * 180 / Math.PI * 1e4) / 1e4 + 0, 0, 0];
export const defaultHip = height => PSEG.shin[1] * Math.max(0.3, Number(height) || 1.72);
function poseBounds(ps) {
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  for (const q of ps) {
    const R = prx(-q.rot[0]);
    const [hw, hh, hd] = q.size.map(c => c / 2);
    for (const dx of [-hw, hw]) for (const dy of [-hh, hh]) for (const dz of [-hd, hd]) {
      const v = papp(R, [dx, dy, dz]);
      for (let i = 0; i < 3; i++) { const w = v[i] + q.at[i]; lo[i] = Math.min(lo[i], w); hi[i] = Math.max(hi[i], w); }
    }
  }
  return [lo, hi];
}
/* B1b：坐在桌邊時前臂擱在桌面上。＝filming/pose.py rest_arms：前臂放平、底面貼著桌面；做不到回 null（照原本的坐姿） */
export function restArms(H, hipY, rest) {
  const ul = PSEG.uarm[1] * H;
  const shY = hipY + PGAP * H + PSEG.pelvis[1] * H + PSEG.chest[1] * H - 0.02 * H;
  const c = (shY - (rest + PSEG.farm[2] * H / 2 + 0.005)) / ul;
  if (1 < c && (c - 1) * ul <= 0.15) return [0, 90];          // ＝pose.HOVER：上臂垂直、前臂放平
  if (!(c >= 0 && c <= 1)) return null;
  const a = Math.acos(c) * (180.0 / Math.PI);
  return [a, 90 - a];
}
/* C1（STUDIO_PREVIS_POSE_KEYS）：走位點帶姿勢。＝filming/pose.py parts_at：沒有 pose_keys＝posedParts(o 的 pose)；
 * 有的話在下一個姿勢點前 POSE_TRANS 秒內，兩個姿勢的關節角度、髖高、貼地位移照 smoothstep 內插，再用正向運動學擺 11 塊 */
export const POSE_TRANS = 0.5;
const keyParts = (o, k) => posedParts(o.size[1], k.pose, k.hip, k.rest);
/* C3（STUDIO_PREVIS_LOOK_AT）：有 look、又給了 objs 時，頭繞脖子轉向看的那個東西。＝filming/pose.py parts_at／_look */
export function posedAt(o, t, objs) {
  const ps = posedBase(o, t);
  return o.look && objs ? lookAt(o, t, ps, objs) : ps;
}
export const LOOK_YAW = 70, LOOK_PITCH = 40;
export function lookPoint(tg, t) {                 // ＝pose.look_point
  const [p, R, sc] = poseRoot(tg, t);
  let a = tg.kind === 'char' && tg.pose ? posedBase(tg, t).find(q => q.name === 'head').at.slice()
    : [0, tg.size[1] * (tg.kind === 'char' ? 0.93 : 0.5), 0];
  a = a.map((v, i) => v * sc[i]);
  return [0, 1, 2].map(i => p[i] + R[i][0] * a[0] + R[i][1] * a[1] + R[i][2] * a[2]);
}
const deg = r => r * 180 / Math.PI;
const clampL = (v, m) => Math.max(-m, Math.min(m, v));
const r4 = v => Math.round(v * 1e4) / 1e4 + 0;
function peul3(R) {                                // ＝pose._eul3
  const ry = Math.asin(Math.max(-1, Math.min(1, R[0][2])));
  let rx, rz;
  if (Math.abs(R[0][2]) < 0.9999999) { rx = Math.atan2(-R[1][2], R[2][2]); rz = Math.atan2(-R[0][1], R[0][0]); }
  else { rx = Math.atan2(R[2][1], R[1][1]); rz = 0; }
  return [rx, ry, rz].map(v => r4(deg(v)));
}
function lookAt(o, t, ps, objs) {                  // ＝pose._look
  const tg = objs.find(x => x.id === o.look && x !== o), hd = ps.find(q => q.name === 'head');
  if (!tg || !hd) return ps;
  const Rh = eulerM(hd.rot);
  if (Rh[1][1] < 0.5) return ps;
  const T = lookPoint(tg, t), [p, R, sc] = poseRoot(o, t);
  const d = [0, 1, 2].map(i => T[i] - p[i]);
  const loc = [0, 1, 2].map(c => (R[0][c] * d[0] + R[1][c] * d[1] + R[2][c] * d[2]) / (sc[c] || 1));
  const h = hd.size[1];
  const neck = [0, 1, 2].map(i => hd.at[i] - Rh[i][1] * h / 2);
  const v = [0, 1, 2].map(i => loc[i] - hd.at[i]);
  const yaw = clampL(deg(Math.atan2(v[0], v[2])), LOOK_YAW);
  const pitch = clampL(deg(Math.atan2(v[1], Math.hypot(v[0], v[2]))), LOOK_PITCH);
  const p0 = deg(Math.asin(Math.max(-1, Math.min(1, Rh[1][2]))));
  const L = pmul(eulerM([0, yaw, 0]), eulerM([-(pitch - p0), 0, 0]));
  const rel = papp(L, [0, 1, 2].map(i => hd.at[i] - neck[i]));
  return ps.map(q => q.name === 'head' ? Object.assign({}, q, { at: r5([0, 1, 2].map(i => neck[i] + rel[i])), rot: peul3(pmul(L, Rh)) }) : q);
}
function posedBase(o, t) {
  const ks = o.pose_keys;
  if (!ks || !ks.length) return posedParts(o.size[1], o.pose || 'stand', o.hip, o.rest);
  let i = 0;
  while (i < ks.length - 1 && ks[i + 1].t <= t) i++;
  const lk = lockedAt(o, ks, i, t);
  if (lk) return lk;
  if (i >= ks.length - 1) return keyParts(o, ks[ks.length - 1]);
  const tb = ks[i + 1].t, ta = Math.max(ks[i].t, tb - POSE_TRANS);
  if (t <= ta) return keyParts(o, ks[i]);
  let u = (t - ta) / (tb - ta);
  u = u * u * (3 - 2 * u);
  const H = Math.max(0.3, Number(o.size[1]) || 1.72), ka = ks[i], kb = ks[i + 1];
  const [Aa, ha, ba] = posePlan(H, ka.pose, ka.hip, ka.rest), [Ab, hb, bb] = posePlan(H, kb.pose, kb.hip, kb.rest);
  const lerpU = (a, b) => a + (b - a) * u;
  const A = {};
  for (const j of [...new Set(Object.keys(Aa).concat(Object.keys(Ab)))].sort()) A[j] = lerpU(Aa[j] || 0, Ab[j] || 0);   // 關節角度內插
  const oa = poseOffsets(ka.pose, poseRaw(H, Aa, ha, ba)), ob = poseOffsets(kb.pose, poseRaw(H, Ab, hb, bb));
  return posePlace(poseRaw(H, A, lerpU(ha, hb), lerpU(ba, bb)), lerpU(oa[0], ob[0]), lerpU(oa[1], ob[1]));
}
/* C8（STUDIO_PREVIS_FOOT_LOCK）：sit 點帶 lock 時，坐下、坐著、站起來這段的腿用兩節 IK 踩在固定的位置。
 * ＝filming/pose.py _state／_feet_world／_lock_target／leg_ik／_locked（tests/test_previs_foot_lock.py 用 Node 逐格對照） */
const POSE_PLANT = ['stand', 'point'];     // ＝pose.PLANT：兩腳並排著地的姿勢才鎖
const pss = u => u * u * (3 - 2 * u);
const poseTa = (ks, j) => Math.max(ks[j - 1].t, ks[j].t - POSE_TRANS);
function poseKeyPlan(H, k) {
  const [A, h, b] = posePlan(H, k.pose, k.hip, k.rest);
  return [A, h, b, poseOffsets(k.pose, poseRaw(H, A, h, b))];
}
function poseState(ks, i, t, H) {
  if (i < ks.length - 1) {
    const tb = ks[i + 1].t, ta = poseTa(ks, i + 1);
    if (t > ta) {
      const [Aa, ha, ba, oa] = poseKeyPlan(H, ks[i]), [Ab, hb, bb, ob] = poseKeyPlan(H, ks[i + 1]);
      const u = pss((t - ta) / (tb - ta)), lerpU = (a, b) => a + (b - a) * u;
      const A = {};
      for (const j of [...new Set(Object.keys(Aa).concat(Object.keys(Ab)))].sort()) A[j] = lerpU(Aa[j] || 0, Ab[j] || 0);
      return [A, lerpU(ha, hb), lerpU(ba, bb), lerpU(oa[0], ob[0]), lerpU(oa[1], ob[1])];
    }
  }
  const [A, h, b, off] = poseKeyPlan(H, ks[i]);
  return [A, h, b, off[0], off[1]];
}
function poseRoot(o, t) {
  const s = sampleObj(o, t);
  return [s.p, eulerM(s.r), s.s];
}
function feetWorld(o, k, t) {
  const [p, R, sc] = poseRoot(o, t), out = {};
  for (const q of keyParts(o, k)) {
    if (!q.name.endsWith('_shin')) continue;
    const d = papp(prx(-q.rot[0]), [0, -q.size[1] / 2, 0]);
    const w = papp(R, [0, 1, 2].map(n => (q.at[n] + d[n]) * sc[n]));
    out[q.name[0]] = [0, 1, 2].map(n => w[n] + p[n]);
  }
  return out;
}
function lockTarget(o, ks, i, t) {
  const n = ks.length;
  let j;
  if (i + 1 < n && ks[i + 1].lock && ks[i + 1].pose === 'sit' && t > poseTa(ks, i + 1)) j = i + 1;
  else if (ks[i].lock && ks[i].pose === 'sit' && i > 0) j = i;
  else return null;
  const tj = ks[j].t;
  const fSit = feetWorld(o, ks[j], tj);
  const plantIn = POSE_PLANT.includes(ks[j - 1].pose), plantOut = j + 1 < n && POSE_PLANT.includes(ks[j + 1].pose);
  const fIn = plantIn ? feetWorld(o, ks[j - 1], poseTa(ks, j)) : fSit;
  const fOut = j + 1 >= n ? null : plantOut ? feetWorld(o, ks[j + 1], ks[j + 1].t) : feetWorld(o, ks[j], poseTa(ks, j + 1));
  const mix = (a, b, u, y) => Object.fromEntries(['l', 'r'].map(s => [s, [a[s][0] + (b[s][0] - a[s][0]) * u, y[s], a[s][2] + (b[s][2] - a[s][2]) * u]]));
  const rise = (a, b, u) => Object.fromEntries(['l', 'r'].map(s => [s, a[s][1] + (b[s][1] - a[s][1]) * u]));
  if (t <= tj) {
    if (!plantIn) return null;
    const ta = poseTa(ks, j);
    return mix(fIn, fIn, 0, rise(fIn, fSit, pss((t - ta) / (tj - ta))));
  }
  if (j + 1 < n && t > poseTa(ks, j + 1)) {
    if (!plantOut) return null;
    const ta = poseTa(ks, j + 1);
    return mix(fOut, fOut, 0, rise(fSit, fOut, pss((t - ta) / (ks[j + 1].t - ta))));
  }
  if (!fOut) return mix(fIn, fIn, 0, rise(fSit, fSit, 0));
  const taOut = poseTa(ks, j + 1);
  const u = taOut > tj ? pss(Math.min(1, (t - tj) / (taOut - tj))) : 1;
  return mix(fIn, fOut, u, rise(fSit, fSit, 0));
}
export function legIk(L1, L2, vy, vz) {
  const d = Math.min(L1 + L2, Math.max(Math.abs(L1 - L2) + 1e-9, Math.hypot(vy, vz)));
  const phi = Math.atan2(vz, -vy);
  const al = Math.acos(Math.max(-1, Math.min(1, (L1 * L1 + d * d - L2 * L2) / (2 * L1 * d))));
  const be = Math.acos(Math.max(-1, Math.min(1, (L1 * L1 + L2 * L2 - d * d) / (2 * L1 * L2))));
  return [(phi + al) * 180 / Math.PI, -(180 - be * 180 / Math.PI)];
}
function lockedAt(o, ks, i, t) {
  const F = lockTarget(o, ks, i, t);
  if (!F) return null;
  const H = Math.max(0.3, Number(o.size[1]) || 1.72);
  const [A0, hipY, baseY, dy, dz] = poseState(ks, i, t, H);
  const [p, R, sc] = poseRoot(o, t), A = Object.assign({}, A0);
  const L1 = PSEG.thigh[1] * H, L2 = PSEG.shin[1] * H;
  for (const side of ['l', 'r']) {
    const w = [0, 1, 2].map(n => F[side][n] - p[n]);
    const loc = [0, 1, 2].map(n => (R[0][n] * w[0] + R[1][n] * w[1] + R[2][n] * w[2]) / sc[n]);
    [A[side + '_thigh'], A[side + '_shin']] = legIk(L1, L2, loc[1] - dy - hipY, loc[2] - dz);
  }
  return posePlace(poseRaw(H, A, hipY, baseY), dy, dz);
}
function posePlan(H, pose, hip, rest) {          // ＝pose._plan：姿勢 → [關節角度, 髖高, 躺下時抬高多少]
  let A = PANG[pose] || {};
  const leg = PSEG.thigh[1] + PSEG.shin[1];
  const hipY = pose === 'sit' ? (hip == null ? defaultHip(H) : Number(hip)) : leg * H;
  if (pose === 'sit' && rest != null) {
    const arms = restArms(H, hipY, Number(rest));
    if (arms) A = Object.assign({}, A, { l_uarm: arms[0], r_uarm: arms[0], l_farm: arms[1], r_farm: arms[1] });
  }
  return [A, hipY, pose === 'lie' ? PSEG.chest[2] / 2 * H : 0];
}
function poseOffsets(pose, out) {                 // ＝pose._offsets
  const [lo, hi] = poseBounds(out);
  return [pose !== 'sit' ? -lo[1] : 0, pose === 'lie' ? -(lo[2] + hi[2]) / 2 : 0];
}
function posePlace(out, dy, dz) {
  for (const q of out) q.at = r5([q.at[0], q.at[1] + dy, q.at[2] + dz]);
  return out;
}
export function posedParts(height, pose, hip, rest) {
  const H = Math.max(0.3, Number(height) || 1.72);
  const [A, hipY, baseY] = posePlan(H, pose, hip, rest);
  const out = poseRaw(H, A, hipY, baseY);
  return posePlace(out, ...poseOffsets(pose, out));
}
function poseRaw(H, A, hipY, baseY) {             // ＝pose._raw：正向運動學（還沒貼地）
  const root = prx(A.root || 0);
  const base = [0, baseY, 0];
  const atRoot = v => { const w = papp(root, v); return [w[0] + base[0], w[1] + base[1], w[2] + base[2]]; };
  const out = [];
  const seg = (name, kind, top, R) => {
    const [w, h, d] = PSEG[kind].map(c => c * H);
    const off = papp(R, [0, -h / 2, 0]);
    const c = [0, 1, 2].map(i => top[i] + off[i]);
    out.push({ name, shape: 'box', size: r5([w, h, d]), at: r5(atRoot(c)), rot: peul(pmul(root, R)) });
    const end = papp(R, [0, -h, 0]);
    return [0, 1, 2].map(i => top[i] + end[i]);
  };
  const hip0 = [0, hipY, 0];
  const Rt = prx(-(A.torso || 0));
  const pelH = PSEG.pelvis[1] * H, chH = PSEG.chest[1] * H, g = PGAP * H;
  const up = d => papp(Rt, [0, d, 0]);
  const add3 = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
  const cs = { pelvis: add3(hip0, up(g + pelH / 2)), chest: add3(hip0, up(g + pelH + chH / 2)),
               head: add3(hip0, up(g + pelH + chH + g + PSEG.head[1] * H / 2)) };
  for (const name of ['pelvis', 'chest', 'head']) {
    out.push({ name, shape: 'box', size: r5(PSEG[name].map(v => v * H)), at: r5(atRoot(cs[name])), rot: peul(pmul(root, Rt)) });
  }
  const shY = g + pelH + chH - 0.02 * H;
  for (const [side, sx] of [['l', 1], ['r', -1]]) {
    const hp = [hip0[0] + sx * LEG_X * H, hip0[1], hip0[2]];
    const R1 = prx(A[side + '_thigh'] || 0);
    const knee = seg(side + '_thigh', 'thigh', hp, R1);
    seg(side + '_shin', 'shin', knee, pmul(R1, prx(A[side + '_shin'] || 0)));
    const sh = add3(hip0, papp(Rt, [sx * ARM_X * H, shY, 0]));
    const R2 = pmul(Rt, prx(A[side + '_uarm'] || 0));
    const elbow = seg(side + '_uarm', 'uarm', sh, R2);
    seg(side + '_farm', 'farm', elbow, pmul(R2, prx(A[side + '_farm'] || 0)));
  }
  return out;
}

/* ── 手持道具（plan 3d-forma-blender C2；＝filming/hold.py，tests/test_previs_hold.py 用 Node 對照） ── */
export const HOLD_RATE = 6;
/** 角色自己座標系裡手的位置：前臂那塊的中心往它自己的下方走半個長度 */
export function handLocal(c, hand, t) {
  const f = posedAt(c, t || 0).find(q => q.name === (hand === 'l' ? 'l' : 'r') + '_farm');
  const a = rad(f.rot[0]), h = f.size[1] / 2;
  return [f.at[0], f.at[1] - h * Math.cos(a), f.at[2] - h * Math.sin(a)];
}
/** 有 hold 的道具照拿著它的角色重新算 base／keys（就地改；回 scene）。角色會動時 0 秒到它最後一個關鍵幀，每秒 HOLD_RATE 格，最多 MAX_KEYS 個 */
export function bakeHolds(scene) {
  const objs = scene.objs || [];
  const dur = Number(scene.dur || 5);
  for (const o of objs) {
    const c = o.hold && objs.find(q => q.id === o.hold.id);
    if (!c || c.kind !== 'char' || o.kind !== 'prop') continue;
    const half = o.size[1] * o.base.s[1] / 2, sc = o.base.s.slice();
    const at = t => {
      const s = sampleObj(c, t), R = eulerM(s.r), loc = handLocal(c, o.hold.hand, t);
      const w = [0, 1, 2].map(i => R[i][0] * (loc[0] * s.s[0]) + R[i][1] * (loc[1] * s.s[1]) + R[i][2] * (loc[2] * s.s[2]) + s.p[i]);
      return [r5([w[0], w[1] - half, w[2]]), [0, Math.round(s.r[1] * 1e4) / 1e4 + 0, 0]];
    };
    const [p, r] = at(0);
    o.base = { p, r, s: sc };
    o.keys = [];
    if ((c.keys && c.keys.length) || c.pose_keys) {
      const end = Math.min(dur, Math.max(...(c.keys || []).concat(c.pose_keys || []).map(k => Number(k.t))));
      const n = Math.max(1, Math.min(MAX_KEYS - 1, Math.floor(end * HOLD_RATE + 0.5)));
      for (let i = 0; i <= n; i++) {
        const t = r3(end * i / n), [kp, kr] = at(t);
        o.keys.push({ t, p: kp, r: kr, s: sc.slice(), e: 'lin' });
      }
    }
  }
  return scene;
}

/* ── 擺放與坐下（plan 3d-forma-blender A7／A8 的編輯器版；＝filming/placement.py apply、scene.py _seat／_pose，
 *    tests/test_previs_ui.py 用 Node 跟 scene.compile 逐項對照）。只算位置，回新的 {p, r}（或複製品清單），不改傳進來的物件。 */
export const SEAT_CM = { chair: 45, sofa: 42, bed: 50, box: 30 };
export const topOf = t => (t.kind === 'floor' ? 0 : t.base.p[1] + t.size[1]);
/** 放到 t 上面：底部貼著它的頂面、在它正中央 */
export function placeOn(o, t) {
  return { p: [t.base.p[0], r3(topOf(t)), t.base.p[2]], r: o.base.r.slice() };
}
/** 靠著 t：背面貼著它的正面（+z 那面），面向跟它一樣；along／gap 公尺 */
export function placeAgainst(o, t, along, gap) {
  const th = rad(t.base.r[1]), n = [Math.sin(th), Math.cos(th)], tg = [Math.cos(th), -Math.sin(th)];
  const a = Number(along) || 0, d = t.size[2] / 2 + o.size[2] / 2 + (Number(gap) || 0);
  return { p: [r3(t.base.p[0] + n[0] * d + tg[0] * a), r3(t.kind !== 'floor' ? t.base.p[1] : 0), r3(t.base.p[2] + n[1] * d + tg[1] * a)],
           r: [o.base.r[0], t.base.r[1], o.base.r[2]] };
}
/** 排成一列：回 n−1 個複製品的 {p, r}（第一個就是自己）；dx、dz 公尺 */
export function placeRepeat(o, n, dx, dz) {
  const out = [];
  for (let k = 1; k < n; k++) out.push({ p: [r3(o.base.p[0] + dx * k), o.base.p[1], r3(o.base.p[2] + dz * k)], r: o.base.r.slice() });
  return out;
}
/** 圍成一圈：回 n 個 {p, r}（第 0 個是自己），每個都面向中心；radius 公尺，center [x, z] */
export function placeCircle(o, n, radius, center) {
  const c = center || [o.base.p[0], o.base.p[2]], out = [];
  for (let k = 0; k < n; k++) {
    const a = 2 * Math.PI * k / n;
    out.push({ p: [r3(c[0] + radius * Math.sin(a)), o.base.p[1], r3(c[1] + radius * Math.cos(a))],
               r: [o.base.r[0], r3(((a * 180 / Math.PI) % 360) - 180), o.base.r[2]] });
  }
  return out;
}
/** 坐／躺的那一面（公尺）：預設道具照 SEAT_CM；基本形狀道具取不超過 6 成高的零件裡最高的頂面 */
export function seatTop(t) {
  if (Object.prototype.hasOwnProperty.call(SEAT_CM, t.preset)) return t.base.p[1] + SEAT_CM[t.preset] / 100;
  if (t.parts && t.parts.length) {
    const tops = t.parts.map(q => q.at[1] + q.size[1] / 2);
    const low = tops.filter(v => v <= t.size[1] * 0.6);
    return t.base.p[1] + Math.max(...(low.length ? low : tops));
  }
  return topOf(t);
}
/** 角色擺 pose 在 t 上（坐、躺；其他姿勢就是站在上面）：回 {p, r, hip?, sit_on} */
export function sitOn(o, pose, t) {
  const p = [t.base.p[0], o.base.p[1], t.base.p[2]], r = [o.base.r[0], t.base.r[1], o.base.r[2]];
  const surf = seatTop(t), out = { p, r, sit_on: t.id };
  if (pose === 'sit') out.hip = r3(surf + PSEG.thigh[2] / 2 * Math.max(0.3, o.size[1]));
  else p[1] = r3(pose === 'lie' ? surf : topOf(t));
  return out;
}

/* ── 提醒一鍵修好（plan 3d-forma-blender F1；＝filming/fix_hints.py scene_candidates／apply_scene／suggest_scene，
 * tests/test_previs_fix_ui.py 用 Node 逐條對照）。照順序試：運鏡放慢 → 高角度（只給遮擋）→ 景別放寬一級 → 挪開相關的人或道具
 * （10、20、30、50 公分，x±、z±）；每個都整套重驗，只留「那條消失、也沒冒出新的」的第一個。
 * plan＝這一鏡的運鏡設定（move／speed／size／angle）；regen(場景, 新 plan) 由編輯器給（它自己的 genPath）。 */
export const FIX_KINDS = ['occluded', 'ui_zone'];
export const FIX_SIZES = ['ecu', 'cu', 'mcu', 'ms', 'ws', 'ews'];
export const FIX_STEPS_CM = [10, 20, 30, 50];
const FIX_SIZE_NAMES = { ecu: '大特寫', cu: '特寫', mcu: '近景', ms: '中景', ws: '全景', ews: '大全景' };
export function fixCandidates(scene, it, plan) {
  const p = plan && typeof plan === 'object' ? plan : {};
  const out = [];
  const rig = 'rig' in p;
  const move = p.move || 'static';
  if (!rig && move !== 'static' && p.speed !== 'slow') out.push({ kind: 'cam', text: '運鏡放慢', plan: { speed: 'slow' } });
  if (!rig && it.kind === 'occluded' && (p.angle || 'eye') === 'eye') out.push({ kind: 'cam', text: '改成高角度，從上面越過前面的人', plan: { angle: 'high' } });
  const size = p.size || 'ms';
  const si = FIX_SIZES.indexOf(size);
  if (si >= 0 && si < FIX_SIZES.length - 1) { const w = FIX_SIZES[si + 1]; out.push({ kind: 'cam', text: '景別放寬成' + FIX_SIZE_NAMES[w], plan: { size: w } }); }
  const byId = new Map((scene.objs || []).map(o => [o.id, o]));
  const who = [[it.a, it.a_name]].concat(it.kind === 'occluded' ? [[it.b, it.b_name]] : []);
  for (const [id, name] of who) {
    const o = byId.get(id);
    if (!o || !['char', 'prop'].includes(o.kind) || o.sit_on) continue;
    for (const cm of FIX_STEPS_CM) {
      for (const d of [[cm / 100, 0], [-cm / 100, 0], [0, cm / 100], [0, -cm / 100]]) {
        out.push({ kind: 'move', id, d, text: `把「${name}」挪開 ${cm} 公分` });
      }
    }
  }
  return out;
}
export function applyFix(scene, fix, regen, plan) {
  const s = JSON.parse(JSON.stringify(scene));
  if (fix.kind === 'cam') return regen(s, Object.assign({}, plan || {}, fix.plan));
  const [dx, dz] = fix.d;
  (s.objs || []).forEach(o => {
    if (o.id !== fix.id) return;
    [o.base].concat((o.keys || []).filter(k => k.p)).forEach(q => { q.p = [q.p[0] + dx, q.p[1], q.p[2] + dz]; });
  });
  return s;
}
const fixKey = i => JSON.stringify([i.kind, i.a, i.b]);
export function fixSuggest(scene, issues, check, regen, plan, limit) {
  const lim = limit || 40;
  const base = new Set(check(scene).map(fixKey));
  const out = [];
  let tried = 0;
  for (const it of issues) {
    if (!FIX_KINDS.includes(it.kind)) continue;
    for (const c of fixCandidates(scene, it, plan)) {
      if (tried >= lim) return out;
      tried++;
      const got = new Set(check(applyFix(scene, c, regen, plan)).map(fixKey));
      if (!got.has(fixKey(it)) && [...got].every(k => base.has(k))) { out.push(Object.assign({}, c, { for: it.text })); break; }
    }
  }
  return out;
}

/* ── 整場分鏡板、鏡頭清單、剪輯表（plan 3d-forma-blender F2；＝filming/board.py、shot_list.py、edl.py，
 * tests/test_previs_board_ui.py 用 Node 對照）。shotsOut＝[{key, from, to, scene}]，scene 的 cam 要已經有路徑。 ── */
export const BOARD_COLS = 4, BOARD_LONG = 240, BOARD_GAP = 16, BOARD_LABEL_H = 34, BOARD_MIN_ARROW = 4;
const BOARD_SKIP = ['floor', 'ramp'];
const BOARD_SIZE_NAMES = { ecu: '大特寫', cu: '特寫', mcu: '近景', ms: '中景', ws: '全景', ews: '大全景' };
export const SHOT_FPS = 24;
export const SHOT_COLUMNS = ['no', 'key', 'start', 'end', 'start_f', 'end_f', 'frames', 'dur', 'size', 'angle', 'move', 'rig', 'chars', 'warnings'];
const pyRound = x => { const f = Math.floor(x), d = x - f; return d > 0.5 ? f + 1 : d < 0.5 ? f : (f % 2 === 0 ? f : f + 1); };
export const shotFrame = sec => pyRound(sec * SHOT_FPS);
export function timecode(f) {
  const n = Math.trunc(f), ff = n % SHOT_FPS, s = (n - ff) / SHOT_FPS;
  const p2 = v => String(v).padStart(2, '0');
  return p2(Math.floor(s / 3600)) + ':' + p2(Math.floor(s / 60) % 60) + ':' + p2(s % 60) + ':' + p2(ff);
}
export function headPt(o, t) {                      // ＝camera_rigs._head_pt
  const s = sampleObj(o, t);
  if (!o.pose) return [s.p[0], s.p[1] + o.size[1] * 0.93, s.p[2]];
  const a = posedParts(o.size[1], o.pose, o.hip, o.rest).find(q => q.name === 'head').at, M = eulerM(s.r);
  return [0, 1, 2].map(i => M[i][0] * a[0] * s.s[0] + M[i][1] * a[1] * s.s[1] + M[i][2] * a[2] * s.s[2] + s.p[i]);
}
export function charsIn(scene, t) {                 // ＝shot_list.chars_in
  const cam = sampleCam(scene.cam, t);
  return scene.objs.filter(o => o.kind === 'char' && o.name).filter(o => {
    const xy = projectPt(cam, headPt(o, t), scene.aspect);
    return xy && Math.abs(xy[0]) <= 1 && Math.abs(xy[1]) <= 1;
  }).map(o => o.name);
}
const csvCell = v => { const s = String(v); return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; };
/* 給人下載的那份（編輯器）：欄名中文、景別／角度／運鏡照 names 換成中文。build／cli／MCP 回的 CSV 照舊英文代號（Agent 與合約測試靠它）。 */
export const SHOT_COLUMNS_ZH = { no: '鏡號', key: '鏡頭', start: '開始時間碼', end: '結束時間碼', start_f: '開始格', end_f: '結束格', frames: '格數',
  dur: '長度（秒）', size: '景別', angle: '角度', move: '運鏡', rig: '機位類型', chars: '入鏡角色', warnings: '提醒數' };
export function shotCsv(rows, names) {              // ＝shot_list.to_csv（沒帶 names 時逐字相同）
  const flt = v => (Number.isInteger(v) ? v + '.0' : String(v));     // dur 是小數（Python 寫成 3.0）
  const zh = (c, v) => (names && names[c] && Object.prototype.hasOwnProperty.call(names[c], v) ? names[c][v] : v);
  const head = names ? SHOT_COLUMNS.map(c => SHOT_COLUMNS_ZH[c]) : SHOT_COLUMNS;
  return [head].concat(rows.map(r => SHOT_COLUMNS.map(c => (c === 'chars' ? r[c].join('、') : c === 'dur' ? flt(r[c]) : zh(c, r[c])))))
    .map(l => l.map(csvCell).join(',')).join('\n') + '\n';
}
export function edlText(shotsOut, title) {          // ＝edl.cmx3600
  const lines = ['TITLE: ' + (title || 'PREVIS'), 'FCM: NON-DROP FRAME', ''];
  shotsOut.forEach((s, i) => {
    const a = timecode(shotFrame(s.from)), b = timecode(shotFrame(s.to));
    lines.push(String(i + 1).padStart(3, '0') + '  ' + 'AX'.padEnd(8) + ' V     C        ' + [a, b, a, b].join(' '));
    lines.push('* FROM CLIP NAME: ' + String(s.key).split(/\s+/).filter(Boolean).join(' '));
    lines.push('');
  });
  return lines.join('\n');
}
export function boardPanelPx(aspect) {             // ＝board.panel_px
  const m = String(aspect || '16:9').split(':');
  let r = Number(m[0]) / Number(m[1]);
  if (!Number.isFinite(r) || m.length !== 2) r = 16 / 9;
  return r >= 1 ? [BOARD_LONG, pyRound(BOARD_LONG / r)] : [pyRound(BOARD_LONG * r), BOARD_LONG];
}
const toPx = (xy, w, h) => [(xy[0] + 1) / 2 * w, (1 - xy[1]) / 2 * h];
const fx = (v, d) => {                             // ＝Python 的 "%.Nf"：剛好在一半時取偶數（2.25 → 2.2），負零照寫負號
  const x = Math.abs(v), full = x.toFixed(Math.min(100, d + 70));    // toFixed 給的是雙精度的精確十進位展開
  let a = x.toFixed(d);
  if (/^50*$/.test(full.slice(full.indexOf('.') + 1 + d))) {         // 剛好一半：取偶數
    const k = 10 ** d, f = Math.floor(x * k);
    a = ((f % 2 === 0 ? f : f + 1) / k).toFixed(d);
  }
  return (v < 0 || Object.is(v, -0)) ? '-' + a : a;
};
const esc = (s, attr) => { let t = String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); return attr ? t.replace(/"/g, '&quot;') : t; };
function boxesWorld(o, t) {
  const s = sampleObj(o, t), R = eulerM(s.r);
  return clearBoxes(o, t).map(([hx, hy, hz, c, rot]) => {
    const Q = rot ? eulerM(rot) : null, box = [];
    for (const dx of [-hx, hx]) for (const dy of [-hy, hy]) for (const dz of [-hz, hz]) {
      const v = Q ? [0, 1, 2].map(i => Q[i][0] * dx + Q[i][1] * dy + Q[i][2] * dz) : [dx, dy, dz];
      const loc = [0, 1, 2].map(i => (c[i] + v[i]) * s.s[i]);
      box.push([0, 1, 2].map(i => R[i][0] * loc[0] + R[i][1] * loc[1] + R[i][2] * loc[2] + s.p[i]));
    }
    return box;
  });
}
function boardOutline(o, cam, t, aspect, w, h) {
  const out = [];
  for (const box of boxesWorld(o, t)) {
    const pts = [];
    let ok = true;
    for (const q of box) { const xy = projectPt(cam, q, aspect); if (!xy) { ok = false; break; } pts.push(toPx(xy, w, h)); }
    if (!ok) continue;
    const hull = hull2(pts);
    if (hull.length >= 3) out.push(hull);
  }
  return out;
}
function unprojectPt(cam, xy, depth, aspect) {     // ＝board.unproject
  const p = cam.p, look = cam.look;
  const f = unit3(sub3(look, p));
  const rl = Math.hypot(-f[2], f[0]) || 1;
  const r = [-f[2] / rl, 0, f[0] / rl];
  const u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]];
  const tv = Math.tan(rad(vfov(cam.mm)) / 2);
  const m = /^(\d+):(\d+)$/.exec(String(aspect || '16:9'));
  const asp = m && Number(m[2]) ? Number(m[1]) / Number(m[2]) : 16 / 9;
  const x1 = xy[0] * tv * asp, y1 = xy[1] * tv, ro = rad(cam.roll || 0);
  const x = x1 * Math.cos(ro) - y1 * Math.sin(ro), y = x1 * Math.sin(ro) + y1 * Math.cos(ro);
  return [0, 1, 2].map(i => p[i] + depth * (f[i] + x * r[i] + y * u[i]));
}
function frameQuad(ref, cam, aspect, w, h) {
  const depth = Math.sqrt([0, 1, 2].reduce((a, i) => a + (cam.look[i] - cam.p[i]) ** 2, 0));
  const out = [];
  for (const c of [[-1, 1], [1, 1], [1, -1], [-1, -1]]) {
    const xy = projectPt(ref, unprojectPt(cam, c, depth, aspect), aspect);
    if (!xy) return null;
    out.push(toPx(xy, w, h));
  }
  return out;
}
const bPoly = (pts, style) => '<polygon points="' + pts.map(p => fx(p[0], 1) + ',' + fx(p[1], 1)).join(' ') + '" ' + style + '/>';
function bArrow(a, b, color, attr, width) {
  const dx = b[0] - a[0], dy = b[1] - a[1], n = Math.hypot(dx, dy) || 1, ux = dx / n, uy = dy / n, k = Math.min(7, n / 2);
  const tip = [b, [b[0] - k * ux + k * 0.5 * uy, b[1] - k * uy - k * 0.5 * ux], [b[0] - k * ux - k * 0.5 * uy, b[1] - k * uy + k * 0.5 * ux]];
  return `<g ${attr} data-x1="${fx(a[0], 2)}" data-y1="${fx(a[1], 2)}" data-x2="${fx(b[0], 2)}" data-y2="${fx(b[1], 2)}">` +
    `<line x1="${fx(a[0], 1)}" y1="${fx(a[1], 1)}" x2="${fx(b[0], 1)}" y2="${fx(b[1], 1)}" stroke="${color}" stroke-width="${width || 1.6}"/>` +
    bPoly(tip, `fill="${color}" stroke="none"`) + '</g>';
}
function boardArrows(shot, aspect, w, h) {
  const sc = shot.scene, dur = Number(shot.to) - Number(shot.from);
  const ref = sampleCam(sc.cam, dur / 2), parts = [];
  const c0 = sampleCam(sc.cam, 0), c1 = sampleCam(sc.cam, dur);
  if (JSON.stringify(c0) !== JSON.stringify(c1)) {
    const q0 = frameQuad(ref, c0, aspect, w, h), q1 = frameQuad(ref, c1, aspect, w, h);
    [[q0, 'start', 'fill="none" stroke="#2563eb" stroke-width="1.2" stroke-dasharray="5 3"'],
     [q1, 'end', 'fill="none" stroke="#2563eb" stroke-width="1.6"']].forEach(([q, which, st]) => { if (q) parts.push(bPoly(q, st + ` data-cam="${which}"`)); });
    if (q0 && q1) {
      const m0 = [q0.reduce((a, p) => a + p[0], 0) / 4, q0.reduce((a, p) => a + p[1], 0) / 4];
      const m1 = [q1.reduce((a, p) => a + p[0], 0) / 4, q1.reduce((a, p) => a + p[1], 0) / 4];
      if (Math.hypot(m1[0] - m0[0], m1[1] - m0[1]) >= BOARD_MIN_ARROW) parts.push(bArrow(m0, m1, '#2563eb', 'data-cam="move"'));
    }
  }
  for (const o of sc.objs) {
    if (o.kind !== 'char') continue;
    let a = projectPt(ref, headPt(o, 0), aspect), b = projectPt(ref, headPt(o, dur), aspect);
    if (!a || !b) continue;
    a = toPx(a, w, h); b = toPx(b, w, h);
    if (Math.hypot(b[0] - a[0], b[1] - a[1]) < BOARD_MIN_ARROW) continue;
    parts.push(bArrow(a, b, '#dc2626', `data-arrow="${esc(o.name || o.id, true)}"`));
  }
  return parts.join('');
}
function boardPanel(shot, aspect, w, h) {
  const sc = shot.scene, dur = Number(shot.to) - Number(shot.from);
  const objs = sc.objs.filter(o => !BOARD_SKIP.includes(o.kind)), parts = [];
  const faint = 'fill="none" stroke="#94a3b8" stroke-opacity="0.45" stroke-dasharray="3 3"';
  for (const [t, style] of [[0, faint], [dur, faint], [dur / 2, null]]) {
    const cam = sampleCam(sc.cam, t);
    for (const o of objs) {
      const col = esc(o.color || '#64748b', true);
      const st = style || (o.kind === 'char' ? `fill="${col}" fill-opacity="0.12" stroke="${col}" stroke-width="1.4"` : 'fill="none" stroke="#475569" stroke-width="1"');
      boardOutline(o, cam, t, aspect, w, h).forEach(hull => parts.push(bPoly(hull, st)));
    }
  }
  const cam = sampleCam(sc.cam, dur / 2);
  for (const o of objs) {
    if (o.kind !== 'char') continue;
    const xy = projectPt(cam, headPt(o, dur / 2), aspect);
    if (!xy) continue;
    const [x, y] = toPx(xy, w, h);
    parts.push(`<circle cx="${fx(x, 2)}" cy="${fx(y, 2)}" r="3.5" fill="${esc(o.color || '#64748b')}" data-key="${esc(shot.key, true)}" data-name="${esc(o.name || o.id, true)}"/>`);
  }
  return parts.join('');
}
export function boardLabel(row, moveZh) {          // ＝board.label；moveZh：運鏡代號 → 中文
  const size = BOARD_SIZE_NAMES[row.size] || row.size;
  const mv = moveZh && Object.prototype.hasOwnProperty.call(moveZh, row.move) ? moveZh[row.move] : row.move;
  return [row.no + '　' + row.key, size + ' · ' + mv + ' · ' + fx(row.dur, 1) + ' 秒'];
}
export function boardSvg(shotsOut, aspect, rows, moveZh) {   // ＝board.svg
  const [w, h] = boardPanelPx(aspect);
  const n = shotsOut.length, cols = Math.min(BOARD_COLS, Math.max(1, n)), nrows = Math.floor((n + cols - 1) / cols);
  const W = cols * w + (cols + 1) * BOARD_GAP, H = nrows * (h + BOARD_LABEL_H) + (nrows + 1) * BOARD_GAP;
  const out = [`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" font-family="sans-serif" font-size="12">`,
               `<rect width="${W}" height="${H}" fill="#ffffff"/>`];
  shotsOut.forEach((shot, i) => {
    const x0 = BOARD_GAP + (i % cols) * (w + BOARD_GAP), y0 = BOARD_GAP + Math.floor(i / cols) * (h + BOARD_LABEL_H + BOARD_GAP);
    out.push(`<g transform="translate(${x0} ${y0})" data-panel="${esc(shot.key, true)}">`);
    out.push(`<clipPath id="pv${i}"><rect width="${w}" height="${h}"/></clipPath>`);
    out.push(`<rect width="${w}" height="${h}" fill="#f8fafc" stroke="#0f172a" stroke-width="1.2"/>`);
    out.push(`<g clip-path="url(#pv${i})">${boardPanel(shot, aspect, w, h)}${boardArrows(shot, aspect, w, h)}</g>`);
    const [a, b] = boardLabel(rows[i], moveZh);
    out.push(`<text x="2" y="${h + 15}" fill="#0f172a" font-weight="600">${esc(a)}</text>`);
    out.push(`<text x="2" y="${h + 30}" fill="#334155" font-size="11">${esc(b)}</text>`);
    out.push('</g>');
  });
  out.push('</svg>');
  return out.join('');
}

/* ── 俯視平面圖與前、側立面圖（plan 3d-forma-blender F3；＝filming/floor_plan.py svg(scene, t)／elevation(scene, view, t)，
 * tests/test_previs_plan_ui.py 用 Node 對照）。SVG 一個單位＝1 公分；俯視：世界 x → x、z → y；立面：y＝−高度。 ── */
const PLAN_COLORS = { char: '#d9822b', prop: '#6b7280', wall: '#374151', box: '#4b5563', cyl: '#4b5563', ramp: '#9ca3af' };
const PLAN_MARGIN = 50, PLAN_FACE = 0.45;
const pyR1 = v => { const r = Number(fx(v, 1)); return r; };            // Python round(v, 1)
const gfmt = v => (Object.is(v, -0) ? '-0' : String(Number(v.toPrecision(6))));   // Python "%g"
const pc = v => gfmt(pyR1(v * 100));                                       // ＝floor_plan._c
const pPts = poly => poly.map(([x, z]) => pc(x) + ',' + pc(z)).join(' ');
function qattr(s) {                                                        // ＝xml.sax.saxutils.quoteattr
  const d = esc(s).replace(/\n/g, '&#10;').replace(/\r/g, '&#13;').replace(/\t/g, '&#9;');
  if (!d.includes('"')) return '"' + d + '"';
  return d.includes("'") ? '"' + d.replace(/"/g, '&quot;') + '"' : "'" + d + "'";
}
const planTimes = dur => {
  const n = Math.max(1, jr(Number(dur) / CLEAR_STEP)), ts = [];
  for (let i = 0; i <= n; i++) ts.push(Math.round(Math.min(Number(dur), i * CLEAR_STEP) * 1e4) / 1e4);
  return ts;
};
function fovEdges(cam, t, aspect, length) {
  const c = sampleCam(cam, t), p = c.p;
  let fx0 = c.look[0] - p[0], fz0 = c.look[2] - p[2];
  const n = Math.hypot(fx0, fz0) || 1; fx0 /= n; fz0 /= n;
  const h = Math.atan(Math.tan(rad(vfov(c.mm)) / 2) * aspectRatio(aspect));
  return [[p[0], p[2]], [-1, 1].map(s => { const a = s * h; return [p[0] + (fx0 * Math.cos(a) - fz0 * Math.sin(a)) * length, p[2] + (fx0 * Math.sin(a) + fz0 * Math.cos(a)) * length]; })];
}
export function floorPlanSvg(scene, t) {
  const tt = Number(t) || 0;
  const objs = (scene.objs || []).filter(o => o.kind !== 'floor');
  const ts = planTimes(scene.dur || 5), shapes = [], xs = [], zs = [];
  const grow = pts => pts.forEach(([x, z]) => { xs.push(x); zs.push(z); });
  for (const o of objs) {
    const polys = clearShape(o, sampleObj(o, tt), tt)[0].map(p => p.poly);
    polys.forEach(grow);
    const trail = o.keys && o.keys.length ? ts.map(u => { const q = sampleObj(o, u).p; return [q[0], q[2]]; }) : [];
    grow(trail);
    shapes.push([o, polys, trail]);
  }
  const cam = scene.cam && scene.cam.base ? scene.cam : null;
  let fov = null, cpath = [];
  if (cam) {
    const c0 = sampleCam(cam, tt);
    const ds = xs.map((x, i) => Math.hypot(x - c0.p[0], zs[i] - c0.p[2]));
    const far = ds.length ? Math.max(...ds) : 3;
    fov = fovEdges(cam, tt, scene.aspect || '16:9', Math.max(1, far + 0.3));
    cpath = cam.keys && cam.keys.length ? ts.map(u => { const q = sampleCam(cam, u).p; return [q[0], q[2]]; }) : [];
    grow([fov[0]].concat(fov[1], cpath));
  }
  if (!xs.length) { xs.push(0); zs.push(0); }
  const x0 = Math.min(...xs) * 100 - PLAN_MARGIN, z0 = Math.min(...zs) * 100 - PLAN_MARGIN;
  const w = Math.max(...xs) * 100 - x0 + PLAN_MARGIN, h = Math.max(...zs) * 100 - z0 + PLAN_MARGIN;
  const out = [`<svg xmlns="http://www.w3.org/2000/svg" viewBox="${gfmt(pyR1(x0))} ${gfmt(pyR1(z0))} ${gfmt(pyR1(w))} ${gfmt(pyR1(h))}" data-unit="cm">`];
  out.push('<g data-role="objs" stroke="#111827" stroke-width="1.5">');
  for (const [o, polys] of shapes) {
    const name = clearLabel(o);
    out.push(`<g data-id=${qattr(o.id)} data-kind=${qattr(o.kind)} fill=${qattr(PLAN_COLORS[o.kind] || '#6b7280')} fill-opacity="0.55"><title>${esc(name)}</title>`);
    polys.forEach(poly => out.push(`<polygon points="${pPts(poly)}"/>`));
    if (o.kind === 'char') {
      const s = sampleObj(o, tt), b = rad(s.r[1]);
      const tip = [s.p[0] + Math.sin(b) * PLAN_FACE, s.p[2] + Math.cos(b) * PLAN_FACE];
      out.push(`<line data-role="face" x1="${pc(s.p[0])}" y1="${pc(s.p[2])}" x2="${pc(tip[0])}" y2="${pc(tip[1])}" stroke-width="3"/>`);
    }
    const bx = polys.flatMap(p => p.map(q => q[0])), bz = polys.flatMap(p => p.map(q => q[1]));
    if (!bx.length) bx.push(0);
    if (!bz.length) bz.push(0);
    out.push(`<text x="${pc((Math.min(...bx) + Math.max(...bx)) / 2)}" y="${pc(Math.min(...bz) - 0.06)}" font-size="14" text-anchor="middle" stroke="none" fill="#111827">${esc(name)}</text>`);
    out.push('</g>');
  }
  out.push('</g><g data-role="paths" fill="none" stroke-dasharray="6 4" stroke-width="2">');
  for (const [o, , trail] of shapes) if (trail.length) out.push(`<polyline data-id=${qattr(o.id)} stroke=${qattr(PLAN_COLORS[o.kind] || '#6b7280')} points="${pPts(trail)}"/>`);
  out.push('</g>');
  if (fov) {
    const [[cx, cz], [l, r]] = fov;
    out.push('<g data-role="camera" stroke="#2563eb" stroke-width="1.5"><title>攝影機</title>');
    out.push(`<polygon data-role="fov" fill="#2563eb" fill-opacity="0.08" points="${pPts([[cx, cz], l, r])}"/>`);
    if (cpath.length) out.push(`<polyline data-role="cam_path" fill="none" stroke-dasharray="4 3" points="${pPts(cpath)}"/>`);
    out.push(`<circle data-role="cam" cx="${pc(cx)}" cy="${pc(cz)}" r="12" fill="#2563eb"/>`);
    out.push('</g>');
  }
  out.push('</svg>');
  return out.join('');
}
const ELEV_VIEWS = { front: [1, 0], side: [0, -1] };
export function elevationSvg(scene, view, t) {     // ＝floor_plan.elevation
  const tt = Number(t) || 0, [ax, az] = ELEV_VIEWS[view] || ELEV_VIEWS.front, vw = ELEV_VIEWS[view] ? view : 'front';
  const objs = (scene.objs || []).filter(o => o.kind !== 'floor');
  const items = [], us = [0], ys = [0];
  for (const o of objs) {
    const rects = clearShape(o, sampleObj(o, tt), tt)[0].map(p => {
      const proj = p.poly.map(([x, z]) => x * ax + z * az), a = Math.min(...proj), b = Math.max(...proj);
      us.push(a, b); ys.push(p.y[0], p.y[1]);
      return [a, b, p.y[0], p.y[1]];
    });
    items.push([o, rects]);
  }
  const cam = scene.cam || {};
  let cp = null;
  if (cam.base) { const c = sampleCam(cam, tt); cp = [c.p[0] * ax + c.p[2] * az, c.p[1]]; us.push(cp[0]); ys.push(cp[1]); }
  const u0 = Math.min(...us) * 100 - PLAN_MARGIN, u1 = Math.max(...us) * 100 + PLAN_MARGIN;
  const top = Math.max(...ys) * 100 + PLAN_MARGIN, bottom = -Math.min(...ys) * 100 + PLAN_MARGIN;
  const out = [`<svg xmlns="http://www.w3.org/2000/svg" viewBox="${gfmt(pyR1(u0))} ${gfmt(pyR1(-top))} ${gfmt(pyR1(u1 - u0))} ${gfmt(pyR1(top + bottom))}" data-unit="cm" data-view=${qattr(vw)}>`];
  out.push(`<line data-role="ground" x1="${gfmt(pyR1(u0))}" y1="0" x2="${gfmt(pyR1(u1))}" y2="0" stroke="#9ca3af" stroke-width="2"/>`);
  out.push('<g data-role="objs" stroke="#111827" stroke-width="1.5">');
  for (const [o, rects] of items) {
    if (!rects.length) continue;
    const hi = Math.max(...rects.map(r => r[3])), name = clearLabel(o);
    out.push(`<g data-id=${qattr(o.id)} data-kind=${qattr(o.kind)} data-top="${pc(hi)}" fill=${qattr(PLAN_COLORS[o.kind] || '#6b7280')} fill-opacity="0.55"><title>${esc(name)}</title>`);
    rects.forEach(([a, b, y0, y1]) => out.push(`<rect x="${pc(a)}" y="${pc(-y1)}" width="${pc(b - a)}" height="${pc(y1 - y0)}"/>`));
    const mid = (Math.min(...rects.map(r => r[0])) + Math.max(...rects.map(r => r[1]))) / 2;
    out.push(`<text x="${pc(mid)}" y="${pc(-hi - 0.04)}" font-size="14" text-anchor="middle" stroke="none" fill="#111827">${esc(name)} ${pc(hi)} 公分</text>`);
    out.push('</g>');
  }
  out.push('</g>');
  if (cp) out.push(`<g data-role="camera" stroke="#2563eb"><title>攝影機</title><circle data-role="cam" cx="${pc(cp[0])}" cy="${pc(-cp[1])}" r="10" fill="#2563eb" data-height="${pc(cp[1])}"/></g>`);
  out.push('</svg>');
  return out.join('');
}

/* ── M7-0 灰模鎖構圖：這個模型收哪幾樣灰模（跟 filming/blockout_frames.slots 同一條規則，tests/test_blockout_send.py 對照） ──
 * caps：{first_frame, last_frame, input_references}，值是 true／false（工作台 modelCaps）或 ok／untested／fail。
 * 首尾幀優先；首尾幀跟參考影片不能一起送，所以只有吃不了首幀、但收參考影片的模型才送運鏡片。尾幀要確定收才送。 */
export function lockSlots(caps) {
  const c = caps || {};
  const yes = (k, strict) => c[k] === true || c[k] === 'ok' || (!strict && c[k] === 'untested');
  if (yes('first_frame', false)) return ['first_frame'].concat(yes('last_frame', true) ? ['last_frame'] : []);
  if (yes('input_references', false)) return ['ref_video'];
  return [];
}
