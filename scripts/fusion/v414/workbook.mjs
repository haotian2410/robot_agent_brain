import {Workbook, SpreadsheetFile} from '@oai/artifact-tool';
import fs from 'node:fs/promises';
import path from 'node:path';
import assert from 'node:assert/strict';
const out=path.resolve(process.argv[2]), qa=path.join(out,'regression/workbook');
const read=async name=>JSON.parse(await fs.readFile(path.join(out,name+'.json'),'utf8'));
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
const report=await read('report');
const yn=b=>b?'是':'否';
const {sheet:home}=tab("总览","Brain V4.14   /   共享图优先","分项判定，样本可能重叠。身份统计是原 ID 保持数。真实 Qwen 仅见实拍工作表。",[180,85,85,90,540],["项目","样本","符合","比例","口径"],report.checks.map(([name,n,k,msg])=>[name,n,k,null,msg]),43);
for(let i=5;i<5+report.checks.length;i++){const cell=home.getRange('D'+i);cell.formulas=[['=C'+i+'/B'+i]];cell.format.numberFormat='0.0%';}
tab("实拍","真实 Qwen 27B   /   任务规划","同一场景。legacy 是原版，graph 是共享图优先。review_required 需要控制端核验。",[215,95,90,155,245,440,170],["用户原句","版本","秒","状态","调用顺序","任务技能","证据"],report.live,105);
const rows=await read('regression/paired');
tab('任务回放','502 条配对结果   /   严格参数匹配','绑定计时不含视觉模型。取图列仅标记结果中明确记录的请求。空白表示未记录。',[165,160,330,90,90,90,170,90,95,80,335,300],['编号','类别','输入','原版通过','当前通过','受理','匹配说明','原版 ms','当前 ms','取图','实际参数','记录文件'],rows.map(r=>[r.id,r.suite,r.input,yn(r.before),yn(r.passed),yn(r.accepted),r.detail,r.before_ms,r.ms,r.view?'是':'',JSON.stringify(r.values??{}),r.source]),51);
for(const [key,title] of [['regression/dialogue/results','多轮回放'],['state_history/writes/cases','状态写入']]){
 const records=await read(key);
 tab(title,title+'   /   隔离回归',key.startsWith('regression')?'使用归档 Qwen 响应，实际运行本地语义模块和会话服务。':'控制动作均为模拟输入。',[105,440,80,380,100],['编号','任务','通过','判定','毫秒'],records.map(r=>[r.id,r.input,yn(r.passed),r.detail,r.ms]),48);
}
tab('连续任务','控制端维护状态   /   每组五轮','使用固定技能输入与模拟控制回执。原目标应为 2，手持续接应编译为 PlaceOn。',[140,140,120,110,120,120,100,320],['场景','模式','跨区导航','用户轮次','原位置 ID','原关系','通过','事件记录'],(await read('boundary/run')).map(r=>[r.id,r.mode,yn(r.navigation),r.turns,r.target,r.relation,yn(r.passed),'boundary/'+r.id+'/events.json']));
tab('视觉放置','当前视野   /   单物体与整组选点','合成画面与模拟选点。只测是否附点和保留语义。',[120,120,120,160,90,80,380],['场景','模式','整组','画面','附点数','通过','交接包'],(await read('boundary/photo')).map(r=>[r.id,r.mode,yn(r.group),r.view,r.points,yn(r.passed),'boundary/'+r.id+'/point/task.handoff.json']));
tab('身份明细','冻结视觉输出   /   身份关联','单独统计原有关联算法，不代表执行期间主动识别。',[115,150,285,120,165,165,110,135],['场景','目标','指令','初始 ID','原类别','后类别','关联 ID','判定'],(await read('identity/comparisons/anchors')).map(r=>[r.scene,r.label,r.goal,r.first_id,r.before,r.after,r.results.F.id,r.results.F.status]));
const check=await book.inspect({kind:'table',range:'总览!A4:E19',include:'values,formulas',tableMaxRows:16,tableMaxCols:5});
await fs.writeFile(path.join(qa,'overview.ndjson'),check.ndjson);
const errors=await book.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!',options:{useRegex:true,maxResults:50},summary:'公式核查'});
console.log(errors.ndjson);
for(const [sheetName,range,file] of [['总览','A1:E17','home'],['身份明细','A1:H9','detail']]){
 const blob=await book.render({sheetName,range,format:'png',scale:1});
 await fs.writeFile(path.join(qa,file+'.png'),new Uint8Array(await blob.arrayBuffer()));
}
await (await SpreadsheetFile.exportXlsx(book)).save(path.join(out,'results.xlsx'));
