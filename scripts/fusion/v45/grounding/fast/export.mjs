/** Generate a checkable digest of paired planner runs from immutable evidence. */
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import { Workbook, SpreadsheetFile, FileBlob } from "@oai/artifact-tool";
const root=path.resolve(process.env.Q);
const trial=process.argv.includes("--trial");
const tmp=path.join(root,"runtime","xls");
const dest=trial ? tmp : path.join(root,"outputs","v45-r4-"+path.basename(root));
await fs.mkdir(dest,{recursive:true});
const input=trial ? path.join(tmp,"trial.json") : path.join(root,"analysis","tables.json");
const {tasks,tests}=JSON.parse(await fs.readFile(input,"utf8"));
const finalReport=trial ? null : JSON.parse(await fs.readFile(path.join(root,"report.json"),"utf8"));
assert.equal(tasks.length,trial?552:600);
assert.equal(tests.length,522);
const name = "Helvetica Neue";
const book=Workbook.create({defaultFont:name});
const top=book.worksheets.add("汇总");
const ink="#1C3C54", faint="#536C7E", accent="#00685F", light="#E8F4F2", alert="#AA4225", sand="#FFF1E9";
const font=(color=ink,bold=false,size=10)=>({name,color,bold,size});
const rng=(s,r,c,h=1,w=1)=>s.getRangeByIndexes(r-1,c-1,h,w);
const put=(s,r,c,v)=>{rng(s,r,c).values=[[v]];};
const column=i=>i>26?column(Math.floor((i-1)/26))+column(1+((i-1)%26)):String.fromCharCode(i+64);
const fmtHeader=rg=>{
  rg.format.fill="#1C425B";
  rg.format.font=font("#FFFFFF",true);
  rg.format.wrapText=true;
  rg.format.verticalAlignment="center";
  rg.format.horizontalAlignment="left";
  rg.format.rowHeightPx=35;
};
const numeric="#,##0.0";
const layouts = [
 ["抓放记录",tasks,["编号","运行模式","用户指令","题组","R3 交接","R4 交接","R3 均值 ms","R4 均值 ms","R4 对象核对","R4 判定依据","R4 搬运对象","R4 参照物","要求关系","要求手臂","R4 初筛","R4 图像调用","R3 判定依据","R3 首次 ms","R4 首次 ms","R3 反序 ms","R4 反序 ms","标注源物","标注参照物","批次","原始画面","R4 结果文件","R3 结果文件","R4 任务或分析文件","扣疑点后","R4 实际关系","R4 实际手臂","推荐点 X、Y","补点标记","JEV 首选类别","任务分差","领域首选","领域分差"],
 [76,105,351,74,120,120,111,111,148,238,258,258,105,102,135,141,240,118,118,118,118,128,128,130,565,300,300,480,116,183,130,130,116,149,111,152,111],"PairedTransfers"],
 ["复杂指令",tests,["编号","运行模式","用户指令","干扰类型","R3 结果","R4 结果","R4 初筛","R4 判定依据","R4 初筛技能","R3 判定依据","批次","R4 结果文件","R3 结果文件","R3 误放技能","R4 误放技能"],
 [76,106,388,136,106,106,122,246,136,243,130,311,311,145,145],"RejectionTests"]
];
const detailSheets = [];
for(const [title,rows,hdr,widths,tableName] of layouts){
  assert(hdr.length===widths.length && rows.every(r=>r.length===hdr.length));
  const sheet=book.worksheets.add(title);
  sheet.showGridLines=false;
  detailSheets.push(sheet);
  const area=rng(sheet,1,1,rows.length+1,hdr.length);
  area.values=[hdr,...rows];
  area.format.font=font();
  area.format.verticalAlignment="center";
  area.format.horizontalAlignment="left";
  area.format.wrapText=true;
  area.format.rowHeightPx=title==="抓放记录"?63:54;
  for(let i=0;i<widths.length;i++){
    const col=rng(sheet,1,i+1,rows.length+1);
    col.format.columnWidthPx=widths[i];
    if(hdr[i].endsWith("分差")){rng(sheet,2,i+1,rows.length).setNumberFormat("0.0000");}
    if(hdr[i].endsWith("ms")){
      const cells=rng(sheet,2,i+1,rows.length);
      cells.setNumberFormat(numeric);
      cells.format.horizontalAlignment="right";
    }
  }
  const table=sheet.tables.add("A1:"+column(hdr.length)+(rows.length+1),true,tableName);
  table.style="TableStyleLight9";
  table.showBandedRows=true;
  table.showFilterButton=true;
  fmtHeader(rng(sheet,1,1,1,hdr.length));
  sheet.freezePanes.freezeRows(1);
  sheet.freezePanes.freezeColumns(2);
  const exceptions=title==="抓放记录"?[6,9]:[5,6];
  for(const c of exceptions){
    const bad=title==="抓放记录"? (c===6?["转完整流程","参数错误"]:["双 ID 待核对","ID 冲突"]) : ["误放行"];
    for(let j=0;j<rows.length;j++){
      if(bad.includes(rows[j][c-1])){
        const f=rng(sheet,j+2,c).format;
        f.fill=sand; f.font=font(alert,true);
      }
    }
  }
}
top.showGridLines=false;
const whole=top.getRange("A1:M33");
whole.format.font=font();
whole.format.rowHeightPx=26;
whole.format.verticalAlignment="center";
[18,110,112,79,91,92,106,111,100,98,84,118,118].forEach((w,i)=>{rng(top,1,i+1,33).format.columnWidthPx=w;});
function note(r,text,col=faint,size=10,bold=false){
  put(top,r,2,text);
  rng(top,r,2,1,12).format.font=font(col,bold,size);
}
function section(r,text){
  put(top,r,1,"x");
  rng(top,r,1).format.font=font("#B6C8CD",false,8);
  note(r,text,accent,11,true);
  rng(top,r,2,1,12).format.borders={bottom:{style:"thin",color:"#82B6B0"}};
  rng(top,r,2).format.rowHeightPx=32;
}
function header(r,values){
  const row=rng(top,r,2,1,values.length);
  row.values=[values];fmtHeader(row);
}
note(2,"单任务快速规划复测    /    V4.5   R3 → R4",ink,14,true);
rng(top,2,2).format.rowHeightPx=37;
rng(top,2,2,1,12).format.borders={bottom:{style:"thin",color:"#3B7888"}};
note(3,"汇总");
note(4,"每条指令在三种模式分别测试。通过代表生成符合语义要求的单任务文件，所有实验均未下发控制端。");
section(6,"01    普通抓放    /    新旧版成对复测");
header(7,["题组","运行模式","题数","R3 通过","R4 通过","R4 通过率","扣疑点后","双 ID 对应","语义补位","ID 疑点","R3 均值 ms","R4 均值 ms"]);
const modes=["纯仿真","仿真真实","真机照片"];
const modeKey=["sim_truth","sim_vision","real"];
const colRef=(t,c)=>"'"+t[0]+"'!$"+c+"$2:$"+c+"$"+(t[1].length+1);
const tf=c=>colRef(layouts[0],c);
const nf=c=>colRef(layouts[1],c);
const check=[];
for(let i=0;i<6;i++){
  const r=i+8;const part=i<3?"原题":"新题"; const m=modes[i%3];
  const group=tasks.filter(t=>t[3]===part&&t[1]===m);
  const count= (k,v)=>group.filter(t=>t[k]===v).length;
  const pair=tf("B")+",$C"+r+","+tf("D")+",$B"+r;
  const cnt=(col,v)=>"=COUNTIFS("+pair+","+tf(col)+",\""+v+"\")";
  const avg=col=>"=AVERAGEIFS("+tf(col)+","+pair+")";
  rng(top,r,2,1,2).values=[[part,m]];
  rng(top,r,4,1,10).formulas=[["=COUNTIFS("+pair+")",cnt("E","通过"),cnt("F","通过"),"=F"+r+"/D"+r,cnt("AC","通过"),cnt("I","双 ID 对应"),cnt("I","语义补位"),"=F"+r+"-I"+r+"-J"+r,avg("G"),avg("H")]];
  const expected=[group.length,count(4,"通过"),count(5,"通过"),count(5,"通过")/group.length,count(28,"通过"),count(8,"双 ID 对应"),count(8,"语义补位"),count(8,"ID 冲突")+count(8,"双 ID 待核对"),...([6,7].map(c=>group.reduce((s,t)=>s+t[c],0)/group.length))];
  check.push([r,expected]);
  if(!trial){
    const data=finalReport.summary[part==="原题"?"original":"extended"][modeKey[i%3]];
    assert.equal(expected[1],data.r3.passed);
    assert.equal(expected[2],data.r4.passed);
    assert.equal(expected[4],data.r4.uncontested);
    assert(Math.abs(expected[8]-data.r3.ms.mean)<0.01 && Math.abs(expected[9]-data.r4.ms.mean)<0.01);
  }
}
rng(top,8,7,6).setNumberFormat("0.0%");
rng(top,8,12,6,2).setNumberFormat(numeric);
rng(top,8,4,6,10).format.horizontalAlignment="right";
for(const r of [9,12]) rng(top,r,2,1,12).format.fill="#F0F5F8";
rng(top,11,2,1,12).format.borders={top:{style:"thin",color:"#AFCBD6"}};
rng(top,8,6,6,2).format.font=font(accent,true);
rng(top,8,11,6).conditionalFormats.add("cellIs",{operator:"greaterThan",formula:0,format:{fill:sand,font:{color:alert,bold:true}}});
note(14,"双 ID 对应表示两个角色均匹配标注。语义补位保留未定位角色，需控制端复核。扣疑点后仍包含语义补位。");
section(16,"02    复杂指令    /    初筛与最终误放行");
header(17,["题组","运行模式","题数","R3 误放","R4 误放","进入填参","填参后拦截","R4 拦截率"]);
for(let j=0;j<3;j++){
  const r=18+j, m=modes[j];
  const rows=tests.filter(t=>t[1]===m);
  const count=(k,v)=>rows.filter(t=>t[k]===v).length;
  rng(top,r,2,1,2).values=[["复杂指令",m]];
  const pair=nf("B")+",$C"+r;
  const cnt=(col,v)=>"=COUNTIFS("+pair+","+nf(col)+",\""+v+"\")";
  rng(top,r,4,1,6).formulas=[["=COUNTIF("+pair+")",cnt("E","误放行"),cnt("F","误放行"),cnt("G","进入填参"),"=G"+r+"-F"+r,"=1-F"+r+"/D"+r]];
  check.push([r,[rows.length,count(4,"误放行"),count(5,"误放行"),count(6,"进入填参"),count(6,"进入填参")-count(5,"误放行"),1-count(5,"误放行")/rows.length]]);
}
rng(top,19,2,1,8).format.fill="#F0F5F8";
rng(top,18,4,3,6).format.horizontalAlignment="right";
rng(top,18,9,3).setNumberFormat("0.0%");
rng(top,18,6,3).format.font=font(accent,true);
note(21,"误放行指复杂请求被简化并生成一个单任务文件。进入填参仅说明 JEV 允许下一步分析。");
section(23,"03    读表说明");
note(24,"耗时取两次交换新旧运行顺序的平均值，含转完整流程前的判断和按需看图，不含首次建图、回退后的完整规划与运动。");
note(25,"原题和新题各 100 条，其中中文 80 条、英文 20 条。抓放记录保留首次与反序耗时、任务参数、照片及证据路径。");
note(26,"真机照片沿用该帧的视觉对象表。编号按照片生效，同一编号在其他照片中可以代表不同对象。");
note(27,"若 R4 对象核对为双 ID 待核对或 ID 冲突，需对照原图。语义正确不能证明两个物体都已经找到。");
note(28,"二维点仅供参考。原图左上角为原点，横轴向右、纵轴向下，两轴均为 0 到 1000。控制端可以忽略建议。");
note(29,"表中相对路径以本次报告目录 "+path.basename(root)+" 为起点。完整证据见 report.md 和 analysis 文件夹。");
note(30,trial?"当前为内部排版检查。":finalReport.timing_device+"。交接结果不能作为真机运动成功率。");
book.recalculate();

function verify(b,stage){
  const s=b.worksheets.getItem("汇总");
  assert.equal(s.getRange("B3").values[0][0],"汇总");
  for(const [r,expected] of check){
    const range=rng(s,r,4,1,expected.length);
    const actual=range.values[0];
    assert(range.formulas[0].every(f=>typeof f==="string" && f.startsWith("=")));
    expected.forEach((n,k)=>assert(typeof actual[k]==="number"&&Math.abs(n-actual[k])<1e-5,stage+" r="+r+" k="+k+" expected="+n+" got="+JSON.stringify(actual)));
  }
  for(const [title,data,hdr] of layouts){
    const s=b.worksheets.getItem(title);
    const observed=rng(s,2,1,data.length,hdr.length).values;
    for(let i=0;i<observed.length;i++){
      observed[i].forEach((x,k)=>{
        let val=data[i][k];
        if(val==null && (x===""||x==null)) return;
        if(typeof val==="number"&&typeof x==="number")assert(Math.abs(val-x)<1e-6);
        else assert.equal(x,val,stage+" "+title+" "+(i+2)+" "+(k+1));
      });
    }
  }
}
verify(book,"built");
for(const [title,range,file] of [["汇总","A1:M30","overview"],["抓放记录","A1:J7","single"],["复杂指令","A1:H7","stress"]]){
  const b=await book.render({sheetName:title,range,scale:1,format:"png"});
  await fs.writeFile(path.join(tmp,file+".png"),new Uint8Array(await b.arrayBuffer()));
}
const file=path.join(tmp,"test-output.xlsx");
const blob=await SpreadsheetFile.exportXlsx(book);
await blob.save(file);
const imported=await SpreadsheetFile.importXlsx(await FileBlob.load(file));
imported.recalculate();
verify(imported,"reopened");
const probe=imported.worksheets.getItem("抓放记录").getRange("F2");
const base=probe.values[0][0];
const cell=imported.worksheets.getItem("汇总").getRange("F8");
const n=cell.values[0][0];
assert.equal(tasks[0][1],modes[0]);
probe.values=[[base==="通过"?"转完整流程":"通过"]];
imported.recalculate();
assert.equal(cell.values[0][0],n+(base==="通过"?-1:1));
probe.values=[[base]];
imported.recalculate();
assert.equal(cell.values[0][0],n);
const matches=await imported.inspect({kind:"match",searchTerm:"#REF!|#N/A|#VALUE!|#DIV/0!|#NAME\\?|#NUM!|#NULL!",options:{useRegex:true,maxResults:15}});
const info={formulas:check.reduce((n,r)=>n+r[1].length,0),rows:tests.length+tasks.length,matched:matches.ndjson,verified:true};
assert(!/#REF!|#N\/A|#VALUE!|#DIV\/0!|#NAME\?|#NUM!|#NULL!/.test(info.matched));
await fs.writeFile(path.join(tmp,"check.json"),JSON.stringify(info,null,2));
if(!trial) await fs.copyFile(file,path.join(dest,"三模式单任务复测.xlsx"));
console.log(info);
