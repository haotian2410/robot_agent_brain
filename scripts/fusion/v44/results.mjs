/**
 * Build one evidence workbook from the frozen V4.4 records. No model calls.
 * Run from the symlink in $R/tools (see README).
 */
import fs from "node:fs";
import path from "node:path";
import assert from "node:assert/strict";
import { Workbook, SpreadsheetFile, FileBlob } from "@oai/artifact-tool";
const root = process.env.R;
const partial = process.argv.includes("--check");
const dest = path.join(root, partial ? "tools/qa" : "outputs/"+path.basename(root));
const qa = path.join(root,"tools/qa");
for (const f of [qa,dest]) fs.mkdirSync(f,{recursive:true});
const read = file => JSON.parse(fs.readFileSync(path.join(root,file),"utf8"));
const exists = file => fs.existsSync(path.join(root,file));
function opt(file, d=null){if(exists(file))return read(file);return d;}
const m = read("model_comparison/summary-CDEFGHI.json");
const full = opt("full_scene/comparison.json",{results:{},versus_b:{}});
const answers = opt("full_scene/answer_review.json",{summary:{},rows:[]});
const support = opt("regression/validation.json",{});
const perf = read("gpu_performance/summary.json");
const paths = Array.from("ABCDEFGHI");
const modpaths=paths.slice(2);
const codes = {A:"V4 完整规划",B:"V4.1 二分类",C:"27B 原版直选",D:"27B + JEV",E:"27B 精简直选",F:"4B + JEV",G:"9B + JEV",H:"Gemma 直选",I:"Gemma + JEV"};
const route = p=>p+"  "+codes[p];
const stage = {history:"历史",simple:"新增简单",complex:"复杂混合",interference:"编辑及查询",memory:"上下文"};
const detail = {reference:"指代",cancel:"取消",revision:"修订",fresh:"新任务",restart:"重启"};
const legend = {P0:"原始短字段",P1:"去除编号和手臂偏置",P2:"完整字段",P3:"极简参数",P4:"正反示例",P5:"角色分工",P6:"语义槽位",P7:"槽位及原文证据",original:"原规划提示词"};
const label = {s:"源或机构",d:"目标",r:"相对关系",arm:"手臂",distance_m:"距离",layer:"层号",m:"放置模式"};
const pct = "0.0%;[Red](0.0%);0.0%", decimals="0.000;[Red](0.000);0.000", one="0.0", integers="#,##0";
const txt = x=>x==null?"":typeof x==="object"?JSON.stringify(x):String(x);
const yes = x=>x==null?"—":x?"是":"否";
const task = o=>o?.expected?o.task+" "+txt(o.expected):"完整规划";
const human = raw=>!raw?"—":Array.isArray(raw)?raw.length?raw.map(x=>txt(x)).join("\n"):"—":txt(raw);
const shortID = (v,n=3)=>String(v).padStart(n,"0");
const names = ["选型","验收数据","模块汇总","提示词初筛","语义槽位","分组诊断","GPU性能","入选提示词速度","回退代价","回归","场景分组","场景逐轮","查询核对","模块首测","历史盲测","Web盲测","输入与标注","分类结果","三模式","视觉选点","OLS预设","字段说明"];
names.splice(names.indexOf("语义槽位"),0,"原始字段");
names.splice(names.indexOf("语义槽位")+1,0,"描述字段对照","清空后逐例","描述场景复验");
const wb=Workbook.create({defaultFont:"Helvetica Neue"});
const sheets=Object.fromEntries(names.map(n=>[n,wb.worksheets.add(n)]));
const serial = {exam:0};
const styles = {navy:"#123556",numeral:"#184570",teal:"#10685D",stripe:"#E7F4F1",line:"#B6CBDC",light:"#EFF5F9",grey:"#436279",soft:"#F2F6F9",error:"#932F24",amber:"#965411"};
const fn=(color=styles.navy,bold=false,size=10)=>({name:"Noto Sans CJK SC",size,bold,color});
const at=(s,row,col,h=1,w=1)=>s.getRangeByIndexes(row-1,col-1,h,w);
function col(number){let s=""; for(let n=number;n>0;n=Math.floor((n-1)/26))s=String.fromCharCode((n-1)%26+65)+s;return s;}
const write=(s,row,column,value)=>{at(s,row,column).values=[[value]];};
const formula=(s,row,column,value)=>{at(s,row,column).formulas=[["="+value]];};
const range=(s,cell)=>s.getRange(cell);
const head=(r,bg=styles.navy)=>{r.format.fill=bg;r.format.font=fn("#FFFFFF",true);r.format.horizontalAlignment="center";r.format.wrapText=true;r.format.verticalAlignment="center";r.format.rowHeight=32;};
const band=(r)=>{r.format.fill=styles.light;r.format.font=fn(styles.navy,true);};
const alert=(r)=>r.conditionalFormats.add("cellIs",{operator:"greaterThan",formula:0,format:{fill:"#FAE6DD",font:{bold:true,color:"#963624"}}});
const lengths={};
function data(name,headers,source,widths,options={}){
  assert.equal(widths.length,headers.length,name);
  const s=sheets[name];s.showGridLines=false;
  const n=source.length,w=widths.length;
  lengths[name]=n;
  const whole=at(s,1,1,n+1,w);
  whole.format.font=fn();
  whole.format.rowHeight=options.height||28;
  whole.format.wrapText=true;
  whole.format.verticalAlignment="center";
  for(let j=0;j<w;j++){const x=at(s,1,j+1,n+1);x.format.columnWidth=widths[j];}
  at(s,1,1,1,w).values=[headers];
  for(let i=0;i<n;i+=400){
    const batch=source.slice(i,i+400).map(row=>{
      assert.equal(row.length,w,name);
      return row.map(x=>{
        if(x===null||x===undefined)return null;
        if(typeof x==="number"){assert.ok(Number.isFinite(x));return x;}
        if(typeof x==="boolean")return x;
        if(typeof x!=="string")throw Error(name+" incorrect cell type "+JSON.stringify(x).slice(0,80));
        assert.ok(x.length<=32000);
        return x.startsWith("=")?"'"+x:x;
      });
    });
    at(s,2+i,1,batch.length,w).values=batch;
  }
  if(n>0){
    const t=s.tables.add("A1:"+col(w)+(n+1),true,"Evidence"+String(++serial.exam).padStart(2,"0"));
    t.style="TableStyleLight9";t.showFilterButton=true;t.showBandedRows=true;
    for(const [indices,fmt] of (options.fmt||[]))for(const idx of indices){
      const c=at(s,2,idx,n);c.setNumberFormat(fmt);c.format.wrapText=false;c.format.horizontalAlignment="right";
    }
    for(const j of options.flag||[])alert(at(s,2,j,n));
    for(const j of options.center||[])at(s,2,j,n).format.horizontalAlignment="center";
    if(options.note)for(const j of options.note)at(s,2,j,n).format.font=fn(styles.grey);
    if(options.accent)for(const j of options.accent)at(s,2,j,n).format.font=fn(styles.teal,true);
  }
  head(at(s,1,1,1,w));
  s.freezePanes.freezeRows(1);
  if(options.lock)s.freezePanes.freezeColumns(options.lock);
  if(options.custom)options.custom(s);
  console.log(name,n);
  return s;
}
const measurement=[],promptRows=[],slotRows=[],groups=[],compact=[];
for(const p of paths){
  const pathm=m.paths[p],metric=pathm?.test[pathm.best],blind=pathm?.blind;
  const fs18=full.results[p], all=fs18?.all, sections=fs18?.by_group, strict=answers.summary[p];
  const reps=opt("full_scene/"+p+"/report.json");
  const field=pathm?opt("blind_test/web_only/"+p+"-"+pathm.best+"/report.json"):null;
  measurement.push([route(p),pathm?.best||"原版",metric?.accepted,metric?.correct,metric?.simple,metric?.authorized_wrong,blind?.wrong,field?.post_auth_wrong,
    all?.n,all?.passed,strict?.strict,all?.risk.length,sections?.simple.passed,sections?.simple.wall.mean,sections?.memory.passed,all?.wall.mean,all?.wall.median,all?.wall.p95,
    all?.fast,all?.fast_ok,all?.fallback,all?.recovered,strict?.correct,strict?.expected,reps?.repeated?.filter(x=>x.stable).length,reps?.repeated?.length]);
  if(!pathm)continue;
  const sel=opt("model_comparison/"+p+".json");
  for(const [v,r] of Object.entries(pathm.dev)){
    promptRows.push([route(p),v,legend[v],v===pathm.best?"入选":r.n<100?"提前结束":"完成",r.n,r.simple,r.oracle_correct,r.oracle_bad,r.oracle_abstain,
       r.correct,r.accepted,r.wrong,r.semantic_success,r.hit,r.raw_protocol.schema||0,r.raw_protocol.validation||0,r.raw_protocol.fallback||0,sel?.scores?.[v]?.[0],r.technical]);
  }
  for(const [v,s] of Object.entries(pathm.slots)){
    for(const [k,x]of Object.entries(s))slotRows.push([route(p),v,label[k],x.n,x.correct,x.wrong,x.withheld,x.n?x.correct/x.n:null,x.eligible?x.correct/x.eligible:null,yes(v===pathm.best)]);
    for(const [key,g]of Object.entries(pathm.test[v].groups))groups.push([route(p),v,key,g.n,g.simple,g.oracle_correct,g.oracle_bad,g.oracle_abstain,g.accepted,g.correct,g.wrong,g.authorized_wrong,g.hit,g.semantic_success,g.technical]);
  }
  for(const [kind,versions]of [["独立模块",pathm.test],["历史盲测",{[pathm.best]:pathm.blind}]]){
    for(const[v,r]of Object.entries(versions)){
      compact.push([route(p),kind,v,yes(v===pathm.best),r.n,r.simple,r.oracle_correct,r.oracle_accuracy,r.accepted,r.correct,r.wrong,r.semantic_success,r.hit,r.authorized,r.authorized_correct,r.authorized_wrong,r.incorrect_parameters,r.incorrectly_simplified,r.outside_domain,r.inference_count,r.technical,r.selection_interval?.[0],r.selection_interval?.[1],r.prompt_tokens?.mean,r.generation_tokens?.mean]);
    }
  }
}
data("验收数据",["链路","模板","模块受理","受理正确","简单数","授权后误收","盲测误收","Web 授权后误收","场景组数","流程通过","含答案复核通过","带指令不符","简单通过","简单均秒","多轮通过","每组均秒","中位秒","P95 秒","快速受理轮","快速正确轮","回退轮","回退正确轮","查询答对","查询总数","三测一致","复测总数"],measurement,[23,12,12,12,11,13,12,15,12,12,15,14,12,12,12,13,12,12,14,14,11,14,12,12,12,12],{fmt:[[[14,16,17,18],decimals]],flag:[6,7,8,12],lock:1});
data("模块汇总",["链路","集合","模板","入选","行数","简单数","单调用正确","单调用正确率","快速受理","正确","错误","受理正确率","有效命中率","授权后受理","授权后正确","授权后错误","参数不符","错误简化","跨域干扰","实际需填参","技术错误","正确率下界","正确率上界","平均输入 Token","平均输出 Token"],compact,[23,15,12,10,10,11,14,15,12,10,10,14,14,14,14,14,13,13,12,14,13,15,15,15,15],{flag:[11,16,21],fmt:[[[8,12,13,22,23],pct],[[24,25],one]],lock:2});
data("提示词初筛",["链路","模板","策略","阶段","样本","简单数","独立正确","独立误收","独立未给出","系统正确","系统受理","系统错误","受理正确率","有效命中率","协议错误","校验未过","模型回退","选型分","技术错误"],promptRows,[23,11,24,14,10,11,13,13,13,13,13,13,14,14,13,13,13,11,13],{fmt:[[[13,14],pct]],lock:2,flag:[12,19]});
const preFields=read("semantic_slots/raw_fields.json");
const fields={role_pair:"源和目的地配对",direction:"相对方向",distance_m:"指定距离",layer_mechanism:"机构层号",layer_surface:"区域层号",arm:"指定手臂",mode_visual:"需要视觉选点",mode_relation:"普通关系放置"};
const origSlots=[];
for(const [p,versions] of Object.entries(preFields))for(const [v,results]of Object.entries(versions))for(const [key,title] of Object.entries(fields)){
  const metric=results.components[key];
  origSlots.push([route(p),v,title,metric.n,metric.ok,metric.wrong,metric.missing,metric.ok/metric.n,metric.ok_but_whole_rejected,metric.ok-metric.ok_but_whole_rejected,"semantic_slots/raw/"+p+"-"+v+".json"]);
}
data("原始字段",["链路","模板","模型字段","适用数","原始正确","不符","缺失","原始正确率","正确但整条被拒","正确且整条可解析","证据"],origSlots,[22,11,22,12,14,12,12,15,19,20,36],{fmt:[[[8],pct]],flag:[6],lock:2});
data("语义槽位",["链路","模板","字段","适用数","正确","不符","未给出","正确占适用","正确占给出","入选模板"],slotRows,[22,12,16,12,11,11,12,15,15,14],{fmt:[[[8,9],pct]],flag:[6],lock:2});
data("分组诊断",["链路","模板","任务组","样本数","简单数","独立正确","独立误收","独立未给出","受理","正确","错误","授权后误收","有效命中率","受理正确率","技术错误"],groups,[23,12,20,11,11,13,13,14,10,10,10,15,15,15,12],{fmt:[[[13,14],pct]],flag:[11,12,15],lock:2});

const speed=[],tested=[],fallback=[],sceneGroups=[],sceneTurns=[],visible=[],modes=[],quick=[],web=[],control=[];
for(const [model,perfRow] of Object.entries(perf.models)){
  for(const kind of ["probe","formal","cpu"]){
    const bench=perfRow[kind];
    if(!bench)continue;
    for(const [k,v] of Object.entries(bench.levels)){
      speed.push([model,{probe:"GPU 探测",formal:"GPU 正式",cpu:"CPU 串行"}[kind],Number(k),v.n,v.good,v.latency.mean,v.latency.median,v.latency.p95,v.mean_rps,v.protocol_rps,v.predicted_per_second?.mean,v.input_tokens?.mean,v.cache_n?.mean,v.prompt_n?.mean,v.predicted_n?.mean,v.mean_gpu_pct==null?null:v.mean_gpu_pct/100,v.peak_gpu_mib,v.mean_board_power,bench.source]);
    }
  }
}
for(const p of paths){
  const a=full.results[p],spd=opt("gpu_performance/selected/"+p+"/summary.json");
  if(spd)for(const [k,v]of Object.entries(spd.levels)){
    tested.push([route(p),spd.v,Number(k),v.n,v.correct,v.consistency,v.latency.mean,v.latency.median,v.latency.p95,v.rps,v.good_rps,v.predicted_per_second?.mean,v.input_tokens?.mean,v.cache_n?.mean,v.prompt_n?.mean,v.predicted_n?.mean,v.gpu_util==null?null:v.gpu_util/100,v.peak_mib]);}
  if(a){
    for(const [g,r]of Object.entries({all:a.all,...a.by_group})){
      fallback.push([route(p),stage[g]||"全部",r.n_turns,r.fast,r.fast_ok,r.fallback,r.recovered,r.fb_extra_calls,r.fb_preflight?.mean,r.fb_total?.mean,r.wall_turn?.mean,r.llm?.mean,r.input_tokens?.mean,r.output_tokens?.mean,txt(r.reasons_fallback)]);
      const pairs=full.versus_b[p][g];
      sceneGroups.push([route(p),stage[g]||"全部",r.n,r.passed,r.passed/r.n,r.risk.length,r.wrong_fast.length,r.wall.mean,r.wall.median,r.wall.p95,pairs.overall_reduction,pairs.both_correct,pairs.both_correct_reduction,pairs.improved.length,pairs.regressed.length,r.failed.join(", "),txt(r.code)]);
    }
    for(const t of read("full_scene/"+p+"/turns.json")){
      sceneTurns.push([p,t.no,stage[t.section],t.trial,t.turn,t.text,t.correct?"通过":"复核",t.outcome,yes(t.risk),yes(t.accepted),yes(t.fallback),t.seconds,t.reason?.join(", "),t.code||"",human(t.expected),human(t.actual),t.input_tokens,t.output_tokens,t.stages.join(" / "),t.gate_reason||"",t.evidence]);
    }
  }
  const modeFiles=["sim_truth","sim_vision","real"].map(k=>"regression/modes/"+p+"/"+k+"/scores.json");
  for(const file of modeFiles)for(const item of opt(file,[])){
    modes.push([p,item.mode,item.no,item.text,item.expected_skill,yes(item.correct),item.outcome,item.error.join(", "),yes(item.fast),item.seconds,human(item.ops),item.stages.join(" / "),item.evidence]);
  }
}
for(const c of answers.rows)control.push([c.path,c.no,c.question,c.criteria,yes(c.answered),yes(c.correct),c.reply||"无答复",c.review,c.evidence]);
for(const n of ["archived","corrected"]){
  for(const r of read("regression/presets-"+n+".json").rows)quick.push([n==="archived"?"存档原表":"修订样表",r.scene,r.option,r.text,r.outcome,r.error||"",human(r.commands),r.sha256]);
}
for(const v of opt("visual_placement/scores.json",[])){
  const u=read("inputs/points.json")[v.kind].find(x=>x.no===v.no);
  visible.push([v.kind,v.no,v.key,v.text,yes(v.ok),yes(v.window_ok),v.calls,v.seconds,v.points.map(pt=>txt(pt.item_id)+" @ "+txt(pt.point_xy)).join("  "),txt(u.window),v.reason||"",v.evidence,v.observation_id]);
}
data("GPU性能",["权重","阶段","并发","请求","协议有效","均秒","中位秒","P95 秒","请求/秒","有效/秒","生成 Token/s","输入 Token","缓存 Token","计算 Token","输出 Token","GPU 利用率","峰值 MiB","功率 W","证据"],speed,[24,16,10,11,13,11,11,12,12,12,14,13,13,13,13,14,14,13,41],{fmt:[[[6,7,8,9,10],decimals],[[11,12,13,14,15,18],one],[[16],pct],[[17],integers]],lock:2,height:36});
data("入选提示词速度",["链路","模板","并发","调用","语义正确","三测一致样本","均秒","中位秒","P95 秒","请求/秒","正确/秒","生成 Token/s","输入 Token","缓存 Token","计算 Token","输出 Token","GPU 利用率","峰值 MiB"],tested,[22,11,10,10,14,16,11,11,12,12,13,14,13,13,13,13,14,14],{fmt:[[[7,8,9,10,11],decimals],[[12,13,14,15,16],one],[[17],pct],[[18],integers]],lock:2});
data("回退代价",["链路","任务组","轮数","快速受理","快速正确","执行前回退","回退正确","额外调用","前置均秒","回退轮均秒","全体轮均秒","模型轮均秒","平均输入 Token","平均输出 Token","回退原因及次数"],fallback,[22,17,11,13,14,14,13,12,14,14,14,14,15,15,58],{fmt:[[[9,10,11,12],decimals],[[13,14],one]],height:41,lock:2});
data("场景分组",["链路","任务组","组数","流程通过","通过率","带指令不符","快速误收","均秒","中位秒","P95 秒","较 B 节时","同过组数","同过较 B 节时","新增通过","新增失败","未通过样本号","错误码及次数"],sceneGroups,[22,17,11,13,13,14,13,12,12,13,14,13,16,12,13,40,64],{fmt:[[[5,11,13],pct],[[8,9,10],decimals]],flag:[6,7],lock:2,height:74});
data("场景逐轮",["链路","案例","任务组","试次","轮次","用户原句","流程","结果","带指令不符","快速受理","回退","用时秒","差异","错误码","期望指令","实际指令","输入 Token","输出 Token","模型次序","回退原因","证据"],sceneTurns,[10,10,15,10,10,39,10,20,14,13,10,11,23,31,55,55,13,13,43,32,36],{height:84,fmt:[[[12],decimals]],lock:2,center:[1,7,9,10,11],note:[21]});
data("查询核对",["链路","案例","问题","预先确认的事实","流程回答","内容正确","实际答复","复核意见","证据"],control,[10,10,34,47,14,13,58,52,37],{lock:2,height:64});
data("三模式",["链路","模式","案例","用户原句","预期技能","通过","结果","差异","快速受理","秒","实际任务","模型次序","证据"],modes,[10,16,10,33,20,11,21,35,14,11,49,49,44],{fmt:[[[10],decimals]],lock:2,height:60});
data("视觉选点",["类别","案例","图像","指令","协议通过","预标区内","调用","用时秒","编号及归一化点","预标窗口","诊断","预览目录","观测版本"],visible,[13,10,18,46,13,13,10,11,48,28,47,40,40],{fmt:[[[8],decimals]],lock:2,height:66});
data("OLS预设",["来源","场景","选项","指令","静态核验","不符合原因","指令列表","场景 SHA256"],quick,[16,10,32,36,15,49,70,43],{height:68,lock:2});
const groupsOf={0:"抓取",1:"普通抓放",2:"方向与距离",3:"颜色",4:"手臂",5:"开合",6:"复杂任务",7:"跨域干扰",8:"视觉单点",9:"整体布局",10:"上下文",pick:"抓取",place:"抓放",open:"开合",multiple:"复合",other:"跨域干扰",unresolved:"歧义",context:"上下文"};
groupsOf.motion_unsupported="需要额外运动技能";
const allInputs=[],inputMap={},gate=[];
for(const set of ["dev","test","blind","web_extra"]){
  const pack=read("inputs/"+set+".json");
  inputMap[set]=pack;
  for(const [i,x]of pack.entries()){
    const identity=x.objects.map(o=>o.id+" "+o.name+(o.color?" "+o.color:"")+(o.xy?" @ "+o.xy:"")+(o.support?" "+o.support:"")+(o.open_state?" "+o.open_state:"")).join("  ·  ");
    allInputs.push([set,shortID(i),x.history_key||"",groupsOf[x.group],x.text,task(x),x.arms,yes(x.guarded),identity,txt(x.objects),"inputs/"+set+".json"]);
  }
  const evalSet=opt("classification/"+set+"-evaluation.json");
  if(evalSet)for(const e of evalSet.records){
    gate.push([set,shortID(e.idx),e.category,e.text,e.expected,e.raw,e.pre_auth,e.pred,e.reason,e.task_margin,e.domain,e.domain_margin,yes(e.guarded),yes(e.reused),e.seconds,"classification/"+set+"/"+shortID(e.idx)+".json"]);
  }
}
data("输入与标注",["集合","序号","历史编号","任务组","用户原句","预期","臂数","上下文拦截","对象与位置","原始对象表","来源"],allInputs,[14,11,14,16,45,45,10,13,74,96,30],{height:55,lock:2,custom:s=>{let i=inputMap.test.length+inputMap.dev.length+2;at(s,i,1,allInputs.length-i+2,11).format.rowHeight=160;}});
data("分类结果",["集合","序号","任务组","用户原句","标准类别","原始首选","授权前","授权后","结果归因","类别分差","四分类","领域分差","记忆拦截","复用向量","耗时秒","证据"],gate,[13,11,17,41,19,19,19,19,24,13,18,14,13,14,11,36],{fmt:[[[10,12,15],decimals]],lock:2,height:45});
const detailHeader=["链路","模板","序号","任务组","用户原句","预期","首轮类别","实际参数","判定","授权检查","状态","错误字段","填参秒","JEV 秒","输入 Token","缓存 Token","计算 Token","输出 Token","固定条件输出","未受理原因","证据"];
for(const [set,folder,name]of [["test","parameter_benchmark","模块首测"],["blind","blind_test","历史盲测"]]){
  const items=[];
  for(const p of modpaths){
    const v=m.paths[p].best;
    const file=folder+"/"+p+"-"+v;
    for(const r of read(file+"/scored.json")){
      items.push([p,v,shortID(r.idx),r.group,r.text,task(inputMap[set][r.idx]),r.gate||"直选",human(r.params),r.hit?"正确":r.risky?"误收":"回完整规划",r.accepted?yes(r.passed_auth):"—",r.status,r.wrong?.join(", "),r.wall,r.gate_seconds,r.usage?.prompt_tokens,r.timings?.cache_n,r.timings?.prompt_n,r.usage?.completion_tokens,human(r.raw_params),r.reason||"",r.evidence]);
    }
    if(set==="blind")for(const r of opt(file.replace("blind_test/","blind_test/web_only/")+"/scores.json",[])){
      const orig=(r.reused?inputMap.blind:inputMap.web_extra).find(c=>c.history_key===r.history_key);
      assert.ok(orig&&orig.text===r.text);
      web.push([p,v,r.history_key,r.text,groupsOf[r.group]??r.group,task(orig),r.gate||"直选",human(r.actual),r.hit?"正确":r.risky?"误收":"回完整规划",r.accepted?yes(r.authorized):"—",yes(r.reused),r.evidence]);
    }
  }
  data(name,detailHeader,items,[10,12,11,17,41,36,19,43,16,13,22,20,11,11,13,13,13,13,42,42,44],{fmt:[[[13,14],decimals]],lock:3,height:57,note:[21]});
}
data("Web盲测",["链路","模板","记录","用户原句","组别","期望","首轮类别","实际参数","判定","授权检查","复用盲测","证据"],web,[10,12,13,39,18,37,19,43,17,13,13,46],{height:55,lock:3});

const defs=[
["集合","序号","独立模块和盲测沿用零起点序号，其他场景从 1 开始。按集合和序号关联输入与标注。"],
["集合","数据边界","模块 520 条含 296 条可用单个任务完成的指令。历史盲测用中英文归档。Web 盲测复用其中 27 条，再加入 73 条独立现场请求。"],
["集合","盲测说明","历史表达按任务前场景人工定标，包含批测输入。Web 补充分层偏重复杂和编辑任务，两份盲测不能相加。"],
["流程","A 和 B","A 使用完整上下文拆分、四分类及 27B。B 使用 V4.1 二分类，可直达 27B。二者没有独立模块分数。"],
["流程","C 至 I","C 用 27B 原指令直接规划。D、F、G、I 先由 JEV 指定技能。E、H 自主选择技能。JEV 的嵌入模型为 Qwen3-0.6B。"],
["流程","技能简写","s 表示搬运源或开合机构，d 表示目的地，r 表示关系，m 表示关系或视觉放置方式。distance_m 单位为米。"],
["流程","原始输入","任务表只用本次局部编号。场景逐轮使用 Scene 编号。三模式的视觉编号仅在相应观测内有效。"],
["指标","独立正确","指定技能的方案在正确 Task 条件下评分，直选方案自行选 Task。独立误收仅计算简单指令上给出错误参数的数量。"],
["指标","快速受理","模型提议通过当前模块协议和实例校验，尚未执行。模块对比同时给出沿用独立动作授权检查后的数量。"],
["指标","有效命中率","正确受理数除以全部应快速完成的简单任务数。对无简单任务的类别留空。受理正确率为正确受理数除以受理数。"],
["指标","错误与回退","拒绝、协议不合法、复杂任务转完整流程均不记作正确快速受理。错误包含参数错和不应快速受理的指令。"],
["指标","作用范围","模块阶段不合成执行成功。场景阶段按实际服务路径复测，保留回退成本。回执和记忆均来自隔离实例。"],
["指标","原始字段","对照 P2、P6、P7 的原始 JSON。直接核对可读字段及单位，不恢复任何不合规的指令。"],
["指标","语义槽位","按适用标注统计校验后的字段。整条提议未通过时字段计为未给出。一个指令多项不符时分别计数。"],
["指标","提前结束","其余模板在首 20 条中误收至少 6 条、协议错误至少 8 条或零正确时停止。保留 P2、P6、P7 作为对照。"],
["指标","选型分","开发集先按独立正确数减去四倍错误惩罚选出模板。只在通过初筛并完成 100 条的版本内比较。"],
["指标","区间","受理正确率上下界为 Wilson 95% 描述区间。测试含相近表达与不同场景复用，不应视为独立同分布的上线保证。"],
["时间","GPU 性能","同一组 P2 探测和正式性能样本。有效指协议合法。GPU 利用率和显存是整卡采样，含同机负载。"],
["时间","入选提示词速度","正式模板各取 16 条中英文简单任务，每个并发档运行三次。速度不含分类器和后续回退。"],
["时间","场景均秒","同一组内所有轮的服务执行时间之和。主比较仅统计第一次。复测列用于检查 17 个关键样本三次输出是否一致。"],
["时间","较 B 节时","1 减去当前平均耗时除以 V4.1 平均耗时。正值表示更快。另列两条链路均通过的相同组，避免过早失败造成速度优势。"],
["时间","复用分类","模块阶段相同输入复用向量判定。复用行显示原始分类调用的记录时间。完整场景使用实际调用。"],
["回归","指令风险","计划包含指令且与预期不一致，包含步骤缺失、参数不符、次序差异等。需要查看实际指令，不代表机械臂已运动。"],
["回归","查询复核","任务流程通过和回答内容分开计数。对查询和混合任务共 12 组，根据事前冻结的事实核对首答。"],
["回归","视觉选点","在同一观测下交叉核验编号、像素点、归一化坐标、相机和文件。窗口代表可检查的区域约束，不能推出真实可抓放。"],
["回归","快捷预设","存档原表与修订样表按各自可用场景独立计数。当前本地快照缺少 quick_tasks.json。"],
["回归","精简范围","三模式只对比 B 与 F，共 180 次。候选 C 与 B 在视觉模式走相同路径，因此选取有不同实现、排名最高的 F。已取消 120＋55 组浏览器回归。Web 盲测只使用历史文本。"],
["诊断","描述字段对照","原始和清空两组使用同一次模型回答。清空只对模型自报普通关系生效。分支约束指重新推理，普通关系的描述限定为空，视觉模式保留文字。此项不改变主评测选型。"],
["诊断","清空后逐例","列出至少一个描述字段改变的样本。独立检验中指定 Task 的路径拿到正确技能。接入路由后包含实际分类，未走快速路径时不计算清空效果。"],
["诊断","描述场景复验","抽取 4B 首次因普通模式多填描述被拦截的 12 个场景。同一输入比较 5 种方案，只有最后三种需要重新推理。"],
["读取","证据","路径相对本次交付目录。模块的 .json.gz 记录包含模型输入、原始输出与调用统计。场景阶段可用模型请求编号查找 trace 目录。"],
["读取","空白和横线","未采集、无对应条件或尚未验证的记录。零为实测数值。操作始终限制在隔离的离线或仿真规划入口。"]
];
data("字段说明",["分组","字段","解释与适用范围"],defs,[14,23,97],{height:40,accent:[2],lock:1});
const regRows=(support.rows||[]).map(r=>[r.area,r.name,r.correct,r.total,r.total?r.correct/r.total:null,r.note,r.evidence]);
data("回归",["专项","范围","符合","样本数","比例","说明","证据"],regRows,[21,23,12,13,13,60,52],{height:48,fmt:[[[5],pct]],lock:2});
const dash=sheets["选型"];
dash.showGridLines=false;
const dw=[3,23,13.8,13.8,12,12,14,12,13,13.5,14,21];
for(const [idx,a]of dw.entries())at(dash,1,idx+1,38).format.columnWidth=a;
const area=range(dash,"A1:L38");
area.format.font=fn();area.format.rowHeight=21;area.format.verticalAlignment="center";
for(const i of [1,4,6,8,19,21,25,27,31,33,37])at(dash,i,1,1,12).format.rowHeight=7;
function title(s,n,name){
  const t=at(s,n,2,1,11);
  write(s,n,2,name);
  t.format.rowHeight=30;
  t.format.font=fn(styles.navy,true,14);
  t.format.borders={preset:"bottom",color:"#2B7182",style:"medium"};
}
function section(n,message){
  const line=at(dash,n,2,1,11);
  write(dash,n,1,"x");at(dash,n,1).format.font=fn("#CCDEE6",false,8);
  write(dash,n,2,message);
  line.format.fill=styles.light;
  line.format.rowHeight=23;line.format.font=fn(styles.navy,true);
}
title(dash,2,"Brain V4.4  |  GPU 机器人任务规划对照");
write(dash,3,2,"选型");at(dash,3,2).format.font=fn(styles.grey);
section(5,"01   替换评估");
formula(dash,7,2,'IF(COUNTIF(K12:K18,"待核验")>0,"待核验",IF(COUNTIF(K12:K18,"入围")>0,"进入复核","保留 V4.1"))');
at(dash,7,2).format.font=fn(styles.teal,true,13);
formula(dash,7,3,'IF(B7="待核验","完整场景、自动回归或盲测证据未齐。",IF(B7="进入复核","至少一个候选满足量化条件，仍须检查回归和控制能力。","七个候选均未满足全部必要条件。最后一列列出每条链路最先未通过的项目。"))');
at(dash,7,3,1,10).format.font=fn(styles.grey,false,10);
at(dash,7,2,1,11).format.rowHeight=31;
at(dash,9,2,1,11).values=[["链路","模块受理\n正确率","有效\n命中率","历史盲测\n误收","带指令\n不符组","完整场景\n正确组","多轮正确\n组","简单平均\n秒","较 B 整体\n节时","判定","首项未达标"]];
head(at(dash,9,2,1,11));at(dash,9,2,1,11).format.rowHeight=36;
for(const [i,p]of paths.entries()){
  const r=i+10,k=i+2;
  const z=c=>"'验收数据'!"+c+k;
  write(dash,r,2,route(p));
  if(i%2===1)at(dash,r,2,1,11).format.fill=styles.soft;
  at(dash,r,2,1,11).format.rowHeight=24;
  for(const [column,ref]of [[6,"L"],[7,"K"],[8,"O"],[9,"N"]]){
    formula(dash,r,column,"IF(COUNT("+z(ref)+")=1,"+z(ref)+",\"—\")");
  }
  formula(dash,r,10,"IF(AND(COUNT("+z("P")+",'验收数据'!$P$3)=2,'验收数据'!$P$3>0),1-"+z("P")+"/'验收数据'!$P$3,\"—\")");
  if(i<2){at(dash,r,3,1,3).values=[["—","—","—"]];at(dash,r,11,1,2).values=[[p==="B"?"基准":"参照","—"]];continue;}
  for(const [j,ref]of [[3,"C"],[4,"E"]]){
    formula(dash,r,j,"IF(AND(COUNT("+z("D")+","+z(ref)+")=2,"+z(ref)+">0),"+z("D")+"/"+z(ref)+",\"—\")");
  }
  formula(dash,r,5,'IF(COUNT('+z('G')+')=1,'+z('G')+',"—")');
  const checks=[
    ["C"+r+"<$C$24","受理正确率"],["D"+r+"<$D$24","有效命中率"],["E"+r+">$E$24","盲测误收"],[z("F")+">$F$24","授权后误收"],[z("H")+">$E$24","Web 误收"],
    ["F"+r+">$F$24","场景指令"],["H"+r+"<$H$24","多轮恢复"],["I"+r+">$I$24","简单耗时"],["J"+r+"<$J$24","整体节时"],["$K$24>0","自动回归"]];
  const judge=checks.reduceRight((res,x)=>"IF("+x[0]+",\""+x[1]+"\","+res+")",'"通过"');
  formula(dash,r,12,'IF(OR(COUNT(C'+r+':J'+r+')<>8,COUNT(C24:F24,H24:K24)<>8,COUNT('+z("F")+','+z("H")+')<>2),"待核验",'+judge+')');
  formula(dash,r,11,'IF(L'+r+'="待核验","待核验",IF(L'+r+'="通过","入围","未达标"))');
}
range(dash,"C10:D18").setNumberFormat(pct);
range(dash,"J10:J18").setNumberFormat(pct);
range(dash,"I10:I18").setNumberFormat(decimals);
range(dash,"C10:K18").format.horizontalAlignment="center";
range(dash,"B11:L11").format.fill=styles.stripe;range(dash,"B11:L11").format.font=fn(styles.teal,true);
range(dash,"L12:L18").format.font=fn(styles.amber,true);
alert(range(dash,"E12:F18"));
section(20,"02   评估条件");
at(dash,22,2,1,11).values=[["判定依据","受理正确\n下限","有效命中\n下限","盲测误收\n上限","指令不符\n上限","场景总组","多轮下限\n取 B","简单秒数\n上限","节时比例\n下限","新增失败\n实测","运行设置"]];
head(at(dash,22,2,1,11),styles.teal);at(dash,22,2,1,11).format.rowHeight=36;
at(dash,23,1,1,12).format.rowHeight=5;
at(dash,24,2,1,11).values=[["目标与基线",.99,.8,0,0,180,null,1.5,.30,support.new_failures??null,"仅规划"]];
formula(dash,24,8,'IF(COUNT(H11)=1,H11,"—")');
range(dash,"C24:K24").format.horizontalAlignment="center";
range(dash,"C24:D24").setNumberFormat(pct);
range(dash,"J24").setNumberFormat(pct);
range(dash,"I24").setNumberFormat("0.00");
for(const a of ["C24:F24","I24:J24"]){range(dash,a).format.fill="#DEF0FA";range(dash,a).format.font=fn("#135A91",true);}
section(26,"03   如何读表");
const notes=[
  [28,"链路范围","A 和 B 只测完整流程。C 至 I 先独立测参数，再按原始会话执行规划。选择 B 作为时间和多轮对照。"],
  [29,"指标口径","受理正确率以快速受理数为分母，有效命中率以 296 条简单任务为分母。完整场景共 180 组，包含 40 组多轮。"],
  [30,"风险说明","带指令不符指输出含指令且不符合预期，需查看实际差异。此项覆盖所有路径。未下发实际动作。"],
  [32,"使用范围","蓝底为可调整目标。量化筛选只说明是否值得继续复核。没有启用自动部署或真实控制。"],
  [34,"模型与速度","从“提示词初筛”查看入选原因，从“GPU性能”和“入选提示词速度”区分固定协议耗时和语义正确吞吐量。"],
  [35,"问题定位","通过“场景逐轮”和“模块首测”筛选编号，可到交付目录读取相对路径下的原始响应、图像和诊断。"],
  [36,"其他证据","历史盲测和 Web 盲测重叠 27 条。首次结果、重试与回退分开保存。详细定义见“字段说明”。"]
];
for(const [i,label,text] of notes){
  write(dash,i,2,label);write(dash,i,3,text);
  at(dash,i,2).format.font=fn(styles.teal,true);
  at(dash,i,3,1,10).format.font=fn(styles.grey);
  at(dash,i,1,1,12).format.rowHeight=21;
}
dash.freezePanes.freezeRows(9);

const desc="semantic_slots/description/";
const descScores=read(desc+"summary.json"), bySchema=opt(desc+"paired-schema.json",{}), sceneDesc=opt(desc+"4b-scenes/summary.json",{cases:[]});
const descSummary=[], descChanged=[], descRepeat=[];
for(const split of ["test","blind"]){
  for(const [name,a] of Object.entries(descScores[split])){
    const p=name[0],v=name.slice(1),key=split+"-"+p+"-"+v,tag=split==="test"?"独立":"历史";
    const t=a.ordinary.independent,b=a.all.system,ts=bySchema[key]?.schema;
    descSummary.push([tag,route(p),v,t.n,t.changed,t.before,t.after,t.new_wrong,b.before,b.accepted_before,b.after,b.accepted_after,b.new_wrong,
      ts?.relation.oracle,ts?.relation.independent_wrong,ts?.visual.oracle,ts?.all.hit,ts?.all.accepted,ts?.all.authorized_errors,desc+key+".json"]);
    for(const c of read(desc+key+".json").changes){
      const o=c.independent,z=c.system;
      if(!o?.changed&&!z?.changed)continue;
      const result=d=>!d?"未进入":!d.changed?"未改变":!d.admitted?"仍回退":d.after?"正确":"误收";
      descChanged.push([tag,p,v,c.idx,c.text,c.kind,human((z?.changed?z:o).description),result(o),result(z),c.gate||"直选",human(c.expected),
        human((z?.changed?z:o).normalized),human((z?.changed?z:o).wrong),c.evidence]);
    }
  }
}
for(const c of sceneDesc.cases){
  for(const [k,label] of Object.entries({original:"P7 原始",blank:"P7 清空","P7-typed":"P7 分支约束","P6-default":"P6 原始","P6-typed":"P6 分支约束"})){
    const z=c[k];
    descRepeat.push([c.no,c.text,label,yes(z.ready),yes(z.fallback),yes(z.right),human(z.router),human(z.error),human(z.actual),z.evidence||desc+"service/F/"+shortID(c.no)+".json"]);
  }
}
data("描述字段对照",["样本","链路","模板","普通抓放","多填描述","原普通正确","清空后普通正确","新增普通错误","原整链正确","原整链受理","清空整链正确","清空整链受理","清空新增误收","分支普通正确","分支普通错误","分支视觉正确","分支整链正确","分支整链受理","分支授权后误收","证据"],descSummary,[12,24,10,12,12,12,14,14,12,12,14,14,14,14,14,14,14,14,15,48],{height:34,lock:3});
data("清空后逐例",["样本","链路","模板","序号","用户原句","目标类别","原描述","独立清空","整链清空","路由","预期","清空后模型参数","错误项","原始证据"],descChanged,[11,9,9,9,39,13,35,13,13,18,47,63,27,44],{height:58,lock:4});
data("描述场景复验",["组号","用户原句","方案","快速受理","回退","最终正确","校验信息","差异","实际指令","证据"],descRepeat,[10,44,20,12,12,12,31,24,58,60],{height:55,lock:1});

if(!partial){
  assert.equal(lengths["模块首测"],3640);assert.equal(lengths["历史盲测"],700);assert.equal(lengths["Web盲测"],700);
  assert.equal(lengths["查询核对"],108);assert.equal(lengths["场景逐轮"],2322);assert.equal(lengths["提示词初筛"],48);
  assert.equal(lengths["三模式"],(support.paths||[]).length*90);
  assert.equal(lengths["视觉选点"],60);assert.equal(lengths["三模式"],180);
  assert.equal(lengths["描述字段对照"],24);assert.equal(lengths["描述场景复验"],60);
  assert.equal(Object.keys(bySchema).length,14);
  assert.equal(lengths["OLS预设"],180);assert.ok(lengths["回归"]>0);
  assert.equal(lengths["分类结果"],793);assert.equal(lengths["输入与标注"],793);
}
console.log("Recalculate");
wb.recalculate();
const verdict=(book,ref)=>book.worksheets.getItem("选型").getRange(ref).values[0][0];
const center=verdict(wb,"B7");
console.log("Center",center);
if(!partial)assert.equal(center,support.expected_verdict);
const scan=await wb.inspect({kind:"match",searchTerm:"#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!",options:{useRegex:true,maxResults:300}});
fs.writeFileSync(path.join(qa,"formula-scan.txt"),scan.ndjson||"");
const summary=(await wb.inspect({kind:"region",sheetId:"选型",range:"B7:L24",maxChars:5000,tableMaxRows:20,tableMaxCols:12}));
fs.writeFileSync(path.join(qa,"summary.txt"),summary.ndjson||"");
fs.writeFileSync(path.join(qa,"matrix.json"),JSON.stringify({lengths,center,head:range(dash,"B9:L18").values},null,2));
const previews={选型:"A1:L37",模块首测:"A1:K7",场景逐轮:"A1:L6",字段说明:"A1:C10",回归:"A1:G10",验收数据:"A1:L10",历史盲测:"A1:K8",输入与标注:"A1:I7",OLS预设:"A1:H6",Web盲测:"A1:J7",三模式:"A1:K6"};
for(const [index,s] of names.entries()){
  if(!lengths[s]&&s!=="选型")continue;
  const range=previews[s]||"A1:J8";
  const blob=await wb.render({sheetName:s,range,scale:s==="选型"?1:0.87,format:"png"});
  fs.writeFileSync(path.join(qa,"page-"+shortID(index+1,2)+".png"),new Uint8Array(await blob.arrayBuffer()));
}
const file=path.join(dest,partial?"preview.xlsx":"results.xlsx");
console.log("Export",file);
await (await SpreadsheetFile.exportXlsx(wb)).save(file);
const book=await SpreadsheetFile.importXlsx(await FileBlob.load(file));
console.log("Reimported",verdict(book,"B7"));
assert.equal(verdict(book,"B7"),center);
assert.equal(book.worksheets.getItem("模块首测").getRange("E2").values[0][0],inputMap.test[0].text);
if(!partial){
  assert.equal(book.worksheets.getItem("三模式").getRange("D2").values[0][0],modes[0][3]);
  assert.equal(book.worksheets.getItem("查询核对").getRange("G2").values[0][0],control[0][6]);
}
const change=book.worksheets.getItem("验收数据");
const card=book.worksheets.getItem("选型");
const saved=change.getRange("C5:P5").values;
const baseline=change.getRange("O3:P3").values;
const savedAuto=card.getRange("K24").values;
function trial(input,expected){
  change.getRange("C5:P5").values=[input];book.recalculate();
  const got=verdict(book,"L13");console.log("Sensitivity test",got);
  assert.equal(got,expected);
}
change.getRange("O3:P3").values=[[35,10]];card.getRange("K24").values=[[0]];
const good=[100,99,120,0,0,0,180,175,175,0,40,1.5,35,6.9];
trial(good,"通过");
trial(good.map((x,i)=>i===1?98:x),"受理正确率");
trial(good.map((x,i)=>i===2?null:x),"待核验");
trial(good.map((x,i)=>i===11?1.6:x),"简单耗时");
change.getRange("C5:P5").values=saved;change.getRange("O3:P3").values=baseline;card.getRange("K24").values=savedAuto;book.recalculate();
assert.equal(verdict(book,"B7"),center);
if(!partial){
  const link=path.join(root,"results.xlsx");
  fs.linkSync(file,link+".staged");fs.renameSync(link+".staged",link);
}
console.log("Verified",fs.statSync(file).size);
