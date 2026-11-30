"use strict";

const get = id => document.getElementById(id);
const thread = get("messages");
const composer = get("turn");
const draft = get("message");
const model = get("model");
const attachmentDialog = get("attachmentDialog");
const exportDialog = get("exportDialog");
const saveAnswer = document.createElement("button");
saveAnswer.type = "button";
saveAnswer.className = "answer-action";
saveAnswer.textContent = "回答を保存";

let parent = null;
let attachedFile = "";
let ready = false;
let sending = false;

async function api(path, data) {
  const options = data ? {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)} : {};
  const response = await fetch("/api/" + path, options);
  const body = await response.json();
  if (!response.ok) throw Error(body.error);
  return body;
}

function feedback(text = "", error = false) {
  const status = get("feedback");
  status.textContent = text;
  status.classList.toggle("chat-error", error);
}

function resizeDraft() {
  draft.style.height = "auto";
  draft.style.height = draft.scrollHeight + "px";
}

function updateComposer() {
  get("send").disabled = !ready || sending || !draft.value.trim();
  get("attach").disabled = sending;
  get("removeAttachment").disabled = sending;
  saveAnswer.disabled = sending;
  draft.readOnly = sending;
  model.disabled = sending;
  get("demoNote").hidden = model.value !== "demo";
  composer.setAttribute("aria-busy", String(sending));
  resizeDraft();
}

function setAttachment(file) {
  attachedFile = file;
  get("attachment").hidden = !file;
  get("attachmentName").textContent = file;
  get("attachmentName").title = file;
}

function message(role, text, file = "") {
  const item = document.createElement("article");
  item.className = "chat-message " + (role === "user" ? "chat-user" : "chat-assistant");
  const label = document.createElement("div");
  label.className = "message-author";
  label.textContent = role === "user" ? "あなた" : "little-agent";
  const body = document.createElement("div");
  body.className = "message-body";
  if (file) {
    const attachment = document.createElement("div");
    attachment.className = "message-file";
    attachment.textContent = "添付  " + file;
    body.append(attachment);
  }
  const content = document.createElement("p");
  content.textContent = text;
  body.append(content);
  item.append(label, body);
  return item;
}

function updateThread() {
  const empty = !thread.childElementCount;
  get("welcome").hidden = !empty;
  thread.hidden = empty;
  const conversation = get("conversation");
  conversation.scrollTop = conversation.scrollHeight;
}

function finishTurn(run, answer) {
  if (run.state.status !== "done") throw Error(run.state.error || run.state.status);
  answer.append(saveAnswer);
  parent = run.id;
  model.value = run.settings.chat_model;
  history.replaceState(null, "", "?turn=" + encodeURIComponent(parent));
}

draft.addEventListener("input", updateComposer);
draft.addEventListener("keydown", event => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229 ||
      matchMedia("(pointer: coarse)").matches) return;
  event.preventDefault();
  if (!get("send").disabled) composer.requestSubmit();
});
model.addEventListener("change", updateComposer);

get("attach").onclick = () => {
  get("file").value = attachedFile;
  attachmentDialog.showModal();
};
get("attachForm").onsubmit = event => {
  event.preventDefault();
  const file = get("file");
  file.value = file.value.trim();
  if (!file.reportValidity()) return;
  setAttachment(file.value);
  attachmentDialog.close();
  draft.focus();
};
get("removeAttachment").onclick = () => {
  setAttachment("");
  draft.focus();
};
for (const button of document.querySelectorAll("[data-close]")) {
  button.onclick = () => button.closest("dialog").close();
}

const menu = document.querySelector(".chat-menu");
document.addEventListener("click", event => {
  if (!menu.contains(event.target)) menu.open = false;
});
menu.addEventListener("keydown", event => {
  if (event.key === "Escape") {
    menu.open = false;
    menu.querySelector("summary").focus();
  }
});

composer.onsubmit = async event => {
  event.preventDefault();
  if (!ready || sending || !draft.value.trim()) return;
  const request = {parent, message: draft.value, file: attachedFile, model: model.value};
  const user = message("user", request.message, request.file);
  const pending = message("assistant", "応答を待っています…");
  pending.classList.add("chat-pending");
  thread.append(user, pending);
  sending = true;
  draft.value = "";
  setAttachment("");
  feedback();
  updateComposer();
  updateThread();
  try {
    const run = await api("chat", request);
    const answer = message("assistant", run.state.value);
    finishTurn(run, answer);
    pending.replaceWith(answer);
  } catch (error) {
    user.remove();
    pending.remove();
    draft.value = request.message;
    setAttachment(request.file);
    feedback(error.message, true);
  } finally {
    sending = false;
    updateComposer();
    updateThread();
    if (document.activeElement === document.body || document.activeElement === get("send")) draft.focus();
  }
};

saveAnswer.onclick = () => {
  get("exportError").textContent = "";
  exportDialog.showModal();
};
get("export").onsubmit = async event => {
  event.preventDefault();
  const submit = get("exportSubmit");
  if (submit.disabled) return;
  submit.disabled = true;
  get("exportError").textContent = "";
  try {
    const result = await api("export-answer", {id: parent, file: get("destination").value});
    exportDialog.close();
    feedback("保存しました · " + result.file);
  } catch (error) {
    get("exportError").textContent = error.message;
    if (!exportDialog.open) feedback(error.message, true);
  } finally {
    submit.disabled = false;
  }
};

async function init() {
  try {
    const config = await api("init?chat");
    get("workspace").textContent = config.workspace;
    get("workspace").title = config.workspace;
    const turn = new URLSearchParams(location.search).get("turn");
    if (turn) {
      const run = await api("chat/" + encodeURIComponent(turn));
      const answer = message("assistant", run.state.value);
      finishTurn(run, answer);
      for (const entry of run.input.history) thread.append(message(entry.role, entry.content));
      thread.append(message("user", run.input.message, run.input.file), answer);
    }
  } catch (error) {
    feedback(error.message, true);
  } finally {
    ready = true;
    updateComposer();
    updateThread();
  }
}
init();
