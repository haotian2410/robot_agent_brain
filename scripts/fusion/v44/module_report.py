"""Human-readable analysis of first-pass module experiments. Generates no requests."""
from collections import Counter
from common import R,read,save,input_rows
from metrics44 import ratio,LABELS

def pct(value):
    return '—' if value is None else f'{value:.1%}'
def num(value,k=2):
    return '—' if value is None else f'{value:.{k}f}'
def frac(a,b):
    return f'{a}/{b}'
def table(head,rows):
    header=head.split('|')
    def line(values):
        assert len(values)==len(header)
        return '| '+' | '.join(str(x).replace('|','\\|').replace('\n',' ') for x in values)+' |'
    return '\n'.join([line(header),line(['---']*len(header))]+[line(row)for row in rows])
def save_doc(path,paragraphs):
    path.write_text('\n\n'.join(paragraphs).strip()+'\n')
def generate():
    h=read(R/'model_comparison/summary-CDEFGHI.json')
    m=h['paths'];c=h['classification']['test']
    af=read(R/'parameter_benchmark/selection_analysis.json')
    raw=read(R/'semantic_slots/raw_fields.json')
    diagnostics=read(R/'semantic_slots/diagnosis.json')
    paired=read(R/'semantic_slots/paired.json')
    lang=read(R/'classification/languages.json')
    dev=[z for u in m.values()for z in u['dev'].values()]
    ndev=sum(r['n']for r in dev)
    nstop=sum(r['n']==20 for r in dev)
    nr=sum(z['n']for e in m.values()for z in e['test'].values())
    blind=read(R/'blind_test/accepted_errors.json')
    md=[
       '# 从技能分类到参数填充',
       '**最有效的变化在距离和方向。** 让 27B 分开输出搬运源、静止参照物和带单位的距离后，方向与距离这两项都答对了全部适用样本。但同一份 P6 在 30 条多层支撑面需求上全部选择普通关系。判断“需要看图找点”和模型拿到图后实际选点，须分开看。',
       '## 数据与计数',
       f'开发集共 100 条。D 至 I 的 48 个组合先跑 20 条，{nstop} 个提前结束，其余跑满 100 条，共 {ndev:,} 条基础记录。为比较字段表示，P2、P6、P7 保留完整开发集。C 使用原规划模板。独立集的主比较为 7 × 520 条，连同同条件的字段对照，共 {nr:,} 条。另有 7 × 100 条中英文历史盲测。以上为实验行数。分类复用、真实分类器选错任务后的补调用、技术重试和显卡探测另计。',
       '模块集的 520 条由 260 条中文、260 条英文组成，包含 416 个去空格标点并统一大小写后的表达。296 条可用一个任务技能完成，其余 224 条应该走完整规划。开发集、模块集、历史盲测之间无相同的规范化原句。独立集沿用以往的测试语料，表达类型有重复，结果不等同于任意自然语言的泛化率。',
       '指定任务的 D、F、G、I 先用正确 Task 评估参数，再接原有 JEV 结果。C、E、H 自选任务。分母为简单任务的“命中率”只奖励又快又对的受理，分母为所有快速受理的“正确率”包含不应简化的请求。动作授权另列，尚未进入完整场景。模型主动回退、协议错误与无候选均不会获得命中。',
       '## 首测分数',
    ]
    principal=[];risk=[];historical=[];bystage=[];win=[]
    for p,pack in m.items():
        v=pack['best'];s=pack['test'][v];b=pack['blind'];n=af[p][v]
        principal.append([p+' '+pack['name'],v,frac(s['oracle_correct'],s['simple']),frac(s['correct'],s['accepted']),pct(s['semantic_success']),
                          pct(s['hit']),pct(n['positive_macro_hit']),s['authorized_wrong']])
        risk.append([p,s['wrong'],s['incorrect_parameters'],s['incorrectly_simplified'],s['groups']['编辑布局查询']['wrong'],
                     s['groups']['复杂任务']['authorized_wrong'],s['groups']['编辑布局查询']['authorized_wrong']])
        historical.append([p,frac(b['correct'],b['accepted']),pct(b['semantic_success']),pct(b['hit']),b['wrong'],b['authorized_wrong'],b['relaxed_hits'],b['technical']])
        z=diagnostics[p]['test'][v]['groups']
        bystage.append([p]+[frac(z[str(k)]['oracle'],z[str(k)]['n'])for k in (0,1,2,3,4,5,8)])
        if p!='C':
            arch=read(R/f'model_comparison/{p}.json')
            win.append([p,','.join(k for k,g in pack['dev'].items()if g['n']==20),v,arch['scores'][v][0],*[f"{pack['test'][q]['correct']}/{pack['test'][q]['accepted']}"for q in ('P2','P6','P7')]])
    md.extend([table('链路|模板|独立正确 / 296|正确 / 受理|受理正确率|有效命中率|按表达等权命中|授权后误收',principal),
       '“按表达等权”先在相同原句对应的各对象表上取平均，再对 232 个简单表达取平均。D 的 145 项受理全部正确，只覆盖 296 个简单案例中的 49.0%。F 同样没有误收，但仅答对 50 个。不能据此把它们当成已经达到上线精度要求。',
       table('链路|误收|参数错误|不应简化|跨域误收|授权后复杂误收|授权后跨域误收',risk),
       'C 和 E 各把 20 条编辑、布局或查询指令归为可快速执行，原动作授权检查拦住了这 20 条。E 仍有 6 次把连续操作缩短为一次抓取。具体输出在 [分层诊断](semantic_slots/diagnosis.json)。这里的误收代表模块风险，所有联调均关闭真实下发。',
       '## 哪一步限制了覆盖率',
       table('条件|简单样本|原始 Task 正确|门槛与授权后正确|误放入的复杂任务',
             [[{'all':'全部','zh':'中文','en':'英文'}[k],r['positive'],r['raw_task_hit'],r['post_auth_hit'],r['negative_accepted']] for k,r in lang.items()]),
       '现有 JEV 五分类先选对了 190/296。另有 106 条在模型首选时已经丢失，31 条被分差阈值拦截，2 条被原有授权逻辑拦截。单靠降低门槛，当前分类头仍达不到 80% 命中。3 个误放入者均为搬入关闭机构的指令，后续需要额外开合，不能按普通抓放处理。',
       table('Task 分差|领域分差|简单正确数（授权前）|误入数（授权前）',
             [[f"{g['margin']:.2f}",f"{g['domain']:.2f}",g['any_hit'],g['erroneous']] for g in c['sensitivity_pre_auth'] if g['domain']==.3]),
       '上表在冻结输出上重算阈值，没有用验证集调参。旧授权检查把名词“曲别针”中的“别”与否定指令混淆，改用同义表述时冲突消失。[最小对照](classification/authorization-pairs.json)只作诊断。未改动生产规则。',
       '## P6 和 P7 具体改善了什么',
       table('链路|抓取|抓放|方位与距离|颜色|手臂|机构|视觉单点',bystage),
       '上表为独立单次调用通过协议且整体完全正确的数量。结构化语义片段与原文证据都在同一次请求里生成，Python 只执行格式、单位、实例及状态核验。下面按模型给出的可读原始字段逐项统计，即使整条被校验器拒绝也单列正确字段。',
       table('链路|模板|源和参照物|方向|距离|指定手臂|机构层号|区域层号|需要视觉|普通关系',[
          [p,v]+[frac(c['components'][k]['ok'],c['components'][k]['n'])for k in ('role_pair','direction','distance_m','arm','layer_mechanism','layer_surface','mode_visual','mode_relation')]
          for p,pack in raw.items()for v,c in pack.items()]),
       'D 从 P2 改成 P6 后，源和参照物仍为 110/110，方向从 36/40 到 40/40，距离从 8/16 到 16/16，指定手臂和机构层号原本就准确。P2 有 36 条必需字段正确但整条协议不合格，典型情况是未指定的行程和角度被填为零。P6 明确允许空值，大幅减少这类拒绝。P6 也把 30 个需要视觉选点的请求全部写成普通关系，校验器阻止了不完整方案。',
       'F 的 P7 有 98 条失败于证据无法在原句中找到，96 条在普通关系下多给了视觉描述。G 的 P6 在方向、距离和手臂上表现好，机构层号只有 10/45。视觉需求的识别更好，但同一模型也容易把普通支撑面当成需要选点的目标。',
       table('链路|提前结束的模板|开发集选中|开发分|P2 正确/受理|P6 正确/受理|P7 正确/受理',win),
       '开发分等于正确提议数减去 4 倍错误提议数，负样本也计惩罚。首批 20 条中至少 6 条给出错误提议、至少 8 条协议失败或没有任何正确提议时，非保留模板提前结束。开发集选型与最终验收分离。F 选择 P7 后独立正确从 P6 的 232 降到 57，体现了过度回退。未用测试集更改选中模板。',
       '## 五分类和自主选号',
       table('权重|模板|JEV 正确|直选正确|JEV 授权后误收|直选授权后误收',[
         ['27B' if v['gated']=='D' else 'Gemma',v['prompt'],v[v['gated']]['hit'],v[v['joint']]['hit'],v[v['gated']]['authorized_risk'],v[v['joint']]['authorized_risk']]
         for v in paired['gated_vs_self'].values()]),
       '以 27B 的 P6 为例，去掉首轮分类后正确受理由 145 增到 265，授权后误收从 0 增到 6。给定正确 Task 后模块分数相同，输入合同不同，D 只允许指定技能或回退，E 在四个技能和回退之间选择。结果支持保留区分独立任务和复杂任务的能力。现有五分类不适合作为简单任务的唯一入口。',
       '## 历史盲测',
       table('链路|正确 / 受理|受理正确率|有效命中率|误收|授权后误收|允许任选时正确数|技术错误',historical),
       '共 51 条中文和 49 条英文，33 条简单任务，67 条需要消歧、上下文、其他能力或多个任务。历史集包含手工和批量录入。严格标注要求具体实例可唯一绑定，另用 4 个有多个合理选项的请求提供敏感性对照。严格结果保留。第 016 号的场景有两个名称大小写不同的苹果，已在盲测推理前修正标注并留存[更正记录](inputs/annotation_review.json)。',
       '典型问题包括“Pick up the apple on the left.”选错编号，以及把“抓起苹果并返回初始位置”缩减成抓取。详见[误收原句与对象编号](blind_test/accepted_errors.json)。'
    ])
    extra=[]
    for p,u in m.items():
        f=R/f"blind_test/web_only/{p}-{u['best']}/report.json"
        if not f.is_file():continue
        a=read(f)
        extra.append([p,a['positive'],frac(a['hits'],a['accepted']),a['wrong'],a['post_auth_wrong'],a['extra_risk'],a['extra_risk_passed_auth']])
    if len(extra)==7:
        md.extend(['## 单独核对 Web 输入',
                   '按历史 Web 客户端请求的 UUID 特征筛选。沿用上表中的 27 条，另加入 73 条未用于开发的独立输入。新增部分均应进入完整规划，偏重干扰排查。此表不能和上一表相加，也不能用来估计日常问题频率。',
                   'D 在模块集的 145 个快速回答全部正确，但在这批网页文本中仍有两条不应直接受理的指令。W1924 和 W1925 都涉及向机构内部放置。归档现场的 8 号目标仅有 Transform、MetadataRef 和 Semantic，给参数模型的对象表缺少可确认的开合状态。因此这两条按冻结规则应转完整规划。它们说明了输入证据不足，不能由此断言现场柜门原来一定关闭。',
                   'E 还把“抓起苹果并返回初始位置”缩成了 PickUp，遗漏回位。操作内容本身可以被授权，完整目标仍然可能缺失。',
                   table('链路|简单指令|正确/受理|误收|授权后误收|新增 73 条误收|新增授权后误收',extra)])
    md.extend(['## 复核入口',
       '[字段原始结果](semantic_slots/raw_fields.json)给出每项正确、错误、缺失及整条被拒的数量。[提示词比较](semantic_slots/paired.json)记录同一案例在两种方案里改善和退化的次数。[逐条抓放对照](semantic_slots/pick_and_place.html)提供原句、模型输出和校验诊断。模块证据使用零起点的序号，完整场景使用一起点的组号。'])
    save_doc(R/'modules.md',md)
    return dict(screen=ndev,stopped=nstop,module_with_ablation=nr,web_only=len(extra))
if __name__=='__main__':print(generate())

