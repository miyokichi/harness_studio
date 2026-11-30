"use strict";
const $ = id => document.getElementById(id);
const el = (tag, text) => Object.assign(document.createElement(tag), {textContent: text ?? ""});
let meta, doc, current = "harness", selected = "bind", armed = null, latest = null;
let contextOrigin = null;
const g = () => doc.graphs[current];
const chatEditor = location.search === "?chat";
const friendly = {chat:"チャット", little_agent:"little-agent", AgentPrepare:"プロンプトを組み立てる",
  AgentStart:"モデル実行・原文表示の分岐", AgentModel:"モデルを1回呼ぶ", AgentReply:"回答・ツール要求の分岐",
  AgentTool:"ツールを1件実行", AfterTool:"ツール実行後の分岐", decline_tools:"ツール要求を断って終了",
  ReadAttachment:"添付ファイルを読む", LittleAgent:"little-agent 呼び出し（旧形式）","@plan":"入力された手順を適用",apply_plan:"手順を値で受け取る",harness:"ハーネス", work:"レイアウト検証", fixed_policy:"規則で判断", ask_policy:"人に確認",
  model_policy:"モデルで判断", fallback_policy:"モデル → 人に確認", generate:"モデル呼出", with_memory:"記憶を参照して判断",
  layout:"高さと項目を検証", split:"ページ分割", fixed:"規則で修復を選択", parse:"モデル応答を検査",
  route:"修復方法を振り分け", accept:"結果を受理", stop:"理由を返す", bad_model:"形式違反を報告",
  reject:"停止を選択", prompt:"入力を整形", remembered_prompt:"事例を入力に追加",
  Judge:"修復方法を要求", Human:"人間に質問", Model:"モデルに質問", Recall:"事例を検索",
  Retain:"結果を記憶", Lean:"Lean で検証", Review:"検証結果で分岐", Parsed:"応答形式で分岐", Action:"修復方法で分岐"};
const nameOf = x => friendly[x] || x;
const say = (msg, error=false) => { $("status").textContent=msg; $("status").className=error?"err":""; };
async function api(path, data) {
  const res=await fetch("/api/"+path+(chatEditor && ["init","save","check"].includes(path)?"?chat":""), data===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
  const result=await res.json(); if(!res.ok) throw Error(result.error); return result;
}
function btn(text, fn, cls="") {
  const b=el("button", text); b.type="button"; b.className=cls;
  b.onclick=async e=>{try {await fn(e);}catch(err){say(err.message,true);}}; return b;
}
function select(items, value, change) {
  const s=el("select");
  for(const x of items){const o=el("option", nameOf(x));o.value=x;s.append(o);}
  s.value=value;s.onchange=()=>change(s.value); return s;
}
function field(parent, title, control){const l=el("label",title);control.setAttribute("aria-label", title);l.append(control);parent.append(l);}
function showProperties(section, focus=false){
  const popup = $("properties");
  popup.hidden = false;
  $("toggleProperties").setAttribute("aria-expanded", "true");
  if(section){
    for(const button of popup.querySelectorAll("[data-properties]")){
      const active = button.dataset.properties === section;
      button.setAttribute("aria-pressed", String(active));
      $(button.dataset.properties).hidden = !active;
    }
    $("propertiesBody").scrollTop = 0;
  }
  if(focus)popup.querySelector('[aria-pressed="true"]').focus({preventScroll:true});
}
function hideProperties(){
  const popup = $("properties"), restoreFocus = popup.contains(document.activeElement);
  popup.hidden = true;
  $("toggleProperties").setAttribute("aria-expanded", "false");
  if(restoreFocus)$("toggleProperties").focus();
}
function agentSettings(panel){
  const options=doc.agent;
  panel.append(el("h2","little-agent の共通設定"));
  const prompt=el("textarea");prompt.rows=4;prompt.value=options.instructions;
  prompt.oninput=()=>{options.instructions=prompt.value;};
  field(panel,"モデルへの追加指示",prompt);
  const limit=el("input");limit.type="number";limit.min="1";limit.max="32";limit.value=options.max_steps;
  limit.oninput=()=>{options.max_steps=limit.valueAsNumber;};
  field(panel,"1ターンのモデル呼び出し上限",limit);
  for(const tool of meta.agent_tools){
    const enabled=el("input");enabled.type="checkbox";enabled.checked=options.tools.includes(tool);
    enabled.onchange=()=>{options.tools=enabled.checked?[...options.tools,tool]:options.tools.filter(t=>t!==tool);};
    field(panel,tool+" を許可",enabled);
  }
  const cliTools=el("textarea");
  cliTools.rows=3;
  cliTools.placeholder="ツール名を1行ずつ入力";
  cliTools.value=(options.cli_tools ?? []).join("\n");
  cliTools.oninput=()=>{options.cli_tools=cliTools.value.split(/\r?\n/).map(name=>name.trim()).filter(Boolean);};
  field(panel,"CLI で許可する追加ツール",cliTools);
}
function definitionFromInstruction(node, graph) {
  const ref = node.ref;
  let interpretation, name = nameOf(ref);
  switch(node.op){
    case "Return":
      interpretation = {source:"exit", input:graph.out};
      name = "グラフの出力 · " + graph.out;
      break;
    case "Case": interpretation = {source:"tags", target:ref}; break;
    case "Perform": interpretation = {source:"request", target:ref}; break;
    case "Handle":
      interpretation = {source:"graph", target:ref, effect:node.effect, handler:node.handler};
      name = nameOf(ref) + " · " + nameOf(node.handler);
      break;
    case "Apply":
      if(ref==="@plan")interpretation={source:"plan", input:node.arg, output:node.result, needs:node.needs ?? []};
      else interpretation={source:Object.hasOwn(meta.ops,ref)?"function":"graph", target:ref};
      break;
    default: throw Error("読み込めないノードがあります。"+node.op);
  }
  const output = node.keep ? "withInput" : "value";
  return {name: name+(node.keep?"（入力付き）":""), interpretation, output};
}
function resolveDefinition(definition) {
  const i = definition.interpretation;
  let instruction, input, output;
  switch(i.source){
    case "exit": return {instruction:{op:"Return"}, input:i.input, outputs:{}};
    case "tags": return {instruction:{op:"Case",ref:i.target}, input:i.target, outputs:meta.sums[i.target]};
    case "function":
      instruction={op:"Apply",ref:i.target};
      [input,output]=meta.ops[i.target];
      break;
    case "request":
      instruction={op:"Perform",ref:i.target};
      [input,output]=meta.effects[i.target];
      break;
    case "graph":
      instruction=i.effect?{op:"Handle",ref:i.target,effect:i.effect,handler:i.handler}:{op:"Apply",ref:i.target};
      input=doc.graphs[i.target].in;output=doc.graphs[i.target].out;
      break;
    case "plan":
      instruction={op:"Apply",ref:"@plan",arg:i.input,result:i.output,needs:i.needs};
      input=`Plan<${i.input},${i.output}>*${i.input}`;output=i.output;
      break;
  }
  if(definition.output==="withInput"){
    instruction.keep=true;
    output=(input.includes("*")?"("+input+")":input)+"*"+output;
  }
  return {instruction,input,outputs:{next:output}};
}
function addDefinition(definition){
  const id="d"+crypto.randomUUID();
  doc.node_definitions[id]=definition;
  return id;
}
function loadDefinitions(){
  doc.node_definitions ??= {};
  const existing=new Map(Object.entries(doc.node_definitions).map(([id,d])=>[JSON.stringify(d),id]));
  for(const graph of Object.values(doc.graphs)){
    for(const [id,node] of Object.entries(graph.nodes)){
      const saved=doc.node_definitions[node.definition];
      const imported=definitionFromInstruction(node,graph);
      const fields=Object.entries(imported.interpretation);
      if(saved && saved.output===imported.output &&
         fields.every(([key,value])=>JSON.stringify(saved.interpretation[key])===JSON.stringify(value)) &&
         Object.keys(saved.interpretation).length===fields.length){
        graph.nodes[id]={definition:node.definition,edges:node.edges,xy:node.xy};
        continue;
      }
      const key=JSON.stringify(imported);
      if(!existing.has(key))existing.set(key,addDefinition(imported));
      graph.nodes[id]={definition:existing.get(key),edges:node.edges,xy:node.xy};
    }
  }
}
function runtimeDocument(forSave=false){
  const {node_definitions,...program}=doc;
  const graphs=Object.create(null);
  for(const [name,graph] of Object.entries(doc.graphs)){
    const nodes=Object.create(null);
    for(const [id,node] of Object.entries(graph.nodes)){
      const {instruction,input}=resolveDefinition(node_definitions[node.definition]);
      if(instruction.op==="Return" && input!==graph.out){
        throw Error(name+"/"+id+" の出力には "+graph.out+" 型が必要です");
      }
      nodes[id]={...instruction,edges:node.edges,xy:node.xy};
      if(forSave)nodes[id].definition=node.definition;
    }
    graphs[name]={...graph,nodes};
  }
  return forSave?{...program,graphs,node_definitions}:{...program,graphs};
}
function sig(node) {
  const {input,outputs}=resolveDefinition(doc.node_definitions[node.definition]);
  return [input,outputs];
}
function changeGraph(k,id){current=k;selected=id??doc.graphs[k].entry;armed=null;draw();$("view").scrollTo(0,0);}
function selectNode(card){
  if(selected===card.dataset.node)return;
  selected=card.dataset.node;
  $("nodes").querySelector(".card.sel")?.classList.remove("sel");
  card.classList.add("sel");
  inspect();
}
function openSubgraph(name){
  hideProperties();
  changeGraph(name);
  $("view").focus({preventScroll:true});
}
function setStartNode(){
  g().entry=selected;
  draw();
}
function removeNode(){
  const graph=g();
  delete graph.nodes[selected];
  for(const node of Object.values(graph.nodes)){
    for(const [port, target] of Object.entries(node.edges)){
      if(target===selected)delete node.edges[port];
    }
  }
  if(graph.entry===selected)graph.entry=Object.keys(graph.nodes)[0]||"";
  selected=graph.entry;armed=null;draw();
}
function hideContextMenu(restoreFocus=false){
  $("contextMenu").hidden=true;
  if(restoreFocus)contextOrigin?.focus({preventScroll:true});
  contextOrigin=null;
}
function openContextMenu(target, x, y){
  const menu=$("contextMenu"), card=target.closest(".card");
  contextOrigin=card?.querySelector(".head") || $("view");
  menu.replaceChildren();
  menu.setAttribute("aria-label",card?"ノードの操作":"キャンバスの操作");
  function item(label, action, style){
    const button=btn(label,()=>{
      hideContextMenu(true);
      action();
    },style);
    button.setAttribute("role","menuitem");
    button.tabIndex=-1;
    menu.append(button);
  }
  if(card){
    selectNode(card);
    const node=g().nodes[selected];
    const i=doc.node_definitions[node.definition].interpretation;
    item("ノード設定",()=>showProperties("inspector",true));
    item("定義を編集",()=>definitionDialog(node.definition));
    if(i.source==="graph")item("サブグラフを開く",()=>openSubgraph(i.target));
    if(i.handler)item("ハンドラを開く",()=>openSubgraph(i.handler));
    item("開始点にする",setStartNode);
    item("削除",removeNode,"danger");
  }else{
    item("ノードを追加",()=>dialog(false));
    item("実行設定",()=>showProperties("executionSettings",true));
    item("実行結果",()=>showProperties("result",true));
  }
  menu.style.left=menu.style.top="0px";
  menu.hidden=false;
  const viewport=document.documentElement, anchor=contextOrigin.getBoundingClientRect();
  const left=Math.min(x??anchor.left,viewport.clientWidth-menu.offsetWidth-8);
  const top=Math.min(y??anchor.bottom,viewport.clientHeight-menu.offsetHeight-8);
  menu.style.left=Math.max(8,left)+"px";
  menu.style.top=Math.max(8,top)+"px";
  menu.firstElementChild.focus({preventScroll:true});
}
function draw() {
  hideContextMenu();
  const graph=g(), nodes=graph.nodes;
  $("graphs").replaceChildren(...Object.keys(doc.graphs).map(k=>btn(nameOf(k),()=>changeGraph(k),k===current?"active":"")));
  $("nodeDefinitions").replaceChildren(...definitionIds().map(id=>btn(doc.node_definitions[id].name,()=>definitionDialog(id))));
  $("title").textContent=nameOf(current);$("sig").textContent=graph.in+" → "+graph.out;
  const main=select(Object.keys(doc.graphs),doc.main,x=>{doc.main=x;say("開始グラフを変更");});
  main.id="mainGraph";$("mainGraph").replaceWith(main);
  const area=$("nodes");area.replaceChildren();
  let maxX=500,maxY=300;
  Object.entries(nodes).forEach(([id,n],index)=>{
    const pos=n.xy || [32+(index%3)*248,32+Math.floor(index/3)*168];
    maxX=Math.max(maxX,pos[0]+230);maxY=Math.max(maxY,pos[1]+160);
    const card=el("article");card.className="card"+(id===selected?" sel":"");
    card.dataset.node=id;card.style.left=pos[0]+"px";card.style.top=pos[1]+"px";
    const definition=doc.node_definitions[n.definition], interpretation=definition.interpretation;
    const head=btn(definition.name,e=>{if(e.detail===0)openContextMenu(head);},"head");
    head.setAttribute("aria-haspopup","menu");
    head.setAttribute("aria-controls","contextMenu");
    if(id===graph.entry)head.append(el("small","開始点"));
    head.ondblclick=()=>{if(interpretation.source==="graph")openSubgraph(interpretation.target);};
    head.onpointerdown=e=>{
      if(e.button!==0)return;
      e.preventDefault();head.focus({preventScroll:true});selectNode(card);
      const [startLeft, startTop] = n.xy ?? pos;
      const x=e.clientX,y=e.clientY;head.setPointerCapture(e.pointerId);
      let dragged=false;
      head.onpointermove=ev=>{
        if(!dragged && Math.hypot(ev.clientX-x,ev.clientY-y)<4)return;
        dragged=true;n.xy=[Math.max(4,startLeft+ev.clientX-x),Math.max(4,startTop+ev.clientY-y)];
        card.style.left=n.xy[0]+"px";card.style.top=n.xy[1]+"px";wires();};
      head.onlostpointercapture=()=>{
        head.onpointermove=null;
        if(dragged){
          maxX=Math.max(maxX,n.xy[0]+230);
          maxY=Math.max(maxY,n.xy[1]+160);
          $("board").style.width=maxX+"px";
          $("board").style.height=maxY+"px";
        }
      };
    };
    const [input,outputs]=sig(n), ports=el("div");ports.className="ports";
    const pin=btn(input,()=>{
      if(!armed){selectNode(card);return;}
      const [source,key]=armed, expected=sig(nodes[source])[1][key];
      if(expected!==input){say(expected+" → "+input+" は接続できません",true);return;}
      nodes[source].edges[key]=id;armed=null;draw();say("接続しました");
    },"port in");pin.dataset.input=id;ports.append(pin);
    const outs=el("div");outs.className="outs";
    for(const [key,type] of Object.entries(outputs)){
      const port=btn(key==="next"?type:key,()=>{armed=armed?.[0]===id&&armed[1]===key?null:[id,key];draw();},"port out");
      port.dataset.output=id;port.dataset.key=key;port.title=type;
      if(armed?.[0]===id&&armed[1]===key)port.classList.add("armed");
      outs.append(port);
    }
    ports.append(outs);card.append(head,ports);area.append(card);
  });
  $("board").style.width=maxX+"px";$("board").style.height=maxY+"px";
  $("hint").textContent=armed?"接続先の入力端子をクリック · Esc で取消":"右クリックで操作 ／ 見出しをドラッグして移動 ／ 出力端子 → 入力端子で接続";
  wires();
  inspect();
}
function wires(){
  const svg=$("wires"),base=$("board").getBoundingClientRect();svg.replaceChildren();
  const inputs=new Map([...document.querySelectorAll("[data-input]")].map(e=>[e.dataset.input,e]));
  for(const o of document.querySelectorAll("[data-output]")){
    const n=g().nodes[o.dataset.output], pin=inputs.get(n.edges[o.dataset.key]);if(!pin)continue;
    const a=o.getBoundingClientRect(),b=pin.getBoundingClientRect();
    const x=a.right-base.left-8,y=a.top-base.top+a.height/2,X=b.left-base.left+8,Y=b.top-base.top+b.height/2;
    const path=document.createElementNS("http://www.w3.org/2000/svg","path"),bend=Math.max(48,Math.abs(X-x)*.48);
    path.setAttribute("d",`M ${x} ${y} C ${x+bend} ${y}, ${X-bend} ${Y}, ${X} ${Y}`);
    path.setAttribute("fill","none");path.setAttribute("stroke","#77ab9e");path.setAttribute("stroke-width","2");svg.append(path);
  }
}
function definitionIds(){
  return Object.keys(doc.node_definitions).sort((a,b)=>
    doc.node_definitions[a].name.localeCompare(doc.node_definitions[b].name,"ja"));
}
function compatibleDefinitions(){
  return definitionIds().filter(id=>{
    const i=doc.node_definitions[id].interpretation;
    return i.source!=="exit" || i.input===g().out;
  });
}
function definitionPicker(ids, id, change){
  const picker=select(ids,id,change);
  for(const option of picker.options)option.textContent=doc.node_definitions[option.value].name;
  return picker;
}
function retainCompatibleWires(graph){
  for(const node of Object.values(graph.nodes)){
    const outputs=sig(node)[1];
    for(const [port,target] of Object.entries(node.edges)){
      if(!Object.hasOwn(outputs,port) || !graph.nodes[target] ||
         outputs[port]!==sig(graph.nodes[target])[0]){
        delete node.edges[port];
      }
    }
  }
}
function inspect(){
  const panel=$("inspector"),n=g().nodes[selected];
  panel.replaceChildren();
  if(!n){panel.textContent="ノードを選択";return;}
  const definition=doc.node_definitions[n.definition];
  const i=definition.interpretation;
  const [input,outputs]=sig(n);
  field(panel,"ノード定義",definitionPicker(compatibleDefinitions(),n.definition,id=>{
    n.definition=id;
    armed=null;
    retainCompatibleWires(g());
    draw();
  }));
  panel.append(btn("定義を編集",()=>definitionDialog(n.definition)));
  panel.append(el("p","入力 "+input));
  if(i.source==="exit")panel.append(el("p","出力 "+input+"（グラフの結果）"));
  if(chatEditor && i.source==="request" && i.target==="AgentPrepare")agentSettings(panel);
  if(i.source==="graph")panel.append(btn("サブグラフを開く",()=>openSubgraph(i.target)));
  if(i.handler)panel.append(btn("ハンドラを開く",()=>openSubgraph(i.handler)));
  for(const [port,type] of Object.entries(outputs)){
    const ids=Object.keys(g().nodes).filter(k=>sig(g().nodes[k])[0]===type);
    field(panel,"出力 "+(port==="next"?type:port+" · "+type),
      select(["",...ids],n.edges[port]||"",target=>{
        if(target)n.edges[port]=target;else delete n.edges[port];
        draw();
      }));
  }
  const actions=el("div");actions.className="actions";
  actions.append(btn("開始点にする",setStartNode),btn("削除",removeNode));panel.append(actions);
}
function creator(title, action){
  const box=$("creator"),area=$("fields");
  area.replaceChildren();
  $("dialogTitle").textContent=title;
  $("creatorError").textContent="";
  $("create").textContent=action;
  return {area, show(make){
    $("create").onclick=event=>{
      event.preventDefault();
      try{make();box.close();}catch(error){$("creatorError").textContent=error.message;}
    };
    box.showModal();
  }};
}
function interpretationPicker(value, change){
  const picker=el("select"), choices=[];
  function group(label, source, targets){
    const set=el("optgroup");set.label=label;
    for(const [target,title] of targets){
      const option=el("option",title);
      option.value=String(choices.length);
      if(source===value.source && target===value.target)option.selected=true;
      choices.push({source,target});
      set.append(option);
    }
    picker.append(set);
  }
  const choicesFor=keys=>keys.map(key=>[key,nameOf(key)]);
  group("登録関数","function",choicesFor(Object.keys(meta.ops)));
  group("要求","request",choicesFor(Object.keys(meta.effects)));
  group("サブグラフ","graph",choicesFor(Object.keys(doc.graphs)));
  group("タグ付きの値","tags",choicesFor(Object.keys(meta.sums)));
  group("手順","plan",[[undefined,"入力された手順を実行"]]);
  group("グラフの出力","exit",[[undefined,"グラフの結果として返す"]]);
  picker.onchange=()=>change(choices[Number(picker.value)]);
  return picker;
}
function definitionDialog(id){
  const original=doc.node_definitions[id];
  const draft=original?structuredClone(original):{
    name:"",interpretation:{source:"function",target:Object.keys(meta.ops)[0]},output:"value"
  };
  const {area,show}=creator(original?"ノード定義を編集":"ノード定義を作成",original?"更新":"作成");
  const name=el("input");name.value=draft.name;
  field(area,"定義名",name);
  const input=el("fieldset"), behavior=el("fieldset"), output=el("fieldset");
  area.append(input,behavior,output);
  function refresh(){
    const i=draft.interpretation;
    input.replaceChildren(el("legend","入力"));
    behavior.replaceChildren(el("legend","解釈"));
    output.replaceChildren(el("legend","出力"));
    const signature=resolveDefinition(draft);
    if(i.source==="plan"){
      field(input,"手順が受け取る型",select(meta.types,i.input,type=>{i.input=type;refresh();}));
      field(output,"手順が返す型",select(meta.types,i.output,type=>{i.output=type;refresh();}));
    }else if(i.source==="exit"){
      const types=[...new Set([...meta.types,...Object.values(doc.graphs).map(graph=>graph.out)])];
      field(input,"入力型",select(types,i.input,type=>{i.input=type;refresh();}));
    }
    input.append(el("p",signature.input));
    field(behavior,"処理",interpretationPicker(i,value=>{
      draft.interpretation=value;
      draft.output="value";
      if(value.source==="plan")Object.assign(value,{input:meta.types[0],output:meta.types[0],needs:[]});
      if(value.source==="exit")value.input=g().out;
      refresh();
    }));
    if(i.source==="graph"){
      field(behavior,"処理を委ねる要求",select(["",...Object.keys(meta.effects)],i.effect||"",effect=>{
        if(effect){i.effect=effect;delete i.handler;}
        else{delete i.effect;delete i.handler;}
        refresh();
      }));
      if(i.effect){
        const [a,b]=meta.effects[i.effect];
        const handlers=Object.keys(doc.graphs).filter(key=>doc.graphs[key].in===a && doc.graphs[key].out===b);
        if(!handlers.includes(i.handler))i.handler=handlers[0];
        field(behavior,"ハンドラ",select(["",...handlers],i.handler||"",handler=>{i.handler=handler;}));
      }
    }
    if(i.source==="plan"){
      const needs=select(Object.keys(meta.effects),"",()=>{});
      needs.multiple=true;
      needs.size=4;
      for(const option of needs.options)option.selected=i.needs.includes(option.value);
      needs.onchange=()=>{i.needs=[...needs.selectedOptions].map(option=>option.value);};
      field(behavior,"呼び出し元が処理する要求",needs);
    }
    if(i.source==="tags"){
      for(const [tag,type] of Object.entries(signature.outputs))output.append(el("p",tag+" · "+type));
    }else if(i.source==="exit"){
      output.append(el("p",signature.input+"（グラフの結果）"));
    }else{
      output.append(el("p",signature.outputs.next));
      const keep=el("input");keep.type="checkbox";keep.checked=draft.output==="withInput";
      keep.onchange=()=>{draft.output=keep.checked?"withInput":"value";refresh();};
      field(output,"出力に入力値を添える",keep);
    }
  }
  refresh();
  if(original)area.append(el("p","更新は、この定義を使うすべてのノードに反映されます。"));
  show(()=>{
    draft.name=name.value.trim();
    if(!draft.name)throw Error("定義名を入力してください");
    const i=draft.interpretation;
    if(i.effect && !i.handler)throw Error("要求を処理するハンドラを選んでください");
    if(original){
      const graphs=Object.values(doc.graphs).filter(graph=>Object.values(graph.nodes).some(node=>node.definition===id));
      if(i.source==="exit" && graphs.some(graph=>graph.out!==i.input))throw Error("配置先のグラフの出力型と一致させてください");
      doc.node_definitions[id]=draft;
      for(const graph of graphs)retainCompatibleWires(graph);
      armed=null;
    }else{
      addDefinition(draft);
    }
    draw();
    say(original?"ノード定義を更新しました":"「＋ ノード」から新しい定義を配置できます");
  });
}
function dialog(isGraph){
  const {area,show}=creator(isGraph?"グラフを追加":"ノードを追加","追加");
  if(isGraph){
    const id=el("input");id.placeholder="例 review_policy";field(area,"グラフID",id);
    const a=select(meta.types,"Draft",()=>{}),b=select(meta.types,"Decision",()=>{});
    field(area,"入力型",a);field(area,"出力型",b);
    show(()=>{
      const key=id.value.trim();
      if(!/^[A-Za-z][A-Za-z0-9_]*$/.test(key)||key in doc.graphs||key in meta.ops)throw Error("未使用の英数字IDを指定してください");
      const exit=definitionIds().find(id=>{
        const i=doc.node_definitions[id].interpretation;
        return i.source==="exit" && i.input===b.value;
      }) ?? addDefinition(definitionFromInstruction({op:"Return"},{out:b.value}));
      doc.graphs[key]={in:a.value,out:b.value,entry:"end",nodes:{end:{definition:exit,edges:{}}}};
      changeGraph(key);
    });
  }else{
    const ids=compatibleDefinitions(), picker=definitionPicker(ids,ids[0],()=>{});
    if(!ids.length)throw Error("配置できるノード定義を作成してください");
    field(area,"ノード定義",picker);
    show(()=>{
      const key="n"+crypto.randomUUID().slice(0,7);
      g().nodes[key]={definition:picker.value,edges:{},xy:[$("view").scrollLeft+45,$("view").scrollTop+110]};
      selected=key;draw();
      showProperties("inspector");
    });
  }
}
async function refreshHistory(){const rows=await api("runs");$("history").replaceChildren(...rows.map(r=>btn(r.id.slice(0,7)+" · "+r.status,async()=>result(await api("run/"+r.id)))));}
async function exportGraph(){
  try{
    const graph=await api("export-graph",{doc:runtimeDocument()});
    const json=JSON.stringify(graph,null,2)+"\n";
    const url=URL.createObjectURL(new Blob([json],{type:"application/json"}));
    const link=el("a");
    link.href=url;link.download="little-agent.graph.json";link.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
    say("little-agent.graph.json を書き出しました");
  }catch(error){say(error.message,true);}
}
function result(r){
  latest=r;const area=$("result"),s=r.state;area.replaceChildren(el("small",r.id.slice(0,8)+" · "+r.revision.slice(0,8)));
  if(s.status==="waiting"&&s.pending.op==="Human"){
    area.append(el("h3","回答待ち"),el("pre",JSON.stringify(s.pending.input,null,1)));
    for(const a of meta.choices)area.append(btn(a,async()=>{result(await api("resume",{id:r.id,step:s.pending.step,answer:a}));await refreshHistory();}));
  }else if(s.status==="done"){
    area.append(el("strong","完了"));
    if(r.settings.chat_turn){
      const link=el("a","この会話を続ける");link.href="/?turn="+encodeURIComponent(r.id);
      area.append(el("p"),link);
    }
    if(s.value?.tag==="accepted"){const d=s.value.value;d.pages.forEach((p,i)=>{const card=el("div");card.className="resultPage";
      card.append(el("small","PAGE "+(i+1)),el("div",p.map(j=>d.titles[j]).join(" ／ ")));area.append(card);});
      area.append(btn("PPTXを保存",async()=>{
        const response=await fetch("/exports/"+r.id+".pptx");
        if(!response.ok)throw Error((await response.json()).error);
        const url=URL.createObjectURL(await response.blob()),a=el("a");a.href=url;a.download="slides.pptx";a.click();
        setTimeout(()=>URL.revokeObjectURL(url),1000);
      }));}
    else area.append(el("pre",JSON.stringify(s.value,null,2)));
    area.append(btn("記録を再生",async()=>{const a=await api("replay",{id:r.id});say(a.steps+" ステップの再生が一致");}));
  }else {
    area.append(el("p",s.error||s.status));
    if(s.pending && s.pending.op !== "Human")area.append(btn("同じ要求IDで再送",async()=>{
      result(await api("retry",{id:r.id,step:s.pending.step}));await refreshHistory();}));
  }
  const trace=el("details");trace.append(el("summary","実行トレース"),el("pre",s.trace.map(x=>x.join(" / ")).join("\n")),
    el("pre",JSON.stringify(s.events,null,2)));area.append(trace);
  showProperties("result");
}
async function init(){
  meta=await api("init");doc=meta.doc;current=doc.main;
  if(chatEditor && location.hash==="#agent"){
    const found=Object.entries(doc.graphs).find(([,graph])=>Object.values(graph.nodes).some(n=>n.op==="Perform" && n.ref==="AgentPrepare"));
    if(found)current=found[0];
  }
  loadDefinitions();
  selected=g().entry;
  if(chatEditor){
    $("exportGraph").hidden=false;
    $("exportGraph").onclick=exportGraph;
    $("asPlan").hidden=true;
    $("model").replaceChildren(new Option("動作デモ","demo"),new Option("ローカルLLM","local"));
    $("skill").closest("label").hidden=true;
  }
  $("skill").value=meta.skill;$("input").value=JSON.stringify(meta.sample,null,2);
  $("asPlan").onclick=()=>{
    try{
      const source=runtimeDocument(); const input=JSON.parse($("input").value);
      if(source.main==="apply_plan")throw Error("先に手順として渡す開始グラフを選択してください");
      $("input").value=JSON.stringify([source,input]);doc.main="apply_plan";changeGraph("apply_plan");
      say("手順と入力をセットしました");
    }catch(e){say(e.message,true);}
  };
  $("newGraph").onclick=()=>dialog(true);$("add").onclick=()=>dialog(false);
  $("newDefinition").onclick=()=>definitionDialog();
  $("toggleProperties").onclick=()=>{
    if(!$("properties").hidden){hideProperties();return;}
    showProperties(undefined,true);
  };
  $("closeProperties").onclick=hideProperties;
  for(const button of $("properties").querySelectorAll("[data-properties]")){
    button.onclick=()=>showProperties(button.dataset.properties);
  }
  for(const path of ["check","save"])$(path).onclick=async()=>{try{await api(path,{doc:runtimeDocument(path==="save")});say(path==="save"?"保存しました":"配線は有効です");}catch(e){say(e.message,true);}};
  $("run").onclick=async()=>{try{$("run").disabled=true;say("実行中");const r=await api("start",{doc:runtimeDocument(),input:JSON.parse($("input").value),settings:{model:$("model").value,chat_model:$("model").value,skill:$("skill").value}});
    result(r);await refreshHistory();say(r.state.status==="waiting"?"回答待ち":r.state.status==="done"?"実行完了":"実行エラー",r.state.status==="error");}catch(e){say(e.message,true);}finally{$("run").disabled=false;}};
  const view=$("view"), menu=$("contextMenu");
  view.addEventListener("contextmenu",event=>{
    event.preventDefault();
    openContextMenu(event.target,event.clientX,event.clientY);
  });
  view.addEventListener("keydown",event=>{
    if(event.key==="ContextMenu" || (event.shiftKey && event.key==="F10")){
      event.preventDefault();
      openContextMenu(event.target);
    }
  });
  menu.addEventListener("keydown",event=>{
    if(event.key==="Tab"){hideContextMenu(true);return;}
    const items=Array.from(menu.children), index=items.indexOf(document.activeElement);
    let next;
    switch(event.key){
      case "ArrowUp": next=(index+items.length-1)%items.length;break;
      case "ArrowDown": next=(index+1)%items.length;break;
      case "Home": next=0;break;
      case "End": next=items.length-1;break;
      default: return;
    }
    event.preventDefault();
    items[next].focus();
  });
  document.addEventListener("pointerdown",event=>{
    if(!menu.hidden && !menu.contains(event.target))hideContextMenu();
  });
  view.addEventListener("scroll",()=>{if(!menu.hidden)hideContextMenu(true);});
  document.addEventListener("keydown",e=>{
    if(e.key!=="Escape" || $("creator").open)return;
    if(!menu.hidden){e.preventDefault();hideContextMenu(true);}
    else if(armed){armed=null;draw();}
    else if(!$("properties").hidden)hideProperties();
  });
  window.addEventListener("resize",()=>{if(!menu.hidden)hideContextMenu(true);wires();});
  draw();await refreshHistory();
}
init().catch(e=>say(e.message,true));
