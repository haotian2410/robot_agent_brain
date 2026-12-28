/** Offline V4.5 architecture figure. Run with R set to the experiment root. */
const fs = require('node:fs');
const path = require('node:path');
const sharp = require(path.join(process.env.HOME, '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/sharp'));
const dir = process.env.R;
if (!dir || !dir.includes('/var/fusion-v45/')) throw Error('Set R to a fusion-v45 experiment');
const W=2400, H=1770;
const themes = {
  blue: ['#E3F2FD', '#76ACD5', '#07569D'],
  yellow: ['#FFF5CA', '#D6B349', '#745400'],
  orange: ['#FFF0D9', '#E79B38', '#A75308'],
  green: ['#E0F5E7', '#54A878', '#14683B'],
  purple: ['#F0E6FF', '#AC86DC', '#6836A2'],
  neutral: ['#F3F6FA', '#BCC9D9', '#394F65'],
  note: ['#FFFFFF', '#C0CEDC', '#364C67'],
};
const typeface='Noto Sans CJK SC, Microsoft YaHei, PingFang SC, sans-serif';
const escape = s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
const nodes=[],edges=[],labels=[],base=[],checks=[];
function rect(seq,x,y,w,h,r,fill,stroke='none',sw=2){
  seq.push('<rect x="'+x+'" y="'+y+'" width="'+w+'" height="'+h+'" rx="'+r+'" fill="'+fill+'" stroke="'+stroke+'" stroke-width="'+sw+'"/>');
}
function text(seq,x,y,content,size,color,bold=0,anchor='middle',maxWidth=W) {
  seq.push('<text x="'+x+'" y="'+y+'" font-size="'+size+'" fill="'+color+'" font-weight="'+(bold?'700':'400')+'" text-anchor="'+anchor+'">'+escape(content)+'</text>');
  checks.push({content,size,bold,maxWidth});
}
function box(id,x,y,w,h,color,title,body=null,t=30,b=24){
  const pal=themes[color];
  nodes.push('<g id="'+id+'">');
  rect(nodes,x,y,w,h,21,pal[0],pal[1],2.4);
  const lines=Array.isArray(body)?body:(body?[body]:[]);
  const unit=b*1.4;
  const yy=Math.round(y+h/2-unit*lines.length/2+t*.33);
  text(nodes,x+w/2,yy,title,t,pal[2],1,'middle',w-24);
  for(let i=0;i<lines.length;i++) text(nodes,x+w/2,Math.round(yy+5+unit*(1+i)),lines[i],b,pal[2],0,'middle',w-20);
  nodes.push('</g>');
}
function link(d,color='blue',dash=false,end=true){
  const ink=color==='blue'?'#507DA1':color==='neutral'?'#697E94':themes[color][1];
  edges.push('<path d="'+d+'" stroke="'+ink+'" fill="none" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"'+(dash?' stroke-dasharray="9 8"':'')+(end?' marker-end="url(#arrow-'+color+')"':'')+'/>');
}
function caption(x,y,w,name){
  rect(labels,x-w/2,y-25,w,38,18,'#FFFFFF','#CFDCE9',1.5);
  text(labels,x,y+2,name,21,'#50677F',1,'middle',w-14);
}
function legend(x,y,key,name,w) {
  const t=themes[key];
  rect(labels,x,y-22,26,26,7,t[0],t[1]);
  text(labels,x+38,y,name,23,t[2],1,'start',w-38);
}
function stage(x,y,index,title,note,right){
  rect(base,x,y-34,60,49,14,'#133C63');
  text(base,x+30,y,index,24,'white',1,'middle',52);
  text(base,x+82,y,title,32,'#123B60',1,'start',410);
  text(base,right,y-1,note,23,'#526C83',0,'end',right-x-475);
}
rect(base,0,0,W,H,0,'#F7FAFC');
rect(base,0,0,W,142,0,'#FFFFFF');
rect(base,64,39,9,73,4,'#137EAF');
text(base,96,80,'Brain V4.5    单任务规划与视觉状态复用',46,'#0E365D',1,'start',1100);
text(base,97,119,'隔离实验，所有分支仅生成任务预览，不连接真实控制端',25,'#506B84',0,'start',1090);
legend(1210,67,'blue','纯仿真与共用模块',255);
legend(1480,67,'orange','仿真真实',160);
legend(1650,67,'green','真机',115);
legend(1770,67,'purple','视觉状态',165);
legend(1945,67,'yellow','语义实验',175);
link('M 1212 108 H 1275');
text(labels,1294,116,'处理流程',22,'#486985',0,'start',130);
link('M 1480 108 H 1543','neutral',true);
text(labels,1561,116,'数据、证据与状态更新',22,'#486985',0,'start',300);
rect(base,64,173,1066,617,30,'#FFFFFF','#DCE6EF');
rect(base,1166,173,1170,617,30,'#FFFFFF','#DCE6EF');
stage(98,232,'01','理解本轮指令','向量分类和句法分析可并行',1094);
stage(1200,232,'02','获取现场证据','相机分支仅读 RGB 和设备反馈',2300);

// Left lane. The CPU branch remains independent of the two embedding readouts.
box('instruction',98,267,337,103,'blue','用户指令','检查上下文依赖');
box('embedding',514,267,582,103,'yellow','JEV 向量计算','Qwen3-0.6B 仅读本轮原句');
box('cpu-nlp',98,452,337,106,'yellow','Stanza 句法分析','分词、词性与依存关系',29,23);
box('cpu-roles',98,652,337,103,'yellow','提取语义角色','搬运源、参照物与修饰语',28,22);
box('baseline-head',514,452,275,106,'yellow','原 JEV','沿用五分类门槛',28,22);
box('single-head',821,452,275,106,'yellow','JEV-Single','单任务专项训练',28,22);
box('task-gate',514,652,582,103,'blue','单任务资格检查','仅放行独立的抓起、抓放、打开或关闭任务',29,22);
link('M435 319 H505');
link('M266 370 V443');
link('M266 558 V643');
link('M805 370 V410','blue',false,false);
link('M805 410 H652 V443');
link('M805 410 H958 V443');
link('M652 558 V643');
link('M958 558 V643');
caption(805,612,222,'独立对照测试');

// Right lane. Simulator labels and truth geometry never enter camera recognition.
box('truth',1200,267,310,103,'blue','纯仿真','sim_truth');
box('sim-rgb',1550,267,350,103,'orange','仿真相机 RGB','sim_vision');
box('real-rgb',1942,267,358,103,'green','真实相机 RGB','real');
box('truth-table',1200,652,310,103,'blue','精简真值对象表','Scene 实例及属性',28,22);
box('camera-check',1550,416,750,67,'purple','核对新画面、场景变化和反馈证据',null,27);
box('global-scan',1550,534,234,86,'purple','首帧或显著变化','27B 全局识别',24,21);
box('local-scan',1808,534,234,86,'purple','局部不确定','按需局部识别',24,21);
box('reuse',2066,534,234,86,'purple','现场无变化','复用可信状态',24,21);
box('visual-state',1550,652,750,103,'purple','视觉状态图','稳定 ID 映射到本帧编号，更新位置、开合与持物状态',29,23);
link('M1355 370 V643','neutral',true);
link('M1725 370 V407','orange');
link('M2121 370 V407','green');
for(const x of [1667,1925,2183]){
  link('M'+x+' 483 V525','purple');
  link('M'+x+' 620 V643','purple');
}

// Join task and authorized data before comparing independent fillers.
rect(base,64,820,2272,322,30,'#FFFFFF','#DCE6EF');
box('authorized-input',514,842,1786,90,'blue','每次选用一个分类头和一个填参器','共六条独立对照链路。相同模式下，各填参器读取相同的对象表和手臂能力。',29,23);
link('M805 755 V833');
link('M1355 755 V833','neutral',true);
link('M1925 755 V833','neutral',true);
link('M266 755 V995','neutral',true);
caption(266,889,192,'仅供 Stanza');
box('stanza',98,1004,670,108,'yellow','Stanza + Python','按语义角色绑定对象，不调用生成模型',30,24);
box('small-llm',865,1004,670,108,'yellow','Qwen3-0.6B','一次填写指定 Task 的参数');
box('medium-llm',1630,1004,670,108,'yellow','Qwen3.5-4B','一次填写指定 Task 的参数');
for(const x of [640,1200,1965]) link('M'+x+' 932 V995');
link('M433 1112 V1168 H1965 V1112','blue',false,false);
link('M1200 1112 V1193');

// The same compiler and preview boundary for all six paths.
box('compiler',690,1202,1020,106,'blue','S 确定性编译与状态核验','检查对象、关系、手臂、持物、机构状态及额外前置动作');
box('abstain',98,1202,452,106,'neutral','退出快速路径','需要完整规划或用户澄清',28,23);
box('adjacent',1850,1202,450,106,'note','“旁边”保留 near 语义','分别绑定参照物和实际支撑面',26,23);
link('M690 1255 H559','neutral');
caption(620,1261,96,'未通过');
link('M1850 1255 H1719','neutral',true);
box('simple-placement',98,1395,1012,110,'blue','直接使用任务参数','普通关系无需选点。有可靠几何证据时，可为“旁边”选择空闲方向。',29,23);
box('visual-placement',1290,1395,1010,110,'purple','27B VLM 选取二维点','指定层板、分格或角落，或需要看图确定参照物旁边的空位时使用。',29,23);
link('M975 1308 V1350 H604 V1386');
link('M1425 1308 V1350 H1795 V1386');
caption(1200,1355,115,'通过');
link('M604 1505 V1548 H1795 V1505','blue',false,false);
link('M1195 1548 V1580');
box('preview',98,1589,1440,119,'blue','仅保存任务预览与预测状态','二维点绑定原图、相机与观测版本。预测不写入已确认状态。',31,25);
box('feedback',1694,1589,606,119,'purple','离线模拟反馈','缺失、冲突或无法确认时，状态待核验',29,23);
link('M1538 1649 H1685','neutral',true);
link('M2300 1649 H2367 V704 H2309','neutral',true);

const defs=Object.entries(themes).map(([key,p])=>{
  const c=key==='blue'?'#507DA1':key==='neutral'?'#697E94':p[1];
  return '<marker id="arrow-'+key+'" viewBox="0 0 12 12" refX="9" refY="6" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M1 1 L9 6 L1 11" fill="none" stroke="'+c+'" stroke-width="2" stroke-linejoin="round"/></marker>';
});
const svg=(w,h,items)=>'<svg xmlns="http://www.w3.org/2000/svg" width="'+w+'" height="'+h+'" viewBox="0 0 '+w+' '+h+'" font-family="'+typeface+'"><defs>'+defs.join('')+'</defs>'+items.join('\n')+'</svg>';
async function exportFiles(){
  // Check ink extents using precisely the font and renderer used for the final PNG.
  const labelsOnly=checks.map(({content,size,bold},i)=>'<text x="0" y="'+(i*64+51)+'" font-weight="'+(bold?700:400)+'" font-size="'+size+'">'+escape(content)+'</text>');
  const width=1900;
  const pixels=await sharp(Buffer.from(svg(width,checks.length*64,labelsOnly))).ensureAlpha().raw().toBuffer();
  for(const [i,c] of checks.entries()){
    let rightmost=0;
    for(let y=i*64;y<(i+1)*64;y++)
      for(let x=width-1;x>rightmost;x--)
        if(pixels[(y*width+x)*4+3]>0){rightmost=x; break;}
    if(rightmost>c.maxWidth) throw Error(c.content+' needs '+rightmost+'px, allowed '+c.maxWidth);
  }
  const result=svg(W,H,['<title>Brain V4.5 单任务规划与跨轮视觉状态复用实验</title>',...base,...edges,...nodes,...labels]);
  const png=await sharp(Buffer.from(result)).png().toBuffer();
  fs.writeFileSync(path.join(dir,'architecture.svg'),result);
  fs.writeFileSync(path.join(dir,'architecture.png'),png);
  console.log(W,H,checks.length,'labels verified');
}
exportFiles().catch(e=>{console.error(e);process.exitCode=1;});

