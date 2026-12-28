/** Render the frozen V4.12 trial ledger with the managed artifact runtime. */
import {Workbook, SpreadsheetFile} from "@oai/artifact-tool";
import fs from "node:fs/promises";
import path from "node:path";
import assert from "node:assert/strict";
const root=path.resolve(process.argv[2]);
const qa=path.resolve(root,'regression/workbook');
await fs.mkdir(qa,{recursive:true});
const read=async name=>JSON.parse(await fs.readFile(path.join(root,name+'.json'),'utf8'));
const labels={
  navigation:['跨区域规划','实测 27B，模拟图和反馈，核对角色、技能、状态'],
  visual_memory:['视觉连续帧','真实照片回放，每组四轮，动态身份另评'],
  unknown:['未知与多候选','结构化提案，验证澄清及待定位'],
  holding:['持物与修订','结构化提案，验证手臂状态'],
  restore:['位置恢复','结构化提案，验证前一位置'],
  world_writes:['并发与回写','独立 SQLite，真实并发及模拟事件'],
  absence:['历史缺目标','与历史待定位角色和编号严格一致'],
  single_sim_truth:['纯仿真快路','真实 JEV 和 Stanza，原 Scene'],
  single_sim_vision:['仿真真实快路','冻结观测，另有 30 条仅语义待定位'],
  single_real:['真机照片快路','冻结观测，另有 26 条仅语义、6 条框未核验'],
  dialogue:['多轮回放','HTTP 复跑，复用历史模型响应，逐组核对场景和回执']
};
const keys=Object.keys(labels);
const data=[];
for (const dir of ['navigation_cases','visual_memory','state_history/roles','state_history/writes','regression/replay']) {
 for(const x of await read(dir+'/cases')){
    const [label]=labels[x.suite];
    let detail=x.detail, proof=x.source;
    if(dir==='navigation_cases'){
      proof=dir+'/'+x.id+'/request/manifest.json';
      if(typeof detail==='object'){
        const a=detail.actual;
        detail=[a.skill,a.source+' → '+a.destination,a.relation,detail.reason].filter(Boolean).join('  ');
      }
    }else if(dir==='state_history/writes')proof=dir+'/'+x.id+'.json';
    else if(dir==='visual_memory'){
       const sub=(await fs.readdir(path.join(root,dir,'replays'))).find(n=>n.startsWith(x.id.slice(-2)+'-'));
       proof=dir+'/replays/'+sub+'/result.json';
    }else if(dir==='regression/replay')proof=dir+'/'+x.source;
    await fs.access(path.join(root,proof));
    const flag=x.passed?'符合':x.accepted===false?'退出快路':x.pending_roles?.length?'待核对':'未符合';
    data.push([label,x.id,x.input,flag,detail,x.ms,proof]);
 }
}
assert.equal(data.length,922);
const book=Workbook.create({defaultFont:'Noto Sans CJK SC'});
const home=book.worksheets.add('总览'), tab=book.worksheets.add('逐条结果');
const setTitle=(s,end,txt,note,widths)=>{
  s.showGridLines=false;
  const a=s.getRange('A1:'+end+'1'),b=s.getRange('A2:'+end+'2');
  a.merge();b.merge();
  a.values=[[txt]];b.values=[[note]];
  a.format={fill:'#103854',font:{bold:true,color:'#FFFFFF',size:16},rowHeightPx:44,verticalAlignment:'center'};
  b.format={fill:'#E7F3F7',font:{color:'#21485C',size:10},rowHeightPx:34,verticalAlignment:'center'};
  widths.forEach((w,i)=>s.getRangeByIndexes(0,i,1,1).format.columnWidthPx=w);
  s.getRange('A3').format.rowHeightPx=9;
  s.freezePanes.freezeRows(4);
};
setTitle(home,'E','   Brain V4.12    /    联调与回归','   各行按不同标准独立判定。严格命中、状态核验和历史一致性分开读，未计算综合成功率。',[177,89,86,91,465]);
setTitle(tab,'G','   逐条结果    /    922 组记录','   耗时单位为毫秒。仅跨区域规划包含实时 27B 等待，其他行记录各自的回放或校验耗时。证据路径相对交付目录。',[150,151,344,106,322,101,360]);
const head=(s,last,cols)=>{
 const a=s.getRange('A4:'+last+'4');a.values=[cols];a.format={fill:'#166E70',font:{color:'#FFFFFF',bold:true,size:10},verticalAlignment:'center',rowHeightPx:31};
};
head(home,'E',['专项','组数','符合','符合率','判定口径']);
head(tab,'G',['专项','样本编号','指令或场景条件','判定','实际结果或退出原因','耗时 (ms)','证据路径']);
const end=data.length+4;
const fields=tab.getRange('A5:G'+end);
fields.values=data;
fields.format={wrapText:true,verticalAlignment:'center',rowHeightPx:59,font:{size:10,color:'#19374A'}};
const table=tab.tables.add('A4:G'+end,true,'WorldEvidence');
table.style='TableStyleMedium2';table.showFilterButton=true;table.showBandedRows=true;
tab.getRange('F5:F'+end).setNumberFormat('#,##0.00');
tab.getRange('G5:G'+end).format.font={size:9,color:'#3A5772'};
for(let i=0;i<keys.length;i++){
 const [label,desc]=labels[keys[i]],r=5+i;
 const band=home.getRange('A'+r+':E'+r);
 band.values=[[label,null,null,null,desc]];
 band.format={fill:i%2?'#EEF4F8':'#FFFFFF',font:{size:10,color:'#143B51'},rowHeightPx:34,verticalAlignment:'center'};
 home.getRange('B'+r+':D'+r).formulas=[["=COUNTIF('逐条结果'!$A$5:$A$"+end+",A"+r+")","=COUNTIFS('逐条结果'!$A$5:$A$"+end+",A"+r+",'逐条结果'!$D$5:$D$"+end+',\"符合\")','=C'+r+'/B'+r]];
}
home.getRange('D5:D15').setNumberFormat('0.0%');
home.getRange('D5:D15').format.font={bold:true,size:10,color:'#08786F'};
home.getRange('A16').format.rowHeightPx=10;
for(const [n,txt] of [[17,'   实拍联调    /    4 号易拉罐从 5 号桌面转移至 1 号货架，返还任务仍指向 5 号。控制动作均为模拟。'],[18,'   身份连续性    /    静止帧 78 次保持编号。动态标注 28 个，6 个保留编号，6 个新编号，11 个待核验，5 个证据不足。']]){
 const a=home.getRange('A'+n+':E'+n);a.merge();a.values=[[txt]];a.format={fill:'#E3F3EE',font:{color:'#14594D',size:10},rowHeightPx:33,verticalAlignment:'center'};
}
book.recalculate();
const check=await book.inspect({kind:'table',range:'总览!A4:E15',include:'values,formulas',tableMaxRows:12,tableMaxCols:5});
await fs.writeFile(path.join(qa,'overview.ndjson'),check.ndjson);
const errors=await book.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!',options:{useRegex:true,maxResults:100},summary:'检查公式'});
console.log(errors.ndjson);
for(const [sheetName,range,file] of [['总览','A1:E18','home'],['逐条结果','A1:G10','detail']]){
 const blob=await book.render({sheetName,range,format:'png',scale:1});
 await fs.writeFile(path.join(qa,file+'.png'),new Uint8Array(await blob.arrayBuffer()));
}
await (await SpreadsheetFile.exportXlsx(book)).save(path.join(root,'results.xlsx'));
