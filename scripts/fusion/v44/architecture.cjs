// Vector originals. Text, connectors, lanes and markers remain independently editable.
const fs = require("fs"), path = require("path"), sharp = require("sharp")
const root = process.env.R
const W = 2480, H = 1760
const theme = {
  blue: ["#E6F2FF", "#6B9DCE", "#114F8C"],
  amber:["#FFF0D9","#E19334","#984A06"],
  green:["#DFF5E9","#48A173","#106143"],
  violet:["#F1E9FF","#9775C9","#603699"],
  gold:["#FFF6D9","#D2A339","#795411"],
  slate:["#ECF2F8","#8AA3BA","#294762"],
  white:["#FFFFFF","#C5D5E4","#163858"],
}
const font = "Noto Sans CJK SC,Microsoft YaHei,sans-serif"
let sheet = [],nodes=[],links=[],legend=[]
const html = x => String(x).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;")
const tag=(id,payload)=>'<g id="'+id+'">'+payload+'</g>\n'
const col=(k,idx=2)=>theme[k][idx]
const rect=(x,y,w,h,bg,fg,r=22,sw=2)=>'<rect x="'+x+'" y="'+y+'" width="'+w+'" height="'+h+'" rx="'+r+'" fill="'+bg+'" stroke="'+fg+'" stroke-width="'+sw+'"/>'
const label=(x,y,s,size,fill,bold=false,pos="start")=>'<text x="'+x+'" y="'+y+'" font-size="'+size+'" font-weight="'+(bold?700:400)+'" text-anchor="'+pos+'" fill="'+fill+'">'+html(s)+'</text>'
const badge=(x,y,w,s,k)=>rect(x,y,w,42,col(k),col(k),11,0)+label(x+w/2,y+29,s,23,"#FFFFFF",true,"middle")
function card(id,x,y,w,h,k,title,lines=[],size=30) {
  let a=rect(x,y,w,h,col(k,0),col(k,1),24,2.2)
  const yy=y+h/2+10-lines.length*19
  a+=label(x+w/2,yy,title,size,col(k),true,"middle")
  lines.forEach((s,i)=>a+=label(x+w/2,yy+39+i*34,s,23,col(k),false,"middle"))
  nodes.push(tag(id,a))
}
let marker=""
for (const k in theme) marker+='<marker id="tip-'+k+'" markerWidth="11" markerHeight="10" refX="9" refY="5" orient="auto" markerUnits="strokeWidth"><path d="M2 1 L9 5 L2 9" fill="none" stroke="'+col(k,1)+'" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></marker>'
function line(id,points,k="blue",dash=false,arrow=true){
  links.push(tag(id,'<path d="'+points+'" stroke="'+col(k,1)+'" fill="none" stroke-width="'+(dash?3:3.3)+'" stroke-linejoin="round" stroke-linecap="round"'+(dash?' stroke-dasharray="10 10"':'')+(arrow?' marker-end="url(#tip-'+k+')"':'')+'/>'))
}
function note(id,x,y,w,txt,k="blue"){
  legend.push(tag(id,rect(x-w/2,y-22,w,34,"#F9FBFE","none",10,0)+label(x,y+3,txt,21,col(k),true,"middle")))
}
sheet.push(rect(0,0,W,H,"#F9FBFE","none",0,0))
sheet.push(label(78,77,"Brain V4.4",47,"#122F4D",true)+label(364,77,"机器人任务规划的九条测试链路",44,"#122F4D",true))
sheet.push(label(80,123,"每次运行一条链路。会话创建时固定模式，后续沿用对应的对象来源和执行权限。",25,"#526A80"))
let offset=1270
for(const [k,name,w] of [["blue","纯仿真与共用",240],["amber","仿真真实",200],["green","真机",130],["violet","视觉共用",193],["gold","对照实验",188],["slate","状态读写",195]]){
 sheet.push(rect(offset,57,25,25,col(k,0),col(k,1),7,2.5)+label(offset+39,79,name,24,col(k),true))
 offset+=w
}
card('sim_truth',80,174,755,112,"blue","纯仿真  ·  sim_truth",["默认模式，读取仿真场景"])
card('sim_vision',862,174,755,112,"amber","仿真真实  ·  sim_vision",["从 Gateway 获取相机图像"])
card('real',1644,174,755,112,"green","真机  ·  real",["读取真实相机图像"])
line('predefined-truth','M228 286 V379')
line('predefined-vision','M961 286 V301 H302 V379','amber')
note('predefined',275,342,148,'快捷预设')
line('truth-natural','M644 286 V291 Q666 302 644 313 V379')
note('natural',644,343,156,'用户输入')
line('camera-sim','M1305 286 V379','amber')
line('camera-real','M2009 286 V379','green')
note('camera-sim-label',1305,337,202,'仿真相机 RGB','amber')
note('camera-real-label',2009,337,202,'真实相机 RGB','green')
card('preset',80,385,278,138,"blue","OLS 快捷任务",["quick_tasks.json","直接读取技能序列"],27)
card('truth-source',416,385,419,138,"blue","完整记忆检查",["按需读取精简 Scene 对象表","实例、颜色、位置、关节"],29)
card('visual-observation',862,385,1537,138,"violet","操作记忆检查   →   27B 全局视觉感知   →   当前观测的编号图与对象表",["允许首轮分类与视觉感知并行，填参等待对象表就绪。规划依据操作记忆和照片，不读取隐藏场景真值。"],31)
line('truth-ready','M625 523 V582')
line('visual-ready','M1640 523 V582','violet')
card('memory-guard',416,588,1983,106,"blue","当前任务能否独立规划？",["持物、状态未知、待修订目标和上下文依赖走完整入口。直接取消、进度答复等由会话模块处理。"],31)
line('allow-fast','M954 694 V770')
note('fast',954,735,213,'允许快速尝试','gold')
line('guarded','M2070 694 V770')
note('full',2070,735,345,'A 基线或需要完整规划')
sheet.push(rect(416,776,1175,383,"#FFFCF2",col('gold',1),28,2.4))
sheet.push(label(458,833,"快速路径",32,col('gold'),true)+label(683,833,"B、C 用于纯仿真，视觉基线直接进入 27B 操作规划",24,col('gold')))
const branches=[
  ["B","V4.1","JEV 二分类   →   27B 原 U-Robot"],
  ["C","27B 直选","27B 原 U-Robot，不用首轮模型分类"],
  ["D  F  G  I","JEV 五分类","分别用 27B、4B、9B、Gemma 填参"],
  ["E  H","精简直选","分别用 27B、Gemma 一次选技能并填参"]
]
branches.forEach(([id,name,ex],i)=>{
 let y=863+i*73
 nodes.push(tag("candidate-"+i,(i?'<path d="M457 '+(y-17)+' H1548" stroke="#E6D9AC" stroke-width="1.8"/>':'')+badge(455,y,172,id,"gold")+label(662,y+31,name,26,col("gold"),true)+label(918,y+31,ex,24,"#3A4C61")))
})
sheet.push(rect(1750,776,649,383,"#FFFFFF",col("blue",1),28,2.4))
sheet.push(badge(1784,803,67,"A","blue")+label(1871,835,"V4 完整规划与回退入口",28,col('blue'),true))
card('complete-sim',1779,872,591,123,"blue","纯仿真",["27B C+D 拆分  →  JEV 四分类","操作段由 27B U-Robot 统一规划"],26)
card('complete-vision',1779,1012,591,123,"violet","仿真真实与真机",["27B 结合操作记忆生成有序任务技能","跳过 C+D 和编辑、布局、查询分流"],26)
line('once-only','M1591 959 H1743','gold')
note('fallback-one',1670,936,144,'未通过','gold')
note('fallback-two',1670,993,149,'回退一次','gold')
line('accepted','M934 1159 V1236')
note('accept',934,1202,240,'参数与状态有效')
line('complete-operation','M1845 1159 V1199 H1426 V1236')
note('operation',1648,1202,180,'机器人段')
line('complete-other','M2216 1159 V1236')
note('other',2216,1202,229,'仅纯仿真')
card('compile',416,1242,1175,144,"blue","统一 Task 协议与 S 编译",["核对对象、数量、方向、距离、层号、手臂及依赖","普通关系直接编译。特殊位置先由 27B VLM 单点或整组选点。"],30)
card('scene-actions',1750,1242,649,144,"blue","U-Edit  /  U-Layout  /  U-Query",["按分段顺序编辑、布局或查询","只使用当前场景及已确认的前序结果"],28)
line('bypass-all','M219 523 V1454')
note('bypass-note',219,771,271,'跳过全部模型')
note('bypass-note2',219,810,270,'本轮仅做静态核验')
line('to-gate','M933 1386 V1454')
card('dispatch-check',80,1460,1511,122,"blue","发布前检查与交接",["本轮关闭运动执行。普通操作保存 Commands，视觉模式及二维点任务只保存 Preview。"],29)
line('receipt','M938 1582 V1632')
line('non-robot-evidence','M2317 1386 V1632','slate',true)
card('ledger',80,1638,2319,88,"slate","结构化会话记忆    ·    用户目标与修订    /    计划预测    /    已核验的场景与回执",[],29)
line('memory-loop','M2399 1682 H2440 V636 H2406','slate',true)
sheet.push(label(1800,1512,"计划未执行时只写入预测状态",27,col("slate"),true))
sheet.push(label(1800,1551,"下一轮按原会话模式恢复",24,col("slate")))


const svg='<svg xmlns="http://www.w3.org/2000/svg" width="'+W+'" height="'+H+'" viewBox="0 0 '+W+' '+H+'" font-family="'+font+'"><title>Brain V4.4 GPU 规划实验</title><defs>'+marker+'</defs>\n'+sheet.join("\n")+links.join("")+nodes.join("")+legend.join("")+"</svg>"
fs.writeFileSync(path.join(root,'architecture.svg'),svg)
Promise.all([sharp(Buffer.from(svg)).png().toFile(path.join(root,'architecture.png')),sharp(Buffer.from(svg)).resize(1220).png().toFile(path.join(root,'runtime/diagram-check.png'))]).catch(e=>{console.error(e);process.exit(1)})

