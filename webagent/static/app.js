// MV Agent frontend: polls the project state and renders one panel per pipeline stage.
// UI text goes through t() / tr() / stageLabel() from i18n.js (Chinese source strings, English table).
const $ = (s) => document.querySelector(s);
const api = async (path, body) => {
  const r = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!r.ok) throw new Error(await r.text());
  return r.json();
};
const esc = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const STATUS = { pending: "未开始", running: "进行中", waiting: "等待确认", done: "完成", error: "出错" };

let cur = null, data = null, view = null, lastPanelKey = "";

let claudeOk = false, llmReady = {};
async function refreshStatus() {
  try {
    const s = await api("/api/status");
    claudeOk = s.claude.ok; llmReady = s.llm?.ready || {};
    const c = $("#claude");
    c.textContent = s.claude.ok ? t("Claude 已连接") : t("Claude 未配置");
    c.className = "pill " + (s.claude.ok ? "ok" : "bad");
    $("#keywarn").classList.toggle("hidden", s.claude.ok || Object.values(llmReady).every(Boolean));
    if (!s.claude.ok && Object.values(llmReady).some(Boolean)) { c.textContent = t("本地模型"); c.className = "pill ok"; }
    $("#claudestat").textContent = s.claude.ok ? t("已连接。可以在下面换一个 Key。") : t("还没有 Key：Claude 写歌、写分镜和质检都需要它。");
    $("#worker").textContent = s.current ? t("运行中：{0}", s.current[1]) + (s.queue.length ? t("（队列 {0}）", s.queue.length) : "") : t("空闲");
  } catch (e) { /* server restarting */ }
}

let projList = [];
const projHash = (id) => (projList.find((p) => p.id === id)?.vmode === "vj" ? "#vj/" : "#mv/") + encodeURIComponent(id);
async function refreshList() {
  const list = projList = await api("/api/projects");
  const card = (p) => {
    const st = Object.values(p.stages);
    const done = st.filter((x) => x === "done").length;
    const flag = st.includes("error") ? "出错" : st.includes("waiting") ? "等待确认" : st.includes("running") ? "进行中" : "";
    const cls = st.includes("error") ? "bad" : st.includes("waiting") ? "warn" : st.includes("running") ? "run" : done === st.length ? "ok" : "";
    return `<div class="pcard" data-id="${esc(p.id)}">
      <div class="cover wide" style="${coverStyle(p.id, p.banner ? `/api/projects/${encodeURIComponent(p.id)}/banner.jpg?t=${p.banner}` : "")}">${flag ? `<span class="flag ${cls}">${t(flag)}</span>` : ""}
        ${st.includes("running") ? "" : `<button class="del" data-del="${esc(p.id)}" data-title="${esc(p.title)}" title="${esc(t("删除"))}" aria-label="Delete">🗑</button>`}</div>
      <div class="st">${esc(p.title)}</div>
      <div class="bar"><i style="width:${Math.round(100 * done / st.length)}%"></i></div>
      <div class="sub">${t("{0}/{1} 步", done, st.length)} · ${p.mode === "auto" ? t("全自动") : t("确认模式")}</div></div>`;
  };
  // VJ projects (Blender) live in the VJ section, everything else in the MV section
  const mvs = list.filter((p) => p.vmode !== "vj").map(card), vjs = list.filter((p) => p.vmode === "vj").map(card);
  $("#plist").innerHTML = mvs.join("") || `<p class="muted">${t("还没有 MV 项目：去「MV 制作」新建一个。")}</p>`;
  $("#hprojs").innerHTML = mvs.slice(0, 4).join("") || `<p class="muted">${t("还没有 MV 项目。")}</p>`;
  $("#vlist").innerHTML = vjs.join("") || `<p class="muted">${t("还没有 VJ 项目：去「VJ 制作」新建一个。")}</p>`;
  $("#hvjs").innerHTML = vjs.slice(0, 4).join("") || `<p class="muted">${t("还没有 VJ 项目。")}</p>`;
  document.querySelectorAll("#plist .pcard, #hprojs .pcard, #vlist .pcard, #hvjs .pcard").forEach((c) => c.onclick = (e) => {
    const del = e.target.closest("[data-del]");
    if (del) { e.stopPropagation(); deleteItem("mv", del.dataset.del, del.dataset.title); return; }
    select(c.dataset.id);
  });
}

// ---------- cast library: members (name, look, confirmed portrait) reused across MVs
let castList = [];
const castPicked = new Set();
// categories (ids match cast.CATEGORIES); the filter is remembered per list
const CAST_CATS = [["human", "人物"], ["cartoon", "卡通"], ["animal", "动物"], ["creature", "奇幻生物"], ["object", "物件拟人"], ["other", "其他"]];
const castFilter = { lib: "all", pick: "all" };
try { Object.assign(castFilter, JSON.parse(localStorage.getItem("mv_castfilter") || "{}")); } catch (_) { /* no storage */ }
const catName = (id) => t((CAST_CATS.find((c) => c[0] === id) || [, "其他"])[1]);
function castChips(where) {   // "全部 (n)" + every category that has members, as filter chips
  const n = (id) => castList.filter((c) => c.category === id).length;
  const cats = CAST_CATS.filter(([id]) => n(id));
  if (castFilter[where] !== "all" && !cats.some(([id]) => id === castFilter[where])) castFilter[where] = "all";
  return `<div class="chips castcats" data-where="${where}">` +
    [["all", "全部", castList.length], ...cats.map(([id, label]) => [id, label, n(id)])]
      .map(([id, label, k]) => `<button type="button" class="chip ${castFilter[where] === id ? "on" : ""}" data-cat="${id}">${esc(t(label))} ${k}</button>`).join("") + `</div>`;
}
function bindChips(box, where, redraw) {
  box.querySelectorAll(".castcats [data-cat]").forEach((b) => b.onclick = () => {
    castFilter[where] = b.dataset.cat;
    try { localStorage.setItem("mv_castfilter", JSON.stringify(castFilter)); } catch (_) { /* no storage */ }
    redraw();
  });
}
const castImg = (c) => `/castfiles/${encodeURIComponent(c.id)}/ref.png?t=${c.t}`;

// characters made on the cast page (not yet confirmed): status queued / running / pick / error
let castDrafts = [], draftKey = "", castTimer = null;
const draftSel = {};
const CH_RENDERS = [["photo", "写实"], ["anime", "动漫"], ["3d", "3D 卡通"]];
const CH_ORIG = ["orig", "照原图画风"];   // only for characters made from an uploaded picture
const chRenders = (withOrig) => withOrig ? [CH_ORIG, ...CH_RENDERS] : CH_RENDERS;
const CH_DEFAULT_RENDER = { cartoon: "anime" };

async function refreshCast() {
  const all = await api("/api/cast?drafts=1");
  castList = all.filter((c) => !c.status);
  castDrafts = all.filter((c) => c.status);
  renderDrafts();
  clearTimeout(castTimer);
  const busy = (x) => x === "queued" || x === "running";
  if (castDrafts.some((c) => busy(c.status)) || castList.some((c) => busy(c.view_status)))
    castTimer = setTimeout(() => { if (page === "cast") refreshCast().catch(() => {}); }, 4000);
  for (const id of [...castPicked]) if (!castList.some((c) => c.id === id)) castPicked.delete(id);
  renderCastLib();
  renderCastPick();
}

function initCharForm() {
  const cat = $("#chcat"); if (!cat || cat.options.length) return;
  cat.innerHTML = CAST_CATS.map(([id, label]) => `<option value="${id}">${esc(t(label))}</option>`).join("");
  const img = $("#chimg"), prev = $("#chimgprev"), clear = $("#chimgclear");
  const fillRenders = () => {   // "照原图画风" only while a picture is chosen (and then it is the default)
    const has = !!img.files.length, keep = $("#chrender").value;
    $("#chrender").innerHTML = chRenders(has).map(([id, label]) => `<option value="${id}">${esc(t(label))}</option>`).join("");
    $("#chrender").value = has ? "orig" : (keep && keep !== "orig" ? keep : CH_DEFAULT_RENDER[cat.value] || "photo");
  };
  fillRenders();
  cat.onchange = () => { if (!img.files.length) $("#chrender").value = CH_DEFAULT_RENDER[cat.value] || "photo"; };
  img.onchange = () => {
    const f = img.files[0];
    if (f && f.size > 25 * 1024 * 1024) { img.value = ""; alert(t("图片太大（最大 25 MB）")); }
    if (prev.src) URL.revokeObjectURL(prev.src);
    prev.src = img.files.length ? URL.createObjectURL(img.files[0]) : "";
    prev.classList.toggle("hidden", !img.files.length); clear.classList.toggle("hidden", !img.files.length);
    fillRenders();
  };
  clear.onclick = () => { img.value = ""; img.onchange(); };
  $("#chgo").onclick = async () => {
    const desc = $("#chdesc").value.trim(), file = img.files[0];
    if (!desc && !file) return alert(t("先写一下角色的样子，或上传一张图"));
    const go = $("#chgo"); go.disabled = true;
    try {
      if (file) {
        const q = new URLSearchParams({ category: cat.value, render: $("#chrender").value, name: $("#chname").value.trim(), desc });
        const r = await fetch(`/api/cast/new_image?${q}`, { method: "POST", body: file, headers: { "Content-Type": file.type || "application/octet-stream" } });
        if (!r.ok) { let m = await r.text(); try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } throw new Error(m); }
        img.value = ""; img.onchange();
      } else {
        await api("/api/cast/new", { desc, category: cat.value, render: $("#chrender").value, name: $("#chname").value.trim() });
      }
      $("#chdesc").value = ""; $("#chname").value = "";
    } catch (e) { alert(e.message); }
    go.disabled = false;
    refreshCast();
  };
}

function renderDrafts() {
  initCharForm();
  const box = $("#chdrafts"); if (!box) return;
  // redraw only when something changed, so polling never wipes what is being typed
  const key = JSON.stringify(castDrafts.map((c) => [c.id, c.status, c.msg, c.t, c.look, c.name, c.cands]));
  if (key === draftKey) return;
  draftKey = key;
  const ST = { queued: "排队中（等显卡）…", running: "生成中…", pick: "点一张图，再存入角色库", error: "出错了" };
  box.innerHTML = castDrafts.map((c) => {
    const busy = c.status === "queued" || c.status === "running";
    const sel = draftSel[c.id];
    return `<div class="panel chdraft" data-cid="${esc(c.id)}">
      <div class="row chhead"><b>${esc(c.name || t("新角色"))}</b>
        <span class="muted small">${esc(catName(c.category))} · ${esc(t((chRenders(true).find((r) => r[0] === c.render) || [, ""])[1]))} · ${esc(t(ST[c.status] || c.status))}</span>
        <span class="grow"></span>${busy ? "" : `<button class="small" data-chdel="${esc(c.id)}">${t("删除")}</button>`}</div>
      ${c.status === "error" ? `<div class="issues">${esc(c.msg === "cancelled" ? t("已停止。") : c.msg)}</div>` : ""}
      <div class="muted small">${esc(c.desc)}</div>
      ${c.cands?.length ? `<div class="chcands">${c.cands.map((k) => `<figure><img src="/castfiles/${encodeURIComponent(c.id)}/cand/${k}.png?t=${c.t}" data-k="${k}" class="${sel === k ? "on" : ""} ${busy ? "dim" : ""}" alt="">${c.source && k === c.orig_cand ? `<figcaption class="muted small">${t("原图")}</figcaption>` : ""}</figure>`).join("")}</div>` : ""}
      ${c.look && !busy ? `<div class="kv">
        <div>${t("名字")}</div><input class="chn" maxlength="40" value="${esc(c.name)}">
        <div>${t("外形")}</div><textarea class="chl" rows="3">${esc(c.look)}</textarea>
        <div>${t("画风")}</div><select class="chr">${chRenders(c.source).map(([id, label]) => `<option value="${id}" ${c.render === id ? "selected" : ""}>${esc(t(label))}</option>`).join("")}</select></div>
      <div class="actions">
        <button class="primary" data-chpick ${sel === undefined ? "disabled" : ""}>${t("存入角色库")}</button>
        <button data-chregen>${t("按这个外形重新出图")}</button>
        <button data-chnew>${t("按描述重新设计外形")}</button></div>` : ""}
    </div>`;
  }).join("");
  box.querySelectorAll(".chdraft").forEach((el) => {
    const cid = el.dataset.cid;
    el.querySelectorAll(".chcands img:not(.dim)").forEach((img) => img.onclick = () => {
      draftSel[cid] = +img.dataset.k; draftKey = ""; renderDrafts();
    });
    const val = (sel) => el.querySelector(sel)?.value;
    const regen = async (new_look) => {
      try { await api(`/api/cast/${encodeURIComponent(cid)}/regen`, { new_look, name: val(".chn"), look: new_look ? null : val(".chl"), render: val(".chr") }); }
      catch (e) { alert(e.message); }
      delete draftSel[cid]; refreshCast();
    };
    el.querySelector("[data-chregen]")?.addEventListener("click", () => regen(false));
    el.querySelector("[data-chnew]")?.addEventListener("click", () => regen(true));
    el.querySelector("[data-chpick]")?.addEventListener("click", async () => {
      try { await api(`/api/cast/${encodeURIComponent(cid)}/pick`, { k: draftSel[cid], name: val(".chn") }); }
      catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
      delete draftSel[cid]; refreshCast();
    });
    el.querySelector("[data-chdel]")?.addEventListener("click", async () => {
      if (!confirm(t("删除这个未完成的角色？文件夹会移到 trash/cast/。"))) return;
      try { await api(`/api/cast/${encodeURIComponent(cid)}/delete`, {}); } catch (e) { alert(e.message); }
      refreshCast();
    });
  });
}

// side / back views of a finished member: shown under the look, click one to use it
function viewsHtml(c) {
  const id = esc(c.id);
  if (c.view_status === "queued" || c.view_status === "running")
    return `<div class="views muted small">${t("侧面/背面图生成中…")}</div>`;
  const has = c.view_cands && (c.view_cands.side.length || c.view_cands.back.length);
  const err = c.view_status === "error" ? `<div class="issues small">${esc(c.view_msg === "cancelled" ? t("已停止。") : c.view_msg || "")}</div>` : "";
  if (!has) return `<div class="views">${err}<button class="small" data-viewsgo="${id}" title="${esc(t("侧脸、背影镜头会用这两张图，比只用正面图更不容易画错"))}">${t("生成侧面/背面图")}</button></div>`;
  const row = (v, label) => `<div class="vrow"><span class="muted small">${t(label)}</span>${c.view_cands[v].map((k) =>
    `<img src="/castfiles/${id}/view/${v}/${k}.png?t=${c.vt}" data-cid="${id}" data-view="${v}" data-viewk="${k}" class="${(c.views || {})[v] === k ? "on" : ""}" alt="">`).join("")}</div>`;
  return `<div class="views">${err}${row("side", "侧面")}${row("back", "背面")}
    <button class="small linkish" data-viewsgo="${id}">${t("重做侧面/背面")}</button></div>`;
}

function renderCastLib() {
  const shown = castList.filter((c) => castFilter.lib === "all" || c.category === castFilter.lib);
  $("#castcats").innerHTML = castList.length ? castChips("lib") : "";
  bindChips($("#castcats"), "lib", renderCastLib);
  $("#castlist").innerHTML = shown.map((c) => `<div class="ccard">
      <div class="cover" style="background-image:url('${castImg(c)}')">
        <button class="del" data-castdel="${esc(c.id)}" data-title="${esc(c.name)}" title="${esc(t("删除"))}" aria-label="Delete">🗑</button></div>
      <div class="st">${esc(c.name)}
        <select class="catsel" data-castcat="${esc(c.id)}" aria-label="${esc(t("类型"))}">${CAST_CATS.map(([id, label]) =>
          `<option value="${id}" ${c.category === id ? "selected" : ""}>${esc(t(label))}</option>`).join("")}</select></div>
      <div class="look">${esc(c.look)}</div>
      ${viewsHtml(c)}
      <div class="sub muted small">${c.from?.title ? esc(t("来自：{0}", c.from.title)) : ""}${c.used_in?.length ? " · " + esc(t("用于 {0} 个 MV", c.used_in.length)) : ""}</div></div>`).join("")
    || `<p class="muted">${t("角色库是空的：在 MV 的「成员参考图」步骤点「存入角色库」。")}</p>`;
  $("#castlist").querySelectorAll("[data-castdel]").forEach((b) => b.onclick = async () => {
    if (!confirm(t("从角色库删除「{0}」？\n文件夹会移到 trash/cast/。已经用它做的 MV 不受影响。", b.dataset.title))) return;
    try { await api(`/api/cast/${encodeURIComponent(b.dataset.castdel)}/delete`, {}); }
    catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } alert(t("没有删除：{0}", m)); }
    refreshCast();
  });
  $("#castlist").querySelectorAll("[data-viewk]").forEach((img) => img.onclick = async () => {
    try { await api(`/api/cast/${encodeURIComponent(img.dataset.cid)}/view`, { view: img.dataset.view, k: +img.dataset.viewk }); }
    catch (e) { alert(e.message); }
    refreshCast();
  });
  $("#castlist").querySelectorAll("[data-viewsgo]").forEach((b) => b.onclick = async () => {
    try { await api(`/api/cast/${encodeURIComponent(b.dataset.viewsgo)}/views`, {}); }
    catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } alert(m); }
    refreshCast();
  });
  $("#castlist").querySelectorAll("[data-castcat]").forEach((s) => s.onchange = async () => {
    try { await api(`/api/cast/${encodeURIComponent(s.dataset.castcat)}/category`, { category: s.value }); }
    catch (e) { alert(e.message); }
    refreshCast();
  });
}

function renderCastPick() {
  const box = $("#ncast"); if (!box) return;
  // the picked ones stay visible whatever the filter is, so a choice is never hidden
  const shown = castList.filter((c) => castFilter.pick === "all" || c.category === castFilter.pick || castPicked.has(c.id));
  box.innerHTML = (castList.length > 1 ? castChips("pick") : "") + `<div class="castpicks">` +
    shown.map((c) => `<button type="button" class="pick ${castPicked.has(c.id) ? "on" : ""}" data-pick="${esc(c.id)}" title="${esc(c.look)}">
    <img src="${castImg(c)}" alt=""><span>${esc(c.name)}</span><small class="muted">${esc(catName(c.category))}</small></button>`).join("") + `</div>`;
  bindChips(box, "pick", renderCastPick);
  $("#ncasthint").textContent = castList.length ? t("不选 = 由 Claude 设计新成员；最多选 2 个") : t("角色库是空的：在 MV 的「成员参考图」步骤点「存入角色库」。");
  box.querySelectorAll("[data-pick]").forEach((b) => b.onclick = () => {
    const id = b.dataset.pick;
    if (castPicked.has(id)) castPicked.delete(id);
    else {
      if (castPicked.size >= (newOpts.vmode === "montage" ? 12 : 2)) return alert(t(newOpts.vmode === "montage" ? "最多选 12 个角色" : "最多选 2 个角色"));
      const name = castList.find((c) => c.id === id)?.name;
      if (castList.some((c) => castPicked.has(c.id) && c.name === name)) return alert(t("这两个角色同名"));
      castPicked.add(id);
    }
    renderCastPick();
  });
}

function select(id) {   // the router (nav.js) shows the project page
  const h = projHash(id);
  if (location.hash === h) { lastPanelKey = ""; refresh().catch(() => {}); } else location.hash = h;
}

async function refresh() {
  if (!cur || tab !== "mv") return;
  data = await api(`/api/projects/${cur}`);
  $("#empty").classList.add("hidden"); $("#proj").classList.remove("hidden");
  const st = data.state;
  $("#ptitle").textContent = st.title;
  $("#pmode").value = st.mode;
  // default view: the stage that is waiting / running / errored, else the last done one
  const order = data.stages;
  const active = order.find((s) => ["waiting", "running", "error"].includes(st.stages[s].status))
    || [...order].reverse().find((s) => st.stages[s].status === "done") || order[0];
  const v = view || active;
  $("#stepper").innerHTML = order.map((s, i) => {
    const x = st.stages[s];
    return `<li class="${x.status} ${s === v ? "view" : ""}" data-s="${s}"><b>${i + 1}. ${esc(stageLabel(s, data.labels[s]))}</b>${t(STATUS[x.status])}</li>`;
  }).join("");
  $("#stepper").querySelectorAll("li").forEach((li) => li.onclick = () => { view = li.dataset.s; lastPanelKey = ""; refresh(); });
  const log = $("#log"); const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
  log.textContent = data.log.join("\n"); if (atBottom) log.scrollTop = log.scrollHeight;
  // only re-render the panel when something relevant changed (keeps edits in text areas)
  const key = JSON.stringify([LANG, v, st.stages, st.music, st.qc, st.refs, st.final, st.animatic, st.board_proposal?.t, st.publish?.job, st.publish?.uploads?.length, st.publish?.assets?.t, st.vj, data.vj?.plan, data.vj?.busy, Object.entries(st.publish?.pf || {}).map(([k, x]) => [k, x.assets?.t, !!x.meta]),
    data.shots.map((s) => [s.id, s.bars, s.frame_file, s.clip_file])]);
  // hold the re-render only while text is being typed: a select / slider / checkbox keeps the focus after use and
  // used to freeze the panel (a new final cut did not show up)
  const typing = document.activeElement?.matches?.("textarea,input:not([type]),input[type=text],input[type=number],input[type=search]")
    && document.activeElement.closest("#panel");
  if (key !== lastPanelKey && !typing) { lastPanelKey = key; renderPanel(v); }
}

function actionsBar(stage, extra = "", noApprove = false) {
  const s = data.state.stages[stage];
  let h = `<div class="actions">`;
  if (s.status === "waiting" && !noApprove) h += `<button class="primary" data-approve="${stage}">${t("确认，进入下一步")}</button>`;
  const stopped = s.status === "error" && s.msg === "cancelled";
  if (s.status === "error" || s.status === "pending") {
    let label = s.status === "error" ? t("重试此步") : t("运行此步");
    const key = { frames: "frame_file", videos: "clip_file" }[stage];
    if (key && s.status === "error") {   // frames / videos skip finished shots: say so, with the count
      const done = data.shots.filter((x) => x[key]).length;
      label = t("从断点继续（已完成 {0}/{1}）", done, data.shots.length);
    } else if (stopped) label = t("重新运行此步");
    h += `<button data-run="${stage}" ${stopped ? `class="primary"` : ""}>${label}</button>`;
  }
  h += extra + `</div>`;
  if (s.msg && s.status === "error") h = `<div class="${stopped ? "muted" : "issues"}">${stopped ? t("已停止。") : esc(s.msg)}</div>` + h;
  return h;
}

function bindCommon() {
  $("#panel").querySelectorAll("[data-approve]").forEach((b) => b.onclick = async () => { await api(`/api/projects/${cur}/approve/${b.dataset.approve}`, {}); view = null; refresh(); });
  $("#panel").querySelectorAll("[data-run]").forEach((b) => b.onclick = async () => { await api(`/api/projects/${cur}/run/${b.dataset.run}`, {}); refresh(); });
  $("#panel").querySelectorAll("[data-act]").forEach((b) => b.onclick = async () => {
    if (b.dataset.confirm && !window.confirm(b.dataset.confirm)) return;
    await api(`/api/projects/${cur}/action`, { task: b.dataset.act, ...(b.dataset.sid ? { sid: b.dataset.sid } : {}) }); refresh();
  });
}

const F = (p) => `/files/${cur}/${p}`;

function renderPanel(stage) {
  const st = data.state, P = $("#panel");
  const c = st.concept;
  let h = `<h2>${esc(stageLabel(stage, data.labels[stage]))}</h2>`;
  const isVj = data.opts?.vmode === "vj";
  if (isVj && ["refs", "design", "frames", "videos"].includes(stage)) {
    h += vjPanel(stage);
  } else if (stage === "concept") {
    if (!c) h += `<p class="muted">${t("Claude 正在根据你的描述写概念、歌词和成员形象…")}</p>` + actionsBar(stage);
    else {
      h += `<div class="kv"><div>${t("标题")}</div><input id="c_title" value="${esc(c.title)}">
        <div>${t("曲风")}</div><textarea id="c_style" rows="2">${esc(c.style)}</textarea>
        ${c.vj ? "" : `${c.montage ? "" : `<div>${t("舞台底图")}</div><textarea id="c_plate" rows="3">${esc(c.stage_plate)}</textarea>`}
        <div>${t("画面风格")}</div><textarea id="c_fstyle" rows="2">${esc(c.frame_style)}</textarea>`}</div>
        ${c.vj ? `<p class="muted">${t("VJ 模式：没有成员和舞台，画面方案在分析完节拍后按段落设计。")}</p>` : c.montage ? `<p class="muted">${t("人物快剪：画面风格是所有人物共用的画风；人物在分析完节拍后写出来，可以逐个修改。")}</p>` : `<div class="label">${t("成员")}</div>`}` + c.members.map((m, i) => `<div class="kv"><div>${esc(m.name)}</div>
        <textarea data-m="${i}" rows="3">${esc(m.look)}</textarea></div>`).join("") +
        (c.locations?.length ? `<div class="label">${t("场景（故事模式）")}</div>` + c.locations.map((l, i) => `<div class="kv"><div>${esc(l.key)}</div>
        <textarea data-loc="${i}" rows="2">${esc(l.description)}</textarea></div>`).join("") : "") +
        (c.vj || c.montage ? "" : `<div class="label">${t("灯光状态")}</div>`) + `<div class="muted">${c.lights.map((l) => `<b>${esc(l.key)}</b>: ${esc(l.description)}`).join("<br>")}</div>
        <div class="label">${t("歌词")}</div><textarea id="c_lyrics" rows="18">${esc(c.lyrics)}</textarea>` +
        actionsBar(stage, `<button id="savec">${t("保存修改")}</button><button data-act="regen_concept" data-confirm="${esc(t("重新让 Claude 写概念？当前修改会丢失。"))}">${t("重新生成概念")}</button>`);
    }
  } else if (stage === "music") {
    h += musicPanel(st);
  } else if (stage === "analysis") {
    h += `<p class="muted">${t("按乐谱/节拍切小节、段落和人声小节，并用 Demucs 分离人声（供对口型）。")}</p>` + actionsBar(stage);
  } else if (stage === "refs") {
    h += Object.entries(data.refs).map(([name, r]) => `<div class="label refhead">${esc(name)} ${r.chosen ? esc(t("· 已选 {0}（{1}）", r.chosen.cand, t(r.chosen.reason === "from the cast library" ? "来自角色库" : r.chosen.reason))) : ""}
      ${r.chosen ? `<button data-castsave="${esc(name)}">${t(r.cast_id ? "更新角色库" : "存入角色库")}</button>` : ""}</div>
      <div class="refs">${r.cands.map((f, k) => `<div class="card ${r.chosen && r.chosen.cand === k ? "chosen" : ""}" data-ref="${esc(name)}" data-k="${k}">
      <img src="${F("shots/refs/" + f)}?v=${Date.now() % 100000}"><div class="meta">${t("候选 {0}", k)}</div></div>`).join("")}</div>`).join("");
    h += actionsBar(stage, `<button data-act="regen_refs">${t("重新生成候选")}</button>`);
  } else if (stage === "design" && data.montage) {
    h += montagePanel();
  } else if (stage === "design") {
    h += `<div id="board"><p class="muted">${t("读取分镜…")}</p></div>`;
    if (data.plates?.length) h += `<details><summary>${t(data.plates.length > 1 ? "场景底图" : "舞台底图")}</summary><div class="platerow">${data.plates.map((f) =>
      `<figure><img src="${F(f)}?v=${st.stages.design.t || 0}"><figcaption>${esc(f.split("/").pop().replace(".png", ""))}</figcaption></figure>`).join("")}</div></details>`;
    const states = data.shots.some((s) => s.end_state);   // designs made before the state chain have none
    h += `<details><summary>${t("完整提示词表")}</summary><div class="tablewrap"><table><tr>${["镜头", "小节", "时长", "景别", "成员", "口型", "歌词", ...(states ? ["接上一镜"] : []), "首帧", "运动", ...(states ? ["结束状态"] : [])].map((x) => `<th>${t(x)}</th>`).join("")}</tr>` +
      data.shots.map((s) => `<tr><td>${s.id}</td><td>${s.bars.join("–")}</td><td>${s.seconds.toFixed(1)}</td><td>${esc(s.shot)}</td>
        <td>${esc(s.members.join(", "))}</td><td>${esc(s.lipsync || "")}</td><td>${esc(s.lyrics.join(" / "))}</td>
        ${states ? `<td class="state">${esc(s.prev_state || "")}</td>` : ""}
        <td>${esc(s.frame.prompt)}</td><td>${esc(s.video.prompt)}</td>${states ? `<td class="state">${esc(s.end_state || "")}</td>` : ""}</tr>`).join("") + `</table></div></details>`;
    h += actionsBar(stage, `<button data-act="regen_design" data-confirm="${esc(t("重新设计全部分镜？"))}">${t("重新设计分镜")}</button>`);
  } else if (stage === "frames" || stage === "videos") {
    const vid = stage === "videos";
    const n = data.shots.length, have = data.shots.filter((s) => vid ? s.clip_file : s.frame_file).length;
    const fails = data.shots.filter((s) => (vid ? s.qc_clip : s.qc_frame)?.ok === false).length;
    h += `<p class="muted">${t("{0}/{1} 已生成 · 需要你看 {2} · 点击镜头可改提示词并单独重做", have, n, fails)}</p><div class="grid">` +
      data.shots.map((s) => {
        const q = vid ? s.qc_clip : s.qc_frame;
        const badge = q ? `<span class="badge ${q.ok ? "ok" : "bad"}" title="${esc((q.ok ? q.minor || [] : q.issues).join("\n"))}">${q.ok ? "QC ✓" + (q.minor?.length ? " · " + t("有备注") : "") : "⚠ " + t("需要你看")}</span>` : "";
        const media = vid ? (s.clip_file ? `<video src="${F(s.clip_file)}" muted loop preload="metadata"></video>` : `<img>`)
          : (s.frame_file ? `<img src="${F(s.frame_file)}" loading="lazy">` : `<img>`);
        return `<div class="card" data-shot="${s.id}">${media}${badge}<div class="meta">${s.id} · ${esc(s.shot)}${s.figure ? "" : " · " + esc(s.members.join("+") || t("空镜"))}${s.lipsync ? " · 🎤" + esc(s.lipsync) : ""}</div></div>`;
      }).join("") + `</div>`;
    const unchecked = data.shots.filter((s) => (vid ? s.clip_file : s.frame_file) && !(vid ? s.qc_clip : s.qc_frame)).length;
    h += actionsBar(stage, data.state.stages[stage].status === "done" && unchecked
      ? `<button data-act="qc" data-sid="${vid ? "clips" : "frames"}">${t("补做质检（{0} 个未查）", unchecked)}</button>` : "");
  } else if (stage === "assemble") {
    const portrait = data.opts?.aspect === "9:16";
    h += st.final ? `<video controls src="${F(st.final)}" style="${portrait ? "height:70vh" : "width:100%"};border-radius:8px;display:block"></video><p><a href="${F(st.final)}" download>${esc(t("下载 {0}", st.final))}</a></p>`
      : `<p class="muted">${t("按小节时间轴把所有片段拼接成片。")}</p>`;
    h += postPanel(data.post, data.sections);
    h += actionsBar(stage, `<button id="postgo" class="${st.final ? "" : "hidden"}">${t("保存后期设置并重新拼接")}</button>`);
    h += publishPanel(st);
  }
  P.innerHTML = h;
  bindCommon();
  if (stage === "music") bindMusic(st);
  if (stage === "design") { if (isVj) initVj(); else if (data.montage) bindMontage(); else initBoard(); }
  if (stage === "assemble") { bindPost(); initPublish(); }
  const save = $("#savec");
  if (save) save.onclick = async () => {
    const nc = structuredClone(c);
    nc.title = $("#c_title").value; nc.style = $("#c_style").value; nc.stage_plate = $("#c_plate")?.value ?? nc.stage_plate;
    nc.frame_style = $("#c_fstyle")?.value ?? nc.frame_style; nc.lyrics = $("#c_lyrics").value;
    P.querySelectorAll("[data-m]").forEach((x) => nc.members[+x.dataset.m].look = x.value);
    P.querySelectorAll("[data-loc]").forEach((x) => nc.locations[+x.dataset.loc].description = x.value);
    if (nc.locations?.length) nc.stage_plate = nc.locations[0].description;
    await api(`/api/projects/${cur}/concept`, { concept: nc }); save.textContent = t("已保存"); lastPanelKey = "";
  };
  P.querySelectorAll("[data-castsave]").forEach((b) => b.onclick = async () => {
    try { await api("/api/cast/save", { pid: cur, name: b.dataset.castsave }); }
    catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
    b.textContent = t("已保存到角色库"); b.disabled = true;
    setTimeout(() => { lastPanelKey = ""; refresh(); }, 1200);
  });
  P.querySelectorAll("[data-ref]").forEach((el) => el.onclick = async () => {
    await api(`/api/projects/${cur}/pick_ref`, { name: el.dataset.ref, k: +el.dataset.k }); lastPanelKey = ""; refresh();
  });
  P.querySelectorAll("video").forEach((v) => { v.onmouseenter = () => v.play(); v.onmouseleave = () => v.pause(); });
  P.querySelectorAll("[data-shot]").forEach((el) => el.onclick = () => openShot(el.dataset.shot, stage === "videos"));
}

// ---------- character montage (MV type "montage"): the character list is the design
function montagePanel() {
  const chars = data.state.montage?.characters || [], m = data.montage;
  if (!chars.length) return `<p class="muted">${t("分析完节拍后，模型会写出一组不同的人物。")}</p>` + actionsBar("design");
  const byId = Object.fromEntries(data.shots.map((s) => [s.id, s]));
  return montageRange() + `<p class="muted">${t("{0} 个人物 · 成片 {1} 个切点 · 改了的人物会重新出图和动画，没改的保留", chars.length, m.cuts)}</p>
    ${montageCut(chars)}
    <div class="label">${t("人物")}</div>
    <div id="montchars">${chars.map((c, i) => montageRow(c, byId[`s${String(i + 1).padStart(3, "0")}`])).join("")}</div>
    <div class="row" style="margin-top:8px"><button id="montadd">${t("添加人物")}</button><button id="montsave" class="primary">${t("保存人物")}</button></div>` +
    actionsBar("design", `<button data-act="regen_design" data-confirm="${esc(t("让模型重新写一组人物？当前人物和已生成的图都会换掉（文件保留）。"))}">${t("重新写一组人物")}</button>`);
}

// song range + aspect ratio: a new range only re-cuts (pictures and clips stay); a new aspect makes them again
function montageRange() {
  const m = data.montage, o = data.opts, bars = m.bars || [];
  if (!bars.length) return "";
  const custom = typeof o.range === "object", [a, b] = m.range || [bars[0][0], bars[bars.length - 1][0]];
  const barOpt = (v) => bars.map(([i, st, sec]) => `<option value="${i}" ${i === v ? "selected" : ""}>${i} · ${esc(sec)} · ${st.toFixed(1)}s</option>`).join("");
  return `<div class="rangebar"><span class="muted">${t("范围")}</span>
    <select id="mrange">${Object.entries(RANGE_LABEL).map(([k, l]) => `<option value="${k}" ${!custom && o.range === k ? "selected" : ""}>${t(l)}</option>`).join("")}
      <option value="custom" ${custom ? "selected" : ""}>${t("自定义小节")}</option></select>
    <span id="mcustom" class="${custom ? "" : "hidden"}">${t("从")} <select id="mfrom">${barOpt(a)}</select> ${t("到")} <select id="mto">${barOpt(b)}</select></span>
    <span class="muted">${t("画幅")}</span><select id="maspect">${["16:9", "9:16", "1:1"].map((x) => `<option ${o.aspect === x ? "selected" : ""}>${x}</option>`).join("")}</select>
    <button id="mropts" class="hidden">${t("应用")}</button>
    <span class="muted">${m.range ? t("当前：小节 {0}–{1}", a, b) : t("当前：整首")} · ${m.seconds}s</span></div>
    <p class="muted small">${t("改范围只重新排切点，已生成的人物图和动画都保留；改画幅要全部重新生成。")}</p>`;
}

// per-section cut: density, speed-up into the next section, a character pinned to the section start
const EVERY_LABEL = { beat: "每拍", "2beat": "每 2 拍（半小节）", bar: "每小节", "2bar": "每 2 小节", "4bar": "每 4 小节" };
function montageCut(chars) {
  const m = data.montage;
  if (!m.plan) return "";
  const keyOf = (i) => data.shots[i]?.key, nameOf = {}, hue = {};
  chars.forEach((c, i) => { if (keyOf(i)) { nameOf[keyOf(i)] = c.name; hue[keyOf(i)] = (i * 137) % 360; } });
  const opt = (v, cur, l) => `<option value="${v}" ${v === cur ? "selected" : ""}>${esc(l)}</option>`;
  const rows = m.plan.map((p) => `<tr data-msec="${p.index}">
    <td>${esc(p.name)}${p.loud ? " 🔊" : ""}</td><td class="muted small">${p.start.toFixed(1)}–${p.end.toFixed(1)}s · ${p.bars || "?"} ${t("小节")}</td>
    <td><select data-mc="every">${opt("", p.every, t("自动（{0}）", t(EVERY_LABEL[p.default_every])))}${m.every.map((k) => opt(k, p.every, t(EVERY_LABEL[k]))).join("")}</select></td>
    <td><select data-mc="ramp">${opt("auto", p.ramp, t("自动（{0}）", p.default_ramp ? t("加速") : t("不加速")))}${opt("on", p.ramp, t("段尾加速"))}${opt("off", p.ramp, t("不加速"))}</select></td>
    <td><select data-mc="pin">${opt("", p.pin, t("— 不指定"))}${chars.map((c, i) => keyOf(i) ? opt(keyOf(i), p.pin, c.name) : "").join("")}</select></td></tr>`).join("");
  const tl = m.timeline || [], t0 = tl.length ? tl[0][1] : 0, total = tl.length ? tl[tl.length - 1][1] + tl[tl.length - 1][2] - t0 : 1;
  const strip = tl.map(([k, st, sec, hold]) => `<div title="${esc((nameOf[k] || k) + " · " + st.toFixed(2) + "s · " + sec.toFixed(2) + "s")}"
    style="flex:0 0 ${(sec / total * 100).toFixed(3)}%;background:hsl(${hue[k] ?? 0},55%,${hold ? 32 : 48}%);border-left:${hold ? "0" : "1px solid #000"};height:22px"></div>`).join("");
  return `<div class="label">${t("剪切节奏")}</div>
    <p class="muted small">${t("每段多久换一个人物；「段尾加速」让段落最后几小节越切越快（2 小节 → 1 小节 → 每拍）冲进下一段；「开场人物」让这个人物在段落第一拍出现。超过 5 秒的镜头同一人物继续（片段播完会从头再播）。只重新排切点，不用重新生成。")}</p>
    <table class="mcut"><tr class="muted small"><th>${t("段落")}</th><th></th><th>${t("剪切密度")}</th><th>${t("段尾加速")}</th><th>${t("开场人物")}</th></tr>${rows}</table>
    <div class="row" style="margin:6px 0"><button id="mcutsave">${t("应用剪切节奏")}</button><span class="muted small">${t("{0} 个切点，下方色条 = 成片时间轴（一种颜色一个人物，暗色 = 同一人物继续）", tl.length)}</span></div>
    <div style="display:flex;width:100%;overflow:hidden;border-radius:4px">${strip}</div>`;
}

function montageRow(c, s) {
  const img = s?.frame_file ? `<img src="${F(s.frame_file)}" style="width:120px;border-radius:6px">` : `<div class="muted small" style="width:120px">${t("还没出图")}</div>`;
  return `<div class="montchar row" style="align-items:flex-start;gap:10px;margin:8px 0" ${c.cast ? `data-cast="${esc(c.cast)}"` : ""}>${img}
    <div style="flex:1;display:grid;gap:4px">
      <div class="row"><input data-mk="name" value="${esc(c.name)}" style="width:12em"> <span class="muted small">${t("强调色")}</span>
        <input data-mk="accent" value="${esc(c.accent)}" style="width:9em">${c.cast ? `<span class="muted small">${t("角色库")}</span>` : ""}
        <button data-mdel title="${esc(t("删除"))}">✕</button></div>
      <textarea data-mk="prompt" rows="2" placeholder="${esc(t("人物画面（英文更好）"))}">${esc(c.prompt)}</textarea>
      <input data-mk="motion" value="${esc(c.motion)}" placeholder="${esc(t("小幅动作，例如：翅膀轻轻扇动"))}">
    </div></div>`;
}

function bindMontage() {
  const box = $("#montchars");
  if (!box) return;
  const read = () => [...box.querySelectorAll(".montchar")].map((r) => ({
    ...Object.fromEntries([...r.querySelectorAll("[data-mk]")].map((el) => [el.dataset.mk, el.value.trim()])),
    ...(r.dataset.cast ? { cast: r.dataset.cast } : {}) })).filter((c) => c.prompt);
  const bindDel = () => box.querySelectorAll("[data-mdel]").forEach((b) => b.onclick = () => b.closest(".montchar").remove());
  bindDel();
  $("#montadd").onclick = () => {
    const n = box.querySelectorAll(".montchar").length;
    if (n >= 16) return alert(t("最多 16 个人物"));
    box.insertAdjacentHTML("beforeend", montageRow({ name: `#${n + 1}`, prompt: "", motion: "", accent: data.montage.accents[n % data.montage.accents.length] }));
    bindDel();
  };
  const showApply = () => { $("#mcustom").classList.toggle("hidden", $("#mrange").value !== "custom"); $("#mropts").classList.remove("hidden"); };
  ["#mrange", "#mfrom", "#mto", "#maspect"].forEach((id) => { const el = $(id); if (el) el.onchange = showApply; });
  const ap = $("#mropts"); if (ap) ap.onclick = async () => {
    const rv = $("#mrange").value, aspect = $("#maspect").value;
    const range = rv === "custom" ? { bars: [+$("#mfrom").value, +$("#mto").value] } : rv;
    if (aspect !== data.opts.aspect && !confirm(t("改画幅后所有人物的图和动画都要重新生成（旧文件保留）。继续？"))) return;
    try { await api(`/api/projects/${cur}/montage/opts`, { range, aspect }); }
    catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
    lastPanelKey = ""; setTimeout(refresh, 1500);
  };
  const cs = $("#mcutsave"); if (cs) cs.onclick = async () => {
    const sections = {};
    document.querySelectorAll("[data-msec]").forEach((r) => {
      const v = Object.fromEntries([...r.querySelectorAll("[data-mc]")].map((el) => [el.dataset.mc, el.value]));
      sections[r.dataset.msec] = { every: v.every || undefined, ramp: v.ramp === "auto" ? undefined : v.ramp, pin: v.pin || undefined };
    });
    try { await api(`/api/projects/${cur}/montage/cut`, { sections }); }
    catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
    lastPanelKey = ""; refresh();
  };
  $("#montsave").onclick = async () => {
    const characters = read();
    if (!characters.length) return alert(t("至少要一个人物"));
    try { await api(`/api/projects/${cur}/montage`, { characters }); } catch (e) { return alert(e.message); }
    lastPanelKey = ""; refresh();
  };
}

// ---------- post-production (final cut): captions, music-driven effects, colour grade, upscale
const GRADE_OPTS = [["none", "原色"], ["warm", "暖调"], ["cool", "冷调"], ["tealorange", "青橙电影"], ["vintage", "复古"], ["bw", "黑白"], ["silver", "银色单色 + 强调色"], ["contrast", "高对比"]];

function postPanel(post, sections) {
  if (!post) return "";
  const c = post.captions, fx = post.fx;
  const sel = (id, list, v) => `<select id="${id}">${list.map(([k, l]) => `<option value="${k}" ${k === v ? "selected" : ""}>${t(l)}</option>`).join("")}</select>`;
  return `<div class="label">${t("后期")}</div><div class="kv postkv">
    <div>${t("歌词字幕")}</div><div class="row"><label class="chk"><input type="checkbox" id="pcap" ${c.on ? "checked" : ""}>${t("卡拉 OK 字幕")}</label>
      ${sel("pcapst", [["classic", "经典（底部）"], ["bold", "大字（下三分之一）"], ["minimal", "简洁（左下，无高亮）"]], c.style)}</div>
    <div>${t("鼓点闪光")}</div><div class="row"><input type="range" id="ppulse" min="0" max="1" step="0.1" value="${fx.pulse}"><span class="muted" id="ppulsev">${fx.pulse}</span></div>
    <div>${t("鼓点推镜")}</div><div class="row"><input type="range" id="ppunch" min="0" max="1" step="0.1" value="${fx.punch}"><span class="muted" id="ppunchv">${fx.punch}</span></div>
    <div>${t("效果范围")}</div>${sel("pwhere", [["all", "整首"], ["chorus", "只在副歌"], ["high", "只在高能量段落"]], fx.where)}
    <div>${t("镜像")}</div>${sel("pmirror", [["off", "关"], ["lr", "左右镜像（对称）"], ["quad", "万花筒（四向）"], ["auto", "自动：主歌镜像，副歌万花筒"]], post.mirror || "off")}
    <div>${t("分屏")}</div><div>${sel("psplit", [["off", "关"], ["loud", "副歌和高能量段"], ["all", "整首"], ["pick", "选择段落…"]], post.split || "off")}
      <label id="psplittimes" class="row ${["loud", "all"].includes(post.split) ? "" : "hidden"}" style="margin-top:6px">${t("每段次数")}
        ${sel("psplitn", [["0", "每 4 小节一次"], ["1", "1 次"], ["2", "2 次"], ["3", "3 次"], ["4", "4 次"]], String(post.split_times || 0))}</label>
      <div id="psplitsecs" class="${post.split === "pick" ? "" : "hidden"}" style="margin-top:6px">${(sections || []).filter((s) => s.rounds > 0).map((s) => {
        const n = (post.split_n || {})[s.index] || s.rounds;
        return `<div class="row"><label class="chk"><input type="checkbox" data-splitsec="${s.index}" ${(post.split_secs || []).includes(s.index) ? "checked" : ""}>${esc(s.name)} <span class="muted small">${fmtT(s.start)}–${fmtT(s.end)}</span></label>
          <label class="small">${t("次数")} <input type="number" data-splitn="${s.index}" min="1" max="${s.rounds}" value="${Math.min(n, s.rounds)}" style="width:4em"> <span class="muted">/ ${s.rounds}</span></label></div>`;
      }).join("")}</div>
      <div class="muted small">${t("每 4 小节：1 → 4 → 9 → 4 → 合回 1，切换在小节线上")}</div></div>
    <div>${t("斜切转场")}</div><div>${sel("pslant", [["off", "关"], ["loud", "副歌和高能量段"], ["all", "每个切点"]], post.slant || "off")}
      <div class="muted small">${t("下一个镜头从倾斜的面板里滑进来，落在切点（节拍）上")}</div></div>
    <div>${t("标题文字")}</div><div><div class="row"><label class="chk"><input type="checkbox" id="pttl" ${(post.title || {}).on ? "checked" : ""}>${t("海报式标题（顶部宽字距 + 底部小字）")}</label>
        ${sel("pttlwhen", [["always", "全程"], ["start", "只在开头 8 秒"]], (post.title || {}).when || "always")}</div>
      <div id="pttlbox" class="${(post.title || {}).on ? "" : "hidden"}" style="margin-top:6px">
        <input id="pttltext" style="width:100%" maxlength="80" placeholder="${esc(t("标题（留空 = 歌名）"))}" value="${esc((post.title || {}).text || "")}">
        ${[0, 1, 2].map((i) => `<input data-ttlline="${i}" style="width:100%;margin-top:4px" maxlength="120" placeholder="${esc(t("小字第 {n} 行（可空）").replace("{n}", i + 1))}" value="${esc(((post.title || {}).lines || [])[i] || "")}">`).join("")}
        <div class="muted small">${t("开了歌词字幕时小字放到标题下面")}</div></div></div>
    <div>${t("调色")}</div>${sel("pgrade", GRADE_OPTS, post.grade)}
    <div>${t("和声调色")}</div><div>${sel("pharm", [["off", "关"], ["light", "轻"], ["strong", "强"]], post.harmony || "off")}
      <div class="muted small">${t("每个和弦有自己的色调（染在暗部），换和弦时一拍内滑过去；副歌前两小节收暗、第一拍绽放。和弦来自乐谱，没有乐谱时从分轨估计。")}</div></div>
    <div>${t("和声镜头")}</div><div>${sel("pharmm", [["off", "关"], ["light", "轻"], ["strong", "强"]], post.harmony_motion || "off")}
      <div class="muted small">${t("和声紧张时镜头慢慢推近、暗角收紧，回到主和弦时一下松开；借用的暗和弦变朦胧，大调提亮和副歌第一拍发光；段落落在主和弦时最后半拍定格。")}</div></div>
    <div>${t("导出")}</div><select id="pup">${[["off", "原始尺寸"], ["1080", "放大到 1080p（普通插值，很快）"], ["2k", "2K（AI 超分，每段动画约 1 分钟）"], ["2k_hq", "2K 高画质（SeedVR2，每段动画约 6.5 分钟）"]]
      .map(([v, l]) => `<option value="${v}" ${(post.upscale === true ? "1080" : post.upscale || "off") === v ? "selected" : ""}>${t(l)}</option>`).join("")}</select>
  </div><p class="muted">${t("鼓点效果用 Demucs 分出的鼓轨找底鼓；字幕按小节显示歌词，逐字高亮是均匀分配的。")}</p>`;
}

function bindPost() {
  const ps = $("#psplit"); if (ps) ps.onchange = () => {
    $("#psplitsecs").classList.toggle("hidden", ps.value !== "pick");
    $("#psplittimes").classList.toggle("hidden", !["loud", "all"].includes(ps.value));
  };
  const pt = $("#pttl"); if (pt) pt.onchange = () => $("#pttlbox").classList.toggle("hidden", !pt.checked);
  ["ppulse", "ppunch"].forEach((id) => { const el = $("#" + id); if (el) el.oninput = () => { $(`#${id}v`).textContent = el.value; }; });
  const go = $("#postgo");
  if (!go) return;
  const save = async () => {
    const post = { captions: { on: $("#pcap").checked, style: $("#pcapst").value },
      fx: { pulse: +$("#ppulse").value, punch: +$("#ppunch").value, where: $("#pwhere").value },
      grade: $("#pgrade").value, harmony: $("#pharm").value, harmony_motion: $("#pharmm").value, upscale: $("#pup").value, mirror: $("#pmirror").value,
      title: { on: $("#pttl").checked, text: $("#pttltext").value.trim(), when: $("#pttlwhen").value,
        lines: [...document.querySelectorAll("[data-ttlline]")].map((el) => el.value.trim()) },
      split: $("#psplit").value, slant: $("#pslant").value, split_secs: [...document.querySelectorAll("[data-splitsec]:checked")].map((el) => +el.dataset.splitsec),
      split_times: +$("#psplitn").value,
      split_n: Object.fromEntries([...document.querySelectorAll("[data-splitn]")].map((el) => [el.dataset.splitn, Math.max(1, Math.min(+el.max, +el.value || 1))])) };
    await api(`/api/projects/${cur}/post`, { post });
  };
  go.onclick = async () => { await save(); await api(`/api/projects/${cur}/action`, { task: "assemble" }); lastPanelKey = ""; refresh(); };
  // before the first cut the settings are saved when the stage runs
  const run = $("#panel").querySelector('[data-run="assemble"]');
  if (run) { const orig = run.onclick; run.onclick = async () => { await save(); orig(); }; }
}

// ---------- music stage: local YuE2 / Suno / uploaded file
const SRC_LABEL = { yue2: "本地 YuE2", suno: "Suno", upload: "上传音频文件" };
const NEEDS_MSG = {
  not_signed_in: "先登录 Suno，再点「运行此步」生成。",
  requires_credit: "下载这首歌要消耗 1 个 Suno 下载额度。可以批准下载，或者在 suno.com 自己下载后上传文件。",
  upload: "上传一个音频文件（mp3 / wav / flac …）。",
};
let sunoInfo = null;

function musicPanel(st) {
  const m = st.music, src = m.source || "yue2", status = st.stages.music.status, busy = status === "running";
  const cur = m.current || {};
  if (src === "library") return libraryMusicPanel(st);
  let h = `<div class="srcbar"><span class="muted">${t("歌曲来源")}</span>` + Object.keys(SRC_LABEL).map((k) =>
    `<button data-src="${k}" class="${k === src ? "on" : ""}" ${busy ? "disabled" : ""}>${t(SRC_LABEL[k])}</button>`).join("") + `</div>`;
  if (data.has_audio) {
    const cs = cur.source || "yue2";
    h += `<audio controls src="${F("audio/song.wav")}?t=${m.runs.length}" style="width:100%"></audio><p class="muted">` +
      t("当前歌曲来自：{0}", t(SRC_LABEL[cs] || cs)) +
      (cs === "yue2" ? ` · ${t("种子 {0} · 已生成 {1} 版", cur.seed ?? m.seed, m.runs.filter((r) => (r.source || "yue2") === "yue2").length)}` : "") +
      (cur.truncated ? ` · <span class='issues'>${t("上一版被截断")}</span>` : "") +
      (cs !== "yue2" ? ` · ${t("无乐谱，分析阶段只按音频切小节/段落")}` : "") + `</p>`;
  } else if (busy) {
    h += `<p class="muted">${src === "suno" ? t("Suno 生成中（一次 2 首，约 1–3 分钟）…") : t("YuE2 生成中（约 2–4 分钟，会先关闭 ComfyUI）…")}</p>`;
  }
  if (m.needs) h += `<div class="issues">${esc(t(NEEDS_MSG[m.needs.reason] || "Suno 无法下载这首歌（{0}）：请在 suno.com 自己下载后上传文件。", m.needs.reason))}</div>`;
  let extra = "";
  if (src === "yue2") {
    if (data.has_audio) extra = `<button data-act="regen_music">${t("换种子重新生成")}</button>`;
  } else if (src === "suno") {
    h += `<div id="sunobox" class="muted">${t("正在读取 Suno 账户…")}</div>`;
    const clips = m.suno?.clips || [];
    if (clips.length) {
      h += `<div class="label">${t("Suno 生成的歌（一次 2 首，选一首用）")}</div><div class="clips">` + clips.map((c) => {
        const used = cur.source === "suno" && cur.clip_id === c.id && data.has_audio;
        const needCredit = m.needs?.reason === "requires_credit" && m.needs.id === c.id;
        const btn = used ? `<span class="badge ok">${t("正在使用")}</span>`
          : c.status !== "complete" ? ""
          : needCredit ? `<button class="primary" data-sunodl="${esc(c.id)}" data-credit="1">${t("批准：消耗 1 个下载额度")}</button>`
          : `<button data-sunodl="${esc(c.id)}" ${busy ? "disabled" : ""}>${t("下载并使用这首")}</button>`;
        return `<div class="clip ${used ? "chosen" : ""}">${c.cover ? `<img src="${esc(c.cover)}" alt="">` : ""}<div>
          <b>${esc(c.title || c.id.slice(0, 8))}</b> <span class="muted">${c.duration ? Math.round(c.duration) + "s" : ""} · ${esc(c.status)}</span><br>
          ${c.song_url ? `<a href="${esc(c.song_url)}" target="_blank" rel="noopener">${t("在 suno.com 试听 / 手动下载")}</a>` : ""} ${btn}
        </div></div>`;
      }).join("") + `</div>`;
    }
    if (status !== "pending") extra = `<button data-act="regen_music" data-confirm="${esc(t("用 Suno 再生成 2 首？会消耗 Suno 积分。"))}">${t("重新生成（消耗 Suno 积分）")}</button>`;
  }
  if (src !== "yue2") {
    h += `<div class="label">${src === "suno" ? t("或者：上传你在 suno.com 下载的文件") : t("上传音频文件")}</div>
      <div class="upload"><input type="file" id="songfile" accept="audio/*,.mp3,.wav,.flac,.m4a,.ogg"><button id="songup">${t("上传并使用")}</button></div>`;
  }
  return h + actionsBar("music", extra, !!m.needs || !data.has_audio);
}

// MV project whose song comes from the music studio
function libraryMusicPanel(st) {
  const m = st.music, song = libSongs.find((s) => s.id === m.song_id);
  let h = `<p>${t("歌曲来自音乐工作室：")}<a href="#" data-opensong="${esc(m.song_id)}"><b>${esc(song?.title || m.song_id)}</b></a></p>`;
  if (data.has_audio) h += `<audio controls src="${F("audio/song.wav")}?t=${m.runs.length}" style="width:100%"></audio>`;
  else if (st.stages.music.status !== "waiting") h += `<p class="muted">${t("运行这一步会把曲库里的歌复制到项目。")}</p>`;
  if (st.stages.music.status === "waiting" && !data.has_audio) h += `<div class="issues">${t("这首歌还没有音频：先在音乐工作室生成完。")}</div>`;
  const others = libSongs.filter((s) => s.has_audio && s.id !== m.song_id);
  if (others.length) h += `<div class="label">${t("换一首")}</div><div class="upload"><select id="swapsong">${others.map((s) =>
    `<option value="${esc(s.id)}">${esc(s.title || s.id)}${s.duration ? " · " + fmtDur(s.duration) : ""}</option>`).join("")}</select>
    <button id="swapgo">${t("换成这首")}</button></div><p class="muted">${t("换歌后，分析及之后的步骤会重新开始（已生成的文件保留）；概念的画面设计不变，歌名/歌词换成新歌的。")}</p>`;
  return h + actionsBar("music", "", !data.has_audio);
}

async function loadSuno(force) {
  if (!$("#sunobox")) return;
  try { sunoInfo = await api(`/api/suno${force ? "?refresh=1" : ""}`); } catch (e) { sunoInfo = { signed_in: false, error: e.message }; }
  const box = $("#sunobox");
  if (!box) return;
  const s = sunoInfo;
  box.innerHTML = s.signed_in
    ? `${t("已登录 Suno")} · ${esc(s.plan || "")} · ${t("积分 {0}", s.credits ?? "?")} · ${t("下载额度 {0}", s.download_credits ?? "?")}${s.models ? " · " + esc(s.models.join(", ")) : ""}
       ${s.error ? `<span class="issues">${esc(s.error)}</span>` : ""} <button id="sunoout">${t("退出")}</button>`
    : `${t("未登录 Suno")} <button id="sunoin" class="primary">${t("登录 Suno")}</button>${s.error ? ` <span class="issues">${esc(s.error)}</span>` : ""}`;
  const i = $("#sunoin"), o = $("#sunoout");
  if (i) i.onclick = async () => {
    const w = window.open("about:blank", "_blank");   // open synchronously so the popup isn't blocked
    try { const r = await api("/api/suno/login"); w.location = r.url; } catch (e) { w.close(); return alert(e.message); }
    box.insertAdjacentHTML("beforeend", ` <span>${t("在新标签页完成登录后点")} <button id="sunore">${t("刷新")}</button></span>`);
    $("#sunore").onclick = () => loadSuno(true);
  };
  if (o) o.onclick = async () => { await api("/api/suno/logout", {}); loadSuno(true); };
}

function bindMusic(st) {
  $("#panel").querySelectorAll("[data-opensong]").forEach((a) => a.onclick = (e) => { e.preventDefault(); selectSong(a.dataset.opensong); });
  const sg = $("#swapgo");
  if (sg) sg.onclick = async () => {
    if (!confirm(t("换成这首歌？分析及之后的步骤会重新开始。"))) return;
    await api(`/api/projects/${cur}/action`, { task: "use_song", song_id: $("#swapsong").value }); lastPanelKey = ""; refresh();
  };
  $("#panel").querySelectorAll("[data-src]").forEach((b) => b.onclick = async () => {
    await api(`/api/projects/${cur}/music_source`, { source: b.dataset.src }); lastPanelKey = ""; refresh();
  });
  $("#panel").querySelectorAll("[data-sunodl]").forEach((b) => b.onclick = async () => {
    const credit = !!b.dataset.credit;
    if (credit && !window.confirm(t("确定消耗 1 个 Suno 下载额度下载这首歌？"))) return;
    b.disabled = true;
    await api(`/api/projects/${cur}/action`, { task: "suno_download", clip_id: b.dataset.sunodl, confirm: credit });
    refresh();
  });
  const up = $("#songup");
  if (up) up.onclick = async () => {
    const f = $("#songfile").files[0];
    if (!f) return alert(t("先选择一个音频文件"));
    up.disabled = true; up.textContent = t("上传中…");
    const r = await fetch(`/api/projects/${cur}/upload_audio?name=${encodeURIComponent(f.name)}`, { method: "POST", body: f });
    if (!r.ok) { alert(await r.text()); up.disabled = false; up.textContent = t("上传并使用"); return; }
    lastPanelKey = ""; refresh();
  };
  if ((st.music.source || "yue2") === "suno") loadSuno(false);
}

let modalKind = null;   // "shot" | "workflows": re-rendered on language switch
let modalShot = null;

function closeModal() {
  // hiding alone keeps <video>/<audio> playing in the background: stop them and drop the content
  $("#mbox").querySelectorAll("video, audio").forEach(m => { m.pause(); m.removeAttribute("src"); m.load(); });
  $("#mbox").innerHTML = "";
  $("#modal").classList.add("hidden"); modalKind = null;
}

function openShot(sid, vid, keepText) {
  modalKind = "shot"; modalShot = [sid, vid];
  const s = data.shots.find((x) => x.id === sid);
  const q = vid ? s.qc_clip : s.qc_frame;
  // LTX makes up its own soundtrack for every clip (the final MV drops it and uses the song), so the preview
  // mutes the clip and plays the song at this shot's time instead
  const media = vid ? (s.clip_file ? `<video id="mvid" controls autoplay loop muted src="${F(s.clip_file)}"></video>
      <audio id="maud" preload="auto" src="${F("audio/song.wav")}"></audio>
      <div class="muted">${t("预览播放的是原曲这一段（模型生成的片段自带声音，成片不用）")}</div>` : "")
    : (s.frame_file ? `<img src="${F(s.frame_file)}">` : "");
  const vers = vid ? s.clip_versions : s.frame_versions, chosen = vid ? s.clip_file : s.frame_file;
  const strip = vers.length > 1 ? `<div class="label">${t("版本（点选使用哪一版，其余都保留）")}</div><div class="verstrip">` + vers.map((f, k) =>
    `<div class="ver ${f === chosen ? "on" : ""}" data-ver="${esc(f)}">${vid ? `<video src="${F(f)}" muted preload="metadata"></video>` : `<img src="${F(f)}">`}<span>v${k + 1}</span></div>`).join("") + `</div>` : "";
  const ed = s.edit || {};
  const cutEdit = vid ? `<div class="label">${t("剪辑")}</div><div class="row">
      ${s.video.mode === "lipsync" ? `<span class="muted">${t("对口型镜头从头开始（保持口型同步）")}</span>` :
        `${t("从第")} <input id="moffset" type="number" min="0" max="1" step="0.05" value="${ed.offset || 0}" style="width:70px"> ${t("秒开始用")}`}
      <span class="muted">${t("进入方式")}</span><select id="mtrans">${[["cut", "直接切"], ["flash", "白闪"], ["dip", "黑场"], ["fade", "淡入"], ["slant", "斜切面板"]].map(([k, l]) =>
        `<option value="${k}" ${(ed.trans || "cut") === k ? "selected" : ""}>${t(l)}</option>`).join("")}</select>
      <button id="medit">${t("保存剪辑")}</button></div>` : "";
  $("#mbox").innerHTML = `<h2>${esc(t("{0} · 小节 {1} · {2}s", sid, s.bars.join("–"), s.seconds.toFixed(2)))}</h2>${media}${strip}${cutEdit}
    ${q && !q.ok ? `<div class="issues">${esc(t("质检：{0}", q.issues.join(LANG === "en" ? "; " : "；")))}</div>` : ""}
    ${q?.minor?.length ? `<p class="muted small">${esc(t("质检备注（不影响通过）：{0}", q.minor.join(LANG === "en" ? "; " : "；")))}</p>` : ""}
    <div class="label">${vid ? t("运动提示词") : t("首帧提示词")}</div>
    <textarea id="mprompt" rows="6">${esc(keepText ?? (vid ? s.video.prompt : s.frame.prompt))}</textarea>
    <div class="actions"><button class="primary" id="mregen">${t("用此提示词重做")}</button><button id="mclose">${t("关闭")}</button></div>
    <p class="muted">${t("重做首帧后，记得在“视频”步骤里重做这个镜头的视频。")}</p>`;
  $("#modal").classList.remove("hidden");
  $("#mclose").onclick = closeModal;
  $("#mbox").querySelectorAll("[data-ver]").forEach((el) => el.onclick = async () => {
    await api(`/api/projects/${cur}/choose`, { kind: vid ? "clips" : "frames", sid, file: el.dataset.ver });
    await refresh(); openShot(sid, vid);
  });
  const mv = $("#mvid"), ma = $("#maud");
  if (mv && ma) {
    // the clip's "sound" button controls the song; the clip's own audio stays muted
    const off = s.video.mode === "lipsync" ? 0 : ((s.edit || {}).offset || 0);
    const songT = () => Math.max(0, s.start + mv.currentTime - off);
    const sync = () => { if (Math.abs(ma.currentTime - songT()) > 0.15) ma.currentTime = songT(); };
    mv.onplay = () => { sync(); ma.play().catch(() => {}); };
    mv.onpause = () => ma.pause();
    mv.onseeked = sync;
    mv.ontimeupdate = sync;            // also re-syncs when the clip loops back to 0
    mv.onvolumechange = () => {        // the clip's mute button / volume slider control the song
      ma.volume = mv.volume;
      if (!mv.muted) { ma.muted = !ma.muted; mv.muted = true; }
    };
    if (!mv.paused) mv.onplay();
  }
  $("#mbox").querySelectorAll(".ver video").forEach((v) => { v.onmouseenter = () => v.play(); v.onmouseleave = () => v.pause(); });
  const me = $("#medit");
  if (me) me.onclick = async () => {
    const o = $("#moffset");
    await api(`/api/projects/${cur}/shot_edit`, { sid, trans: $("#mtrans").value, ...(o ? { offset: +o.value } : {}) });
    me.textContent = t("已保存（重新拼接后生效）"); await refresh();
  };
  $("#mregen").onclick = async () => {
    const txt = $("#mprompt").value;
    await api(`/api/projects/${cur}/action`, vid ? { task: "regen_clip", sid, motion: txt } : { task: "regen_frame", sid, prompt: txt });
    closeModal(); refresh();
  };
}

// ---------- ComfyUI workflows: choose per role for this project, import API workflows with node mapping
let wfLib = null;

async function openWorkflows() {
  modalKind = "workflows";
  wfLib = await api("/api/workflows");
  const sel = await api(`/api/projects/${cur}/workflows`);
  const rows = Object.entries(wfLib.roles).map(([role, r]) => {
    const opts = wfLib.library.filter((e) => e.role === role)
      .map((e) => `<option value="${esc(e.id)}" ${sel[role] === e.id ? "selected" : ""}>${esc(tr(e.name))}</option>`).join("");
    const isUser = !sel[role].startsWith("builtin:");
    return `<tr><td>${esc(tr(r.label))}</td><td><select data-wfrole="${role}">${opts}</select></td>
      <td>${isUser ? `<button data-wfedit="${esc(sel[role])}">${t("编辑映射")}</button>` : ""}</td></tr>`;
  }).join("");
  $("#mbox").innerHTML = `<h2>${t("ComfyUI 工作流")}</h2>
    <p class="muted">${t("每个生成环节用哪个工作流。改动只影响之后的生成（已生成的首帧/视频不变）；不同工作流画风不同，换了之后建议重做相关镜头。")}</p>
    <table>${rows}</table>
    <div class="label">${t("导入新工作流")}</div>
    <p class="muted">${t("在 ComfyUI 里打开工作流 → 菜单 Export (API) 导出 JSON。导入后系统会自动猜测提示词/种子/图片/音频等节点，请核对。")}</p>
    <div class="row"><input id="wfname" placeholder="${esc(t("名称，例如 Wan 2.2 i2v 480p"))}" style="flex:2">
      <select id="wfrole" style="flex:1">${Object.entries(wfLib.roles).map(([k, r]) => `<option value="${k}">${esc(tr(r.label))}</option>`).join("")}</select></div>
    <div class="row"><input type="file" id="wffile" accept=".json,application/json"><button id="wfparse">${t("解析")}</button></div>
    <div id="wfmap"></div>
    <div class="actions"><button id="wfclose">${t("关闭")}</button></div>`;
  $("#modal").classList.remove("hidden");
  $("#wfclose").onclick = closeModal;
  $("#mbox").querySelectorAll("[data-wfrole]").forEach((s) => s.onchange = async () => {
    await api(`/api/projects/${cur}/workflows`, { role: s.dataset.wfrole, id: s.value }); openWorkflows();
  });
  $("#mbox").querySelectorAll("[data-wfedit]").forEach((b) => b.onclick = async () => {
    const r = await api(`/api/workflows/${encodeURIComponent(b.dataset.wfedit)}`);
    $("#wfname").value = r.entry.name; $("#wfrole").value = r.entry.role;
    renderMapping(r, r.entry.role, null, r.entry);
  });
  $("#wfparse").onclick = async () => {
    const f = $("#wffile").files[0];
    if (!f) return alert(t("先选择一个 JSON 文件"));
    let wf;
    try { wf = JSON.parse(await f.text()); } catch (e) { return alert(t("不是有效的 JSON：") + e.message); }
    const role = $("#wfrole").value;
    if (!$("#wfname").value.trim()) $("#wfname").value = f.name.replace(/\.json$/i, "");
    renderMapping(await api("/api/workflows/inspect", { role, workflow: wf }), role, wf, null);
  };
}

function renderMapping(info, role, wf, existing) {
  const box = $("#wfmap");
  if (!info.ok) { box.innerHTML = `<div class="issues">${info.errors.map((e) => esc(tr(e))).join("<br>")}</div>`; return; }
  const bind = existing ? existing.bind : info.suggest;
  const key = (n, i) => `${n}|${i}`;
  const optsFor = (sel) => `<option value="">${t("（不映射）")}</option>` + info.inputs.map((x) => {
    const v = typeof x.value === "string" ? x.value.slice(0, 40) : JSON.stringify(x.value);
    const k = key(x.node, x.input);
    return `<option value="${esc(k)}" ${sel === k ? "selected" : ""}>#${esc(x.node)} ${esc(x.class)}${x.title ? " “" + esc(x.title) + "”" : ""} · ${esc(x.input)} = ${esc(v)}</option>`;
  }).join("");
  const params = wfLib.roles[role].params;
  const video = wfLib.roles[role].kind === "video";
  box.innerHTML = `<p class="muted">${t("{0} 个节点 · 带 * 的必须映射", info.nodes)}${video ? t("；时长（秒）与帧数映射其一即可") : ""}</p><table>` +
    params.map((p) => `<tr><td>${esc(tr(p.label))}${p.required ? " *" : ""}</td><td><select data-bind="${p.key}">${optsFor(bind[p.key] ? key(...bind[p.key]) : "")}</select></td></tr>`).join("") +
    `</table>` + (video ? `<div class="row">${t("帧率")} <input id="wffps" type="number" value="${existing?.fps ?? 24}" style="width:80px">
      ${t("帧数规则 N×")}<input id="wfmul" type="number" value="${existing?.frame_multiple ?? 1}" style="width:60px">${t("+1（只在映射“帧数”时使用；LTX 填 8，Wan 填 4）")}</div>` : "") +
    `<label class="row"><input type="checkbox" id="wfuse" checked> ${t("保存后用于当前项目")}</label>
     <div class="actions"><button class="primary" id="wfsave">${existing ? t("保存映射") : t("保存到工作流库")}</button>
     ${existing ? `<button class="danger" id="wfdel">${t("从库中移除")}</button>` : ""}</div><div id="wferr" class="issues"></div>`;
  $("#wfsave").onclick = async () => {
    const b = {};
    box.querySelectorAll("[data-bind]").forEach((s) => { if (s.value) b[s.dataset.bind] = s.value.split("|"); });
    const body = { name: $("#wfname").value, role, bind: b, fixed: existing?.fixed || {},
      fps: video ? +$("#wffps").value : 24, frame_multiple: video ? +$("#wfmul").value : 1 };
    if (wf) body.workflow = wf; if (existing) body.id = existing.id;
    const r = await api("/api/workflows/save", body);
    if (!r.ok) { $("#wferr").innerHTML = r.errors.map((e) => esc(tr(e))).join("<br>"); return; }
    if ($("#wfuse").checked) await api(`/api/projects/${cur}/workflows`, { role, id: r.id });
    openWorkflows();
  };
  const del = $("#wfdel");
  if (del) del.onclick = async () => {
    if (!confirm(t("从工作流库移除？（文件保留，已在用的项目仍保留自己的副本）"))) return;
    await api("/api/workflows/remove", { id: existing.id });
    await api(`/api/projects/${cur}/workflows`, { role, id: `builtin:${role}` }); openWorkflows();
  };
}

// called by setLang() in i18n.js
function onLangChange() {
  refreshStatus(); refreshList().catch(() => {});
  lastPanelKey = ""; if (cur && data) refresh().catch(() => {});
  songKey = ""; route(); refreshSongs().catch(() => {});
  renderNewOpts();
  if (typeof loadGenres === "function") loadGenres().catch(() => {});   // category dropdown names + groups + hint
  if (modalKind === "shot") openShot(modalShot[0], modalShot[1], $("#mprompt")?.value);
  else if (modalKind === "workflows" && !$("#wfmap")?.innerHTML) openWorkflows().catch(() => {});
  // an open mapping form is left as is (re-rendering would drop the user's dropdown choices)
}

// ---------- new MV: creation options (video mode, style preset, aspect ratio, part of the song)
const VMODE_OPTS = [
  { id: "stage", name: "舞台表演", desc: "成员在一个舞台上演唱，靠灯光推进" },
  { id: "story", name: "故事", desc: "2–4 个场景，跟着歌曲讲一个简单的故事" },
  { id: "visualizer", name: "视觉化", desc: "没有人物，抽象画面跟随音乐" },
  { id: "lyric", name: "歌词视频", desc: "舞台画面 + 卡拉 OK 歌词字幕" },
  { id: "montage", name: "人物快剪", desc: "很多不同人物按节拍快切，斜切面板转场" },
];
const MONTAGE_COUNTS = [4, 6, 8, 10, 12];   // VJ (Blender) has its own maker page: #vj
const ASPECT_OPTS = [["16:9", "横屏 16:9"], ["9:16", "竖屏 9:16"], ["1:1", "方形 1:1"]];
const RANGE_OPTS = [["full", "整首歌"], ["chorus", "只做第一段副歌"], ["first45", "前 45 秒"]];
let newOpts = { vmode: "stage", style: null, aspect: "16:9" };
let mvStyles = [];

async function renderNewOpts() {
  if (!$("#nvmode")) return;
  if (!mvStyles.length) { try { mvStyles = await api("/api/mv_styles"); } catch (e) { mvStyles = []; } }
  $("#nvmode").innerHTML = VMODE_OPTS.map((v) => `<button class="optcard ${newOpts.vmode === v.id ? "on" : ""}" data-nv="${v.id}"><b>${t(v.name)}</b><span>${t(v.desc)}</span></button>`).join("");
  $("#nstyle").innerHTML = `<button class="optcard ${!newOpts.style ? "on" : ""}" data-ns=""><b>${t("自动")}</b><span>${t("按歌曲和想法")}</span></button>` +
    mvStyles.map((s) => `<button class="optcard ${newOpts.style === s.id ? "on" : ""}" data-ns="${esc(s.id)}"><i style="background:linear-gradient(135deg,${s.swatch[0]},${s.swatch[1]})"></i><b>${esc(LANG === "en" ? s.name_en : s.name)}</b></button>`).join("");
  $("#naspect").innerHTML = ASPECT_OPTS.map(([k, l]) => `<label class="row"><input type="radio" name="naspect" value="${k}" ${newOpts.aspect === k ? "checked" : ""}> ${t(l)}</label>`).join("");
  const rv = $("#nrange").value || "full";
  $("#nrange").innerHTML = RANGE_OPTS.map(([k, l]) => `<option value="${k}" ${k === rv ? "selected" : ""}>${t(l)}</option>`).join("");
  document.querySelectorAll("[data-nv]").forEach((b) => b.onclick = () => { newOpts.vmode = b.dataset.nv; renderNewOpts(); });
  document.querySelectorAll("[data-ns]").forEach((b) => b.onclick = () => { newOpts.style = b.dataset.ns || null; renderNewOpts(); });
  document.querySelectorAll("input[name=naspect]").forEach((r) => r.onchange = () => { newOpts.aspect = r.value; });
  $("#ncast").closest("div").parentElement.style.opacity = newOpts.vmode === "visualizer" ? ".4" : "";
  document.querySelectorAll(".nmontrow").forEach((x) => x.classList.toggle("hidden", newOpts.vmode !== "montage"));
  document.querySelectorAll(".npacerow").forEach((x) => x.classList.toggle("hidden", newOpts.vmode === "montage"));
  if (!$("#ni2v").options.length) {   // video model: the i2v workflows of the library (built-in default first)
    try {
      const lib = (await api("/api/workflows")).library.filter((e) => e.role === "i2v");
      $("#ni2v").innerHTML = lib.map((e) => `<option value="${esc(e.id)}">${esc(t(e.name))}${e.builtin ? " · " + esc(t("默认")) : ""}</option>`).join("");
    } catch (e) { $("#ni2v").innerHTML = `<option value="builtin:i2v">${esc(t("默认"))}</option>`; }
    const hint = () => { $("#ni2vhint").textContent = t(/wan/i.test($("#ni2v").value)
      ? "Wan2.2：运镜和方位更稳，但慢；人物镜头不喂伴奏、没有尾帧锚定。唱歌镜头仍用 LTX-2.3 对口型。"
      : "只影响不唱歌的镜头；唱歌镜头用 LTX-2.3 对口型。建好后也可在项目页「工作流」里改。"); };
    $("#ni2v").onchange = hint; hint();
  }
  const mn = $("#nmontn").value || "8";
  $("#nmontn").innerHTML = MONTAGE_COUNTS.map((k) => `<option value="${k}" ${String(k) === mn ? "selected" : ""}>${k}</option>`).join("");
  // the VJ maker: aspect + range only (Blender builds its own picture, no style preset, no members)
  $("#vaspect").innerHTML = ASPECT_OPTS.map(([k, l]) => `<label class="row"><input type="radio" name="vaspect" value="${k}" ${k === (document.querySelector("input[name=vaspect]:checked")?.value || "16:9") ? "checked" : ""}> ${t(l)}</label>`).join("");
  const vr = $("#vrange").value || "full";
  $("#vrange").innerHTML = RANGE_OPTS.map(([k, l]) => `<option value="${k}" ${k === vr ? "selected" : ""}>${t(l)}</option>`).join("");
}
renderNewOpts();

document.querySelectorAll("#langbar button").forEach((b) => b.onclick = () => setLang(b.dataset.lang));
$("#wfbtn").onclick = () => openWorkflows().catch((e) => alert(e.message));
$("#modal").onclick = (e) => { if (e.target.id === "modal") closeModal(); };
$("#create").onclick = async () => {
  const title = $("#ntitle").value.trim(), brief = $("#nbrief").value.trim(), song_id = $("#nsong").value;
  if (!title || (!brief && !song_id)) return alert(t(song_id ? "请填写名称" : "请填写名称和描述"));
  const mode = document.querySelector("input[name=nmode]:checked").value;
  const cast_ids = newOpts.vmode === "visualizer" ? [] : [...castPicked];
  const o = { vmode: newOpts.vmode, style: newOpts.style, aspect: newOpts.aspect, range: $("#nrange").value, i2v: $("#ni2v").value || null,
    ...(newOpts.vmode === "montage" ? { montage_n: +$("#nmontn").value } : { pacing: $("#npacing").value }) };
  let r;
  try { r = await api("/api/projects", song_id ? { title, brief, mode, song_id, cast_ids, ...o } : { title, brief, mode, music_source: "yue2", cast_ids, ...o }); }
  catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
  $("#ntitle").value = ""; $("#nbrief").value = ""; castPicked.clear(); renderCastPick();
  await refreshList(); select(r.id);
};
const vjKind = () => document.querySelector("input[name=vkind]:checked")?.value || "";
document.querySelectorAll("input[name=vkind]").forEach((el) => el.onchange = async () => {
  document.querySelectorAll(".vheroRow").forEach((x) => x.classList.toggle("hidden", !!vjKind()));
  document.querySelectorAll(".vportRow").forEach((x) => x.classList.toggle("hidden", vjKind() !== "portrait"));
  document.querySelectorAll(".vshowRow").forEach((x) => x.classList.toggle("hidden", vjKind() !== "lightshow"));
  if (vjKind() === "portrait") {   // the lead from the cast library (or none: from the visual idea)
    const box = $("#vportcast"), was = new Set([...box.querySelectorAll("input:checked")].map((x) => x.value));
    let list = [];
    try { list = await (await fetch("/api/cast")).json(); } catch (_) { /* offline */ }
    box.innerHTML = list.length ? list.map((c) => `<label class="row"><input type="checkbox" value="${esc(c.id)}" ${was.has(c.id) ? "checked" : ""}> ${esc(c.name)}</label>`).join("")
      : `<span class="muted small">${esc(t("角色库是空的：人物按画面想法生成。"))}</span>`;
    box.querySelectorAll("input").forEach((x) => x.onchange = () => {   // the lead count covers the picked members
      const k = box.querySelectorAll("input:checked").length;
      if (k > 4) { x.checked = false; return alert(t("最多 4 个人物")); }
      if (+$("#vportn").value < k) $("#vportn").value = String(k);
    });
  }
});
$("#vcreate").onclick = async () => {
  const title = $("#vtitle").value.trim(), brief = $("#vbrief").value.trim(), song_id = $("#vsong").value;
  if (!title || (!brief && !song_id)) return alert(t(song_id ? "请填写名称" : "请填写名称和描述"));
  const o = { title, brief, mode: document.querySelector("input[name=vmode]:checked").value, cast_ids: [], vmode: "vj", style: null,
    ...(vjKind() ? { vjkind: vjKind(), ...(vjKind() === "portrait" ? { vjcasts: [...$("#vportcast").querySelectorAll("input:checked")].map((x) => x.value), vjleads: +$("#vportn").value } : { vjscenes: +$("#vscenen").value }) }
      : { hero: vjHeroPick || null }),
    aspect: document.querySelector("input[name=vaspect]:checked")?.value || "16:9", range: $("#vrange").value };
  let r;
  try { r = await api("/api/projects", song_id ? { ...o, song_id } : { ...o, music_source: "yue2" }); }
  catch (e) { let m = e.message; try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return alert(m); }
  $("#vtitle").value = ""; $("#vbrief").value = "";
  await refreshList(); select(r.id);
};
$("#setkey").onclick = async () => { await api("/api/key", { key: $("#key").value }); $("#key").value = ""; refreshStatus(); };
$("#pmode").onchange = async () => { await api(`/api/projects/${cur}/mode`, { mode: $("#pmode").value }); refreshList(); };
$("#cancel").onclick = async () => { if (confirm(t("立即停止当前任务？正在生成的这个镜头会作废（想不浪费请用「本镜头完成后停止」）。"))) await api("/api/cancel", {}); };
$("#softstop").onclick = async () => {
  await api("/api/cancel", { soft: true });
  const b = $("#softstop"); b.textContent = t("将在本镜头完成后停止…"); setTimeout(() => { b.textContent = t("本镜头完成后停止"); }, 8000);
};

applyStatic();
refreshStatus(); refreshList();
setInterval(() => { refreshStatus(); refresh().catch(() => {}); }, 2500);
setInterval(refreshList, 8000);
$("#pdelete").onclick = () => cur && deleteItem("mv", cur, data?.state?.title);
