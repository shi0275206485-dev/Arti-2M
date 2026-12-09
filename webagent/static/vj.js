// VJ mode (Blender abstract visuals): plan editor (design stage) and the preview / render players.
// The plan is rows over the bar grid: template, palette, intensity, speed, camera. Saving re-writes shots/vj.json
// on the server and marks preview / render / final cut as out of date.
const VJ_TPL_LABEL = { particles: "粒子星云", orbit: "几何轨道", helix: "DNA 螺旋", terrain: "合成波山脉",
  cubes: "漂浮方块", spectrum: "环形频谱", tunnel: "霓虹隧道", grid: "LED 方块阵列", lasers: "激光秀", warp: "超空间跃迁",
  trail: "频谱拖尾雕塑", custom: "自定义场景", lightshow: "灯光秀（伪3D场景）" };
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
      : `<p class="muted">${t("用 Blender EEVEE 按成片尺寸渲染整首歌。")}</p>`) + actionsBar(stage,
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
  const tpls = [...(plan.hero ? ["hero"] : []), ...Object.keys(data.vj.templates), "custom"];
  const opt = (list, val, lab) => list.map((k) => `<option value="${k}" ${k === val ? "selected" : ""}>${esc(t(lab[k] || k))}</option>`).join("");
  const ready = vjModels.filter((m) => !m.status), lead = ready.find((m) => m.id === plan.hero);
  const show = plan.kind === "lightshow" || plan.rows.some((r) => r.template === "lightshow");
  const bd = plan.backdrop || {};
  const rl = data.vj.room_labels || {}, roomName = (k) => k ? t(rl[k] || k) : t("原始场景");
  const usedBy = (k) => plan.rows.filter((r) => r.template === "lightshow" && (r.room || "") === k).map((r) => `${r.first_bar}–${r.last_bar}`).join(", ");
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
    ${Object.entries(bd.variants || {}).map(([k, v]) => `<div class="vjbackdrop vjvariant" data-room="${esc(k)}">
      ${v.dir ? `<img src="${F(v.dir + "/image.png")}">` : `<div class="muted">${t("还没生成：保存方案时生成（约 1 分钟）。")}</div>`}
      <div class="col" style="flex:1;min-width:280px">
        <b>${esc(roomName(k))}</b> <span class="muted small">${usedBy(k) ? t("小节") + " " + esc(usedBy(k)) : t("没有段落用它")}</span>
        <textarea data-vprompt rows="3" placeholder="${esc(t("这个段落的房间（英文：同一个房间，换材质）"))}">${esc(v.prompt || "")}</textarea>
        <div class="row"><input data-videa placeholder="${esc(t("一句话改，例如：长满藤蔓、全是镜面瓷砖、红砖教堂风"))}" style="flex:1;min-width:220px">
          <button data-vgo ${data.vj.busy ? "disabled" : ""}>${data.vj.busy ? t("正在生成场景…（约 1 分钟，见下方日志）") : t("重新生成这个场景")}</button></div>
      </div></div>`).join("")}` : "";
  h += (show && !plan.hero) ? "" : `<div class="vjlead">${lead && lead.thumb ? `<img src="/modelfiles/${encodeURIComponent(lead.id)}/thumb.jpg">` : ""}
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
      const keys = [...new Set(["", ...Object.keys(bd.variants || {}), ...Object.keys(rl)])];
      h += `<tr class="vjcustom" data-h="${i}"><td></td><td colspan="8"><div class="row">
        <label>${t("场景")} <select data-hk="room">${keys.map((k) => `<option value="${esc(k)}" ${k === (r.room || "") ? "selected" : ""}>${esc(roomName(k))}${k && !(bd.variants || {})[k] ? " " + t("（保存时生成）") : ""}</option>`).join("")}</select></label>
        <span class="muted small">${t("同一种段落用同一个场景；换成还没有的场景，保存时由模型写材质并生成。")}</span></div></td></tr>`;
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
    tr.querySelectorAll("[data-hk]").forEach((el) => el.onchange = () => { r[el.dataset.hk] = el.value; touch(); $("#vjsave").disabled = false; });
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
  box.querySelectorAll(".vjvariant").forEach((el) => {
    const go = el.querySelector("[data-vgo]");
    go.onclick = async () => {
      if (vjEdit.dirty) return alert(t("先保存方案，再换场景。"));
      const room = el.dataset.room, idea = el.querySelector("[data-videa]").value.trim(), prompt = el.querySelector("[data-vprompt]").value.trim();
      if (!idea && !prompt) return;
      try { await api(`/api/projects/${cur}/vj/backdrop`, idea ? { idea, room, prompt } : { prompt, room }); }
      catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
      go.disabled = true; go.textContent = t("正在生成场景…（约 1 分钟，见下方日志）");
    };
  });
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
  if ($("#vjmodels")) $("#vjmodels").innerHTML = `<p class="muted small">${t("3D 模型库")}: ${ready.length ? ready.map((m) => esc(m.name)).join("、") : t("还没有模型")} · <a href="#models">${t("管理 / 上传 / 按描述生成")}</a></p>`;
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
