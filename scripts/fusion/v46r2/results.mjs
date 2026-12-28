// Paired experimental records and live Excel summaries. No calls to inference endpoints.
import {Workbook, SpreadsheetFile, FileBlob} from "@oai/artifact-tool";
import fs from "node:fs/promises";
import path from "node:path";
import assert from "node:assert/strict";

const F=path.resolve(process.env.F);
assert.equal(path.basename(path.dirname(F)), "fusion-v46");
const draft=process.argv.includes("--draft");
const work=path.join(F,"round2/audit");
const data=JSON.parse(await fs.readFile(path.join(work,draft?"draft.json":"all.json"),"utf8"));
const dst=path.join(draft?work:F,"outputs","v46-"+path.basename(F));
const previews=path.join(work,"sheets");
await Promise.all([dst,previews].map(d=>fs.mkdir(d,{recursive:true})));
const wb=Workbook.create({defaultFont:"Helvetica Neue"});
const summary=wb.worksheets.add("结果对照");
const main="#0B426B",secondary="#116C62",text="#18364B",grey="#4B6577",pale="#E8F2F8",mint="#E1F2EE";
const font=(bold=false,color=text,size=10)=>({name:"Helvetica Neue",size,bold,color});
const string=x=>x==null?null:typeof x==="string"?x:JSON.stringify(x);
const letter=n=>String.fromCharCode(65+n);
const n=x=>x==null?null:Number(x);
const flag=x=>x==null?null:x?"正确":"未通过";
const lane=x=>({edit:"编辑快路",robot:"机器人快路",full:"完整流程",diagnostic:"直接诊断"})[x]||x;
const labels={add:"新增",color:"改色",update_properties:"改色",remove:"删除",absolute:"桌面区域新增",relative:"相对新增",initial_state:"空容器新增",move_absolute:"桌面区域移动",move_relative:"相对移动",move_robot:"明确机械臂移动",absolute_metric:"世界坐标新增",relative_metric:"中心距新增",guards:"新干扰指令",ordinary:"普通抓放",visual:"视觉放置",other:"抓起或开关",prior:"前序步骤",edit:"可比编辑",permission:"禁止改色",ask:"需要澄清",sequence:"连续动作",query:"进度询问",condition:"条件指令",numeric:"数量或距离",reference:"历史引用",negative:"否定",move:"移到",shift:"挪到",robot_move:"指定机械臂",ordinary_place:"普通抓放",container:"放入容器",add_near:"旁边新增",scene_layout:"场景布局",robot_layout:"机器人布局",focus:"连续指代",repair:"修订",restart:"重启",append:"追加",correction:"纠正",mixed_domain:"混合任务",two_targets:"双目标",neg_delete:"否定删除",ask_delete:"删除询问",neg_color:"否定改色",neg_add:"否定新增",plural_add:"新增多个",mixed_add:"多步新增",collection:"按类别删除",ambiguous_remove:"歧义删除",ask_color:"颜色询问"};
const label=v=>labels[v]||v;
const reasonCN={edit_uncertain:"编辑分类未放行",context_quantity_or_disallowed:"原语义检查拦截",unaccounted_modifier:"仍有未解释的修饰",incomplete_binary_relation:"空间关系不完整",plural_patient:"词性分析判为复数",non_single_role:"实例角色不完整",pending_goal_or_unconfirmed_result:"前一任务待核验",default_surface:"缺少默认工作面",grounding_ambiguous:"候选不唯一",missing_table_reference:"方位缺少参照",capability_recolor_unsupported:"OLS 禁止改色",domain_not_fast:"领域未放行",no_default_asset:"未确定默认款式",occupied_or_unknown:"持物或状态未知"};
const why=x=>reasonCN[x]||x||null;
const metrics={ms:'#,##0.0',rate:'0.0%',count:'0',gap:'0.000',pos:'0.0'};
const sheetChecks=[];
const readRange=(s,c)=>s.getRange(c);
const textWidth=v=>Array.from(String(v??"")).reduce((a,c)=>a+(c.codePointAt(0)>255?14.5:7.4),0);
const head=(range,fill=main)=>{
 range.format.fill=fill;range.format.font=font(true,"#FFFFFF");range.format.horizontalAlignment="center";
 range.format.verticalAlignment="center";range.format.wrapText=true;
};
const widths=(s,columns,end)=>columns.forEach((entry,i)=>{
 s.getRange(letter(i)+"1:"+letter(i)+end).format.columnWidthPx=entry[1];
});
function table(name,key,cols,rows) {
 if(!rows.length)return;
 assert.ok(cols.length<27);
 const s=wb.worksheets.add(name),last=rows.length+1,z=letter(cols.length-1);
 const cleaned=rows.map(r=>{
  assert.equal(r.length,cols.length,name+" row width");
  return r.map(v=>{
   if(typeof v==="number")assert.ok(Number.isFinite(v));
   if(v==null||v==="")return null;
   if(typeof v==="string")return v.startsWith("=")?"'"+v:v;
   assert.ok(typeof v==="number"||typeof v==="boolean");
   return v;
  });
 });
 const area="A1:"+z+last;
 const range=s.getRange(area);
 range.values=[cols.map(c=>c[0]),...cleaned];
 const t=s.tables.add(area,true,key);
 t.style="TableStyleLight9";t.showFilterButton=true;t.showBandedRows=true;
 range.format.font=font();
 range.format.verticalAlignment="center";
 range.format.rowHeightPx=34;
 widths(s,cols,last);
 const tall=Array(rows.length).fill(1);
 cols.forEach(([title,px,type],j)=>{
  const c=letter(j);const cell=s.getRange(c+"2:"+c+last);
  if(metrics[type]) {cell.setNumberFormat(metrics[type]);cell.format.horizontalAlignment="right";}
  if(type==="wrap"||type==="proof") {
   cell.format.wrapText=true;cell.format.horizontalAlignment="left";
   if(type==="proof") cell.format.font=font(false,grey,9);
   cleaned.forEach((row,i)=>{tall[i]=Math.max(tall[i],Math.ceil(textWidth(row[j])/(px-19)));});
  } else if(!metrics[type])cell.format.horizontalAlignment=type==="id"?"center":"left";
  if(type==="check"){
   cell.conditionalFormats.addCustom('='+c+'2="未通过"',{fill:"#FEE4E2",font:{bold:true,color:"#982B25"}});
  }
 });
 for(let i=0;i<tall.length;i++){
  if(tall[i]>1)s.getRange("A"+(i+2)+":"+z+(i+2)).format.rowHeightPx=Math.max(45,22*tall[i]+8);
 }
 const h=s.getRange("A1:"+z+"1");head(h);h.format.rowHeightPx=46;
 s.freezePanes.freezeRows(1);s.freezePanes.freezeColumns(1);
 sheetChecks.push({name,key,last,z,headers:cols.map(c=>c[0]),first:cleaned[0][0],end:cleaned.at(-1)[0]});
 return s;
}
const id=["编号",90,"id"],group=["类别",170],utter=["用户原句",370,"wrap"],proof=["新版证据",316,"proof"];
const core=[id,group,utter,["旧命中",95,"count"],["新命中",95,"count"],["旧受理",95,"count"],["新受理",95,"count"],["旧耗时 (ms)",135,"ms"],["新耗时 (ms)",135,"ms"]];
const resultFields=[["旧最终正确",118,"count"],["新最终正确",118,"count"],["旧生成调用",118,"count"],["新生成调用",118,"count"]];
const stageFields=[["旧入口",142],["新入口",142],["旧版退出原因",228,"wrap"],["新版退出原因",228,"wrap"]];
const generic=(x,g=label(x.group),take=x.eligible!==false)=>[x.id,g,x.text,...(take?[n(x.old.hit),n(x.new.hit),n(x.old.fast),n(x.new.fast),x.old.ms,x.new.ms]:Array(6).fill(null))];
const endOf=x=>[n(x.old.correct),n(x.new.correct),x.old.gen,x.new.gen];
const reasons=x=>[lane(x.old.lane),lane(x.new.lane),why(x.old.why),why(x.new.why)];
const editCols=[...core,...resultFields,...stageFields,["新版未解析片段",175,"wrap"],["旧结果",115,"check"],["新结果",115,"check"],["预期参数",355,"wrap"],["新版实测变化",385,"wrap"],["旧版差异",220,"wrap"],["新版差异",220,"wrap"],["新语义 (ms)",130,"ms"],proof];
const condense=x=>{
 const a=x.detail;
 const clauses=[];
 if(a.asset)clauses.push("资产 "+a.asset);
 if(a.color)clauses.push("颜色 "+a.color);
 if(a.xyz)clauses.push("中心 (m) "+a.xyz.map(t=>t.toFixed(4)).join(", "));
 if(a.gap_mm!=null)clauses.push("净距 "+a.gap_mm.toFixed(1)+" mm");
 if(a.center_mm!=null)clauses.push("中心距 "+a.center_mm.toFixed(1)+" mm");
 if(a.center_error_mm!=null)clauses.push("误差 "+a.center_error_mm.toFixed(1)+" mm");
 if(a.changed?.length)clauses.push("修改 ID "+a.changed.join(", "));
 if(a.remove?.length)clauses.push("删除 ID "+a.remove.join(", "));
 if(a.commands)clauses.push(string(a.commands));
 if(!clauses.length)clauses.push(x.status);
 return clauses.join(" / ");
};
const expected=w=>Object.entries(w).filter(([k,v])=>v!=null&&!['fast','domain'].includes(k)).map(([k,v])=>k+"="+v).join("  ");
const asEdit=x=>[...generic(x),...endOf(x),...reasons(x),x.new.extra,flag(x.old.correct),flag(x.new.correct),expected(x.want),condense(x.new),x.old.errors.join(", "),x.new.errors.join(", "),x.new.semantic_ms,x.new.proof];
const distinct=new Set(["absolute","relative","initial_state","color","remove"]);
const fresh=data.fresh.filter(x=>distinct.has(x.group));
const moves=data.fresh.filter(x=>!distinct.has(x.group)&&x.group!=="guards");
table("新增单步","NewSingleStep",editCols,fresh.map(asEdit));
if(data.supplement?.length) table("补充口语","SpokenRequests",editCols,data.supplement.map(asEdit));
table("移动与定距","PositionTests",editCols,moves.map(asEdit));
const alignment={allocator_only:"仅新增编号有差异",exact:"完全一致",policy_denial:"按资产权限拒绝",deferred:"交完整流程",blocked_prior:"前序未完成",task_ids:"操作及对象相符",no_archived_commands:"缺历史命令",arm_differs:"历史用臂不同",different:"现场有差异"};
const align=v=>alignment[v]||v;
const histories=data.history.filter(x=>x.eligible);
table("历史回放","HistoricalReplay",[...core,...stageFields,["旧比对",202],["新比对",202],["统计口径",169],["历史组",200,"wrap"],["轮次",95,"count"],["历史状态",219],["新版首选操作",194],["新版分差",117,"gap"],proof],data.history.map(x=>[
 ...generic(x,x.group==='other'?"其他任务":label(x.group)),...reasons(x),align(x.old.alignment),align(x.new.alignment),x.eligible?"可比编辑":x.denied?"OLS 禁改色":x.group==="other"?"其他任务":"待澄清",x.case.join(" / "),x.turn,x.status,x.new.top,x.new.margin,x.new.proof
]));
table("优化归因","ContributionTest",[id,group,utter,["原组合",110,"count"],["只换分类头",134,"count"],["只换参数处理",150,"count"],["两项一起换",144,"count"],["旧退出原因",225,"wrap"],["新退出原因",225,"wrap"],["原分类首选",170],["原分差",116,"gap"],["新分类首选",170],["新分差",116,"gap"],["给定操作后",196,"wrap"]],data.factorial.results.map(x=>[
 x.id,x.cohort||label(x.op),x.text,n(x.old_old.hit),n(x.new_old.hit),n(x.old_new.hit),n(x.new_new.hit),why(x.prev),why(x.current),x.gates.old.edit_top,x.gates.old.edit_margin,x.gates.new.edit_top,x.gates.new.edit_margin,x.oracle?.hit?align(x.oracle.alignment):why(x.oracle?.exit)
]));
const replayNotes=d=>d?.unconfirmed_color_removal?"颜色证据不足。完整流程仍执行了删除，终态一致不代表约束满足。":d?.same_addition_only?"前序现场不同，单独核对本轮新增，除新 ID 外一致。":null;
if(data.continued?.length)table("连续会话","LinkedSessions",[...core,["旧终态相符",118,"count"],["新终态相符",118,"count"],...resultFields.slice(2),...stageFields,["新版核对",192],["前置差异核查",272,"wrap"],["新版回执",243,"wrap"],["新提交次数",125,"count"],["组首轮",104],["新版反馈",380,"wrap"],proof],data.continued.map(x=>[
 ...generic(x,label(x.criterion)),...(x.eligible?endOf(x):Array(4).fill(null)),...reasons(x),align(x.new.agreement),replayNotes(x.new.prestate_diff),x.new.status,x.new.commits,x.batch,x.new.reply,x.new.proof
]));
if(data.edits?.length)table("原单步专项","PreviousSingleStep",editCols,data.edits.map(asEdit));
table("机器人回归","RobotTrials",[...core,["任务类型",173],["按策略计入",145],["决策或参数变化",159],["本轮判定",133,"check"],["预期参数",325,"wrap"],["旧参数",365,"wrap"],["新参数",365,"wrap"],["旧未命中原因",200,"wrap"],["新未命中原因",200,"wrap"],["新版技能顺序",360,"wrap"],proof],data.robot.map(x=>[
 ...generic(x,label(x.group)),x.label,x.eligible?"机器人":"转编辑",x.changed?"有变化":"一致",!x.eligible?"转编辑":x.new.fast?flag(x.new.hit):"未受理",string(x.expected),string(x.old.params),string(x.new.params),x.old.why,x.new.why,string(x.new.skill),x.new.proof
]));
const extra=data.fresh.filter(x=>x.group==="guards");
const boundary=data.gates.map(x=>[x.id,label(x.group),x.text,x.want.fast?"允许尝试":"交完整流程",...reasons(x),x.old.errors.length?"未通过":"正确",x.new.errors.length?"未通过":"正确",x.proof]);
boundary.push(...extra.map(x=>[x.id,label(x.group),x.text,"交完整流程",...reasons(x),flag(x.old.correct),flag(x.new.correct),x.new.proof]));
table("路由边界","BoundaryProbes",[id,group,utter,["预期",180],...stageFields,["旧入口核对",135,"check"],["新入口核对",135,"check"],proof],boundary);
table("干扰回执","FallbackOutcomes",[id,utter,["旧入口",140],["新入口",140],["旧状态",208,"wrap"],["新状态",208,"wrap"],["旧提交",98,"count"],["新提交",98,"count"],["原答复",370,"wrap"],["新答复",370,"wrap"],proof],extra.map(x=>[
 x.id,x.text,lane(x.old.lane),lane(x.new.lane),x.old.status,x.new.status,x.old.published,x.new.published,x.old.response,x.new.response,x.new.proof
]));
if(data.memory?.length){
 const time=v=>v.times.reduce((sum,t)=>sum+t,0);
 const events=data.memory.map(x=>[x.id,label(x.group),x.steps.join(" / "),flag(x.old.correct),flag(x.new.correct),x.restart?"重启恢复":null,x.new_task?"明确新任务":null,x.old.statuses.join(" / "),x.new.statuses.join(" / "),x.new.errors.join(", "),time(x.old),time(x.new),x.new.intent,x.new.proof]);
 events.push(...data.ols.map(x=>[x.id,"OLS 权限",x.text,flag(x.old.correct),flag(x.new.correct),null,null,x.old.status,x.new.status,x.new.errors.join(", "),x.old.ms,x.new.ms,null,x.new.proof]));
 table("记忆和权限","MemoryPermissions",[id,group,["输入轮次",380,"wrap"],["旧核对",128,"check"],["新核对",128,"check"],["重启",136],["新任务",140],["旧结果",285,"wrap"],["新结果",285,"wrap"],["新差异",244,"wrap"],["旧合计 (ms)",148,"ms"],["新合计 (ms)",148,"ms"],["第二轮意图",176,"wrap"],proof],events);
}
const mainRows=[
 ["历史可比编辑","历史回放",histories,"预检"],
 ["新增单步编辑","新增单步",fresh,"含回退"],
 ["原单步专项","原单步专项",data.edits??[],"含回退"],
 ["机器人任务","机器人回归",data.robot.filter(x=>x.eligible),"编译预览"],
 ["连续会话内的编辑","连续会话",(data.continued||[]).filter(x=>x.eligible),"含回退"],
 ["口语改写补测","补充口语",data.supplement??[],"含回退"]
].filter(x=>x[2].length);
const endRow=name=>sheetChecks.find(x=>x.name===name).last;
const s=summary;
s.showGridLines=false;
widths(s,[["",19],["",198],["",80],["",95],["",95],["",107],["",107],["",104],["",113],["",113],["",121],["",121],["",102]],49);
s.getRange("A1:A49").format.columnWidth=2;
s.getRange("A1:M49").format.font=font();
s.getRange("A1:M49").format.rowHeightPx=23;
s.getRange("A1:M49").format.verticalAlignment="center";
s.getRange("B2").values=[["纯仿真编辑快路新旧对照"]];
s.getRange("B2").format.font=font(true,main,14);
s.getRange("B2:M2").format.rowHeightPx=36;
s.getRange("B2:M2").format.borders={bottom:{style:"thin",color:"#B5CEDF"}};
s.getRange("B3").values=[["V4.6 与第二轮优化  |  同一场景、同一指令  |  快路未受理时，完整流程另计"]];
s.getRange("B3").format.font=font(false,grey);
s.getRange("B4").format.rowHeightPx=9;
const band=(row,title,stop="M")=>{
 s.getRange("A"+row).format.fill=secondary;
 const r=s.getRange("B"+row+":"+stop+row);
 r.format.fill=pale;r.format.font=font(true,main);r.format.rowHeightPx=27;
 s.getRange("B"+row).values=[[title]];
 s.getRange("B"+(row+1)).format.rowHeightPx=6;
};
const caption=(row,txt)=>{
 s.getRange("B"+row).values=[[txt]];s.getRange("B"+row).format.font=font(false,grey);
};
const sectionHead=(row,headings)=>{
 const r=s.getRange("B"+row+":"+letter(headings.length)+row);
 r.values=[headings];head(r);r.format.rowHeightPx=36;
};
const ratio=(x,y)=>'IF('+y+'=0,"n.a.",'+x+'/'+y+')';
const rs=(name,c)=>"'"+name+"'!"+c+"2:"+c+endRow(name);
const fn=(f,name,c)=>f+"("+rs(name,c)+")";
const total=(name,c)=>fn("SUM",name,c);
band(5,"有效命中率与受理正确率");
sectionHead(7,["测试范围","样本数","原命中","新命中","原命中率","新命中率","变化\n百分点","原受理\n正确率","新受理\n正确率","原平均\n(ms)","新平均\n(ms)","计时范围"]);
const checkCells=[];
for(let i=0;i<mainRows.length;i++){
 const [title,name,v,stage]=mainRows[i],r=8+i;
 s.getRange("B"+r).values=[[title]];s.getRange("M"+r).values=[[stage]];
 s.getRange("C"+r+":L"+r).formulas=[[
  "="+fn("COUNT",name,"D"),"="+total(name,"D"),"="+total(name,"E"),
  "="+ratio("D"+r,"C"+r),"="+ratio("E"+r,"C"+r),"=(G"+r+"-F"+r+")*100",
  "="+ratio("D"+r,total(name,"F")),"="+ratio("E"+r,total(name,"G")),
  "="+fn("AVERAGE",name,"H"),"="+fn("AVERAGE",name,"I")
 ]];
 checkCells.push(["C"+r,v.length],["D"+r,v.filter(x=>x.old.hit).length],["E"+r,v.filter(x=>x.new.hit).length],
 ["L"+r,v.reduce((q,x)=>q+x.new.ms,0)/v.length]);
}
s.getRange("C8:L13").format.horizontalAlignment="right";s.getRange("F8:G13").setNumberFormat("0.0%");s.getRange("I8:J13").setNumberFormat("0.0%");
s.getRange("K8:L13").setNumberFormat("#,##0.0");s.getRange("H8:H13").setNumberFormat('+0.0;-0.0;0.0');
s.getRange("M8:M13").format.horizontalAlignment="center";
for(const c of ["G","J","L"]){const a=s.getRange(c+"8:"+c+(7+mainRows.length));a.format.fill=mint;a.format.font=font(true,secondary);}
caption(14,"命中率按全部可比样本计算。受理正确率只看快路接手的请求。预检和编译预览均不含完整流程等待。");
caption(15,"历史回放按当时的现场逐轮测试。连续会话从第一轮开始继承临时场景，机器人只预览，后续现场可能与历史不同。");
band(16,"新增、移动及距离要求的最终核对");
sectionHead(18,["类别","样本数","原命中","新命中","原最终\n正确","新最终\n正确","原生成\n调用","新生成\n调用","原最终\n正确率","新最终\n正确率","原平均\n(ms)","新平均\n(ms)"]);
const groupings=["absolute","relative","initial_state","color","remove","move_absolute","move_relative","move_robot","absolute_metric","relative_metric"];
groupings.forEach((g,i)=>{
 const v=data.fresh.filter(x=>x.group===g);if(!v.length)return;
 const tab=distinct.has(g)?"新增单步":"移动与定距";
 const r=i+19;
 s.getRange("B"+r).values=[[label(g)]];
 const kind=rs(tab,'B');
 const by=c=>"=SUMIFS("+rs(tab,c)+","+kind+",B"+r+")";
 const time=c=>"=AVERAGEIFS("+rs(tab,c)+","+kind+",B"+r+")";
 s.getRange("C"+r+":M"+r).formulas=[[
  "=COUNTIFS("+kind+",B"+r+")",by("D"),by("E"),by("J"),by("K"),by("L"),by("M"),
  "="+ratio("F"+r,"C"+r),"="+ratio("G"+r,"C"+r),time("H"),time("I")
 ]];
 checkCells.push(["C"+r,v.length],["G"+r,v.filter(x=>x.new.correct).length],["I"+r,v.reduce((q,x)=>q+x.new.gen,0)]);
});
s.getRange("C19:M28").format.horizontalAlignment="right";s.getRange("J19:K28").setNumberFormat("0.0%");s.getRange("L19:M28").setNumberFormat("#,##0.0");
for(const c of ["E","G","K","M"]){const a=s.getRange(c+"19:"+c+"28");a.format.fill=mint;a.format.font=font(true,secondary);}
for(const r of [27,28]){
 for(const c of ["G","K"]){
  const cell=s.getRange(c+r);
  cell.format.fill=r===27?"#FBE4E1":"#FFF0D9";
  cell.format.font=font(true,r===27?"#9B3126":"#865217");
 }
}
caption(29,"普通位移、世界坐标和精确中心距交完整流程。明确使用机械臂的移动核对命令文件，未执行运动。");
caption(30,"桌面区域按包围盒中心判断，距离和坐标容差为 2 mm。旧版与新版使用同一现场。");
band(32,"同一输入上交换两版分类头和参数处理，对比正确预检数","H");
sectionHead(34,["样本组","样本数","原组合","只换\n分类头","只换\n参数处理","两项\n一起换","净增加"]);
s.getRange("B35").values=[["历史可比编辑"]];
s.getRange("C35:H35").formulas=[["="+fn("COUNT","优化归因","D"),...["D","E","F","G"].map(c=>"="+total("优化归因",c)),"=G35-D35"]];
s.getRange("C35:H35").format.horizontalAlignment="right";
checkCells.push(["G35",data.factorial.counts.new_new]);
caption(40,"逐条表中，1 表示符合列名条件，0 表示不符合。未纳入统计的样本留空。原版为 V4.6，新版为本轮隔离优化。");
caption(41,"“路由边界”只核对入口。“干扰回执”保留实际提交和答复，部分依赖排除条件的指令回退后仍有误改色风险。");
caption(42,"“机器人回归”的耗时剔除同时记录的旧模型对照步骤。视觉位置错误和未受理请求均保留在明细中。");
caption(43,"“连续会话”按历史终态比较。H282 缺乏目标颜色证据，完整流程仍删除了该对象，需单列核查。");
caption(44,"证据路径以报告目录为起点。旧版记录与新版记录按相同的指令编号归档。");
if(!draft && data.other?.factorial_preflight){
 const byVariant=[];
 for (const [key,title] of [["edits","原单步专项"],["fresh","新增单步"],["supplement","补充口语"]]) {
  const batch=JSON.parse(await fs.readFile(path.join(work,"factorial-"+key+".json"),"utf8"));
  for(const x of batch.rows)byVariant.push([title,x.id,label(x.group),x.text,...["old_old","new_old","old_new","new_new"].map(k=>n(x[k].hit)),why(x.new_new.reason),why(x.old_new.reason)]);
 }
 table("新旧组件互换","CrossoverTests",[["样本组",162],id,group,utter,["旧版",107,"count"],["只换分类头",130,"count"],["只换参数处理",144,"count"],["两项都换",127,"count"],["两项都换时退出",224,"wrap"],["只换参数时退出",229,"wrap"]],byVariant);
 const tab="新旧组件互换"; const kind=rs(tab,"A");
 for(const [offset,scope,title] of [[0,"edits","原单步专项"],[1,"fresh","新增单步"],[2,"supplement","补充口语"]]){
  const r=36+offset;
  const calc=c=>"=SUMIFS("+rs(tab,c)+","+kind+",B"+r+")";
  s.getRange("B"+r).values=[[title]];
  s.getRange("C"+r+":H"+r).formulas=[["=COUNTIFS("+kind+",B"+r+")",...["E","F","G","H"].map(calc),"=G"+r+"-D"+r]];
  checkCells.push(["C"+r,byVariant.filter(x=>x[0]===title).length]);
  for(const [c,k] of [["D","old_old"],["E","new_old"],["F","old_new"],["G","new_new"]])checkCells.push([c+r,data.other.factorial_preflight[scope][k].hit]);
 }
 s.getRange("C35:H38").format.horizontalAlignment="right";
 s.getRange("H35:H38").setNumberFormat("+0;-0;0");
 s.getRange("H35:H38").conditionalFormats.addCustom("=H35<0",{fill:"#FFF0D9",font:{bold:true,color:"#865217"}});
}
wb.recalculate();
function checkSummary(book){
 const sh=book.worksheets.getItem("结果对照");
 for(const [addr,expectedValue] of checkCells){
  const actual=sh.getRange(addr).values[0][0];
  assert.ok(typeof actual==="number"&&Math.abs(actual-expectedValue)<1e-6,addr+": "+actual+" vs "+expectedValue);
  assert.ok(sh.getRange(addr).formulas[0][0]);
 }
}
checkSummary(wb);
const stage=path.join(dst,".validate-"+process.pid+".xlsx");
const out=await SpreadsheetFile.exportXlsx(wb);
await out.save(stage);
const reopened=await SpreadsheetFile.importXlsx(await FileBlob.load(stage));
checkSummary(reopened);
for(const item of sheetChecks){
 const sh=reopened.worksheets.getItem(item.name);assert.ok(sh);
 assert.deepEqual(sh.getRange("A1:"+item.z+"1").values[0],item.headers);
 assert.equal(sh.getRange("A2").values[0][0],item.first);
 assert.equal(sh.getRange("A"+item.last).values[0][0],item.end);
 assert.equal(sh.tables.items.length,1,item.name);
 assert.ok(sh.tables.items[0].showFilterButton,item.name+" filters");
}
for(const sheet of reopened.worksheets.items){
 const used=sheet.getUsedRange().values.flat();
 const errors=used.filter(v=>typeof v==='string'&&/^#(?:REF!|DIV\/0!|VALUE!|NAME\?|N\/A|NUM!|NULL!|CALC!)/.test(v));
 assert.equal(errors.length,0,sheet.name+" formula errors");
}
for(const [sheetName,range] of [["结果对照","A1:M44"],["新增单步","A1:I8"],["历史回放","A1:H8"]]){
 const png=await wb.render({sheetName,range,scale:1,format:"png"});
 await fs.writeFile(path.join(previews,sheetName+".png"),new Uint8Array(await png.arrayBuffer()));
}
const file=path.join(dst,"results.xlsx");
await fs.rename(stage,file);
if(!draft){
 const tmp=path.join(F,".xlsx-"+process.pid);
 await fs.link(file,tmp);
 await fs.rename(tmp,path.join(F,"results.xlsx"));
}
await fs.writeFile(path.join(previews,draft?'draft-checks.json':'checks.json'),JSON.stringify({file,sheetChecks,checkCells},null,2));
console.log(file,sheetChecks.length+1,"sheets",checkCells.length,"formula checks");
