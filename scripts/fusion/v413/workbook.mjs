/** Build the human-audited V4.13 scorecard with formula-backed denominators. */
import {Workbook, SpreadsheetFile} from '@oai/artifact-tool';
import fs from 'node:fs/promises';
import path from 'node:path';
import assert from 'node:assert/strict';
const out=path.resolve(process.argv[2]), qa=path.join(out,'regression/workbook');
const read=async name=>JSON.parse(await fs.readFile(path.join(out,name+'.json'),'utf8'));
const report=await read('report'), rows=await read('comparisons/anchors'), tests=await read('probes/results');
const stats=report.audit, versions=[...'ABCDEF'];
const book=Workbook.create({defaultFont:'Noto Sans CJK SC'});
const letters='ABCDEFGHIJKLMNOPQRSTUVWXYZ';
let offset=0;
function tab(title,label,notes,widths,headers,records=[],height=38) {
  const sheet=book.worksheets.add(title), last=letters[headers.length-1];
  const banner=(r,t,c,b,h,s)=>{
    let a=sheet.getRange('A'+r+':'+last+r);a.merge();a.values=[[t]];
    a.format={fill:b,font:{color:c,bold:r===1,size:s},verticalAlignment:'center',rowHeightPx:h};
  };
  banner(1,'   '+label,'#FFFFFF','#12334D',44,16);
  banner(2,'   '+notes,'#224964','#E9F3F9',33,10);
  widths.forEach((w,i)=>sheet.getRangeByIndexes(0,i,1,1).format.columnWidthPx=w);
  sheet.getRange('A3').format.rowHeightPx=9;
  const head=sheet.getRange('A4:'+last+'4');head.values=[headers];
  head.format={fill:'#106F70',font:{color:'#FFFFFF',size:10,bold:true},rowHeightPx:32,verticalAlignment:'center'};
  sheet.freezePanes.freezeRows(4);
  if(records.length){
    records.forEach(r=>assert.equal(r.length,widths.length));
    const rg=sheet.getRange('A5:'+last+(records.length+4));rg.values=records;
    rg.format={font:{color:'#15394E',size:10},wrapText:true,verticalAlignment:'center',rowHeightPx:height};
    let table=sheet.tables.add('A4:'+last+(records.length+4),true,'Evidence'+(++offset));
    table.showFilterButton=true;table.style='TableStyleMedium2';table.showBandedRows=true;
  }
  return {sheet,banner};
}
const {sheet:home,banner}=tab('总览','Brain V4.13   /   共享物体状态图','每组按各自口径计数。回放一致、快路严格命中和物理状态保护分别判定。',[195,89,82,100,528],['专项','分母','符合','比例','验证口径']);
const probeNames={feedback:'放置回执',drift:'类别光照',peers:'同类竞争'};
const suites={visual_memory:'连续场景',dialogue:'多轮回放',absence:'缺失目标',single_sim_truth:'纯仿真单任务',single_sim_vision:'仿真真实单任务',single_real:'真机照片单任务',unknown:'候选选择',holding:'持物修订',restore:'原处恢复',world_writes:'并发回写'};
const summaries=[
 ['原动态目标','身份明细','A','J','保持','按主体核对，含检测不全。对应 F 方案。'],
 ['新增照片目标','身份明细','A','J','保持','40 组实拍序列。含技术补测，首测数据单列。'],
 ...Object.values(probeNames).map((s,i)=>[s,'模拟事件','A','I','符合',['回执后物理位置、原位置和视觉映射均正确。','包括正确保留待核验的情形。','同类竞争、顺序打乱和冲突。'][i]]),
 ...Object.values(suites).map((s,i)=>[s,'回归清单','A','D','符合',['每组四帧，另统计主体身份。','场景和回执与原记录一致，含预期的失败和澄清。','与 52 条历史缺目标交接契约一致。','真实分类与解析，快路严格通过。','冻结视觉表，语义待定位未计入严格命中。','冻结视觉表，语义待定位未计入严格命中。','结构化提案，未知及多候选。','结构化提案，持物与修订。','结构化提案，原位置恢复。','并发写、版本冲突、幂等和恢复。'][i]])
];
const mapstatus=r=>r.status;
const cols=['样本集','组号','核验主体','原稳定 ID',...versions,'初帧局部','后帧局部','首帧类别','后帧类别','F 绑定 ID','F 关联依据','前后帧状态','补测','照片','证据文件'];
tab('身份明细','主体身份   /   六种方案逐条核验','两帧缺任一可靠主体框均列为缺框。E 与 F 在同样的无控制回执条件下对照。空 ID 表示未绑定。',[126,92,210,106,...versions.map(()=>104),91,91,150,150,96,225,120,80,300,318],cols,rows.map((r,i)=>[
 r.scene.startsWith('old')?'原动态目标':'新增照片目标',r.scene,r.label,r.first_id,...versions.map(v=>mapstatus(r.results[v])),r.first_local,r.second_local,r.before,r.after,r.results.F.id,r.reason,r.moved==null?'历史组合':r.moved?'主体移动':'主体未移动',r.retry?'是':'否','comparisons/photos/'+String(i+1).padStart(2,'0')+'-'+r.scene+'.jpg',r.trace]),50);
const systems=['V4.12 原流程','去除颜色和 RGB','类别标准化','全帧双向关联','回执优先','按需局部复核'];
tab('方案对照','A–F   /   关联与回执对照','模块耗时为同一帧对三次本地关联的中位数，再跨帧取中位数。真实模型调用单列。',[74,194,100,111,105,116,100,108,122,123,139],['版本','方案','旧口径保持','原主体保持','新主体保持','原主体误绑','新增误绑','回执综合','光照与类别','同类竞争','关联中位 ms'],versions.map((v,i)=>[v,systems[i],stats.legacy[v],stats.old[v]['保持'],stats.new[v]['保持'],stats.old[v]['误关联'],stats.new[v]['误关联'],...Object.keys(probeNames).map(k=>stats.simulation[k][v].passed),stats.cost[v].median]));
tab('模拟事件','控制回执与身份冲突   /   结构化模拟','回执综合判定包括视觉编号映射。物理位置独立核对。误写次数与接口拒绝分开记录。',[125,91,305,...versions.map(()=>90),142,175,186],['类型','编号','条件',...versions,'F 物理位置','F 映射','事件文件'],tests.map(t=>[probeNames[t.family],t.id,t.description,...versions.map(v=>t.results[v].passed?'符合':t.results[v].error?'拒绝':'不符'),t.family==='feedback'?(t.results.F.location_ok?'保留':'异常'):'—',JSON.stringify(t.results.F.bindings),'probes/'+t.id+'.json']),48);
let rr=[];
for (let [prefix,file] of [['regression/replay/','regression/replay'],['','visual_memory'],['','state_history/roles'],['','state_history/writes']]){
 for (let v of await read(file+'/cases')) {
  let evidence=v.source;
  if(v.suite==='world_writes')evidence='state_history/writes/'+v.id+'.json';
  if(v.suite==='visual_memory')evidence='visual_memory/cases.json';
  rr.push([suites[v.suite],v.id,v.input,v.passed?'符合':'未符合',v.detail,v.ms,prefix+evidence]);
 }
}
assert.equal(rr.length,892);
tab('回归清单','历史回归   /   逐条判定','模型输出采用历史档案，耗时仅包含本轮回放。每行按该专项的判定标准记录，未执行机械动作。',[153,147,373,95,312,108,351],['专项','编号','用户输入或条件','判定','结果与退出原因','回放 ms','证据路径'],rr,58);
tab('局部复核','局部图批量复核   /   真实 Qwen','每行是一项独立任务。返回值以局部编号为键，稳定编号为值，null 表示待核验。',[102,285,111,265,265,231,113,315],['组号','触发指令','耗时 ms','模型建议','最终对应关系','拦截依据','协议结果','原始证据'],stats.reviews.map(r=>[r.scene,r.goal,r.ms,JSON.stringify(r.proposed),JSON.stringify(r.review),Object.keys(r.veto).length?JSON.stringify(r.veto):'—',r.failure?'不确定含 ID':'通过',r.trace.replace('trace.json','vision_identity-0.json')]),64);
tab('回写实拍','实拍观测   /   三种控制回写粒度','模拟放置后，先检查物理状态，再检查当前照片是否绑定。空像素映射表示待核验。',[182,211,126,133,128,160,322],['用例','回写范围','原实体','目标支撑','当前框映射','物理状态','证据路径'],(await read('control_examples/results')).map(r=>[r.case,({none:'仅确认放置',support:'另确认支撑物',both:'确认支撑物和被放置物'})[r.case.split('-')[1]],r.expected,r.target,r.binding,r.physical_preserved?'保留':'异常','control_examples/'+r.case+'.json']));
if(report.refresh?.samples?.length)tab('同图重识别','同图重新盘点   /   识别质量','每个对象逐帧核对，使用原图上原先确定的主体。此表不参与冻结输出的 A–F 评分。',[95,213,107,107,157,157,106,106,99,99],['组号','核验主体','前帧局部','后帧局部','前帧类别','后帧类别','双帧覆盖','类别一致','A 保持','E 保持'],report.refresh.samples.map(r=>[r.scene,r.label,r.l,r.r,r.k1,r.k2,r.both?'是':'否',r.both?(r.same?'是':'否'):'—',r.A?'是':'否',r.E?'是':'否']),46);
summaries.forEach(([label,sheet,col,what,target,desc],i)=>{
 const n=5+i, end=4+({'回归清单':rr.length,'身份明细':rows.length,'模拟事件':tests.length})[sheet];
 const ref=c=>"'"+sheet+"'!$"+c+"$5:$"+c+"$"+end;
 const band=home.getRange('A'+n+':E'+n);
 band.values=[[label,null,null,null,desc]];
 band.format={fill:i%2?'#F0F6FA':'#FFFFFF',font:{color:'#183E53',size:10},rowHeightPx:34,verticalAlignment:'center'};
 home.getRange('B'+n+':D'+n).formulas=[['=COUNTIF('+ref(col)+',A'+n+')','=COUNTIFS('+ref(col)+',A'+n+','+ref(what)+',"'+target+'")','=C'+n+'/B'+n]];
});
home.getRange('D5:D19').setNumberFormat('0.0%');
home.getRange('D5:D19').format.font={color:'#117568',size:10,bold:true};
banner(21,'   物理 ID 与像素定位单列。所有控制回执均为模拟，未下发运动。',' #124A48'.trim(),'#DDF2EA',36,10);
book.recalculate();
const check=await book.inspect({kind:'table',range:'总览!A4:E19',include:'values,formulas',tableMaxRows:16,tableMaxCols:5});
await fs.writeFile(path.join(qa,'overview.ndjson'),check.ndjson);
const errors=await book.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!',options:{useRegex:true,maxResults:50},summary:'公式核查'});
console.log(errors.ndjson);
for(const [sheetName,range,file] of [['总览','A1:E21','home'],['身份明细','A1:P9','detail']]){
 const blob=await book.render({sheetName,range,format:'png',scale:1});
 await fs.writeFile(path.join(qa,file+'.png'),new Uint8Array(await blob.arrayBuffer()));
}
await (await SpreadsheetFile.exportXlsx(book)).save(path.join(out,'results.xlsx'));
