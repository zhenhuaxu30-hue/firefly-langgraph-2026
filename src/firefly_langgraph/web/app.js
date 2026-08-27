"use strict";

const state = { actorId: "alpha-operator", run: null, csrfToken: null, busy: false };

const $ = (selector) => document.querySelector(selector);
const elements = {
  actor: $("#actor-select"), alarm: $("#alarm-select"), form: $("#run-form"),
  notice: $("#notice"), empty: $("#empty-state"), run: $("#run-state"),
  statusCaption: $("#status-caption"), badge: $("#status-badge"), threadId: $("#thread-id"),
  currentNode: $("#current-node"), nextAction: $("#next-action"), recommendationAction: $("#recommendation-action"),
  recommendationReason: $("#recommendation-reason"), citations: $("#citations"), specialists: $("#specialists"),
  review: $("#review-panel"), reviewAction: $("#review-action"), draftTitle: $("#draft-title"),
  draftInstructions: $("#draft-instructions"), editFields: $("#edit-fields"), editTitle: $("#edit-title"),
  editInstructions: $("#edit-instructions"), approve: $("#approve-button"), reject: $("#reject-button"),
  edit: $("#edit-button"), history: $("#history"), completion: $("#work-order-panel"),
  completionTitle: $("#completion-title"), workOrderId: $("#work-order-id"), workOrderDetail: $("#work-order-detail"),
};

function setText(node, value) { node.textContent = value ?? "—"; }
function setNotice(message = "", isError = false) {
  elements.notice.textContent = message;
  elements.notice.classList.toggle("error", isError);
}
function setBusy(busy) {
  state.busy = busy;
  [elements.form.querySelector("button"), elements.approve, elements.reject, elements.edit].forEach((button) => { button.disabled = busy; });
}
function jsonNode(tag, className, text) { const node = document.createElement(tag); node.className = className; node.textContent = text; return node; }

async function request(path, options = {}) {
  const headers = { "X-User-Id": state.actorId, ...(options.headers || {}) };
  if (options.body) headers["Content-Type"] = "application/json";
  const response = await fetch(path, { ...options, headers });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.detail || `请求失败 (${response.status})`);
  return payload;
}

function renderSpecialists(items) {
  elements.specialists.replaceChildren();
  if (!items?.length) { elements.specialists.append(jsonNode("p", "muted", "本次运行未产生 specialist 摘要。")); return; }
  for (const item of items) {
    const isSop = item.specialist === "sop_specialist";
    const label = isSop ? "SOP specialist · 受限检索" : "设备 specialist · 只读分析";
    const card = jsonNode("article", `specialist${isSop ? " sop" : ""}`, "");
    card.append(jsonNode("strong", "", label), jsonNode("p", "", item.summary));
    elements.specialists.append(card);
  }
}

function renderHistory(transitions) {
  elements.history.replaceChildren();
  if (!transitions?.length) { elements.history.append(jsonNode("li", "muted", "暂无可公开的状态转换。")); return; }
  for (const transition of transitions) {
    elements.history.append(jsonNode("li", transition.status, `${transition.node} · ${transition.status}`));
  }
}

function renderCompletion(run) {
  const order = run.work_order;
  elements.completion.classList.toggle("hidden", !order && run.status !== "rejected");
  if (order) {
    setText(elements.completionTitle, "审批已通过，工单仅写入一次");
    setText(elements.workOrderId, order.work_order_id);
    setText(elements.workOrderDetail, `${order.draft.title} · ${order.action}`);
  } else if (run.status === "rejected") {
    setText(elements.completionTitle, "审批已拒绝");
    setText(elements.workOrderId, "零工单副作用");
    setText(elements.workOrderDetail, "图已在 finalize 终态结束。" );
  }
}

function renderReview(run) {
  const review = run.pending_review;
  elements.review.classList.toggle("hidden", !review);
  elements.editFields.classList.add("hidden");
  if (!review) return;
  setText(elements.reviewAction, review.action);
  setText(elements.draftTitle, review.draft.title);
  setText(elements.draftInstructions, review.draft.instructions);
  elements.editTitle.value = review.draft.title;
  elements.editInstructions.value = review.draft.instructions;
  elements.edit.textContent = "编辑后创建";
}

async function refreshHistory() {
  if (!state.run) return;
  const history = await request(`/v1/runs/${encodeURIComponent(state.run.thread_id)}/history`);
  renderHistory(history.transitions);
}

function renderRun(run) {
  state.run = run;
  state.csrfToken = run.csrf_token || null;
  elements.empty.classList.add("hidden"); elements.run.classList.remove("hidden");
  setText(elements.statusCaption, run.status === "awaiting_review" ? "运行已在审批门暂停" : "已获得最新公开状态");
  setText(elements.badge, run.status); elements.badge.className = `badge ${run.status}`;
  setText(elements.threadId, run.thread_id); setText(elements.currentNode, run.current_node);
  setText(elements.nextAction, run.next_action || "无"); setText(elements.recommendationAction, run.recommendation?.action || "无");
  setText(elements.recommendationReason, run.recommendation?.reason || "无公开建议。");
  elements.citations.replaceChildren();
  for (const citation of run.recommendation?.citations || []) elements.citations.append(jsonNode("span", "chip", citation));
  renderSpecialists(run.specialists); renderReview(run); renderCompletion(run);
}

async function createRun(event) {
  event.preventDefault(); setBusy(true); setNotice("正在运行受限图…");
  try {
    const run = await request("/v1/runs", { method: "POST", body: JSON.stringify({ alarm_id: elements.alarm.value }) });
    renderRun(run); await refreshHistory();
    setNotice(run.status === "awaiting_review" ? "图已安全暂停，等待人工决策。" : "只读告警处置已完成，没有触发工单写入。" );
  } catch (error) { setNotice(error.message, true); } finally { setBusy(false); }
}

async function resume(decision) {
  if (!state.run || !state.csrfToken) return;
  const body = { decision };
  if (decision === "edit") {
    body.work_order = { title: elements.editTitle.value.trim(), instructions: elements.editInstructions.value.trim() };
    if (!body.work_order.title || !body.work_order.instructions) { setNotice("编辑后的标题和处置说明不能为空。", true); return; }
  }
  setBusy(true); setNotice("正在以同一 thread 恢复运行…");
  try {
    const run = await request(`/v1/runs/${encodeURIComponent(state.run.thread_id)}/resume`, {
      method: "POST", headers: { "X-CSRF-Token": state.csrfToken }, body: JSON.stringify(body),
    });
    renderRun(run); await refreshHistory(); setNotice(decision === "reject" ? "已拒绝：没有写入工单。" : "运行完成：重复恢复将返回同一工单。" );
  } catch (error) { setNotice(error.message, true); } finally { setBusy(false); }
}

elements.actor.addEventListener("change", () => {
  state.actorId = elements.actor.value; state.run = null; state.csrfToken = null;
  elements.run.classList.add("hidden"); elements.empty.classList.remove("hidden"); elements.review.classList.add("hidden"); elements.completion.classList.add("hidden");
  elements.statusCaption.textContent = "身份切换后请创建新的运行"; renderSpecialists([]); renderHistory([]); setNotice("身份已切换。服务端会重新推导 workspace。" );
});
elements.form.addEventListener("submit", createRun);
elements.approve.addEventListener("click", () => resume("approve"));
elements.reject.addEventListener("click", () => resume("reject"));
elements.edit.addEventListener("click", () => {
  if (elements.editFields.classList.contains("hidden")) {
    elements.editFields.classList.remove("hidden");
    elements.edit.textContent = "提交编辑并创建";
    elements.editTitle.focus();
    return;
  }
  resume("edit");
});
