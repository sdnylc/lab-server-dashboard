const state = {
  currentView: "overview",
  snapshot: null,
  jobs: [],
  jobsUpdatedAt: null,
  overviewErrors: [],
  jobsErrors: [],
  overviewLoading: false,
  jobsLoading: false,
  expandedNodes: new Set(),
};

const $ = (id) => document.getElementById(id);

function fmtNumber(value, digits = 1) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
  return Number(value).toFixed(digits).replace(/\.0$/, "");
}

function fmtPercent(value) {
  return value === null || value === undefined ? "--" : `${fmtNumber(value, 1)}%`;
}

function fmtMemory(mb) {
  if (mb === null || mb === undefined) return "--";
  const value = Number(mb);
  if (value >= 1024 * 1024) return `${fmtNumber(value / 1024 / 1024, 2)} TB`;
  if (value >= 1024) return `${fmtNumber(value / 1024, 1)} GB`;
  return `${fmtNumber(value, 0)} MB`;
}

function fmtTime(ts) {
  if (!ts) return "--";
  return new Date(ts * 1000).toLocaleString("zh-CN");
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function clsForPercent(value, warn = 85, critical = 95) {
  if (value === null || value === undefined) return "muted";
  if (value >= critical) return "danger";
  if (value >= warn) return "warn";
  return "ok";
}

function badge(text, cls = "muted") {
  return `<span class="badge ${cls}">${escapeHtml(text)}</span>`;
}

function progress(value, warn = 85, critical = 95) {
  const safe = Math.max(0, Math.min(100, Number(value || 0)));
  const cls = clsForPercent(value, warn, critical);
  return `<span class="progress"><span class="bar ${cls}"><span style="width:${safe}%"></span></span><span>${fmtPercent(value)}</span></span>`;
}

function ratioProgress(used, total) {
  const percent = total ? (Number(used || 0) / Number(total)) * 100 : null;
  return `<span class="ratio-progress">${progress(percent)}<strong>${used || 0}/${total || 0}</strong></span>`;
}

function resourceProgress(used, total, label) {
  const percent = total && used != null ? (Number(used) / Number(total)) * 100 : null;
  const text = label || `${fmtNumber(used, 0)}/${fmtNumber(total, 0)}`;
  return `<span class="ratio-progress">${progress(percent)}<strong>${escapeHtml(text)}</strong></span>`;
}

function jobStateText(stateText) {
  const map = {
    RUNNING: "Running",
    PENDING: "Pending",
    COMPLETING: "Completing",
    COMPLETED: "Completed",
    FAILED: "Failed",
    CANCELLED: "Cancelled",
    TIMEOUT: "Timeout",
  };
  if (!stateText) return "--";
  return map[stateText] || String(stateText).toLowerCase().replace(/(^|[_ -])\w/g, (char) => char.toUpperCase()).replaceAll("_", " ");
}

function stateClass(stateText) {
  if (stateText === "RUNNING") return "ok";
  if (stateText === "PENDING") return "warn";
  if (["FAILED", "CANCELLED", "TIMEOUT"].includes(stateText)) return "danger";
  return "muted";
}

function nodeStateClass(stateText) {
  const text = String(stateText || "").toLowerCase();
  if (text.includes("down") || text.includes("fail")) return "danger";
  if (text.includes("drain")) return "warn";
  return "ok";
}

function gpuSpec(node) {
  const model = node.gpu_model || "未知型号";
  const count = node.gpu_total || 0;
  return `${model} * ${count}`;
}

const english = new Map();
let chinese = new Map();
const seen = new Set();
const reminded = new Set();
const dialog = $("namesDialog");
let namesReady = false;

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
  if (!namesReady || dialog.open || document.hidden) return;
  const missing = [...seen].filter(id => isAccount(id) && !chinese.has(id) && !reminded.has(id)
    && /[a-z]/i.test(english.get(id) || id) && !/[\u3400-\u9fff]/.test(english.get(id) || id));
  if (missing.length) openNames(missing);
}

function openNames(ids) {
  const rows = $("namesRows");
  $("namesTitle").textContent = ids ? `发现 ${ids.length} 个待补全的英文名` : "中英文姓名对照表";
  $("namesHint").textContent = "按账号分别填写中文名。留空时显示原名。";
  $("namesError").textContent = "";
  const accounts = [...new Set(ids || [...seen, ...english.keys(), ...chinese.keys()])].filter(isAccount);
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
  if (state.snapshot) renderNodes(state.snapshot);
  renderJobs();
}

async function loadNames() {
  try {
    applyNames(await fetchJson("/api/names"));
    $("namesButton").textContent = "姓名表";
    return true;
  } catch {
    $("namesButton").textContent = "重试姓名表";
    return false;
  }
}

$("namesButton").onclick = async () => {
  if (await loadNames() && !dialog.open) openNames();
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

function aggregateGpuJobsByUser(jobs) {
  const usage = new Map();
  for (const job of jobs || []) {
    const user = job.display_user || job.user || "--";
    const id = job.user || user;
    const current = usage.get(id) || { user, gpuCount: 0 };
    current.gpuCount += job.gpu_count ?? 0;
    usage.set(id, current);
  }
  return Array.from(usage.entries());
}

function renderUserGpuChips(jobs) {
  const usage = aggregateGpuJobsByUser(jobs);
  if (!usage.length) return `<span class="job-chip idle-chip">无运行任务</span>`;
  return usage
    .map(([id, item]) => `<span class="job-chip ${item.user === "ChenLiu" ? "chenliu-gpu" : ""}">${renderUserName(item.user, id)}<span>${item.gpuCount} GPU</span></span>`)
    .join("");
}

function processTaskName(proc) {
  return proc.job_name || "未关联 Slurm 任务";
}

function renderGpuProcesses(processes) {
  if (!processes?.length) return `<span class="gpu-idle">空闲</span>`;
  return processes
    .map((proc) => {
      const user = proc.display_user || proc.user || "--";
      const task = processTaskName(proc);
      return `<div class="gpu-process">
        ${renderUserName(user, proc.user)}
        <span class="gpu-task" title="${escapeHtml(task)}">${escapeHtml(task)}</span>
      </div>`;
    })
    .join("");
}

function renderGpuDetails(node) {
  const gpus = node.gpus || [];
  const error = node.error
    ? `<div class="gpu-detail-warning">实时 GPU 指标无法采集：${escapeHtml(node.error)}</div>`
    : "";
  if (!gpus.length) {
    return `${error}<div class="gpu-detail-empty">暂无 GPU 明细数据</div>`;
  }
  return `${error}<div class="gpu-detail-grid">
    ${gpus.map((gpu) => `<div class="gpu-detail-card ${(gpu.processes || []).some(proc => (proc.display_user || proc.user) === "ChenLiu") ? "chenliu-gpu" : ""}">
      <div class="gpu-detail-head">
        <strong>GPU ${gpu.index ?? "--"}</strong>
        <span class="panel-note">${escapeHtml(gpu.model || gpu.name || node.gpu_model || "未知型号")}</span>
      </div>
      <div class="gpu-detail-metrics">
        <span>使用率 ${progress(gpu.util_percent)}</span>
        <span>显存 ${progress(gpu.memory_percent)} <strong>${fmtMemory(gpu.memory_used_mb)} / ${fmtMemory(gpu.memory_total_mb)}</strong></span>
      </div>
      <div class="gpu-processes">${renderGpuProcesses(gpu.processes || [])}</div>
    </div>`).join("")}
  </div>`;
}

async function fetchJson(url) {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw new Error(`${url} 返回 ${response.status}`);
  return response.json();
}

async function loadOverview() {
  if (state.overviewLoading) return;
  state.overviewLoading = true;
  try {
    const snapshot = await fetchJson("/api/snapshot");
    state.snapshot = snapshot;
    state.overviewErrors = snapshot.errors || [];
    render();
    observeUsers((snapshot.gpu_nodes || []).flatMap(node => [
      ...(node.jobs || []), ...(node.gpus || []).flatMap(gpu => gpu.processes || []),
    ]));
  } catch (error) {
    state.overviewErrors = [error.message];
    renderStatus();
  } finally {
    state.overviewLoading = false;
  }
}

async function loadJobs() {
  if (state.jobsLoading) return;
  state.jobsLoading = true;
  try {
    const payload = await fetchJson("/api/jobs");
    state.jobs = payload.jobs || [];
    state.jobsUpdatedAt = payload.generated_at;
    state.jobsErrors = payload.errors || [];
    renderJobs();
    observeUsers(state.jobs);
    if (state.currentView === "slurm") {
      renderStatus();
    }
  } catch (error) {
    state.jobsErrors = [error.message];
    renderStatus();
  } finally {
    state.jobsLoading = false;
  }
}

function render() {
  const snapshot = state.snapshot;
  if (!snapshot) return;
  renderNodes(snapshot);
  renderStatus();
}

function renderStatus() {
  const overview = state.currentView === "overview";
  renderErrors(overview ? state.overviewErrors : state.jobsErrors);
  $("lastUpdated").textContent = `更新于 ${fmtTime(overview ? state.snapshot?.generated_at : state.jobsUpdatedAt)}`;
}

function renderErrors(errors) {
  if (!errors.length) {
    $("errorBanner").classList.add("hidden");
    $("errorBanner").textContent = "";
    return;
  }
  showErrors(errors.slice(0, 5));
}

function showErrors(errors) {
  const banner = $("errorBanner");
  banner.classList.remove("hidden");
  banner.innerHTML = errors.map(escapeHtml).join("<br>");
}

function renderNodes(snapshot) {
  const rows = (snapshot.gpu_nodes || []).flatMap((node) => {
    const cpu = node.slurm_cpus || {};
    const memory = node.memory || {};
    const expanded = state.expandedNodes.has(node.name);
    return [
      `<tr class="node-summary-row ${expanded ? "expanded" : ""}" data-node-name="${escapeHtml(node.name)}" tabindex="0" aria-expanded="${expanded}">
      <td><span class="expand-caret" aria-hidden="true">${expanded ? "▾" : "▸"}</span><strong>${escapeHtml(node.name)}</strong><br><span class="panel-note node-spec">${escapeHtml(gpuSpec(node))}</span></td>
      <td>${badge(node.state || "--", nodeStateClass(node.state))}</td>
      <td>${resourceProgress(node.gpu_used, node.gpu_total)}</td>
      <td>${resourceProgress(memory.used_mb, memory.total_mb, `${fmtMemory(memory.used_mb)} / ${fmtMemory(memory.total_mb)}`)}</td>
      <td>${resourceProgress(cpu.allocated, cpu.total)}</td>
    </tr>`,
      `<tr class="node-user-row">
        <td colspan="5">
          <div class="node-user-usage">
            <span class="usage-label">GPU 用户占用</span>
            <span class="job-chips">${renderUserGpuChips(node.jobs || [])}</span>
          </div>
        </td>
      </tr>`,
      `<tr class="node-detail-row ${expanded ? "" : "hidden"}" data-node-detail="${escapeHtml(node.name)}">
        <td colspan="5">
          ${renderGpuDetails(node)}
        </td>
      </tr>`,
    ];
  });
  $("nodeRows").innerHTML = rows.join("") || `<tr><td colspan="5" class="empty">暂无节点数据</td></tr>`;
}

function renderJobs() {
  const jobs = state.jobs;
  $("jobCount").textContent = `${jobs.length} 个任务`;
  const rows = jobs.map((job) => {
    const user = job.display_user || job.user;
    const userMarkup = renderUserName(user, job.user);
    return `<tr>
    <td><strong>${escapeHtml(job.job_id)}</strong></td>
    <td class="job-name-cell"><span class="job-name-text" title="${escapeHtml(job.name)}">${escapeHtml(job.name)}</span></td>
    <td>${userMarkup}</td>
    <td>${badge(jobStateText(job.state), stateClass(job.state))}</td>
    <td>${job.gpu_count ?? "--"}</td>
    <td class="wrap-cell">${escapeHtml(job.node_or_reason)}</td>
    <td>${escapeHtml(job.elapsed)}</td>
    <td>${escapeHtml(job.qos || "--")}</td>
  </tr>`;
  });
  $("jobRows").innerHTML = rows.join("") || `<tr><td colspan="8" class="empty">当前没有运行或排队任务</td></tr>`;
}

function switchView(view) {
  state.currentView = view;
  document.querySelectorAll("[data-view-button]").forEach((button) => {
    button.classList.toggle("active", button.dataset.viewButton === view);
  });
  document.querySelectorAll("[data-view]").forEach((section) => {
    section.classList.toggle("active", section.dataset.view === view);
  });
  if (view === "slurm") loadJobs();
  renderStatus();
}

function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  localStorage.setItem("lab-dashboard-theme", theme);
  $("themeToggle").textContent = theme === "dark" ? "☀" : "☾";
  $("themeToggle").title = theme === "dark" ? "切换到浅色模式" : "切换到深色模式";
  $("themeToggle").setAttribute("aria-label", $("themeToggle").title);
}

document.querySelectorAll("[data-view-button]").forEach((button) => {
  button.addEventListener("click", () => switchView(button.dataset.viewButton));
});

$("refreshButton").addEventListener("click", () => {
  if (state.currentView === "slurm") {
    loadJobs();
  } else {
    loadOverview();
  }
});
$("themeToggle").addEventListener("click", () => {
  const current = document.documentElement.dataset.theme || "dark";
  setTheme(current === "dark" ? "light" : "dark");
});
$("nodeRows").addEventListener("click", (event) => {
  const row = event.target.closest(".node-summary-row");
  if (!row) return;
  const nodeName = row.dataset.nodeName;
  if (state.expandedNodes.has(nodeName)) {
    state.expandedNodes.delete(nodeName);
  } else {
    state.expandedNodes.add(nodeName);
  }
  renderNodes(state.snapshot);
});
$("nodeRows").addEventListener("keydown", (event) => {
  if (!["Enter", " "].includes(event.key)) return;
  const row = event.target.closest(".node-summary-row");
  if (!row) return;
  event.preventDefault();
  row.click();
});
setTheme(document.documentElement.dataset.theme || "dark");
loadNames().then(remindUsers);
loadOverview();
loadJobs();
setInterval(loadOverview, 60_000);
setInterval(loadJobs, 10_000);
