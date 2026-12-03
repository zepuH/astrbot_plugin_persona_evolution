"use strict";

const $ = (id) => document.getElementById(id);
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const states = { pending: "待审", approved: "已采纳", rejected: "已拒绝", rolled_back: "已回滚" };
const operations = { add: "新增", reinforce: "强化", revise: "修订", fade: "淡化" };
const sources = { memory: "记忆", diary: "日记", review: "复盘", growth: "成长" };
const phases = { collect: "正在读取近期资料", reflect: "正在提炼候选特质", propose: "正在生成人格提案" };
const fallbackReasons = { timeout: "主模型超时", unavailable: "主模型不可用",
  temporary: "主模型重试失败", invalid_output: "主模型返回格式异常" };
let state;
let filter = "pending";
let selected;
const checkedIds = new Set();
let decision;
let snapshotDetail;
let snapshotRequest = 0;
let timer;
let readVersion = 0;
let submitting = false;

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function button(label, handler, className = "secondary", readOnly = false) {
  const element = node("button", label, `button ${className}`);
  element.type = "button";
  element.disabled = !readOnly && Boolean(state?.busy || submitting);
  element.addEventListener("click", handler);
  return element;
}

function dateLabel(value) {
  if (!value) return "";
  return new Intl.DateTimeFormat("zh-CN", {dateStyle: "short", timeStyle: "short"}).format(new Date(value));
}

function notice(text, error = false) {
  $("notice").textContent = text;
  $("notice").hidden = !text;
  $("notice").classList.toggle("error", error);
}

function visibleProposals() {
  if (filter === "preview") return state.scan?.preview || [];
  return filter === "all" ? state.proposals : state.proposals.filter((proposal) => proposal.state === "pending");
}

function setFilter(value) {
  filter = value;
  selected = undefined;
  renderReview();
}

function pendingProposals() {
  return state.proposals.filter((item) => item.state === "pending");
}

function updateBatch() {
  const pending = pendingProposals();
  const count = pending.filter((item) => checkedIds.has(item.id)).length;
  const busy = state.busy || submitting;
  $("batch-actions").hidden = filter !== "pending" || pending.length < 2;
  $("batch-all").disabled = Boolean(busy);
  $("batch-all").checked = Boolean(pending.length && count === pending.length);
  $("batch-all").indeterminate = count > 0 && count < pending.length;
  $("batch-approve").disabled = Boolean(busy || count < 2);
  $("batch-approve").textContent = count ? `批量采纳（${count}）` : "批量采纳";
}

function renderReview() {
  const items = visibleProposals();
  const available = new Set(pendingProposals().map((item) => item.id));
  for (const id of checkedIds) {
    if (!available.has(id)) checkedIds.delete(id);
  }
  updateBatch();
  if (!items.some((item) => item.id === selected)) selected = items[0]?.id;
  for (const key of ["pending", "all", "preview"]) {
    $(`filter-${key}`).setAttribute("aria-pressed", String(filter === key));
  }
  $("filter-pending").textContent = `待审 ${state.proposals.filter((item) => item.state === "pending").length}`;
  $("filter-preview").hidden = !state.scan?.preview?.length;

  const list = $("proposals");
  list.replaceChildren();
  if (!items.length) list.append(node("p", "这里还没有提案。", "empty"));
  for (const item of items) {
    const entry = node("button", null, "proposal");
    entry.type = "button";
    entry.setAttribute("aria-current", String(item.id === selected));
    const confidence = Number.isInteger(item.confidence) ? ` · 置信度 ${item.confidence}` : "";
    entry.append(
      node("span", item.title, "proposal-title"),
      node("span", `${operations[item.operation] || item.operation} · ${states[item.state] || "试跑"}${confidence}`, "meta"),
    );
    entry.addEventListener("click", () => {
      selected = item.id;
      renderReview();
      $("proposals").querySelector('[aria-current="true"]')?.focus();
    });
    if (!$("batch-actions").hidden) {
      const row = node("div", null, "proposal-row");
      const box = node("input");
      box.type = "checkbox";
      box.checked = checkedIds.has(item.id);
      box.disabled = Boolean(state.busy || submitting);
      box.setAttribute("aria-label", `勾选提案 #${item.id} ${item.title}`);
      box.addEventListener("change", () => {
        if (box.checked) checkedIds.add(item.id);
        else checkedIds.delete(item.id);
        updateBatch();
      });
      row.append(box, entry);
      list.append(row);
    } else {
      list.append(entry);
    }
  }
  renderDetails(items.find((item) => item.id === selected));
}

function renderDetails(proposal) {
  const target = $("details");
  target.replaceChildren();
  if (!proposal) {
    target.append(node("p", "生成提案后可在此查看人设改动和依据。", "empty"));
    return;
  }
  target.append(node("h3", proposal.title));
  if (proposal.reason) target.append(node("p", proposal.reason));

  const oldText = [];
  const newText = [];
  for (const line of (proposal.diff || "").split("\n").slice(2)) {
    if (line.startsWith("-")) oldText.push(line.slice(1));
    if (line.startsWith("+")) newText.push(line.slice(1));
  }
  const changes = node("div", null, "change");
  for (const [label, text, kind] of [
    ["改前", oldText.join("\n").trim() || "新增内容", "old"],
    ["改后", newText.join("\n").trim() || "移除此段", "new"],
  ]) {
    const side = node("div", null, kind);
    side.append(node("h4", label), node("p", text));
    changes.append(side);
  }
  target.append(changes);

  if (proposal.sources?.length) {
    const evidence = node("details", null, "evidence");
    evidence.append(node("summary", `查看依据（${proposal.sources.length}）`));
    const list = node("ul");
    for (const item of proposal.sources) {
      list.append(node("li", [sources[item.source], item.day, item.title, item.excerpt].filter(Boolean).join(" · ")));
    }
    evidence.append(list);
    target.append(evidence);
  }
  if (proposal.decision_note) target.append(node("p", proposal.decision_note, "meta"));
  const snapshot = filter !== "preview" && state.snapshots.find((item) =>
    item.proposal_id === proposal.id || item.proposal_ids?.includes(proposal.id));
  if (snapshot) target.append(button("查看采纳前快照", () => openSnapshot(snapshot), "secondary", true));
  if (proposal.state === "pending" && filter !== "preview") {
    const actions = node("div", null, "actions");
    actions.append(
      button("拒绝", () => openDecision("reject", proposal)),
      button("采纳并更新人格", () => openDecision("approve", proposal), "primary"),
    );
    target.append(actions);
  }
}

function snapshotLabel(item) {
  if (item.rollback_of != null) return `恢复快照 #${item.rollback_of} 前`;
  if (item.proposal_ids?.length > 1) {
    return `批量采纳 ${item.proposal_ids.map((id) => `#${id}`).join("、")} 前`;
  }
  if (item.proposal_id != null) {
    return [`采纳提案 #${item.proposal_id} 前`, item.proposal_title].filter(Boolean).join(" · ");
  }
  return "写回前";
}

function renderSnapshots() {
  const target = $("snapshots");
  target.replaceChildren();
  $("snapshots-title").textContent = `人格快照（${state.snapshots.length}）`;
  if (!state.snapshots.length) {
    target.append(node("p", "采纳提案后，写回前的版本会出现在这里。", "empty"));
    return;
  }
  for (const item of state.snapshots) {
    const row = node("div", null, "snapshot");
    const summary = node("div");
    summary.append(node("p", snapshotLabel(item)), node("p", `快照 #${item.id} · ${dateLabel(item.applied_at)}`, "meta"));
    const actions = node("div", null, "actions");
    actions.append(button("查看", () => openSnapshot(item), "secondary", true),
      button("恢复", () => openDecision("rollback", item)));
    row.append(summary, actions);
    target.append(row);
  }
}

async function openSnapshot(item) {
  const version = ++snapshotRequest;
  snapshotDetail = undefined;
  $("snapshot-title").textContent = `快照 #${item.id}`;
  $("snapshot-meta").textContent = [snapshotLabel(item), dateLabel(item.applied_at)].join(" · ");
  $("snapshot-reason").hidden = true;
  $("snapshot-views").hidden = true;
  $("snapshot-detail").textContent = "正在读取快照…";
  $("snapshot").showModal();
  try {
    const detail = await bridge.apiGet("page/snapshot", {id: item.id, persona_id: state.config.target_persona_id});
    if (version !== snapshotRequest || !$("snapshot").open) return;
    snapshotDetail = detail;
    const description = detail.reason || detail.proposal_titles?.join("、");
    $("snapshot-reason").textContent = description || "";
    $("snapshot-reason").hidden = !description;
    $("snapshot-views").hidden = false;
    $("snapshot-after").disabled = detail.after_prompt == null;
    showSnapshot("diff");
  } catch (error) {
    if (version === snapshotRequest && $("snapshot").open) $("snapshot-detail").textContent = error.message;
  }
}

function showSnapshot(view) {
  if (!snapshotDetail) return;
  for (const key of ["diff", "before", "after"]) {
    $(`snapshot-${key}`).setAttribute("aria-pressed", String(view === key));
  }
  const target = $("snapshot-detail");
  if (view !== "diff") {
    const value = snapshotDetail[`${view}_prompt`];
    target.replaceChildren(node("pre", value || "人设正文为空。"));
  } else if (!snapshotDetail.diff) {
    const text = snapshotDetail.diff == null ? "这条快照只找到写回前的原文。请切换到「写回前原文」。" : "这次操作没有文本改动。";
    target.replaceChildren(node("p", text, "muted"));
  } else {
    const diff = node("pre", null, "snapshot-diff");
    for (const line of snapshotDetail.diff.split("\n").slice(2)) {
      const kind = line.startsWith("+") ? "diff-add" : (line.startsWith("-") ? "diff-remove" : "meta");
      diff.append(node("span", line, kind));
    }
    target.replaceChildren(diff);
  }
}

function render() {
  const config = state.config;
  const schedule = state.schedule_active ? `每 ${config.scan_interval_days} 天扫描` : "手动扫描";
  $("overview").textContent = `${config.target_persona_id || "未选人格"} · ${config.llm_provider_id || "未选模型"} · ${schedule}`;
  $("last-scan").textContent = state.last_scan ? `上次扫描 ${dateLabel(state.last_scan)}` : "尚未扫描";
  const busy = state.busy || submitting;
  $("scan").disabled = Boolean(busy);
  $("dry").disabled = Boolean(busy);
  $("settings-open").disabled = submitting;
  $("settings-form").querySelector('[type="submit"]').disabled = Boolean(busy);
  $("settings-busy").hidden = !state.busy;
  const scan = state.scan;
  const running = scan?.state === "running";
  $("scan").textContent = running && !scan.dry ? "扫描中…" : "生成提案";
  $("dry").textContent = running && scan.dry ? "扫描中…" : "试跑预览";
  const progress = $("scan-progress");
  progress.hidden = !running;
  if (running) {
    const mode = scan.origin === "automatic" ? "自动扫描" : (scan.dry ? "试跑" : "手动扫描");
    const model = scan.provider_mode === "fallback" ?
      `${fallbackReasons[scan.fallback_reason] || "主模型失败"}，已切换到 ${scan.provider_id}` :
      (scan.provider_mode === "retry" ? `正在重试 ${scan.provider_id}` : scan.provider_id);
    const text = [mode, phases[scan.phase] || "正在处理", model].filter(Boolean).join(" · ");
    if (progress.textContent !== text) progress.textContent = text;
  }
  renderReview();
  renderSnapshots();
}

async function refresh() {
  clearTimeout(timer);
  const version = ++readVersion;
  const previousScan = state?.scan;
  let updated;
  try {
    updated = await bridge.apiGet("page/state", {});
  } catch (error) {
    if (version === readVersion) throw error;
    return;
  }
  if (version !== readVersion) return;
  const changed = JSON.stringify(updated) !== JSON.stringify(state);
  if (state?.config.target_persona_id !== updated.config.target_persona_id) checkedIds.clear();
  state = updated;
  const newScan = state.scan &&
    (state.scan.started_at !== previousScan?.started_at || state.scan.state !== previousScan?.state);
  if (newScan && state.scan.state === "complete") {
    const scan = state.scan;
    if (scan.preview.length) {
      filter = "preview";
      selected = undefined;
    } else if (scan.ids.length) {
      filter = "pending";
      selected = scan.ids[0];
    }
    const counts = Object.entries(scan.counts).map(([key, count]) => `${sources[key]} ${count} 条`).join(" · ");
    const action = scan.origin === "automatic" ? "自动扫描完成，" : "";
    const count = scan.dry ? scan.preview.length : scan.ids.length;
    const outcome = scan.new_materials === 0 ? "上次扫描后没有新增资料。" :
      (scan.unchanged ? "已有相同资料的扫描结果。" :
        count ? `${action}新增 ${count} 条${scan.dry ? "试跑" : "待审"}提案。` : `${action}本次没有新增提案。`);
    const lowConfidence = scan.filtered ? `${scan.filtered} 条候选未达到置信度要求。` : "";
    const repeats = scan.repeated ? `跳过 ${scan.repeated} 条重复提案。` : "";
    notice([outcome, lowConfidence, repeats, counts, ...scan.warnings].filter(Boolean).join(" "));
  } else if (newScan && state.scan.state === "failed") {
    notice(state.scan.message, true);
  } else if (state.schedule_error && !state.scan) {
    notice(state.schedule_error, true);
  }
  if (filter === "preview" && !state.scan?.preview?.length) filter = "pending";
  if (changed) render();
  timer = setTimeout(poll, state.busy ? 1500 : 20000);
}

async function poll() {
  try {
    await refresh();
  } catch (error) {
    notice(error.message, true);
    timer = setTimeout(poll, 3500);
  }
}

function selectOptions(element, entries, choice, placeholder) {
  const blank = node("option", placeholder);
  blank.value = "";
  element.replaceChildren(blank);
  for (const value of entries) {
    const option = node("option", value);
    option.value = value;
    element.append(option);
  }
  element.value = entries.includes(choice) ? choice : "";
}

function openSettings() {
  const { config, personas, providers } = state;
  selectOptions($("persona"), personas, config.target_persona_id, "请选择目标人格");
  selectOptions($("provider"), providers, config.llm_provider_id, "请选择扫描模型");
  updateBackupOptions(config.fallback_llm_provider_id);
  $("interval").value = config.scan_interval_days;
  $("min-confidence").value = config.min_confidence;
  $("settings-error").hidden = true;
  $("settings").showModal();
}

function updateBackupOptions(choice) {
  const candidates = state.providers.filter((value) => value !== $("provider").value);
  selectOptions($("fallback-provider"), candidates, choice, "不启用备用模型");
}

function openDecision(action, item) {
  const batch = action === "approve_batch";
  const entries = batch ? item : [];
  const subject = batch ? { ids: entries.map((entry) => entry.id) } : { id: item.id };
  decision = { action, ...subject, persona_id: state.config.target_persona_id };
  const labels = {
    approve: ["采纳并更新人格", `采纳「${item.title}」后会更新人格，写回前自动保存快照。`, "确认采纳"],
    approve_batch: ["批量采纳", `将所选 ${entries.length} 条提案一次写入人格，写回前保存一份快照。`, "确认批量采纳"],
    reject: ["拒绝提案", `拒绝「${item.title}」。`, "确认拒绝"],
    rollback: ["恢复人格快照", `将人格恢复到快照 #${item.id} 保存时的版本。当前版本也会先保存。`, "确认恢复"],
  };
  const [title, copy, confirm] = labels[action];
  $("decision-title").textContent = title;
  $("decision-copy").textContent = copy;
  $("decision-submit").textContent = confirm;
  $("decision-items").replaceChildren(...entries.map((entry) => node("li", entry.title)));
  $("decision-items").hidden = !entries.length;
  $("reason").value = "";
  $("reason-label").hidden = action !== "reject";
  $("decision-error").hidden = true;
  $("decision").showModal();
}

async function perform(body, dialog) {
  if (submitting) return;
  submitting = true;
  render();
  const errorSlot = dialog && $(`${dialog}-error`);
  const submit = dialog && $(`${dialog}-form`).querySelector('[type="submit"]');
  if (errorSlot) errorSlot.hidden = true;
  if (submit) submit.disabled = true;
  try {
    const result = await bridge.apiPost("page/action", body);
    if (dialog) $(dialog).close();
    notice(result.message);
    await refresh();
  } catch (error) {
    if (dialog && $(dialog).open) {
      errorSlot.textContent = error.message;
      errorSlot.hidden = false;
    } else {
      notice(error.message, true);
    }
  } finally {
    submitting = false;
    if (submit) submit.disabled = false;
    render();
  }
}

function startScan(dry) {
  if (!state.config.llm_provider_id) {
    openSettings();
    return;
  }
  if (!$("days").reportValidity()) return;
  notice("正在启动扫描…");
  perform({action: "scan", days: $("days").valueAsNumber, dry});
}

$("settings-open").addEventListener("click", openSettings);
$("provider").addEventListener("change", () => updateBackupOptions($("fallback-provider").value));
$("settings-close").addEventListener("click", () => $("settings").close());
$("settings-form").addEventListener("submit", (event) => {
  event.preventDefault();
  perform({
    action: "settings",
    target_persona_id: $("persona").value,
    llm_provider_id: $("provider").value,
    fallback_llm_provider_id: $("fallback-provider").value,
    scan_interval_days: $("interval").valueAsNumber,
    min_confidence: $("min-confidence").valueAsNumber,
  }, "settings");
});
$("decision-close").addEventListener("click", () => $("decision").close());
$("snapshot-close").addEventListener("click", () => $("snapshot").close());
for (const key of ["diff", "before", "after"]) {
  $(`snapshot-${key}`).addEventListener("click", () => showSnapshot(key));
}
$("decision-form").addEventListener("submit", (event) => {
  event.preventDefault();
  perform({...decision, reason: $("reason").value}, "decision");
});
$("scan").addEventListener("click", () => startScan(false));
$("dry").addEventListener("click", () => startScan(true));
$("batch-all").addEventListener("change", () => {
  checkedIds.clear();
  if ($("batch-all").checked) {
    for (const item of pendingProposals()) checkedIds.add(item.id);
  }
  renderReview();
});
$("batch-approve").addEventListener("click", () => {
  const entries = pendingProposals().filter((item) => checkedIds.has(item.id));
  if (entries.length >= 2) openDecision("approve_batch", entries);
});
for (const key of ["pending", "all", "preview"]) {
  $(`filter-${key}`).addEventListener("click", () => state && setFilter(key));
}

async function init() {
  if (!bridge) throw new Error("请从 AstrBot 后台打开人格演化审阅台。");
  await bridge.ready();
  await refresh();
}

init().catch((error) => notice(error.message, true));
