"""GPU throughput, CPU comparisons and service costs. Missing samples are never imputed."""
import re,sys
from common import R,save,read
from module_report import num,table,save_doc
from paired44 import timing
from profile44 import summarize

TAGS={'27b':'27B','Qwen3.5-4B':'4B','Qwen3.5-9B':'9B','gemma-4-E4B-it':'Gemma'}
def get(x,k,stat='mean'):return (x.get(k)or {}).get(stat)
def val(x,k='latency',stat='mean',d=2):return num(get(x,k,stat),d)
def layer(service):
    return next((m[1] for line in service.get('layers') or [] if(m:=re.search(r'offloaded (\d+/\d+)',line))),None)
def run(complete=True):
    root=R/'gpu_performance'
    a=summarize()
    probes=[];production=[];capacity=[];cpu=[];selected=[];mixed=[];data={}
    for name,model in a['models'].items():
        tag=TAGS[name]
        probe=model["probe"]
        probes.append([tag,*[num(probe["levels"][k]["protocol_rps"])for k in ['1','4','8','16']],probe['preferred']])
        levels=model['formal']['levels']
        for k in ['1','4','8']:
            z=levels[k]
            production.append([tag,k,f"{z['good']}/{z['n']}",val(z),val(z,'latency','p95'),num(z["protocol_rps"]),
                 val(z,'predicted_per_second',d=1),num(z["mean_gpu_pct"],1),num(z['peak_gpu_mib']/1024 if z['peak_gpu_mib'] else None,2)])
        s=levels['1']
        capacity.append([tag,num(model['probe']['first']['seconds']),num(model['formal']['first']['seconds']),
                         *[val(s,f,d=1) for f in ('input_tokens','prompt_n','cache_n','predicted_n','prompt_ms','predicted_ms')]])
        if "matched" in model:
            mc=model['matched'];x=model['cpu']['levels']['1']
            cpu.append([tag,val(x),val(s),num(mc['cpu_over_gpu'],1)+'×',f"{x['good']}/{x['n']}",f"{s['good']}/{s['n']}"])
        data[name]=dict(concurrency=probe['preferred'],seconds=get(s,'latency'),cpu_ratio=(model.get("matched")or{}).get('cpu_over_gpu'),
                 input=get(s,'input_tokens'),output=get(s,'predicted_n'),throughput_8=levels['8']['protocol_rps'],
                 gpu_peak_8=levels['8']['peak_gpu_mib'],gpu_pct_8=levels['8']['mean_gpu_pct'])
    if complete:assert len(cpu)==3
    lines=['# 显卡部署与规划耗时','测试机使用一张 RTX 4090 D。27B 用原有 UD-Q4_K_M，三个候选使用 Q8_0。采样温度为 0，关闭思考，复用连接。所有时延均按请求实际耗时统计。详情见 [GPU 原始摘要](gpu_performance/summary.json)。',
        '## 并发选择','在同一批 16 个 P2 参数请求上预试，按每秒通过 JSON 协议的请求数选择。每一档都要先正常结束。语义正确率另计。最终并发测试采用总上下文 32,768，16 个共享槽位。C 使用较长的原提示词，限制到 8 个并发。',
        table('服务|1 路|4 路|8 路|16 路|选用',probes),'## 独占显卡的同提示词对照',
        '每档独立进行 3 轮共 48 条。平均值和 P95 包含无效协议请求。峰值为整卡采样值，包含其他系统活动。生成速度是服务端逐请求每秒生成 token 的均值，批量吞吐按成功数除以总批次时间。',
        table('模型|并发|协议通过|均值 s|P95 s|协议通过/秒|生成 token/s|GPU %|峰值 GiB',production),
        '探测首条和正式前首条均在服务就绪后发出，不含模型加载。27B 在探测前已有配置试跑。输入与缓存数来自服务端的不同字段，不用相减估算。',
        table('模型|探测首条 s|正式前首条 s|输入 token|计算 token|缓存 token|输出 token|输入 ms|生成 ms',capacity)]
    if cpu:
        lines+=['## 同一个模型从 CPU 切换到 GPU','固定 6 个生成线程、8 个批处理线程。两端按 P2 同一组 16 个请求、同量化、相同上下文和 3 次单并发测量。速度比按 CPU 平均耗时除以 GPU 平均耗时计算。',
                table('模型|CPU 秒|GPU 秒|速度比|CPU 协议|GPU 协议',cpu)]
    for p in 'CDEFGHI':
        f=root/f"selected/{p}/summary.json"
        if not f.exists() and not complete:continue
        s=read(f)
        for k,z in s['levels'].items():
            assert z['n']==48
            selected.append([p+' '+s['v'],k,f"{z['correct']}/48",f"{z['consistency']}/16",val(z),val(z,'latency','p95'),
                            num(z['rps']),num(z['good_rps']),val(z,'cache_n',d=0),val(z,'predicted_n',d=1)])
    if selected:
        lines+=['## 各自入选模板的吞吐量','从 520 条中预先固定 16 条中英文正例，按 8 个方向各 2 条平衡选取。分三轮改变并发顺序。指定 Task 的链路拿到正确的 Task，省略 JEV。该表测量模型推理和参数解码，不包含上下文管理、场景验证及回退。三次一致只检查参数或回退结果，答错三次也可能一致。',
                table('链路|并发|完全正确|三次一致|均值 s|P95 s|全部/秒|正确/秒|缓存 token|输出 token',selected)]
    sessions={}
    for row in a['sessions']:
        if not row['label'].startswith("full-") or row.get("exit_code")!=0:continue
        code=row['label'][5:]
        if code not in sessions or row['duration']>sessions[code]['duration']:sessions[code]=row
    meta={}
    for p,row in sorted(sessions.items()):
        big=row['services']['18127']
        side=row['services'].get('18112',{})
        actual=layer(side)
        meta[p]=dict(layers=layer(big),second=actual,utilization=row['mean_gpu_pct'],peak=row['peak_gpu_mib'],source=row['source'])
        mixed.append([p,layer(big) or '未采集',actual or '—',num(row['mean_gpu_pct'],1),num(row['peak_gpu_mib']/1024),num(row['mean_power'],0),
            num(big["mean_cpu_pct"],1),num(side.get('mean_cpu_pct'),1),num(big["rss_mib"]/1024),num(side.get('rss_mib')/1024 if side.get('rss_mib') else None)])
    if mixed:
        lines+=['## 实际部署时的设备分配','九条链路按组串行，每条保留 27B 处理复杂请求。F、G、H、I 增加一个共驻辅助服务，自动匹配剩余显存。GPU 层数由加载日志读取。RSS 是服务进程常驻内存，包含映射文件的驻留页。CPU 百分比按进程计算，100% 约等于一个逻辑核。表格列出每组最长的完整服务采样，逐段日志全部保留。',
            table('链路|27B GPU 层|候选 GPU 层|GPU %|峰值 GiB|功耗 W|27B CPU %|候选 CPU %|27B RSS GiB|候选 RSS GiB',mixed)]
    paired=R/'full_scene/paired.json'
    if paired.exists() and complete:
        stats=read(paired)['by_path']
        rows=[]
        for p,d in stats.items():
            x=d['latency']['simple']
            rows.append([p,val(x['all'],'live'),val(x['all'],'models'),val(x['all'],'gap'),
                         x['direct']['n'],val(x["direct"],'live'),val(x["direct"],'gap'),x['fallback']['n'],val(x['fallback'],'live'),val(x['regular'],'live')])
        lines+=['## 40 组简单任务的端到端时间',
                '以 Brain 开始处理已入库请求为起点，至计划、澄清或错误入库为止。模型日志含分类器和重试。差额使用总时间减去模型日志，包含资产、验证、编译和存储等开销。快速受理和回退是不同样本子集。仅看快速受理的均值会高估收益。',
                table('链路|总秒|模型秒|差额秒|直达数|直达秒|直达差额|回退数|回退总秒|常规秒',rows)]
        sms=[]
        for p in "FGHI":
            x=read(root/f"selected/{p}/summary.json")["levels"]["1"]
            u=read(R/'full_scene/service_time.json')[p]['all']['stages'].get("task_parameters",{})
            sms.append([p,meta[p]['second'] or '未采集',val(x),u.get('n',0),val(u,'elapsed'),val(u,'elapsed','p95'),
                        val(x,"predicted_n"),val(u,'generation')])
        lines+=['下表比较独占与共驻时的参数阶段。独占用固定正例，共驻用各自实际进入填参的请求。两批的指令、输出长度和服务配置有差别，不能将全部差异归因于 CPU 卸载。',
             table('链路|共驻 GPU 层|独占均值 s|共驻调用数|共驻均值 s|共驻 P95 s|独占输出|共驻输出',sms)]
    if complete or (root/'matched.json').exists():
        matched=read(root/'matched.json')
        layers=[]
        for tag,row in matched['models'].items():
            x=row['dedicated'];y=row['shared']
            layers.append([TAGS[tag],x['layers'],y['layers'],val(x),val(y),num(row['ratio'])+'×',
                num(x['cpu_pct'],0),num(y['cpu_pct'],0),f"{row['raw_matched']}/48",val(row,'exact_seconds')])
        lines+=['## 同一批请求中的共驻开销',
            '固定相同的 16 条 P2 输入和顺序，单并发、上下文 4,096、各跑三轮。共驻时 27B 占用显存但不参与推理，候选按剩余显存自动分配层数。独占时只加载候选模型。两侧采用反向模型顺序。末列仅统计输出文本完全相同的配对，用共驻耗时减独占耗时。正数表示共驻耗时增加。',
            table('模型|独占 GPU 层|共驻 GPU 层|独占秒|共驻秒|耗时比|独占 CPU %|共驻 CPU %|相同输出|同输出增量 s',layers)]
        lines+=['4B 共驻、9B 独占两次的进程监控文件在按小数点截取文件名时发生重名。对这两次已根据独立服务日志、GPU 采样时间和校验过的输入恢复实际卸载层数，保留原始延迟和显存曲线。进程级 CPU 使用率和常驻内存缺失，用横线标记。监控器已修复。层数按 llama.cpp 日志记录，模型额外的 CPU 映射区不计入层数。','[共驻逐模型证据](gpu_performance/matched.json)']
    extra=root/'supplemental_monitoring.json'
    telemetry=read(extra)['records'] if extra.exists() else []
    if telemetry:
        lines+=['## 进程监控补采',
                '只对缺失的两个条件按完全相同的层数和首轮 16 个输入单独采样。数值独立呈现，未追加到主实验的时延或准确率统计。CPU 按一个逻辑核心为 100%，常驻内存按进程峰值。',
                table('模型|条件|请求数|GPU 层|进程 CPU %|进程常驻 GiB',[[q['model'],'独占' if q['mode']=='dedicated' else '共驻',q['n'],q['gpu_layers'],num(q['cpu_pct'],1),num(q['rss_mib']/1024)] for q in telemetry]),
                '[补采的进程监控证据](gpu_performance/supplemental_monitoring.json)']
    cost=timing()
    if cost:
        sample=cost["B-064"]
        lines+=['## 固定资产开销来自哪里',
            '以相同场景、逐字段比对的请求和原始模型回答，在独立数据库重放。D 的五分类追踪只保存决策，重放前另取一次同模型同输入的文本向量。每条进行三次计时，另做一次带函数跟踪的诊断，逐次断言最终命令、状态和场景摘要与原始测试一致。保留所有目录校验。下表的重放结果只解释服务耗时，不计入任何模型准确率或正式延迟。',
            table('请求|正式总秒|模型秒|差额秒|离线重放秒|其中摘要秒|其余秒|完整读取次数/3轮',
                [[f"[{k}]({x['proof']})",num(x["live"]),num(x["live_model"]),num(x['gap']),val(x,'replay'),val(x,'verification'),val(x,'other'),x['full_reads']] for k,x in cost.items()]),
            f'B-064 的单次完整验证遍历 {sample["files"]:,} 份文件，读入 {sample["bytes"]/2**30:.2f} GiB。读入字节包括操作系统页缓存命中，不代表物理磁盘读量。pipeline.py 的 _refresh_understanding_catalog 会在任务理解前刷新目录。adapters/final_models_library.py 的 _verified_tree 只能在单个任务内复用校验，跨请求重新扫描。',
            '抓取记号笔这一条从 B 的 4.11 秒缩短至 D 的 1.27 秒，模型日志省下 1.03 秒，日志外差额省下 1.81 秒。D 在第 94 组回退后又需要完整验证，实际用了 7.63 秒。单凭模型首 token 或生成速度不能解释这些差异。',
            '建议另做一次资产版本管理实验。每次发布生成经过校验的只读目录快照，任务绑定到确定的版本，发生变更时重新验证。保留文件变更、快照切换和中途修改的检测。该优化尚未接入，本报告没有从实测时间里扣除预计收益。']
    if complete:assert len(meta)==9 and len(selected)==21
    save_doc(R/('hardware.md' if complete else 'tools/qa/hardware.md'),lines)
    data=dict(standalone=data,devices=meta,catalog=cost,supplemental_monitoring=telemetry)
    if complete:save(root/'deployment.json',data)
    return data
if __name__=='__main__':run('preview' not in sys.argv)

