"""Point-in-time checkpoint count. No new requests, services or edits to existing measurements."""
from datetime import datetime
from common import R,input_rows,read
from module_report import table,save_doc
from metrics44 import LABELS

def progress():
    root=R/'full_scene'
    test=read(R/'model_comparison/summary-CDEFGHI.json')['paths']
    base=input_rows('full')
    note=R/'model_comparison/modes_selection.json'
    keep=read(note)['paths']if note.exists()else 'B'
    lines=['# Brain V4.4 实测进度',f"记录于 {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}。计数只含写完的检查点，进度和答对数分别统计。"]
    def count(folder,pattern='*'):
        return sum(1 for _ in (R/folder).glob(pattern))
    tab=[]
    def add(name,n,total,unit,explain):
        assert n<=total,(name,n,total)
        tab.append([name,'完成'if n==total else ('部分完成' if n else '待测'),f"{n}/{total} {unit}",explain])
    add('提示词初筛',sum(len(test[i]['dev']) for i in 'DEFGHI'),48,'组合','20 条初筛，31 个组合继续到 100 条')
    add('独立测试',sum(d['test'][d['best']]['n']for d in test.values()),3640,'主对照','每条模型路径 520 条，另保留 P2、P6、P7 对照')
    add('历史盲测',sum(d['blind']['n']for d in test.values()),700,'条','既有输入含 27 条用户网页提交')
    add('并发探测与统一模板延迟',count('gpu_performance','*-formal.json'),4,'模型','测试并发 1、4、8、16，正式计时 1、4、8')
    det=[];nf=0
    for k,v in LABELS.items():
        record={f.name for f in (root/k).glob('???-?.json.gz')}
        windows=[(int(s[:3]),int(s[4]))for s in record]
        n=sum(1+int(bool(base[no-1].get('follow')))for no,_ in windows)
        nf+=n
        first=sum(j==1 for _,j in windows)
        assert n<=258
        det.append([k+' '+v,f"{first}/180",f"{len(windows)-first}/34",f"{n}/258",
                    '已齐'if n==258 else '待补历史持物' if k=='A' and n==252 else '部分完成' if windows else '待测'])
    add('完整场景',nf,258*9,'轮','每条 180 组含 40 组两轮会话。17 组再做两次')
    add('清空 description',count('semantic_slots/description','test-?-P?.json'),18,'对照','仅复用原始回答，不在服务启用')
    add('约束 description 的新推理',count('semantic_slots/description/typed','*/summary.json'),14,'组合','仅重算输入协议发生变化的请求')
    add('4B 完整链路字段对照',count('semantic_slots/description/4b-scenes','*/F/???-?.json.gz'),36,'组','12 条受影响的完整场景，另比较 3 种生成方式')
    add('用户网页表达扩充',count('blind_test/web_only','*/report.json'),7,'路径','每条路径新增 73 条，合并已有 27 条')
    add('独占和共用显存',sum((R/'gpu_performance'/f'{model}-{policy}.json').is_file()
                            for model in ('Qwen3.5-4B','Qwen3.5-9B','gemma-4-E4B-it')
                            for policy in ('dedicated','shared')),6,'组','同参数、同输入测试三个候选模型。补采监控单列')
    add('入选模板性能',count('gpu_performance/selected','?/summary.json'),7,'路径','单并发、四路、八路分开统计')
    add('OLS 快捷指令',read(R/'regression/presets-archived.json')['options'],90,'项','归档原表与修订样表分别核对，本机目录缺少对应配置')
    countpaths=len(keep)if note.exists()else 2
    add('三模式对照',count('regression/modes','?/*/??.json'),90*countpaths,'次','每条路径 30 条分别走真值、仿真图、真机图')
    add('实际选点',count('visual_placement','*/??/review.json'),60,'组','27B 单点与多点各 30 组，另核对有位置标注的样本')
    add('Brain 自动回归',sum((R/f'regression/{key}.xml').exists()for key in ('baseline','final')),2,'轮','开始前、结束后分别执行，比较测试节点')
    lines+=[table('内容|进度|已完成|口径',tab),'## 九条链路的完整场景',table('链路|首测组|追加组|已存轮数|进度',det),
            '17:29 按要求取消浏览器回归，三模式只比较 V4.1 和有不同视觉实现且排名最高的一个候选。网页盲测只离线读取历史表达。没有向机械臂下发动作。']
    if note.exists():lines+=['三模式继续验证的链路为 '+'、'.join(keep)+'。入选实验不会改变服务。']
    links=[('模块结果','modules.md'),('description 对照','semantic_slots/description/report.md'),('完整场景结果','full_scene/service.md'),
           ('GPU 与延迟','hardware.md'),('最终报告','report.md'),('逐项结果','results.xlsx')]
    lines+=[' · '.join(f'[{a}]({b})' for a,b in links if (R/b).is_file())]
    save_doc(R/'progress.md',lines)
    print(' · '.join(row[0]+' '+row[2] for row in tab if row[1]!='完成') or '全部已齐')
if __name__=='__main__':progress()

