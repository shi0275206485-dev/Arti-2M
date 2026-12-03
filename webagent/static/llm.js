// Settings: local LLM (Unsloth Studio on Windows / Ollama on macOS) instead of Claude, chosen per task. Server: /api/llm* (webagent/llm_local.py).
const LLM_TASKS = { song: "写歌", cover: "封面提示词", concept: "MV 概念", design: "分镜设计", pick: "挑参考图（看图）", qc: "质检（看图）", publish: "发布文案" };
const errText = (e) => { let m = e.message || String(e); try { m = JSON.parse(m).detail || m; } catch (_) { /* text */ } return m; };

async function loadLlm() {
  const r = await api("/api/llm");
  const c = r.config, st = r.status, n = c.name;
  $("#llm_backend").innerHTML = Object.entries(c.backends).map(([k, v]) => `<option value="${k}" ${k === c.backend ? "selected" : ""}>${esc(v)}</option>`).join("");
  llmBackendUi(c.backend);
  $("#llm_url").value = c.base_url; $("#llm_model").value = c.model; $("#llm_variant").value = c.gguf_variant;
  $("#llm_key").value = ""; $("#llm_key").placeholder = c.has_key ? t("已保存（留空不修改）") : t("在 Unsloth Studio 的 Settings → API 里创建");
  $("#llm_think").checked = c.thinking; $("#llm_unload").checked = c.unload_for_gpu;
  $("#llm_tasks").innerHTML = r.tasks.map((k) => `<div>${esc(t(LLM_TASKS[k] || k))}</div>
    <select data-task="${k}"><option value="claude">Claude</option><option value="local" ${c.tasks[k] === "local" ? "selected" : ""}>${t("本地模型")}</option></select>`).join("");
  $("#llmstat").textContent = !st.reachable ? t("{0} 没有运行（{1}）", n, c.base_url)
    : st.needs_key && !st.has_key ? t("{0} 已运行，还没有填 API Key", n)
    : st.ok === false ? (st.error || "")
    : st.loaded ? t("{0} 已运行 · {1} 已加载", n, c.model) : t("{0} 已运行 · 当前加载：{1}", n, st.active || t("无"));
}

// Ollama has no API key and no separate quant field (the quant is part of the model tag)
function llmBackendUi(b) {
  document.querySelectorAll("#llmpanel .llm_studio").forEach((e) => e.style.display = b === "ollama" ? "none" : "");
  $("#llm_model").placeholder = t(b === "ollama" ? "例如 qwen2.5vl:7b（先 ollama pull）" : "例如 unsloth/Qwen3-VL-8B-Instruct-GGUF");
}
$("#llm_backend").onchange = () => { llmBackendUi($("#llm_backend").value); $("#llm_url").value = ""; };

function llmForm() {
  const tasks = {};
  document.querySelectorAll("#llm_tasks [data-task]").forEach((s) => tasks[s.dataset.task] = s.value);
  return { backend: $("#llm_backend").value, base_url: $("#llm_url").value, api_key: $("#llm_key").value, model: $("#llm_model").value,
           gguf_variant: $("#llm_variant").value, thinking: $("#llm_think").checked, unload_for_gpu: $("#llm_unload").checked, tasks };
}

async function llmDo(btn, fn) {
  const msg = $("#llm_msg"); btn.disabled = true; msg.textContent = t("处理中…");
  try { msg.textContent = await fn(); } catch (e) { msg.textContent = t("失败：{0}", errText(e)); }
  btn.disabled = false; loadLlm().catch(() => {}); refreshStatus();
}

$("#llm_save").onclick = () => llmDo($("#llm_save"), async () => { await api("/api/llm", { config: llmForm() }); return t("已保存"); });
$("#llm_list").onclick = () => llmDo($("#llm_list"), async () => {
  await api("/api/llm", { config: llmForm() });
  const ms = await api("/api/llm/models");
  $("#llm_models").innerHTML = ms.map((m) => `<option value="${esc(m.id)}">${m.loaded ? "● " : ""}${esc(m.id)}</option>`).join("");
  return t("找到 {0} 个模型（点模型输入框选择）", ms.length);
});
$("#llm_test").onclick = () => llmDo($("#llm_test"), async () => {
  await api("/api/llm", { config: llmForm() });
  const r = await api("/api/llm/test", {});
  return t("测试通过（{0} 秒，含加载）：{1}", r.seconds, JSON.stringify(r.answer));
});
$("#llm_unload_now").onclick = () => llmDo($("#llm_unload_now"), async () => { await api("/api/llm/unload", {}); return t("已卸载"); });
