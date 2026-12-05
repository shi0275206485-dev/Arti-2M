// VJ mode (Blender abstract visuals): plan editor (design stage) and the preview / render players.
// The plan is rows over the bar grid: template, palette, intensity, speed, camera. Saving re-writes shots/vj.json
// on the server and marks preview / render / final cut as out of date.
const VJ_TPL_LABEL = { particles: "粒子星云", orbit: "几何轨道", helix: "DNA 螺旋", terrain: "合成波山脉",
  cubes: "漂浮方块", spectrum: "环形频谱", tunnel: "霓虹隧道", grid: "LED 方块阵列", lasers: "激光秀", warp: "超空间跃迁",
  custom: "自定义场景" };
const VJ_EL_LABEL = { points: "光点", cubes: "方块", streaks: "光线", rings: "光环", wire: "线框体", beams: "激光",
  terrain: "山脉", sun: "太阳", bars: "频谱条", image: "图片马赛克" };
const VJ_CAM_LABEL = { orbit: "环绕", push: "推近", drift: "摇摆" };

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
  if (stage === "design") return `<div id="vjplan"></div>` + actionsBar(stage,
    `<button data-act="regen_design" data-confirm="${esc(t("重新让模型设计整个 VJ 方案？当前修改会丢失。"))}">${t("重新设计方案")}</button>`);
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
  const { plan } = vjEdit, tpls = [...Object.keys(data.vj.templates), "custom"], cams = data.vj.cameras;
  const opt = (list, val, lab) => list.map((k) => `<option value="${k}" ${k === val ? "selected" : ""}>${esc(t(lab[k] || k))}</option>`).join("");
  let h = `<p class="muted">${esc(plan.idea || "")}</p>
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
