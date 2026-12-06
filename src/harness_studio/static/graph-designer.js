"use strict";

class GraphDesigner {
  constructor() {
    this.dialog = $("graphDesigner");
    this.input = $("designInput");
    this.target = $("designTarget");
    this.sessions = new Map();
    this.session = null;
    this.target.onchange = () => this.chooseTarget();
    this.busy = false;
    $("designForm").onsubmit = event => { event.preventDefault(); this.send(); };
    $("designApply").onclick = () => this.apply();
    this.input.oninput = () => this.updateControls();
    this.input.onkeydown = event => {
      if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229 ||
          matchMedia("(pointer: coarse)").matches) return;
      event.preventDefault();
      if (!$("designSend").disabled) $("designForm").requestSubmit();
    };
    this.renderDraft();
  }

  open() {
    $("designCurrent").textContent = "開いているグラフ · " + graphName(current);
    this.dialog.showModal();
    this.chooseTarget();
    this.input.focus();
  }

  chooseTarget() {
    if (this.session) this.session.input = this.input.value;
    const key = this.target.value === "edit" ? current : null;
    try {
      const program = key === null ? null : structuredClone(runtimeDocument({entryGraph: key}));
      const revision = JSON.stringify(program);
      const previous = this.sessions.get(key);
      const labels = key === null ? {} : Object.fromEntries(
        Object.entries(doc.graphs[key].nodes).map(([id, node]) => [id, nodeDefinition(node).name]));
      if (previous?.revision === revision) {
        this.session = previous;
        this.session.labels = labels;
        this.status("");
      } else {
        this.session = {key, labels, program, revision, draft: null, messages: [], input: ""};
        this.sessions.set(key, this.session);
        this.status(previous ? "キャンバスの変更を読み込みました。新しい編集指示を入力してください" : "");
      }
    } catch (error) {
      this.session = null;
      this.status(error.message, true);
    }
    this.input.value = this.session?.input ?? "";
    this.input.placeholder = key === null ? "例：問い合わせを分類し、要確認なら人に確認する" :
      "例：形式違反の経路に「人に確認」を追加する";
    this.renderMessages();
    this.renderDraft();
    this.updateControls();
  }

  updateControls() {
    this.input.readOnly = this.busy;
    this.target.disabled = this.busy;
    $("designSend").disabled = this.busy || !this.session || !this.input.value.trim();
    $("designApply").disabled = this.busy || !this.session?.draft;
  }

  status(message, error = false) {
    const status = $("designStatus");
    status.textContent = message;
    status.classList.toggle("design-error", error);
  }

  renderMessages(messages = this.session?.messages ?? []) {
    const log = $("designMessages");
    log.replaceChildren(...messages.map(entry => {
      const message = el("div");
      message.className = "design-message " + entry.role;
      message.append(el("strong", entry.role === "user" ? "あなた" : "AI"), el("p", entry.content));
      return message;
    }));
    log.scrollTop = log.scrollHeight;
  }

  async send() {
    const content = this.input.value.trim();
    const session = this.session;
    if (this.busy || !session || !content) return;
    const messages = [...session.messages, {role: "user", content}];
    this.busy = true;
    this.updateControls();
    this.renderMessages(messages);
    this.status(session.key === null ? "グラフ案を作成して配線を検査しています…" : "変更案を作成して配線を検査しています…");
    try {
      const reply = await api("design-graph", {
        messages, draft: session.draft?.draft ?? null, program: session.program, labels: session.labels,
      });
      session.messages = [...messages, {role: "assistant", content: reply.message}];
      session.input = "";
      if (reply.graph) session.draft = reply;
      if (this.session === session) {
        this.input.value = "";
        this.renderDraft();
        this.status("");
      }
    } catch (error) {
      if (this.session === session) this.status(error.message, true);
    } finally {
      this.busy = false;
      this.updateControls();
      this.renderMessages();
    }
  }

  renderDraft() {
    const session = this.session, draft = session?.draft;
    const editing = this.target.value === "edit";
    const canvas = editing && !draft ? doc.graphs[current] : null;
    const graph = draft?.graph ?? canvas;
    const changes = draft?.changes;
    const original = editing ? session?.program?.graphs[session.key] : null;
    const preview = $("designPreview");
    const phase = canvas ? "現在のキャンバス" : (editing ? "変更案" : "下書き") + " · 配線検査済み";
    $("designName").textContent = graph?.title ?? (editing ? graphName(current) : "新しいグラフ");
    $("designTypes").textContent = graph ? `${graph.in} → ${graph.out} · ${phase}` : "";
    preview.setAttribute("aria-label", canvas ? "現在のグラフのプレビュー" : "下書きのプレビュー");
    $("designApply").textContent = editing ? "変更を反映" : "キャンバスに反映";
    const summary = $("designChanges");
    summary.hidden = !changes;
    summary.replaceChildren();
    if (changes) {
      summary.append(el("p", `追加 ${changes.added.length} · 変更 ${changes.changed.length} · 削除 ${changes.removed.length}`));
      const metadata = [changes.title && "グラフ名", changes.entry && "開始点"].filter(Boolean);
      if (metadata.length) summary.append(el("p", metadata.join("・") + "を変更"));
      if (changes.removed.length) summary.append(el("p", "削除 · " + changes.removed.map(id => session.labels[id] ?? id).join("、")));
    }
    $("designCardSettings").hidden = true;
    $("designCardSettings").open = false;
    const board = $("designBoard");
    board.replaceChildren();
    board.style.width = board.style.height = "";
    if (!graph || !Object.keys(graph.nodes).length) {
      const empty = el("p", graph ? "このグラフにカードがありません。" :
        "チャットに指示を送ると、ここに配線の下書きが表示されます。");
      empty.className = "design-empty";
      board.append(empty);
      return;
    }

    const entries = Object.entries(graph.nodes);
    const width = 170, height = 64, rowGap = 122;
    let positions;
    if (canvas) {
      const visible = new Map([...$("nodes").children].map(card => [card.dataset.node, [card.offsetLeft, card.offsetTop]]));
      const points = entries.map(([id, node], index) =>
        visible.get(id) ?? node.xy ?? [32 + (index % 3) * 248, 32 + Math.floor(index / 3) * 168]);
      const left = Math.min(...points.map(point => point[0])), top = Math.min(...points.map(point => point[1]));
      positions = new Map(entries.map(([id], index) => [id, [24 + points[index][0] - left, 20 + points[index][1] - top]]));
    } else {
      const xy = draft.positions ?? Object.fromEntries(entries.map(([id, node]) => [id, node.xy]));
      const columns = [...new Set(Object.values(xy).map(point => point[1]))].sort((a,b)=>a-b);
      const rows = [...new Set(Object.values(xy).map(point => point[0]))].sort((a,b)=>a-b);
      positions = new Map(entries.map(([id]) => [
        id, [24 + columns.indexOf(xy[id][1]) * 210, 20 + rows.indexOf(xy[id][0]) * rowGap],
      ]));
    }
    const boardWidth = width + 48 + Math.max(...[...positions.values()].map(point => point[0]));
    board.style.width = boardWidth + "px";
    board.style.height = (height + 28 + Math.max(...[...positions.values()].map(point => point[1]))) + "px";
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.classList.add("design-wires");
    svg.setAttribute("aria-hidden","true");
    const arrow = document.createElementNS(svg.namespaceURI, "marker");
    arrow.id = "designArrow";
    for (const [key, value] of Object.entries({viewBox:"0 0 8 8", markerWidth:"5", markerHeight:"5",
      refX:"8", refY:"4", orient:"auto"})) arrow.setAttribute(key, value);
    const tip = document.createElementNS(svg.namespaceURI, "path");
    tip.setAttribute("d", "M 0 0 L 8 4 L 0 8 Z");
    arrow.append(tip);
    svg.append(arrow);
    board.append(svg);
    let outerLane = 0;
    for (const [id, node] of entries) {
      const [x, y] = positions.get(id);
      const definition = canvas ? nodeDefinition(node) : definitionFromInstruction(node, graph);
      const {input, outputs} = resolveDefinition(definition);
      const name = canvas ? definition.name : session.labels[id] ?? definition.name;
      const kind = changes?.added.includes(id) ? "added" : changes?.changed.includes(id) ? "changed" : "";
      const card = btn(name, () => {
        $("designCardName").textContent = name;
        $("designCardContent").textContent = JSON.stringify({
          入力: input, 出力: outputs, 接続先: node.edges,
          設定: node.agent_settings ?? definition.interpretation.settings ?? definition.interpretation.rules,
          パラメータ接続: node.parameter_bindings,
        }, null, 2);
        $("designCardSettings").hidden = false;
        $("designCardSettings").open = true;
      }, "design-node " + kind);
      const mark = kind === "added" ? "追加 · " : kind === "changed" ? "変更 · " : "";
      card.append(el("small", mark + (id === graph.entry ? "開始点" : input)));
      card.style.left = x + "px";
      card.style.top = y + "px";
      card.style.width = width + "px";
      card.style.height = height + "px";
      board.append(card);
      const edges = Object.entries(node.edges ?? {}).filter(([, target]) => positions.has(target));
      edges.forEach(([port, target], index) => {
        const [tx, ty] = positions.get(target);
        const path = document.createElementNS(svg.namespaceURI, "path");
        if (canvas) {
          const startX = x + width, startY = y + height * (index + 1) / (edges.length + 1), endY = ty + height / 2;
          const bend = Math.max(30, Math.abs(tx - startX) * .45);
          path.setAttribute("d", `M ${startX} ${startY} C ${startX + bend} ${startY} ${tx - bend} ${endY} ${tx} ${endY}`);
        } else {
          const fromX = x + width * (index + 1) / (edges.length + 1), fromY = y + height;
          const toX = tx + width / 2, toY = ty;
          if (toY === y + rowGap) {
            path.setAttribute("d", `M ${fromX} ${fromY} C ${fromX} ${fromY + 25} ${toX} ${toY - 25} ${toX} ${toY}`);
          } else {
            const side = boardWidth - 12 - outerLane++ % 4 * 7, below = fromY + 22, above = toY - 14;
            path.setAttribute("d", `M ${fromX} ${fromY} C ${fromX} ${below} ${side} ${fromY} ${side} ${below}
              L ${side} ${above} C ${side} ${above - 4} ${toX} ${above} ${toX} ${toY}`);
          }
        }
        path.setAttribute("marker-end", "url(#designArrow)");
        if (original && original.nodes[id]?.edges?.[port] !== target) path.classList.add("design-edited-wire");
        svg.append(path);
        if (Object.keys(outputs).length > 1) {
          const label = document.createElementNS(svg.namespaceURI, "text");
          label.setAttribute("x", canvas ? x + width + 14 : x + width * (index + 1) / (edges.length + 1));
          label.setAttribute("y", canvas ? y + height * (index + 1) / (edges.length + 1) - 5 : y + height + 18);
          label.textContent = {true_result:"一致", false_result:"不一致", valid:"形式が有効", invalid:"形式違反"}[port] ?? port;
          svg.append(label);
        }
      });
    }
    preview.scrollTo(0, 0);
  }

  apply() {
    const session = this.session;
    if (this.busy || !session?.draft) return;
    const graph = structuredClone(session.draft.graph), editing = session.key !== null;
    let key = session.key;
    try {
      if (editing) {
        if (JSON.stringify(runtimeDocument({entryGraph: key})) !== session.revision) {
          throw Error("キャンバスで対象グラフが変更されました。開き直して最新の状態から編集してください");
        }
        this.applyEdit(key, graph, session.draft.changes, session.program.graphs[key]);
      } else {
        key = "ai_graph";
        for (let index = 2; Object.hasOwn(doc.graphs, key) || Object.hasOwn(meta.ops, key); index++) key = "ai_graph_" + index;
        loadDefinitions([graph]);
        doc.graphs[key] = graph;
      }
    } catch (error) {
      this.status(error.message, true);
      return;
    }
    this.dialog.close();
    this.sessions.delete(session.key);
    this.session = null;
    this.input.value = "";
    this.status("");
    this.renderMessages();
    this.renderDraft();
    this.updateControls();
    changeGraph(key);
    fitCanvas();
    $("view").focus({preventScroll:true});
    say((editing ? "グラフの変更を反映しました。" : "グラフを追加しました。") + "保存するとプロジェクトに記録されます");
  }

  applyEdit(key, graph, changes, original) {
    const nodes = {...doc.graphs[key].nodes};
    const imports = {};
    for (const id of [...changes.added, ...changes.changed]) {
      const node = graph.nodes[id], previous = nodes[id];
      if (previous) {
        node.definition = previous.definition;
        if (previous.row_processing) node.row_processing = previous.row_processing;
        if (previous.parameter_overrides) node.parameter_overrides = previous.parameter_overrides;
        if (node.ref === "@component" && JSON.stringify(node.settings) !== JSON.stringify(original.nodes[id].settings)) {
          node.parameter_overrides = node.settings;
        }
      }
      imports[id] = node;
    }
    loadDefinitions([{...graph, nodes: imports}]);
    for (const id of changes.removed) delete nodes[id];
    doc.graphs[key] = {...graph, nodes: {...nodes, ...imports}};
  }
}
