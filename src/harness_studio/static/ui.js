"use strict";
const $ = id => document.getElementById(id);
const el = (tag, text) => Object.assign(document.createElement(tag), {textContent: text ?? ""});
let meta, doc, current, selected, conversation, toolLibrary, armed = null, exportRunId;
let contextOrigin = null, addingAgent = false;
const g = () => doc.graphs[current];
const parameters = new URLSearchParams(location.search);
const requestedProject = parameters.get("project");
const inputDrafts = new Map();
const parameterDrafts = new WeakMap();
const expandedParameters = new WeakSet();
const openCardGroups = new Set();
const minCanvasZoom = .2, maxCanvasZoom = 2.5;
let canvasZoom = 1;
let canvasOffsetX = 0, canvasOffsetY = 0;
const defaultRowScript="def run(row, settings):\n    return row\n";
const narrowSidebar = matchMedia("(max-width: 700px)");
const friendly = {chat:"チャット", little_agent:"AI エージェント（会話）", AgentPrepare:"プロンプトを組み立てる",
  AgentPreview:"デモの添付表示を分岐", AgentBuildMessages:"モデルへのメッセージを組み立てる",
  AgentStart:"モデル実行・原文表示の分岐", AgentModel:"LLM · ツール対応", AgentReply:"回答・ツール要求の分岐",
  AgentTool:"ツールを1件実行", AfterTool:"ツール実行後の分岐", decline_tools:"ツール要求を断って終了",
  AgentRunTool:"登録ツールを1件実行", AgentRecordTool:"ツール結果を履歴に追加", AgentCheckBudget:"モデル呼び出し上限を確認",
  AgentInput:"添付表示かモデル実行か", ToolProgress:"残りのツール要求", AgentBudget:"モデル呼び出し上限",
  skipped_tool:"拒否したツールの結果を作る", node_tool_result:"ノードの出力をツール結果にする",
  AgentSkills:"入力に合う Skill を選ぶ", AgentRecall:"エージェントの記憶を読む", AgentRemember:"会話を記憶する",
  AgentSkillCatalog:"Skill の一覧を取得", AgentSkillPrompt:"候補を絞り込んでシステムプロンプトに追加",
  AgentSelectSkills:"LLM が Skill を選択", AgentLoadSkills:"選んだ SKILL.md を読み込む",
  AgentToolGate:"ツールの確認要否を調べる", AgentApproveTool:"ツール実行の許可を求める", AgentSkipTool:"ツールを実行せずに進む",
  AgentValidate:"回答の出力形式を検証", AgentCommand:"会話コマンドを処理", AgentToolCatalog:"利用できるツールを取得",
  AgentMcpResources:"MCP リソースを一覧", ToolGate:"確認要否で分岐", ToolApproval:"人の回答で分岐", CommandReply:"コマンドの結果で分岐",
  ReadCommandMode:"コマンド設定を読む", CommandMode:"有効・無効で分岐", AgentBuiltinCommand:"組み込みコマンドを実行",
  AgentCustomCommand:"カスタムコマンドを探す", CustomCommand:"カスタムコマンドの有無で分岐",
  parse_slash:"名前と引数を取り出す", escape_slash:"先頭の / を1つ除く", unknown_command:"未登録コマンドの案内を作る",
  agent_tool:"ツール実行と確認", call_tool:"ツールを指定して実行", tool_catalog:"利用できるツール", mcp_resources:"MCP リソース",
  start_tool:"ツールの入力を組み立てる", tool_output:"ツールの結果を取り出す",
  "@tool_request":"ツール名を付ける",
  ReadAttachment:"添付ファイルを読む", LittleAgent:"little-agent 呼び出し（旧形式）","@plan":"入力された手順を適用",apply_plan:"手順を値で受け取る",harness:"ハーネス", work:"レイアウト検証", fixed_policy:"規則で判断", ask_policy:"人に確認",
  model_policy:"モデルで判断", fallback_policy:"モデル → 人に確認", generate:"モデル呼出", with_memory:"記憶を参照して判断",
  layout:"高さと項目を検証", split:"ページ分割", fixed:"規則で修復を選択", parse:"モデル応答を検査",
  route:"修復方法を振り分け", accept:"結果を受理", stop:"理由を返す", bad_model:"形式違反を報告",
  reject:"停止を選択", prompt:"入力を整形", remembered_prompt:"事例を入力に追加",
  Judge:"修復方法を要求", Human:"人間に質問", Model:"モデルに質問", Recall:"事例を検索",
  LLM:"LLM", LanguageModel:"Language Model · 言語モデル", HumanInput:"Human Input · 人の回答を待つ",
  text_to_turn:"テキストを会話入力にする", route_agent_tool:"ツールの種類で分岐",
  CallGraphTool:"選んだノードツールを実行", make_graph_call:"ノードに渡すテキストを取り出す",
  AgentNodeResult:"ノードの結果を LLM に返す", bad_graph_args:"ノードの引数エラーを返す",
  Retain:"結果を記憶", Lean:"Lean で検証", Review:"検証結果で分岐", Parsed:"応答形式で分岐", Action:"修復方法で分岐"};
const nameOf = x => friendly[x] || x;
Object.assign(friendly,{ReadFileText:"ファイルの本文を読む",fixed:"最大項目高 ≤ ページ容量なら Split、超過なら Stop",
  stop_decision:"Stop を返す",agent_tool:"承認付きでツールを実行"});
const basicTypes=["Text","Message","JSON","Table"];
const canonicalType=t=>t.replace(/\w+/g,word=>Object.hasOwn(meta.type_aliases,word)?meta.type_aliases[word]:word);
const sameType=(a,b)=>canonicalType(a)===canonicalType(b);
const connects=(from,to)=>sameType(from,to) || !!meta.port_bases[canonicalType(from)]?.includes(canonicalType(to));
const graphName = x => doc.graphs[x]?.tool || doc.graphs[x]?.title || nameOf(x);
const typeInfo = {
  Text:["text","文字列。メッセージやモデルの回答などに使います。"],
  Message:["text","本文に加えて、話者や会話履歴を含められます。"],
  JSON:["JSON オブジェクト","名前付きフィールドを持つ JSON オブジェクトです。"],
  Table:["テーブル","各行を JSON オブジェクトで表した配列です。"],
  LoopState:["ループ状態","処理対象と収集済みの結果を持ちます。"],
  LoopItem:["ループ項目","現在の項目と収集済みの結果を持ちます。"],
  Question:["質問","質問文と選択肢の一覧を持ちます。"],
  Draft:["ページ構成案","項目の見出し、高さ、ページへの割り当て、ページの高さ上限を持ちます。"],
  Checked:["検証済みのページ構成","高さと項目の割り当てが検証を通ったページ構成です。"],
  Decision:["修復の判断","ページを分割する Split、または修復を止める Stop を返します。"],
  Turn:["会話の入力","メッセージを持ち、添付パスと会話履歴を含められます。"],
  AttachedTurn:["添付読み込み後の会話入力","会話の入力に、添付から読み込んだテキストを加えた値です。"],
  AgentState:["エージェントの実行状態","モデルに渡すメッセージと現在の実行ステップを持ちます。"],
  ToolQueue:["実行待ちのツール要求","エージェントの実行状態と、残りのツール要求を持ちます。"],
  ToolRequest:["ツールを指定した要求","ツールの name と arguments を渡します。"],
  ToolResult:["ツールの実行結果","結果の本文と画像を持ちます。"],
  ToolArguments:["ツールの引数","ツールに渡す引数を JSON オブジェクトで指定します。"],
  ToolGate:["ツールの確認要否"], ToolApproval:["ツール実行の許可"], CommandReply:["会話コマンドの結果"],
  CommandCall:["コマンド入力","コマンド名、引数、元の会話入力を持ちます。"],
  CommandMode:["会話コマンドの有効・無効"], CustomCommand:["カスタムコマンドの検索結果"],
  Review:["ページ構成の検証結果"], Parsed:["モデル応答の形式検査結果"],
  Action:["修復方法"], Outcome:["レイアウト処理の結果"],
  AgentStart:["エージェント開始時の分岐"], AgentReply:["モデル応答の分岐"],
  AfterTool:["ツール実行後の分岐"]
};
const branchNames = {
  AgentInput:{model:"モデルへ渡す",preview:"添付の原文を返す"},
  ToolProgress:{more:"残りのツールを実行",complete:"全ツールの結果がそろった"},
  AgentBudget:{model:"モデルに戻る",limit:"呼び出し上限に到達"},
  ToolRoute:{native:"登録ツール",graph:"ノードツール",invalid:"ノードの引数が不正"},
  Review:{ok:"検証を通過",invalid:"検証で不合格"},
  Parsed:{valid:"形式が有効",invalid:"形式違反"},
  Action:{split:"ページを分割",stop:"修復を停止"},
  Outcome:{accepted:"レイアウトを受理",stopped:"処理を停止"},
  AgentStart:{model:"モデルを呼ぶ",preview:"添付の原文を返す"},
  AgentReply:{tools:"ツール要求あり",answer:"最終回答"},
  ToolGate:{ready:"確認なしで実行",confirm:"人に確認"}, ToolApproval:{allow:"実行を許可",deny:"実行を拒否"},
  CommandReply:{turn:"通常のチャットに進む",result:"コマンドの回答"},
  CommandMode:{enabled:"有効",disabled:"無効"},
  CustomCommand:{found:"登録あり",missing:"未登録"},
  AfterTool:{model:"モデルに戻る",more:"残りのツールを実行",limit:"呼び出し上限"}
};
const typeLabel=type=>type.replace(/\b(?:Text|Message)\b/g,"text");
function typeShape(canonical){
  if(basicTypes.includes(canonical))return canonical;
  if(canonical.includes("*"))return "配列";
  if(canonical.startsWith("Plan<"))return "JSON";
  return meta.port_bases[canonical]?.find(t=>basicTypes.includes(t)) ?? canonical;
}
function dataType(type){
  return typeLabel(typeShape(canonicalType(type)));
}
function typeName(type){
  const schema=canonicalType(type), shape=typeShape(schema);
  return shape===schema ? typeLabel(shape) : `${typeLabel(shape)}（形式 ${typeLabel(schema)}）`;
}
function portName(input, key){
  const labels={next:"次へ",true_result:"条件に一致",false_result:"条件に不一致",item:"次の項目",done:"全件完了",valid:"形式が有効",invalid:"形式違反"};
  const label=branchNames[input]?.[key] ?? labels[key];
  return label ? `${label} (${key})` : key;
}
function typeDescription(type){
  if(Object.hasOwn(meta.sums,type)){
    return Object.entries(meta.sums[type]).map(([key,value])=>`${portName(type,key)} → ${typeName(value)}`).join(" ／ ");
  }
  return typeInfo[type]?.[1] ?? (type.includes("*") ? "2つの値を順番に並べた組です。" : "");
}
const say = (msg, error=false) => { $("status").textContent=msg; $("status").className=error?"err":""; };
async function api(path, data) {
  const project = meta?.project ?? requestedProject;
  const query = project !== null && ["init","save","check","start","design-graph"].includes(path)
    ? "?project="+encodeURIComponent(project) : "";
  const res=await fetch("/api/"+path+query, data===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
  const result=await res.json(); if(!res.ok) throw Error(result.error); return result;
}
function btn(text, fn, cls="") {
  const b=el("button", text); b.type="button"; b.className=cls;
  b.onclick=async e=>{try {await fn(e);}catch(err){say(err.message,true);}}; return b;
}
function select(items, value, change, label=nameOf) {
  const s=el("select");
  for(const x of items)s.add(new Option(label(x),x));
  s.value=value;s.onchange=()=>change(s.value); return s;
}
function field(parent, title, control){const l=el("label",title);control.setAttribute("aria-label", title);l.append(control);parent.append(l);}
function typeField(parent, title, types, value, change){
  const details=el("small",typeDescription(value));
  details.className="type-description";
  details.id="type-"+crypto.randomUUID();
  const picker=typePicker(types,value,type=>{
    details.textContent=typeDescription(type);
    change(type);
  });
  picker.setAttribute("aria-describedby",details.id);
  field(parent,title,picker);
  parent.append(details);
  return picker;
}
function typePicker(types,value,change){
  types=types.filter(t=>t===value || !Object.hasOwn(meta.type_aliases,t) || !types.includes(canonicalType(t)));
  const first=[...new Set([...basicTypes.filter(type=>types.includes(type)),value])];
  const label=type=>["Text","Message"].includes(type)?type:typeName(type);
  const picker=select(first,value,type=>{
    if(type==="@more"){
      picker.replaceChildren(...[...new Set([...first,...types])].map(t=>new Option(label(t),t)));
      picker.value=value;
      describeOptions();
    }else{
      value=type;
      change(type);
    }
  },label);
  if(types.some(type=>!first.includes(type)))picker.add(new Option("その他の型を表示…","@more"));
  function describeOptions(){
    for(const option of picker.options){
      if(["Text","Message"].includes(canonicalType(option.value)))option.title=typeDescription(option.value);
    }
  }
  describeOptions();
  return picker;
}
function showProperties(section, focus=false){
  const popup = $("properties");
  popup.hidden = false;
  $("toggleProperties").setAttribute("aria-expanded", "true");
  if(!section && popup.querySelector('[aria-pressed="true"]').hidden) section="executionSettings";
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
  if(restoreFocus)$(doc?"toggleProperties":"emptyProjectCreate").focus();
}
function settingNames(text){
  return [...new Set(text.split(/\s+/).filter(Boolean))];
}
function agentSchema(text){
  const value=text.trim()?JSON.parse(text):null;
  if(value!==null && (typeof value!=="object" || Array.isArray(value)))throw Error();
  return value;
}
function settingCheckbox(parent,title,checked,change){
  const control=el("input");
  control.type="checkbox";control.checked=checked;
  control.onchange=()=>change(control.checked);
  field(parent,title,control);
  control.parentElement.classList.add("setting-checkbox");
  return control;
}
function settingsSection(parent,title){
  const section=el("section");
  section.className="settings-section";
  section.append(el("h3",title));
  parent.append(section);
  return section;
}
function projectSettingsDialog(){
  const {area,show}=creator("プロジェクト設定","適用");
  const original=doc.agent ?? meta.agent_defaults;
  const options=structuredClone(original);
  area.append(
    el("small","このプロジェクトのエージェントが使う機能を設定します。「適用」のあと、画面上部の「保存」で記録します。"),
    el("small","モデルサーバー、既定モデル、APIキーは起動フォルダの .env で設定します。")
  );
  const catalogArea=el("div"), feedback=el("p");
  feedback.setAttribute("role","status");
  area.append(catalogArea);
  function namesEditor(parent, title, key, names, inherited, help){
    const box=el("details");box.className="settings-section";box.open=true;box.append(el("summary",title));
    if(help)box.append(el("small",help));
    const values=el("div");
    if(inherited)settingCheckbox(box,inherited,options[key]===null,enabled=>{
      options[key]=enabled?null:[];
      renderNames();
    });
    box.append(values);parent.append(box);
    function renderNames(){
      values.replaceChildren();
      if(options[key]===null)return;
      const list=el("textarea");list.rows=3;
      list.value=options[key].join("\n");
      list.oninput=()=>{options[key]=settingNames(list.value);};
      field(values,"名前（1行に1件）",list);
      if(names.length)values.append(el("small","候補 · "+names.join("、")));
    }
    renderNames();
    return box;
  }
  function renderCatalog(data){
    catalogArea.replaceChildren();
    const profile=settingsSection(catalogArea,"プロファイル");
    const profiles=["",...new Set([...(data.profiles??["default"]),options.profile].filter(Boolean))];
    const profilePicker=select(profiles,options.profile,value=>{
      if(value && !options.profile)options.profile_tools=true;
      options.profile=value;
      refreshCatalog();
    },value=>value || "基本ツールのみ");
    profilePicker.setAttribute("aria-label","プロファイル");
    profile.append(el("small","使えるツール、Skill、MCP接続先の組み合わせを選びます。"),profilePicker);
    namesEditor(catalogArea,"Skill","skills",data.skills??[],"プロファイルの Skill を使う",
      "モデルに渡す指示や手順を選びます。チェックを外すと、使うSkillをフォルダ名で絞り込めます。");
    const mcp=namesEditor(catalogArea,"MCP サーバー","mcp_servers",(data.servers??[]).map(server=>server.name),"プロファイルの接続先を使う",
      "外部ツールやデータの接続先を選びます。チェックを外すと、mcp.json のサーバー名で絞り込めます。");
    mcp.append(btn("接続してツール一覧を取得",()=>refreshCatalog(true)));
    if(data.status)mcp.append(el("small","MCP · "+data.status));
    if(data.status && data.tools?.length)mcp.append(el("small","このプロファイルで利用できるツール · "+data.tools.join("、")));
    for(const warning of data.warnings??[])mcp.append(el("p",warning));
    mcp.append(feedback);
  }
  let catalogRequest=0;
  async function refreshCatalog(connect=false){
    const request=++catalogRequest;
    feedback.textContent=connect?"接続中…":"";
    try{
      const data=await api("agent-catalog",{agent:options,connect});
      if(request===catalogRequest && catalogArea.isConnected && $("creator").open)renderCatalog(data);
    }catch(error){
      if(request===catalogRequest)feedback.textContent=error.message;
    }
  }
  renderCatalog({});
  const graphTools=new Set(Object.keys(doc.graphs).filter(name=>doc.graphs[name].as_tool===true));
  const graphOptions=Object.entries(doc.graphs).filter(([name,graph])=>
    graph.in==="Text" && graph.out==="Text" && !graph.ai_agent && /^[A-Za-z][A-Za-z0-9_]{0,57}$/.test(name));
  if(graphOptions.length){
    const group=el("details");group.className="settings-section";
    group.append(el("summary","ノードをツールとして使う"));
    group.append(el("small","チェックしたグラフを、モデルが表示されたツール名で呼べるようにします。"));
    for(const [name] of graphOptions){
      settingCheckbox(group,`${graphName(name)} · graph_${name}`,graphTools.has(name),enabled=>{
        if(enabled)graphTools.add(name);
        else graphTools.delete(name);
      });
    }
    area.append(group);
  }
  const memory=settingsSection(area,"永続メモリ");
  memory.append(el("small","保存した記憶を、別の実行でも記憶カードから参照できます。"));
  settingCheckbox(memory,"永続メモリを使う",options.memory,enabled=>{options.memory=enabled;});
  const commands=settingsSection(area,"会話コマンド");
  commands.append(el("small","会話コマンドの分岐を含むグラフで、チャットから /help などを使えます。"));
  settingCheckbox(commands,"会話コマンドを使う",options.commands,enabled=>{options.commands=enabled;});
  if(options.cli_tools.length)namesEditor(area,"CLI で許可する追加ツール","cli_tools",[]);
  const management=settingsSection(area,"プロジェクト管理");
  management.append(btn("プロジェクトを削除…",()=>{
    $("creator").close();
    deleteProjectDialog();
  },"danger"));
  show(()=>{
    if(JSON.stringify(options)!==JSON.stringify(original))doc.agent=options;
    for(const [name,graph] of graphOptions){
      if(graphTools.has(name))graph.as_tool=true;
      else delete graph.as_tool;
    }
    say("プロジェクト設定を適用しました");
  });
  refreshCatalog();
}
function deleteProjectDialog(){
  const project=meta.project, title=meta.projects[project];
  const {area,show}=creator("プロジェクトの削除","削除する",{danger:true});
  area.append(el("p",`「${title}」の配線と設定を削除します。この操作は取り消せません。`),
    el("small","このプロジェクトの実行結果は「実行履歴」で確認できます。"));
  show(async()=>{
    const next=await api("projects/delete",{project});
    location.replace(next.project===null?"/":"/?project="+encodeURIComponent(next.project));
  });
}
function isAgentCard(interpretation,graph=g()){
  if(interpretation.source!=="graph")return false;
  const target=doc.graphs[interpretation.target];
  return target.ai_agent===true || (target.agent_body===true && graph.ai_agent!==true);
}
function isChatInput(interpretation){
  return interpretation.source==="component" && interpretation.target==="ChatInput";
}
function cardEffect({source,target}){
  const service=source==="service" || source==="request";
  if((source==="component" && target==="HumanConfirmation") ||
    (service && ["Human","HumanInput","AgentApproveTool"].includes(target)))return "人の回答を待つ";
  if((service && ["AgentRemember","Retain"].includes(target)) ||
    (source==="tool_request" && target==="update_workspace_memory") ||
    (source==="graph" && doc.graphs[target]?.tool==="update_workspace_memory"))return "記憶に書き込む";
}
function subgraphAction(interpretation,graph=g()){
  return isAgentCard(interpretation,graph)?"内部を編集":"サブグラフを開く";
}
function definitionFromInstruction(node, graph) {
  const ref = node.ref;
  let interpretation, name = nameOf(ref);
  switch(node.op){
    case "Return":
      interpretation = {source:"exit", input:graph.out};
      name = "グラフの出力 · " + dataType(graph.out);
      break;
    case "ForEach":
      if(Object.hasOwn(node,"row_python")){
        interpretation={source:"each",python:node.row_python,settings:node.row_settings??{}};
        name="各行を処理";
      }else{
        interpretation={source:"each",target:ref};
        name="各行を処理 · "+graphName(ref);
      }
      break;
    case "Case": interpretation = {source:"tags", target:ref}; break;
    case "MatchText":
      interpretation = {source:"match_text", input:node.input, field:node.field ?? "",
        trim:node.trim ?? false, rules:node.rules};
      name = node.field ? node.field + " の文字列で分岐" : "文字列で分岐";
      break;
    case "Tag":
      interpretation = {source:"tag", target:ref, tag:node.tag};
      name = (branchNames[ref]?.[node.tag] ?? node.tag) + " として返す";
      if(ref==="CommandReply")name=node.tag==="turn"?"通常のチャットに進む":"コマンドの回答を返す";
      break;
    case "Perform": interpretation = {source:"request", target:ref}; break;
    case "Handle":
      interpretation = {source:"graph", target:ref, effect:node.effect, handler:node.handler};
      name = nameOf(ref) + " · " + nameOf(node.handler);
      break;
    case "Apply":
      if(ref==="@plan")interpretation={source:"plan", input:node.arg, output:node.result, needs:node.needs ?? []};
      else if(ref==="@tool_request")interpretation={source:"tool_request", target:node.tool};
      else if(ref==="@service"){
        interpretation={source:"service",target:node.service};
        name=nameOf(node.service);
      }
      else if(ref==="@component"){
        interpretation={source:"component",target:node.component,settings:node.settings ?? {}};
        name=meta.components[node.component].label;
      }
      else{
        interpretation={source:Object.hasOwn(meta.ops,ref)?"function":"graph", target:ref};
        if(interpretation.source==="graph")name=graphName(ref);
      }
      break;
    default: throw Error("読み込めないノードがあります。"+node.op);
  }
  if(node.fields)interpretation.fields=node.fields;
  if(node.save_as)interpretation.save_as=node.save_as;
  const output = node.branches?"branches":node.keep ? "withInput" : "value";
  return {name: name+(node.keep?"（入力付き）":""), interpretation, output};
}
function componentPorts(id, settings){
  const spec=meta.components[id], values={...spec.defaults,...settings};
  const type=key=>key.startsWith("$")?values[key.slice(1)]:key;
  return {input:type(spec.input),outputs:Object.fromEntries(Object.entries(spec.outputs).map(([port,key])=>
    [port,values.ports?.[port]?.type??type(key)]))};
}
function initialComponentSettings(id){
  return id==="ChatOutput"?{output_type:"Text"}:{...meta.components[id].initial_settings};
}
function editableComponentSettings(id){
  return id==="ChatOutput"?[]:Object.keys(meta.components[id].defaults);
}
function resolveDefinition(definition) {
  const i = definition.interpretation;
  let instruction, input, output;
  switch(i.source){
    case "each": {
      const instruction=Object.hasOwn(i,"python")
        ? {op:"ForEach",row_python:i.python,row_settings:i.settings??{}}
        : {op:"ForEach",ref:i.target};
      return {instruction,input:"Table",outputs:{next:"Table"},result:"Table"};
    }
    case "exit": return {instruction:{op:"Return"}, input:i.input, outputs:{}};
    case "tags": return {instruction:{op:"Case",ref:i.target}, input:i.target, outputs:meta.sums[i.target]};
    case "match_text":
      return {instruction:{op:"MatchText",input:i.input,field:i.field,trim:i.trim,rules:i.rules},
        input:i.input,outputs:Object.fromEntries([...i.rules.map(rule=>[rule.label,i.input]),["otherwise",i.input]])};
    case "tag":
      instruction={op:"Tag",ref:i.target,tag:i.tag};
      input=meta.sums[i.target][i.tag];output=i.target;
      break;
    case "function":
      instruction={op:"Apply",ref:i.target};
      [input,output]=meta.ops[i.target];
      break;
    case "request":
      instruction={op:"Perform",ref:i.target};
      [input,output]=meta.effects[i.target];
      if(i.fields){
        instruction.fields=i.fields;
        return {instruction,input:i.fields.type,result:i.fields.type,outputs:{next:i.fields.type}};
      }
      break;
    case "service":
      instruction={op:"Apply",ref:"@service",service:i.target};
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
    case "tool_request":
      instruction={op:"Apply",ref:"@tool_request",tool:i.target};
      input="JSON";output="ToolRequest";
      break;
    case "component": {
      const ports=componentPorts(i.target,i.settings);
      instruction={op:"Apply",ref:"@component",component:i.target,settings:i.settings};
      input=ports.input;
      if(!Object.hasOwn(ports.outputs,"next"))return {instruction,...ports};
      output=ports.outputs.next;
      break;
    }
  }
  const result=output;
  if(i.save_as){
    instruction.save_as=i.save_as;
    return {instruction,input,result,outputs:{next:"JSON"}};
  }
  if(definition.output==="branches"){
    instruction.branches=true;
    return {instruction,input,result,outputs:meta.sums[result]};
  }
  if(definition.output==="withInput"){
    instruction.keep=true;
    output=(input.includes("*")?"("+input+")":input)+"*"+output;
  }
  return {instruction,input,result,outputs:{next:output}};
}
function addDefinition(definition){
  const id="d"+crypto.randomUUID();
  doc.node_definitions[id]={generated:true,...definition};
  return id;
}
function definitionKey({name, interpretation, output}){
  return JSON.stringify([name,interpretation,output]);
}
function nodeDefinition(node, definition=doc.node_definitions[node.definition]){
  const interpretation=definition.interpretation;
  if(interpretation.source==="each" && node.row_processing){
    const row=node.row_processing;
    return {...definition,interpretation:row.mode==="python"
      ? {source:"each",python:row.python,settings:row.settings}
      : {source:"each",target:row.graph}};
  }
  if(!node.parameter_overrides)return definition;
  return {...definition,interpretation:{
    ...interpretation,settings:{...interpretation.settings,...node.parameter_overrides}
  }};
}
function loadDefinitions(graphs=Object.values(doc.graphs)){
  doc.node_definitions ??= {};
  for(const d of Object.values(doc.node_definitions)){
    const i=d.interpretation;
    if(i.source==="exit" && (d.name==="グラフの出力 · "+i.input ||
      (d.name==="グラフの出力 · テキスト" && dataType(i.input)==="text"))){
      d.name="グラフの出力 · "+dataType(i.input);
    }
    if(i.source==="tag" && i.target==="CommandReply" && i.tag==="turn" && d.name==="会話へ送る として返す")
      d.name="通常のチャットに進む";
  }
  const existing=new Map(Object.entries(doc.node_definitions).filter(([,d])=>d.generated!==false)
    .map(([id,d])=>[definitionKey(d),id]));
  for(const graph of graphs){
    for(const [id,node] of Object.entries(graph.nodes)){
      const placement={edges:node.edges,xy:node.xy};
      if(Object.hasOwn(node,"python"))placement.python=node.python;
      if(Object.hasOwn(node,"agent_settings"))placement.agent_settings=node.agent_settings;
      if(Object.hasOwn(node,"parameter_bindings"))placement.parameter_bindings=node.parameter_bindings;
      const saved=doc.node_definitions[node.definition];
      const imported=definitionFromInstruction(node,graph);
      if(isAgentCard(imported.interpretation,graph)){
        const {instructions,...settings}=placement.agent_settings ?? {};
        placement.agent_settings={prompt:"",...settings};
        if(parameterIsBound(placement,"instructions")){
          const {instructions:previous,...paths}=placement.parameter_bindings;
          placement.parameter_bindings={prompt:previous,...paths};
        }
      }
      const fields=Object.entries(imported.interpretation);
      if(saved?.interpretation.source==="component" && node.parameter_overrides)
        placement.parameter_overrides=node.parameter_overrides;
      if(saved?.interpretation.source==="each" && node.row_processing)
        placement.row_processing=node.row_processing;
      const effective=saved && nodeDefinition(placement,saved).interpretation;
      if(saved && saved.output===imported.output &&
         fields.every(([key,value])=>JSON.stringify(effective[key])===JSON.stringify(value)) &&
         Object.keys(effective).length===fields.length){
        saved.generated ??= saved.name===imported.name;
        graph.nodes[id]={...placement,definition:node.definition};
        continue;
      }
      delete placement.parameter_overrides;
      delete placement.row_processing;
      const key=definitionKey(imported);
      if(!existing.has(key))existing.set(key,addDefinition(imported));
      graph.nodes[id]={...placement,definition:existing.get(key)};
    }
  }
}
function runtimeDocument({forSave=false,entryGraph=null}={}){
  const {node_definitions,...program}=doc;
  const graphs=Object.create(null);
  const scoped=entryGraph!==null;
  const names=new Set(scoped?[entryGraph]:Object.keys(doc.graphs));
  const graphTools=scoped?Object.keys(doc.graphs).filter(name=>doc.graphs[name].as_tool===true):[];
  for(const name of names){
    const graph=doc.graphs[name];
    const nodes=Object.create(null);
    for(const [id,node] of Object.entries(graph.nodes)){
      const definition=nodeDefinition(node);
      const invalid=[...parameterDrafts.get(node)?.keys() ?? []].find(key=>!parameterIsBound(node,key));
      if(invalid)throw Error(graphName(name)+" ／ "+definition.name+" の「"+componentSettingLabels[invalid]+"」を確認してください");
      const {instruction,input}=resolveDefinition(definition);
      if(instruction.op==="Return" && !sameType(input,graph.out)){
        throw Error(name+"/"+id+" の出力には "+typeName(graph.out)+" が必要です");
      }
      if(scoped){
        const {op,ref,handler,component}=instruction;
        if((definition.interpretation.source==="graph" || op==="ForEach") &&
           typeof ref==="string" && Object.hasOwn(doc.graphs,ref))names.add(ref);
        if(handler && Object.hasOwn(doc.graphs,handler))names.add(handler);
        const effect=op==="Perform"?ref:instruction.service ?? meta.components[component]?.effect;
        if(effect==="AgentModel" || effect==="CallGraphTool"){
          for(const toolGraph of graphTools)names.add(toolGraph);
        }
      }
      nodes[id]={...instruction,edges:node.edges,xy:node.xy};
      if(Object.hasOwn(node,"python"))nodes[id].python=node.python;
      if(node.agent_settings || isAgentCard(definition.interpretation,graph)){
        nodes[id].agent_settings=node.agent_settings ?? {prompt:""};
      }
      if(node.parameter_bindings)nodes[id].parameter_bindings=node.parameter_bindings;
      if(forSave){
        nodes[id].definition=node.definition;
        if(node.parameter_overrides)nodes[id].parameter_overrides=node.parameter_overrides;
        if(node.row_processing)nodes[id].row_processing=node.row_processing;
      }
    }
    graphs[name]={...graph,nodes};
  }
  const runtime={...program,main:entryGraph??program.main,graphs};
  return forSave?{...runtime,node_definitions}:runtime;
}
function sig(node) {
  const {input,outputs}=resolveDefinition(nodeDefinition(node));
  return [input,outputs];
}
function acceptsInput(output,node){
  const {interpretation:i,output:mode}=nodeDefinition(node);
  if(i.source==="component" && ["ChatOutput","HumanConfirmation","Question"].includes(i.target) && mode!=="withInput"){
    return connects(output,"Text") || connects(output,"Message");
  }
  return connects(output,sig(node)[0]);
}
function changeGraph(k,id){current=k;selected=id??doc.graphs[k].entry;armed=null;draw();updateExecutionGraph();moveCanvas(0,0);}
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
function branchLabel(i, input, key){
  if(i.source==="component" && i.target==="StructuredOutput")return key==="valid"?"検証成功":"検証失敗";
  if(i.source==="match_text"){
    if(key==="otherwise")return "一致なし";
    const {values}=i.rules.find(rule=>rule.label===key);
    return values.map(value=>value || '""').join("、");
  }
  const result= ["request","service"].includes(i.source)?meta.effects[i.target]?.[1]:
    i.source==="graph"?doc.graphs[i.target]?.out:i.source==="function"?meta.ops[i.target]?.[1]:input;
  return branchNames[result]?.[key] ?? branchNames[input]?.[key] ?? key;
}
function matchCondition(i, key){
  if(key==="otherwise")return "上の条件に一致しない";
  const rule=i.rules.find(rule=>rule.label===key);
  return (rule.mode==="prefix"?"前方一致":"完全一致")+" · "+rule.values.map(value=>JSON.stringify(value)).join("、");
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
      return action();
    },style);
    button.setAttribute("role","menuitem");
    button.tabIndex=-1;
    menu.append(button);
  }
  if(card){
    selectNode(card);
    const id=selected, node=g().nodes[id];
    const i=nodeDefinition(node).interpretation;
    const port=target.closest("[data-output]")?.dataset.key;
    if(port && confirmationInsertion(node,port))item("この配線に人に確認を挿入",()=>confirmationDialog(id,port));
    item("ノード設定",()=>showProperties("inspector",true));
    if(isAgentCard(i))item("エージェント設定",()=>agentCardDialog(node));
    item("定義を編集",()=>definitionDialog(node.definition));
    item("Python スクリプトを編集",()=>pythonDialog(node));
    if(["graph","each"].includes(i.source) && i.target)item(subgraphAction(i),()=>openSubgraph(i.target));
    if(i.handler)item("ハンドラを開く",()=>openSubgraph(i.handler));
    item("開始点にする",setStartNode);
    item("削除",removeNode,"danger");
  }else{
    item("ノードを追加",showCardLibrary);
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
function layoutBoard(){
  const board=$("board"), cards=[...$("nodes").children], nodes=g().nodes;
  let width=500,height=300,top=32,rowHeight=0;
  cards.forEach((card,index)=>{
    const [x,y]=nodes[card.dataset.node].xy ?? [32+(index%3)*248,top];
    card.style.left=x+"px";card.style.top=y+"px";
    width=Math.max(width,x+card.offsetWidth+42);
    height=Math.max(height,y+card.offsetHeight+42);
    rowHeight=Math.max(rowHeight,card.offsetHeight);
    if(index%3===2){
      top+=Math.max(168,rowHeight+36);
      rowHeight=0;
    }
  });
  board.style.width=width+"px";board.style.height=height+"px";
  resizeBoardExtent();
  wires();
}
const cardSizes=new ResizeObserver(layoutBoard);
function resizeBoardExtent(){
  const board=$("board"), extent=$("boardExtent");
  extent.style.width=Math.max(0,Math.ceil(canvasOffsetX+board.offsetWidth*canvasZoom))+"px";
  extent.style.height=Math.max(0,Math.ceil(canvasOffsetY+board.offsetHeight*canvasZoom))+"px";
}
function canvasOrigin(){
  const view=$("view");
  return [canvasOffsetX-view.scrollLeft,canvasOffsetY-view.scrollTop];
}
function positionCanvasGrid(){
  const [x,y]=canvasOrigin();
  $("view").style.backgroundPosition=`${x}px ${y}px`;
}
function moveCanvas(x,y){
  canvasOffsetX=x;
  canvasOffsetY=y;
  $("board").style.transform=`translate(${x}px,${y}px) scale(${canvasZoom})`;
  resizeBoardExtent();
  $("view").scrollTo(0,0);
  positionCanvasGrid();
}
function setCanvasZoom(scale,x,y){
  if(scale===canvasZoom)return;
  const view=$("view");
  x ??= view.clientWidth/2;
  y ??= view.clientHeight/2;
  const [originX,originY]=canvasOrigin(), ratio=scale/canvasZoom;
  canvasZoom=scale;
  moveCanvas(x+(originX-x)*ratio,y+(originY-y)*ratio);
  view.style.setProperty("--grid-spacing",Math.max(8,18*scale)+"px");
  const label=scale<.01?"<1%":Math.round(scale*100)+"%";
  $("zoomReset").textContent=label;
  $("zoomReset").setAttribute("aria-label",`表示倍率 ${label}。100% に戻す`);
  $("zoomOut").disabled=scale<=minCanvasZoom;
  $("zoomIn").disabled=scale>=maxCanvasZoom;
}
function adjustCanvasZoom(factor,x,y){
  const floor=Math.min(minCanvasZoom,canvasZoom);
  setCanvasZoom(Math.min(maxCanvasZoom,Math.max(floor,canvasZoom*factor)),x,y);
}
function fitCanvas(){
  const cards=[...$("nodes").children], view=$("view");
  if(!cards.length)return;
  const left=Math.min(...cards.map(card=>card.offsetLeft));
  const top=Math.min(...cards.map(card=>card.offsetTop));
  const right=Math.max(...cards.map(card=>card.offsetLeft+card.offsetWidth));
  const bottom=Math.max(...cards.map(card=>card.offsetTop+card.offsetHeight));
  const scale=Math.min(1,Math.max(1,view.clientWidth-48)/(right-left),Math.max(1,view.clientHeight-48)/(bottom-top));
  setCanvasZoom(scale);
  moveCanvas((view.clientWidth-(left+right)*scale)/2,(view.clientHeight-(top+bottom)*scale)/2);
}
function canvasPoint(clientX,clientY){
  const bounds=$("board").getBoundingClientRect();
  return [(clientX-bounds.left)/canvasZoom,(clientY-bounds.top)/canvasZoom];
}
function bindCanvasGestures(view){
  let gesture=null;
  view.addEventListener("wheel",event=>{
    if(!event.deltaY)return;
    event.preventDefault();
    const {left,top}=view.getBoundingClientRect();
    const unit=event.deltaMode===1?16:event.deltaMode===2?view.clientHeight:1;
    adjustCanvasZoom(Math.exp(-event.deltaY*unit*.002),event.clientX-left,event.clientY-top);
  },{passive:false});
  const end=event=>{
    if(gesture?.id!==event.pointerId)return;
    gesture=null;
    view.classList.remove("is-panning");
  };
  view.addEventListener("pointerdown",event=>{
    if(event.button!==2 || event.target.closest(".node-parameters"))return;
    const [originX,originY]=canvasOrigin();
    gesture={id:event.pointerId,x:event.clientX,y:event.clientY,originX,originY,target:event.target,moved:false};
    view.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  view.addEventListener("pointermove",event=>{
    if(gesture?.id!==event.pointerId)return;
    if(!(event.buttons&2)){end(event);return;}
    const dx=event.clientX-gesture.x, dy=event.clientY-gesture.y;
    if(!gesture.moved && Math.hypot(dx,dy)<4)return;
    gesture.moved=true;
    view.classList.add("is-panning");
    moveCanvas(gesture.originX+dx,gesture.originY+dy);
  });
  view.addEventListener("pointerup",event=>{
    if(gesture?.id!==event.pointerId || event.button!==2)return;
    const {target,moved}=gesture;
    end(event);
    if(!moved)openContextMenu(target,event.clientX,event.clientY);
  });
  view.addEventListener("pointercancel",end);
  view.addEventListener("lostpointercapture",end);
  view.addEventListener("contextmenu",event=>{
    if(event.target.closest(".node-parameters"))return;
    event.preventDefault();
    // A secondary-button menu has to wait for release, which distinguishes a click from a drag.
    if(event.button!==2)openContextMenu(event.target,event.clientX,event.clientY);
  });
}
function reportWireMismatch(expected,input){
  const from=canonicalType(expected), to=canonicalType(input);
  if((from==="Text" && to==="Message") || (from==="Message" && to==="Text")){
    say(`「Type Convert」で ${from} → ${to} に変換して接続してください`,true);
  }else say(typeName(expected)+" → "+typeName(input)+" は接続できません",true);
}
function drawPorts(ports, card, node, signature){
  const id=card.dataset.node, nodes=g().nodes;
  const {interpretation}=nodeDefinition(node), [input,outputs]=signature;
  const chatSource=isChatInput(interpretation);
  ports.classList.toggle("source-ports",chatSource);
  ports.replaceChildren();
  if(chatSource){
    // Keep an anchor for incoming wires saved by earlier versions.
    ports.dataset.chatSource=id;
  }else{
    const pin=btn(dataType(input),()=>{
      if(!armed){selectNode(card);return;}
      const [source,key]=armed, expected=sig(nodes[source])[1][key];
      if(!acceptsInput(expected,node)){
        reportWireMismatch(expected,input);
        return;
      }
      nodes[source].edges[key]=id;armed=null;draw();say("接続しました");
    },"port in");
    pin.dataset.input=id;
    if(interpretation.fields)pin.prepend(el("span","入力元 · "+interpretation.fields.from));
    pin.title=[interpretation.fields && "入力元 · "+interpretation.fields.from,"入力型 · "+typeName(input)].filter(Boolean).join(" ／ ");
    pin.setAttribute("aria-label",pin.title);
    ports.append(pin);
  }
  const outs=el("div");outs.className="outs";
  for(const [key,type] of Object.entries(outputs)){
    const values=interpretation.save_as;
    const fieldLabel=values ? values.input+"・"+values.result : interpretation.fields?.to;
    const branch=key!=="next" || interpretation.source==="match_text";
    const label=branch ? "分岐 · "+branchLabel(interpretation,input,key) : fieldLabel ? "出力先 · "+fieldLabel : "";
    const port=btn(dataType(type),()=>{armed=armed?.[0]===id&&armed[1]===key?null:[id,key];draw();},"port out");
    if(label)port.prepend(el("span",label));
    port.dataset.output=id;port.dataset.key=key;
    const condition=interpretation.source==="match_text"?matchCondition(interpretation,key):label;
    port.title=[condition,"出力型 · "+typeName(type)].filter(Boolean).join(" ／ ");
    port.setAttribute("aria-label",port.title);
    if(armed?.[0]===id&&armed[1]===key)port.classList.add("armed");
    outs.append(port);
  }
  ports.append(outs);
}
function draw() {
  hideContextMenu();
  const graph=g(), nodes=graph.nodes;
  $("graphs").replaceChildren(...Object.keys(doc.graphs).map(key=>{
    const item=btn(graphName(key),()=>{
      changeGraph(key);
      if(narrowSidebar.matches){
        switchSidebar();
        $("view").focus({preventScroll:true});
      }else $("graphs").querySelector("[aria-current]").focus();
    });
    if(key===current)item.setAttribute("aria-current","true");
    return item;
  }));
  if(!$("cardPanel").hidden)drawCardLibrary();
  $("title").textContent=graphName(current);$("sig").textContent=dataType(graph.in)+" → "+dataType(graph.out);
  const main=select(Object.keys(doc.graphs),doc.main,x=>{doc.main=x;changeGraph(x);say("開始グラフを変更");},graphName);
  main.id="mainGraph";
  main.setAttribute("aria-labelledby","mainGraphTitle");
  main.setAttribute("aria-describedby","mainGraphHelp");
  $("mainGraph").replaceWith(main);
  const area=$("nodes");cardSizes.disconnect();area.replaceChildren();
  for(const [id,n] of Object.entries(nodes)){
    const card=el("article");card.className="card"+(id===selected?" sel":"");
    card.dataset.node=id;
    const definition=nodeDefinition(n), interpretation=definition.interpretation;
    const head=btn(definition.name,e=>{if(e.detail===0)openContextMenu(head);},"head");
    head.setAttribute("aria-haspopup","menu");
    head.setAttribute("aria-controls","contextMenu");
    if(id===graph.entry)head.append(el("small","開始点"));
    if(n.python)head.append(el("small","Python"));
    head.ondblclick=()=>{
      if(["graph","each"].includes(interpretation.source) && interpretation.target)openSubgraph(interpretation.target);
    };
    head.onpointerdown=e=>{
      if(e.button!==0)return;
      e.preventDefault();head.focus({preventScroll:true});selectNode(card);
      const startLeft=card.offsetLeft,startTop=card.offsetTop;
      const x=e.clientX,y=e.clientY;head.setPointerCapture(e.pointerId);
      const [startX,startY]=canvasPoint(x,y);
      let dragged=false;
      head.onpointermove=ev=>{
        if(!dragged && Math.hypot(ev.clientX-x,ev.clientY-y)<4)return;
        const [nextX,nextY]=canvasPoint(ev.clientX,ev.clientY);
        dragged=true;n.xy=[Math.max(4,startLeft+nextX-startX),Math.max(4,startTop+nextY-startY)];
        layoutBoard();
      };
      head.onlostpointercapture=()=>{
        head.onpointermove=null;
      };
    };
    let signature=sig(n);
    const ports=el("div");ports.className="ports";
    if(interpretation.source==="match_text")ports.classList.add("match-ports");
    card.append(head);
    const effect=cardEffect(interpretation);
    if(effect){
      const note=el("small",effect);note.className="card-effect";
      card.append(note);
    }
    if(interpretation.source==="component" && editableComponentSettings(interpretation.target).length){
      card.classList.add("component-card");
      card.append(inlineParameters(n,card,()=>{
        const next=sig(n);
        if(JSON.stringify(next)===JSON.stringify(signature))return;
        signature=next;
        drawPorts(ports,card,n,signature);
        wires();
        inspect();
      }));
    }else if(interpretation.source==="each"){
      card.classList.add("component-card");
      card.append(rowProcessingFields(n,card));
    }else if(isAgentCard(interpretation,graph)){
      card.classList.add("component-card");
      const params=el("div");params.className="node-parameters";
      params.onfocusin=()=>selectNode(card);
      const title="エージェントへの指示";
      const manual=fieldArea=>{
        const control=el("textarea");
        control.value=n.agent_settings?.prompt ?? "";
        control.placeholder="空欄ならフローの入力を使用";
        control.oninput=()=>{
          n.agent_settings ??= {};
          n.agent_settings.prompt=control.value;
        };
        compactParameterField(fieldArea,title,control);
      };
      if(meta.agent_parameter_bindings?.includes("prompt")){
        parameterSlot(params,card,n,"prompt",title,manual,"message");
      }else manual(params);
      card.append(params);
    }
    drawPorts(ports,card,n,signature);
    card.append(ports);
    if(interpretation.source==="graph"){
      if(isAgentCard(interpretation,graph)){
        const settings=btn("エージェント設定",()=>agentCardDialog(n),"subgraph-link agent-card-settings");
        settings.setAttribute("aria-haspopup","dialog");
        card.append(settings);
      }
      card.append(btn(subgraphAction(interpretation,graph),()=>openSubgraph(interpretation.target),"subgraph-link"));
    }
    area.append(card);
    cardSizes.observe(card);
  }
  $("hint").textContent=armed?"接続先の入力端子またはパラメータの端子をクリック · Esc で取消":"ホイールで拡大・縮小 ／ 右ドラッグで表示を移動 ／ 右クリックで操作";
  layoutBoard();
  inspect();
}
function wires(){
  const svg=$("wires"), base=$("board").getBoundingClientRect();svg.replaceChildren();
  const inputs=new Map([...$("nodes").querySelectorAll("[data-input], [data-chat-source]")].map(
    element=>[element.dataset.input ?? element.dataset.chatSource,element]));
  const parameterInputs=new Map();
  for(const pin of $("nodes").querySelectorAll("[data-bound-input]")){
    const group=pin.closest("details");
    if(group && !group.open)continue;
    const target=pin.dataset.boundInput;
    if(!parameterInputs.has(target))parameterInputs.set(target,[]);
    parameterInputs.get(target).push(pin);
  }
  for(const o of document.querySelectorAll("[data-output]")){
    const target=g().nodes[o.dataset.output].edges[o.dataset.key];
    if(!inputs.has(target))continue;
    const a=o.getBoundingClientRect();
    const x=(a.right-base.left)/canvasZoom-8, y=(a.top-base.top+a.height/2)/canvasZoom;
    for(const pin of parameterInputs.get(target) ?? [inputs.get(target)]){
      const b=pin.getBoundingClientRect(), Y=(b.top-base.top+b.height/2)/canvasZoom;
      const X=(b.left-base.left)/canvasZoom+(pin.hasAttribute("data-bound-input")?b.width/2/canvasZoom:8);
      const path=document.createElementNS("http://www.w3.org/2000/svg","path"),bend=Math.max(48,Math.abs(X-x)*.48);
      path.setAttribute("d",`M ${x} ${y} C ${x+bend} ${y}, ${X-bend} ${Y}, ${X} ${Y}`);
      path.setAttribute("fill","none");path.setAttribute("stroke-width","2");svg.append(path);
    }
  }
}
function definitionIds(){
  return Object.keys(doc.node_definitions).sort((a,b)=>
    doc.node_definitions[a].name.localeCompare(doc.node_definitions[b].name,"ja"));
}
function legacyDefinition(i){
  if(i.source==="component"){
    const spec=meta.components[i.target];
    return spec.legacy || Object.entries(spec.legacy_choices).some(([key,values])=>values.includes(i.settings?.[key]));
  }
  return i.source==="request" || i.source==="match_text" ||
    (i.source==="service" && !Object.hasOwn(meta.services,i.target)) ||
    (i.source==="graph" && doc.graphs[i.target]?.internal);
}
function compatibleDefinitions(currentId){
  return definitionIds().filter(id=>{
    const i=doc.node_definitions[id].interpretation;
    return (id===currentId || !legacyDefinition(i)) && (i.source!=="exit" || sameType(i.input,g().out));
  });
}
function outputTypes(outputs){
  return [...new Set(Object.values(outputs).map(dataType))].join(" / ");
}
function cardSignature(interpretation,input,output){
  return isChatInput(interpretation)?`出力 · ${output}`:[dataType(input),output].filter(Boolean).join(" → ");
}
function definitionPicker(ids, id, change){
  return select(ids,id,change,key=>{
    const definition=doc.node_definitions[key];
    const {input,outputs}=resolveDefinition(definition);
    return `${definition.name} · ${cardSignature(definition.interpretation,input,outputTypes(outputs) || "グラフの結果")}`;
  });
}
function switchSidebar(panel){
  const sidebar=$("sidebar");
  sidebar.hidden=!panel;
  for(const button of document.querySelectorAll("[data-sidebar]")){
    const active=button.dataset.sidebar===panel;
    button.setAttribute("aria-expanded",String(active));
    $(button.dataset.sidebar).hidden=!active;
  }
  if(panel==="cardPanel")drawCardLibrary();
  if(panel)sidebar.scrollTop=0;
  wires();
}
function showCardLibrary(){
  switchSidebar("cardPanel");
  $("cardSearch").focus();
}
function catalogDefinitionKey(definition){
  const i=definition.interpretation;
  if(definition.name==="LLM" && definition.output==="value" &&
     i.source==="request" && i.target==="LLM" && !i.fields && !i.save_as){
    return definitionKey({...definition,interpretation:{source:"component",target:"LLM",settings:{}}});
  }
  if(i.source!=="component")return definitionKey(definition);
  const settings={...meta.components[i.target].defaults,...i.settings};
  return definitionKey({...definition,interpretation:{...i,settings}});
}
function stockDefinitionId(definition){
  const key=catalogDefinitionKey(definition);
  const id=Object.keys(doc.node_definitions).find(id=>{
    const existing=doc.node_definitions[id];
    return existing.generated!==false && existing.interpretation.source===definition.interpretation.source &&
      catalogDefinitionKey(existing)===key;
  });
  return id ?? addDefinition(definition);
}
function placeStockDefinition(definition,options){
  return placeNode(stockDefinitionId(definition),options);
}
function drawCardLibrary(){
  const searchText=text=>text.normalize("NFKC").toLocaleLowerCase("ja");
  const query=searchText($("cardSearch").value).trim().split(/\s+/).filter(Boolean);
  const catalogKeys=new Set();
  function definitionItem(definition, place, edit){
    const {input,outputs}=resolveDefinition(definition);
    return {name:definition.name,signature:cardSignature(definition.interpretation,input,outputTypes(outputs)),
      effect:cardEffect(definition.interpretation),place,edit};
  }
  function builtIn(node){
    const definition=definitionFromInstruction(node,g());
    catalogKeys.add(catalogDefinitionKey(definition));
    return definitionItem(definition,()=>placeStockDefinition(definition,{fromLibrary:true}));
  }
  const component=target=>builtIn({op:"Apply",ref:"@component",component:target,settings:initialComponentSettings(target)});
  const service=(name, options={})=>builtIn({op:"Apply",ref:"@service",service:name,...options});
  const operation=(ref, options={})=>builtIn({op:"Apply",ref,...options});
  const branches={branches:true}, keep={keep:true};
  const graph=g();
  const agent={name:"AI エージェント",signature:"text → text",place:addLibraryAgent};
  const groups=[
    ["AIに聞く／任せる",[component("LLM"),...(!graph.ai_agent && !graph.agent_body?[agent]:[]),component("PromptTemplate")]],
    ["データを加工・検証する",["DataOperations","GetField","SetField","TypeConvert","StructuredOutput","MessageHistory"].map(component)],
    ["分岐・繰り返す",[component("IfElse"),builtIn({op:"ForEach",row_python:defaultRowScript})]],
    ["人に確認する",[component("Question"),service("HumanInput"),service("Human")]],
    ["ツールを呼ぶ",[{name:"登録ツールを選ぶ",place:()=>toolDialog()},
      service("AgentToolCatalog"),service("AgentMcpResources")]],
    ["記憶を読む・書く",[service("AgentRecall"),service("AgentRemember"),
      service("Recall"),service("Retain")]],
    ["入力と出力",[component("ChatInput"),component("ReadFileText"),builtIn({op:"Return"})]],
  ];
  const internal=graph.ai_agent || graph.agent_body || graph.in==="ToolQueue" || graph.in==="ToolRequest";
  const agentParts=[
    ["エージェント内部 · プロンプトと Skill",[operation("text_to_turn"),service("AgentPreview",branches),
      service("AgentSkillCatalog"),service("AgentSkillPrompt"),service("AgentSelectSkills"),service("AgentLoadSkills"),
      service("AgentBuildMessages")]],
    ["エージェント内部 · モデルとツール",[service("AgentModel",branches),operation("route_agent_tool",branches),
      service("AgentToolGate",branches),service("AgentApproveTool",branches),service("AgentRunTool",keep),
      operation("skipped_tool",keep),operation("make_graph_call"),service("CallGraphTool"),
      operation("bad_graph_args",keep),operation("node_tool_result"),service("AgentRecordTool",branches),
      service("AgentCheckBudget",branches),operation("tool_output"),operation("decline_tools"),service("AgentValidate")]],
  ];
  if(internal)groups.push(...agentParts);
  const subgraphs=Object.keys(doc.graphs)
    .filter(name=>{
      const graph=doc.graphs[name];
      return name!==current && !graph.ai_agent && !graph.agent_body && !graph.tool && !graph.internal;
    })
    .sort((a,b)=>graphName(a).localeCompare(graphName(b),"ja"))
    .map(name=>builtIn({op:"Apply",ref:name}));
  const custom=compatibleDefinitions().flatMap(id=>{
    const definition=doc.node_definitions[id];
    if(definition.generated===true ||
       (definition.generated===undefined && catalogKeys.has(catalogDefinitionKey(definition))))return [];
    return [definitionItem(definition,()=>placeNode(id,{fromLibrary:true}),()=>definitionDialog(id))];
  });
  groups.push(["作成済みのカード・グラフ",[...custom,...subgraphs]]);
  const library=$("cardLibrary"), sections=[];
  for(const [name,items] of groups){
    const matches=items.filter(item=>{
      const text=searchText([name,item.name,item.signature,item.effect].join(" "));
      return query.every(term=>text.includes(term));
    });
    if(!matches.length)continue;
    const group=el("details");
    group.className="card-group";
    group.open=Boolean(query.length)||openCardGroups.has(name);
    group.ontoggle=()=>{
      if(query.length || !group.isConnected)return;
      if(group.open)openCardGroups.add(name);else openCardGroups.delete(name);
    };
    group.append(el("summary",name));
    const list=el("div");list.className="sidebar-list";
    for(const item of matches){
      const row=el("div");row.className="library-row";
      const add=btn(item.name,item.place,"library-card");
      const description=[item.signature,item.effect].filter(Boolean).join(" ／ ");
      if(description)add.append(el("small",description));
      row.append(add);
      if(item.edit){
        const edit=btn("編集",item.edit,"library-edit");
        edit.setAttribute("aria-label",item.name+" の定義を編集");
        row.append(edit);
      }
      list.append(row);
    }
    group.append(list);
    sections.push(group);
  }
  if(!sections.length){
    const empty=el("p","一致するカードがありません");empty.className="sidebar-empty";
    sections.push(empty);
  }
  library.replaceChildren(...sections);
}
async function addLibraryAgent(event){
  if(addingAgent)return;
  addingAgent=true;
  const button=event.currentTarget;
  button.disabled=true;
  const target=current;
  const graphs=Object.fromEntries(Object.entries(doc.graphs).map(([id,graph])=>
    [id,{in:graph.in,out:graph.out,ai_agent:graph.ai_agent}]));
  try{
    const result=await api("agent-node",{graphs});
    if(current===target)placeGraphNode(result,{fromLibrary:true});
  }finally{
    addingAgent=false;
    button.disabled=false;
  }
}
function retainCompatibleWires(graph){
  for(const node of Object.values(graph.nodes)){
    const outputs=sig(node)[1];
    for(const [port,target] of Object.entries(node.edges)){
      if(!Object.hasOwn(outputs,port) || !graph.nodes[target] ||
         !acceptsInput(outputs[port],graph.nodes[target])){
        delete node.edges[port];
      }
    }
  }
}
function inspect(){
  const panel=$("inspector"),n=g().nodes[selected];
  panel.replaceChildren();
  if(!n){panel.textContent="キャンバスで設定したいノードを選んでください。";return;}
  const definition=nodeDefinition(n);
  const i=definition.interpretation;
  const [input,outputs]=sig(n);
  panel.append(el("small","選んだノードの処理と配線を設定します。画面上部の「保存」で記録します。"));
  const process=settingsSection(panel,"処理の設定");
  field(process,"ノード定義",definitionPicker(compatibleDefinitions(n.definition),n.definition,id=>{
    const next=doc.node_definitions[id].interpretation;
    if(next.source!==i.source || next.target!==i.target){
      delete n.agent_settings;
      delete n.parameter_bindings;
    }
    n.definition=id;
    delete n.parameter_overrides;
    delete n.row_processing;
    parameterDrafts.delete(n);
    expandedParameters.delete(n);
    armed=null;
    retainCompatibleWires(g());
    draw();
  }));
  process.append(btn("定義を編集",()=>definitionDialog(n.definition)),
    el("small","同じ定義を使うすべてのノードに反映されます。"),
    btn("Python スクリプトを編集",()=>pythonDialog(n)),
    el("small","選んだノードにだけPythonの処理を追加できます。"));
  if(isAgentCard(i))process.append(btn("エージェント設定",()=>agentCardDialog(n)));
  if(["graph","each"].includes(i.source) && i.target)process.append(btn(subgraphAction(i),()=>openSubgraph(i.target)));
  if(i.handler)process.append(btn("ハンドラを開く",()=>openSubgraph(i.handler)));

  const wiring=settingsSection(panel,"入出力と接続");
  if(i.fields)wiring.append(el("p",i.fields.from+" → "+nameOf(i.target)+" → "+i.fields.to));
  if(i.save_as)wiring.append(el("p","入力 → "+i.save_as.input+" ／ 結果 → "+i.save_as.result));
  if(!isChatInput(i)){
    wiring.append(el("p","入力型 · "+dataType(input)));
    const schema=canonicalType(input);
    if(typeShape(schema)!==schema)wiring.append(el("small","入力の形式 · "+typeLabel(schema)+"　"+typeDescription(input)));
  }
  if(i.source==="exit")wiring.append(el("p","グラフが返す型 · "+dataType(input)));
  if(i.source==="match_text"){
    wiring.append(el("p",`${i.field || "入力全体"}${i.trim ? "（前後の空白を除いて比較）" : ""}を上から照合し、最初に一致した端子に入力を渡します。`));
  }
  if(Object.keys(outputs).length)wiring.append(el("small","接続先には、その出力型を受け取れるノードが表示されます。"));
  for(const [port,type] of Object.entries(outputs)){
    const ids=Object.entries(g().nodes).filter(([id,target])=>acceptsInput(type,target) &&
      (id===n.edges[port] || !isChatInput(nodeDefinition(target).interpretation))).map(([id])=>id);
    const label=port==="next" && i.source!=="match_text"?"次へ":branchLabel(i,input,port);
    field(wiring,`接続先 · ${label} ／ 出力型 · ${dataType(type)}`,
      select(["",...ids],n.edges[port]||"",target=>{
        if(target)n.edges[port]=target;else delete n.edges[port];
        draw();
      },target=>{
        if(!target)return "未接続";
        const definition=nodeDefinition(g().nodes[target]);
        const label=isChatInput(definition.interpretation)?"":`${typeName(sig(g().nodes[target])[0])} 入力 · `;
        return `${definition.name} · ${label}${target}`;
      }));
    if(!ids.length)wiring.append(el("small","この型を受け取るノードがありません。"));
    if(Object.keys(outputs).length>1 && confirmationInsertion(n,port)){
      wiring.append(btn(`${label}の配線に人に確認を挿入`,()=>confirmationDialog(selected,port)));
    }
  }
  const graphActions=settingsSection(panel,"グラフ操作");
  const actions=el("div");actions.className="actions";
  actions.append(btn("開始点にする",setStartNode),btn("削除",removeNode));graphActions.append(actions);
}
function confirmationInsertion(source,port){
  const target=g().nodes[source.edges[port]], type=sig(source)[1][port];
  if(!target || !type || !(connects(type,"Text") || connects(type,"Message")) || !acceptsInput("Text",target))return null;
  return {source,port,target:source.edges[port]};
}
function confirmationDialog(sourceId,port){
  const node=g().nodes[sourceId], insert=confirmationInsertion(node,port);
  if(!insert)return;
  const question=definitionFromInstruction({op:"Apply",ref:"@component",component:"Question",settings:{}},g());
  const answer=definitionFromInstruction({op:"Apply",ref:"@service",service:"HumanInput"},g());
  const from=nodeDefinition(node), target=nodeDefinition(g().nodes[insert.target]);
  const [input,outputs]=sig(node);
  const label=key=>key==="next"?"次へ":branchLabel(from.interpretation,input,key);
  const {area,show}=creator("配線に人に確認を挿入","挿入する");
  area.append(el("p",`${from.name}（${label(port)}） → ${question.name} → ${answer.name} → ${target.name}`),
    el("p","人の回答を待ち、選ばれた回答を接続先に渡します。"));
  const retained=Object.keys(outputs).filter(key=>key!==port);
  if(retained.length){
    const list=el("ul");
    for(const key of retained){
      const target=g().nodes[node.edges[key]];
      list.append(el("li",`${label(key)} → ${target?nodeDefinition(target).name:"未接続"}`));
    }
    area.append(el("p","そのまま使う分岐"),list);
  }
  show(()=>{
    placeNode([question,answer].map(stockDefinitionId),{fromLibrary:true,insert});
    say("人に確認を挿入しました");
  });
}
function creator(title, action, {danger=false}={}){
  const box=$("creator"),area=$("fields");
  area.replaceChildren();
  $("dialogTitle").textContent=title;
  $("creatorError").textContent="";
  const submit=$("create");
  submit.textContent=action;
  submit.classList.toggle("primary",!danger);
  submit.classList.toggle("danger",danger);
  submit.disabled=false;
  return {area, show(make){
    submit.onclick=async function onCreate(event){
      event.preventDefault();
      submit.disabled=true;
      try{await make();if(submit.onclick===onCreate)box.close();}
      catch(error){if(submit.onclick===onCreate)$("creatorError").textContent=error.message;}
      finally{if(submit.onclick===onCreate)submit.disabled=false;}
    };
    box.showModal();
  }};
}
function agentCardDialog(node){
  const {area,show}=creator("エージェントカードの設定","適用");
  area.append(el("small","このAIエージェントカードに使うモデルやツールを設定します。「適用」のあと、画面上部の「保存」で記録します。"));
  const modelSettings=settingsSection(area,"モデルと呼び出し上限");
  const defaults={...meta.agent_defaults,...doc.agent};
  const settings=node.agent_settings ?? {};
  const values={...defaults,...settings};
  const model=el("input"), models=el("datalist"), modelStatus=el("small");
  models.id="agent-model-options";
  model.setAttribute("list",models.id);
  model.placeholder="既定のモデル";model.value=settings.model ?? "";
  modelStatus.setAttribute("role","status");
  function showModels(data){
    models.replaceChildren(...data.models.map(id=>new Option(id)));
    model.placeholder="既定 · "+data.default_model;
  }
  if(meta.agent_models)showModels(meta.agent_models);
  field(modelSettings,"モデル",model);
  modelSettings.append(models,btn("モデル一覧を取得",async()=>{
    modelStatus.textContent="取得中…";
    try{
      meta.agent_models=await api("agent-models",{});
      showModels(meta.agent_models);
      modelStatus.textContent=meta.agent_models.models.length
        ? "モデル欄から選択できます" : "一覧は空です。モデルIDを直接入力できます";
    }catch(error){modelStatus.textContent=error.message;}
  }),modelStatus);
  const limit=el("input");limit.type="number";limit.min=1;limit.max=32;limit.required=true;
  limit.value=values.max_steps;
  field(modelSettings,"作業用LLMの呼び出し上限",limit);
  modelSettings.append(el("small","ツールの結果を受けてモデルに戻ると、もう1回分を使います。"));
  const toolGroup=el("fieldset");
  toolGroup.append(el("legend","ツール"));
  const toolFields=el("div"), defaultToolList=el("small");
  const selectTools=settingCheckbox(toolGroup,"許可するツールを指定",Object.hasOwn(settings,"tools"),showToolFields);
  const tools=el("textarea");tools.rows=3;
  const graphTools=Object.keys(doc.graphs).filter(name=>doc.graphs[name].as_tool===true).map(name=>"graph_"+name);
  const availableTools=[...new Set([...defaults.tools,...graphTools])];
  tools.value=(settings.tools ?? availableTools).join("\n");
  tools.placeholder="空欄でツールを無効にする";
  field(toolFields,"ツール名（1行に1件）",tools);
  defaultToolList.textContent=defaults.profile_tools?"プロファイルと登録済みグラフのツールを使用":
    availableTools.join("、") || "利用するツールはありません";
  toolGroup.append(toolFields,defaultToolList);area.append(toolGroup);
  function showToolFields(enabled){
    toolFields.hidden=!enabled;
    defaultToolList.hidden=enabled;
  }
  showToolFields(selectTools.checked);
  const schema=el("textarea");schema.rows=3;
  schema.value=values.output_schema===null?"":JSON.stringify(values.output_schema,null,2);
  schema.placeholder="空欄で検証しない";
  const answer=settingsSection(area,"回答の形式");
  field(answer,"回答の JSON Schema",schema);
  show(()=>{
    if(!limit.validity.valid)throw Error("モデル呼び出しの上限は1〜32の整数で指定してください");
    let outputSchema;
    try{outputSchema=agentSchema(schema.value);}
    catch{throw Error("出力スキーマを JSON オブジェクトで入力してください");}
    node.agent_settings={prompt:settings.prompt ?? "",model:model.value.trim(),
      max_steps:limit.valueAsNumber,output_schema:outputSchema};
    if(selectTools.checked)node.agent_settings.tools=settingNames(tools.value);
    say("エージェントカードの設定を適用しました");
  });
}
function newProjectDialog(){
  const {area,show}=creator("プロジェクトを作成","作成");
  const name=el("input");
  name.autofocus=true;
  name.required=true;
  field(area,"プロジェクト名",name);
  show(async()=>{
    const {project}=await api("projects",{title:name.value});
    location.href="/?project="+encodeURIComponent(project);
  });
}
async function pythonDialog(node){
  const definition=nodeDefinition(node);
  const i=definition.interpretation;
  if(i.source==="each" && Object.hasOwn(i,"python") && node.python===undefined)return rowPythonDialog(node);
  let initial=node.python, loadError;
  if(initial===undefined){
    try{initial=(await api("node-script",{source:i.source,target:i.target,fields:Boolean(i.fields)})).code;}
    catch(error){loadError="登録コードを読み込めませんでした。"+error.message;}
  }
  initial ??= "def run(value, settings):\n    return continue_with(value)\n";
  const {instruction,input,outputs,result}=resolveDefinition(definition);
  const {area,show}=creator("Python スクリプトを編集","適用");
  area.append(el("p",definition.name+" · 入力型 "+typeName(input)));
  if(instruction.op==="Case" || instruction.op==="MatchText" || (Object.keys(outputs).length && !Object.hasOwn(outputs,"next"))){
    const ports=Object.entries(outputs).map(([port,type])=>port+" → "+typeName(type)).join(" ／ ");
    area.append(el("p",'分岐を指定するには {"port": "端子ID", "value": 値} を返します。 '+ports));
  }else{
    area.append(el("p","置き換える結果の型 · "+typeName(result ?? input)));
  }
  if(i.source==="service" || (i.source==="component" && meta.components[i.target].effect)){
    area.append(el("p","prepare(value) が返した値を、このカードの処理に渡します。run(value) で結果を置き換えることもできます。"));
  }else if(i.source==="request"){
    area.append(el("p","request(value) を返すと、その値でカードの要求を実行し、結果を次のノードに渡します。"));
    if(i.fields)area.append(el("p",`入力元 settings["from"] は「${i.fields.from}」、結果の保存先は「${i.fields.to}」です。`));
  }
  area.append(el("p","continue_with(value) を返すと、その値を入力にして元の処理へ進みます。"));
  const code=pythonField(area,initial);
  const remove=btn("スクリプトを外す",()=>{code.value="";code.focus();});
  area.append(remove,el("small","「適用」でこのノードに反映し、画面上部の「保存」でプロジェクトに記録します。"));
  show(async()=>{
    const source=code.value;
    if(source===initial && node.python===undefined)return;
    if(source.trim()){
      await api("check-python",{source});
      node.python=source;
    }else{
      delete node.python;
    }
    draw();
    say("Python スクリプトの変更を反映しました");
  });
  if(loadError)$("creatorError").textContent=loadError;
}
function pythonField(area,source){
  const code=el("textarea");code.className="python-source";code.rows=12;
  code.spellcheck=false;code.autocapitalize="off";
  code.value=source;
  field(area,"Python スクリプト",code);
  return code;
}
function rowPythonDialog(node){
  const options=rowProcessing(node);
  const {area,show}=creator("各行のPythonを編集","適用");
  area.append(el("p","run(row, settings) に一行分のデータと設定を渡します。結果の一行を JSON オブジェクトとして返します。"));
  const code=pythonField(area,options.python);
  show(async()=>{
    await api("check-python",{source:code.value});
    node.row_processing={...options,python:code.value};
    draw();
  });
}
function rowProcessing(node){
  const i=doc.node_definitions[node.definition].interpretation;
  return {
    mode:Object.hasOwn(i,"python")?"python":"graph",
    graph:i.target??"",python:i.python??defaultRowScript,settings:i.settings??{},
    ...node.row_processing
  };
}
function rowGraphs(){
  return Object.keys(doc.graphs).filter(key=>{
    const graph=doc.graphs[key];
    return connects("JSON",graph.in) && connects(graph.out,"JSON");
  });
}
function createRowGraph(){
  let key="process_row", index=1;
  while(Object.hasOwn(doc.graphs,key) || Object.hasOwn(meta.ops,key))key="process_row_"+(++index);
  const row={in:"JSON",out:"JSON",entry:"end",nodes:{end:{op:"Return",edges:{}}}};
  doc.graphs[key]=row;
  loadDefinitions([row]);
  return key;
}
function rowProcessingFields(node,card){
  const options=rowProcessing(node), params=el("div");
  params.className="node-parameters";
  params.onfocusin=()=>selectNode(card);
  function update(changes,focusLabel){
    Object.assign(options,changes);
    node.row_processing={...options};
    if(focusLabel){
      draw();
      $("nodes").querySelector(`[data-node="${card.dataset.node}"] select[aria-label="${focusLabel}"]`)?.focus();
    }
  }
  field(params,"各行の処理",select(["python","graph"],options.mode,mode=>{
    parameterDrafts.get(node)?.delete("row_settings");
    update({mode},"各行の処理");
  },mode=>mode==="python"?"Python 関数":"サブグラフ"));
  if(options.mode==="graph"){
    field(params,"サブグラフ",select(["",...rowGraphs()],options.graph,graph=>{
      update({graph},"サブグラフ");
    },key=>key?graphName(key):"サブグラフを選択"));
    if(options.graph)params.append(btn("サブグラフを開く",()=>openSubgraph(options.graph),"subgraph-link"));
    params.append(btn("＋ 行のグラフを作成",()=>{
      update({graph:createRowGraph()});
      openSubgraph(options.graph);
    },"subgraph-link"));
  }else{
    const key="row_settings", spec={defaults:{row_settings:{}},choices:{}};
    const control=componentSettingControl(spec,key,options.settings,settings=>{
      parameterDrafts.get(node)?.delete(key);
      update({settings});
    },{
      raw:parameterDrafts.get(node)?.get(key),
      invalid(value){
        if(!parameterDrafts.has(node))parameterDrafts.set(node,new Map());
        parameterDrafts.get(node).set(key,value);
      }
    });
    compactParameterField(params,componentSettingLabels[key],control,raw=>parseComponentJson(spec,key,raw,true));
    params.append(btn("Python スクリプトを編集",()=>rowPythonDialog(node),"subgraph-link"));
  }
  return params;
}
function interpretationPicker(value, change, expanded=false){
  const picker=el("select"), choices=[];
  function group(label, source, targets){
    const set=el("optgroup");set.label=label;
    for(const [target,title] of targets){
      if(!expanded && !(source===value.source && target===value.target)){
        if(["tags","tag","plan","function","match_text"].includes(source))continue;
        if(source==="service")continue;
      }
      const option=el("option",title);
      option.value=String(choices.length);
      if(source===value.source && target===value.target)option.selected=true;
      choices.push({source,target});
      set.append(option);
    }
    if(set.children.length)picker.append(set);
  }
  const signatures=(entries,label=nameOf)=>entries.map(([key,[input,output]])=>[key,`${label(key)} · ${dataType(input)} → ${dataType(output)}`]);
  group("基本コンポーネント","component",Object.entries(meta.components).filter(([key,spec])=>
    !spec.legacy || (value.source==="component" && value.target===key)).map(([key,spec])=>{
    const {input,outputs}=componentPorts(key,initialComponentSettings(key));
    return [key,`${spec.label} · ${cardSignature({source:"component",target:key},input,outputTypes(outputs))}`];
  }));
  group("登録関数","function",signatures(Object.entries(meta.ops)));
  group("繰り返し","each",[[undefined,"各行を処理 · Python 関数"],
    ...rowGraphs().map(key=>[key,"各行を処理 · "+graphName(key)]),["","各行を処理 · 行のグラフを作成"]]);
  const services={...meta.services};
  if(value.source==="service")services[value.target]=meta.effects[value.target];
  group("実行カード","service",signatures(Object.entries(services)));
  if(value.source==="request")group("旧形式","request",signatures([[value.target,meta.effects[value.target]]]));
  group("サブグラフ","graph",signatures(Object.entries(doc.graphs)
    .filter(([key,graph])=>!graph.internal || (value.source==="graph" && value.target===key))
    .map(([key,graph])=>[key,[graph.in,graph.out]]),graphName));
  group("タグ付きの値","tags",Object.entries(meta.sums).map(([key,branches])=>
    [key,`${nameOf(key)} · ${key} → ${outputTypes(branches)}`]));
  if(value.source==="match_text")group("旧形式","match_text",[[undefined,"文字列で分岐"]]);
  group("タグを付ける","tag",Object.keys(meta.sums).map(type=>[type,typeName(type)]));
  group("手順","plan",[[undefined,"入力された手順を実行"]]);
  if(value.source==="tool_request")group("ツール","tool_request",[[value.target,`ツール名を付ける · ${value.target}`]]);
  group("グラフの出力","exit",[[undefined,"グラフの結果として返す"]]);
  if(!expanded)picker.add(new Option("その他の処理を表示…","@more"));
  picker.onchange=()=>{
    if(picker.value!=="@more")return change(choices[Number(picker.value)]);
    const all=interpretationPicker(value,change,true);
    all.setAttribute("aria-label","処理");picker.replaceWith(all);all.focus();
  };
  return picker;
}
const componentSettingLabels={
  input_type:"入力型",output_type:"出力型",template:"テンプレート",system:"システムプロンプト",
  target:"テンプレート結果を書き込むフィールド",use_run_skill:"組み込みの判断方針をシステムプロンプトに加える",
  role:"話者（空欄は全員）",mode:"テキスト化の方法",separator:"行の区切り",operation:"操作",
  schema:"JSON Schema",path:"フィールドのパス（JSON 配列）",keys:"対象のキー（JSON 配列）",
  ports:"各端子から渡すフィールド（type と path）",fallback:"フィールドがないときの値（JSON）",
  fields:"フィールドの設定（JSON オブジェクト）",field:"照合する列",value:"照合する値（JSON）",
  operator:"比較方法",match:"比較する文字列",trim:"前後の空白を除く",case_sensitive:"大文字・小文字を区別する",
  true_result:"一致時に返すテキスト（JSON 文字列、null は元の値）",
  false_result:"不一致時に返すテキスト（JSON 文字列、null は元の値）",
  actions:"回答の選択肢（JSON 配列）",row_settings:"Pythonの設定（JSON）"
};
const primaryParameters={
  PromptTemplate:["template","output_type","system"],
  Parser:["mode","template"],
  DataOperations:["operation"],
  GetField:["path","output_type"],
  SetField:["path","merge","field","value","output_type"],
  IfElse:["operator","match"],
  StructuredOutput:["schema"],
  Question:["text","actions"],
  HumanConfirmation:["text","actions"],
  MessageHistory:["role"]
};
function componentSettingName(target,key){
  if(["Question","HumanConfirmation"].includes(target) && key==="text")return "質問文";
  if(target==="SetField"){
    const names={field:"単一のフィールド名",path:"書き込み先のパス（空配列は入力全体）",
      value:"書き込む値（JSON）",merge:"値の各フィールドを書き込む"};
    if(Object.hasOwn(names,key))return names[key];
  }
  return componentSettingLabels[key]??key;
}
const invalidSettingJson="設定に合う JSON を入力してください";
function parseComponentJson(spec,key,raw,inline){
  const value=JSON.parse(raw);
  const defaultValue=spec.defaults[key];
  if(inline && defaultValue!==null &&
     (value===null || typeof value!=="object" || Array.isArray(value)!==Array.isArray(defaultValue)))throw Error(invalidSettingJson);
  if(inline && key==="ports" && Object.entries(value).some(([port,binding])=>
    !Object.hasOwn(spec.outputs,port) || typeof binding?.type!=="string" || !binding.type.trim() ||
    !Array.isArray(binding.path)))throw Error(invalidSettingJson);
  return value;
}
function isTextParameter(spec,key){
  return key==="text" || typeof spec.defaults[key]==="string";
}
function promptOutputPicker(control,settings){
  const choices=settings.target?[settings.input_type]:["Text","Message"];
  if(!choices.includes(settings.output_type))settings.output_type=choices[0];
  const labels={Text:"Text（本文）",Message:"Message（本文とシステム指示）"};
  control.replaceChildren(...choices.map(type=>new Option(labels[type] ?? typeName(type),type)));
  control.value=settings.output_type;
  control.disabled=Boolean(settings.target);
}
function componentSettingControl(spec,key,value,update,inline){
  const defaultValue=spec.defaults[key];
  if(spec.choices[key] || key.endsWith("_type")){
    if(!key.endsWith("_type")){
      const retired=spec.legacy_choices?.[key] ?? [];
      return select(spec.choices[key].filter(option=>option===value || !retired.includes(option)),
        value,update,option=>option||"全員");
    }
    const types=spec.choices[key] ?? [...new Set([...meta.types,
      ...Object.values(doc.graphs).flatMap(graph=>[graph.in,graph.out]),value,
      ...Object.values(doc.node_definitions).flatMap(definition=>{
        const {input,outputs}=resolveDefinition(definition);
        return [input,...Object.values(outputs)];
      })].filter(Boolean))];
    return typePicker(types,value,update);
  }
  if(typeof defaultValue==="boolean"){
    const control=el("input");control.type="checkbox";control.checked=value;
    control.onchange=()=>update(control.checked);
    return control;
  }
  if(isTextParameter(spec,key)){
    const control=el(inline || ["template","system","separator","text"].includes(key)?"textarea":"input");
    control.value=value ?? "";
    if(defaultValue===null)control.placeholder="空欄なら入力を使用";
    control.oninput=()=>update(defaultValue===null && control.value===""?null:control.value);
    return control;
  }
  const control=el("textarea");
  control.rows=2;control.value=inline?.raw ?? JSON.stringify(value,null,inline?0:2);
  if(inline?.raw!==undefined)control.setCustomValidity(invalidSettingJson);
  control.oninput=()=>{
    let next;
    try{
      next=parseComponentJson(spec,key,control.value,inline);
    }catch{
      control.setCustomValidity(invalidSettingJson);
      inline?.invalid(control.value);
      return;
    }
    control.setCustomValidity("");
    update(next);
  };
  return control;
}
function openParameterEditor(control,title,parse){
  const dialog=$("parameterDialog"), editor=$("parameterText"), form=$("parameterForm");
  $("parameterTitle").textContent=title+"を編集";
  editor.value=parse && control.validity.valid
    ? JSON.stringify(parse(control.value),null,2) : control.value;
  editor.setCustomValidity("");
  editor.setSelectionRange(0,0);
  editor.oninput=()=>editor.setCustomValidity("");
  form.onsubmit=event=>{
    event.preventDefault();
    let value=editor.value;
    if(parse){
      try{value=JSON.stringify(parse(value));}
      catch{
        editor.setCustomValidity(invalidSettingJson);
        editor.reportValidity();
        return;
      }
    }
    control.value=value;
    control.dispatchEvent(new Event("input",{bubbles:true}));
    dialog.close();
  };
  dialog.showModal();
  editor.scrollTop=editor.scrollLeft=0;
}
function compactParameterField(parent,title,control,parse){
  const item=el("div"), label=el("label",title), row=el("div"), preview=el("span");
  item.className="parameter-field";
  label.htmlFor=control.id="parameter-"+crypto.randomUUID();
  row.className="parameter-row";
  preview.className="parameter-preview";
  preview.setAttribute("aria-hidden","true");
  control.rows=1;
  control.wrap="off";
  control.spellcheck=false;
  const updatePreview=()=>{preview.textContent=control.value;};
  control.addEventListener("input",updatePreview);
  updatePreview();
  const expand=btn("",()=>openParameterEditor(control,title,parse),"parameter-expand");
  expand.title=title+"を拡大して編集";
  expand.setAttribute("aria-label",expand.title);
  expand.setAttribute("aria-haspopup","dialog");
  expand.setAttribute("aria-controls","parameterDialog");
  row.append(control,preview,expand);
  item.append(label,row);
  parent.append(item);
}
function parameterIsBound(node,key){
  return Object.hasOwn(node.parameter_bindings ?? {},key);
}
function acceptParameterWire(node,id,from,source,port){
  if(acceptsInput(from,node))return true;
  const {interpretation:i,output}=nodeDefinition(node);
  // A prompt without a write-back field can format either kind of text input.
  if(i.source!=="component" || i.target!=="PromptTemplate" || i.settings?.target || output==="withInput" ||
     !["Text","Message"].includes(canonicalType(from)))return false;
  const graph=g();
  if(graph.entry===id && !connects(graph.in,from))return false;
  const anotherInput=Object.entries(graph.nodes).some(([origin,previous])=>
    Object.entries(previous.edges).some(([label,target])=>target===id &&
      (origin!==source || label!==port) && !connects(sig(previous)[1][label],from)));
  if(anotherInput)return false;
  node.parameter_overrides ??= {};
  node.parameter_overrides.input_type=from;
  return true;
}
function parameterSlot(parent,card,node,key,title,manual,recordField=null){
  const id=card.dataset.node, bound=parameterIsBound(node,key);
  const slot=el("div");slot.className="parameter-slot";
  slot.dataset.parameter=key;
  const pin=btn("",()=>{
    if(armed){
      const [source,port]=armed, previous=g().nodes[source], from=sig(previous)[1][port];
      if(!acceptParameterWire(node,id,from,source,port)){
        reportWireMismatch(from,sig(node)[0]);
        return;
      }
      previous.edges[port]=id;
      armed=null;
    }else if(bound){
      useManualInput();
      return;
    }
    node.parameter_bindings ??= {};
    node.parameter_bindings[key] ??= recordField && dataType(sig(node)[0])==="JSON"?[recordField]:[];
    redraw();
  },"parameter-port");
  pin.title=armed?title+"に接続":title+(bound?"を手入力に戻す":"を前のノードから受け取る");
  pin.setAttribute("aria-label",pin.title);
  pin.setAttribute("aria-pressed",String(bound));
  pin.classList.toggle("connection-target",Boolean(armed));
  if(bound){
    pin.dataset.boundInput=id;
    const source=el("input");
    source.value=node.parameter_bindings[key].map(part=>String(part).replace(/[.\\]/g,"\\$&")).join(".");
    source.placeholder="入力全体（空欄）";
    source.title="フィールド名を指定。入れ子は a.b のように入力";
    source.oninput=()=>{
      const path=source.value.trim();
      const parts=path?[""]:[];
      for(const token of path.match(/\\.|[^\\]|\\$/g) ?? []){
        if(token===".")parts.push("");
        else parts[parts.length-1]+=token.length===2?token[1]:token;
      }
      node.parameter_bindings[key]=parts;
    };
    slot.classList.add("parameter-bound");
    field(slot,title+" · 前のノード",source);
    slot.append(btn("手入力に戻す",useManualInput,"parameter-manual"));
  }else manual(slot);
  slot.append(pin);
  parent.append(slot);
  function useManualInput(){
    delete node.parameter_bindings[key];
    if(!Object.keys(node.parameter_bindings).length)delete node.parameter_bindings;
    redraw();
  }
  function redraw(){
    draw();
    const newCard=[...$("nodes").children].find(element=>element.dataset.node===id);
    const newSlot=newCard.querySelector(`[data-parameter="${key}"]`);
    newSlot.querySelector("input,textarea,select,button")?.focus({preventScroll:true});
  }
}
function inlineParameters(node,card,updatePorts){
  const {target,settings}=doc.node_definitions[node.definition].interpretation;
  const spec=meta.components[target], defaults={...spec.defaults,...settings};
  const values={...defaults,...node.parameter_overrides};
  const primary=primaryParameters[target] ?? Object.keys(defaults);
  const rest=Object.keys(defaults).filter(key=>!primary.includes(key));
  const params=el("div");params.className="node-parameters";
  params.onfocusin=()=>selectNode(card);
  let promptOutput;
  function storeOverride(key,value){
    if(JSON.stringify(value)===JSON.stringify(defaults[key])){
      if(node.parameter_overrides){
        delete node.parameter_overrides[key];
        if(!Object.keys(node.parameter_overrides).length)delete node.parameter_overrides;
      }
    }else{
      node.parameter_overrides ??= {};
      node.parameter_overrides[key]=value;
    }
  }
  function add(parent,key){
    const title=componentSettingName(target,key);
    function manual(fieldArea){
      function update(value){
        parameterDrafts.get(node)?.delete(key);
        values[key]=value;
        storeOverride(key,value);
        if(promptOutput && ["target","input_type","output_type"].includes(key)){
          promptOutputPicker(promptOutput,values);
          storeOverride("output_type",values.output_type);
        }
        if(key.endsWith("_type") || key==="ports" || (promptOutput && key==="target"))updatePorts();
      }
      if(target==="PromptTemplate" && key==="output_type"){
        promptOutput=select([],values[key],update);
        promptOutputPicker(promptOutput,values);
        field(fieldArea,title,promptOutput);
        return;
      }
      const control=componentSettingControl(spec,key,values[key],update,{
        raw:parameterDrafts.get(node)?.get(key),
        invalid(raw){
          if(!parameterDrafts.has(node))parameterDrafts.set(node,new Map());
          parameterDrafts.get(node).set(key,raw);
        }
      });
      if(control.tagName==="TEXTAREA"){
        const parse=isTextParameter(spec,key)?null:raw=>parseComponentJson(spec,key,raw,true);
        compactParameterField(fieldArea,title,control,parse);
      }else field(fieldArea,title,control);
    }
    if(spec.bindable?.includes(key)){
      const fromRecord=["string","boolean"].includes(typeof spec.defaults[key]) || spec.defaults[key]===null;
      parameterSlot(parent,card,node,key,title,manual,fromRecord?key:null);
    }else manual(parent);
  }
  for(const key of primary)add(params,key);
  if(rest.length){
    const more=el("details");
    more.open=expandedParameters.has(node);
    more.ontoggle=()=>{if(more.open)expandedParameters.add(node);else expandedParameters.delete(node);};
    more.append(el("summary","詳細設定"));
    for(const key of rest)add(more,key);
    params.append(more);
  }
  return params;
}
function componentSettings(behavior, interpretation, refresh){
  const spec=meta.components[interpretation.target], settings=interpretation.settings;
  if(Object.hasOwn(spec.defaults,"template")){
    behavior.append(el("small","{フィールド名} で値を埋め込みます。{input} は入力全体です。"));
  }
  if(interpretation.target==="DataOperations"){
    behavior.append(el("small",'get は ["名前", 0] のようなパス、map は {"列名": ["参照元"]} のような設定を使います。'));
  }
  let promptOutput;
  for(const key of editableComponentSettings(interpretation.target)){
    const defaultValue=spec.defaults[key];
    const value=Object.hasOwn(settings,key)?settings[key]:defaultValue, label=componentSettingName(interpretation.target,key);
    if(interpretation.target==="PromptTemplate" && key==="output_type"){
      promptOutput=select([],value,next=>{settings.output_type=next;refresh(label);});
      promptOutputPicker(promptOutput,{...spec.defaults,...settings});
      field(behavior,label,promptOutput);
      continue;
    }
    const control=componentSettingControl(spec,key,value,next=>{
      settings[key]=next;
      if(promptOutput && key==="target"){
        const values={...spec.defaults,...settings};
        promptOutputPicker(promptOutput,values);
        settings.output_type=values.output_type;
      }
      if(interpretation.target==="PromptTemplate" && key==="input_type" && settings.target)settings.output_type=next;
      if(spec.choices[key] || key.endsWith("_type"))refresh(label);
    });
    if(promptOutput && key==="target")control.onchange=()=>refresh();
    field(behavior,label,control);
  }
}
function definitionDialog(id){
  const original=doc.node_definitions[id];
  const draft=original?structuredClone(original):{
    name:"",interpretation:{source:"component",target:"PromptTemplate",settings:initialComponentSettings("PromptTemplate")},
    output:"value"
  };
  const {area,show}=creator(original?"ノード定義を編集":"ノード定義を作成",original?"更新":"作成");
  const name=el("input");name.value=draft.name;
  field(area,"定義名",name);
  const input=el("fieldset"), behavior=el("fieldset"), output=el("fieldset");
  const ruleInputs=new Map();
  area.append(input,behavior,output);
  function refresh(focusLabel){
    const i=draft.interpretation;
    input.hidden=isChatInput(i);
    input.replaceChildren(el("legend","入力"));
    behavior.replaceChildren(el("legend","解釈"));
    output.replaceChildren(el("legend","出力"));
    const signature=resolveDefinition(draft);
    if(i.source==="plan"){
      typeField(input,"手順が受け取る型",meta.types,i.input,type=>{i.input=type;refresh("手順が受け取る型");});
      typeField(output,"手順が返す型",meta.types,i.output,type=>{i.output=type;refresh("手順が返す型");});
    }else if(i.source==="exit"){
      const types=[...new Set([...meta.types,...Object.values(doc.graphs).map(graph=>graph.out)])];
      typeField(input,"入力型",types,i.input,type=>{i.input=type;refresh("入力型");});
    }
    if(i.source!=="exit" && !input.hidden)input.append(el("p",typeName(signature.input)));
    field(behavior,"処理",interpretationPicker(i,value=>{
      draft.interpretation=value;
      draft.output="value";
      if(value.source==="plan")Object.assign(value,{input:meta.types[0],output:meta.types[0],needs:[]});
      if(value.source==="exit")value.input=g().out;
      if(value.source==="match_text")Object.assign(value,{input:"Text",field:"",trim:false,
        rules:[{label:"match",mode:"exact",values:[""]}]});
      if(value.source==="tag")value.tag=Object.keys(meta.sums[value.target])[0];
      if(value.source==="each" && !name.value.trim())name.value="各行を処理";
      if(value.source==="each" && value.target===undefined)Object.assign(value,{python:defaultRowScript,settings:{}});
      if(["request","service"].includes(value.source) && meta.sums[meta.effects[value.target][1]])draft.output="branches";
      if(value.source==="component"){
        value.settings=initialComponentSettings(value.target);
        if(!name.value.trim() || name.value===meta.components[i.target]?.label)name.value=meta.components[value.target].label;
      }
      refresh("処理");
    }));
    if(i.source==="tag"){
      field(behavior,"付けるタグ",select(Object.keys(meta.sums[i.target]),i.tag,tag=>{
        i.tag=tag;refresh("付けるタグ");
      },tag=>portName(i.target,tag)));
    }
    if(i.source==="match_text"){
      typeField(input,"入力型",meta.types,i.input,type=>{i.input=type;refresh("入力型");});
      const key=el("input");key.value=i.field;key.placeholder="空欄なら入力全体";
      key.oninput=()=>{i.field=key.value;};
      field(input,"照合するフィールド名",key);
      const trim=el("input");trim.type="checkbox";trim.checked=i.trim;
      trim.onchange=()=>{i.trim=trim.checked;};
      field(input,"比較時に前後の空白を除く",trim);
      behavior.append(el("small","上から照合し、最初に一致した端子に入力を渡します。"));
      i.rules.forEach((rule,index)=>{
        const row=el("fieldset");
        row.append(el("legend","条件 "+(index+1)));
        const label=el("input");label.value=rule.label;
        label.oninput=()=>{rule.label=label.value;};
        field(row,"出力端子のID",label);
        field(row,"一致方法",select(["exact","prefix"],rule.mode,mode=>{rule.mode=mode;},
          mode=>mode==="exact"?"完全一致":"前方一致"));
        const values=el("textarea");values.rows=2;
        values.value=ruleInputs.get(rule) ?? JSON.stringify(rule.values);
        values.oninput=()=>ruleInputs.set(rule,values.value);
        field(row,"一致する文字列（JSON 配列）",values);
        const actions=el("div");actions.className="actions";
        const up=btn("上へ",()=>{
          [i.rules[index-1],i.rules[index]]=[rule,i.rules[index-1]];
          refresh();
        });
        const remove=btn("条件を削除",()=>{i.rules.splice(index,1);refresh();});
        up.disabled=index===0;remove.disabled=i.rules.length===1;
        actions.append(up,remove);row.append(actions);behavior.append(row);
      });
      behavior.append(btn("条件を追加",()=>{
        let index=i.rules.length+1;
        while(i.rules.some(rule=>rule.label==="match"+index))index++;
        i.rules.push({label:"match"+index,mode:"exact",values:[""]});
        refresh();
      }));
    }
    if(i.source==="graph" && i.effect){
      field(behavior,"処理を委ねる要求",select(["",...Object.keys(meta.effects)],i.effect||"",effect=>{
        if(effect){i.effect=effect;delete i.handler;}
        else{delete i.effect;delete i.handler;}
        refresh();
      }));
      if(i.effect){
        const [a,b]=meta.effects[i.effect];
        const handlers=Object.keys(doc.graphs).filter(key=>sameType(doc.graphs[key].in,a) && sameType(doc.graphs[key].out,b));
        if(!handlers.includes(i.handler))i.handler=handlers[0];
        field(behavior,"ハンドラ",select(["",...handlers],i.handler||"",handler=>{i.handler=handler;}));
      }
    }
    if(i.source==="plan" && i.needs.length){
      const needs=select(Object.keys(meta.effects),"",()=>{});
      needs.multiple=true;
      needs.size=4;
      for(const option of needs.options)option.selected=i.needs.includes(option.value);
      needs.onchange=()=>{i.needs=[...needs.selectedOptions].map(option=>option.value);};
      field(behavior,"呼び出し元が処理する要求",needs);
    }
    if(i.source==="component")componentSettings(behavior,i,refresh);
    if(i.source==="request" && meta.effects[i.target].every(t=>t==="Text")){
      const bind=el("input");bind.type="checkbox";bind.checked=!!i.fields;
      bind.onchange=()=>{if(bind.checked)i.fields={type:"Turn",from:"file",to:"attachment"};else delete i.fields;
        delete i.save_as;draft.output="value";refresh();};
      field(behavior,"フィールドを読み書きする",bind);
      if(i.fields){
        field(input,"入力レコード",select(["Turn","Message","JSON"],i.fields.type,t=>{i.fields.type=t;refresh();},typeLabel));
        for(const [key,title] of [["from","入力元"],["to","結果の保存先"]]){
          const box=el("input");box.value=i.fields[key];box.oninput=()=>{i.fields[key]=box.value;};field(behavior,title,box);
        }
      }
    }
    if(meta.sums[signature.result]){
      const branches=el("input");branches.type="checkbox";branches.checked=draft.output==="branches";
      branches.onchange=()=>{draft.output=branches.checked?"branches":"value";delete i.save_as;refresh();};
      field(output,"結果ごとに出力端子を作る",branches);
    }
    if(i.source==="tags" || i.source==="match_text" || draft.output==="branches" || (i.source==="component" && !Object.hasOwn(signature.outputs,"next"))){
      for(const [tag,type] of Object.entries(signature.outputs)){
        const label=branchLabel(i,signature.input,tag);
        output.append(el("p",`分岐 · ${label} ／ 出力型 · ${typeName(type)}`));
      }
    }else if(i.source==="exit"){
      output.append(el("p",`グラフの結果 · ${typeName(signature.input)}`));
    }else{
      output.append(el("p",`${portName(signature.input,"next")} · ${typeName(signature.outputs.next)}`));
      const keep=el("input");keep.type="checkbox";keep.checked=draft.output==="withInput";
      keep.onchange=()=>{draft.output=keep.checked?"withInput":"value";refresh();};
      if(["graph","request","service","component","function"].includes(i.source) && !i.fields){
        const named=el("input");named.type="checkbox";named.checked=!!i.save_as;
        named.onchange=()=>{if(named.checked)i.save_as={input:"input",result:"result"};else delete i.save_as;
          draft.output="value";refresh();};
        field(output,"入力と結果を名前付きで渡す",named);
        if(i.save_as){
          for(const [key,title] of [["input","入力のフィールド名"],["result","結果のフィールド名"]]){
            const box=el("input");box.value=i.save_as[key];box.oninput=()=>{i.save_as[key]=box.value;};field(output,title,box);
          }
        }
      }
      if(i.source!=="each" && !i.fields && !i.save_as)field(output,"出力に入力値を添える",keep);
    }
    if(focusLabel)area.querySelector(`select[aria-label="${focusLabel}"]`)?.focus();
  }
  refresh();
  if(original)area.append(el("p","更新は、この定義を使うすべてのノードに反映されます。"));
  show(async()=>{
    draft.name=name.value.trim();
    if(!draft.name)throw Error("定義名を入力してください");
    const i=draft.interpretation;
    if(i.save_as && (!i.save_as.input.trim() || !i.save_as.result.trim() || i.save_as.input===i.save_as.result))
      throw Error("入力と結果には異なるフィールド名を指定してください");
    if(i.source==="each" && i.target==="")i.target=createRowGraph();
    if(i.source==="component"){
      const invalid=behavior.querySelector(":invalid");
      if(invalid)throw Error(invalid.validationMessage);
      await api("check-component",{node:resolveDefinition(draft).instruction});
    }
    if(i.effect && !i.handler)throw Error("要求を処理するハンドラを選んでください");
    if(i.source==="match_text"){
      if(Boolean(i.field)===(i.input==="Text")){
        throw Error("入力全体を照合する場合はフィールド名を空欄にし、レコードを照合する場合はフィールド名を指定してください");
      }
      const labels=new Set(["otherwise"]);
      for(const rule of i.rules){
        if(!/^[A-Za-z][A-Za-z0-9_]*$/.test(rule.label) || labels.has(rule.label)){
          throw Error("出力端子には重複のない英数字IDを指定してください");
        }
        labels.add(rule.label);
        const raw=ruleInputs.get(rule);
        let values;
        try{values=raw===undefined?rule.values:JSON.parse(raw);}catch{}
        if(!Array.isArray(values) || !values.length || values.some(value=>typeof value!=="string")){
          throw Error("一致条件には文字列を1つ以上含む JSON 配列を指定してください");
        }
        rule.values=values;
      }
    }
    if(original){
      const graphs=Object.values(doc.graphs).filter(graph=>Object.values(graph.nodes).some(node=>node.definition===id));
      if(i.source==="exit" && graphs.some(graph=>!sameType(graph.out,i.input)))throw Error("配置先のグラフの出力型と一致させてください");
      doc.node_definitions[id]={...draft,generated:false};
      for(const graph of graphs){
        if(original.interpretation.source!==i.source || original.interpretation.target!==i.target){
          for(const node of Object.values(graph.nodes)){
            if(node.definition!==id)continue;
            delete node.parameter_overrides;
            if(i.source!=="each")delete node.row_processing;
            delete node.parameter_bindings;
            delete node.agent_settings;
            parameterDrafts.delete(node);
            expandedParameters.delete(node);
          }
        }
        retainCompatibleWires(graph);
      }
      armed=null;
    }else{
      addDefinition({...draft,generated:false});
    }
    draw();
    say(original?"ノード定義を更新しました":"カード一覧の「ノード定義」から配置できます");
  });
}
function newGraphDialog(){
  const {area,show}=creator("グラフを追加","追加");
  const id=el("input");id.placeholder="例 review_policy";field(area,"グラフID",id);
  const a=typeField(area,"入力型",meta.types,"Text",()=>{});
  const b=typeField(area,"出力型",meta.types,"Text",()=>{});
  show(()=>{
    const key=id.value.trim();
    if(!/^[A-Za-z][A-Za-z0-9_]*$/.test(key)||key in doc.graphs||key in meta.ops)throw Error("未使用の英数字IDを指定してください");
    const exit=definitionIds().find(id=>{
      const i=doc.node_definitions[id].interpretation;
      return i.source==="exit" && i.input===b.value;
    }) ?? addDefinition(definitionFromInstruction({op:"Return"},{out:b.value}));
    doc.graphs[key]={in:a.value,out:b.value,entry:"end",nodes:{end:{definition:exit,edges:{}}}};
    changeGraph(key);
    if(narrowSidebar.matches)switchSidebar();
  });
}

function placeGraphNode(result,options){
  Object.assign(doc.graphs,result.graphs);
  loadDefinitions(Object.values(result.graphs));
  placeStockDefinition(definitionFromInstruction({op:"Apply",ref:result.main},g()),options);
}

function libraryCardPosition(card){
  const view=$("view"), gap=24;
  const [originX,originY]=canvasOrigin();
  const left=Math.max(4,-originX/canvasZoom+32), top=Math.max(4,-originY/canvasZoom+32);
  const width=card.offsetWidth, height=card.offsetHeight, span=width+gap;
  const columns=Math.max(1,Math.floor(((view.clientWidth-originX)/canvasZoom-left)/span));
  const occupied=[...$("nodes").children].filter(placed=>placed!==card).map(placed=>({
    x:placed.offsetLeft,y:placed.offsetTop,
    right:placed.offsetLeft+placed.offsetWidth,bottom:placed.offsetTop+placed.offsetHeight
  }));
  const rows=[top,...occupied.map(rect=>rect.bottom+gap).filter(y=>y>top)].sort((a,b)=>a-b);
  for(const y of rows){
    for(let column=0;column<columns;column++){
      const x=left+column*span;
      if(occupied.every(rect=>x+width+gap<=rect.x || rect.right+gap<=x ||
        y+height+gap<=rect.y || rect.bottom+gap<=y))return [x,y];
    }
  }
}
function placeNode(definition,{fromLibrary=false,insert=null}={}){
  if(fromLibrary && narrowSidebar.matches)switchSidebar();
  const [originX,originY]=canvasOrigin();
  const definitions=Array.isArray(definition)?definition:[definition];
  const keys=definitions.map(id=>{
    const key="n"+crypto.randomUUID().slice(0,7);
    g().nodes[key]={definition:id,edges:{},xy:[Math.max(4,-originX/canvasZoom+45),Math.max(4,-originY/canvasZoom+110)]};
    return key;
  });
  const [key]=keys;
  if(insert){
    keys.forEach((id,index)=>{g().nodes[id].edges.next=keys[index+1] ?? insert.target;});
    insert.source.edges[insert.port]=key;
  }
  selected=key;armed=null;draw();
  const card=$("nodes").querySelector(`[data-node="${key}"]`);
  const control=card.querySelector(".node-parameters :is(input,textarea,select)");
  if(fromLibrary){
    for(const id of keys){
      g().nodes[id].xy=libraryCardPosition($("nodes").querySelector(`[data-node="${id}"]`));
      layoutBoard();
    }
    card.scrollIntoView({block:"nearest",inline:"nearest"});
  }
  if(control || fromLibrary){
    hideProperties();
    requestAnimationFrame(()=>(control ?? card.querySelector(".head")).focus({preventScroll:true}));
  }else showProperties("inspector");
}

function argumentSample(schema){
  const defaultValues={string:"",boolean:false,number:0,integer:0,array:[],object:{}};
  return Object.fromEntries((schema.required??[]).map(name=>{
    const field=schema.properties?.[name]??{};
    return [name,field.default??field.enum?.[0]??field.minimum??defaultValues[field.type]??null];
  }));
}

async function toolDialog(initialTool="list_dir"){
  toolLibrary ??= await api("tool-library");
  const tools=new Map(), picker=el("select"), summary=el("div");
  const {area,show}=creator("登録ツールを追加","配置");
  for(const {group,tools:items} of toolLibrary){
    const choices=el("optgroup");choices.label=group;
    for(const spec of items){
      if(spec.name==="read_file" || tools.has(spec.name))continue;
      tools.set(spec.name,spec);
      choices.append(new Option(spec.name,spec.name));
    }
    if(choices.children.length)picker.append(choices);
  }
  if(tools.has(initialTool))picker.value=initialTool;
  field(area,"ツール",picker);
  area.append(summary);
  function preview(){
    const spec=tools.get(picker.value), schema=spec.parameters;
    summary.replaceChildren(el("p",spec.description));
    if(spec.confirmation)summary.append(el("p","確認が必要なツールです。"));
    if(!doc.agent?.profile && !meta.agent_tools.includes(spec.name)){
      summary.append(el("p","利用するプロファイルは画面上部の「プロジェクト設定」で選べます。"));
    }
    const details=el("details");details.open=true;
    details.append(el("summary","引数"));
    const fields=Object.entries(schema.properties??{});
    if(!fields.length)details.append(el("p","引数なし"));
    for(const [name,property] of fields){
      const required=schema.required?.includes(name)?"必須":"任意";
      details.append(el("p",`${name} · ${property.type??"JSON"} · ${required}${property.description?"\n"+property.description:""}`));
    }
    details.className="tool-arguments";
    summary.append(details);
  }
  picker.onchange=preview;
  preview();
  show(async()=>{
    const allGraphs=Object.fromEntries(Object.entries(doc.graphs).map(([id,graph])=>
      [id,{in:graph.in,out:graph.out,tool:graph.tool,tool_bridge:graph.tool_bridge}]));
    const spec=tools.get(picker.value);
    const result=await api("tool-node",{tool:spec.name,graphs:allGraphs});
    if(!$("creator").open || !area.contains(picker))return;
    const graph=result.graphs[result.main] ?? doc.graphs[result.main];
    graph.tool_sample ??= argumentSample(spec.parameters);
    placeGraphNode(result,{fromLibrary:true});
  });
}
function viewOf(graph){return graph?.view?.kind==="conversation" ? graph.view : null;}
function updateExecutionGraph(){
  const graph=g(), view=viewOf(graph), panel=$("viewSettings");
  const input=meta.conversation_inputs[graph.in], outputs=meta.conversation_outputs[graph.out];
  panel.replaceChildren();
  const mode=el("select");
  mode.add(new Option("フォーム", "form"));
  const option=new Option("会話", "conversation");
  option.disabled=!input || !outputs;
  mode.add(option);
  mode.value=view?"conversation":"form";
  mode.setAttribute("aria-labelledby","executionViewTitle");
  mode.setAttribute("aria-describedby","executionViewHelp");
  mode.onchange=()=>{
    graph.view=mode.value==="form"?{kind:"form"}:{kind:"conversation",input:graph.in,output:Object.keys(outputs)[0],
      attachment:!!input.attachment,history:!!input.history};
    updateExecutionGraph();
    panel.querySelector("select").focus();
  };
  panel.append(mode);
  if(view){
    const bindings=el("div");
    bindings.className="view-bindings";
    bindings.append(el("small","メッセージ → "+input.message+" ／ 入力型 · "+dataType(graph.in)));
    const output=el("select");
    for(const [value,label] of Object.entries(outputs)) output.add(new Option(label,value));
    output.value=view.output;
    output.onchange=()=>{view.output=output.value;};
    field(bindings,"返答に表示する出力",output);
    bindings.append(el("small","グラフの出力のうち、チャットの返答欄に表示する値を選びます。"));
    for(const [key, label] of [["attachment","添付パスを渡す"],["history","会話履歴を渡す"]]){
      if(!input[key])continue;
      const enabled=el("input");enabled.type="checkbox";enabled.checked=!!view[key];
      enabled.onchange=()=>{view[key]=enabled.checked;conversation.select(current,view);};
      field(bindings,label,enabled);
      bindings.append(el("small",key==="attachment"?"作業フォルダからの相対パスを入力に加えます。":
        "同じ会話の過去の発言と返答を入力に加えます。"));
    }
    panel.append(bindings);
  }
  $("inputSettings").hidden=!!view;
  const sample=graph.tool_sample??(Object.hasOwn(meta.samples,graph.in)?meta.samples[graph.in]:null);
  $("input").value=inputDrafts.get(current)??JSON.stringify(sample,null,2);
  const plan=doc.graphs.apply_plan;
  $("planInputSettings").hidden=current==="apply_plan" || plan?.in!==`Plan<${graph.in},${graph.out}>*${graph.in}`;
  const initial=doc.graphs[doc.main];
  $("exportGraph").hidden=initial.in!=="Turn" || initial.out!=="Text";
  renderPublication();
  conversation.select(current,view);
}

function renderPublication(){
  const host=$("publishGraph");
  host.replaceChildren();
  const graph=g();
  if(graph.in!=="Turn" || graph.out!=="Text")return;
  const panel=el("details");
  panel.className="settings-section";
  panel.append(el("summary","グラフをローカル公開"),
    el("small","このグラフを、同じパソコンの別のアプリから A2A または MCP で呼び出せるようにします。"));
  for(const [protocol,label] of [["a2a","A2A"],["mcp","MCP"]]){
    const url=meta.published[protocol];
    const row=el("div");row.className="actions";
    row.append(btn(`${label} で公開`,async()=>{
      const body={doc:{...runtimeDocument(),main:current},protocol,model:$("model").value==="local"?"local":"demo"};
      meta.published=(await api("publish",body)).published;
      renderPublication();
      $("publishGraph").firstElementChild.open=true;
      say(`${label} で公開しました`);
    }));
    if(url){
      row.append(btn(`${label} の公開を停止`,async()=>{
        meta.published=(await api("publish",{protocol})).published;
        renderPublication();
        $("publishGraph").firstElementChild.open=true;
      }),el("small",url));
    }
    panel.append(row);
  }
  host.append(panel);
}

async function startRun(graph, payload){
  const model=$("model").value;
  return api("start",{...payload,background:true,doc:runtimeDocument({entryGraph:graph}),settings:{
    model:model==="demo"?"fixture-invalid":model,chat_model:model==="local"?"local":"demo"}});
}

function executing(run){
  const state=run.state;
  return state.status==="dispatching" || (state.status==="waiting" && !meta.human_effects.includes(state.pending.op));
}

async function followRun(run, update){
  update(run);
  while(executing(run)){
    await new Promise(resolve=>setTimeout(resolve,250));
    const next=await api("run/"+run.id);
    if(next.state.status!==run.state.status || next.state.pending?.step!==run.state.pending?.step)update(next);
    run=next;
  }
  return run;
}

function restoreConversation(run){
  const name=run.doc.main;
  const projectAvailable=run.project!==null && run.project_available!==false;
  if(projectAvailable && run.project!==meta.project){
    location.href="/?project="+encodeURIComponent(run.project)+"&run="+encodeURIComponent(run.id);
    return;
  }
  const graph=projectAvailable?doc?.graphs[name]:null;
  if(graph)changeGraph(name);
  const view=run.settings.workspace===meta.workspace && graph ? viewOf(graph) : null;
  if(view){
    const settings=run.settings;
    const mode=settings.chat_model==="local" || settings.model==="local" ? "local" : settings.model;
    $("model").value=(!mode || mode==="fixture-invalid") && doc.agent ? "demo" : mode??"fixture-invalid";
  }
  conversation.select(name,view,run);
  conversation.open();
  if(executing(run)){
    const state=conversation.state;
    followRun(run,next=>conversation.updateRun(state,next)).catch(error=>say(error.message,true));
  }
  const url=new URL(location.href);
  url.searchParams.delete("turn");
  if(meta.project===null)url.searchParams.delete("project");
  else url.searchParams.set("project",meta.project);
  url.searchParams.set("run",run.id);
  history.replaceState(null,"",url);
}

async function refreshHistory(){
  const rows=await api("runs");
  if(!rows.length){
    const empty=el("p","実行履歴はありません");empty.className="sidebar-empty";
    $("history").replaceChildren(empty);
    return;
  }
  $("history").replaceChildren(...rows.map(row=>btn(row.id.slice(0,7)+" · "+row.status,async()=>{
    const run=await api("run/"+row.id);
    if(run.conversation)restoreConversation(run);
    else result(run);
  })));
}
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
function runControls(run, update){
  const state=run.state, panel=el("div");
  panel.className="run-controls";
  async function reply(path, data){
    const buttons=Array.from(panel.querySelectorAll("button"));
    for(const button of buttons)button.disabled=true;
    try{
      const next=await api(path,{id:run.id,step:state.pending?.step,background:true,...data});
      await followRun(next,update);
      await refreshHistory();
    }finally{
      for(const button of buttons)button.disabled=false;
    }
  }
  if(state.status==="waiting" && state.pending.op==="AgentApproveTool"){
    const call=state.pending.input.calls[0];
    panel.append(el("strong","ツールの実行を確認 · "+call.name),el("pre",JSON.stringify(call.arguments,null,2)));
    const actions=el("div");actions.className="run-actions";
    actions.append(btn("許可して実行",()=>reply("resume",{answer:"allow"})),btn("拒否",()=>reply("resume",{answer:"deny"})),
      btn("停止",()=>reply("cancel")));
    panel.append(actions);
  }else if(state.status==="waiting" && ["Human","HumanInput"].includes(state.pending.op)){
    const custom=state.pending.op==="HumanInput", value=state.pending.input;
    panel.append(el("strong","回答待ち"),el("pre",custom?value.text:JSON.stringify(value,null,1)));
    const actions=el("div");actions.className="run-actions";
    for(const answer of custom?value.actions:meta.choices)actions.append(btn(answer,()=>reply("resume",{answer})));
    panel.append(actions);
  }else if(state.status==="done"){
    if(run.settings.workspace===meta.workspace && typeof (run.conversation?.reply??state.value)==="string"){
      panel.append(btn(run.conversation?"回答を保存":"テキストを保存",()=>{
        exportRunId=run.id;
        $("exportError").textContent="";
        $("exportDialog").showModal();
      }));
    }
    panel.append(btn("記録を再生",async()=>{
      const output=await api("replay",{id:run.id});
      say(output.steps+" ステップの再生が一致");
    }));
  }else if(executing(run)){
    panel.append(el("p","実行中…"),btn("停止",()=>reply("cancel")));
    if(state.status==="dispatching" && Date.now()/1000-run.claimed_at>180){
      panel.append(btn("同じ要求IDで再送",()=>reply("retry")));
    }
  }else{
    panel.append(el("p",state.error || (state.status==="cancelled"?"停止しました":"実行状態 · "+state.status)));
    if(state.status==="error" && state.pending && !meta.human_effects.includes(state.pending.op)){
      panel.append(btn("同じ要求IDで再送",()=>reply("retry")));
    }
  }
  return panel;
}

function result(r){
  const area=$("result"),s=r.state;
  area.replaceChildren(el("small",r.id.slice(0,8)+" · "+r.revision.slice(0,8)));
  if(r.conversation)area.append(btn("会話を開く",()=>restoreConversation(r)));
  if(s.status==="done"){
    area.append(el("strong","完了"));
    if(s.value?.tag==="accepted"){const d=s.value.value;d.pages.forEach((p,i)=>{const card=el("div");card.className="resultPage";
      card.append(el("small","PAGE "+(i+1)),el("div",p.map(j=>d.titles[j]).join(" ／ ")));area.append(card);});
      area.append(btn("PPTXを保存",async()=>{
        const response=await fetch("/exports/"+r.id+".pptx");
        if(!response.ok)throw Error((await response.json()).error);
        const url=URL.createObjectURL(await response.blob()),a=el("a");a.href=url;a.download="slides.pptx";a.click();
        setTimeout(()=>URL.revokeObjectURL(url),1000);
      }));}
    else area.append(el("pre",JSON.stringify(s.value,null,2)));
  }
  area.append(runControls(r,next=>{
    if(conversation.state?.run?.id===next.id)conversation.updateRun(conversation.state,next);
    result(next);
  }));
  for(const [index,call] of (r.model_calls??[]).entries()){
    const details=el("details");
    details.append(el("summary",`モデル入力 ${index+1} · ${call.graph} / ${call.node}`));
    for(const m of call.messages){
      details.append(el("strong",m.role),el("pre",typeof m.content==="string"?m.content:JSON.stringify(m.content,null,2)));
      if(m.tool_calls?.length)details.append(el("pre",JSON.stringify(m.tool_calls,null,2)));
    }
    area.append(details);
  }
  const trace=el("details");trace.append(el("summary","実行トレース"),el("h3","入力"),el("pre",JSON.stringify(r.input,null,2)),
    el("pre",s.trace.map(x=>x.join(" / ")).join("\n")),
    el("pre",JSON.stringify(s.events,null,2)));area.append(trace);
  showProperties("result");
}
async function init(){
  meta=await api("init");doc=meta.doc;
  if(requestedProject!==null && Number(requestedProject)!==meta.project){
    const url=new URL(location.href);
    if(meta.project===null)url.searchParams.delete("project");
    else url.searchParams.set("project",meta.project);
    history.replaceState(null,"",url);
  }
  if(doc){
    current=doc.main;
    if(location.hash==="#agent"){
      const found=Object.entries(doc.graphs).find(([,graph])=>graph.agent_body===true);
      if(found)current=found[0];
    }
    loadDefinitions();
    if(!Object.values(doc.node_definitions).some(d=>d.interpretation.source==="component" &&
        d.interpretation.target==="LLM" && !d.interpretation.save_as && d.output==="value")){
      addDefinition(definitionFromInstruction({op:"Apply",ref:"@component",component:"LLM",settings:{}},g()));
    }
    selected=g().entry;
  }else{
    for(const id of ["project","check","save","run","projectCanvas"])$(id).hidden=true;
    for(const button of document.querySelectorAll('[data-sidebar="graphPanel"],[data-sidebar="cardPanel"],[data-properties="inspector"],[data-properties="executionSettings"]'))button.hidden=true;
    $("emptyProject").hidden=false;
    $("emptyProjectCreate").onclick=newProjectDialog;
  }
  const projectPicker=$("project");
  for(const [id,title] of Object.entries(meta.projects))projectPicker.add(new Option(title,id));
  projectPicker.value=meta.project;
  projectPicker.onchange=()=>{location.href="/?project="+encodeURIComponent(projectPicker.value);};
  $("newProject").disabled=false;
  $("newProject").onclick=newProjectDialog;
  $("projectSettings").hidden=!doc;
  $("projectSettings").onclick=projectSettingsDialog;
  $("exportGraph").onclick=exportGraph;
  $("model").value=doc?.agent?(meta.model_server_configured?"local":"demo"):"fixture-invalid";
  $("workspacePath").textContent=meta.workspace;
  $("input").oninput=()=>inputDrafts.set(current,$("input").value);
  conversation=new ConversationPanel();
  if(doc){
    const designer=new GraphDesigner();
    $("designGraph").onclick=()=>designer.open();
  }
  for(const button of document.querySelectorAll("[data-close]"))button.onclick=()=>button.closest("dialog").close();
  $("exportForm").onsubmit=async event=>{
    event.preventDefault();
    const submit=$("exportSubmit");
    if(submit.disabled)return;
    submit.disabled=true;
    $("exportError").textContent="";
    try{
      const saved=await api("export-text",{id:exportRunId,file:$("destination").value});
      $("exportDialog").close();
      say("保存しました · "+saved.file);
    }catch(error){$("exportError").textContent=error.message;}
    finally{submit.disabled=false;}
  };
  $("asPlan").onclick=()=>{
    try{
      const source={...runtimeDocument(),main:current}, input=JSON.parse($("input").value);
      inputDrafts.set("apply_plan",JSON.stringify([source,input],null,2));
      changeGraph("apply_plan");
      say("手順と入力をセットしました");
    }catch(e){say(e.message,true);}
  };
  $("newGraph").onclick=newGraphDialog;
  $("add").onclick=showCardLibrary;
  $("newDefinition").onclick=()=>definitionDialog();
  $("cardSearch").oninput=drawCardLibrary;
  for(const button of document.querySelectorAll("[data-sidebar]")){
    button.onclick=()=>switchSidebar(button.getAttribute("aria-expanded")==="true"?undefined:button.dataset.sidebar);
  }
  if(narrowSidebar.matches)switchSidebar();
  else if(!doc)switchSidebar("historyPanel");
  $("toggleProperties").onclick=()=>{
    if(!$("properties").hidden){hideProperties();return;}
    showProperties(undefined,true);
  };
  $("closeProperties").onclick=hideProperties;
  for(const button of $("properties").querySelectorAll("[data-properties]")){
    button.onclick=()=>showProperties(button.dataset.properties);
  }
  for(const path of ["check","save"])$(path).onclick=async()=>{try{await api(path,{doc:runtimeDocument({forSave:path==="save"})});say(path==="save"?"保存しました":"配線は有効です");}catch(e){say(e.message,true);}};
  $("run").onclick=async()=>{
    if(viewOf(g())){conversation.select(current,viewOf(g()));conversation.open(true);return;}
    try{
      $("run").disabled=true;say("実行中");
      const started=await startRun(current,{input:JSON.parse($("input").value)});
      const r=await followRun(started,result);await refreshHistory();
      const labels={waiting:"回答待ち",done:"実行完了",cancelled:"停止しました",error:"実行エラー"};
      say(labels[r.state.status],r.state.status==="error");
    }catch(e){say(e.message,true);}finally{$("run").disabled=false;}
  };
  const view=$("view"), menu=$("contextMenu");
  $("zoomOut").onclick=()=>adjustCanvasZoom(.8);
  $("zoomReset").onclick=()=>setCanvasZoom(1);
  $("zoomIn").onclick=()=>adjustCanvasZoom(1.25);
  $("zoomFit").onclick=fitCanvas;
  bindCanvasGestures(view);
  view.addEventListener("keydown",event=>{
    if(event.target.closest(".node-parameters"))return;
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
  view.addEventListener("scroll",()=>{
    positionCanvasGrid();
    if(!menu.hidden)hideContextMenu(true);
  });
  document.addEventListener("keydown",e=>{
    if(e.key!=="Escape" || document.querySelector("dialog[open]"))return;
    if(!menu.hidden){e.preventDefault();hideContextMenu(true);}
    else if(armed){armed=null;draw();}
    else if(!$("properties").hidden)hideProperties();
  });
  window.addEventListener("resize",()=>{if(!menu.hidden)hideContextMenu(true);wires();});
  if(doc){draw();updateExecutionGraph();}
  await refreshHistory();
  const runId=parameters.get("run")??parameters.get("turn");
  if(runId){
    const run=await api("run/"+encodeURIComponent(runId));
    if(run.conversation)restoreConversation(run);
    else result(run);
  }
}
init().catch(e=>say(e.message,true));
