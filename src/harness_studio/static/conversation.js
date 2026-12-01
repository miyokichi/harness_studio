"use strict";

class ConversationPanel {
  constructor() {
    this.threads = new Map();
    this.draft = $("message");
    this.thread = $("messages");
    this.composer = $("messageForm");
    this.tab = document.querySelector('[data-properties="conversation"]');

    this.draft.oninput = () => {
      this.state.draft = this.draft.value;
      this.updateComposer();
    };
    this.draft.onkeydown = event => {
      if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229 ||
          matchMedia("(pointer: coarse)").matches) return;
      event.preventDefault();
      if (!$("send").disabled) this.composer.requestSubmit();
    };
    this.composer.onsubmit = event => {
      event.preventDefault();
      if (!$("send").disabled) this.send();
    };
    $("newConversation").onclick = () => {
      this.threads.delete(this.name);
      this.select(this.name, this.view);
      const url = new URL(location.href);
      url.searchParams.delete("run");
      url.searchParams.delete("turn");
      history.replaceState(null, "", url);
      this.draft.focus();
    };
    $("attach").onclick = () => {
      $("attachmentPath").value = this.state.file;
      $("attachmentDialog").showModal();
    };
    $("attachmentForm").onsubmit = event => {
      event.preventDefault();
      const input = $("attachmentPath");
      input.value = input.value.trim();
      if (!input.reportValidity()) return;
      this.state.file = input.value;
      this.updateComposer();
      $("attachmentDialog").close();
      this.draft.focus();
    };
    $("removeAttachment").onclick = () => {
      this.state.file = "";
      this.updateComposer();
      this.draft.focus();
    };
  }

  select(name, view, run) {
    this.name = name;
    this.view = view;
    const previous = this.threads.get(name);
    if (run || !previous || (view && previous.run && previous.run.settings.workspace !== meta.workspace)) {
      this.threads.set(name, {draft: "", file: "", run});
    }
    this.state = this.threads.get(name);
    if (view && !view.attachment) this.state.file = "";
    this.tab.hidden = !view && !run;
    if (this.tab.hidden && this.tab.getAttribute("aria-pressed") === "true" && !$("properties").hidden) {
      showProperties("executionSettings");
    }
    $("conversationTitle").textContent = nameOf(name);
    this.draft.value = this.state.draft;
    this.render();
  }

  open(focus = false) {
    showProperties("conversation");
    this.thread.scrollTop = this.thread.scrollHeight;
    if (focus && !this.composer.hidden) this.draft.focus();
  }

  updateComposer() {
    const {file, run, request} = this.state;
    this.composer.hidden = !this.view;
    $("send").disabled = !this.view || !!request || (!!run && run.state.status !== "done") || !this.state.draft.trim();
    this.draft.readOnly = !!request;
    this.composer.setAttribute("aria-busy", String(!!request));
    $("newConversation").hidden = !this.view;
    $("newConversation").disabled = !!request;
    $("attach").hidden = !this.view?.attachment;
    $("attach").disabled = !!request;
    $("removeAttachment").disabled = !!request;
    $("attachment").hidden = !file;
    $("attachmentName").textContent = file;
  }

  message(role, text, file) {
    const user = role === "user";
    const item = el("article");
    item.className = "conversation-message" + (user ? " from-user" : "");
    const body = el("div");
    body.className = "conversation-message-body";
    if (file) body.append(el("small", "添付 · " + file));
    if (text !== undefined) body.append(el("p", text));
    item.append(el("small", user ? "あなた" : "グラフの応答"), body);
    this.thread.append(item);
    return body;
  }

  render() {
    const {run, request, error} = this.state;
    this.thread.replaceChildren();
    if (run) {
      const {message, file, history, reply} = run.conversation;
      for (const entry of history) this.message(entry.role, entry.content, entry.file);
      this.message("user", message, file);
      const body = this.message("assistant", reply);
      const state = this.state;
      const controls = runControls(run, next => this.updateRun(state, next));
      controls.append(btn("実行の詳細", () => result(state.run)));
      body.append(controls);
    }
    if (request) {
      this.message("user", request.message, request.file);
      this.message("assistant", "実行中…");
    }
    $("conversationStatus").textContent = error ?? "";
    this.updateComposer();
    this.thread.scrollTop = this.thread.scrollHeight;
  }

  updateRun(state, run) {
    state.run = run;
    if (this.state === state) {
      const url = new URL(location.href);
      url.searchParams.delete("turn");
      url.searchParams.set("run", run.id);
      history.replaceState(null, "", url);
      this.render();
    }
  }

  async send() {
    const state = this.state;
    state.request = {message: state.draft, file: state.file, parent: state.run?.id};
    state.error = "";
    this.render();
    try {
      const run = await startRun(this.name, {interaction: state.request});
      state.draft = state.file = "";
      if (state === this.state) this.draft.value = "";
      delete state.request;
      await followRun(run, next => this.updateRun(state, next));
      await refreshHistory();
    } catch (error) {
      state.error = error.message;
    } finally {
      delete state.request;
      if (state === this.state) this.render();
    }
  }
}
