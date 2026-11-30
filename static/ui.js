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
  cliTools.value=options.cli_tools.join("\n");
  cliTools.oninput=()=>{options.cli_tools=cliTools.value.split(/\r?\n/).map(name=>name.trim()).filter(Boolean);};
  field(panel,"CLI で許可する追加ツール",cliTools);
}
function sig(n) {
  const r=n.ref;
  if(n.op==="Return")return [g().out,{}];
  if(n.op==="Case")return [r,meta.sums[r]];
  const pair=r==="@plan"?[`Plan<${n.arg},${n.result}>*${n.arg}`,n.result]:n.op==="Perform"?meta.effects[r]:meta.ops[r] || [doc.graphs[r].in,doc.graphs[r].out];
  return [pair[0],{next:n.keep?(pair[0].includes("*")?"("+pair[0]+")":pair[0])+"*"+pair[1]:pair[1]}];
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
    item("ノード設定",()=>showProperties("inspector",true));
    if(doc.graphs[node.ref])item("サブグラフを開く",()=>openSubgraph(node.ref));
    if(node.op==="Handle" && doc.graphs[node.handler])item("ハンドラを開く",()=>openSubgraph(node.handler));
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
    const title=n.op==="Return"?"戻り値":n.op==="Handle"?"ハンドラを適用":nameOf(n.ref);
    const head=btn(title,e=>{if(e.detail===0)openContextMenu(head);},"head");
    head.setAttribute("aria-haspopup","menu");
    head.setAttribute("aria-controls","contextMenu");
    head.append(el("small",n.op+(id===graph.entry?"  /  ENTRY":"")));
    if(n.op==="Handle")head.append(el("small",nameOf(n.ref)+" · "+nameOf(n.handler)));
    head.ondblclick=()=>{if(doc.graphs[n.ref])openSubgraph(n.ref);};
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
  inspect();wires();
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
function refs(op){if(op==="Apply")return ["@plan",...Object.keys(meta.ops),...Object.keys(doc.graphs)];
  if(op==="Case")return Object.keys(meta.sums);if(op==="Handle")return Object.keys(doc.graphs);
  return op==="Perform"?Object.keys(meta.effects):[];}
function inspect(){
  const panel=$("inspector"),n=g().nodes[selected];panel.replaceChildren();if(!n){panel.textContent="ノードを選択";return;}
  panel.append(el("small",selected+"  /  "+n.op));
  field(panel,"命令",select(["Apply","Case","Perform","Handle","Return"],n.op,x=>{
    const previous=n.ref, keys=refs(x);
    n.op=x;n.ref=keys.includes(previous)?previous:keys.find(k=>k!=="@plan");
    if(x==="Handle")Object.assign(n,{effect:"Judge",handler:"fixed_policy"});
    if(x==="Return"||x==="Case")delete n.keep;
    const outputs=sig(n)[1];
    for(const k of Object.keys(n.edges))if(!(k in outputs))delete n.edges[k];
    draw();
  }));
  if(n.op!=="Return")field(panel,"操作",select(refs(n.op),n.ref,x=>{n.ref=x;if(x==="@plan"){n.arg="Draft";n.result="Outcome";n.needs=[];}draw();}));
  if(chatEditor && n.op==="Perform" && n.ref==="AgentPrepare")agentSettings(panel);
  if(n.ref==="@plan"){
    for(const [key,label] of [["arg","手順の入力型"],["result","手順の出力型"]])
      field(panel,label,select(meta.types,n[key],x=>{n[key]=x;draw();}));
    const check=el("input");check.type="checkbox";check.checked=(n.needs||[]).includes("Judge");
    check.onchange=()=>{n.needs=check.checked?["Judge"]:[];draw();};
    field(panel,"呼び出し元に Judge の処理を委ねる",check);
  }
  if(n.op==="Handle"){
    field(panel,"要求",select(Object.keys(meta.effects),n.effect,x=>{n.effect=x;draw();}));
    const [a,b]=meta.effects[n.effect];
    const opts=Object.keys(doc.graphs).filter(k=>doc.graphs[k].in===a&&doc.graphs[k].out===b);
    field(panel,"ハンドラ",select(opts,n.handler,x=>{n.handler=x;draw();}));
    if(doc.graphs[n.handler])panel.append(btn("ハンドラを開く",()=>openSubgraph(n.handler)));
  }
  if(doc.graphs[n.ref])panel.append(btn("サブグラフを開く",()=>openSubgraph(n.ref)));
  if(["Apply","Perform","Handle"].includes(n.op)){
    const ck=el("input");ck.type="checkbox";ck.checked=Boolean(n.keep);ck.onchange=()=>{n.keep=ck.checked;draw();};
    field(panel,"出力に入力値を添える",ck);
  }
  for(const [port,type] of Object.entries(sig(n)[1])){
    const ids=Object.keys(g().nodes).filter(k=>sig(g().nodes[k])[0]===type);
    field(panel,port+"  →  "+type,select(["",...ids],n.edges[port]||"",x=>{if(x)n.edges[port]=x;else delete n.edges[port];draw();}));
  }
  const actions=el("div");actions.className="actions";
  actions.append(btn("開始点にする",setStartNode),btn("削除",removeNode));panel.append(actions);
}
function dialog(isGraph){
  const box=$("creator"),area=$("fields");area.replaceChildren();$("dialogTitle").textContent=isGraph?"グラフを追加":"ノードを追加";
  let make;
  if(isGraph){
    const id=el("input");id.placeholder="例 review_policy";field(area,"グラフID",id);
    const a=select(meta.types,"Draft",()=>{}),b=select(meta.types,"Decision",()=>{});
    field(area,"入力型",a);field(area,"出力型",b);
    make=()=>{const k=id.value.trim();if(!/^[A-Za-z][A-Za-z0-9_]*$/.test(k)||k in doc.graphs||k in meta.ops)throw Error("未使用の英数字IDを指定してください");
      doc.graphs[k]={in:a.value,out:b.value,entry:"end",nodes:{end:{op:"Return",edges:{}}}};changeGraph(k);};
  }else{
    let ref;const op=select(["Apply","Case","Perform","Handle","Return"],"Apply",()=>refresh());
    field(area,"命令",op);const holder=el("div");area.append(holder);
    function refresh(){holder.replaceChildren();const keys=refs(op.value);ref=select(keys,keys[0],()=>{});if(keys.length)field(holder,"対象",ref);}
    refresh();
    make=()=>{const k="n"+crypto.randomUUID().slice(0,7),n={op:op.value,edges:{}};
      if(n.op!=="Return")n.ref=ref.value;if(n.ref==="@plan")Object.assign(n,{arg:"Draft",result:"Outcome",needs:[]});if(n.op==="Handle")Object.assign(n,{effect:"Judge",handler:"fixed_policy"});
      n.xy=[$("view").scrollLeft+45,$("view").scrollTop+110];g().nodes[k]=n;selected=k;draw();
      showProperties("inspector");};
  }
  $("create").onclick=e=>{e.preventDefault();try{make();box.close();}catch(err){say(err.message,true);}};box.showModal();
}
async function refreshHistory(){const rows=await api("runs");$("history").replaceChildren(...rows.map(r=>btn(r.id.slice(0,7)+" · "+r.status,async()=>result(await api("run/"+r.id)))));}
async function exportGraph(){
  try{
    const graph=await api("export-graph",{doc});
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
      const source=structuredClone(doc); const input=JSON.parse($("input").value);
      if(source.main==="apply_plan")throw Error("先に手順として渡す開始グラフを選択してください");
      $("input").value=JSON.stringify([source,input]);doc.main="apply_plan";changeGraph("apply_plan");
      say("手順と入力をセットしました");
    }catch(e){say(e.message,true);}
  };
  $("newGraph").onclick=()=>dialog(true);$("add").onclick=()=>dialog(false);
  $("toggleProperties").onclick=()=>{
    if(!$("properties").hidden){hideProperties();return;}
    showProperties(undefined,true);
  };
  $("closeProperties").onclick=hideProperties;
  for(const button of $("properties").querySelectorAll("[data-properties]")){
    button.onclick=()=>showProperties(button.dataset.properties);
  }
  for(const [id,path] of [["check","check"],["save","save"]])$(id).onclick=async()=>{try{await api(path,{doc});say(id==="save"?"保存しました":"配線は有効です");}catch(e){say(e.message,true);}};
  $("run").onclick=async()=>{try{$("run").disabled=true;say("実行中");const r=await api("start",{doc,input:JSON.parse($("input").value),settings:{model:$("model").value,chat_model:$("model").value,skill:$("skill").value}});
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
