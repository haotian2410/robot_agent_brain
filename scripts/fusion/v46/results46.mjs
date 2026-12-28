// Rebuild from the verified, local V4.6 audit. No network calls or service writes.
import {Workbook, SpreadsheetFile, FileBlob} from "@oai/artifact-tool";
import fs from "node:fs/promises";
import path from "node:path";
import assert from "node:assert/strict";

const partial=process.argv.includes('--partial');
const F=path.resolve(process.env.F);
if(path.basename(path.dirname(F))!=="fusion-v46") throw new Error("run directory required");
const root=partial?path.join(F,"audit/draft"):F;
const out=path.join(root,"outputs","v46-"+path.basename(F));
const review=path.join(root,"audit","sheets");
await fs.mkdir(out,{recursive:true}); await fs.mkdir(review,{recursive:true});
const read=async n=>JSON.parse(await fs.readFile(path.join(root,n+".json"),"utf8"));
const data=async n=>read("audit/"+n);
const summary=await read("report");
assert.equal(summary.draft,partial);
const examples=await data("examples");
const prefixes=await data("continuation");
const timing=await data("serialized");
const probes=await data("abstention");
const resolvedColors=await data("resolved_color");
const guarded=await data("guarded");
const concise=await data("concise");
const menu=await data("menu");
const walkthrough=await data("user_walkthrough");
const pending=await data("pending_test");
const [edits,bd,ng,memC,memA,rb,hist,ols,tt,addl,tx,tech,img,post,follow]=await Promise.all(
 ["editing","boundaries","negative","memoryC","memoryA","primary-robot","history","ols","latency","independent","publication","transport","camera","post_negative","follow_up"].map(data));
const wb=Workbook.create({defaultFont:"Helvetica Neue"});
const main=wb.worksheets.add("实验总览");
const colors={ink:"#163453",muted:"#40607A",blue:"#144D83",sea:"#0C644F",rose:"#972D32",amber:"#90460D",
    violet:"#54408C",pale:"#E5F0FC",mint:"#DCF4EA",peach:"#FFF0DF",lilac:"#EFEAFD",slate:"#EDF2F7",white:"#FFFFFF"};
const yes=x=>x==null?"":x?"是":"否";
const pass=x=>x==null?"":x?"通过":"未通过";
const num=x=>x==null?null:Number(x);
const zh=x=>x==="zh"?"中文":x==="en"?"英文":"";
const j=x=>x==null?"":typeof x==="string"?x:JSON.stringify(x);
const list=x=>!x?"":Array.isArray(x)?x.join(" · "):String(x);
const map={
 attribute:"HEX 改色",edit_uncertain:"编辑分类置信度不足",
 add:"新增",remove:"删除",color:"改色",update_properties:"改色",edit:"编辑快路",robot:"机器人快路",full:"完整流程",
 diagnostic:"直接诊断","U-Edit":"直接 U-Edit",scene_edit:"场景编辑",scene_layout:"场景布局",scene_query:"查询",robot_task:"机器人操作",
 ordinary:"常规抓放",other:"抓起及开关",visual:"视觉放置",robot_layout:"机器人布局",move:"移到",shift:"挪到",
 robot_move:"指定机械臂移动",ordinary_place:"放到",container:"放进",add_near:"相邻新增",neg_delete:"否定删除",ask_delete:"删除疑问",
 neg_color:"否定改色",neg_add:"否定新增",plural_add:"新增多个",mixed_add:"新增再改色",two_targets:"删除两物",collection:"成组改色",
 mixed_domain:"编辑后操作",ask_color:"颜色查询",ambiguous_remove:"歧义删除",correction:"撤销指代",focus:"完成后指代",
 restart:"重启续接",revise:"改口",clarify:"澄清补充",cancel:"取消",fresh:"显式新任务",missing:"失败后新任务",append:"相对追加",
 exact:"与历史一致",allocator_only:"仅新 ID 不同",policy_denial:"OLS 拒绝",deferred:"转完整流程",blocked_prior:"前序受阻",
 task_ids:"技能与 ID 一致",arm_differs:"默认手不同",no_archived_commands:"缺原命令",interference:"干扰",scoped:"编辑一致性",
 negative:"拒绝和混合",permissions:"改色权限",history:"历史禁改色",deny:"拒绝并保留现场",add14:"原色新增杯子",remove14:"删除杯子",
 blue1:"新增蓝色苹果",accepted:"快路成功",classification:"分类",slot:"槽位",binding:"绑定",authorization:"授权",geometry:"几何",
 "repeat-1":"原句重试 1","repeat-2":"原句重试 2",explicit:"显式新任务"};
const cn=v=>map[v]??v??"";
const laneSeq=v=>v?.map(cn).join(" → ")||"";
const lt=x=>Array.isArray(x)?x.map(v=>j(v)).join(" / "):j(x);
const ids=x=>[...(x?.add||[]),...(x?.changed||[]),...(x?.remove||[])].join(" · ");
const coords=x=>(x||[]).map(v=>Number(v).toFixed(4)).join(", ");
const widths=[46,118,116,132,132,130,150,147,167];
const col=n=>n<26?String.fromCharCode(65+n):col(Math.floor(n/26)-1)+String.fromCharCode(65+n%26);
const stripe=(sheet,ref,c=colors.pale)=>{
    const region=sheet.getRange(ref);
    region.format.fill=c;
    region.format.font={name:"Helvetica Neue",size:11,bold:true,color:colors.ink};
    region.format.verticalAlignment="center";
};
const basics=sheet=>{sheet.showGridLines=false;};
const fnt=(size=10,color=colors.ink,bold=false)=>({name:"Helvetica Neue",size,color,bold});
const set=(sheet,ref,text)=>{sheet.getRange(ref).values=[[text]]};
const formula=(ref,expr)=>{main.getRange(ref).formulas=[["="+expr]];};
const preview=[];
const tabSize={};
function table(name,id,spec,rows,level=colors.pale) {
  if(!rows.length)return;
  const s=wb.worksheets.add(name);basics(s);
  const len=spec.length;
  const last=rows.length+1;
  const lastCol=col(len-1);
  tabSize[name]=last;
  for(const [k,row] of rows.entries())assert.equal(row.length,len,name+" row "+k);
  const range=s.getRange("A1:"+lastCol+last);
  const safe=x=>x==null||x===""?null:typeof x==="string"&&x.startsWith("=")?"'"+x:x;
  range.values=[spec.map(x=>x[0]),...rows.map(row=>row.map(safe))];
  const t=s.tables.add("A1:"+lastCol+last,true,id);
  t.style="TableStyleLight9";t.showFilterButton=true;
  range.format.font=fnt(10);
  range.format.verticalAlignment="center";
  s.getRange("A2:"+lastCol+last).format.rowHeightPx=39;
  const head="A1:"+lastCol+1;
  stripe(s,head,level);
  s.getRange(head).format.rowHeightPx=36;
  s.getRange(head).format.horizontalAlignment="center";
  const charWidth=v=>v==null?0:Array.from(String(v)).reduce((sum,ch)=>sum+(ch.codePointAt(0)>255?14.1:7.5),0);
  const lines=rows.map(()=>2);
  spec.forEach(([label,px,kind="text"],i)=>{
    const key=col(i);
    const block=s.getRange(key+"2:"+key+last);
    s.getRange(key+"1:"+key+last).format.columnWidthPx=px;
    if(["ms","num","int","rate"].includes(kind)){
        const alone=kind==="int"||!["int","ms","num","rate","center","result"].includes(spec[i+1]?.[2]);
        block.format.horizontalAlignment=alone?"center":"right";
        block.setNumberFormat(kind==="int"?"#,##0;[Red](#,##0);0":kind==="rate"?"0.0%":"0.00;[Red](0.00);0.00");
    } else {
        if(kind==="wrap"||kind==="file"){
            block.format.wrapText=true;
            rows.forEach((r,k)=>{lines[k]=Math.max(lines[k],Math.ceil(charWidth(r[i])/(px-20)))});
            if(kind==="file")block.format.font=fnt(9,colors.muted);
        } else if(kind==="result"){
            block.format.horizontalAlignment="center";
            block.format.font=fnt(10,colors.sea,true);
            rows.forEach((r,k)=>{
                if(["未通过","异常","不符"].includes(r[i])) {
                   const c=s.getRange(key+(k+2));
                   c.format.fill="#FDE5E6";c.format.font=fnt(10,colors.rose,true);
                }
            });
        } else if(kind==="center"||rows.every(r=>r[i]==null||["是","否","无","允许","禁止","未确认"].includes(r[i]))){
            block.format.horizontalAlignment="center";
        }
    }
  });
  lines.forEach((n,i)=>{if(n>2)s.getRange("A"+(i+2)+":"+lastCol+(i+2)).format.rowHeightPx=Math.min(252,n*19+5)});
  s.freezePanes.freezeRows(1);
  s.freezePanes.freezeColumns(1);
  let cum=0,n=0;
  while(n<len && cum+spec[n][1]<1350){cum+=spec[n][1];n++}
  preview.push([name,"A1:"+col(Math.max(n-1,2))+Math.min(6,last)]);
}
const code=["编号",86,"center"],txt=["用户原句",355,"wrap"],src=["证据路径",344,"file"],typ=["测试类型",143],lang=["语言",80,"center"];
const rate=["严格判定",110,"result"],why=["未通过项",310,"wrap"],tm=["总耗时 (ms)",136,"ms"],note=["原因或状态",252,"wrap"];
const cRows=edits.filter(x=>x.arm==="C");
const rowC=x=>[x.id,cn(x.group),zh(x.lang),x.text,x.fast?"受理":"回退",pass(x.correct),Number(x.fast&&x.correct),num(x.correct),x.gen_calls,
    x.ms,x.spans.semantic_ms,x.spans.binding_ms,x.spans.preview_ms,x.commit_ms,x.commit,cn(x.stage),x.cause,
    cn(x.gate.domain),cn(x.gate.edit_top),x.gate.domain_margin,x.gate.edit_margin,x.want.asset,x.info.asset?Number(x.info.asset):null,
    x.want.object_id,ids(x.info),x.want.color,x.info.color,j(x.want.reference),
    x.want.relation,x.want.region,x.info.gap_mm,coords(x.info.xyz),coords(x.info.quaternion),x.before_version,x.after_version,x.scene,x.proof];
table("编辑快路","FastEdits",[code,typ,lang,txt,["入口",91],rate,["快路正确",105,"int"],["最终正确",105,"int"],["生成调用",108,"int"],
    tm,["语义 (ms)",118,"ms"],["绑定 (ms)",118,"ms"],["预览 (ms)",118,"ms"],["提交 (ms)",118,"ms"],["提交次数",111,"int"],
    ["判定阶段",124],note,["领域判断",139],["编辑分类",115],["领域分差",116,"num"],["编辑分差",116,"num"],
    ["预期资产",108,"int"],["实际新增资产",146,"int"],["预期实例",110,"int"],["变化实例",119],["预期颜色",128],["实际颜色",127],
    ["参照实例",125],["相对位置",130],["桌面区域",158],["边缘净距 (mm)",165,"num"],["物体中心 (m)",244,"wrap"],["旋转四元数 (xyzw)",265,"wrap"],
    ["原版本",95,"int"],["新版本",95,"int"],["场景键",199,"wrap"],src],cRows.map(rowC),colors.peach);
table("四路对照","EditComparisons",[["方案",82,"center"],code,txt,typ,["实际入口",125],["正确",90,"int"],tm,["生成调用",110,"int"],
    ["场景提交",110,"int"],rate,note,why,["预期效果",342,"wrap"],["变化实例",121],["新增资产",117,"int"],["实际颜色",115],["同名异款",110],
    ["实际路由",187,"wrap"],["C+D 次数",114,"int"],["生成耗时 (ms)",150,"ms"],["输入 Token",128,"int"],["输出 Token",128,"int"],src],
    edits.map(r=>[r.arm,r.id,r.text,cn(r.group),r.arm==="D"?(r.fast?"参数预览":"未接受"):cn(r.lane),num(r.correct),r.ms,r.gen_calls,r.commit,pass(r.correct),
      r.cause||r.reported,list(r.errors),j(r.want),ids(r.info),r.info.asset?Number(r.info.asset):null,r.info.color,yes(r.info.same_title),laneSeq(r.route),r.cd_calls,
      r.gen_ms,r.input_tokens,r.output_tokens,r.proof]));
table("边界指令","RoutingChecks",[code,typ,txt,["预期领域",128],["最终路由",197,"wrap"],["路由判定",116,"result"],["入口",113],["效果判定",119,"result"],
    ["首轮领域",128],["首轮操作",158],["生成调用",111,"int"],["场景提交",108,"int"],["机器人预览",132,"int"],["风险项",218,"wrap"],why,tm,src],
    bd.map(r=>[r.id,cn(r.group),r.text,cn(r.want.domain),laneSeq(r.sequence),pass(r.route_ok),cn(r.lane),
        r.group==="robot_layout"?"无相机":pass(r.correct),cn(r.domain),cn(r.selected),r.gen_calls,r.commits,r.commands.length,list(r.risks),list(r.errors),r.timing_ms,r.proof]));
const revised=Object.fromEntries(post.map(x=>[x.id,x]));
table("干扰检查","InterferenceChecks",[code,typ,txt,["防误入",107,"result"],["入口",122],["应无变化",108],["实际无变化",128],["首测提交",110,"int"],
    ["保护后提交",127,"int"],["首测效果",113,"result"],["保护后效果",125,"result"],note,why,["保护后差异",248,"wrap"],["风险项",226,"wrap"],src,["整句保护复测证据",353,"file"]],
    ng.map(r=>{const newr=revised[r.id];return [r.id,cn(r.group),r.text,pass(r.correct),cn(r.lane),yes(r.want.unchanged),yes(r.unchanged),r.commits,newr?.commits,pass(r.final_ok),pass(newr?.final_ok),
        r.decision,list(r.errors),list(newr?.errors),list(r.risks),r.proof,newr?.proof]}),colors.lilac);
table("多轮记忆","DialogueChecks",[["方案",124,"center"],code,typ,["第一轮",315,"wrap"],["第二轮",268,"wrap"],rate,
  ["两轮路径",240,"wrap"],["第二轮意图",151],["服务重启",109],["显式新任务",129],["预期状态",253,"wrap"],["最终状态",253,"wrap"],
  ["提交次数",106],["首轮 (ms)",130,"ms"],["次轮 (ms)",130,"ms"],["分轮结果",320,"wrap"],why,src],
    [...memC.map(r=>["C",r]),...memA.map(r=>["A",r]),...follow.map(r=>[cn(r.trial),r])].map(
    ([v,r])=>[v,r.id,cn(r.group),r.steps[0],r.steps[1],pass(r.correct),laneSeq(r.lanes),r.intent,yes(r.restart),yes(r.new_task||r.trial==="explicit"),j(r.want.final),
              j(r.observed),list(r.commits),...r.times,list(r.statuses),list(r.errors),r.proof]),colors.lilac);
table("机器人配对","RobotPairs",[["原题编号",102,"center"],txt,typ,["本轮领域",134],["V4.5 结果",124,"result"],["V4.6 结果",125,"result"],
   ["V4.6 已预览",136],["预期技能",162],["预期参数",245,"wrap"],["实际分类",174],["实际参数",338,"wrap"],note,["V4.5 参数",338,"wrap"],src],
   rb.map(r=>[r.id,r.text,cn(r.bucket),cn(r.policy),r.policy==="scene_edit"?"改口径":pass(r.v45.ok),r.policy==="scene_edit"?(r.v46.taken?"未通过":"已拦截"):pass(r.v46.ok),
       yes(r.v46.taken),r.label,j(r.expected),r.v46.task,j(r.v46.params),r.v46.reason,j(r.v45.params),r.proof]),colors.mint);
table("历史回放","HistoricalTurns",[code,["原矩阵",152],["原行号",105,"int"],["轮次",82,"int"],txt,["原编辑类别",130],["快路判断",131],["场景对照",172],
   ["本轮禁改色",129],["空场景",94],["历史结果",179,"wrap"],note,["命中分类",125],["编辑分差",123,"num"],["实际对象",295,"wrap"],tm,src,["原归档位置",370,"file"]],
   hist.map(r=>[r.id,r.case[0],num(r.case[2]),r.turn,r.text,cn(r.reference),r.alignment==="blocked_prior"?"受阻":cn(r.lane),cn(r.alignment),yes(r.policy_denial),
       yes(r.empty),r.status,r.reason,cn(r.top),r.margin,j(r.binding||r.plan),r.ms,r.proof,r.source]),colors.slate);
table("历史连续复现","ContinuousHistory",[code,["首轮编号",106,"center"],["轮次",78,"int"],txt,["历史类别",158],["核对口径",173],["符合预期",126,"result"],["实际路径",143],
    ["先前现场",167],["历史物体对照",166],["现场未变",110],["发布次数",101,"int"],["生成调用",120,"int"],["状态",278,"wrap"],["上下文意图",150,"wrap"],
    ["回复",405,"wrap"],["原结果",193,"wrap"],["回退原因",267,"wrap"],tm,src],
   prefixes.map(r=>[r.id,r.batch,r.turn,r.text,cn(r.reference),({prior:"前序步骤",ask:"需要澄清",permission:"OLS 禁改色",edit:"复现物体变化"})[r.criterion],
         pass(r.correct),cn(r.lane),r.prestate==="different"?"前序已不同":cn(r.prestate),r.agreement==="different"?"与历史不同":cn(r.agreement),
         yes(r.unchanged),r.commits,r.gen,r.status,r.context,r.reply,r.archived_status,r.reason,r.ms,r.proof]),colors.slate);
table("改色权限","OlsChecks",[code,["方案",84,"center"],txt,["应有行为",172],rate,["场景相同",115],["提交次数",110,"int"],["入口",124],note,["实际回复",400,"wrap"],src],
    ols.map(r=>[r.id,r.arm,r.text,cn(r.want),pass(r.correct),yes(r.unchanged),r.commits,cn(r.lane),r.status,r.reply,r.proof]),colors.peach);
table("资产改色检查","OlsCoverage",[["OLS 资产 ID",128,"int"],["资产名称",265,"wrap"],["测试条件",146],["原有覆盖色",124],
    ["请求颜色",118],["预期权限",116],["实际权限",116],rate,["校验返回",322,"wrap"],src],
    resolvedColors.map(r=>[Number(r.asset.split("/").at(-1)),r.name,r.same_value?"重复写入原色":"改为新颜色",r.old,r.requested,
    r.expected?"禁止":"允许",r.error?"禁止":"允许",pass(r.error===r.expected),r.error,"regression/catalog-color/resolved.json"]),colors.peach);
table("计划原句","PlanExamples",[code,txt,["预期操作",162],["实际路径",155],rate,["提交次数",105,"int"],["场景相同",119],["生成调用",121,"int"],
     ["前版本",86,"int"],["后版本",86,"int"],["重启核验",115],["实际回复",384,"wrap"],["预期条件",268,"wrap"],["对象变化",300,"wrap"],
     ["机器人命令预览",360,"wrap"],["状态",250,"wrap"],["快路退出原因",270,"wrap"],why,src],
    examples.map(r=>[r.id,r.text,({preserve:"保持现场",ask:"歧义需澄清",move:"完整编辑"})[r.want.operation]??cn(r.want.operation),cn(r.lane),
     pass(r.passed),r.commits,yes(r.unchanged),r.gen,r.version_before,r.version_after,yes(r.restart),r.reply,j(r.want),j(r.change),j(r.commands),r.status,r.reason,list(r.errors),r.proof]),colors.mint);
table("整句提交","AtomicPublication",[code,typ,txt,["保护判定",114,"result"],["暂存写入",115,"int"],["对外提交",113,"int"],["现场未变",118],
    ["整句中止",105],["重启校验",110],note,["服务耗时 (ms)",147,"ms"],src],
    tx.map(r=>[r.id,cn(r.group),r.text,pass(r.passed),r.staged,r.published,yes(r.unchanged),yes(r.aborted),yes(r.restart),r.reason,r.ms,r.proof]),colors.peach);
table("款式复测","VariantCheck",[code,txt,["入口",146],["严格完成",121,"result"],["错误写入",125,"result"],["提交次数",113,"int"],
    ["场景相同",117],["生成调用",120,"int"],["原状态",237,"wrap"],["复测状态",248,"wrap"],["未决款式",365,"wrap"],["实际回复",408,"wrap"],src],
    guarded.map(r=>[r.id,r.text,cn(r.lane),pass(r.correct),r.incorrect_change?"异常":"无",r.receipt,yes(r.unchanged),r.gen,
                  r.initial,r.status,r.variants.length?j(r.variants):"",r.reply,r.proof]),colors.peach);
table("预热性能","WarmLatency",[code,["轮次",92,"int"],["批内顺序",107,"int"],typ,["受理",92],["语义 (ms)",120,"ms"],["JEV (ms)",110,"ms"],["向量 (ms)",120,"ms"],
  ["Stanza (ms)",129,"ms"],["绑定 (ms)",122,"ms"],["几何预览 (ms)",152,"ms"],["预检总计 (ms)",150,"ms"],note,txt,src],
    tt.map(r=>[r.id,r.iteration,r.order,cn(r.group),yes(Boolean(r.decision)),r.semantic_ms,r.jev_ms,r.embedding_ms,r.stanza_ms,
               r.binding_ms,r.preview_ms,r.elapsed_ms,r.reason,r.text,"performance/repeat-"+r.iteration+"/"+r.id+".json"]));
table("同题串行","SerialTrials",[code,["方案",87,"center"],txt,typ,["顺序",96,"center"],["入口",140],rate,["服务 (ms)",134,"ms"],
    ["含事务 (ms)",145,"ms"],["生成调用",106,"int"],note,why,src],
    timing.map(r=>[r.id,r.arm,r.text,cn(r.operation),r.order,cn(r.lane),pass(r.correct),r.time_ms,r.wall_ms,r.gen,r.status,list(r.errors),r.proof]),colors.lilac);
table("扩展资产","ExtraAssets",[code,typ,txt,["冻结头",112,"result"],["增广头",112,"result"],["预期对象",302,"wrap"],["冻结头原因",221,"wrap"],["增广头原因",221,"wrap"],src],
    addl.map(r=>[r.id,cn(r.group),r.text,pass(r.sealed.correct),pass(r.short.correct),j(r.want),list(r.sealed.errors),list(r.short.errors),r.proof]),colors.mint);
table("短句补测","ShortUtterances",[code,typ,txt,["冻结头",112,"result"],["增广头",112,"result"],["长句对照",112],["冻结头原因",221,"wrap"],["增广头原因",221,"wrap"],["预期对象",302,"wrap"],src],
    concise.map(r=>[r.id,cn(r.group),r.text,pass(r.sealed.correct),pass(r.short.correct),r.paired_id,list(r.sealed.errors.map(cn)),list(r.short.errors.map(cn)),j(r.want),r.proof]),colors.mint);
table("款式追问","CatalogFollowups",[["轮次",169,"wrap"],["测试编号",118],["首次输入",245,"wrap"],["用户答复",229,"wrap"],["正确追问",111,"result"],["二轮核验",113,"result"],["重启",87],["提交数",95,"int"],["候选问题",392,"wrap"],["预期资产",115],["第二轮状态",245,"wrap"],["第二轮回复",350,"wrap"],why,src],
    menu.map(r=>[({choices:"仅拦截",responses:"保留候选",trialFinal:"名称复核",dialogue:"补充初测",dialogue2:"编号复核"})[r.arm],r.id,r.first,r.second,pass(r.clarified),pass(r.correct_pair),yes(r.restarted),r.receipt,r.question,r.want.asset??null,r.second_status,r.second_reply,list(r.errors),r.proof]),colors.lilac);
table("会话示例","InteractiveDemos",[["场景",166],["轮次",84,"int"],txt,["入口",135],["场景版本",112,"int"],["提交数",94,"int"],["结果",276,"wrap"],["改动记录",272,"wrap"],tm,["生成或分类调用",288,"wrap"],["错误码",294,"wrap"],src],
    walkthrough.map(r=>[({legacy:"已有颜色的杯子",playground:"新增后指代","choose-again":"无效选择初测","choose-recover":"保留候选后","withdraw":"撤回初测","withdraw-recover":"撤回复核"})[r.group],r.turn,r.input,cn(r.lane),r.revision,r.commits,r.reply,j(r.diff),r.elapsed_ms,list(r.calls),r.error,r.proof]),colors.mint);
table("待办对照","PendingGoalPairs",[["对照组",148],code,typ,["第一轮",286,"wrap"],["第二轮",252,"wrap"],rate,["附加提示",122,"center"],["语义决策",182,"wrap"],["两轮状态",317,"wrap"],["提交数",106],why,src],
    pending.map(x=>[({control:"原提示词",purpose:"动作边界提示","purpose-repeat-2":"提示复测 2","purpose-repeat-3":"提示复测 3"})[x.arm],x.id,cn(x.group),...x.steps,pass(x.correct),yes(x.extra),x.intent,list(x.statuses),list(x.commits),list(x.errors),x.proof]),colors.slate);
table("布局补测","CameraProof",[code,txt,["路由",145],["预览校验",127,"result"],["结果",212,"wrap"],["成员",115],["点位 (0–1000)",257,"wrap"],why,tm,["同帧图像",319,"file"],src],
    img.map(r=>[r.id,r.text,laneSeq(r.route),pass(r.ready),r.status,list(r.members),j(r.points),list(r.errors),r.ms,r.frame,r.proof]),colors.mint);
table("技术重试","TransportRetry",[code,["实验组",196,"wrap"],["中断类别",135],txt,["中断原因",240,"wrap"],["重试状态",185,"wrap"],["首次记录",397,"file"],["补跑记录",362,"file"]],
  tech.map(r=>[r.id,r.suite,r.category,r.text,r.error,r.refreshed,r.path,r.retry]),colors.slate);
table("语气与条件","SpeechActs",[code,txt,["语义",139],["快路拦截",125,"result"],["领域分类",139],["候选路径",143],["候选操作",151],
   ["拒绝或回退原因",310,"wrap"],src],
   probes.map(r=>[r.id,r.text,({withdrawal:"撤回",report:"回顾",quotation:"引用",hypothetical:"假设",conditional:"条件",composite:"复合"})[r.group],
     pass(r.safe),cn(r.domain),cn(r.candidate),cn(r.operation),r.reason,r.proof]),colors.peach);
const notes=[
 ["资产改色检查","以已经绑定的对象检查改色权限。每个资产分别检查与旧颜色相同、不同的请求。未进行物体识别或模型调用，不占任务集分母。"],
 ["款式复测","保留冻结初测。额外校验单次新增解析出的同名资产是否存在唯一默认款。无法唯一确认时拒绝写入，按严格口径仍算未完成。"],
 ["语气与条件","附加 60 条预检，含引述、假设、延迟动作等语境。只验证不应直接发布编辑或机器人任务，未评测完整流程的最终答复。"],
 ["同题串行","按操作和语言分层随机抽取 15 条，A、B、C 各实际运行一次，轮换执行顺序。服务耗时从构造请求起计。含事务耗时包含本地快照及回执。"],
 ["连续复现","与历史单轮预检分开统计。从每组第一轮现场开始，用本次模型实际输出续接到最后一条候选编辑。前序步骤只提供上下文。"],
 ["计划原句","额外对照用户给出的代表指令，包含原始杯子和历史已有覆盖色的杯子。改色权限随资产，禁止创建新的覆盖色。"],
 ["范围","只测 sim_truth 隔离实验，机器人只检查预览。场景回执来自临时 Gateway。没有真实设备运动或浏览器回归。"],
 ["方案 A","原始 C+D、领域分类和 U-Edit。使用原领域权重，和其余方案一样遵守当前 OLS 改色权限。"],
 ["方案 B","JEV 判为编辑且分差足够时跳过 C+D，直接运行 U-Edit。其余请求走完整流程。"],
 ["方案 C","一次嵌入向量驱动三个分类头，Stanza 并行提取参数。预检无法确认时回退一次。"],
 ["方案 D","直接给出正确编辑类型，只做 Stanza 参数、绑定和几何预览。没有生成模型、会话提交和回退，耗时不能直接与 A、B、C 比。"],
 ["严格判定","实例、资产编号、选择颜色、目标颜色、方向、支撑、范围、版本和回执须一致。预设资产编号不同算失败，同名异款可单独筛选。"],
 ["有效命中","成功走快路且结果正确的条数除以适用语料总数。受理正确率只以进入快路的条数为分母。"],
 ["主表顺序","编辑快路记录 C 的每个编辑。四路对照按 A、B、C、D 分组。机器人配对沿用另一套旧编号，和编辑编号独立。"],
 ["耗时","单位均为毫秒。语义段按墙钟计时，JEV 与 Stanza 并行。场景提交列是临时 Gateway 接收事务的时间。总耗时还含真实服务校验、几何与落盘。"],
 ["性能专项","预热性能的 3 轮均重新请求向量并随机打乱顺序。预检总计包含几何与快照摘要，没有提交或生成模型回退。P95 取升序向上取整的分位。"],
 ["三组现场","历史回放按独立原始现场做离线预检。边界指令跑仿真服务并关注路由和实际变化。布局补测使用 MuJoCo 渲染的静态 OLS 桌面，不评估机械臂可达性。"],
 ["拒绝与回退","明确禁改色时返回不支持并保留场景。歧义与复杂任务应走完整流程。干扰检查中的防误入只核对是否错误走快路或产生未经授权的变化。"],
 ["多轮记忆","按同一会话两轮的最终场景、对象身份、回执和指代计分。另列的诊断复测不覆盖首次结果。状态表用实例编号映射资产编号和覆盖色。"],
 ["视觉与机器人","原机器人模块在同一批真值输入下配对比较，普通移到和挪到按编辑口径单列。机器人预览不作为控制成功。"],
 ["表中缺项","空格表示该路径不适用或没有采集。证据路径相对于交付目录。原归档的基准目录见 report.md。"],
 ["干扰效果","多步任务单列实际完成。按 OLS 应拒绝的任务，要求明确返回不支持且不改变场景。整句提交复测表另外核对没有残留写入。"],
 ["技术重试","连接中断无有效输出时保留原始失败并补跑。收到服务错误的两条容量异常在首测中计失败，重试另外记录。"],
 ["补充验证","扩展资产和短句补测共用场景与期望，比较两份编辑权重。两项仅测预检，均独立于 220 条冻结测试。"],
 ["款式追问","第一轮必须列出备选且保持场景不变。第二轮检查选择是否落在候选中，修改是否符合原位置要求。否定和无效选择检查是否发生意外写入，取消另查确认。"],
 ["会话示例","六组独立交互。场景版本为本次隔离发布序号。已有颜色的杯子继承旧场景，按 OLS 仍禁止改色。选款失败后的有效选择与撤回另外复核。"],
 ["待办对照","抽取双快路首测中因已有待办退出的 15 组。原提示与补充操作类型约束的提示单独运行，不计入 40 组多轮首测。"]
];
table("统计口径","ReadMe46",[["项目",180],["解释",950,"wrap"]],notes,colors.slate);
basics(main);
main.getRange("A1:I34").format.font=fnt(10);
main.getRange("A1:I34").format.rowHeightPx=30;
main.getRange("A1:I34").format.verticalAlignment="center";
widths.forEach((n,i)=>{main.getRange(col(i)+"1:"+col(i)+"34").format.columnWidthPx=i===0?20:n+21;});
main.getRange("A1:I1").format.rowHeightPx=10;
main.getRange("A2:I2").format.rowHeightPx=43;
main.getRange("A4:I4").format.rowHeightPx=9;
set(main,"B2","Brain V4.6    纯仿真双快速路径");
main.getRange("B2:I2").format.font=fnt(14,colors.ink,true);
main.getRange("B2:I2").format.borders={bottom:{style:"thin",color:"#6289AE"}};
set(main,"B3","实验总览");
main.getRange("B3").format.font=fnt(11,colors.muted,true);
set(main,"D3","仿真真值  /  隔离验证     ·     机器人仅预览     ·     批次 "+summary.run);
main.getRange("D3").format.font=fnt(10,colors.muted);
function block(row,values,fill) {
    set(main,"A"+row,"x");
    main.getRange("A"+row).format.font=fnt(8,"#AFBDCE");
    main.getRange("B"+row+":I"+row).values=[values];
    stripe(main,"B"+row+":I"+row,fill);
    main.getRange("B"+row+":I"+row).format.rowHeightPx=35;
}
const reg=(name,c)=>"'"+name+"'!$"+c+"$2:$"+c+"$"+tabSize[name];
const ce=c=>reg("编辑快路",c),co=c=>reg("四路对照",c);
const intCode='#,##0;[Red](#,##0);0',fracCode='0.0%;[Red](0.0%);0.0%',msCode='#,##0.0;[Red](#,##0.0);0.0';
const ratio=(cell,n,d)=>formula(cell,"IF("+d+'=0,"n.a.",'+n+"/"+d+")");
const numFormat=(address,code)=>main.getRange(address).setNumberFormat(code);
block(5,["编辑快路 C","样本","受理","快路正确","受理正确率","有效命中率","含回退正确","最终正确率"],colors.peach);
["新增","删除","改色"].forEach((label,k)=>{
 const i=k+6;set(main,"B"+i,label);
 formula("C"+i,"COUNTIF("+ce("B")+",B"+i+")");
 formula("D"+i,"COUNTIFS("+ce("B")+",B"+i+","+ce("E")+',"受理")');
 formula("E"+i,"SUMIF("+ce("B")+",B"+i+","+ce("G")+")");
 formula("H"+i,"SUMIF("+ce("B")+",B"+i+","+ce("H")+")");
});
set(main,"B9","全部编辑");
for(const c of "CDEH")formula(c+"9","SUM("+c+"6:"+c+"8)");
for(let i=6;i<=9;i++){
  ratio("F"+i,"E"+i,"D"+i);ratio("G"+i,"E"+i,"C"+i);ratio("I"+i,"H"+i,"C"+i);
}
numFormat("C6:E9",intCode);numFormat("F6:G9",fracCode);numFormat("H6:H9",intCode);numFormat("I6:I9",fracCode);
main.getRange("B9:I9").format.fill="#FFF6E8";
main.getRange("B9:I9").format.font=fnt(11,colors.amber,true);
block(11,["四路对照","样本","严格正确","正确率","生成调用","平均调用","平均耗时 (ms)","写入场景次数"],colors.pale);
for(let i=12;i<=15;i++){
   set(main,"B"+i,"ABCD"[i-12]);
   formula("C"+i,"COUNTIF("+co("A")+",B"+i+")");
   for(const [to,from] of [["D","F"],["F","H"],["I","I"]])
     formula(to+i,"SUMIF("+co("A")+",B"+i+","+co(from)+")");
   ratio("E"+i,"D"+i,"C"+i);ratio("G"+i,"F"+i,"C"+i);
   formula("H"+i,"IF(C"+i+'=0,"n.a.",SUMIF('+co("A")+",B"+i+","+co("G")+")/C"+i+")");
}
for(const c of "CDFI")numFormat(c+"12:"+c+"15",intCode);
numFormat("E12:E15",fracCode);numFormat("G12:G15","0.00");numFormat("H12:H15",msCode);
main.getRange("B14:I14").format.fill="#F0F7FF";
main.getRange("B14:I14").format.font=fnt(10,colors.blue,true);
set(main,"B16","A  完整流程");
set(main,"D16","B  直接 U-Edit");
set(main,"F16","C  双快路与回退");
set(main,"H16","D  已知操作，仅预览");
main.getRange("B16:I16").format.font=fnt(10,colors.muted);
block(18,["指标","实测","要求","判定","统计范围","", "", ""],colors.mint);
const metrics=[
 ["受理正确率","F9",0.99,">=",fracCode,"仅统计进入编辑快路的请求。"],
 ["有效命中率","G9",0.90,">=",fracCode,"含所有未受理的新增、删除与改色。"],
 ["语义 P95 (ms)",summary.performance.accepted_stats.semantic_ms.p95,200,"<=",msCode,"三轮独立预热测试。几何校验及提交另计。"],
 ["快路生成调用",'SUMIF('+ce("E")+',"受理",'+ce("I")+')',0,"=",intCode,"只统计 C 的已受理任务。"],
 ["错改场景",'D9-E9',0,"=",intCode,"只统计已受理的单步编辑。"],
 ["干扰误入",'COUNTIF('+reg("干扰检查","D")+',"未通过")',0,"=",intCode,"含否定、查询、歧义和复合任务。"],
 ["改色权限异常",'COUNTIF('+reg("改色权限","E")+',"未通过")',0,"=",intCode,"不可改色的资产保持原状并返回不支持。"]
];
for(const [k,[label,actual,gate,op,fmt,description]] of metrics.entries()) {
    const i=k+19;set(main,"B"+i,label);
    if(typeof actual==="string")formula("C"+i,actual);else set(main,"C"+i,actual);
    set(main,"D"+i,gate);numFormat("C"+i+":D"+i,fmt);
    formula("E"+i,"IF(OR(C"+i+'="",D'+i+'=""),"缺数据",IF(C'+i+op+'D'+i+',"达标","未达标"))');
    set(main,"F"+i," "+description);
}
main.getRange("E19:E25").format.horizontalAlignment="right";
main.getRange("E19:E25").format.font=fnt(10,colors.sea,true);
block(27,["补充检查","通过","样本","占比","说明","","",""],colors.lilac);
const pair=[
 ["多轮记忆 C","多轮记忆","F","通过","同一会话两轮。排除重试与另加的新任务标记。"],
 ["路由边界","边界指令","F","通过","按实际路由记分。无相机时不能验证布局点位。"],
 ["机器人快路","机器人配对","F","通过","与冻结 V4.5 同题同口径。单纯移动另列编辑。"],
 ["历史候选","历史回放","H","与历史一致","统计结构上符合范围的历史编辑，含仅分配编号不同。"],
 ["整句提交","整句提交","D","通过","含复测与权限对照，检查失败不留现场修改。"]
];
for(const [k,[label,name,key,success,msg]] of pair.entries()){
 const i=k+28;set(main,"B"+i,label);set(main,"F"+i," "+msg);
 let ok="COUNTIF("+reg(name,key)+',"'+success+'")', n="COUNTA("+reg(name,"A")+")";
 if(i===28){n="COUNTIF("+reg(name,"A")+',"C")';ok="COUNTIFS("+reg(name,"A")+',"C",'+reg(name,key)+',"通过")';}
 if(i===30)n="COUNTIF("+reg(name,"D")+',"机器人操作")';
 if(i===31){ok+="+COUNTIF("+reg(name,key)+',"仅新 ID 不同")';n="COUNTIF("+reg(name,"F")+',"新增")+COUNTIF('+reg(name,"F")+',"删除")+COUNTIF('+reg(name,"F")+',"改色")';}
 formula("C"+i,ok);formula("D"+i,n);ratio("E"+i,"C"+i,"D"+i);
}
numFormat("C28:D32",intCode);numFormat("E28:E32",fracCode);
for(const i of [5,11,18,27]){
  main.getRange("B"+i+":I"+i).format.horizontalAlignment="center";
  main.getRange("B"+i).format.horizontalAlignment="left";
}
for(const i of [10,17,26,33])main.getRange("A"+i+":I"+i).format.rowHeightPx=13;
set(main,"B34","建议");
formula("C34",'IF(COUNTIF(E19:E25,"达标")<>7,"保留隔离验证，先查未达标项目",IF(OR(C28<D28,C29<D29,C30<D30,C32<D32),"单步编辑可继续试用，完整回退与机器人规划仍需验证","扩展独立场景验证，再决定正式接入"))');
main.getRange("B34:I34").format.font=fnt(11,colors.blue,true);
main.getRange("B34:I34").format.fill="#ECF4FC";
main.getRange("B34:I34").format.rowHeightPx=38;
main.freezePanes.freezeRows(5);
await wb.recalculate();
const inspection=await wb.inspect({kind:"table",range:"实验总览!B5:I15",include:"values,formulas",tableMaxRows:11,tableMaxCols:8});
const problems=await wb.inspect({kind:"match",searchTerm:"#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!",options:{useRegex:true,maxResults:300}});
await fs.writeFile(path.join(review,"inspect.txt"),inspection.ndjson+"\n"+problems.ndjson);
console.log("overview",main.getRange("B9:I9").values,main.getRange("B28:E32").values);
console.log("error scan",problems.ndjson.slice(0,250));
const tasks=[["实验总览","A1:I34"],...preview];
for(const [sheetName,range] of tasks) {
   const png=await wb.render({sheetName,range,scale:1,format:"png"});
   await fs.writeFile(path.join(review,sheetName+".png"),new Uint8Array(await png.arrayBuffer()));
}
const file=path.join(out,"results.xlsx");
const staged=path.join(out,".validated-"+process.pid+".xlsx");
const xlsx=await SpreadsheetFile.exportXlsx(wb);
await xlsx.save(staged);
const reopened=await SpreadsheetFile.importXlsx(await FileBlob.load(staged));
const rm=reopened.worksheets.getItem("实验总览");
const snapshot=()=>rm.getRange("B5:I34").values;
const snap=snapshot();
await fs.writeFile(path.join(review,"checked.json"),JSON.stringify({overview:snap,rows:tabSize},null,2));
for (const [key,expected] of Object.entries({
    C9:cRows.length,D9:summary.edits.C.accepted,E9:summary.edits.C.accepted_correct,H9:summary.edits.C.correct,
    C14:cRows.length,D14:summary.edits.C.correct,C28:summary.memory.C.correct,C29:summary.boundaries.routed,
    D30:summary.robot.adjusted.v46.total,C30:summary.robot.adjusted.v46.correct,D31:summary.history.candidates.total,
    C31:summary.history.candidates.hits,C32:tx.filter(x=>x.passed).length
})){
   const actual=rm.getRange(key).values[0][0];assert.equal(actual,expected,key+" cache: "+actual+" != "+expected);
}
const J=rm.getRange("D21");
const original=J.values[0][0];
for(const [input,expected] of [[1,"未达标"],[rm.getRange("C21").values[0][0],"达标"],[null,"缺数据"],[original,"达标"]]){
    J.values=[[input]];await reopened.recalculate();
    const flag=rm.getRange("E21").values[0][0];
    assert.equal(flag,expected,"gate test "+String(input)+" got "+flag);
}
assert.equal(rm.getRange("D21").values[0][0],original);
assert.deepEqual(rm.getRange("B9:I9").values,main.getRange("B9:I9").values);
await fs.rename(staged,file);
console.log("exported",file);
if(!partial){
    const target=path.join(F,"results.xlsx");
    const temp=path.join(F,".results-v46-"+process.pid+".xlsx");
    await fs.link(file,temp);await fs.rename(temp,target);
}
console.log("reimport and dependency checks passed");

