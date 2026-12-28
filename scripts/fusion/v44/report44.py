"""Generate the decision note and compact machine-readable result from checked V4.4 evidence."""
import sys
from datetime import datetime
from common import R,read,save
from metrics44 import LABELS,ratio
from module_report import num,table,pct,save_doc

ALL='ABCDEFGHI'
get=lambda name: read(R/name)
def pick(src,*keys):
    return {k:src[k]for k in keys}

def results(planning_only=False):
    a=get('full_scene/comparison.json')['results']
    p=get('full_scene/paired.json')
    ask=get('full_scene/answer_review.json')['summary']
    arms=get('full_scene/history_arm_review.json')
    d=get('model_comparison/summary-CDEFGHI.json')
    module={}
    full={}
    for key in ALL:
        raw=a[key]
        sums=raw['all']
        delta=p['paired_vs_B']['all'][key]
        assert delta['checked']==ask[key]['strict']
        rep=p['by_path'][key]
        main=raw['by_group']
        assert sums['n']==180 and sums['n_turns']==220 and raw['observations']==258
        full[key]=dict(name=LABELS[key],criteria=sums['passed'],answer_adjusted=ask[key]['strict'],
            answer_review=ask[key],raw_risk=sums['risk'],arm_review=arms[key],
            by_group={k:pick(g,'n','passed','wall','risk','fast','fast_ok','fallback')for k,g in main.items()},
            first=pick(sums,'n','n_turns','passed_turns','wall','wall_turn','wall_valid','fast','fast_ok','wrong_fast',
                     'fallback','recovered','fb_total','fb_preflight','calls','input_tokens','output_tokens','llm'),
            stability=rep['repetition'],paired=delta,simple=rep['simple'],complex=rep['complex'],interference=rep['interference'])
        if planning_only or key in 'AB':continue
        c=d['paths'][key]
        t=c['test'][c['best']]
        wanted=('n','simple','correct','accepted','wrong','semantic_success','hit','authorized','authorized_correct','authorized_wrong','oracle_correct','technical')
        module[key]=dict(name=LABELS[key],prompt=c['best'],test=pick(t,*wanted),archive=pick(c['blind'],*wanted),
                         web=get(f"blind_test/web_only/{key}-{c['best']}/report.json"))
    return full,module,pick(d['classification']['test'],'n','simple','pre_authorization_hit','hit','wrong','correct','distribution')

def details(full):
    lines=['# 完整场景对照与恢复成本',
           '每条链路对同一批 180 组任务各完成首测 220 轮。17 组关键样本各多做两次，每条链路合计 214 次会话、258 轮。表中时延按完整会话累计各轮 Brain 规划时间，覆盖模型、校验、编译以及实际发生的回退。计时不含离线评分、控制运动和浏览器截图。总体只算首测，重复样本只用于核对稳定性。']
    rows=[];deltas=[];times=[];alarms=[];calls=[]
    for k,x in full.items():
        s=x['first']
        g=x['by_group']
        q=x['answer_review']
        r=x['arm_review']
        risk=x['raw_risk']
        rows.append([k,*[g[t]['passed']for t in ('history','simple','complex','interference','memory')],x['criteria'],
                     f"{q['correct']}/{q['expected']}",x['answer_adjusted'],r['without_arm_matching']])
        delta=x['paired']
        ci=delta['ci']['reduction']
        deltas.append([k,len(delta['wins']),len(delta['losses']),delta['same_success'],pct(delta['mean_reduction']),
                    f"{pct(ci[0])} 至 {pct(ci[-1])}",pct(delta['success_reduction'])])
        def fmt(z):return num(z['mean']) if z else '—'
        times.append([k,num(g['simple']['wall']['mean']),num(s['wall_turn']['mean']),num(s['wall']['mean']),
                     num(s['wall']['median']),num(s['wall']['p95']),num(s['wall']['maximum']),
                     s['fallback'],s['recovered'],fmt(s['fb_preflight']),fmt(s['fb_total'])])
        stability=x['stability']
        alarms.append([k,len(risk),len(r['variable_arm']),','.join(map(str,r['other'])) or '无',
                     f"{r['explicit_correct']}/10",str(x['simple']['fast_error'] or '无'),stability['stable'],
                     stability['always_correct'],stability['consistent_correct']])
        calls.append([k,s['fast'],s['fast_ok'],fmt(s['input_tokens']),fmt(s['output_tokens']),fmt(s['llm']),
                      *[s['calls'].get(j,0)for j in ('context_decomposition','decision_router','task_router','task_parameters','task_understanding')]])
    lines+=['## 用同一个判据看九条链路',
       table('链路|历史 60|简单 40|混合 20|干扰 20|多轮 40|初判 180|查询复核|复核后 180|放宽未指定手臂',rows),
       '初判使用约定动作、命令参数、交互状态和会话记忆。查询另核对回答内容。最后一列只对用户没指定左右手、历史答案指定了一只手、且除手臂外全部一致的命令做敏感性分析。缺少可达性证据，这些不能算作已证实可替代的动作。命令不一致可能来自整个流程中的任一环节。复核不会改写原始测试结果。',
       '## 哪些结果值得先看',
       table('链路|命令差异组|仅未指定手臂|其他差异组号|指定手臂正确|简单快速误收组号|三次一致|三次通过|一致且通过',alarms),
       '最后三列分母都是 17，采用初始判据。稳定包含稳定答错。原始明细可按组号查看 [查询复核](answer_review.json)、[手臂判据](history_arm_review.json) 及 [命令差异](command_errors.json)。场景只能离线规划，没有任何模型通过实际下发来证明安全。',
       '## 直接影响选型的四种差异',
       '1. 第 100 组要求关闭第二层抽屉。B 生成 drawer01，D 和 E 生成 drawer02。A、B、C、F、G、H、I 均在首测出现相同层号差异。保留 V4.1 的部署建议不代表此项已达标。',
       '2. 第 1、13、19、38、46、51、52 组没有指定手臂。D 和 E 的命令与历史参考只差手臂。按冻结规则两者都是 163 组通过。如果暂时忽略这 7 组手臂差异，则均为 170 组。需要可达性与执行端证据才能决定是否等价。',
       '3. 第 77、78 组涉及距离。B 拒绝保证两物体最终边缘间的精确净距。E 给出 0.05 米和 0.08 米，满足当前数值标注。只匹配数值不能证明几何参照点和用户期望相同。第 87、88 组则因当前双臂装配不被单臂下发接口接受，单列为平台能力受限。',
       '4. 第 132 组要求查询苹果左边的物体。原始状态是已回答，但左方有记号笔，回复没有匹配对象。因此九条链路在查询内容复核后各扣 1 组。表格保留原始和复核两列。',
       '## 实际服务耗时',
       table('链路|简单均秒|每轮均秒|每组均秒|中位秒|P95 秒|最慢秒|回退轮|回退通过|回退前均秒|含回退均秒',times),
       '回退前包括路由以及可观测的预检开销。含回退均秒指发生过回退的整轮规划时延。全量无条件统计，避免只报告成功快路径。',
       table('链路|快速受理|快速正确|均输入词元|均输出词元|模型均秒|C+D|四分类|Task 分类|精简参数|任务理解',calls),
       '各阶段为首测请求追踪中对应的阶段计数，词元与模型时间按轮。实际服务未上报的字段无法推断。不同链路会将不同工作放入任务理解阶段。涉及动力学的真实控制开销不在本实验内。',
       '## 相对 V4.1 的逐组对照',
       table('链路|改善组|退步组|共同通过|均时下降|下降区间|共同通过组下降',deltas),
       '正值表示节省时间。每个分层内按完整会话成对重采样 5,000 次，取 2.5% 和 97.5% 分位数。重复场景、任务措辞和模型加载顺序影响外推，区间只反映这批样本选择造成的波动。',
       '关键明细可在[逐轮浏览页](../review.html)筛选，也可查阅[成对统计](paired.json)。[硬件分析](../hardware.md)另测同一模型在独占和共用显存时的代价，以及固定资产摘要所占时间。']
    save_doc(R/'full_scene/service.md',lines)

def first_table(full):
    data=[]
    for p,t in full.items():
        row=t['first'];simple=t['by_group']['simple'];memory=t['by_group']['memory']
        data.append([p+' '+t['name'],f"{t['answer_adjusted']}/180",f"{simple['passed']}/40",f"{memory['passed']}/40",
                     f"{t['simple']['valid']}/40",num(simple['wall']['mean']),num(row['wall']['mean']),pct(t['paired']['mean_reduction'])])
    return table('链路|整组复核|简单|多轮|简单快速且正确|简单均秒|整组均秒|较 B 节省',data)

def modules(d):
    rows=[]
    for k,t in d.items():
        e=t['test'];b=t['archive'];w=t['web']
        rows.append([k,t['prompt'],f"{e['oracle_correct']}/296",f"{e['correct']}/{e['accepted']}",pct(e['semantic_success']),
                      pct(e['hit']),e['authorized_wrong'],f"{b['correct']}/{b['accepted']}",w['post_auth_wrong']])
    return table('链路|模板|独立正确|正确/受理|受理正确率|有效命中|授权后误收|历史正确/受理|网页授权后误收',rows)


def mode_table(s):
    data=[]
    for k,z in s['modes'].items():
        for m in ('sim_truth','sim_vision','real'):
            y=z[m]
            data.append([k,m,y['observations'],y['passed'],len(y['detection_issues']) if m!='sim_truth' else '—',
                         f"{y['after_detection_passed']}/{y['after_detection']}" if m!='sim_truth' else '—',
                         y['fast'],num(y['latency']['mean']),num(y['latency']['p95'])])
    return table('链路|模式|输入份数|通过 / 30|缺少匹配框|有匹配框且答对|快速受理|均秒|P95 秒',data)

def regression(s):
    q=s['quick']; tests=s['tests']
    selected_points=get('visual_placement/case_index.json')
    same_box=get('visual_placement/rejected.json')
    v=s['points'];t=v['single'];u=v['multi']
    paths=s['paths']
    labels=[f"{p} 为 {s['modes'][p]['all_three']}/30"for p in paths]
    return ['## 两个版本的三模式验证',
        '按缩减后的计划，只比较 V4.1 和一个候选。按同一指令在三种模式下都正确计算，'+'，'.join(labels)+'。每种模式使用自己的输入证据与目标编号。10 个基础目标各用 3 种说法。照片分支分别使用 5 张仿真图和 7 张真机照片。',
        mode_table(s),
        '视觉分支只读取归档画面、设备能力与操作记忆。检测框的检查限于中心是否在预标区域内、面积是否合理，无法证明对象身份和层号都正确。按冻结标准，未产出单任务的反问都记作未通过。仿真照片第 22～24 条确实有两层抽屉，指令没指定层号，反问有合理依据。第 16 条则是 V4.1 已识别到杯子，却将桌子当成位置参照。',
        'F 的仿真图 30 条中只有 1 条由 4B 快速完成。第 16 条多得的这一分来自回退后的 27B。两次完整规划的请求去掉观测编号后相同，无法据此认定 4B 改善了对象选择。真机照片的 30 条中，4B 直接完成 7 条。两个图片分支加上小模型后平均都更慢。参见[照片、反问与分阶段用时](regression/modes/review.md)和[逐项验证](regression/validation.json)。',
        '## 视觉选点和回归边界',
        f"同一个 27B 选点模块共用 {v['frames']} 张不同原图。单点协议及预览通过 {t['passed']}/30，整组通过 {u['passed']}/30。带独立位置窗口的单点中，{t['inside']}/{t['windows']} 满足标注，其中 {t['tested']} 条能实际检查位置。单点和多点分别有 {t['corrections']}、{u['corrections']} 个请求触发额外调用。",
        f"这一步直接给定物体和目标支撑面，测的是取点、坐标、编号和交接文件。{len(selected_points['whole_support'])} 组被拒绝时，模型把整个支撑物框当成局部空闲区。其中 {len(selected_points['within_label'])} 组中心本身在单点预标范围内。图案美观与可达性不参与判分。多层场景含真实开放冷藏架。见[逐图复核](visual_placement/review.md)和[选点图集](visual_placement/contact.png)。",
        f"其中 {same_box['tested']} 组多点任务提供了可选且与整体完全相同的区域框。仅在副本中略去该框，{same_box['passed']} 组能通过其他现有点位检查。另有两条通过协议的单点落在预标窗口外，[m25](visual_placement/multi/25/placements.png) 的中心也疑似落在台面前侧的立面上。建议分开优化可选字段和局部空闲区的证据。见[未出包候选图](visual_placement/rejected.html)及[拒绝原因](visual_placement/rejected.md)。",
        f"OLS 本机目录含 {q['local']['scenes']} 个场景，缺少 {len(q['local']['missing'])} 份快捷任务文件。归档原表静态通过 {q['archived']['passed']}/{q['archived']['n']}，覆盖 {q['archived']['covered']} 个场景。修订样表通过 {q['corrected']['passed']}/{q['corrected']['n']}，覆盖 {q['corrected']['covered']} 个场景。修订样表调整了任务分布，两表不能按行比较。没有写回 OLS 或调用控制端。",
        table('自动测试|通过|跳过|失败或异常',[[n,tests[k].get('passed',0),tests[k].get('skipped',0),sum(tests[k].get(j,0)for j in ('failure','error'))]for k,n in [('baseline','测试前'),('final','测试后'),('harness','实验工具')]]),
        f"按测试节点核对，新增失败、缺失或转为跳过的用例共 {s['new_failures']} 条。按要求取消浏览器回归，不报告界面同步或真实控制成功率。历史网页盲测使用保存下来的输入文本。",
        '[完整回归数据](regression/validation.json) · [归档快捷指令](regression/presets-archived.json) · [修订样例](regression/presets-corrected.json)']

def desc():
    source='semantic_slots/description/'
    scene=get(source+'4b-scenes/summary.json')['metrics']
    typed=get(source+'paired-schema.json')
    original=get(source+'summary.json')
    rows=[]
    for key,name in [('FP7','4B P7'),('FP6','4B P6'),('GP7','9B P7'),('GP6','9B P6'),('DP6','27B P6'),('EP6','27B P6 直选'),('HP7','Gemma 直选'),('IP7','Gemma + JEV')]:
        a=original['test'][key]['ordinary']['independent']
        b=original['test'][key]['all']['system']
        z=typed['test-'+key[0]+'-'+key[1:]]['schema']
        t=z['all']
        rows.append([name,a['before'],a['after'],z['relation']['oracle'],f"{b['before']}/{b['accepted_before']}",
            f"{b['after']}/{b['accepted_after']}",f"{t['hit']}/{t['accepted']}",t['authorized_errors']])
    return ['## 普通放置的 description 怎么处理',
      '对 4B P7，清空描述能解开一批格式拦截。固定正确 Task 的 80 条普通抓放中，正确数从 1 升至 62，同时有 17 条错误穿过了这一关。接入真实 JEV，520 条里增加 20 次正确受理和 13 次错误受理。12 条错误还能被仿真距离校验拦下，有一条把前方误填成内部。',
      table('模型|原普通 / 80|清空 / 80|约束生成 / 80|原正确/受理|清空正确/受理|约束正确/受理|约束后授权误收',rows),
      f"另取 4B 首次被描述字段拦下的 12 个完整 Scene。事后清空恢复 {scene['blank']['right_direct']} 条快速正确，按模式约束 P7 生成后为 {scene['P7-typed']['right_direct']} 条，P6 加约束后为 {scene['P6-typed']['right_direct']} 条。样本按观察到的问题挑选，所有补测均不用于重新挑选原始提示词。",
      '建议对普通关系在生成时限制 description 为空，对需要画面选点的放置保留描述。距离、手臂、支撑面与层号仍要独立验证。模型判为普通关系时也可能遗漏特定空位、角落等额外要求。把原始输出留在诊断记录中，禁止靠直接删除附加文字来批准执行。',
      '4B P7 在完整场景首测中有 53 次首先因原文证据错误而回退。只有 7 次单独涉及手臂证据，26 次同时涉及手臂和物体，20 次只涉及物体。仿真照片中的同类问题分布不同，15 次里有 12 次只涉及手臂证据。单独清理描述字段解决不了这些回退。',
      '[同一回答前后对照、原文和逐条分析](semantic_slots/description/report.md) · [选错模式和缺图](semantic_slots/description/modes.md) · [原文证据核对](semantic_slots/quote_audit.md)']

def active_metrics(paths):
    events=get('storage_audit.json')
    integrity=get('regression/validation.json')
    assert ''.join(integrity['paths'])==paths
    devices=get('gpu_performance/deployment.json')
    nominated=get('model_comparison/shortlist.json')
    candidates=get('weights.json')
    verified={x['model'] for x in events if x['event']=='verified'}
    removed={x['model'] for x in events if x['event']=='removed'}
    observed=[x['disk_min_bytes'] for x in get('gpu_performance/summary.json')['sessions'] if x.get('disk_min_bytes') is not None]
    remaining=[x['free_bytes'] for x in events if 'free_bytes' in x]
    stats=dict(min_disk_gib=min(remaining+observed)/2**30,download_min_gib=min(remaining)/2**30,
          after_cleanup_gib=remaining[-1]/2**30,
          weight_gib=sum(x['size']for x in candidates.values())/2**30,verified=sorted(verified),removed=sorted(removed),
          retained=sorted(k for k in candidates if (R/'downloads'/(k+'.gguf')).exists()))
    assert verified==set(candidates)
    return integrity,nominated,stats,devices

def report():
    full,mod,cls=results()
    details(full)
    selection=get('model_comparison/modes_selection.json')
    paths=selection['paths']
    s,nom,storage,hardware=active_metrics(paths)
    assert s['expected_verdict']=='保留 V4.1' and not nom['qualified']
    selected=paths[-1]
    b=full['B']
    faster=min((k for k in full if k>='C'),key=lambda k:full[k]['first']['wall']['mean'])
    winners=[k for k,x in mod.items() if x['test']['semantic_success']>=.99 and x['test']['hit']>=.8]
    assert not winners
    summary=dict(created=datetime.now().astimezone().isoformat(timespec='seconds'),id=R.name,
        conclusion=s['expected_verdict'],scope=s['scope'],control_execution=False,
        rationale="No alternative meets both the accepted accuracy and effective hit-rate minima.",
        fastest_alternative=faster,complete_scene=full,module=mod,jev=cls,selection=nom,mode_selection=selection,regression=s,storage=storage,
        description_comparison=get('semantic_slots/description/paired-schema.json'),
        description_follow_up=get('semantic_slots/description/4b-scenes/summary.json')['metrics'],
        gpu=hardware,models=get('weights.json'),base=(R/'backup/head').read_text().strip(),
        visual_pair_breakdown=get('regression/modes/pair_details.json')['summary'],
        quote_audit=get('semantic_slots/quote_audit.json')['summary'])
    save(R/'report.json',summary)
    quick=full[faster]
    lines=['# Brain V4.4 · 机器人任务规划对比',
        '**保留 V4.1 和现有 27B。** 七个候选中，没有一条能同时做到快速受理正确率至少 99%、简单任务有效命中率至少 80%。测试只在隔离实例进行，所有命令止于生成与核对。',
        f"**最值得继续测的是 {faster} {LABELS[faster]}。** 整组平均 {num(quick['first']['wall']['mean'])} 秒，较 V4.1 的 {num(b['first']['wall']['mean'])} 秒节省 {pct(quick['paired']['mean_reduction'])}。两边都通过的相同组节省 {pct(quick['paired']['success_reduction'])}。但完整场景只通过 {quick['answer_adjusted']}/180，基线为 {b['answer_adjusted']}/180。该耗时已包含回退，不含机械臂执行。",
        '**保留现有 JEV，暂不额外部署 4B、9B 或 Gemma。** 五分类拦住了过多简单任务，取消分类又增加了错误放行。小模型在 GPU 上单独填参更快，但加上回退和同机部署成本，三款模型的完整流程都没有达到节时 30% 的目标。',
        '**现版也有需要修的错误。** 第 100 组要求关闭第二层抽屉，V4.1 选了第一层，D 和 E 选对了第二层。建议在保留分类和授权检查的前提下，优先验证 27B 的 P6 角色、层号和单位字段。耗时方面，可以对相同资产版本复用已核验的摘要，并在版本变动后重新核验。',
        '[Excel 对照](results.xlsx) · [逐条查看](review.html) · [数据汇总](report.json) · [分支图 SVG](architecture.svg) · [分支图 PNG](architecture.png)',
        '## 完整场景的首测结果',
        first_table(full),
        '整组按所有轮次及查询内容都正确计分。简单快速且正确要求走快速路径、无额外回退且最终任务参数正确。九条路径共 1,620 组首测，加上各自 17 组两次复测，共记录 2,322 轮。原 V4 因首次缺少历史持物证据而作废的 6 次记录已另存，用受验证的历史状态重跑，没有用二次结果替换模型自身的失误。',
        f"按预先固定的命令差异、复核准确率、误收成本及耗时排序，C 在候选中排第一。B 和 C 在视觉模式均使用相同的 27B 路径，两者只在纯仿真的直接路由上不同。为避免重复测试，三模式使用有不同视觉路径的最高顺位候选 {selected} {LABELS[selected]}。[选择依据](model_comparison/modes_selection.json)。其入选目的仅为对照，未获准上线。",
        '[场景分组、历史手臂差异、时延区间及回退分析](full_scene/service.md) · [候选排序](model_comparison/shortlist.json)',
        '## 首轮 JEV 的收益和损失',
        modules(mod),
        f"520 条中 296 条为单 Task 正例。JEV 五分类在现有门槛下能够给出正确具体 Task 的有 {cls['pre_authorization_hit']} 条，加上动作授权后为 {cls['hit']} 条。因此即便后续参数始终正确，这一路的有效命中上限也只有 {pct(cls['hit']/296)}。降低门槛时还必须核查被错误简化的复杂任务。当前保留 V4.1 的二分类和完整规划中的四分类。",
        'D 和 E 使用同一模型和 P6。D 的 145 个快速受理全部答对，E 的 265 个正确受理覆盖 89.5% 的简单任务，但授权后仍有 6 条错误放行。盲测包括 100 条历史表达和一份 100 条网页表达子集，两者重叠 27 条，合计 173 条不同的历史输入。误收指通过该层的错误规划，不能视为已执行。',
        '[选择门槛、提示词与语义槽位分析](modules.md) · [各条件下的五分类统计](classification/test-evaluation.json)']
    lines+=desc()+regression(s)
    lines+=['## 显卡、同机部署与清理',
        table('模型|P2 单条均秒|CPU/GPU 耗时比|8 路请求/秒|8 路整卡峰值 GiB',
           [[n,num(t['seconds']),num(t['cpu_ratio']),num(t['throughput_8']),num(t['gpu_peak_8']/1024 if t['gpu_peak_8'] else None)]
            for n,t in hardware['standalone'].items()]),
        '硬件表使用共同的 P2 工作负载。另按各路径实际入选提示词复测单路、4 路和 8 路。取点、动作授权、恢复和完整的服务开销另算。共驻 27B 时 9B 只有 18/33 层在 GPU，P2 单条平均从 0.63 秒增至 3.52 秒。4B 和 Gemma 的已报告层数不变。4B 共驻与 9B 独占的进程监控文件曾重名，缺少这两项的 CPU 与进程常驻内存数据。延迟、GPU 记录和服务日志均独立保存。对这两组已各用 16 个同条件请求补采进程数据，补采结果另列，不改首次数据。',
        '[GPU、吞吐、缓存与固定开销](hardware.md) · [权重版本与哈希](weights.json) · [存储记录](storage_audit.json)',
        f"三份候选权重共 {num(storage['weight_gib'])} GiB。合并下载记录与运行期采样，最低剩余 {num(storage['min_disk_gib'])} GiB。已删除 {len(storage['removed'])} 份候选权重，保留 {len(storage['retained'])} 份，清理时剩余 {num(storage['after_cleanup_gib'])} GiB。已有模型、历史测试和场景均保留。",
        '## 复核范围',
        '全套数据供本机离线复核，部分输入仍引用本机历史文件路径。保留原始请求、首测失败、技术重试和补充对照。开发和独立集不共用规范化原句，独立集含既有语料与相近表达，不能用作未来用户请求的无偏估计。测试没有替换任何运行服务、提交或推送。']
    save_doc(R/'report.md',lines)

if __name__=='__main__':
    if 'planning' in sys.argv:
        details(results(planning_only=True)[0])
    else: report()

