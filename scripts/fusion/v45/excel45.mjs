/** Export a static V4.5 experiment, with live precision and coverage ratios.
 * Invoked by excel45.sh. Input JSON contains sheets with name, title, note,
 * columns, widths (in pixels) and rows of raw scalar values.
 */
import { Workbook, SpreadsheetFile, FileBlob } from "@oai/artifact-tool";
import fs from "node:fs/promises";
import path from "node:path";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";

const root = process.env.R;
const fixture = process.argv[2];
const input = fixture ? path.resolve(fixture) : path.join(root, "workbook.json");
const work = path.join(root, "runtime", "excel45", fixture ? "fixture" : "qa");
if (fixture) assert.ok(input.startsWith(path.join(root, "runtime") + "/"));
await fs.mkdir(work, { recursive: true });
const destination = path.join(fixture ? work : root, "results.xlsx");
const { sheets } = JSON.parse(await fs.readFile(input, "utf8"));
assert.ok(sheets.length > 0);
const fontName = "Helvetica Neue";
const book = Workbook.create({ defaultFont: fontName });
const palette = {
  ink: "#183E58", mild: "#496378", accent: "#176860", dark: "#123D57",
  tint: "#EEF6F8", alert: "#962F23", alarm: "#FCEBE4", white: "#FFFFFF",
};
const font = (color = palette.ink, bold = false, size = 10) => ({name: fontName, color, bold, size});
function letters(col) {
  let s = "";
  while (col) {
    --col; s = String.fromCharCode(65 + col % 26) + s;
    col = Math.floor(col / 26);
  }
  return s;
}
function width(value) {
  // Approximate single-line width at 10 pt, accounting for full-width CJK.
  if (typeof value !== "string") return 0;
  let px = 0;
  for (const ch of value) px += ch.charCodeAt(0) > 255 ? 14 : /[A-Zmw@]/.test(ch) ? 10 : 7.5;
  return px;
}
function literal(x) {
  assert.ok(x == null || ["string", "number", "boolean"].includes(typeof x));
  if (typeof x === "string") {
    assert.ok(x.length <= 32767, "Excel text limit exceeded");
    if (x.startsWith("=")) return "'" + x;
  }
  return x ?? null;
}
const address = (sheet, row, col, height = 1, w = 1) =>
  sheet.getRangeByIndexes(row - 1, col - 1, height, w);
const cell = (sheet, row, col, x) => {address(sheet, row, col).values = [[literal(x)]];};
const header = 6, start = header + 1;
const summaryCols = ["运行模式","分类器","填参器","题数","可评","受理","正确","误收","受理正确率","有效命中率"];
const sameHeader = (fields) => summaryCols.every((k, i) => fields[i] === k);
function populate(meta, idx) {
  const {name, columns, title, note, widths = []} = meta;
  const first = idx === 0, n = meta.rows.length, w = columns.length;
  assert(w >= 1 && new Set(columns).size === w, "Duplicate or missing column in " + name);
  const ratios = first && sameHeader(columns);
  const rows = meta.rows.map((row, i) => {
    if (ratios && row.length === 8 && w === 10) row = [...row, null, null];
    assert.equal(row.length, w, name + " record " + i);
    return row.map(literal);
  });
  const sh = book.worksheets.add(name);
  sh.showGridLines = false;
  sh.tabColor = first ? palette.dark : palette.accent;
  const all = address(sh, 1, 2, header+n, w);
  all.format.font = font();
  all.format.verticalAlignment = "center";
  sh.getRange("A1").format.columnWidth = 2;
  sh.getRange("A1").format.rowHeightPx = 9;
  const workingWidths = columns.map((k,j) => {
    const high = rows.reduce((a,row) => Math.max(a, width(row[j])),0);
    const want = Math.max(width(k) + (first ? 26 : 41), widths[j] || 86, Math.min(230, high + 23), Math.min(520, high * .32));
    return Math.ceil(want);
  });
  const labelWidth = Math.min(1170, Math.max(width(title || name)*1.35, width(note)+36));
  if (workingWidths.reduce((a,b) => a+b, 0) < labelWidth) {
    const gap = Math.ceil((labelWidth - workingWidths.reduce((a,b) => a+b, 0))/w);
    for (let j=0;j<w;j++) workingWidths[j]+=gap;
  }
  const colEnd = letters(w+1), end = n + header;
  workingWidths.forEach((px, j) => {address(sh, 1, j+2).format.columnWidthPx = px;});
  const heading = address(sh, 2, 2, 1, w);
  heading.format.font = font(palette.dark, true, 14);
  heading.format.rowHeightPx = 36;
  heading.format.horizontalAlignment = "left";
  heading.format.borders = {bottom: {style: "thin", color: "#ABC5D0"}};
  cell(sh, 2, 2, title || name);
  cell(sh, 3, 2, name);
  sh.getRange("B3").format.font = font(palette.accent, true);
  sh.getRange("B3").format.rowHeightPx = 24;
  sh.getRange("B4").format.rowHeightPx = 8;
  if (note) cell(sh,5,2,note);
  sh.getRange("B5").format.font = {...font(palette.mild), italic: true};
  sh.getRange("B5").format.rowHeightPx = note ? 26 : 6;
  cell(sh, header, 1, "x");
  sh.getRange("A" + header).format.font = font("#A9BDC8");
  const fields = address(sh, header, 2, 1, w);
  fields.values = [columns];
  for (let r=0;r<n;r+=300) {
    const block = rows.slice(r,r+300);
    address(sh,start+r,2,block.length,w).values = block;
  }
  if (n && !first) {
    const table = sh.tables.add("B" + header + ":" + colEnd + end, true, "Experiment" + (idx+1));
    table.style = "TableStyleMedium2";
    table.showFilterButton = true;
    table.showBandedRows = true;
  }
  if (n) {
    const data = address(sh,start,2,n,w);
    data.format.wrapText = true;
    data.format.rowHeightPx = first ? 29 : 26;
    data.format.horizontalAlignment = "left";
    for (let j=0;j<w;j++) {
      const range = address(sh,start,2+j,n);
      const vals = rows.map(r=>r[j]).filter(v=>typeof v === "number");
      if (!vals.length) continue;
      range.format.horizontalAlignment = "right";
      const pct = /率$|占比$|比例$/.test(columns[j]) && vals.every(v=>v>=0 && v<=1);
      range.setNumberFormat(pct ? "0.0%" : vals.every(Number.isInteger) ? "#,##0" : "#,##0.00");
    }
    if (first) {
      for(let i=0;i<n;i++) {
        const row = address(sh,start+i,2,1,w);
        if (i%2===1) row.format.fill = palette.tint;
        if (i>0 && rows[i][0] !== rows[i-1][0])
          row.format.borders = {top: {style:"thin", color: "#ABC5D0"}};
      }
      address(sh,start,2,n).format.font = font(palette.ink, true);
    }
    // Size repeated multiline rows in blocks, not per-cell style updates.
    const heights = rows.map(row => {
      let lines = 1;
      for (let j=0;j<w;j++) {
        if (typeof row[j] !== "string") continue;
        const usable = .94 * workingWidths[j] - 12;
        const soft = row[j].split("\n").reduce((sum,t)=>sum+Math.max(1,Math.ceil(width(t)/usable)),0);
        lines = Math.max(lines, soft);
      }
      return lines===1 ? 0 : Math.min(525, lines*21+12);
    });
    for(let a=0;a<n;) {
      let b=a+1;
      while (b<n && heights[b]===heights[a]) b++;
      if (heights[a]) address(sh,start+a,2,b-a).format.rowHeightPx = heights[a];
      a=b;
    }
  }
  fields.format.fill = first ? palette.dark : palette.accent;
  fields.format.font = font(palette.white, true);
  fields.format.horizontalAlignment = "center";
  fields.format.verticalAlignment = "center";
  fields.format.wrapText = true;
  fields.format.rowHeightPx = 34;
  fields.format.borders = {insideVertical:{style:"thin",color:palette.white}};
  if (n && ratios) {
    const ratiosRange = address(sh,start,10,n,2);
    ratiosRange.formulas = rows.map((_,i) => ["G","F"].map(d => {
      const r = start+i;
      return '=IF(OR(COUNT(H'+r+','+d+r+')<2,'+d+r+'=0),"n.a.",H'+r+'/'+d+r+')';
    }));
    ratiosRange.format.font = font(palette.accent, true);
    ratiosRange.format.horizontalAlignment = "right";
    ratiosRange.setNumberFormat("0.0%");
    address(sh,start,9,n).conditionalFormats.add("cellIs", {
      operator:"greaterThan", formula:0, format:{fill:palette.alarm, font:{bold:true,color:palette.alert}}
    });
  }
  if (!first || n>20) {
    sh.freezePanes.freezeRows(header);
    sh.freezePanes.freezeColumns(2);
  }
  let previewWidth=0;
  let previewCols=0;
  while (previewCols<w && previewWidth<1300) previewWidth+=workingWidths[previewCols++];
  return {sh, end, w, ratios, previewCols, workingWidths, n};
}
const tabs = sheets.map(populate);
book.recalculate();

const summary = tabs[0];
const table = await book.inspect({
  kind:"table",sheetId:summary.sh.name,range:"B6:"+letters(summary.w+1)+Math.min(summary.end,12),
  include:"values,formulas",maxChars:3000,tableMaxRows:7,tableMaxCols:12
});
await fs.writeFile(path.join(work,"top.ndjson"),table.ndjson);
const errors = await book.inspect({
  kind:"match",searchTerm:"#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!",
  options:{useRegex:true,maxResults:50},summary:"formula errors"
});
await fs.writeFile(path.join(work,"errors.ndjson"),errors.ndjson);
for (const [i,t] of tabs.entries()) {
  const last = Math.min(t.end, i ? 9 : 30);
  const range = "A1:" + letters(t.previewCols+1) + last;
  const preview = await book.render({sheetName:t.sh.name,range,scale:1,format:"png"});
  await fs.writeFile(path.join(work, "sheet-" + (i+1) + ".png"),new Uint8Array(await preview.arrayBuffer()));
}
const staged = path.join(work, "verify.xlsx");
const xlsx = await SpreadsheetFile.exportXlsx(book);
await xlsx.save(staged);
// Inspect the serialized package without editing XML, then verify a new import.
const xml = part => execFileSync("unzip",["-p",staged,part],{maxBuffer:80*1024*1024,encoding:"utf8"});
const saved = await SpreadsheetFile.importXlsx(await FileBlob.load(staged));
const checks=[];
const same = (v,x) => v===x || ((v==null || v==="") && (x==null || x==="")) ||
    (typeof v==="number" && typeof x==="number" && Math.abs(v-x)<1e-10*Math.max(1,Math.abs(x)));
for (const [i,tab] of tabs.entries()) {
  const {name,rows,columns}=sheets[i];
  const sh=saved.worksheets.getItemAt(i);
  assert.equal(sh.name,name);
  assert.deepEqual(address(sh,header,2,1,tab.w).values[0],columns);
  const markup=xml("xl/worksheets/sheet"+(i+1)+".xml");
  assert.ok(!/ t="e"/.test(markup),name+" contains saved errors");
  const positions=["hyperlinks","printOptions","pageMargins","pageSetup","drawing"].map(tag=>{
    const found = [...markup.matchAll(new RegExp("<(?:\\w+:)?"+tag+"\\b","g"))];
    assert.ok(found.length<=1,name+" duplicated "+tag);
    return found[0]?.index ?? -1;
  }).filter(x=>x>=0);
  assert.deepEqual(positions,[...positions].sort((a,b)=>a-b));
  const panes=markup.match(/<(?:\w+:)?pane\b[^>]+>/g) || [];
  assert.ok(panes.length<=1,name+" invalid views");
  const formulas=(markup.match(/<(?:\w+:)?f[ >]/g)||[]).length;
  assert.equal(formulas,tab.ratios?2*tab.n:0,name+" formula count");
  for (let base=0;base<rows.length;base+=300) {
    const count=Math.min(300,rows.length-base);
    const actual=address(sh,start+base,2,count,tab.w).values;
    for(let j=0;j<count;j++) {
      const src=rows[base+j];
      for(let k=0;k<tab.w;k++) {
        const x=actual[j][k];
        let ref=src[k];
        if(tab.ratios && (k===8 || k===9)) {
          const d = src[k===8 ? 5:4];
          ref = d && typeof src[6]==="number" ? src[6]/d : "n.a.";
        }
        if (typeof ref==="string" && ref.startsWith("=") && x==="'"+ref) continue;
        assert(same(x,ref),name+" "+letters(k+2)+(base+j+start)+": "+JSON.stringify([x,ref]).slice(0,180));
      }
    }
  }
  checks.push({name,observations:tab.n,fields:tab.w,formulas,panes,filtered:sh.tables.items.length});
}
if (summary.ratios && summary.n) {
  const sh=saved.worksheets.getItemAt(0);
  const local=sh.getRange("F7:H7");
  const original=local.values;
  for (const [den,a,n,precision,coverage] of [[2,1,1,1,.5],[1,0,0,"n.a.",0],[1,1,null,"n.a.","n.a."]]) {
    local.values=[[den,a,n]];
    saved.recalculate();
    const test=sh.getRange("J7:K7").values[0];
    assert(same(test[0],precision) && same(test[1],coverage),"Formula failed boundary test: "+test.join(","));
  }
  local.values=original;
  saved.recalculate();
}
await fs.writeFile(path.join(work,"audit.json"),JSON.stringify(checks,null,2));
await fs.rename(staged,destination);
console.log("Verified",destination,checks.map(c=>c.name+" "+c.observations).join(", "));

