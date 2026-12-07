// In-page replacements for window.confirm / window.alert. Embedded browsers (e.g. the browser pane of the
// Claude desktop app) block native dialogs: confirm() returns false at once and alert() shows nothing, so
// buttons guarded by a confirm silently did nothing. ask() resolves true/false; alert() shows a notice.
(function () {
  let open = Promise.resolve();   // one dialog at a time, in call order
  function show(msg, buttons) {
    const run = () => new Promise((resolve) => {
      const back = document.createElement("div");
      back.className = "dlg-back";
      const box = document.createElement("div");
      box.className = "dlg";
      box.setAttribute("role", "dialog");
      const p = document.createElement("div");
      p.className = "dlg-msg";
      p.textContent = String(msg ?? "");
      const row = document.createElement("div");
      row.className = "dlg-row";
      const done = (v) => { document.removeEventListener("keydown", key, true); back.remove(); resolve(v); };
      const key = (e) => {
        if (e.key === "Escape") { e.preventDefault(); done(buttons.length > 1 ? false : true); }
        else if (e.key === "Enter") { e.preventDefault(); done(true); }
      };
      buttons.forEach(([label, value, cls]) => {
        const b = document.createElement("button");
        b.textContent = label;
        if (cls) b.className = cls;
        b.onclick = () => done(value);
        row.appendChild(b);
      });
      box.append(p, row);
      back.appendChild(box);
      document.body.appendChild(back);
      document.addEventListener("keydown", key, true);
      row.lastChild.focus();
    });
    const r = open.then(run);
    open = r.catch(() => {});
    return r;
  }
  const tr = (s) => (typeof t === "function" ? t(s) : s);
  window.ask = (msg) => show(msg, [[tr("取消"), false], [tr("确定"), true, "primary"]]);
  window.alert = (msg) => { show(msg, [[tr("确定"), true, "primary"]]); };
})();
