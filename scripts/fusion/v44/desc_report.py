"""Compare null normalization to a typed grammar, retaining every initial outcome."""
from collections import Counter
from description44 import DEST,read,save,R,input_rows
from module_report import num,frac,pct,table,save_doc
from metrics44 import LABELS
from typed44 import NEW
import sys
def report(complete):
    scores=read(DEST/'summary.json')
    labels={'FP7':'4B P7','FP6':'4B P6','GP7':'9B P7','GP6':'9B P6','DP6':'27B P6','EP6':'27B P6 直选','HP7':'Gemma P7 直选','IP7':'Gemma P7'}
    data=[];visual=[];blind=[];exact=[];new={};orig={}
    for name,label in labels.items():
        a=scores['test'][name];x=a['ordinary']['independent'];y=a['all']['system']
        assert y['after']==y['before']+y['rescued']
        data.append([label,x['changed'],x['before'],x['after'],x['rescued'],x['new_wrong'],
            frac(y['before'],y['accepted_before']),frac(y['after'],y['accepted_after']),y['new_wrong']])
        vis=a['visual']['independent']
        visual.append([label,vis['changed'],vis['rescued'],vis['new_wrong'],sum(vis['still_rejected'].values())])
        if name in scores['blind']:
            z=scores['blind'][name]['all']['system']
            blind.append([label,z['changed'],frac(z['before'],z['accepted_before']),frac(z['after'],z['accepted_after']),z['rescued'],z['new_wrong']])
        for split in ('test','blind'):
            if name not in scores[split]:continue
            p=DEST/f'{split}-{name[0]}-{name[1:]}.json'
            ctr=read(p)
            if name=='FP7':
                merged=[t["system"]for t in ctr['changes'] if t["system"]and t["system"]["admitted"] and t["system"]["changed"]]
                same=[t for t in merged if t['description']==t['original']['placement']['relation']]
                exact.append([split,len(same),sum(t["after"]for t in same),sum(not t["after"]for t in same)])
            for r in ctr['changes']:
                orig[(split,name,r['idx'])]=r
            if complete:
                key=f'{split}-{name[0]}-{name[1:]}'
                m=read(NEW/key/'summary.json')
                assert m['all']['n']==(520 if split=='test' else 100)
                q=scores[split][name]
                new[key]=dict(schema=m,before=q['all']['system'])
    def case(split,name,idx):
        t=orig[(split,name,idx)]
        v=t["system"]
        assert v['changed']
        return [t["text"],v["description"],v["original"]['placement']['relation'],str(v["original"]['placement']['distance']or'空'),"正确" if v["after"] else ",".join(v["wrong"]),
           f"[原始输出]({split}-{name[0]}-{name[1:]}.json)"]
    lines=['# 普通抓放能否直接把 description 清空',
        '**4B P7 的 80 条普通抓放里，78 条确实因多填描述被拦。** 固定任务类型后改一处字段重新校验，整条正确从 1 条增加到 62 条，同时新放过了 17 条错误。剩余 1 条模型主动回退。原始结果、统一的 520 条成绩及入围排序均未改写。',
        '## 把清空与原始结果配对',
        '只在模型明确选择普通关系时，把独立副本中的 description 置空。换到旧的可选字段协议时删除对应字段。保留目标、关系、层号、距离、单臂和双臂约束、证据、编译以及多层支撑面的检查。没有使用正确答案决定是否清空，也没有调用另一个模型纠错。',
        '前五列计数只看 80 条实际为普通关系的正例。指定任务的模型先拿到正确 Task。最后三列按 520 条全体样本，带 JEV 的链路纳入实际分类决策。正确 / 受理包括全部任务，不只限抓放。未进入真实运动。',
        table('链路|有描述|原正确|清空后正确|新增正确|新增错误|原正确/受理|清空后正确/受理|新增误收',data),
        '4B P7 接上 JEV 后 38 条提议受影响，20 条恢复正确，13 条新增错误，5 条因支撑面需要视觉选点仍被阻止。13 条里 12 条距离不符、2 条关系不符，有 1 条同时出错。9B P7 的模块分数明显改善，但仍有其他错误，9B 原入选模板是 P6。不能把 P7 的增益记给 P6。',
        '## 纯仿真的距离校验还能拦住哪些',
        '把新增受理的参数逐条交给现有 light_truth.measurement，4B P7 的 13 条新增错误中，12 条会因缺失距离转回完整规划。第 101 条把前方写成内部，不带距离，能通过这一项检查。4B P6 的 7 条新增错误都会被这项距离校验拦截。视觉模式没有使用同一个真值转换入口，不把这个比例套用到视觉模式。这里尚未核对仿真运行时的全部绑定和控制条件，不能推断实际下发数量。',
        '[逐例距离校验结果](distance_checks.json)',
        '## 哪些信息会被覆盖',
        table('输入|删除的原文|关系字段|距离字段|删除后的判定|证据',
              [case('test','FP7',next(i for (s,n,i),r in orig.items() if s=='test' and n=='FP7' and r['system']and r['system']['after'])),
               case('test','FP7',101),case('test','FP7',104),case('blind','FP7',41),case('blind','DP6',96)]),
        'r 表示最终方向关系，distance_m 表示米制距离，s 表示源物体编号。unsafe 表示原任务需要转交完整规划。例如“左下角”包含两个方向，单写 left 并不能选择角落。需要视觉选点的范围也包含层板、分格、边角等单物体要求。',
        '## 历史 100 条复核',table('链路|有描述|原正确/受理|清空后正确/受理|新增正确|新增错误',blind),
        '再缩小到只清空与关系枚举完全相同的文字。4B P7 在独立集中的新增受理均正确，但在历史样本中，模型即使正确重复了 inside 也可能抓错物体。',
        table('4B P7 数据集|新增受理|其中正确|其中错误',exact),
        '## 视觉任务的风险',
        '以 30 个需要视觉定位的正例检查误降级。只统计误写为普通模式且带描述的输出。未被允许通过的情况仍需转交视觉或完整规划。当前样本存在多层支撑属性，实际画面可能缺少该证据。',
        table('链路|有描述的普通模式|恢复正确|错误接受|仍拒绝',visual)]
    sample=DEST/'4b-scenes'
    if (sample/'frozen.json').exists():
        fs=read(sample/'frozen.json')
        records=[read(DEST/f'service/F/{n:03}.json') for n in fs["cases"]]
        after=[r["replay"]["turns"][0]for r in records]
        assert len(records)==12 and all(not t["accepted"]for t in after)
        why=Counter(t["router"].get("reason") for t in after)
        assert why=={'distance_requires_planning':1,'evidence_not_in_input':11}
        lines+=['## 在 180 组完整场景里实际能救回多少',
            '4B P7 对 220 轮首测发起 77 次执行前回退，其中 53 次首先卡在原文证据，12 次首先卡在 description。将这 12 轮的模型原始回答交给同一套 Brain 规划和编译流程，只对普通模式清空说明，12 轮仍全部回退。11 轮无法在原句中找到模型给出的证据，1 轮缺少距离。回退后的规划正确数仍是 11/12。以下只分析这批失败输入。',
            table('组号|输入|清空后的回退原因|回退后正确|原记录',
                [[t['no'],z['text'],z['router']['reason'],'是' if z['correct'] else '否',f'''[查看](service/F/{t['no']:03}.json)''']for t,z in zip(records,after)])]
    if complete:
        from mode_errors import analyze
        ev=analyze()
        lines+=['## 还有一类是模式判错', f'9B 的 P6 在 80 条普通抓放里有 9 条改走视觉模式。完整场景九条路径首测中，共 {len(ev)} 轮因未存同帧图像停下。选错模式和普通模式多填字段需分别核对。', '[110 条抓放的模式对照与逐条请求](modes.md)']
        affected=read(sample/'summary.json')
        lines+=['## 同一批 12 组的重新推理',
            '前两行使用相同的 P7 原始输出，后三行在相同仿真现场重新调用 4B，回退时由 27B 完成。样本按历史失败挑选，结果只用于诊断。P6 去掉了逐字证据，P7 要求保留逐字证据。typed 表示按模式拆分生成结构。',
            table('方案|快速受理|快速正确|快速错误|含回退最终正确',
                [[k,d['direct'],d['right_direct'],d['wrong_direct'],d['final_correct']]for k,d in affected['metrics'].items()]),
            'P7 两种改法的首个拦截点都从字段残留变成 11 条原文证据不匹配和 1 条距离缺失。P6 在不改协议时快速答对 1 条，配合按模式约束后快速答对 8 条。这 8 条原本均能靠回退完成。另有 3 条因距离回退，第 78 组最终仍未完成。',
            '第 69 组“把魔方放进篮子”在两份 P6 下均生成 visual 和 basket，触发取图，历史快照无法提供同帧照片。最终 P6 两份方案都比原 P7 少通过 1 条，不能用 8 条加速证明整体准确率提升。',
            '[12 组逐条证据](4b-scenes/summary.json)']
        typed=[]
        for key,g in new.items():
            if not key.startswith('test'):continue
            v=key.split('-');code=v[1]+v[2];m=g['schema']
            b=g['before'];w=m['all'];q=m['relation']
            typed.append([labels[code],scores['test'][code]['ordinary']['independent']['before'],q['oracle'],q['independent_wrong'],
                  m['visual']['oracle'],frac(b['before'],b['accepted_before']),frac(w['hit'],w['accepted']),w['authorized_errors']])
        lines+=['## 不改提示词，只让 Schema 区分模式',
            '这组追加真实推理保持任务输入、模型版本和提示词不变。普通关系生成时只允许 description 为 null，视觉关系则要求非空描述。仍保留距离和层号等字段及原有校验。指定 Task 模板里，未改变的非抓放任务复用原始记录。直选模板需要重新生成所有任务，避免漏掉候选技能的竞争变化。该实验在看过首轮结果后提出，不能用于替换原来的独立成绩。',
            table('链路|原普通正确|新普通正确|新普通错误|新视觉正确/30|原正确/受理|新正确/受理|新授权后误收',typed),
            table('历史样本复核|原正确/受理|新正确/受理|新授权后误收',[
                [key,frac(t['before']['before'],t['before']['accepted_before']),frac(t['schema']['all']['hit'],t['schema']['all']['accepted']),t['schema']['all']['authorized_errors']]
                for key,t in new.items()if key.startswith('blind')])]
        save(DEST/'paired-schema.json',new)
    lines+=['**建议**保留原文与模型出参，普通关系按结构字段编译。出现未表达的距离、层号、方位及额外动作时转交完整规划。不要把模型说是普通关系当作删除附加约束的充足依据。','[返回模块对照](../../modules.md) · [离线重放明细](summary.json)']
    save_doc(DEST/'report.md',lines)
if __name__=='__main__':report('partial'not in sys.argv)

