"use strict";

const $ = selector => document.querySelector(selector);
const icons = {
  folder:"M3 19V5h7l2 3h9v3H6L3 19h16l3-8",
  download:"M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4",
  sync:"M20 5v6h-6m6 0a8 8 0 1 0-2 7",
  cube:"m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5m-9 5v10",
  plus:"M12 5v14M5 12h14", minus:"M5 12h14",
  fit:"M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5",
  hash:"M10 3 6 21M18 3l-4 18M4 9h17M3 15h17",
  warn:"m10.5 4-8 14a1.6 1.6 0 0 0 1.5 2h16a1.6 1.6 0 0 0 1.5-2l-8-14a1.7 1.7 0 0 0-3 0ZM12 9v4m0 3v.2",
  x:"m6 6 12 12M6 18 18 6",
  spark:"m10 3 2.5 7L19 12.5 12.5 15 10 22l-2.5-7L1 12.5 7.5 10 10 3Zm9-1v6m-3-3h6",
  new:"M13 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8m-9 3 1-4 8-8 3 3-8 8z",
  settings:"M3 7h3m5 0h10M3 17h10m5 0h3M6 7a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0m7 10a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0",
  check:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0Zm-13 0 3 3 5-6",
  down:"m6 9 6 6 6-6", right:"m9 6 6 6-6 6",
  up:"M12 20V4m-7 7 7-7 7 7",
  nodes:"M10 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0Zm12 0a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM9 12h6",
  point:"M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM3 12H1m22 0h-2M12 1v2m0 18v2"
};
function icon(name) {
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
  svg.setAttribute("viewBox","0 0 24 24");
  svg.setAttribute("aria-hidden","true");
  const path=document.createElementNS(svg.namespaceURI,"path");
  path.setAttribute("d",icons[name]);svg.append(path);
  return svg;
}
document.querySelectorAll("[data-icon]").forEach(el => el.prepend(icon(el.dataset.icon)));

const token = location.hash.slice(1);
const view = new FrameView($("#canvas"), select);
let packet, chat=[], selected=null, config={provider:"local"}, pending=false, visible=6;
let warning, rows=[];
const elem = (name,cls,value) => {
  const node=document.createElement(name);
  if(cls) node.className=cls;
  if(value!==undefined) node.textContent=value;
  return node;
};
function warn(message) {
  $("#toast").textContent=message; $("#toast").hidden=false;
  clearTimeout(warning);warning=setTimeout(()=>$("#toast").hidden=true,7000);
}
async function request(path, data, extra={}) {
  const res=await fetch("/"+path, {method:"POST",
    headers:{"X-Uzel":token,...extra},
    body:data instanceof File?data:JSON.stringify(data||{})});
  const body=await res.json();
  if (!res.ok) throw new Error(body.error);
  return body;
}
function plural(n,one,few,many) {
  return n+" "+(n%100>=11 && n%100<=14?many:n%10===1?one:[2,3,4].includes(n%10)?few:many);
}
function label(item) {
  const names=[];
  if (item.elements.length) names.push("КЭ "+item.elements.join(", "));
  if (item.nodes.length) names.push((item.nodes.length>1?"Узлы ":"Узел ")+item.nodes.join(", "));
  return names.join(" · ");
}
function select(focus) {
  selected=focus;
  view.focus=focus;
  const obj=$("#object"),chip=$("#chip");
  obj.hidden=chip.hidden=!focus;
  if (focus) {
    const {id,kind}=focus, node=kind==="nodes";
    const item=node?view.nodes.get(id):view.elements.get(id);
    const name=(node?"Узел ":"КЭ ")+id;
    const desc=!item?"Вне обзорного вида. Подробности доступны по номеру.":node?"XYZ ("+item.xyz.join(", ")+") м":
      "Тип "+item.type+" · Узлы "+item.nodes.join(", ")+" · Жёсткость "+(item.rigidity||"не задана");
    obj.querySelector("span").textContent=name+" · "+desc;
    chip.textContent=name+"  ×";
  }
  for(const [row,item] of rows) {
    const active=!!focus && item[focus.kind].includes(focus.id);
    row.classList.toggle("active",active);
    row.querySelector(".action").hidden=!active;
    row.querySelector("button").setAttribute("aria-expanded",active);
  }
  view.draw();
}
function renderIssues() {
  $("#issues").replaceChildren();
  rows=[];
  for(const i of packet.issues.slice(0,visible)) {
    const row=elem("div","issue"),btn=elem("button"),desc=elem("span");
    const sign=elem("span","sign"+(i.elements.length?" red":""));
    sign.append(icon(i.code==="isolated"?"point":i.code==="coincident"?"nodes":"warn"));
    desc.append(elem("strong","",i.title),elem("small","",label(i)));
    btn.append(sign,desc,icon("right"));
    const action=elem("div","action",i.action),explain=elem("button","","Разобрать в чате");
    action.append(elem("br"),explain);
    const focus=i.elements.length?{id:i.elements[0],kind:"elements"}:{id:i.nodes[0],kind:"nodes"};
    btn.onclick=()=>select(row.classList.contains("active")?null:focus);
    explain.onclick=()=>{
      ask("Разбери замечание «"+i.title+"» для "+label(i)+". Что проверить?");
    };
    row.append(btn,action);
    rows.push([row,i]);$("#issues").append(row);
  }
  $("#more").hidden=packet.issues.length<=visible;
  select(selected);
}
function configureControls() {
  const id=$("#service").value, info=packet.providers[id];
  $("#remote").hidden=id==="local";
  $("#offline").hidden=id!=="local";
  $("#model").value=(config.provider===id && config.model)||info.model;
  $("#secret").value=config.provider===id?config.key||"":"";
  $("#share").checked=config.provider===id && !!config.share;
  $("#keynote").textContent=info.configured?"Используется "+info.env+", если поле пустое.":
    "Введённый ключ хранится только до перезагрузки. Можно задать "+info.env+".";
  $("#address").textContent=info.url || "Задайте DASHSCOPE_BASE_URL и перезапустите панель.";
}
function resetChat() {
  chat=[]; $("#messages").replaceChildren(); $("#question").value="";
  $("#suggestions").hidden=false;
  $(".scroll").scrollTop=0;
}
function suggestions() {
  $("#suggestions").replaceChildren();
  const questions=packet.summary.diagnostic?["Почему проверка не выполнена?"]:["Где опоры?", "Как подключить SCAD?"];
  if(packet.summary.selected.nodes+packet.summary.selected.elements) questions.unshift("Что выделено?");
  else if(packet.issues.length) questions.unshift("Проверь схему");
  for (const q of questions) {
    const b=elem("button","",q);b.onclick=()=>ask(q);$("#suggestions").append(b);
  }
}
function load(data,name) {
  packet=data; const s=data.summary;
  $("#name").textContent=name || data.filename || (s.source==="Демо"?"Двухэтажная рама":"Снимок схемы");
  $("#name").title=$("#name").textContent;
  $("#source").textContent=s.source;
  $("#stats").textContent=plural(s.nodes,"узел","узла","узлов")+"  ·  "+s.elements+" КЭ  ·  м";
  $("#total").textContent=s.issue_count??"—";
  $("#phase").textContent=(s.diagnostic?"Диагностика чтения":"Проверка схемы")+
    (data.filename?" · "+data.filename:"");
  $("#result").textContent=s.diagnostic?"Проверка не выполнена":
    s.status==="partial"?"Проверка выполнена частично":
    s.issue_count?plural(s.issue_count,"замечание","замечания","замечаний"):"Замечаний по этим правилам нет";
  const notes=s.diagnostic?[s.diagnostic.advice]:[...s.notes];
  if(data.bridge && data.bridge.export_ms != null) {
    const b=data.bridge, seconds=ms=>(ms/1000).toLocaleString("ru-RU",{maximumFractionDigits:2})+" с";
    notes.unshift("SCAD++ · Экспорт "+seconds(b.export_ms)+" · Чтение "+seconds(b.parse_ms)+
      " · Проверка "+seconds(b.check_ms)+" · Всего "+seconds(b.through_check_ms));
  }
  $("#read-details").hidden=!s.diagnostic;
  $("#read-details").open=false;
  $("#read-facts").textContent=s.diagnostic?[s.diagnostic.code,...s.diagnostic.details].join("\n"):"";
  if(data.model.partial) notes.push("Показан обзор схемы. Проверки используют все активные записи.");
  if(s.raw_nodes!==s.nodes || s.raw_elements!==s.elements)
    notes.push("Всего записей с учётом удалённых — узлов "+s.raw_nodes+", элементов "+s.raw_elements+".");
  if(data.issues.length < s.issue_count) notes.push("В панели первые "+data.issues.length+" замечаний. Подробности в отчёте.");
  if(!s.diagnostic) notes.push(s.notice);
  $("#notes").textContent=notes.join(" ");
  $("#refresh").hidden=!packet.origin;
  for(const id of ["projection","marks","in","out","reset"]) $("#"+id).disabled=!!s.diagnostic;
  $("#numbers").disabled=!!s.diagnostic||s.nodes>800;
  $("#numbers").setAttribute("aria-pressed","false");
  $("#marks").setAttribute("aria-pressed","true");
  view.numbers=false;view.marks=true;
  $("#projection").value="iso";
  visible=6; selected=null;view.load(data);
  const sel=data.model.selection;
  if(sel.elements.length) selected={kind:"elements",id:sel.elements[0]};
  else if(sel.nodes.length) selected={kind:"nodes",id:sel.nodes[0]};
  renderIssues();resetChat();suggestions();
  $("#service").replaceChildren();
  Object.entries(packet.providers).forEach(([id,p])=>$("#service").add(new Option(p.title,id)));
  if(data.model.elements.some(e=>e.nodes.length>4)) {
    $("#notes").textContent+=" В окне показана геометрия только КЭ с 1–4 узлами.";
  }
}
async function openFile(route, file) {
  if (pending) return;
  $("#files").close();
  try {
    const suffix=file?.name.split(".").pop().toLowerCase();
    if(file?.size>16*1024*1024) throw Error("Максимальный размер файла — 16 МиБ.");
    const data=await request(route,file,file?{"X-Format":"."+suffix}:{});
    load(data,file?.name);
  } catch(e) {warn(e.message);}
}
function busy(value) {
  pending=value;
  for(const id of ["open","send","refresh","settings","provider","clear"]) $("#"+id).disabled=value;
}
function bubble(role, text) {
  const msg=elem("div","msg "+role,text);
  msg.dataset.sender=!config.share||packet.summary.diagnostic?"Узел":packet.providers[config.provider].title;
  $("#messages").append(msg);
  $(".scroll").scrollTop=$(".scroll").scrollHeight;
  return msg;
}
async function ask(question) {
  const text=question.trim();
  if(!text || pending || !packet) return;
  busy(true);$("#question").value="";$("#suggestions").hidden=true;
  bubble("user",text);
  const wait=bubble("assistant","Проверяю…");
  try {
    const response=await request("chat",{...config,text,history:chat.slice(-6),focus:selected});
    wait.textContent=response.text;
    chat.push({role:"user",content:text},{role:"assistant",content:response.text.slice(0,4000)});
    chat=chat.slice(-6);
  } catch(e) {
    wait.className="msg error";wait.textContent=e.message;
    $("#question").value=text;
  } finally {
    busy(false);$(".scroll").scrollTop=$(".scroll").scrollHeight;
  }
}
$("#more").onclick=()=>{visible+=20;renderIssues();};
$("#open").onclick=()=>$("#files").showModal();
$("#refresh").onclick=()=>openFile("reload");
$("#browse").onclick=()=>$("#file").click();
$("#demo").onclick=()=>openFile("demo");
$("#file").onchange=e=>{
  const file=e.target.files[0];if(file) openFile("import",file);e.target.value="";
};
$("#report").onclick=async()=>{
  try {
    const {text}=await request("report");
    const link=elem("a");
    link.href=URL.createObjectURL(new Blob(["\ufeff",text],{type:"text/plain;charset=utf-8"}));
    link.download="uzel-report.txt";link.click();setTimeout(()=>URL.revokeObjectURL(link.href),10000);
  } catch(e) {warn(e.message);}
};
$("#clear").onclick=()=>{resetChat();select(null);};
$("#settings").onclick=$("#provider").onclick=()=>{
  $("#service").value=config.provider;configureControls();$("#config").showModal();
};
$("#service").onchange=configureControls;
$("#configure").onsubmit=e=>{
  e.preventDefault();
  const provider=$("#service").value, local=provider==="local";
  config=local?{provider}:{provider,key:$("#secret").value,model:$("#model").value.trim(),share:$("#share").checked};
  $("#provider span").textContent=local?"Локально":packet.providers[provider].title;
  $("#provider").classList.toggle("cloud",!local);
  $("#privacy").textContent=local?"Локальные команды · без обращения к ИИ":
    (config.share?"В API уйдут диалог и данные схемы":"Приватный режим · ответы локально");
  $("#config").close();resetChat();
};
$("#config").onclose=()=>$("#secret").value="";
document.querySelectorAll(".close").forEach(el=>el.onclick=()=>el.closest("dialog").close());
$("#composer").onsubmit=e=>{e.preventDefault();ask($("#question").value);};
$("#question").onkeydown=e=>{
  if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();ask(e.target.value);}
};
$("#object button").onclick=$("#chip").onclick=()=>select(null);
$("#in").onclick=()=>view.scale(1.25);
$("#out").onclick=()=>view.scale(.8);
$("#reset").onclick=()=>{view.reset();$("#projection").value="iso";};
$("#projection").onchange=e=>view.reset(e.target.value);
for (const key of ["numbers","marks"]) $("#"+key).onclick=e=>{
  view[key]=!view[key];e.currentTarget.setAttribute("aria-pressed",view[key]);view.draw();
};
busy(true);
request("state").then(data=>{load(data);busy(false);setInterval(()=>request("ping").catch(()=>{}),45000);})
  .catch(e=>{warn(e.message);$("#result").textContent="Перезапустите панель";});
