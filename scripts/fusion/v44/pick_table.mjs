import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import { Workbook, SpreadsheetFile } from '@oai/artifact-tool';
const root=process.env.R;
const src=JSON.parse(fs.readFileSync(path.join(root,'tools/pick_three_columns.json'),'utf8'));
const out=path.join(root,'semantic_slots','Qwen3.5-4B-PickAndPlace');
const headers=['用户指令','小模型输出结果','预期结果'];
const html='<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8"><title>Qwen3.5-4B · PickAndPlace</title><meta name="viewport" content="width=device-width, initial-scale=1"><style>body{margin:0;background:#f3f6fa;color:#14324b;font:15px/1.5 system-ui,sans-serif}main{margin:0 auto;max-width:1490px;padding:20px}h1{font-size:23px;margin:4px 0 12px}input,select{font:inherit;border:1px solid #b4c7d5;border-radius:6px;background:#fff;padding:8px;margin:0 10px 10px 0;color:#173657}table{border-collapse:collapse;table-layout:fixed;width:100%;background:#fff}td,th{padding:15px;text-align:left;white-space:pre-wrap;overflow-wrap:anywhere}th{position:sticky;top:0;background:#163956;color:white}td{border-bottom:1px solid #c2d3de;vertical-align:middle}td:nth-child(2){font-family:ui-monospace,monospace;font-size:14px}td:nth-child(3){background:#effaf7;color:#095749}tr:nth-child(even){background:#f2f7fb}tr:hover td{background:#fff6df}small{color:#526579}p{margin:4px 0 16px}strong{color:#097562}</style><main><h1>Qwen3.5-4B · PickAndPlace</h1><p>中列保留模型原文，右列按冻结标注列出目标和约束。应回退表示该请求应交给完整规划。测速记录含多次重复。</p><select id="set"></select><input id="query" type="search" placeholder="搜索指令、参数或输出"><strong id="count"></strong><table><colgroup><col style="width:23%"><col style="width:47%"><col style="width:30%"></colgroup><thead><tr>'+headers.map(x=>'<th>'+x+'</th>').join('')+'</tr></thead><tbody id="list"></tbody></table></main><script>const data='+JSON.stringify(src).replaceAll('<','\\u003c')+';const s=document.getElementById("set"),q=document.getElementById("query"),b=document.getElementById("list");for(const [key,rows] of Object.entries(data))s.add(new Option(key+"（"+rows.length+"）",key));s.add(new Option("全部记录","*"));function show(){const rows=s.value==="*"?Object.values(data).flat():data[s.value];const filtered=rows.filter(r=>r.join(" ").toLowerCase().includes(q.value.toLowerCase().trim()));document.getElementById("count").textContent=filtered.length+" / "+rows.length+" 条";b.replaceChildren();for(const r of filtered){const tr=b.insertRow();for(const text of r)tr.insertCell().textContent=text;}}s.onchange=show;q.oninput=show;show();</script></html>';
fs.writeFileSync(out+'.html',html);
const book=Workbook.create();
for (const [title,rows] of Object.entries(src)){
 const sheet=book.worksheets.add(title);
 const range=(i,j,h=1,w=1)=>sheet.getRangeByIndexes(i,j,h,w);
 const n=rows.length;
 const block=range(0,0,n+1,3);block.values=[headers,...rows];
 sheet.showGridLines=false;
 block.format.font={name:'Microsoft YaHei',size:10,color:'#183C57'};
 block.format.verticalAlignment='center';block.format.wrapText=true;block.format.horizontalAlignment='left';
 [36,82,50].forEach((width,j)=>{range(0,j,n+1,1).format.columnWidth=width;});
 const raw=range(1,1,n);raw.format.font={name:'Consolas',size:10,color:'#20384E'};
 range(1,2,n).format.font={name:'Microsoft YaHei',size:10,color:'#085D55'};
 const head=range(0,0,1,3);
 head.format.fill='#163956';head.format.font={name:'Microsoft YaHei',size:11,bold:true,color:'#FFFFFF'};
 head.format.rowHeight=31;head.format.horizontalAlignment='center';range(0,2).format.fill='#09655B';
 sheet.freezePanes.freezeRows(1);
 for (let i=0;i<n;i++){
  let [a,b,c]=rows[i];
  const h=(txt,width)=>txt.split('\n').reduce((s,x)=> s+Math.max(1,Math.ceil(x.replace(/[^\x00-\x7F]/g,'aa').length/width)),0);
  const row=range(i+1,0,1,3);
  row.format.rowHeight=Math.min(399,Math.max(44,Math.max(h(a,30),h(b,69),h(c,41))*17+21));
  row.format.fill=i%2?'#EDF4FA':'#FAFCFF';
  range(i+1,2).format.fill=i%2?'#E3F4EE':'#F2FAF6';
 }
}
book.recalculate();
const scan=await book.inspect({kind:'table',range:"'P7 独立抓放'!A1:C2",include:'values',tableMaxRows:2,tableMaxCols:3});
console.log(scan.ndjson.slice(0,200));
const file=await SpreadsheetFile.exportXlsx(book);await file.save(out+'.xlsx');
for(const title of Object.keys(src)){
 const blob=await book.render({sheetName:title,range:'A1:C3',scale:0.8,format:'png'});
 fs.writeFileSync(path.join(root,'tools/qa/grab-'+title+'.png'),new Uint8Array(await blob.arrayBuffer()));
}
