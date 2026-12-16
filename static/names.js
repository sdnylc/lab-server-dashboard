function createNameTable({ $, escapeHtml, fetchJson, onChange }) {

  const english = new Map();
  let chinese = new Map();
  const seen = new Set();
  const reminded = new Set();
  const dialog = $("namesDialog");
  let namesReady = false;
  let syncing = false;
  let warning = "";

  function isAccount(id) {
    return typeof id === "string" && !!id.trim() && !/^\d+$/.test(id.trim()) && !["unknown", "--", "N/A"].includes(id.trim());
  }

  function observeUsers(records) {
    for (const {user, display_user} of records) {
      if (!isAccount(user)) continue;
      if (display_user && display_user !== user) english.set(user, display_user);
      seen.add(user);
    }
    remindUsers();
  }

  function remindUsers() {
    if (!namesReady || syncing || dialog.open || document.hidden) return;
    const missing = [...seen].filter(id => isAccount(id) && !chinese.has(id) && !reminded.has(id)
      && /[a-z]/i.test(english.get(id) || id) && !/[\u3400-\u9fff]/.test(english.get(id) || id));
    if (missing.length) openNames(missing);
  }

  function openNames(ids) {
    const rows = $("namesRows");
    $("namesTitle").textContent = ids ? `发现 ${ids.length} 个待补全的英文名` : "中英文姓名对照表";
    $("namesError").textContent = ids ? "" : warning;
    const accounts = [...new Set(ids || [...seen, ...english.keys(), ...chinese.keys()])].filter(isAccount);
    accounts.sort((a, b) => Number(chinese.has(a)) - Number(chinese.has(b))
      || (english.get(a) || a).localeCompare(english.get(b) || b));
    const filled = accounts.filter(id => chinese.has(id)).length;
    $("namesHint").textContent = ids ? "按账号分别填写中文名。留空时显示原名。"
      : `共 ${accounts.length} 人 · 已填写 ${filled} 人 · 待补全 ${accounts.length - filled} 人`;
    rows.innerHTML = accounts.map(id => {
      reminded.add(id);
      return `<label><span>${escapeHtml(english.get(id) || id)}<small>${escapeHtml(id)}</small></span>
        <input data-id="${escapeHtml(id)}" value="${escapeHtml(chinese.get(id) || "")}" maxlength="64" placeholder="中文名" autocomplete="off"></label>`;
    }).join("");
    rows.scrollTop = 0;
    dialog.showModal();
  }

  function applyNames(data) {
    for (const [id, name] of Object.entries(data.english)) english.set(id, name);
    chinese = new Map(Object.entries(data.chinese));
    namesReady = true;
    onChange();
  }

  async function loadNames(sync = false) {
    try {
      const data = await fetchJson(sync ? "/api/names?sync=1" : "/api/names");
      warning = data.warning;
      applyNames(data);
      $("namesButton").textContent = "姓名表";
      return true;
    } catch {
      $("namesButton").textContent = "重试姓名表";
      return false;
    }
  }

  $("namesButton").onclick = async () => {
    syncing = true;
    $("namesButton").disabled = true;
    $("namesButton").textContent = "同步中…";
    const loaded = await loadNames(true);
    syncing = false;
    $("namesButton").disabled = false;
    if (loaded && !dialog.open) openNames();
  };
  $("namesLater").onclick = () => dialog.close();
  dialog.addEventListener("close", remindUsers);
  document.addEventListener("visibilitychange", remindUsers);
  $("namesForm").onsubmit = async event => {
    event.preventDefault();
    const changes = new Map();
    for (const input of $("namesRows").querySelectorAll("input")) {
      const value = input.value.trim();
      if (value && !/[\u3400-\u9fff]/.test(value)) {
        $("namesError").textContent = "请输入中文名，或留空稍后填写。";
        input.focus();
        return;
      }
      if (value !== input.defaultValue) changes.set(input.dataset.id, value);
    }
    if (!changes.size) return dialog.close();
    $("namesSave").disabled = true;
    try {
      const response = await fetch("/api/names", {
        method: "POST", headers: {"Content-Type": "application/json", "X-Dashboard": "names"},
        body: JSON.stringify(Object.fromEntries(changes)),
      });
      if (!response.ok) throw new Error();
      applyNames(await response.json());
      dialog.close();
    } catch {
      $("namesError").textContent = "保存失败，请检查本地服务后重试。";
    } finally {
      $("namesSave").disabled = false;
    }
  };

  function renderUserName(user, id) {
    const name = chinese.get(id) || user || "--";
    return `<span class="${user === "ChenLiu" ? "highlight-user" : ""}" title="${escapeHtml(user)}">${escapeHtml(name)}</span>`;
  }
  return { observeUsers, renderUserName, init: () => loadNames().then(remindUsers) };
}
