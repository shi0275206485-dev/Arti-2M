// VJ mode (Blender abstract visuals): plan editor (design stage) and the preview / render players.
// The plan is rows over the bar grid: template, palette, intensity, speed, camera. Saving re-writes shots/vj.json
// on the server and marks preview / render / final cut as out of date.
const VJ_LAYOUT_LABEL = { solo: "轮流（一次一个）", duo: "同框（一左一右）", grid: "全员同框（缩小）", orbit: "环绕（围着中心人物转）" };
const VJ_TPL_LABEL = { particles: "粒子星云", orbit: "几何轨道", helix: "DNA 螺旋", terrain: "合成波山脉",
  cubes: "漂浮方块", spectrum: "环形频谱", tunnel: "霓虹隧道", grid: "LED 方块阵列", lasers: "激光秀", warp: "超空间跃迁",
  trail: "频谱拖尾雕塑", custom: "自定义场景", lightshow: "灯光秀（伪3D场景）", portrait: "律动人物（伪3D）" };
let vjCastList = null;   // the cast library, for the pulse portrait's lead
const VJ_SHAPE_LABEL = { triangle: "三角隧道", ribbon: "扭转丝带", circle: "圆形隧道", square: "方形隧道" };
const VJ_EL_LABEL = { model: "3D 模型", points: "光点", cubes: "方块", streaks: "光线", rings: "光环", wire: "线框体", beams: "激光",
  terrain: "山脉", sun: "太阳", bars: "频谱条", trail: "频谱拖尾", floor: "LED 地板", image: "图片马赛克" };
const VJ_CAM_LABEL = { orbit: "环绕", push: "推近", drift: "摇摆" };
// lead model (plan.hero): every "hero" row shows it in the centre; the row picks its surroundings, finish and motion
VJ_TPL_LABEL.hero = "主角场景";
const VJ_ENV_LABEL = { stage: "黑暗舞台（灯光秀）", nebula: "星尘", halo: "线框光环", rings: "霓虹圆环", sun: "复古太阳", cubes: "方块漂浮", spectrum: "环形频谱",
  warp: "光速穿梭", lasers: "激光", crown: "分身环绕", trail: "频谱拖尾隧道" };
const VJ_MAT_LABEL = { original: "原贴图", chrome: "镜面铬", dark_metal: "暗金属", glossy: "亮漆", neon_rim: "霓虹描边", glow: "发光体" };
const VJ_MOT_LABEL = { spin: "左右摆动", float: "漂浮", breathe: "呼吸", still: "静止", tumble: "翻转" };
const VJ_ACT_LABEL = { mouth: "张嘴唱", eyes: "眼睛激光", nod: "点头", glitch: "故障撕裂" };
const VJ_TPL_ENV = { particles: "nebula", orbit: "halo", helix: "rings", terrain: "sun", cubes: "cubes", spectrum: "spectrum",
  tunnel: "warp", grid: "cubes", lasers: "lasers", warp: "warp", trail: "trail", custom: "nebula" };
let vjHeroPick = null;   // the VJ maker's lead model

let vjEdit = null;   // {pid, plan (working copy), dirty, msg}

const VJ_SYM = { circle: ["●", "圆形"], star: ["★", "五角星"], pentagon: ["⬠", "五边形"], ring: ["○", "圆环"], triangle: ["△", "三角"], heart: ["♥", "爱心"],
  hexagon: ["⬡", "六边形"], bolt: ["ϟ", "闪电"], target: ["◎", "靶心"], diamond: ["◇", "菱形"], moon: ["☾", "月牙"], pentagram: ["⛤", "线条五芒星"],
  plus: ["✚", "十字"], sun: ["☀", "太阳"], cross: ["✖", "叉"], spiral: ["@", "螺旋"], dots: ["⁙", "圆点阵"], note: ["♫", "音符"] };
const VJ_LAY = { chase: "依次追着亮", pair: "左右成对再到中间", big: "一个超大的", row: "一排五个", floor: "打在地面" };
const VJ_GOBO = [[0, "不用"], [0.25, "少（每 4 小节一次）"], [0.5, "一半（隔一小节）"], [0.75, "多"], [1, "全部"]];
const VJ_RATE = { slow: "慢", normal: "正常（高能段一拍两下）", fast: "快（高能段一拍四下）" };
const VJ_FADE = { short: "短促", normal: "正常", long: "拖长" };

// the light show's lighting: settings for the whole show (plan.lighting); one part's own ones are in its row (r.light)
function vjLightPanel(plan) {
  const L = data.vj.light, li = plan.lighting || { engine: "mesh" }, dark = li.engine === "dark", busy = data.vj.busy;
  const sel = (k, opts) => `<select data-li="${k}" style="width:auto">${opts.map(([v, l]) => `<option value="${v}" ${String(v) === String(li[k]) ? "selected" : ""}>${esc(t(l))}</option>`).join("")}</select>`;
  const range = (k, lab, min, max, step) => `<label class="row">${t(lab)} <input type="range" data-li="${k}" min="${min}" max="${max}" step="${step}" value="${li[k]}"> <span>${Math.round(li[k] * 100)}%</span></label>`;
  const on = (k, x) => !(li[k] || []).length || li[k].includes(x);
  const tryF = data.state.vj?.light_try;
  const parts = plan.rows.filter((r) => r.template === "lightshow");
  const tryBar = parts.some((r) => r.first_bar === vjEdit.tryBar) ? vjEdit.tryBar : (parts.find((r) => r.intensity >= 0.8) || parts[0] || {}).first_bar;
  const paint = li.engine === "mesh" ? "" : L.missing
    ? t("还有 {0} 张灯光图要画（共 {1} 张，约 {2} 分钟），第一次试看或渲染时自动画，画完一直能用。", L.missing, L.total, Math.max(1, Math.round(L.missing * L.paint_s / 60)))
    : L.total ? t("灯光图已画好（{0} 张）：改下面的设置不用重新出图，只重新渲染。改配色要重画那一段的图。", L.total) : "";
  return `<div class="vjprops vjlight"><div class="row"><b>${t("打光方式")}</b>
      ${sel("engine", [["dark", "黑暗中逐处打光（推荐）"], ["full", "整个场景亮着，每拍换灯"], ["mesh", "旧版：Blender 伪3D 场景"]])}
      <span class="muted small">${paint}</span></div>
    ${li.engine === "mesh" ? `<span class="muted small">${t("旧版直接照亮伪3D 模型，画面较糊，但镜头幅度大，场景里的物体能动。")}</span>` : ""}
    ${(plan.backdrop?.props || []).length && li.engine !== "mesh" ? `<span class="muted small">⚠ ${t("这种打光方式里，场景中的物体不会动；要让它动请选「旧版」。")}</span>` : ""}
    ${dark ? `<div class="row">${range("base", "底色亮度", 0, 0.4, 0.01)}
      <label class="row">${t("打光速度")} ${sel("rate", Object.entries(VJ_RATE))}</label>
      <label class="row">${t("灯灭得多快")} ${sel("fade", Object.entries(VJ_FADE))}</label></div>
    <div class="row">${range("beams", "光柱", 0, 2, 0.1)}
      <label class="row"><input type="checkbox" data-li="flash" ${li.flash ? "checked" : ""}> ${t("高能段每小节第一下全场亮")}</label></div>
    <div class="row"><label class="row">${t("图案光")} ${sel("gobo", VJ_GOBO)}</label>
      ${range("bright", "图案亮度", 0.3, 2, 0.1)}
      <label class="row"><input type="checkbox" data-li="spin" ${li.spin ? "checked" : ""}> ${t("图案慢慢转动")}</label></div>
    ${li.gobo > 0 ? `<div class="row vjsyms"><span class="muted">${t("图案")}</span>${L.symbols.map((k) => `<button type="button" data-sym="${k}" class="${on("symbols", k) ? "on" : ""}" aria-pressed="${on("symbols", k)}" title="${esc(t(VJ_SYM[k][1]))}"><i>${VJ_SYM[k][0]}</i>${esc(t(VJ_SYM[k][1]))}</button>`).join("")}
      <button type="button" data-symall>${t("全选")}</button></div>
    <div class="row vjsyms"><span class="muted">${t("排法")}</span>${L.layouts.map((k) => `<button type="button" data-lay="${k}" class="${on("layouts", k) ? "on" : ""}" aria-pressed="${on("layouts", k)}">${esc(t(VJ_LAY[k]))}</button>`).join("")}</div>` : ""}` : ""}
    ${li.engine !== "mesh" && parts.length ? `<div class="row"><b>${t("试看 8 秒")}</b>
      <select id="vjtrybar" style="width:auto">${parts.map((r) => `<option value="${r.first_bar}" ${r.first_bar === tryBar ? "selected" : ""}>${t("小节")} ${r.first_bar}–${r.last_bar} ${esc(vjSection(r.first_bar))}</option>`).join("")}</select>
      <button id="vjtry" ${busy || !plan.backdrop?.dir ? "disabled" : ""}>${busy ? t("处理中…") : t("试看")}</button>
      <span class="muted small">${t("用现在的设置（不用先保存）渲染几秒带音乐的小样，约半分钟。")}</span></div>
      ${tryF ? `<video controls src="${F(tryF.file)}" style="width:100%;max-width:640px;border-radius:8px;display:block"></video>
        <span class="muted small">${t("最近一次试看：从第 {0} 小节开始", tryF.bar)}</span>` : ""}` : ""}</div>`;
}

function bindVjLight(box, plan, touch) {
  const el = box.querySelector(".vjlight");
  if (!el) return;
  const L = data.vj.light, li = () => plan.lighting ||= { ...structuredClone(L.defaults), engine: "mesh" };
  const changed = () => { touch(); $("#vjsave").disabled = false; };
  el.querySelectorAll("[data-li]").forEach((x) => {
    const k = x.dataset.li;
    x[x.type === "range" ? "oninput" : "onchange"] = () => {
      li()[k] = x.type === "checkbox" ? x.checked : x.type === "range" || k === "gobo" ? +x.value : x.value;
      changed();
      if (x.type === "range") x.nextElementSibling.textContent = Math.round(+x.value * 100) + "%";
      else renderVj();
    };
  });
  const toggle = (k, name, all) => {   // an empty list means all of them; the last one stays on
    const cur = li()[k].length ? li()[k] : all, next = cur.includes(name) ? cur.filter((x) => x !== name) : [...cur, name];
    if (!next.length) return;
    li()[k] = next.length === all.length ? [] : next; changed(); renderVj();
  };
  el.querySelectorAll("[data-sym]").forEach((b) => b.onclick = () => toggle("symbols", b.dataset.sym, L.symbols));
  el.querySelectorAll("[data-lay]").forEach((b) => b.onclick = () => toggle("layouts", b.dataset.lay, L.layouts));
  const all = el.querySelector("[data-symall]"); if (all) all.onclick = () => { li().symbols = []; changed(); renderVj(); };
  $("#vjtrybar") && ($("#vjtrybar").onchange = (e) => { vjEdit.tryBar = +e.target.value; });
  $("#vjtry") && ($("#vjtry").onclick = async (e) => {
    const bar = +$("#vjtrybar").value, r = plan.rows.find((x) => x.first_bar === bar) || {};
    if (!(data.vj.plan.rows || []).some((x) => x.first_bar === bar)) return alert(t("这一段是新拆出来的，先保存方案再试看。"));
    try { await api(`/api/projects/${cur}/vj/light_try`, { bar, lighting: li(), light: r.light || null }); }
    catch (err) { let m = err.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
    vjEdit.tryBar = bar; e.target.disabled = true; e.target.textContent = t("处理中…");
  });
}

// one part's own lighting: unset = like the whole show
function vjRowLight(r, plan) {
  if (plan.lighting?.engine !== "dark") return "";
  const own = r.light || {}, S = data.vj.light.symbols;
  const pick = (k, opts) => `<select data-rl="${k}" style="width:auto"><option value="">${t("同整体")}</option>${opts.map(([v, l]) => `<option value="${v}" ${own[k] !== undefined && String(own[k]) === String(v) ? "selected" : ""}>${esc(t(l))}</option>`).join("")}</select>`;
  return `<label class="row" style="white-space:nowrap">${t("图案光")} ${pick("gobo", VJ_GOBO)}</label>
    <label class="row" style="white-space:nowrap">${t("打光速度")} ${pick("rate", Object.entries(VJ_RATE))}</label>
    <details class="vjsyms" ${(own.symbols || []).length ? "open" : ""}><summary>${t("这段的图案")}${(own.symbols || []).length ? "" : ` · ${t("同整体")}`}</summary><div class="row">${S.map((k) => `<button type="button" data-rsym="${k}" class="${(own.symbols || []).includes(k) ? "on" : ""}" aria-pressed="${(own.symbols || []).includes(k)}" title="${esc(t(VJ_SYM[k][1]))}"><i>${VJ_SYM[k][0]}</i></button>`).join("")}</div></details>`;
}

function vjBarTime(i) {
  const b = (data.vj?.bars || []).find((x) => x[0] === i);
  return b ? b[1] : 0;
}
function vjSection(i) {
  const b = (data.vj?.bars || []).find((x) => x[0] === i);
  const s = b && (data.vj?.sections || []).find((x) => x.index === b[2]);
  return s ? s.name : "";
}
function fmtT(s) { const m = Math.floor(s / 60); return `${m}:${String(Math.floor(s % 60)).padStart(2, "0")}`; }

function vjPanel(stage) {
  const st = data.state, v = st.vj || {};
  if (stage === "design") return `<div id="vjmodels"></div><div id="vjplan"></div>` + actionsBar(stage,
    `<button data-act="regen_design" data-confirm="${esc(t("重新让模型设计整个 VJ 方案？当前修改会丢失。"))}">${t("重新设计方案")}</button>`);
  if (stage === "frames" && !v.preview) return `<p class="muted">${t("VJ 不做低清预览：方案保存后直接渲染高清，节省一遍渲染时间。")}</p>` + actionsBar(stage);
  if (stage === "frames") {
    return (v.preview ? `<video controls src="${F(v.preview)}" style="width:100%;border-radius:8px;display:block"></video>
      <p class="muted">${t("低清预览（带音乐）：确认画面和节奏后再渲染高清。想改就回到「VJ 方案」改完保存，再重新预览。")}</p>`
      : `<p class="muted">${t("用 Blender 按方案渲染一版低清预览（带音乐），整首歌通常 1–3 分钟。")}</p>`) + actionsBar(stage,
      v.preview && st.stages.frames.status !== "running" ? `<button data-run="frames">${t("重新渲染预览")}</button>` : "");
  }
  if (stage === "videos") {
    return (v.render ? `<video controls muted src="${F(v.render)}" style="width:100%;border-radius:8px;display:block"></video>
      <p class="muted">${t("高清渲染（无声）：下一步成片会配上歌曲、字幕和调色。")}</p>`
      : `<p class="muted">${t(data.vj?.plan?.lighting && data.vj.plan.lighting.engine !== "mesh" ? "按成片尺寸渲染整首歌：先画缺的灯光图，再跟着节奏混光（3 分钟的歌约 15 分钟；没改过的段落直接用上次的）。" : "用 Blender EEVEE 按成片尺寸渲染整首歌。")}</p>`) + actionsBar(stage,
      v.render && st.stages.videos.status !== "running" ? `<button data-run="videos">${t("重新渲染")}</button>` : "");
  }
  if (stage === "refs") return `<p class="muted">${t("VJ 模式没有成员，这一步自动跳过。")}</p>` + actionsBar(stage);
  return "";
}

function initVj() {
  loadModels();
  const box = $("#vjplan");
  if (!box) return;
  const plan = data.vj?.plan;
  if (!plan) { box.innerHTML = `<p class="muted">${t("还没有方案：先运行这一步。")}</p>`; return; }
  if (!vjEdit || vjEdit.pid !== cur || !vjEdit.dirty) vjEdit = { pid: cur, plan: structuredClone(plan), dirty: false, msg: "" };
  renderVj();
}

function renderVj() {
  const box = $("#vjplan");
  if (!box || !vjEdit) return;
  const { plan } = vjEdit, cams = data.vj.cameras;
  if (!("hero" in plan)) plan.hero = data.vj.hero || null;
  const pmode = plan.kind === "portrait" || plan.rows.some((r) => r.template === "portrait");
  const tpls = [...(pmode ? ["portrait"] : []), ...(plan.hero ? ["hero"] : []), ...Object.keys(data.vj.templates), "custom"];
  const opt = (list, val, lab) => list.map((k) => `<option value="${k}" ${k === val ? "selected" : ""}>${esc(t(lab[k] || k))}</option>`).join("");
  const ready = vjModels.filter((m) => !m.status), lead = ready.find((m) => m.id === plan.hero);
  const show = plan.kind === "lightshow" || plan.rows.some((r) => r.template === "lightshow");
  const bd = plan.backdrop || {};
  const rl = data.vj.room_labels || {}, ownKeys = data.vj.own_scenes || [], vars = bd.variants || {};
  const owns = ownKeys.filter((k) => vars[k]);
  const roomName = (k) => ownKeys.includes(k) ? t("场景 {0}", k.slice(1)) : k ? t(rl[k] || k) : t(owns.length ? "场景 1（原始）" : "原始场景");
  const rowRooms = (r) => r.rooms && r.rooms.length ? r.rooms : [r.room || ""];
  const usedBy = (k) => plan.rows.filter((r) => r.template === "lightshow" && rowRooms(r).includes(k)).map((r) => `${r.first_bar}–${r.last_bar}`).join(", ");
  let h = show ? `<div class="vjbackdrop">
      ${bd.dir ? `<img src="${F(bd.dir + "/image.png")}" title="${esc(t("灯光秀的场景（伪3D背景）"))}">` : `<div class="muted">${t("场景还没生成：保存方案时生成。")}</div>`}
      <div class="col" style="flex:1;min-width:280px">
        <b>${t("灯光秀场景")} · ${roomName("")}</b> <span class="muted small">${usedBy("") ? t("小节") + " " + esc(usedBy("")) : ""}</span>
        <span class="muted small">${t("一张空场景图转成伪3D，全程黑暗，隐藏的灯随节奏照亮墙、柱子、地面、窗户和中央的标志；安静段少量灯慢慢走，高能段两组灯快切 + 频闪，drop 全亮。主歌、副歌等每种段落用同一个房间换一套材质（下面），前奏 / 尾奏用原始场景；换场景都在黑场里切。")}</span>
        <textarea id="vjbdprompt" rows="3" placeholder="${esc(t("场景提示词（英文，描述空的室内空间）"))}">${esc(bd.prompt || "")}</textarea>
        <div class="row"><input id="vjbdidea" placeholder="${esc(t("一句话换场景，例如：哥特教堂、废弃地铁站、未来机库"))}" style="flex:1;min-width:220px">
          <button id="vjbdgo" ${data.vj.busy ? "disabled" : ""}>${data.vj.busy ? t("正在生成场景…（约 1.5 分钟，见下方日志）") : t("重新生成场景")}</button></div>
        ${bd.variants ? `<span class="muted small">${t("换原始场景后，各段落的变体会按新房间重新生成。")}</span>` : ""}
      </div></div>
    ${[...owns, ...Object.keys(vars).filter((k) => !owns.includes(k))].map((k) => [k, vars[k]]).map(([k, v]) => `<div class="vjbackdrop vjvariant" data-room="${esc(k)}">
      ${v.dir ? `<img src="${F(v.dir + "/image.png")}">` : `<div class="muted">${t("还没生成：保存方案时生成（约 1 分钟）。")}</div>`}
      <div class="col" style="flex:1;min-width:280px">
        <b>${esc(roomName(k))}</b> <span class="muted small">${usedBy(k) ? t("小节") + " " + esc(usedBy(k)) : t("没有段落用它")}</span>
        <textarea data-vprompt rows="3" placeholder="${esc(t(owns.includes(k) ? "场景提示词（英文，描述空的室内空间）" : "这个段落的房间（英文：同一个房间，换材质）"))}">${esc(v.prompt || "")}</textarea>
        <div class="row"><input data-videa placeholder="${esc(t(owns.includes(k) ? "一句话换场景，例如：哥特教堂、废弃地铁站、未来机库" : "一句话改，例如：长满藤蔓、全是镜面瓷砖、红砖教堂风"))}" style="flex:1;min-width:220px">
          <button data-vgo ${data.vj.busy ? "disabled" : ""}>${data.vj.busy ? t("正在生成场景…（约 1 分钟，见下方日志）") : t("重新生成这个场景")}</button>
          ${owns.includes(k) ? `<button data-vdel ${data.vj.busy ? "disabled" : ""}>${t("删除")}</button>` : ""}</div>
      </div></div>`).join("")}
    ${bd.prompt && owns.length < ownKeys.length ? `<div class="vjbackdrop vjsceneadd"><div class="col" style="flex:1">
      <b>${t("添加场景")}</b>
      <div class="row"><input id="vjscidea" placeholder="${esc(t("另一个地方（可空：由模型按画面想法设计一个不同的场景）"))}" style="flex:1;min-width:260px">
        <button id="vjscadd" ${data.vj.busy ? "disabled" : ""}>${data.vj.busy ? t("处理中…") : t("添加")}</button></div>
      <span class="muted small">${t("和换材质不同，这是完全另一个地方（最多 {0} 个场景，每个约 1.5 分钟）。新场景会加入副歌等高能段的轮换；其他段落在下面方案表里勾选。", ownKeys.length + 1)}</span></div></div>` : ""}
    ${vjLightPanel(plan)}
    <div class="vjprops"><div class="row"><b>${t("让场景里的物体动起来")}</b>
      <input id="vjpropt" value="${esc((bd.props || [])[0]?.text || "")}" placeholder="${esc(t("物体（英文），例如 bell、chandelier、christmas tree"))}" style="flex:1;min-width:200px">
      <select id="vjpropm">${[["swing", "悬挂摆动（跟着拍子左右摆）"], ["sway", "立着摇晃（从底部慢慢晃）"], ["pulse", "随底鼓弹一下"]].map(([k, l]) => `<option value="${k}" ${((bd.props || [])[0]?.motion || "swing") === k ? "selected" : ""}>${t(l)}</option>`).join("")}</select>
      <button id="vjpropgo" ${data.vj.busy ? "disabled" : ""}>${data.vj.busy ? t("处理中…") : t("应用")}</button>
      ${(bd.props || []).length ? `<button id="vjpropoff" ${data.vj.busy ? "disabled" : ""}>${t("不动了")}</button>` : ""}</div>
      <span class="muted small">${t("每个场景里用 SAM3 把它抠出来、补上它后面的墙（每个场景约 1.5 分钟），渲染时它按音乐动（幅度随音量，底鼓加一下）；在哪些段落动，在下面方案表每段的「在这段动」里勾选（默认只在副歌等高能量段）。目前每个场景一个物体。")}${owns.length ? " " + t("添加的场景：提示词里写了这个物体（英文）才会抠，否则那个场景不动。") : ""}</span></div>` : "";
  const leads = plan.portraits || (plan.portrait ? [{ ...plan.portrait, key: "a" }] : []);
  const leadName = (k) => t("人物 {0}", k.toUpperCase());
  if (pmode) {
    const busy = data.vj.busy, maxL = data.vj.max_leads || 4;
    if (vjCastList === null) { vjCastList = []; fetch("/api/cast").then((r) => r.json()).then((l) => { vjCastList = l; renderVj(); }).catch(() => {}); }
    const castSel = (val) => `<select data-pcast ${busy ? "disabled" : ""}><option value="">${esc(t("不用（按提示词生成）"))}</option>
      ${vjCastList.map((c) => `<option value="${esc(c.id)}" ${c.id === val ? "selected" : ""}>${esc(c.name)}</option>`).join("")}</select>`;
    h += `<div class="muted small">${t("这些图转成伪3D 悬浮在黑色空间：随低音呼吸缩放、底鼓闪亮，安静段镜头慢慢绕着人物摆，副歌每 2 小节换机位、每小节换颜色，背后彩虹光晕、光线和星点。下面每段可调强度（闪亮和缩放幅度）、速度（颜色和镜头的快慢）和镜头。")}
      ${t("多个人物：每段选出场的人物，选了几个就按「每 N 小节换人」在小节线上切换（短暂交叉淡化 + 闪光）。")}
      ${t("朝向：同框时两人自动面对面，全员同框时两边的人朝里；轮流出场时每次换人换一个方向。")}</div>`;
    leads.forEach((pt) => {
      h += `<div class="vjbackdrop vjlead2" data-lead="${esc(pt.key)}">
        ${pt.dir ? `<img src="${F(pt.dir + "/image.png")}" title="${esc(t("主人物（伪3D）"))}">` : `<div class="muted">${t("还没生成：保存方案时生成（约 2 分钟）。")}</div>`}
        <div class="col" style="flex:1;min-width:280px">
          <div class="row"><b>${esc(leadName(pt.key))}</b> <span class="muted small">${esc(vjLeadParts(plan, pt.key) || t("没有段落用它"))}</span>
            <label class="row" style="white-space:nowrap">${t("角色库")} ${castSel(pt.cast)}</label>
            <label class="row" style="white-space:nowrap" title="${esc(t("镜像这张图。同屏时会自动让人物面对面，翻转只是把它原本的朝向反过来。"))}"><input type="checkbox" data-pflip ${pt.flip ? "checked" : ""}> ${t("左右翻转")}</label>
            ${pt.facing ? `<span class="muted small">${t({ left: "原图朝左", right: "原图朝右", front: "原图朝前" }[pt.facing] || "")}</span>` : ""}</div>
          <textarea data-pprompt rows="3" placeholder="${esc(t("主人物提示词（英文，只写人物本身，背景自动是纯黑）"))}">${esc(pt.prompt || "")}</textarea>
          <div class="row"><input data-pidea placeholder="${esc(t("一句话换人物，例如：戴狐狸面具的女孩、机械武士、发光的鹿"))}" style="flex:1;min-width:220px">
            <button data-pgo ${busy ? "disabled" : ""}>${busy ? t("正在生成…（约 2 分钟，见下方日志）") : t("按提示词生成")}</button>
            <button data-pseed ${busy ? "disabled" : ""} title="${esc(t("同一个提示词，换个种子再画一张"))}">${t("换一张")}</button>
            ${leads.length > 1 ? `<button data-pdel ${busy ? "disabled" : ""}>${t("删除")}</button>` : ""}</div>
        </div></div>`;
    });
    if (leads.length < maxL) h += `<div class="vjbackdrop vjleadnew"><div class="col" style="flex:1">
        <b>${t("添加人物")}</b>
        <div class="row"><input id="vjpnewidea" placeholder="${esc(t("新人物（可空：由模型按画面想法另设计一个，风格统一）"))}" style="flex:1;min-width:260px">
          <label class="row" style="white-space:nowrap">${t("角色库")} ${castSel("").replace("data-pcast", 'id="vjpnewcast"')}</label>
          <button id="vjpadd" ${busy ? "disabled" : ""}>${busy ? t("处理中…") : t("添加")}</button></div>
        <span class="muted small">${t("新人物会加入副歌等高能段的切换；其他段落在下面方案表里勾选。")}</span></div></div>`;
  }
  h += (show && !plan.hero) || pmode ? "" : `<div class="vjlead">${lead && lead.thumb ? `<img src="/modelfiles/${encodeURIComponent(lead.id)}/thumb.jpg">` : ""}
    <label>${t("主角模型")} <select id="vjhero"><option value="">${t("不用主角（纯抽象）")}</option>
    ${ready.map((m) => `<option value="${esc(m.id)}" ${m.id === plan.hero ? "selected" : ""}>${esc(m.name)}</option>`).join("")}</select></label>
    <span class="muted small">${plan.hero ? t("「主角场景」的段落里主角在画面中央；换主角后保存即可。") : t("选一个模型做主角，让它贯穿整首。")}</span></div>`;
  h += `<p class="muted">${esc(plan.idea || "")}</p>
    <div class="boardbar"><input id="vjchat" placeholder="${esc(t("一句话让模型改方案，例如：副歌更炸，整体换成红橙色"))}" style="flex:1;min-width:260px">
    <button id="vjchatgo">${t("让模型改")}</button>
    <label class="row">${t("背景")} <input type="color" id="vjbg" value="${esc(plan.background || "#05020c")}"></label></div>
    <div class="tablewrap"><table class="vjtable"><tr>${["小节", "时间", "段落", "模板", "配色", "强度", "速度", "镜头", ""].map((x) => `<th>${t(x)}</th>`).join("")}</tr>`;
  plan.rows.forEach((r, i) => {
    h += `<tr data-i="${i}"><td>${r.first_bar}–${r.last_bar}</td><td>${fmtT(vjBarTime(r.first_bar))}</td><td>${esc(vjSection(r.first_bar))}</td>
      <td><select data-k="template">${opt(tpls, r.template, VJ_TPL_LABEL)}</select></td>
      <td class="pal">${r.palette.map((c, k) => `<input type="color" data-pal="${k}" value="${esc(c)}">`).join("")}
        ${r.palette.length < 4 ? `<button data-addc title="${esc(t("加一种颜色"))}">+</button>` : ""}${r.palette.length > 2 ? `<button data-delc title="${esc(t("去掉最后一种颜色"))}">−</button>` : ""}</td>
      <td><input type="range" min="0.1" max="1" step="0.05" data-k="intensity" value="${r.intensity}"> <span>${r.intensity}</span></td>
      <td><input type="range" min="0.4" max="2" step="0.1" data-k="speed" value="${r.speed}"> <span>${r.speed}</span></td>
      <td><select data-k="camera">${opt(cams, r.camera, VJ_CAM_LABEL)}</select></td>
      <td>${r.last_bar > r.first_bar ? `<button data-split title="${esc(t("从中间拆成两段"))}">✂</button>` : ""}${i > 0 ? `<button data-merge title="${esc(t("并入上一段"))}">⤒</button>` : ""}</td></tr>`;
    if (r.template === "custom") h += vjCustomRow(r, i);
    if (r.template === "lightshow" && bd.prompt) {
      const on = rowRooms(r);
      const keys = [...new Set(["", ...owns, ...Object.keys(vars), ...on])], more = Object.keys(rl).filter((k) => !keys.includes(k));
      h += `<tr class="vjcustom" data-h="${i}"><td></td><td colspan="8"><div class="row" style="flex-wrap:wrap">
        <span class="muted" style="white-space:nowrap">${t("场景")}</span>${keys.map((k) => `<label class="row" style="white-space:nowrap"><input type="checkbox" data-rk="${esc(k)}" ${on.includes(k) ? "checked" : ""}> ${esc(roomName(k))}${k && !vars[k] ? " " + t("（保存时生成）") : ""}</label>`).join("")}
        ${more.length ? `<select data-rmore style="width:auto"><option value="">${esc(t("＋ 换材质的场景…"))}</option>${more.map((k) => `<option value="${esc(k)}">${esc(roomName(k))}</option>`).join("")}</select>` : ""}
        ${on.length > 1 ? `<label class="row" style="white-space:nowrap">${t("每")} <select data-hk="room_every" style="width:auto">${(data.vj.room_every || [2, 4, 8, 16]).map((n) => `<option value="${n}" ${n === (r.room_every || 4) ? "selected" : ""}>${n}</option>`).join("")}</select> ${t("小节换场景")}</label>` : ""}
        ${(bd.props || []).length ? `<label class="row" style="white-space:nowrap"><input type="checkbox" data-propon ${(typeof r.prop_on === "boolean" ? r.prop_on : (["chorus", "drop"].includes(r.room) || r.intensity >= 0.8)) ? "checked" : ""}> ${esc(t("{0} 在这段动", bd.props[0].text))}</label>` : ""}
        <span class="muted small">${t("勾选多个场景，这一段就在它们之间轮换，在黑场里切。")}</span></div>
        ${plan.lighting?.engine === "dark" ? `<div class="row" style="flex-wrap:wrap">${vjRowLight(r, plan)}</div>` : ""}</td></tr>`;
    }
    if (r.template === "portrait" && leads.length) {
      const on = r.leads && r.leads.length ? r.leads : [leads[0].key];
      const lay = r.layout || "solo";
      // one lead: alone, or copies of itself circling it; several: every layout
      const lays = (data.vj.lead_layouts || ["solo", "duo", "grid", "orbit"]).filter((k) => on.length > 1 || k === "solo" || k === "orbit");
      const ctr = on.includes(r.center) ? r.center : on[0];
      h += `<tr class="vjcustom" data-h="${i}"><td></td><td colspan="8"><div class="row">
        ${leads.length > 1 ? `<span class="muted">${t("出场人物")}</span>${leads.map((pt) => `<label class="row"><input type="checkbox" data-lk="${esc(pt.key)}" ${on.includes(pt.key) ? "checked" : ""}> ${esc(leadName(pt.key))}</label>`).join("")}` : ""}
        <label class="row" style="white-space:nowrap">${t("同屏")} <select data-hk="layout" style="width:auto">${lays.map((k) => `<option value="${k}" ${k === lay ? "selected" : ""}>${t(VJ_LAYOUT_LABEL[k] || k)}</option>`).join("")}</select></label>
        ${lay === "orbit" ? `${on.length > 1 ? `<label class="row" style="white-space:nowrap">${t("中心")} <select data-hk="center" style="width:auto">${on.map((k) => `<option value="${esc(k)}" ${k === ctr ? "selected" : ""}>${esc(leadName(k))}</option>`).join("")}</select></label>` : ""}
          <label class="row" style="white-space:nowrap">${t("分身数")} <select data-hk="orbit_n" style="width:auto">${(data.vj.orbit_n || [1, 2, 3, 4, 5, 6, 8, 10, 12]).map((n) => `<option value="${n}" ${n === (r.orbit_n || 6) ? "selected" : ""}>${n}</option>`).join("")}</select></label>
          <span class="muted small">${on.length > 1 ? t("其余出场人物复制成这么多个，绕着中心人物转。") : t("这个人物复制成这么多个小分身，绕着自己转。")}</span>`
        : on.length > 1 && !(lay === "duo" && on.length === 2) ? `<label class="row" style="white-space:nowrap">${t("每")} <select data-hk="switch" style="width:auto">${(data.vj.switch_bars || [1, 2, 4, 8]).map((n) => `<option value="${n}" ${n === (r.switch || 2) ? "selected" : ""}>${n}</option>`).join("")}</select> ${t({ solo: "小节换人", duo: "小节换一对", grid: "小节换位" }[lay])}</label>` : ""}
      </div></td></tr>`;
    }
    if (r.template === "trail") h += `<tr class="vjcustom" data-h="${i}"><td></td><td colspan="8"><div class="row">
      <label>${t("形状")} <select data-hk="shape">${opt(data.vj.trail_shapes || [], r.shape, VJ_SHAPE_LABEL)}</select></label>
      <span class="muted small">${t("每一刻的频谱是一圈方块，越早的越远并扭转；镜头选「推近」时从隧道里面往里看。")}</span></div></td></tr>`;
    if (r.template === "hero") h += `<tr class="vjcustom" data-h="${i}"><td></td><td colspan="8"><div class="row">
      <label>${t("主角周围")} <select data-hk="env">${opt(data.vj.hero_envs, r.env, VJ_ENV_LABEL)}</select></label>
      <label>${t("材质")} <select data-hk="material">${opt(data.vj.materials, r.material, VJ_MAT_LABEL)}</select></label>
      <label>${t("动作")} <select data-hk="hero_motion">${opt(data.vj.hero_motions, r.hero_motion, VJ_MOT_LABEL)}</select></label>
      <span class="muted">${t("表演")}</span>${(data.vj.hero_acts || []).map((a) => {
        const need = (a === "mouth" && !lead?.rig?.mouth) || (a === "eyes" && !(lead?.rig?.eyes || []).length);
        return `<label class="row" title="${esc(need ? t("模型库里还没标出这个模型的眼睛 / 嘴") : "")}" style="${need ? "opacity:.45" : ""}"><input type="checkbox" data-act="${a}" ${(r.acts || []).includes(a) ? "checked" : ""}> ${t(VJ_ACT_LABEL[a] || a)}</label>`;
      }).join("")}</div></td></tr>`;
  });
  h += `</table></div><div class="actions"><button class="primary" id="vjsave" ${vjEdit.dirty ? "" : "disabled"}>${t("保存方案")}</button>
    ${vjEdit.dirty ? `<button id="vjundo">${t("放弃修改")}</button>` : ""}<span class="muted">${esc(vjEdit.msg)}</span></div>`;
  box.innerHTML = h;
  const touch = () => { vjEdit.dirty = true; vjEdit.msg = t("有未保存的修改"); };
  bindVjLight(box, plan, touch);
  box.querySelectorAll("tr[data-i]").forEach((tr) => {
    const r = plan.rows[+tr.dataset.i];
    tr.querySelectorAll("[data-k]").forEach((el) => el.oninput = () => {
      r[el.dataset.k] = el.type === "range" ? +el.value : el.value;
      if (el.type === "range") el.nextElementSibling.textContent = el.value;
      touch(); $("#vjsave").disabled = false;
    });
    tr.querySelectorAll("[data-pal]").forEach((el) => el.oninput = () => { r.palette[+el.dataset.pal] = el.value; touch(); $("#vjsave").disabled = false; });
    const add = tr.querySelector("[data-addc]"); if (add) add.onclick = () => { r.palette.push(r.palette[r.palette.length - 1]); touch(); renderVj(); };
    const del = tr.querySelector("[data-delc]"); if (del) del.onclick = () => { r.palette.pop(); touch(); renderVj(); };
    const sp = tr.querySelector("[data-split]"); if (sp) sp.onclick = () => {
      const i = +tr.dataset.i, mid = Math.floor((r.first_bar + r.last_bar + 1) / 2);
      plan.rows.splice(i + 1, 0, { ...structuredClone(r), first_bar: mid });
      r.last_bar = mid - 1; touch(); renderVj();
    };
    tr.querySelectorAll("[data-k=template]").forEach((el) => el.addEventListener("change", () => {
      if (r.template === "custom" && !r.custom_idea) r.custom_idea = "";
      if (r.template === "hero") { r.env ||= "stage"; r.material ||= "original"; r.hero_motion ||= "spin"; }
      if (r.template === "trail") r.shape ||= "triangle";
      renderVj();
    }));
    const mg = tr.querySelector("[data-merge]"); if (mg) mg.onclick = () => {
      const i = +tr.dataset.i; plan.rows[i - 1].last_bar = r.last_bar; plan.rows.splice(i, 1); touch(); renderVj();
    };
  });
  box.querySelectorAll("tr[data-c]").forEach((tr) => {
    const r = plan.rows[+tr.dataset.c];
    const idea = tr.querySelector("[data-idea]");
    idea.oninput = () => { r.custom_idea = idea.value; delete r.scene; delete r.stills; touch(); $("#vjsave").disabled = false; };
    const go = tr.querySelector("[data-rescene]");
    if (go) go.onclick = async () => {
      if (vjEdit.dirty) return alert(t("先保存方案，再重做场景。"));
      const message = tr.querySelector("[data-scenemsg]").value.trim();
      try { await api(`/api/projects/${cur}/vj/scene`, { idea: r.custom_idea, message }); }
      catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
      go.disabled = true; go.textContent = t("模型正在重做场景…（见下方日志）");
    };
  });
  box.querySelectorAll("tr[data-h]").forEach((tr) => {
    const r = plan.rows[+tr.dataset.h];
    tr.querySelectorAll("[data-hk]").forEach((el) => el.onchange = () => { r[el.dataset.hk] = ["switch", "orbit_n", "room_every"].includes(el.dataset.hk) ? +el.value : el.value; touch(); $("#vjsave").disabled = false;
      if (el.dataset.hk === "layout") { if (r.layout === "orbit") { r.orbit_n ||= 6; r.center ||= (r.leads || [])[0]; } else if ((r.leads || []).length < 2) delete r.layout; renderVj(); } });
    tr.querySelectorAll("[data-lk]").forEach((el) => el.onchange = () => {
      const on = [...tr.querySelectorAll("[data-lk]:checked")].map((x) => x.dataset.lk);
      if (!on.length) { el.checked = true; return; }   // a part needs a lead
      r.leads = on; if (on.length > 1) { r.switch ||= 2; r.layout ||= "solo"; } else if (r.layout !== "orbit") delete r.layout; touch(); renderVj();
    });
    const setRooms = (rs) => {
      r.room = rs[0]; if (rs.length > 1) { r.rooms = rs; r.room_every ||= 4; } else { delete r.rooms; delete r.room_every; }
      touch(); renderVj();
    };
    tr.querySelectorAll("[data-rk]").forEach((el) => el.onchange = () => {   // the order stays; a newly ticked one goes last
      const rs = rowRooms(r).filter((k) => k !== el.dataset.rk);
      if (el.checked) rs.push(el.dataset.rk);
      if (!rs.length) { el.checked = true; return; }   // a part needs a room
      setRooms(rs);
    });
    const setLight = (k, v) => {
      const l = { ...(r.light || {}) };
      if (v === "" || (Array.isArray(v) && !v.length)) delete l[k]; else l[k] = v;
      if (Object.keys(l).length) r.light = l; else delete r.light;
      touch(); $("#vjsave").disabled = false;
    };
    tr.querySelectorAll("[data-rl]").forEach((el) => el.onchange = () => setLight(el.dataset.rl, el.value !== "" && el.dataset.rl === "gobo" ? +el.value : el.value));
    tr.querySelectorAll("[data-rsym]").forEach((el) => el.onclick = () => {
      const now = r.light?.symbols || [], k = el.dataset.rsym;
      setLight("symbols", now.includes(k) ? now.filter((x) => x !== k) : [...now, k]);
      renderVj();
    });
    const rm = tr.querySelector("[data-rmore]"); if (rm) rm.onchange = () => { if (rm.value) setRooms([...rowRooms(r), rm.value]); };
    tr.querySelectorAll("[data-propon]").forEach((el) => el.onchange = () => { r.prop_on = el.checked; touch(); $("#vjsave").disabled = false; });
    tr.querySelectorAll("[data-act]").forEach((el) => el.onchange = () => {
      r.acts = [...tr.querySelectorAll("[data-act]:checked")].map((x) => x.dataset.act); touch(); $("#vjsave").disabled = false;
    });
  });
  $("#vjbdgo") && ($("#vjbdgo").onclick = async () => {
    if (vjEdit.dirty) return alert(t("先保存方案，再换场景。"));
    const idea = $("#vjbdidea").value.trim(), prompt = $("#vjbdprompt").value.trim();
    if (!idea && !prompt) return;
    try { await api(`/api/projects/${cur}/vj/backdrop`, idea ? { idea } : { prompt }); }
    catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
    $("#vjbdgo").disabled = true; $("#vjbdgo").textContent = t("正在生成场景…（约 1.5 分钟，见下方日志）");
  });
  const setProps = async (props) => {
    if (vjEdit.dirty) return alert(t("先保存方案，再改会动的物体。"));
    try { await api(`/api/projects/${cur}/vj/props`, { props }); }
    catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
    $("#vjpropgo").disabled = true; $("#vjpropgo").textContent = t("处理中…");
  };
  $("#vjpropgo") && ($("#vjpropgo").onclick = () => {
    const text = $("#vjpropt").value.trim();
    if (!text) return;
    if (/[^\x00-\x7f]/.test(text)) return alert(t("物体名请用英文（SAM3 只认英文），例如 bell"));
    setProps([{ text, motion: $("#vjpropm").value }]);
  });
  $("#vjpropoff") && ($("#vjpropoff").onclick = () => setProps([]));
  const sceneGo = async (body, btn) => {
    if (vjEdit.dirty) return alert(t("先保存方案，再换场景。"));
    try { await api(`/api/projects/${cur}/vj/backdrop`, body); }
    catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
    btn.disabled = true; btn.textContent = t("处理中…");
  };
  $("#vjscadd") && ($("#vjscadd").onclick = (e) => sceneGo({ add: true, idea: $("#vjscidea").value.trim() }, e.target));
  box.querySelectorAll(".vjvariant").forEach((el) => {
    const go = el.querySelector("[data-vgo]"), del = el.querySelector("[data-vdel]");
    if (del) del.onclick = () => { if (confirm(t("删除 {0}？用到它的段落会去掉它。", roomName(el.dataset.room)))) sceneGo({ remove: true, room: el.dataset.room }, del); };
    go.onclick = async () => {
      if (vjEdit.dirty) return alert(t("先保存方案，再换场景。"));
      const room = el.dataset.room, idea = el.querySelector("[data-videa]").value.trim(), prompt = el.querySelector("[data-vprompt]").value.trim();
      if (!idea && !prompt) return;
      try { await api(`/api/projects/${cur}/vj/backdrop`, idea ? { idea, room, prompt } : { prompt, room }); }
      catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
      go.disabled = true; go.textContent = t("正在生成场景…（约 1 分钟，见下方日志）");
    };
  });
  const portraitGo = async (body, btn) => {
    if (vjEdit.dirty) return alert(t("先保存方案，再换人物。"));
    try { await api(`/api/projects/${cur}/vj/portrait`, body); }
    catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
    box.querySelectorAll("[data-pgo],[data-pseed],[data-pdel],#vjpadd").forEach((x) => { x.disabled = true; });
    if (btn) btn.textContent = t("正在生成…（约 2 分钟，见下方日志）");
  };
  box.querySelectorAll(".vjlead2").forEach((el) => {
    const key = el.dataset.lead, pt = leads.find((x) => x.key === key) || {};
    el.querySelector("[data-pgo]").onclick = (e) => {
      const idea = el.querySelector("[data-pidea]").value.trim(), prompt = el.querySelector("[data-pprompt]").value.trim();
      if (!idea && !prompt) return;
      const cast_id = el.querySelector("[data-pcast]").value;
      portraitGo(idea ? { key, idea, cast_id } : { key, prompt, cast_id }, e.target);
    };
    el.querySelector("[data-pseed]").onclick = (e) => portraitGo({ key, reseed: true }, e.target);
    el.querySelector("[data-pflip]").onchange = (e) => {   // a plan edit: saved with 保存方案
      if (e.target.checked) pt.flip = true; else delete pt.flip;
      vjEdit.dirty = true; vjEdit.msg = t("有未保存的修改"); renderVj();
    };
    const del = el.querySelector("[data-pdel]");
    if (del) del.onclick = (e) => { if (confirm(t("删除 {0}？用到它的段落会去掉它。", leadName(key)))) portraitGo({ key, remove: true }, e.target); };
    el.querySelector("[data-pcast]").onchange = (e) => {
      if (confirm(t("换主人物并重新生成？（约 2 分钟）"))) portraitGo({ key, cast_id: e.target.value });
      else e.target.value = pt.cast || "";
    };
  });
  $("#vjpadd") && ($("#vjpadd").onclick = (e) => portraitGo({ idea: $("#vjpnewidea").value.trim(), cast_id: $("#vjpnewcast").value }, e.target));
  $("#vjhero") && ($("#vjhero").onchange = (e) => {
    plan.hero = e.target.value || null;
    // a new lead with no lead scenes yet: offer to put it in every part (surroundings from each part's template)
    if (plan.hero && !plan.rows.some((r) => r.template === "hero") && confirm(t("把所有段落都换成主角场景？（每段按原模板换成对应的主角环境）"))) {
      plan.rows.forEach((r) => Object.assign(r, { template: "hero", env: VJ_TPL_ENV[r.template] || "nebula", material: r.material || "original", hero_motion: r.hero_motion || "spin" }));
    }
    touch(); renderVj();
  });
  $("#vjbg").oninput = (e) => { plan.background = e.target.value; touch(); $("#vjsave").disabled = false; };
  $("#vjundo") && ($("#vjundo").onclick = () => { vjEdit = null; initVj(); });
  $("#vjsave").onclick = async () => {
    try { await api(`/api/projects/${cur}/vj`, { plan }); }
    catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
    vjEdit.dirty = false; vjEdit.msg = t("已保存，预览和渲染需要重做"); lastPanelKey = ""; setTimeout(() => refresh(), 800);
  };
  $("#vjchatgo").onclick = async () => {
    const message = $("#vjchat").value.trim();
    if (!message) return;
    if (vjEdit.dirty && !confirm(t("未保存的修改会被模型的新方案覆盖，继续？"))) return;
    try { await api(`/api/projects/${cur}/vj/chat`, { message }); }
    catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
    vjEdit = null; $("#vjchat").value = ""; box.insertAdjacentHTML("afterbegin", `<p class="muted">${t("模型正在改方案…（见下方日志）")}</p>`);
  };
}

// which parts show a pulse-portrait lead ("bars 1–16, 33–48")
function vjLeadParts(plan, key) {
  const first = (plan.portraits || [])[0]?.key || "a";
  return plan.rows.filter((r) => r.template === "portrait" && (r.leads && r.leads.length ? r.leads : [first]).includes(key))
    .map((r) => `${r.first_bar}–${r.last_bar}`).join(", ");
}

// a custom row: the idea in words, what the model built (layers, base picture, test frames), rebuild / change it
function vjCustomRow(r, i) {
  const sc = r.scene, img = sc && sc.layers.find((L) => L.image);
  const layers = sc ? sc.layers.map((L) => t(VJ_EL_LABEL[L.element] || L.element)).join(" + ") : "";
  return `<tr class="vjcustom" data-c="${i}"><td></td><td colspan="8">
    <div class="row"><span class="muted">${t("场景想法")}</span>
      <input data-idea value="${esc(r.custom_idea || "")}" placeholder="${esc(t("例如：深海里发光的水母，随贝斯一张一合"))}" style="flex:1;min-width:300px"></div>
    ${sc ? `<div class="muted">${esc(sc.desc || "")} <b>[${esc(layers)}]</b></div>
      <div class="vjstills">${img ? `<img src="${F(img.image)}" title="${esc(t("生成的底图"))}">` : ""}${(r.stills || []).map((f) => `<img src="${F(f)}">`).join("")}</div>
      <div class="row"><input data-scenemsg placeholder="${esc(t("一句话改这个场景（可空）"))}" style="flex:1;min-width:260px">
      <button data-rescene>${t("重做场景")}</button></div>`
    : `<div class="muted">${t("保存方案后由模型搭建场景、生成底图并出测试帧。")}</div>`}
  </td></tr>`;
}

// ---- 3D model library (used by custom scenes; the model picks from it by id)
// the VJ maker's lead-model picker: ready models with their thumbnails, or none (abstract templates only)
function renderHeroPick() {
  const box = $("#vhero");
  if (!box) return;
  const ready = vjModels.filter((m) => !m.status);
  if (vjHeroPick && !ready.some((m) => m.id === vjHeroPick)) vjHeroPick = null;
  box.innerHTML = `<button type="button" class="heroc ${vjHeroPick ? "" : "on"}" data-hero=""><div class="vjmnothumb muted">${t("纯抽象")}</div><span>${t("不用主角")}</span></button>`
    + ready.map((m) => `<button type="button" class="heroc ${vjHeroPick === m.id ? "on" : ""}" data-hero="${esc(m.id)}">
      ${m.thumb ? `<img src="/modelfiles/${encodeURIComponent(m.id)}/thumb.jpg">` : `<div class="vjmnothumb muted">…</div>`}<span>${esc(m.name)}</span></button>`).join("")
    + `<a href="#models" class="heroc add"><div class="vjmnothumb">＋</div><span>${t("上传 / 生成模型")}</span></a>`;
  box.querySelectorAll("[data-hero]").forEach((b) => b.onclick = () => { vjHeroPick = b.dataset.hero || null; renderHeroPick(); });
}

// The library has its own page (#models, box #modellib); the VJ plan shows a one-line summary (#vjmodels).
let vjModels = [], vjModelTimer = null;
const vjBusy = (m) => m.status === "queued" || m.status === "running" || m.rig_status === "queued" || m.rig_status === "running";
async function loadModels() {
  clearTimeout(vjModelTimer); vjModelTimer = null;
  try { vjModels = await api("/api/vj/models"); } catch (e) { vjModels = []; }
  renderHeroPick();
  if ($("#vjplan") && vjEdit && !vjEdit.dirty && !$("#vjplan").contains(document.activeElement)) renderVj();   // thumbnails / names for the lead picker
  const ready = vjModels.filter((m) => !m.status);
  const noModels = vjEdit && vjEdit.plan && ["portrait", "lightshow"].includes(vjEdit.plan.kind);   // these VJ kinds use no 3D models
  if ($("#vjmodels")) $("#vjmodels").innerHTML = noModels ? "" : `<p class="muted small">${t("3D 模型库")}: ${ready.length ? ready.map((m) => esc(m.name)).join("、") : t("还没有模型")} · <a href="#models">${t("管理 / 上传 / 按描述生成")}</a></p>`;
  const box = $("#modellib");
  if (!box || page !== "models") return;
  // don't wipe what the user is typing; a generated model in the making is polled until it is ready
  const typing = box.contains(document.activeElement) && /INPUT|TEXTAREA/.test(document.activeElement.tagName);
  if (!typing) renderModels();
  if (vjModels.some(vjBusy) || typing) vjModelTimer = setTimeout(loadModels, 6000);
}
function draftCard(m) {
  const id = encodeURIComponent(m.id), ts = Date.now();
  let body;
  if (vjBusy(m)) {
    const what = m.stage === "mesh" ? t("转成 3D 模型中（TRELLIS 2，约 5–11 分钟）…") : t("出候选图中（约 2 分钟）…");
    body = `<div class="vjmnothumb muted">${m.status === "queued" ? t("排队中…") : what}</div>`;
  } else if (m.status === "pick") {
    body = `<div class="muted">${t("选一张转成 3D（整个物体要完整、背景纯黑）：")}</div>
      <div class="vjmcands">${[0, 1, 2, 3].map((k) => `<img data-pick="${k}" src="/modelfiles/${id}/cand/${k}.png?t=${ts}" title="${esc(t("用这张生成 3D 模型"))}">`).join("")}</div>`;
  } else {
    body = `<div class="vjmnothumb err">${esc(t("出错了"))}: ${esc(m.msg || "")}</div>`;
  }
  const editable = !vjBusy(m);
  return `<div class="vjm vjmdraft" data-m="${esc(m.id)}">
    <b>${esc(m.name || m.idea || "")}</b>${body}
    ${editable ? `<textarea data-prompt rows="3" title="${esc(t("图片提示词（可改）"))}">${esc(m.prompt || "")}</textarea>
    <div class="row"><button data-regen>${t("重新出图")}</button><button data-del title="${esc(t("删除（移到回收站）"))}">🗑</button></div>` : ""}
  </div>`;
}
// eyes / mouth on the model's front view (fractions of the picture): the lead's jaw and eye lasers in VJ
let rigEdit = null;   // {id, rig: {eyes, mouth}, pick: "le" | "re" | "mouth"}
function rigLabel(m) {
  if (m.rig_status === "queued" || m.rig_status === "running") return t("识别中…");
  if (!m.rig) return m.rig_status === "error" ? t("识别失败") : t("未标记");
  return [(m.rig.eyes || []).length ? t("眼") : "", m.rig.mouth ? t("嘴") : ""].filter(Boolean).join("+") || t("无眼无嘴");
}
function renderRigEdit() {
  const box = $("#rigedit");
  if (!box) return;
  const m = rigEdit && vjModels.find((x) => x.id === rigEdit.id);
  if (!m) { box.innerHTML = ""; return; }
  const r = rigEdit.rig, id = encodeURIComponent(m.id);
  const dot = (p, cls) => p ? `<i class="rigdot ${cls}" style="left:${p[0] * 100}%;top:${p[1] * 100}%"></i>` : "";
  const busy = m.rig_status === "queued" || m.rig_status === "running";
  box.innerHTML = `<div class="panel rigedit"><h3>${esc(m.name)} · ${t("眼睛和嘴")}</h3>
    <p class="muted small">${t("主角张嘴唱、眼睛发射激光要知道它们在哪。先选要点的部位，再在正面图上点一下；没有的部位点「没有」。")}</p>
    <div class="row" style="align-items:flex-start;gap:16px">
      <div class="rigimg">${busy || !m.rig && !m.front ? `<div class="vjmnothumb muted">${busy ? t("识别中…") : t("还没有正面图：点「自动识别」")}</div>`
        : `<img src="/modelfiles/${id}/front.jpg?t=${Date.now()}" draggable="false">${dot(r.eyes[0], "eye")}${dot(r.eyes[1], "eye")}${dot(r.mouth, "mouth")}`}</div>
      <div class="col">
        ${[["le", "点左眼"], ["re", "点右眼"], ["mouth", "点嘴"]].map(([k, l]) => `<label class="row"><input type="radio" name="rigpick" value="${k}" ${rigEdit.pick === k ? "checked" : ""}> ${t(l)}</label>`).join("")}
        <div class="row"><button data-rnoeyes>${t("没有眼睛")}</button><button data-rnomouth>${t("没有嘴")}</button></div>
        <div class="row"><button class="primary" data-rsave>${t("保存")}</button><button data-rauto ${busy ? "disabled" : ""}>${t("自动识别")}</button><button data-rclose>${t("关闭")}</button></div>
      </div></div></div>`;
  box.querySelectorAll("input[name=rigpick]").forEach((x) => x.onchange = () => { rigEdit.pick = x.value; });
  const img = box.querySelector(".rigimg img");
  if (img) img.onclick = (e) => {
    const b = img.getBoundingClientRect(), p = [+((e.clientX - b.left) / b.width).toFixed(4), +((e.clientY - b.top) / b.height).toFixed(4)];
    if (rigEdit.pick === "mouth") r.mouth = p; else { r.eyes[rigEdit.pick === "le" ? 0 : 1] = p; r.eyes = [r.eyes[0] || p, r.eyes[1] || p]; }
    rigEdit.pick = rigEdit.pick === "le" ? "re" : rigEdit.pick === "re" ? "mouth" : "mouth";
    renderRigEdit();
  };
  box.querySelector("[data-rnoeyes]").onclick = () => { r.eyes = []; renderRigEdit(); };
  box.querySelector("[data-rnomouth]").onclick = () => { r.mouth = null; renderRigEdit(); };
  box.querySelector("[data-rclose]").onclick = () => { rigEdit = null; renderRigEdit(); };
  box.querySelector("[data-rsave]").onclick = async () => {
    try { await api(`/api/vj/models/${id}/rig`, { rig: r }); } catch (e) { return alert(e.message || e); }
    rigEdit = null; loadModels();
  };
  box.querySelector("[data-rauto]").onclick = async () => {
    try { await api(`/api/vj/models/${id}/rig`, { auto: true }); } catch (e) { return alert(e.message || e); }
    loadModels();
  };
}

function renderModels() {
  const box = $("#modellib");
  if (!box) return;
  const ts = Date.now();
  box.innerHTML = `<div class="vjmodels">
    <div class="vjmlist">${vjModels.map((m) => m.status ? draftCard(m) : `<div class="vjm" data-m="${esc(m.id)}">
      ${m.thumb ? `<img src="/modelfiles/${encodeURIComponent(m.id)}/thumb.jpg?t=${ts}">` : `<div class="vjmnothumb muted">${t("缩略图生成中…")}</div>`}
      <input data-f="name" value="${esc(m.name)}" title="${esc(t("名称"))}">
      <input data-f="desc" value="${esc(m.desc || "")}" placeholder="${esc(t("一句话描述（英文更好，模型据此挑选）"))}">
      <div class="row"><button data-rot title="${esc(t("转 90°（让正面朝向镜头）"))}">⟳ 90°</button><button data-rig title="${esc(t("标出眼睛和嘴：主角张嘴、眼睛发射激光要用"))}">👁 ${rigLabel(m)}</button><button data-del title="${esc(t("删除（移到回收站）"))}">🗑</button></div>
    </div>`).join("")}</div>
    <div class="row"><input id="vjmidea" placeholder="${esc(t("一句话描述想要的模型，如：长着水晶角的机械鹿头"))}" style="flex:1;min-width:260px">
      <input id="vjmname" placeholder="${esc(t("名称（可空）"))}" style="width:120px"><button id="vjmgen">${t("按描述生成")}</button></div>
    <div class="muted">${t("先出 4 张候选图（约 2 分钟），选一张后用 TRELLIS 2 转成带贴图的 3D 模型（约 5–11 分钟），都排在 GPU 队列里。")}</div>
    <div class="row"><input type="file" id="vjmfile" accept=".glb,.fbx,.obj,.stl,.ply"><button id="vjmup">${t("上传模型")}</button>
    <span class="muted">${t("免费模型：Sketchfab（可下载的 CC 授权模型）、Poly Haven；.glb 最方便（贴图打包在一个文件里）。")}</span></div></div>`;
  box.querySelectorAll(".vjmdraft").forEach((el) => {
    const id = el.dataset.m, eid = encodeURIComponent(id);
    el.querySelectorAll("[data-pick]").forEach((img) => img.onclick = async () => {
      if (!confirm(t("用这张生成 3D 模型？（GPU 约 5–11 分钟）"))) return;
      await api(`/api/vj/models/${eid}/pick`, { k: +img.dataset.pick }); loadModels();
    });
    const regen = el.querySelector("[data-regen]");
    if (regen) regen.onclick = async () => {
      await api(`/api/vj/models/${eid}/regen`, { prompt: el.querySelector("[data-prompt]").value }); loadModels();
    };
    const del = el.querySelector("[data-del]");
    if (del) del.onclick = async () => {
      if (!confirm(t("删除这个模型？（移到 trash/models，可恢复）"))) return;
      await api(`/api/vj/models/${eid}/delete`, {}); loadModels();
    };
  });
  $("#vjmgen").onclick = async () => {
    const idea = $("#vjmidea").value.trim();
    if (!idea) return;
    $("#vjmgen").disabled = true;
    try { await api("/api/vj/models/generate", { idea, name: $("#vjmname").value.trim() }); } catch (e) { alert(e.message || e); }
    $("#vjmidea").value = ""; $("#vjmname").value = ""; $("#vjmidea").blur(); $("#vjmname").blur();
    loadModels();
  };
  box.querySelectorAll(".vjm:not(.vjmdraft)").forEach((el) => {
    const id = el.dataset.m, m = vjModels.find((x) => x.id === id);
    el.querySelectorAll("[data-f]").forEach((inp) => inp.onchange = async () => {
      await api(`/api/vj/models/${encodeURIComponent(id)}`, { [inp.dataset.f]: inp.value }); m[inp.dataset.f] = inp.value;
    });
    el.querySelector("[data-rot]").onclick = async () => {
      await api(`/api/vj/models/${encodeURIComponent(id)}`, { yaw: (m.yaw || 0) + 90 }); m.thumb = false; renderModels();
      setTimeout(loadModels, 9000);
    };
    el.querySelector("[data-del]").onclick = async () => {
      if (!confirm(t("删除这个模型？（移到 trash/models，可恢复）"))) return;
      await api(`/api/vj/models/${encodeURIComponent(id)}/delete`, {}); loadModels();
    };
    el.querySelector("[data-rig]").onclick = () => { rigEdit = { id, rig: structuredClone(m.rig || { eyes: [], mouth: null }), pick: "le" }; renderRigEdit(); };
  });
  renderRigEdit();
  $("#vjmup").onclick = async () => {
    const f = $("#vjmfile").files[0];
    if (!f) return;
    $("#vjmup").disabled = true; $("#vjmup").textContent = t("上传中…");
    const r = await fetch(`/api/vj/models/upload?name=${encodeURIComponent(f.name)}`, { method: "POST", body: f });
    if (!r.ok) { let m = await r.text(); try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } alert(m); }
    await loadModels(); setTimeout(loadModels, 10000);
  };
}
