// Excel report for the isolated R3 comparison. Input selection is done by the external scorer.
import {Workbook, SpreadsheetFile, FileBlob} from "@oai/artifact-tool";
import fs from "node:fs/promises";
import path from "node:path";
import assert from "node:assert/strict";

const F=path.resolve(process.env.F);
assert.equal(path.basename(path.dirname(F)), "fusion-v46");
const work=path.join(F,"round3/audit"),draft=process.argv.includes("--draft");
const load=async key=>JSON.parse(await fs.readFile(path.join(work,key+".json"),"utf8"));
const data=await load(draft?"draft-summary":"summary");
const sets={},abbr={old:"R2",new:"R3"};
for(const suite of Object.keys(data.samples))sets[suite]=await load(suite);
const dst=path.join(draft?work:F,"outputs",path.basename(F));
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

Object.assign(labels,{absolute_metric:"世界坐标新增",move:"单目标移动",relative_metric:"中心距新增",move_metric:"世界坐标移动",translation:"按距离平移",archive_move:"历史移动",shift:"挪到参照物旁",unverified_color:"颜色无证据",conflicting_color:"颜色冲突",no_exclusion:"无可排除引用",insufficient_axes:"坐标不完整",infeasible_point:"落点受阻",veto:"否定或询问",it:"指代刚移动的对象",other_ref:"选择另一个对象",focus:"焦点续接",cancel:"取消",other_history:"其他历史输入",robot_move:"要求机器人移动",ordinary_place:"普通抓放",container:"容器抓放",add_near:"相邻新增",scene_layout:"场景布局",robot_layout:"机器人布局",negative:"否定",sequence:"连续操作",reference:"指代",condition:"条件",query:"查询",numeric:"数量与度量",neg_delete:"否定删除",ask_delete:"询问是否删除",neg_color:"否定改色",neg_add:"否定新增",plural_add:"批量新增",mixed_add:"复合新增",two_targets:"两个目标",collection:"集合",mixed_domain:"混合领域",ask_color:"询问颜色",ambiguous_remove:"删除有歧义",correction:"改口"});
Object.assign(reasonCN,{requires_exclusion:"引用的排除条件待确认",invalid_world_point:"坐标系、轴或单位不完整",unconfirmed_color:"颜色证据不足",unconfirmed_exclusion:"无已确认的排除对象",unconfirmed_position:"无法核实落点",unconfirmed_empty:"缺少空容器证据",context_write_not_authorized:"缺少明确写入授权",unattached_attribute:"属性归属不明",multiple_determiners:"修饰范围不唯一",multiple_spatial_scopes:"空间条件不唯一",robot_uncertain:"机器人分类未放行",not_one_predicate:"单一动作不明确",scene_edit_layout_collision:"落点碰撞或越界",missing_motion_goal:"目的地不明确",unknown_color_evidence:"筛选颜色缺少事实",ambiguous_motion_roles:"移动角色不唯一",scene_edit_transform_collision:"变换后碰撞",incomplete_comparison:"比较不完整",not_free_on_table:"目标不在自由桌面",unresolved_relation:"相对关系待确认",distance_without_basis:"距离基准不明"});
const count=(s,w=84)=>[s,w,"count"], word=(s,w=170)=>[s,w,"wrap"],time=(s,w=108)=>[s,w,"ms"], file=(s="R3 证据")=>[s,312,"proof"];
const id=["编号",84,"id"],script=word("用户输入",345),group=word("分组",162);
const others=s=>s==null?null:typeof s==="string"?s:JSON.stringify(s);
const display=x=>x?(x.evidence_block?why(x.evidence_block):why(x.why||x.route_reason)||null):null;
function pathField(x){return x?.proof||null}
function info(r) {
 const a=r?.detail||{};
 const p=r?.binding;
 return [
   p?.target&&"目标 "+p.target,p?.reference&&"参照 "+p.reference,
   a.add?.length&&"新增 "+a.add.join("、"),a.remove?.length&&"移除 "+a.remove.join("、"),
   a.changed?.length&&"改变 "+a.changed.join("、"),
   a.color&&"色值 "+a.color,
   a.xyz&&"中心 "+a.xyz.map(x=>x.toFixed(4)).join(", "),
   a.delta_mm&&"位移 "+a.delta_mm.join(", ")+" mm",
   a.gap_mm!=null?"间隙 "+a.gap_mm+" mm":null,
   a.center_mm!=null?"中心距 "+a.center_mm+" mm":null
 ].filter(Boolean).join("　")||null;
}
const columns=[id,group,script,count("R2 命中"),count("R3 命中"),count("R2 受理"),count("R3 受理"),time("R2 毫秒"),time("R3 毫秒"),count("R2 最终"),count("R3 最终"),word("R2 路径",116),word("R3 路径",116),word("R2 退出原因",188),word("R3 退出或保护原因",202)];
const plain=(r,g,take=true,final=true)=>[r.id,g,r.text,...(take?[n(r.old.hit),n(r.new.hit),n(r.old.fast),n(r.new.fast),r.old.ms,r.new.ms]:Array(6).fill(null)),...((take&&final)?[n(r.old.correct),n(r.new.correct)]:[null,null]),lane(r.old.lane),lane(r.new.lane),display(r.old),display(r.new)];
const slab=[...columns,word("类型",157),word("目标条件",332),word("R3 场景变化",282),["R2 偏差 mm",128,"gap"],["R3 偏差 mm",128,"gap"],count("R2 生成"),count("R3 生成"),word("R3 返回或问题",235),file(),file("R2 证据"),word("语种",90)];
const details=(r,g)=>[...plain(r,g),label(r.group),string(r.want),info(r.new),r.old.detail?.center_error_mm,r.new.detail?.center_error_mm,r.old.gen,r.new.gen,(!r.new.correct?r.new.response:(r.new.errors||[]).join("、")||r.new.status),pathField(r.new),pathField(r.old),({zh:"中文",en:"英文"})[r.lang]];
const current=sets.spoken||[],arch=sets.contrast||[],fresh=sets.fresh||[],former=sets.continuation||[];
function scope(k,r) {
 if (k==="edits")return "原单步";
 if (k==="supplement")return "上一轮口语";
 if (k==="spoken")return "本轮口语";
 if (["move_relative","move_absolute"].includes(r.group))return "上一轮移动";
 if (["relative_metric","absolute_metric"].includes(r.group))return "上一轮定量新增";
 return "上一轮普通";
}
const base=["edits","fresh","supplement","spoken"].flatMap(key=>(sets[key]||[]).filter(r=>!["guards","move_robot"].includes(r.group)).map(r=>({r,g:scope(key,r)})));
const sorted=base.slice().sort((a,b)=>Number(b.g==="本轮口语")-Number(a.g==="本轮口语"));
table("单步编辑","Edits",slab,sorted.map(q=>details(q.r,q.g)));
const movements=base.filter(x=>x.r.want.operation==="move");
if(movements.length||arch.length)table("单目标移动","Movement",slab,[...arch.map(r=>details(r,"历史移动")),...movements.map(({r,g})=>details(r,g))]);
if(current.length)table("本轮口语","Oral",slab,current.map(r=>details(r,label(r.want.operation))));
const cohorts={edits:"原单步",fresh:"上轮扩展",supplement:"上轮口语",spoken:"本轮口语",history:"历史定帧",contrast:"历史移动",continuation:"历史连续",robot:"机器人模块",probes:"边界预检",ols:"改色能力",cautions:"保护专项",memory:"原多轮",transitions:"移动后指代"};
if(former.length)table("历史连续","Timeline",[...columns,word("历史会话",110),count("轮次"),word("R3 前态"),word("R3 整场比较"),word("R3 实际修改",315),word("原记录的修改",315),count("R2 生成"),count("R3 生成"),word("R3 回答",318),file(),file("R2 证据")],former.map(r=>[...plain(r,r.eligible?"原可比编辑":label(r.criterion),r.eligible),r.batch,r.turn,r.new.prestate,r.new.agreement,string(r.new.changes),string(r.new.archived_changes),r.old.gen,r.new.gen,r.new.reply,r.new.proof,r.old.proof]));
table("历史定帧","History",[...columns,word("原任务类型"),word("R3 与原现场比较",172),word("R3 绑定",213),word("原记录位置",275),file(),file("R2 证据")],sets.history.map(r=>[...plain(r,r.eligible?"原可比编辑":r.group==="move"?"历史移动":r.denied?"OLS 禁止":r.group==="other"?"其他轮次":"历史澄清",r.eligible||r.group==="move",false),label(r.group==="other"?"other_history":r.group),r.new.alignment,string(r.new.binding),r.source,r.new.proof,r.old.proof]));
table("机器人回归","Robot",[...columns,word("对象范围",152),word("预期",297),word("R3 参数",280),word("R3 既有差错",150),word("判定一致",118),word("两版分数",113),word("预览比较",132),file(),file("R2 证据")],sets.robot.map(r=>[...plain(r,r.eligible?"机器人任务":"改走编辑领域",r.eligible,false),label(r.group),string(r.want),string(r.new.params),r.new.errors?.join("、"),r.eligible?(r.same_assessment?"一致":"有差异"):"不参评",r.scores_equal?"一致":"有差异",r.has_preview?r.preview_equal?"一致":"有差异":"未生成",r.new.proof,r.old.proof]));
const safety=[...sets.probes.map(r=>[r,"边界预检"]),...fresh.filter(r=>["guards","move_robot"].includes(r.group)).map(r=>[r,r.group==="guards"?"退出快路":"指定机器人"]),...(sets.ols||[]).map(r=>[r,"严格 OLS"]),...(sets.cautions||[]).map(r=>[r,"禁止改动"])];
table("领域与约束","GuardData",[id,group,script,word("分项"),word("R2 路径",132),word("R3 路径",132),["R2 检查",106,"check"],["R3 检查",106,"check"],count("R2 提交"),count("R3 提交"),word("R3 退出或保护原因",228),word("R3 错误",187),word("检查范围",280),file(),file("R2 证据")],
safety.map(([r,g])=>[r.id,g,r.text,r.group?label(r.group):(r.want==="deny"?"不可改色":"允许改色"),lane(r.old.lane),lane(r.new.lane),flag(r.old.correct),flag(r.new.correct),r.old.published,r.new.published,display(r.new),r.new.errors?.join("、"),({"边界预检":"仅校验路由和受理后的预览，允许回退","退出快路":"只核验退出，单列后续提交数","指定机器人":"检查命令和无编辑效果","严格 OLS":"不可改色须拒绝，能改色须生效","禁止改动":"无提交、无意外机器人任务"})[g],r.new.proof,r.old.proof]));
function dialog(r) {
 const legacy=!!r.new.lanes;
 const pair=k=>legacy?r[k].lanes:[r[k].lane,r[k].second_route];
 const total=k=>legacy?r[k].times.reduce((a,b)=>a+b):r[k].chain_sum;
 return [r.id,legacy?label(r.group):label(r.group==="other"?"other_ref":r.group),...r.steps,r.restart?"是":"否",flag(r.old.correct),flag(r.new.correct),pair("old").map(lane).join(" → "),pair("new").map(lane).join(" → "),total("old"),total("new"),r.new.errors?.join("、"),others(r.new.observed||r.new.detail),r.new.proof,r.old.proof];
}
const groups=[...(sets.memory||[]),...(sets.transitions||[])];
if(groups.length)table("多轮指代","Sessions",[id,group,word("第一轮",305),word("第二轮",264),word("中途重启",114),["R2 最终",112,"check"],["R3 最终",112,"check"],word("R2 路径",202),word("R3 路径",202),time("R2 合计毫秒",134),time("R3 合计毫秒",134),word("R3 差错",184),word("R3 变化或终态",288),file(),file("R2 证据")],groups.map(dialog));
const misses=base.filter(({r})=>!r.new.hit).concat(arch.filter(r=>!r.new.hit).map(r=>({r,g:"历史移动"})),former.filter(r=>r.eligible&&!r.new.hit).map(r=>({r,g:"历史连续"})));
table("未命中复核","Issues",[id,group,script,word("R3 处理",143),word("退出或拦截原因",204),word("R3 返回状态",224),count("提交"),time("R3 毫秒",117),word("未覆盖条件",146),word("回退结果或答复",340),word("新旧变化",160),file(),file("R2 证据")],misses.map(({r,g})=>[r.id,g,r.text,lane(r.new.lane),display(r.new),r.new.status,r.new.published,r.new.ms,string(r.new.unknown||r.new.extra),r.new.response||r.new.reply,r.old.hit?"失去原命中":r.new.correct?"经回退完成":"需核查",r.new.proof,r.old.proof]));
const crossings=[];
for (const group of Object.keys(data.attribution)){
 const matrix=(await load("factor-"+group)).rows;
 for (const r of matrix)crossings.push([cohorts[group],r.id,r.text,label(r.expected),...["old_old","new_old","old_new","new_new"].map(c=>n(r[c].ok)),...["old","new"].map(k=>label(r.selected[k])||"未受理"),why(r.new_fixed.exit),r.stages.new]);
}
table("组件互换","Crossing",[group,id,script,word("预期操作",126),count("R2 全部",118),count("只换分类头",139),count("只换解析编译",152),count("R3 全部",118),word("R2 放行操作",150),word("R3 放行操作",150),word("指定操作后仍退出",204),word("R3 阶段",132)],crossings);
if(data.timing) {
 const units={...cohorts,fresh:"上轮普通",old_motion:"上轮移动",old_metric:"上轮定量新增"};
 const timing=[];
 for (const [key,r] of Object.entries(data.timing)){
  for (const arm of ["old","new"]) {
   const a=r[arm],q=a.accepted,cp=a.same;
   timing.push([units[key],abbr[arm],r.count,q.wall_ms.n,q.semantic_ms.mean,q.semantic_ms.p50,q.semantic_ms.p95,q.jev_ms.mean,q.stanza_ms.mean,q.wall_ms.mean,q.wall_ms.p95,cp.wall_ms.n,cp.wall_ms.mean,a.drift.length,r.cross_delta.length]);
  }
 }
 table("三轮复测","Timing",[group,word("版本",90),count("样本数"),count("受理次数",108),time("语义平均 ms",130),time("语义 P50 ms",137),time("语义 P95 ms",134),time("JEV 平均 ms",126),time("Stanza 平均 ms",146),time("预览总均值 ms",144),time("预览 P95 ms",135),count("共同受理次数",146),time("共同受理均值 ms",165),count("版本内不一致样本",165),count("版本间差异样本",165)],timing);
}

const loadOptional=async key=>{try{return await load(key)}catch(err){if(err.code==="ENOENT")return undefined;throw err}};
const revision=await loadOptional("recheck"),sections=await loadOptional("specifics");
const order=await loadOptional("robot-order");
if(order){
 assert.equal(order.lock,data.lock);
 const rows=[];
 for (const [key,slot] of [["combined","先后均衡"],["first","同题先测"],["second","同题后测"]]) {
  for(const ver of ["old","new"]){
   const stats=order.result[ver][key];
   rows.push([slot,abbr[ver],order.shared,stats.wall_ms.n,stats.wall_ms.mean,stats.wall_ms.p50,stats.wall_ms.p95,stats.jev_ms.mean,stats.stanza_ms.mean,stats.semantic_ms.mean,order.changes.length]);
  }
 }
 table("机器人换序","RobotSwap",[word("测试顺序",147),word("版本",90),count("共同受理指令",140),count("计时次数",110),time("预览平均 ms",133),time("预览 P50 ms",133),time("预览 P95 ms",133),time("JEV 平均 ms",133),time("Stanza 平均 ms",144),time("语义平均 ms",133),count("总差异指令",140)],rows);
}

if(sections){
 const chops={color_all:"改色",color_short:"短句改色",combined_add:"多条件新增",relative_add:"相对新增",region_add:"桌面区域新增",point_add:"世界坐标新增"};
 const views=[];
 for (const [scope,total] of Object.entries(sections)){
   for(const [k,v] of Object.entries(total)){
      const d=v.components;
      views.push([{previous:"原 480 条",spoken:"新口语 120 条",one_step:"合计 600 条"}[scope],chops[k]||"全部",v.new.n,v.old.hits,v.new.hits,v.old.hit_rate,v.new.hit_rate,d.new_old,d.old_new,d.new_fixed,v.old.correct,v.new.correct,v.old.total.mean,v.new.total.mean,string(v.causes.new)]);
   }
 }
 table("分项核对","Sections",[word("样本范围",142),word("分项",149),count("总数"),count("R2 命中"),count("R3 命中"),["R2 命中率",120,"rate"],["R3 命中率",120,"rate"],count("只换分类头",130),count("只换解析与编译",158),count("指定操作",120),count("R2 最终正确",139),count("R3 最终正确",139),time("R2 平均 ms",138),time("R3 平均 ms",138),word("R3 未命中阶段",290)],views);
}
if(revision){
 const changes=revision.changes;
 table("首测与复验","Recheck",[group,id,word("原句",330),word("前态原文相同",126),word("终态对照",154),count("首测提交",119),count("修正后提交",139),word("首测拦截原因",180),word("修正后拦截原因",180),word("颜色及角色证据",392),file("本次证据")],changes.map(x=>[cohorts[x.group],x.id,x.text,x.equal_input?"是":"否",x.equal_output?"相同":x.different_allocation_only?"仅场景编号不同":"存在差异",...x.commits,why(x.initial),why(x.verified),string(x.report),x.proof]));
}

const checkCells=[];
const s=summary;
const endRow=name=>sheetChecks.find(q=>q.name===name).last;
const rs=(name,c)=>"'"+name+"'!"+c+"2:"+c+endRow(name);
const defaultRange=s.getRange("A1:N39");
defaultRange.format.font=font(false,text,10);
defaultRange.format.rowHeightPx=30;
defaultRange.format.verticalAlignment="center";
defaultRange.format.fill="#FFFFFF";
widths(s,[["",198],["",77],["",87],["",87],["",94],["",94],["",97],["",112],["",112],["",105],["",105],["",104],["",104],["",96]],39);
function band(address,content,background,foreground,size,high) {
 const t=s.getRange(address);
 t.merge();
 t.values=[[content]];
 t.format.fill=background;
 t.format.font=font(true,foreground,size);
 t.format.rowHeightPx=high;
 t.format.wrapText=true;
 t.format.verticalAlignment="center";
 t.format.horizontalAlignment="left";
}
band("A1:N1","  Brain   /   V4.6      单目标移动与编辑快路      ·      R2  /  R3 同题复测",main,"#FFFFFF",17,51);
band("A2:N2","  纯仿真    ·    计时包含必要回退    ·    机器人只检查任务与预览    ·    运行批次 "+path.basename(F),pale,main,11,31);
function header(index){
 const row=s.getRange("A"+index+":N"+index);
 row.values=[["样本范围","条数","R2 命中","R3 命中","R2 命中率","R3 命中率","增加百分点","R2 受理正确率","R3 受理正确率","R2 最终正确率","R3 最终正确率","R2 平均秒","R3 平均秒","用时降幅"]];
 head(row);row.format.rowHeightPx=42;
}
const register=(column,r,expected)=>{if(typeof expected==="number")checkCells.push([column+r,expected])};
function metric(row,scope,title,source,filter=null,final=true,tempo=true) {
 const set=data.measures[scope];if(!set)return;
 const a=set.old,b=set.new;
 const condition=filter?","+rs(source,"B")+',"'+filter+'"':"";
 const sum=c=>filter?"SUMIFS("+rs(source,c)+condition+")":"SUM("+rs(source,c)+")";
 const num=filter?"COUNTIFS("+rs(source,"B")+',"'+filter+'")':"COUNT("+rs(source,"D")+")";
 const range=s.getRange("A"+row+":N"+row);
 range.format.fill=(row%2===0)? "#EEF4F9":"#FAFCFD";
 range.format.horizontalAlignment="right";
 const textcell=s.getRange("A"+row);textcell.values=[[title]];textcell.format.horizontalAlignment="left";textcell.format.font=font(true,main,10);
 const f=[num,sum("D"),sum("E"),"C"+row+"/B"+row,"D"+row+"/B"+row,"(F"+row+"-E"+row+")*100",
    a.accepted?"C"+row+"/"+sum("F"):null,b.accepted?"D"+row+"/"+sum("G"):null,
    final?sum("J")+"/B"+row:null,final?sum("K")+"/B"+row:null,
    tempo?sum("H")+"/B"+row+"/1000":null,tempo?sum("I")+"/B"+row+"/1000":null,tempo?"1-M"+row+"/L"+row:null];
 const raw=[a.n,a.hits,b.hits,a.hit_rate,b.hit_rate,100*(b.hit_rate-a.hit_rate),a.accuracy,b.accuracy,final?a.final_rate:null,final?b.final_rate:null,tempo?a.total.mean/1000:null,tempo?b.total.mean/1000:null,tempo?1-b.total.mean/a.total.mean:null];
 for(let i=0;i<f.length;i++) {
    const c=letter(i+1),cell=s.getRange(c+row);
    if(f[i]===null) {cell.values=[["—"]];continue;}
    cell.formulas=[["="+f[i]]];
    register(c,row,raw[i]);
    cell.setNumberFormat(i<3?"0":c==="G"?"+0.0;-0.0;0.0":c==="L"||c==="M"?"0.000":"0.0%");
 }
 for (const c of ["D","F","I","K","M"]) {const t=s.getRange(c+row);t.format.fill=mint;t.format.font=font(true,secondary);}
}
band("A3:N3","  01    独立单步编辑       /       原 480 条与新增口语 120 条同题对照",secondary,"#FFFFFF",11,31);
header(4);
metric(5,"one_step","独立编辑合计","单步编辑");
metric(6,"previous","原题合计","单步编辑","<>本轮口语");
for (const [idx,key,labelText] of [[7,"edits","原单步"],[8,"fresh_regular","上一轮普通"],[9,"supplement","上一轮口语"],[10,"fresh_move","上一轮移动"],[11,"fresh_point","上一轮定量新增"],[12,"spoken","本轮口语"]])
  metric(idx,key,labelText,"单步编辑",labelText);
band("A13:N13","  02    移动、口语分项与历史会话       /       与上表有交叉，请勿重复相加",secondary,"#FFFFFF",11,31);
metric(14,"all_moves","两批单目标移动","单目标移动","<>历史移动");
for(const [idx,kind] of [[15,"move"],[16,"add"],[17,"update_properties"],[18,"remove"]])metric(idx,"spoken_"+kind,"口语 · "+label(kind),"本轮口语",label(kind));
metric(19,"contrast","历史移动","单目标移动","历史移动");
metric(20,"continuation","连续历史 · 原范围","历史连续","原可比编辑");
band("A21:N21","  03    固定现场的预检       /       未启动回退，不与上组比较端到端用时",secondary,"#FFFFFF",11,31);
header(22);
metric(23,"history","历史单步 · 原范围","历史定帧","原可比编辑",false,false);
metric(24,"history_move","历史单步 · 移动","历史定帧","历史移动",false,false);
metric(25,"robot","机器人 · 同策略","机器人回归","机器人任务",false,false);
band("A26:N26","  04    如何读表",main,"#FFFFFF",11,31);
const features=[
 "命中率按正确完成的快路请求除以样本总数计算。受理正确率的分母只包括快路受理的请求。没有受理或没有测量时以横线显示。",
 "最终正确率包含完整流程的回退。平均耗时按临时 Brain 的返回时间计算，含必要的 27B 调用，不含浏览器与机械臂运动。",
 "独立编辑以场景与回执核验。新增和移动核对旋转后的包围盒中心，指定落点或距离允许 2 mm 误差。移动还要保持实例、姿态及其他属性。",
 "连续历史按整场与原归档比对。前序动作未执行或本轮有保护性拒绝时，场景可能不同。实际修改与原记录在「历史连续」中并列。",
 "机器人模块的 150 条中有 4 条按既定约定归编辑，其余 146 条比较受理、对象参数及预览。没有下发控制端。",
 "明细中的 1 表示命中、受理或正确，0 表示相反。空白表示不适用。R2 和 R3 的证据路径均相对于本轮报告目录。",
 "「三轮复测」只计模块预览，未经过提交授权。「机器人换序」逐题平衡先后。JEV 与 Stanza 并行。组件互换只作原因分析。"
];
features.forEach((m,i)=>band("A"+(27+i)+":N"+(27+i),"  "+m,i%2? "#F7FAFC":pale,grey,10,31));
band("A34:N34","  05    运行完整性       /       受控场景副本与请求重放",main,"#FFFFFF",11,31);
const checks=data.transactions.totals;
const passed=Object.values(data.tests).reduce((v,t)=>v+t.tests-t.errors-t.failures-t.skipped,0);
band("A35:N35","  两版合计回执核对 "+data.transactions.requests+" 轮。重复请求核查 "+(checks.old.duplicate_checks+checks.new.duplicate_checks)+" 次，机器人实际执行 "+(checks.old.executed+checks.new.executed)+" 次。自动测试通过 "+passed+" 项。",mint,secondary,10,33);
band("A36:N36","  R2 取首测的稳定基准，R3 取提交校验修正后的整轮复验。两次新版数据分别保留，详见 report.md。",pale,main,10,32);
s.freezePanes.freezeRows(4);
for(const sh of wb.worksheets.items)sh.showGridLines=false;
wb.recalculate();
const snap=await wb.inspect({kind:"table",range:"结果对照!A4:N12",include:"values,formulas",tableMaxRows:9,tableMaxCols:14,maxChars:9200});
await fs.writeFile(path.join(previews,"summary-check.txt"),snap.ndjson||JSON.stringify(snap));
function checkSummary(book){
 const sh=book.worksheets.getItem("结果对照");
 for (const [addr,expected] of checkCells) {
   const actual=sh.getRange(addr).values[0][0];
   const tol=addr.startsWith("N")?1e-4:1e-6;
   assert.ok(typeof actual==="number" && Number.isFinite(actual) && Math.abs(actual-expected)<tol,addr+" "+String(actual)+" vs "+expected);
   assert.ok(sh.getRange(addr).formulas[0][0]);
 }
}
checkSummary(wb);
for (const sh of wb.worksheets.items){
 const range=sh===s||sh.name==="结果对照"?"A1:N36":("A1:"+({多轮指代:"I",三轮复测:"H",未命中复核:"H",领域与约束:"J",组件互换:"H"}[sh.name]||"K")+"7");
 const png=await wb.render({sheetName:sh.name,range,scale:1,format:"png"});
 await fs.writeFile(path.join(previews,sh.name+".png"),new Uint8Array(await png.arrayBuffer()));
}
if(!draft){
 const temp=path.join(dst,".validating-"+process.pid+".xlsx");
 const out=await SpreadsheetFile.exportXlsx(wb);
 await out.save(temp);
 const book=await SpreadsheetFile.importXlsx(await FileBlob.load(temp));
 checkSummary(book);
 for(const item of sheetChecks){
    const sh=book.worksheets.getItem(item.name);
    assert.deepEqual(sh.getRange("A1:"+item.z+"1").values[0],item.headers);
    assert.equal(sh.getRange("A2").values[0][0],item.first);
    assert.equal(sh.getRange("A"+item.last).values[0][0],item.end);
    assert.equal(sh.tables.items.length,1,item.name);
    assert.ok(sh.tables.items[0].showFilterButton);
 }
 for(const sheet of book.worksheets.items) {
    const bad=sheet.getUsedRange().values.flat().filter(x=>typeof x==="string"&&/^#(?:REF!|DIV\/0!|VALUE!|NAME\?|N\/A|NUM!|NULL!|CALC!)/.test(x));
    assert.equal(bad.length,0,sheet.name);
 }
 await fs.rename(temp,path.join(dst,"results.xlsx"));
}
await fs.writeFile(path.join(previews,draft?"draft-checks.json":"checks.json"),JSON.stringify({sheetChecks,checkCells},null,2));
console.log(draft?"Draft":"Exported",sheetChecks.length+1,"sheets",checkCells.length,"formula checks");
