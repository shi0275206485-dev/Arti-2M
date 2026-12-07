// ---------- publishing: YouTube account (settings page) + "Publish" panel under the final cut
const pubErr = (e) => { let m = e.message || String(e); try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return m; };
let ytInfo = null;

async function loadYoutube() {
  const box = $("#ytbox");
  if (!box) return;
  try { ytInfo = await api("/api/youtube"); } catch (e) { box.textContent = pubErr(e); return; }
  const y = ytInfo;
  box.innerHTML = !y.client
    ? `<p class="muted">${t("第一步：在 Google Cloud Console 新建项目 → 启用 YouTube Data API v3 → OAuth 同意屏幕（外部，把自己加为测试用户）→ 凭据 → 创建 OAuth 客户端 ID（桌面应用）→ 下载 JSON，然后在这里选择该文件。")}</p>
       <input type="file" id="ytfile" accept=".json,application/json">`
    : y.signed_in
      ? `<p>${t("已登录频道：{0}", esc(y.channel?.title || "?"))}</p>${y.error ? `<p class="issues">${esc(y.error)}</p>` : ""}
         <div class="actions"><button id="ytout">${t("退出登录")}</button><button id="ytreclient">${t("更换 OAuth 客户端文件")}</button></div>`
      : `<p class="muted">${t("OAuth 客户端已添加。登录你的 YouTube 账号（授权页面上的点击由你自己完成）。")}</p>${y.error ? `<p class="issues">${esc(y.error)}</p>` : ""}
         <div class="actions"><button id="ytin" class="primary">${t("登录 YouTube")}</button><button id="ytreclient">${t("更换 OAuth 客户端文件")}</button></div>`;
  box.insertAdjacentHTML("beforeend", `<p class="muted small">${t("注意：未通过 YouTube API 审核的项目上传的视频会被锁定为「私享」，需要在 YouTube Studio 手动改为公开；同意屏幕处于「测试」状态时登录 7 天后失效。")}</p>`);
  const f = $("#ytfile");
  if (f) f.onchange = async () => {
    try { await api("/api/youtube/client", { client: JSON.parse(await f.files[0].text()) }); }
    catch (e) { return alert(pubErr(e)); }
    loadYoutube();
  };
  const rc = $("#ytreclient");
  if (rc) rc.onclick = () => { box.insertAdjacentHTML("beforeend", `<input type="file" id="ytfile2" accept=".json">`);
    $("#ytfile2").onchange = async (ev) => { try { await api("/api/youtube/client", { client: JSON.parse(await ev.target.files[0].text()) }); } catch (e) { return alert(pubErr(e)); } loadYoutube(); }; };
  const li = $("#ytin");
  if (li) li.onclick = async () => {
    try { const r = await api("/api/youtube/login"); window.open(r.url, "_blank"); } catch (e) { return alert(pubErr(e)); }
    const poll = setInterval(async () => { const s = await api("/api/youtube").catch(() => null); if (s?.signed_in) { clearInterval(poll); loadYoutube(); } }, 3000);
    setTimeout(() => clearInterval(poll), 300000);
  };
  const lo = $("#ytout");
  if (lo) lo.onclick = async () => { await api("/api/youtube/logout", {}); loadYoutube(); };
}

let pubMode = "api";
try { pubMode = localStorage.getItem("mv_pubmode") === "manual" ? "manual" : "api"; } catch (e) { /* storage blocked */ }
const PRIV = [["private", "私享"], ["unlisted", "不公开（有链接可看）"], ["public", "公开"]];
const JOB_LABEL = { prepare: "准备发布素材", upload_video: "上传完整 MV", upload_shorts: "上传 Shorts" };

const PF_ORDER = ["youtube", "wechat", "douyin", "bilibili", "xiaohongshu"];
let pubPf = "youtube", pubPfs = PF_ORDER.slice(), pubPfEdit = false;
try {
  pubPf = localStorage.getItem("mv_pubpf") || "youtube";
  const v = JSON.parse(localStorage.getItem("mv_pubpfs") || "null");
  if (Array.isArray(v) && v.length) pubPfs = PF_ORDER.filter((k) => v.includes(k));
} catch (e) { /* storage blocked */ }
if (!pubPfs.length) pubPfs = PF_ORDER.slice();
const pfName = (r, k) => k === "youtube" ? "YouTube" : t(r.platforms?.[k]?.name || k);

function publishPanel(st) {
  if (!st.final) return "";
  return `<div class="label">${t("发布")}</div><div id="pubtabs" class="srcbar pubtabs"></div><div id="pubbox" class="muted">${t("读取…")}</div>`;
}

async function initPublish() {
  const box = $("#pubbox");
  if (!box) return;
  let r;
  try { r = await api(`/api/projects/${cur}/publish`); } catch (e) { box.textContent = pubErr(e); return; }
  if (!pubPfs.includes(pubPf)) pubPf = pubPfs[0];
  const tabs = $("#pubtabs");
  tabs.innerHTML = pubPfs.map((k) => `<button data-pf="${k}" class="${k === pubPf ? "on" : ""}">${esc(pfName(r, k))}</button>`).join("")
    + `<button id="pubpfedit" title="${t("选择要显示的平台")}">⚙ ${t("平台")}</button>`
    + (pubPfEdit ? `<div class="pfpick">${PF_ORDER.map((k) => `<label class="chk"><input type="checkbox" data-pfon="${k}" ${pubPfs.includes(k) ? "checked" : ""}> ${esc(pfName(r, k))}</label>`).join("")}</div>` : "");
  tabs.querySelectorAll("[data-pf]").forEach((b) => b.onclick = () => {
    pubPf = b.dataset.pf;
    try { localStorage.setItem("mv_pubpf", pubPf); } catch (e) { /* storage blocked */ }
    initPublish();
  });
  $("#pubpfedit").onclick = () => { pubPfEdit = !pubPfEdit; initPublish(); };
  tabs.querySelectorAll("[data-pfon]").forEach((c) => c.onchange = () => {
    const on = [...tabs.querySelectorAll("[data-pfon]:checked")].map((x) => x.dataset.pfon);
    if (!on.length) { c.checked = true; return; }
    pubPfs = PF_ORDER.filter((k) => on.includes(k));
    try { localStorage.setItem("mv_pubpfs", JSON.stringify(pubPfs)); } catch (e) { /* storage blocked */ }
    initPublish();
  });
  if (pubPf === "youtube") return renderYoutube(box, r);
  renderPf(box, r, pubPf);
}

function jobLine(job, r) {
  if (!job) return "";
  const label = job.kind.startsWith("prepare_") ? t("准备{0}素材", pfName(r, job.kind.slice(8))) : t(JOB_LABEL[job.kind] || job.kind);
  return `<p class="${job.status === "error" ? "issues" : "muted"}">${esc(label)}: ${esc(t({ running: "进行中", done: "完成", error: "出错" }[job.status] || job.status))}${job.msg ? " · " + esc(job.msg) : ""}</p>`;
}

// ---------- WeChat Channels / Douyin / Bilibili / Xiaohongshu: platform-styled text + cover + vertical cut, posted by hand
function renderPf(box, r, k) {
  const spec = r.platforms[k], pub = r.publish || {}, mine = (pub.pf || {})[k] || {}, m = mine.meta, a = mine.assets || {};
  const running = r.busy, name = pfName(r, k);
  const F2 = (p) => `/files/${cur}/${p}?v=${Math.round((a.t || 0) % 100000)}`;
  let h = `<p class="${r.rights.level === "ok" ? "muted" : "issues"}">${t("歌曲版权：")}${esc(t(r.rights.note))}</p>` + jobLine(pub.job, r);
  if (!m) {
    h += `<p>${t("为{0}生成标题、描述、话题（按该平台的风格和字数限制）、{1}×{2} 封面和竖屏副歌片段，检查修改后自己去平台发布。", name, spec.cover[0], spec.cover[1])}</p>
      <div class="actions"><button id="pfprep" class="primary" ${running ? "disabled" : ""}>${t("准备{0}素材", name)}</button></div>`;
    box.className = ""; box.innerHTML = h; bindPf(r, k); return;
  }
  if (a.video && a.video !== r.final) h += `<p class="issues">${t("成片已更新：重新准备素材，让竖屏片段和封面用新版本。")}</p>`;
  const vids = { vertical: a.vertical, final: r.final };
  h += `<div class="pubgrid">
    ${a.cover ? `<figure><img src="${F2(a.cover)}" style="width:${spec.cover[0] > spec.cover[1] ? 320 : 220}px"><figcaption>${t("封面 {0}×{1}（取自 {2}）", spec.cover[0], spec.cover[1], esc((a.cover_src || "").split("/").pop()))}</figcaption></figure>` : ""}
    ${a.vertical ? `<figure><video src="${F2(a.vertical)}" controls preload="metadata" style="height:320px"></video><figcaption>${t("竖屏片段 {0}–{1}s", (a.window || [0, 0])[0].toFixed(1), (a.window || [0, 0])[1].toFixed(1))}</figcaption></figure>` : ""}
  </div>`;
  h += `<div class="kv postkv">
    <div>${t(spec.title[0])} <span class="muted small" data-cnt="pft" data-max="${spec.title[1]}">${[...m.title].length}/${spec.title[1]}</span></div><input id="pft" maxlength="${spec.title[1]}" value="${esc(m.title)}">
    <div>${t(spec.description[0])} <span class="muted small" data-cnt="pfd" data-max="${spec.description[1]}">${[...m.description].length}/${spec.description[1]}</span></div><textarea id="pfd" rows="8" maxlength="${spec.description[1]}">${esc(m.description)}</textarea>
    <div>${t(spec.tags[0])} <span class="muted small">≤${spec.tags[1]}</span></div><input id="pfg" value="${esc((m.tags || []).join(", "))}">
  </div>`;
  if (spec.tags[2] === "hash") h += `<p class="muted small">${t("话题已写在描述末尾；改话题时记得同步描述。")}</p>`;
  h += `<label class="chk"><input type="checkbox" id="pubrights"> ${t("我拥有这首歌和画面的发布权利；发布时会按平台要求声明「内容由 AI 生成」。")}</label>`;
  const dl = (p, label) => p ? `<a class="btn" href="/files/${cur}/${p}" download>${t(label)}</a>` : "";
  const vlabel = { vertical: "竖屏片段", final: "完整 MV" };
  h += `<div class="actions"><button id="pfsave">${t("保存文案")}</button><button id="pfprep" ${running ? "disabled" : ""}>${t("重新准备素材")}</button></div>
  <ol class="manual">
    <li>${t("下载文件：")} ${spec.videos.map((v) => dl(vids[v], vlabel[v])).join(" ")} ${dl(a.cover, "封面")}</li>
    <li>${t("打开发布页面：")} <a class="btn" href="${esc(spec.upload_url)}" target="_blank" rel="noopener">${esc(t(spec.upload_label))} ↗</a></li>
    <li>${t("复制文案粘贴进去：")}
      <div class="row"><button data-pfcopy="pft">${t(spec.title[0])}</button><button data-pfcopy="pfd">${t(spec.description[0])}</button><button data-pfcopy="pfg">${t(spec.tags[0])}</button></div></li>
    ${spec.steps.map((x) => `<li>${esc(t(x))}</li>`).join("")}
    <li>${t("发布后把链接贴在这里，记录到「已发布」：")}
      <div class="row"><select id="pfrec_kind"><option value="vertical">${t("竖屏片段")}</option><option value="video">${t("完整 MV")}</option></select>
      <input id="pfrec_url" placeholder="${esc(t(spec.record_hint))}" style="flex:1"><button id="pfrec">${t("记录")}</button></div></li>
  </ol>`;
  const ups = (pub.uploads || []).filter((u) => u.platform === k);
  if (ups.length) h += `<div class="label">${t("已发布")}</div>` + ups.slice().reverse().map((u) =>
    `<div class="muted">${new Date(u.t * 1000).toLocaleString()} · ${u.kind === "vertical" ? t("竖屏片段") : t("完整 MV")} · <a href="${esc(u.url)}" target="_blank" rel="noopener">${esc(u.url)}</a></div>`).join("");
  box.className = ""; box.innerHTML = h; bindPf(r, k);
}

function bindPf(r, k) {
  const spec = r.platforms[k], m = (((r.publish || {}).pf || {})[k] || {}).meta;
  const tags = () => $("#pfg").value.split(/[,，#\s]+/).map((x) => x.trim()).filter(Boolean);
  const read = () => ({ title: $("#pft").value, description: $("#pfd").value, tags: tags() });
  const save = () => api(`/api/projects/${cur}/publish/meta`, { platform: k, meta: read() });
  document.querySelectorAll("[data-cnt]").forEach((c) => {
    const el = $("#" + c.dataset.cnt);
    el.oninput = () => { c.textContent = `${[...el.value].length}/${c.dataset.max}`; };
  });
  const prep = $("#pfprep");
  if (prep) prep.onclick = async () => {
    const regen = !m || await ask(t("重新生成文案吗？（取消 = 保留现有文案，只重做封面和竖屏片段）"));
    try { await api(`/api/projects/${cur}/publish/prepare`, { platform: k, regen_text: regen }); } catch (e) { return alert(pubErr(e)); }
    lastPanelKey = ""; refresh();
  };
  const sv = $("#pfsave");
  if (sv) sv.onclick = async () => { try { await save(); sv.textContent = t("已保存"); } catch (e) { alert(pubErr(e)); } };
  document.querySelectorAll("[data-pfcopy]").forEach((b) => b.onclick = async () => {
    if (!$("#pubrights").checked) return alert(t("请先勾选权利确认。"));
    const id = b.dataset.pfcopy, el = $("#" + id);
    const text = id === "pfg" ? (spec.tags[2] === "hash" ? tags().map((x) => "#" + x).join(" ") : tags().join(",")) : el.value;
    try { await navigator.clipboard.writeText(text); } catch (e) { el.select(); document.execCommand("copy"); }
    save().catch(() => {});
    const old = b.textContent; b.textContent = t("已复制"); setTimeout(() => { b.textContent = old; }, 1200);
  });
  const rec = $("#pfrec");
  if (rec) rec.onclick = async () => {
    try { await api(`/api/projects/${cur}/publish/record`, { platform: k, kind: $("#pfrec_kind").value, url: $("#pfrec_url").value.trim() }); }
    catch (e) { return alert(pubErr(e)); }
    lastPanelKey = ""; refresh();
  };
}

function metaForm(kind, m) {
  if (!m) return "";
  const k = kind;
  return `<div class="kv postkv">
    <div>${t("标题")}</div><input id="pt_${k}" maxlength="100" value="${esc(m.title)}">
    <div>${t("简介")}</div><textarea id="pd_${k}" rows="8">${esc(m.description)}</textarea>
    <div>${t("标签")}</div><input id="pg_${k}" value="${esc((m.tags || []).join(", "))}">
    <div>${t("可见性")}</div><select id="pp_${k}">${PRIV.map(([v, l]) => `<option value="${v}" ${v === m.privacy ? "selected" : ""}>${t(l)}</option>`).join("")}</select>
  </div>`;
}

async function renderYoutube(box, r) {
  let y;
  try { y = await api("/api/youtube"); } catch (e) { box.textContent = pubErr(e); return; }
  const pub = r.publish || {}, a = pub.assets || {}, job = pub.job, running = r.busy;
  const F2 = (p) => `/files/${cur}/${p}?v=${Math.round((a.t || 0) % 100000)}`;
  let h = "";
  h += `<p class="${r.rights.level === "ok" ? "muted" : "issues"}">${t("歌曲版权：")}${esc(t(r.rights.note))}</p>`;
  h += `<div class="srcbar"><span class="muted">${t("发布方式")}</span>
    <button data-pubmode="api" class="${pubMode === "api" ? "on" : ""}">${t("API 自动上传")}</button>
    <button data-pubmode="manual" class="${pubMode === "manual" ? "on" : ""}">${t("手动上传")}</button></div>`;
  if (pubMode === "api" && !y.signed_in) h += `<p class="issues">${t("还没登录 YouTube：去「设置」添加 OAuth 客户端并登录，或改用「手动上传」。")} <a href="#settings">${t("设置")}</a></p>`;
  h += jobLine(job, r);
  if (!pub.meta) {
    h += `<p>${t("先生成标题、简介、标签、缩略图和竖屏 Shorts 片段（副歌，≤59 秒），检查修改后再上传。")}</p>
      <div class="actions"><button id="pubprep" class="primary" ${running ? "disabled" : ""}>${t("准备发布素材")}</button></div>`;
    box.className = ""; box.innerHTML = h; bindPublish(r); return;
  }
  const stale = a.video && a.video !== r.final;
  if (stale) h += `<p class="issues">${t("成片已更新：重新准备素材，让 Shorts 和缩略图用新版本。")}</p>`;
  h += `<div class="pubgrid">
    ${a.thumb ? `<figure><img src="${F2(a.thumb)}"><figcaption>${t("缩略图（取自 {0}）", esc((a.thumb_src || "").split("/").pop()))}</figcaption></figure>` : ""}
    ${a.shorts ? `<figure><video src="${F2(a.shorts)}" controls preload="metadata" style="height:320px"></video><figcaption>${t("Shorts {0}–{1}s", (a.shorts_window || [0, 0])[0].toFixed(1), (a.shorts_window || [0, 0])[1].toFixed(1))}</figcaption></figure>` : ""}
  </div>`;
  h += `<details open><summary>${t("完整 MV")}</summary>${metaForm("video", pub.meta)}</details>`;
  h += `<details><summary>Shorts</summary>${metaForm("shorts", pub.shorts_meta)}</details>`;
  h += `<label class="chk"><input type="checkbox" id="pubrights"> ${t("我拥有这首歌和画面的发布与商用权利；视频会被标注为 AI 生成内容（YouTube 要求）。")}</label>`;
  if (pubMode === "api") {
    h += `<div class="actions">
    <button id="pubsave">${t("保存文案")}</button>
    <button id="pubup_video" class="primary" ${running || !y.signed_in ? "disabled" : ""}>${t("上传完整 MV")}</button>
    <button id="pubup_shorts" ${running || !y.signed_in || !a.shorts ? "disabled" : ""}>${t("上传 Shorts")}</button>
    <button id="pubprep" ${running ? "disabled" : ""}>${t("重新准备素材")}</button></div>`;
  } else {
    const dl = (p, label) => p ? `<a class="btn" href="/files/${cur}/${p}" download>${t(label)}</a>` : "";
    h += `<div class="actions"><button id="pubsave">${t("保存文案")}</button><button id="pubprep" ${running ? "disabled" : ""}>${t("重新准备素材")}</button></div>
    <ol class="manual">
      <li>${t("下载文件：")} ${dl(r.final, "完整 MV")} ${dl(a.thumb, "缩略图")} ${dl(a.shorts, "Shorts 竖屏")}</li>
      <li>${t("打开 YouTube Studio 上传页面：")} <a class="btn" href="https://studio.youtube.com/" target="_blank" rel="noopener">YouTube Studio ↗</a> ${t("（右上角「创建」→「上传视频」）")}</li>
      <li>${t("复制文案粘贴进去（复制的是上面框里的当前内容）：")}
        <div class="row">${["video", "shorts"].map((k) => `<span class="muted">${k === "video" ? t("完整 MV") : "Shorts"}:</span>
          <button data-copy="pt_${k}">${t("标题")}</button><button data-copy="pd_${k}">${t("简介")}</button><button data-copy="pg_${k}">${t("标签")}</button>`).join(" ")}</div></li>
      <li>${t("在 Studio 里设置：上传缩略图（Shorts 不用）；「是否为儿童打造」选否；「更多选项」→「经过修改或合成的内容」选是（AI 生成内容必须声明）；可见性按需要选择。")}</li>
      <li>${t("发布后把视频链接贴在这里，记录到「已上传」：")}
        <div class="row"><select id="pubrec_kind"><option value="video">${t("完整 MV")}</option><option value="shorts">Shorts</option></select>
        <input id="pubrec_url" placeholder="https://youtu.be/..." style="flex:1"><button id="pubrec">${t("记录")}</button></div></li>
    </ol>`;
  }
  const ups = (pub.uploads || []).filter((u) => !u.platform || u.platform === "youtube");
  if (ups.length) h += `<div class="label">${t("已上传")}</div>` + ups.slice().reverse().map((u) =>
    `<div class="muted">${new Date(u.t * 1000).toLocaleString()} · ${u.kind === "shorts" ? "Shorts" : "MV"} · <a href="${esc(u.url)}" target="_blank" rel="noopener">${esc(u.url)}</a> · ${esc(u.manual ? t("手动") : (u.privacy || ""))}${u.privacy === "private" && u.requested !== "private" ? " · " + t("被锁定为私享：在 YouTube Studio 改为公开") : ""}</div>`).join("");
  h += `<p class="muted small">${t("提示：YouTube 合作伙伴计划（获得广告收益）需要 1000 订阅 + 4000 小时观看或 1000 万次 Shorts 观看；大量相似的模板化 AI 视频不能获利。每支 MV 写不同的创意和文案。")}</p>`;
  box.className = ""; box.innerHTML = h; bindPublish(r);
}

function readMeta(kind, old) {
  if (!$(`#pt_${kind}`)) return null;
  return { ...old, title: $(`#pt_${kind}`).value, description: $(`#pd_${kind}`).value,
    tags: $(`#pg_${kind}`).value.split(",").map((x) => x.trim()).filter(Boolean), privacy: $(`#pp_${kind}`).value };
}

function bindPublish(r) {
  const pub = r.publish || {};
  const saveAll = async () => {
    for (const [kind, key] of [["video", "meta"], ["shorts", "shorts_meta"]]) {
      const m = readMeta(kind, pub[key]);
      if (m) await api(`/api/projects/${cur}/publish/meta`, { kind, meta: m });
    }
  };
  const prep = $("#pubprep");
  if (prep) prep.onclick = async () => {
    const regen = !pub.meta || await ask(t("重新生成标题和简介吗？（取消 = 保留现有文案，只重做缩略图和 Shorts）"));
    try { await api(`/api/projects/${cur}/publish/prepare`, { regen_text: regen }); } catch (e) { return alert(pubErr(e)); }
    lastPanelKey = ""; refresh();
  };
  document.querySelectorAll("[data-pubmode]").forEach((b) => b.onclick = () => {
    pubMode = b.dataset.pubmode;
    try { localStorage.setItem("mv_pubmode", pubMode); } catch (e) { /* storage blocked */ }
    initPublish();
  });
  document.querySelectorAll("[data-copy]").forEach((b) => b.onclick = async () => {
    const el = $("#" + b.dataset.copy);
    if (!el) return;
    if (!$("#pubrights").checked) return alert(t("请先勾选权利确认。"));
    try { await navigator.clipboard.writeText(el.value); } catch (e) { el.select(); document.execCommand("copy"); }
    const old = b.textContent; b.textContent = t("已复制"); setTimeout(() => { b.textContent = old; }, 1200);
  });
  const rec = $("#pubrec");
  if (rec) rec.onclick = async () => {
    try { await api(`/api/projects/${cur}/publish/record`, { kind: $("#pubrec_kind").value, url: $("#pubrec_url").value.trim() }); }
    catch (e) { return alert(pubErr(e)); }
    lastPanelKey = ""; refresh();
  };
  const sv = $("#pubsave");
  if (sv) sv.onclick = async () => { try { await saveAll(); sv.textContent = t("已保存"); } catch (e) { alert(pubErr(e)); } };
  ["video", "shorts"].forEach((kind) => {
    const b = $(`#pubup_${kind}`);
    if (!b) return;
    b.onclick = async () => {
      if (!$("#pubrights").checked) return alert(t("请先勾选权利确认。"));
      const m = readMeta(kind, pub[kind === "shorts" ? "shorts_meta" : "meta"]);
      if (!await ask(t("上传到 YouTube：「{0}」，可见性 {1}。确定吗？", m.title, t((PRIV.find((x) => x[0] === m.privacy) || [, m.privacy])[1])))) return;
      try { await saveAll(); await api(`/api/projects/${cur}/publish/upload`, { kind, confirm_rights: true }); }
      catch (e) { return alert(pubErr(e)); }
      lastPanelKey = ""; refresh();
    };
  });
}
