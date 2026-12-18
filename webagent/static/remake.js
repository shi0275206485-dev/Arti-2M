// Video remake page (#remake, #remake/<id>): upload a video, redraw it in another style or with a cast member.
// Server: /api/remakes*, files under /remakefiles/<id>/... (webagent/remake.py, scripts/v2v.py).
let rmStyles = [], rmMax = 60, rmList = [], rmCur = null, rmData = null, rmTimer = null, rmKey = "";

const RM_ST = { queued: "排队中（等显卡）…", running: "处理中…", pick: "选一张关键帧", ready: "可以开始生成",
  done: "完成", error: "出错了" };
const RM_STAGE = { prep: "整理视频", keys: "画关键帧", render: "生成视频" };
const rmFile = (id, p, t) => `/remakefiles/${encodeURIComponent(id)}/${p}?t=${t || 0}`;
const rmBusy = (r) => r && (r.status === "queued" || r.status === "running");
const rmErr = (e) => { let m = e.message || String(e); try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return m; };

function rmOptsHtml(o, pre) {
  const styles = [`<option value="">${t(o.mode === "replace" ? "不换画风" : "— 用下面自己写的")}</option>`]
    .concat(rmStyles.map((s) => `<option value="${s.id}" ${o.style === s.id ? "selected" : ""}>${esc(t(s.name))}</option>`));
  const people = castList.map((c) => `<option value="${esc(c.id)}" ${o.cast_id === c.id ? "selected" : ""}>${esc(c.name)}</option>`);
  return `<div class="kv">
    <div>${t("要做什么")}</div><select id="${pre}mode"><option value="style" ${o.mode !== "replace" ? "selected" : ""}>${t("换画风")}</option>
      <option value="replace" ${o.mode === "replace" ? "selected" : ""}>${t("换人物")}</option></select>
    <div class="rm-rep">${t("换成")}</div><div class="rm-rep">${castList.length ? `<select id="${pre}cast">${people.join("")}</select>`
      : `<span class="muted small">${t("角色库是空的：先去")} <a href="#cast">${t("角色库")}</a> ${t("新建一个角色")}</span>`}</div>
    <div class="rm-rep">${t("替换谁")}</div><input class="rm-rep" id="${pre}target" maxlength="120" value="${esc(o.target || "")}" placeholder="${esc(t("英文描述，例如：the woman in the white jacket（留空 = 画面里的人）"))}">
    <div class="rm-rep">${t("方式")}</div><select class="rm-rep" id="${pre}engine">
      <option value="scail" ${o.engine !== "ltx" ? "selected" : ""}>${t("只换人，其余保持原视频（SCAIL-2）")}</option>
      <option value="ltx" ${o.engine === "ltx" ? "selected" : ""}>${t("整个画面重画，可同时换画风（LTX）")}</option></select>
    <div class="rm-sty">${t("画风")}</div><select class="rm-sty" id="${pre}style">${styles.join("")}</select>
    <div class="rm-sty">${t("自己写画风")}</div><input class="rm-sty" id="${pre}styletext" maxlength="400" value="${esc(o.style_text || "")}" placeholder="${esc(t("可选，英文更好，例如：a Studio Ghibli style hand-painted animation（写了就不用上面的预设）"))}">
    <div>${t("用哪一段")}</div><div class="row"><input id="${pre}start" type="number" min="0" step="0.1" value="${o.start || 0}" style="width:6em"> –
      <input id="${pre}end" type="number" min="0" step="0.1" value="${o.end && o.end - (o.start || 0) < rmMax ? o.end : ""}" placeholder="${esc(t("到结尾"))}" style="width:6em"> ${t("秒")}
      <span class="muted small">${t("最长 {0} 秒", rmMax)}</span></div>
  </div>`;
}

function rmBindOpts(pre) {
  const sync = () => {
    const rep = $(`#${pre}mode`).value === "replace", ltx = !rep || $(`#${pre}engine`)?.value === "ltx";
    const scope = $(`#${pre}mode`).closest(".kv");
    scope.querySelectorAll(".rm-rep").forEach((el) => el.classList.toggle("hidden", !rep));
    scope.querySelectorAll(".rm-sty").forEach((el) => el.classList.toggle("hidden", !ltx));
  };
  $(`#${pre}mode`).onchange = sync;
  if ($(`#${pre}engine`)) $(`#${pre}engine`).onchange = sync;
  sync();
}

function rmReadOpts(pre) {
  const v = (s) => $(`#${pre}${s}`)?.value ?? "";
  return { mode: v("mode"), cast_id: v("cast"), target: v("target").trim(), engine: v("mode") === "replace" ? v("engine") : "ltx",
    style: v("style"), style_text: v("styletext").trim(), start: +v("start") || 0, end: +v("end") || 0 };
}

async function refreshRemakes() {
  if (!castList.length) await refreshCast().catch(() => {});
  const r = await api("/api/remakes");
  rmStyles = r.styles; rmMax = r.max_seconds; rmList = r.remakes;
  if (!$("#rmnew").dataset.ready) {
    $("#rmnew").innerHTML = rmOptsHtml({ mode: "style", style: "anime" }, "rn");
    $("#rmnew").dataset.ready = "1";
    rmBindOpts("rn");
  }
  $("#rmlist").innerHTML = rmList.map((x) => `<a class="ccard rmcard ${x.id === rmCur ? "on" : ""}" href="#remake/${encodeURIComponent(x.id)}">
      <div class="cover" style="background-image:url('${x.meta ? rmFile(x.id, x.key != null ? `keys/key${x.key}.png` : "prep/first.png", x.t) : ""}')"></div>
      <div class="st">${esc(x.title)}</div>
      <div class="sub muted small">${esc(t(x.mode === "replace" ? "换人物" : "换画风"))} · ${esc(t(RM_ST[x.status] || x.status))}${x.outputs?.length ? " · " + t("{0} 个成片", x.outputs.length) : ""}</div></a>`).join("")
    || `<p class="muted">${t("还没有改编过的视频。")}</p>`;
  if (rmCur) await refreshRemake();
  else $("#rmdetail").innerHTML = "";
}

async function refreshRemake() {
  clearTimeout(rmTimer);
  let r;
  try { r = await api(`/api/remakes/${encodeURIComponent(rmCur)}`); }
  catch (e) { $("#rmdetail").innerHTML = `<div class="issues">${esc(rmErr(e))}</div>`; return; }
  rmData = r;
  if (rmBusy(r) || r.busy) rmTimer = setTimeout(() => { if (page === "remake" && rmCur === r.id) refreshRemake().catch(() => {}); }, 3000);
  $("#rmlog").textContent = r.log || "";
  const key = JSON.stringify([r.id, r.status, r.stage, r.msg, r.keys, r.key, r.prompt, r.outputs, r.meta, r.busy,
    r.mode, r.style, r.style_text, r.cast_id, r.target, r.engine, r.start, r.end, LANG]);
  if (key === rmKey) return;
  rmKey = key;
  renderRemake(r);
}

function rmEstimate(r) {
  const m = r.meta; if (!m) return "";
  const n = r.engine === "scail" ? Math.max(1, Math.ceil((m.frames - 5) / 76)) : Math.max(1, Math.ceil((m.frames - 1) / 120));
  const per = r.engine === "scail" ? 4.5 : 4.5;   // minutes per chunk on this laptop (measured: SCAIL 81 frames 255-300 s, LTX 121 frames ~270 s)
  return t("{0} 秒视频，分 {1} 段生成，约 {2} 分钟", m.seconds, n, Math.round(n * per + 2));
}

function renderRemake(r) {
  const id = r.id, busy = rmBusy(r) || r.busy;
  const status = `${t(RM_ST[r.status] || r.status)}${busy && r.stage ? " · " + t(RM_STAGE[r.stage] || r.stage) : ""}`;
  const keys = r.engine === "ltx" && r.keys.length ? `<h3>${t("关键帧（第一帧重画后的样子，视频从它开始）")}</h3>
    <div class="rmkeys"><figure><img src="${rmFile(id, "prep/first.png", r.t)}" class="dim" alt=""><figcaption class="muted small">${t("原视频第一帧")}</figcaption></figure>
    ${r.keys.map((k) => `<figure><img src="${rmFile(id, `keys/key${k}.png`, r.t + k)}" data-rmk="${k}" class="${r.key === k ? "on" : ""} ${busy ? "dim" : ""}" alt=""></figure>`).join("")}</div>
    <div class="actions"><button data-rmkeys="more" ${busy ? "disabled" : ""}>${t("再出 3 张")}</button>
      <button data-rmkeys="new" ${busy ? "disabled" : ""}>${t("全部重画")}</button></div>` : "";
  const ref = r.mode === "replace" && r.engine === "scail" && r.meta ? `<div class="row rmref">
      <figure><img src="${rmFile(id, "prep/first.png", r.t)}" alt=""><figcaption class="muted small">${t("原视频第一帧")}</figcaption></figure>
      <figure><img src="/castfiles/${encodeURIComponent(r.cast_id)}/ref.png" alt=""><figcaption class="muted small">${t("换成这个角色")}</figcaption></figure></div>` : "";
  const canRender = r.meta && !busy && (r.engine === "scail" || r.key != null);
  $("#rmdetail").innerHTML = `<div class="panel">
    <div class="row chhead"><h2>${esc(r.title)}</h2><span class="muted small">${esc(status)}</span><span class="grow"></span>
      <button class="small danger" data-rmdel ${busy ? "disabled" : ""}>${t("删除")}</button></div>
    ${r.status === "error" ? `<div class="issues">${esc(r.msg === "cancelled" ? t("已停止。") : r.msg)}</div>` : ""}
    ${r.meta ? `<div class="muted small">${t("原视频 {0}×{1} → 生成 {2}×{3}，{4} 秒", r.meta.src_w, r.meta.src_h, r.meta.w, r.meta.h, r.meta.seconds)}</div>` : ""}
    <details ${r.meta ? "" : "open"}><summary>${t("设置")}</summary>${rmOptsHtml(r, "re")}
      <div class="actions"><button data-rmsave ${busy ? "disabled" : ""}>${t("保存设置")}</button>
      <span class="muted small">${t("改了用哪一段会重新整理视频；改了画风或角色会重新画关键帧")}</span></div></details>
    ${keys}${ref}
    ${r.meta && (r.engine === "scail" || r.key != null) ? `<h3>${t("提示词")}</h3>
      <textarea id="rmprompt" rows="3" placeholder="${esc(t("留空：生成时由模型看视频写（画风 + 画面里发生的事）"))}">${esc(r.prompt || "")}</textarea>
      <div class="actions"><button class="primary" data-rmgo ${canRender ? "" : "disabled"}>${t(r.outputs.length ? "再生成一版" : "开始生成")}</button>
      <span class="muted small">${esc(rmEstimate(r))}</span></div>` : ""}
    ${r.outputs.length ? `<h3>${t("成片")}</h3>${[...r.outputs].reverse().map((o) => `<div class="rmout">
      <video src="${rmFile(id, o.file, o.t)}" controls preload="metadata"></video>
      <div class="muted small">${esc(new Date(o.t * 1000).toLocaleString())} · ${esc(o.engine === "scail" ? "SCAIL-2" : "LTX")}${o.secs ? " · " + t("用时 {0} 分钟", Math.round(o.secs / 60)) : ""}
        · <a href="${rmFile(id, o.file, o.t)}" download>${t("下载")}</a></div></div>`).join("")}` : ""}
    ${r.meta ? `<details><summary>${t("原视频（整理后）")}</summary><video src="${rmFile(id, "prep/src.mp4", r.t)}" controls muted preload="metadata" class="rmsrc"></video></details>` : ""}
  </div>`;
  rmBindOpts("re");
  const box = $("#rmdetail");
  box.querySelectorAll("[data-rmk]").forEach((img) => img.onclick = async () => {
    if (busy) return;
    try { await api(`/api/remakes/${encodeURIComponent(id)}/pick`, { k: +img.dataset.rmk }); } catch (e) { alert(rmErr(e)); }
    rmKey = ""; refreshRemake();
  });
  box.querySelectorAll("[data-rmkeys]").forEach((b) => b.onclick = async () => {
    try { await api(`/api/remakes/${encodeURIComponent(id)}/keys`, { more: b.dataset.rmkeys === "more" }); } catch (e) { alert(rmErr(e)); }
    rmKey = ""; refreshRemake();
  });
  box.querySelector("[data-rmsave]")?.addEventListener("click", async () => {
    try { await api(`/api/remakes/${encodeURIComponent(id)}/edit`, { opts: rmReadOpts("re") }); } catch (e) { alert(rmErr(e)); }
    rmKey = ""; refreshRemakes();
  });
  box.querySelector("[data-rmgo]")?.addEventListener("click", async () => {
    const prompt = $("#rmprompt").value.trim();
    try {
      if (prompt !== (r.prompt || "")) await api(`/api/remakes/${encodeURIComponent(id)}/edit`, { opts: { ...rmReadOpts("re"), ...pickOpts(r), prompt } });
      await api(`/api/remakes/${encodeURIComponent(id)}/render`, {});
    } catch (e) { alert(rmErr(e)); }
    rmKey = ""; refreshRemake();
  });
  box.querySelector("[data-rmdel]")?.addEventListener("click", async () => {
    if (!confirm(t("删除这个改编视频？文件夹会移到 trash/remakes/。"))) return;
    try { await api(`/api/remakes/${encodeURIComponent(id)}/delete`, {}); } catch (e) { return alert(rmErr(e)); }
    location.hash = "#remake";
  });
}

// the saved settings (so saving only the prompt never re-preps or redraws the keyframes)
const pickOpts = (r) => ({ mode: r.mode, cast_id: r.cast_id, target: r.target, engine: r.engine, style: r.style,
  style_text: r.style_text, start: r.start, end: r.end });

$("#rmgo").onclick = async () => {
  const f = $("#rmfile").files[0];
  if (!f) return alert(t("先选一个视频文件"));
  const o = rmReadOpts("rn");
  if (o.mode === "replace" && !o.cast_id) return alert(t("先在角色库里建一个角色"));
  const go = $("#rmgo"); go.disabled = true; go.textContent = t("上传中…");
  try {
    const q = new URLSearchParams({ name: f.name, title: $("#rmtitle").value.trim(), ...Object.fromEntries(Object.entries(o).map(([k, v]) => [k, String(v)])) });
    const r = await fetch(`/api/remakes/new?${q}`, { method: "POST", body: f, headers: { "Content-Type": f.type || "application/octet-stream" } });
    if (!r.ok) throw new Error(await r.text());
    const x = await r.json();
    $("#rmfile").value = ""; $("#rmtitle").value = "";
    location.hash = "#remake/" + encodeURIComponent(x.id);
  } catch (e) { alert(rmErr(e)); }
  go.disabled = false; go.textContent = t("上传并开始");
};

function routeRemake(id) {
  if (rmCur !== id) { rmCur = id; rmKey = ""; }
  refreshRemakes().catch(() => {});
}
