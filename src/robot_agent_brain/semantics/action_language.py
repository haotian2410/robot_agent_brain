"""Shared action language for communication policy and CPU router hints.

This module sees plain user clauses only. No asset lookup, controller state,
provider configuration or task parsing belongs here.
"""
import re


# A bilingual action glossary, independent of objects, OLS, and sample labels.
# It is supplied to the arbiter with the original text so it can disambiguate
# polysemy, quotations, negation and questions involving action verbs.
_EVENTS = {
    "Q": (
        r"查询|查一?下|告诉|列出|数一数|数数|多[少远长宽高大深重]|相距|是不是|还是|在不在|(?<![这那])几[个只根种件把颗台份瓶支]|哪些|什么|有没|是否|哪个|哪里|哪儿|哪边|在哪|谁|吗|几何(?!体|图|形)|数量"
        r"|查看|[?？]|\b(how|what|when|where|which|whose|list|count|show me|tell me|is|are|did|does|was|do we|have we"
        r"|check)\b"
        r"|^(?:has|was|were|would that|how many|how much)\b|[了过]没|是[否不]|有没有|能告诉|对吗"
        r"|哪一?(?:种|个|款|型号|台|只|块|层|类|组|边|把|支|扇|步|根|件|条)|(?<![这那])几[排组列行层]|列一?下|显示|清单|\bwhat(?:'s|’s)\b"
        r"|看下|看一看|报一?下|几样|(?P<status>[开关])没(?P=status)|\b(?:describe|name the|identify|indicate)\b"
        r"|[远近高低大小长短宽窄]不[远近高低大小长短宽窄]|(?:请|帮我)?介绍|相比"
        r"|问一?下|列给|确认(?:一下|是否|有没有|没有|还有)|几[张本粒块厘米升盒罐双]|几毫[米升]|几(?!何)[度倍]"
        r"|哪(?:一?[边侧份半样行部分种套张瓶支条件层本节段颗对位款组批双轮把台块只盒片次步]|些|几|一?[二两三四五六七八九十\d]+[种件只个样把块层张])|多[粗细厚薄近低]|[多几]久"
    ),
    "L": (
        r"排[成列好在开出布齐]|[一二三四五六七八九十两几多0-9]+[行列排]|行列|(?<!转)一圈|阵列|摆[成出个]|布[局置]|形状|图案|轮廓|拼[成出字接一]|拼个|列阵|围成|对齐|分[布组]|交替|等距"
        r"|队[列形]|字[形型母]|[形型]状|\b(arrange|arrangement|align|lined?|row|rows|column|columns|layout|pattern|grid|rearrange"
        r"|group(?= the| by)|form|spell|letter|character|shape|distribute|circle|triangle|square|spiral|stack|pattern"
        r"|space (?:out|the|them|these)|evenly|make (?:a|an) .+ (?:out of|with|of|from)|alternat\w+)\b"
        r"|摆(?:一个|些|得|[成出列满])|均匀|均布|排(?:下|一|个)|拼(?:个|成|出)"
        r"|分(?:到|为|成)?.{0,5}[堆组列排块]|[摆排](?:好|整齐)|拼(?:数|图|[一二三四五六七八九十])|[弧星圆心角方旋环蛇字]形|[一二三四五六七八九十两0-9]堆|\b(?:cluster"
        r"|clusters|quincunx|formation|outline)\b"
        r"|[摆排][成上得齐好满]|放成|重新排|沿.{1,20}(?:摆|排)|\b(?:surround|ring of|stagger|rearrange|arrange)\b"
        r"|排整|[排摆]出|均分|\b(?:lines|patterns|arrangements|forming|draw|trace|depict|outline|spell out|lay out)\b"
        r"|(?:堆|围|连|搭|凑|组|构|拼)(?:起[来來]|成|出)|(?:一|两|几|多|[三四五六七八九十\d]+)[圈层]的?(?:图案|队形|形状)|同心|圆心|均匀间隔|几何形|\b(?:spread"
        r"|array|split .+ into|concentric|rings?|curves?|spacing)\b"
        r"|排到|[排摆]一[条圈排行列]|[叠堆摆]成|叠起|环绕|拼[出成接]|勾勒|排序|横排|竖排|队列|分[成堆组]|[一两三四五六七八九十\d][组摞]|\b(?:realign|regroup|disperse"
        r"|scatter|reorder|group(?=\s+(?!(?:of|in|from|on)\b)))\b"
        r"|\blay\s+[^.;]{1,60}\s+out\b|\b(?:arranging|grouping|spacing|outlining)\b|[排叠拼摆铺][上成好]|[宫网]格"
    ),
    "E": (
        r"编辑|场景[中里]?改|新[增建]|添[加个上些一]|增加|加[入上个一两]|创建|生成|[删移]除|删[掉去]|清空|去掉|去除|替换|换[为成掉]|改[为成变]|颜色|变[成为红黄绿蓝黑白紫长短高矮小大粗细]"
        r"|改[红黄绿蓝黑白紫]|设置为|染|涂|画成|移[动到至]|移(?=[0-9一二两三四五六七八九十几])|挪|平移|缩[小放]|放大|旋转|[顺逆]时针|转[动个半一两向过]|绕|\b(edit\w*|add"
        r"|create|remove|delete|erase|clear|replace|spawn|insert|paint|color|colou?r|recolou?r|resize|rotate|scale"
        r"|shrink|enlarge|smaller|bigger|larger|move|translate|shift|slide|nudge|grow|spin|degrees?|turn|make|change)\b"
        r"|(?:加|添)(?=[了上到过]?\s*(?:[零一二两三四五六七八九十百几俩些多\d]|[个对双副把瓶件支颗]))|放上新"
        r"|[大小长短宽窄高矮](?:一?点|一些|一倍)|调[整小大高低宽短长成]|改色|上色|删[了光]|缩[到成至短窄回]|拉[长伸宽高]|转[零一二两三四五六七八九十百\d]"
        r"|移[走开去回]|插入|[添增加][到在入]|更改|修改|\b(?:translate|displace|reposition|duplicate|rescale)\b"
        r"|转[到为]|拉[大长高宽伸]|更换|复制|克隆|清[掉空除]|移[进出入回上下左右前后半]|[增添加][根件把支块盘条粒颗架本片台辆对组套只张]|再来[一二三两四五六七八九十\d]|比例|大小|尺寸"
        r"|\b(?:swap out|recreate|copy|duplicate|double|triple|reduce|increase|colou?rs)\b"
        r"|给我.{0,6}新|\b(?:generate|resiz\w*|set .+ (?:size|width|length|height|colou?r|scale))\b"
        r"|调为|设置|改[大短高长粗细浅深]|调整为|\bset .+ (?:to|at)\b|刷[成上]|隐藏|\b(?:hide|unhide)\b"
        r"|复原|恢复(?:到|为|成)|重置|还原|[压拉][扁直]|伸缩|\b(?:stretch|compress|reset|restore|lengthen|shorten|widen|narrow)\b"
        r"|[上下前后左右东西南北]移(?!动)|移(?=\s*[-+]?(?:\d|[一两三四五六七八九十]))|转正|改小"
        r"|[全都]删|删(?=[吧掉光了完，。？！\s]|$)|转\s*[+-]?\d+(?:\.\d+)?\s*(?:度|°)|上(?:个|一层|点)[^，。；]{0,6}色"
    ),
    "R": (
        r"机械[臂手]|机器人|[左右双]臂|[抓拿拾夹提取捡搬倒拧推拉递扔松]|按[下压动]|放[在到入进下到于回开上置]|[开关][上闭启门]|[打拉推]开|递给|交接|交给|收拾|回家|归位|\b(robot|arm"
        r"|arms|grasp|grab|pick|pickup|take|hold|put|place|lift|grip|drop|release|open|close|shut|pull|push|press|pour"
        r"|hand|pass|give|carry|retrieve|transfer|fetch|deliver|bring|home|empty|tilt|return)\b"
        r"|[开关](?:一下|一[开关]|掉|好|柜|抽屉)|摆到"
        r"|[左右双]手|[收整清]理|收纳|移交|抬[起高]|返回原位|\b(?:clean up|tidy|sort|stow|organize|raise|lower|push|lift|release|drag"
        r"|unlatch|shut|unload)\b"
        r"|[搁留收摆][至到进在入下]|[揭合盖][上开住]|[夹放]紧|夹爪|\b(?:set (?:it |them |the \w+ )?down|leave|holding|gripper|pick up"
        r"|set .+ (?:on|in|at|by))\b"
        r"|按一?下|旋[开紧]|\b(?:screw|unscrew|unlock|lock|fasten|unfasten|squeeze|twist)\b"
        r"|装[入进到]|装起来|收好|\b(?:store|pack|load|unpack|collect|get|grip|deposit)\b"
        r"|[送端捧塞插丢扔放][入进到至给]|[开关][到至一紧]|[提端捧拎]起|分[给装发]|分送"
        r"|(?:把|将|选)[^，。！？；,;!?]{1,32}(?<![存摆播开缩排释])放(?!(?:大|小|置区|成))(?=[\u4e00-\u9fff])"
        r"|按(?:住|动|压|[一两二三四五六七八九十\d]次)|(?:向|朝|往)?下按|接[过住]|拎[着走]|合紧"
        r"|[握捏攥抱托][住紧起着]|[开关合](?:起来|严|着|好了)|盖[回在到]|掀开|\b(?:clasp|uncover|grip|pinch|unseal)\b"
    ),
}
_ACTIONS = {key: re.compile(pattern, re.I) for key, pattern in _EVENTS.items()}

# The actor may be explicitly negated or just a spatial anchor. The words
# "arm", "move" and a question mark alone are not evidence of actuation.
_NO_ROBOT = re.compile(
    r"(?:不(?:要|必|许|需要)?|别|无需|禁止)(?:再|让|用|调用|启动|启用|使用|操[作纵]|控制|移动|动用|通过)*"
    r"(?:左右|左|右|双|单)?(?:机械臂|机械手|手臂|机器人|夹爪)|"
    r"\b(?:without|no|do not|don't|never|avoid|not using)\s+"
    r"(?:(?:mov(?:e|ing)|us(?:e|ing)|actuat(?:e|ing)|involv(?:e|ing)|the|either|any|a|left|right|robotic)\s+)*"
    r"(?:arm|arms|robot|gripper)\b", re.I)
_NO_EDIT = re.compile(
    r"(?:不用|不许|不要|别|无需)(?:直接)?编辑(?:场景)?|"
    r"\b(?:without editing|do not edit|don't edit|no editing)(?: the scene)?\b", re.I)
_ACTOR = re.compile(
    r"(?:(?:用|让|使|由|操纵|控制|指挥|通过)(?:左|右|双|单|两只)?(?:机械臂|机械手|手臂|机器人|夹爪|臂|手))|"
    r"(?:机械臂|[左右双]臂|机器人)(?:把|将|帮|请|去|执行|移动|挪|旋转)|"
    r"\b(?:use|with|using|have|via|let|make)\s+(?:(?:the|a|both|left|right|robotic|mechanical)\s+)*"
    r"(?:robot|arm|arms|gripper)\b|\b(?:robot(?:ic)?\s+)?arms?\s+to\s+(?:move|shift|pick|grab|lift|open|close|return)\b", re.I)
_INQUIRY = re.compile(
    r"什么|谁|多少|有哪些|是否|是不是|还是|有没|[了着过](?:吗|没)|查询|列出|查一?下|数数|哪里|在哪|"
    r"哪一?(?:种|款|型号|台|只|块|层|类|组|把|支|扇|步|边)|(?<![这那])几[个只根种件把颗台份瓶支排组列行层样]|"
    r"^\s*(?:has|have|had|is|are|was|were|did|does|do we|where|why|when|how)\b|"
    r"\b(?:what|which|how many|list|tell me|check|count)\b", re.I)
_REQUEST = re.compile(
    r"(?:能不能|可不可以|能否|可以|能帮|麻烦|帮忙|请帮忙)|^(?:你|请问你)?能在|(?:好吗|好不好|行不行|可以吗)[？?。!！ ]*$|"
    r"^\s*(?:can|could|would|will)\s+you\s+(?!(?:please\s+)?(?:tell|show|check|count|list|see|find|explain)\b)", re.I)
# Existential questions can contain a modal and a verb in the *object*
# description. The modal in "any items I can lift?" is not a request.
_INVENTORY_QUESTION = re.compile(
    r"^(?!.*(?:请帮|帮我|能帮|请把|麻烦))(?:[^，,。!?！？；;]{0,28}?(?<![所拥具])(?:还有|有没有|有没|有))"
    r"[^，,。!?！？；;]{1,64}(?:吗|么|没有|没|[？?])[呢呀啊吧？?。！! ]*$|"
    r"^(?:is|are|was|were)\s+there\b|^(?:do we|do you)\s+have\b", re.I)
_REFERENCE_LAYOUT = re.compile(
    r"(?:已经|刚刚?|原先|原来|刚才|上次|之前|先前)(?:[排摆放]好|摆成|排成|组成|对齐|拼好)的(?:第.{1,3}|那一?|这)?[排列行堆摞组]|"
    r"\bto\s+(?:the|that|this)\s+(?:existing\s+)?(?:first|last|previous|second|third)\s+(?:row|line|column|group|grid)\b|"
    r"(?:[前后左右这那该]一?[排列行摞堆组]|第.{1,3}[排列行摞堆组])(?:的|最|中|里)|"
    r"\b(?:in|by|near|from|behind|beside|of|on)\s+(?:the|that|this|our)\s+"
    r"(?:(?:first|last|front|back|left|right|leftmost|rightmost|top|middle|bottom|second|third|previous|existing)\s+)?"
    r"(?:row|line|column|grid|circle|pattern)\b", re.I)

# A device is often merely the reference of a location, a noun to query or
# an attribute. Preserve the full text for classification but do not promote
# such nouns, attributive adjectives or modifiers into motion evidence.
_NOUN_USE = re.compile(
    r"夹爪|夹具|夹子|把手|(?:拉[长大宽高伸])|机械[手臂]|机器人|"
    r"缩放|播放|存放区|收纳[盒箱柜区]|"
    r"\b(?:robot(?:ic)?|arms?|gripper|hands?)\b(?!\s+(?:over|off|back|me|it|them)\b)", re.I)
_ATTRIBUTE_USE = re.compile(
    r"(?:[大小长短宽窄高矮](?:一?点|一些)|倒着|倒立|倒置|横放|竖放)(?=的)|"
    r"\b(?:the|an?|this|that|these|those|any|each|my|your|our|another|both)\s+(?:empty|clear|open|closed|shut|larger|smaller|bigger)\b"
    r"(?=\s+\w+)", re.I)
_MODIFIER_LAYOUT = re.compile(
    r"(?:[排摆拼分]好|排[成列]|摆成|拼成|围成|对齐[好过]?|分组[好过]?)[^，。！？；,;]{0,12}的(?=[^，。！？；,;])|"
    r"(?:[弧星圆心角方环字]形|[形型]状|图案)的(?=[^，。！？；,;])|"
    r"\b(?:pull|finger|retaining|key)\s+ring\b|\b(?:square|(?:triangle|star|circle|letter|ring)[- ]shaped)\s+"
    r"(?!(?:of|in|on|around|next|under|above|between|facing|at|with|along|across|without|and|to|by)\b)"
    r"(?=[a-z]+\b)|"
    r"\b(?:arranged|lined|placed|grouped)(?:\s+up)?\s+(?:in|into|as)\s+"
    r"(?:(?:a|the|two|one|single)\s+)?(?:rows?|lines?|columns?|grids?|circles?)\b|"
    r"\b(?:off|from|of|near|by|behind|beside|on|in front of|opposite)\s+(?:the|that|this|a)\s+stack\b", re.I)
_DESCRIBED_CHANGE = re.compile(
    r"绕开|(?:刚刚?|刚才|先前|原来)(?:被)?(?:变|涂|染|改|换|添加|生成|删除|移[动到往进至走回]|挪|缩放|旋转)[^，。！？；,;]{0,10}的")
_EDIT_PREDICATE = re.compile(
    r"缩放|删除|删了|删掉|移除|涂成|上色|更改|改色|增添|"
    r"\bgive\b.{1,64}\b(?:quarter|half|full|degree|clockwise|counterclockwise)[-\s]+turn\b|"
    r"\b(?:give .+ (?:colou?r|size|width|height)|paint|resize|recolou?r|scale|rotate|shrink|generate|add|remove|delete)\b",
    re.I)
_COUNT_CLASSIFIER = re.compile(r"几[个只根种件把颗台份瓶支排组列行层样张本粒块盒罐双]")
_REPORT_ONLY = re.compile(
    r"^\s*(?:请|麻烦|帮我|给我|能否|再|先|只需|只要)*(?:报告|汇报|描述|解释|告诉我|复述)(?:一下|下|给我|这|那|.{0,64}的(?:结果|状态|位置|数量|原因|过程))|"
    r"(?:为什么|为何|怎么(?:回事|没|会|还|又|才)|因为什么|哪(?:一?[侧半边]|几|瓶|款|层)|[哪什]种原因|什么原因|怎么了)|"
    r"(?:数量|件数|颜色|名称|结果|位置|状态|距离|高度|顺序|编号)(?:给我)?(?:报|念|说|讲|读|列)(?:一?下|一遍|出来)|"
    r"(?:数一?(?:下|数)|清点|统计|盘点|查查|核实|说明一下|解释一?下|能否说明|汇报下|^\s*(?:请|帮|给)我?看一?下)|"
    r"(?:开|关|拿|抓|放|拉|推|执行|完成|成功|失败|操作|到位|搞定|弄好|做完|结束|停下|开始)(?:了|过)?(?:没(?:有)?|了吗)[啊呀呢？? \t。!！]*$|"
    r"^(?:can (?:you|we)|could you|would you|will you|please)?\s*(?:please )?"
    r"(?:(?:tell|show)\s+(?:me|us)\s+)?(?:confirm whether|explain|report|describe|why)\b|"
    r"(?:想|需要|只要|能否|能不能|可以|希望)(?:要|先)?(?:知道|了解|查清|弄清|看清)|"
    r"(?:仅|只)(?:是|需|需要|要|用)?(?:告诉|回答|汇报|查询|查看|确认|报告|描述|说)|"
    r"\b(?:(?:want|need|like) to (?:know|find out|see if)|(?:just|only) asking|(?:just|only) "
    r"(?:tell|show|check|answer|report|describe|list|say|explain)|let me know)\b", re.I)
# Asking for a previously measured quantity is not an instruction to repeat
# the action that produced it. Match the requested information as the head,
# not a measurement used as an argument ("pull it the same distance again").
_HISTORICAL_VALUE = re.compile(
    r"^(?:请|麻烦|我|你|帮我|给我|就|只|是|再|能否|能不能)*"
    r"(?:想要|需要|要|问|查|看|确认|报告|报|说|告诉我|想看|显示|提供)(?:一下|下|的|是|给我)*\s*"
    r"(?:刚(?:刚|才)?|之前|上(?:次|一(?:轮|步|次))|先前|原先|最近|前面|已经|目前|当前)"
    r"[^，。；！？\n]{0,48}(?:距离|角度|状态|结果|数量|位置|轨迹|坐标|编号|高度|时长|用时|方向|大小|尺寸|顺序|记录|数据|名称|颜色)"
    r"(?:而已|就好|就行|即可|呢|吗|吧)?[ ？！。，.!?]*$|"
    r"^(?:(?:i\s+)?(?:would like|want|need)|(?:please\s+)?(?:give|show|tell|send)\s+me|report)\s+"
    r"(?!to\b|you\s+to\b)(?=[^.;?!\n]{0,100}\b(?:last|before|previous\w*|earlier|prior|current|already|just now)\b)"
    r"[^.;?!\n]{0,80}\b(?:distance|angle|status|result|count|position|path|coordinates?|id|height|"
    r"duration|time|direction|size|dimensions|history|log|measurements?|number|colou?r|name)\b", re.I)
_NEGATIVE_SCOPE = re.compile(
    r"(?:不(?:要|用|许|必|需要)|无需|(?<![分识区特个差])别(?!的|人)|禁止|"
    r"\b(?:do not|don['’]t|never|without|no need to|avoid|must not|should not)\s+)"
    r"([^，,。.!！;；?？\n]+)", re.I)
_MOTION_STEM = re.compile(
    r"[开关放端碰]|操作|接触|运动|移动|执行|"
    r"\b(?:mov|execut|pick|grab|put|plac|grasp|actuat|run|open|clos|shut|pull|push|lift|transfer|touch|"
    r"operat|carry|hold|drop|bring|pour|manipulat|releas|press|hand)\w*\b", re.I)


_NEGATED_SKILL = re.compile(
    r"\s*(?:(?P<close>关(?:上|闭|回去)?|clos(?:e|ing)|shut(?:ting)?)"
    r"|(?P<open>打开|开启|拉开|open(?:ing)?))"
    r"(?:它|它们|门)?(?:了|吧|啊)?(?:\s+(?:it|them))?\s*", re.I)


def isolated_skill_matches(clause, denied):
    """Corroborate a veto on a raw, unbound step, never create a new step."""
    from .sequence_text import _LEADING_LINK
    verb = _LEADING_LINK.sub("", clause.strip().rstrip(".。！!"), count=1).strip()
    rule = _NEGATED_SKILL.fullmatch(verb.removesuffix("好"))
    if not rule:
        # A target noun may surround the only verb. Never drop an entire
        # compound instruction or a question based on a substring match.
        signals = evidence(verb)
        if (set(signals) != {"R"} or len(signals["R"]) != 1
                or _NEGATIVE_SCOPE.search(verb)):
            return False
        # Apply the same completion-aspect normalization when the noun
        # follows the predicate as when the clause ends in that predicate.
        rule = _NEGATED_SKILL.fullmatch(signals["R"][0].removesuffix("好"))
    return rule is not None and rule.lastgroup == denied


def prohibited_actions(text, *, prior_action=False):
    """Return forbidden operations, or None if the scope is unsafe to narrow.

    Only a standalone veto *following* an affirmative action can be
    represented by removing the corresponding skill from the U protocol.
    An unscoped prohibition or a veto of the only action blocks the route.
    A pending multi-step revision may supply the earlier affirmative
    action structurally. This never authorizes an independent motion.
    """
    forbidden = set()
    # Include the object between a negative and the governing verb. Segment
    # boundaries keep prohibitions from attaching to a later, separate goal.
    for match in _NEGATIVE_SCOPE.finditer(_NO_EDIT.sub(" ", text)):
        span = match.group(1)
        veto = _NEGATED_SKILL.fullmatch(span)
        if veto and (prior_action or _ACTIONS["R"].search(match.string[:match.start()])):
            forbidden.add(veto.lastgroup)
            continue
        if (re.fullmatch(r"\s*(?:松(?:开)?(?:手|夹爪)?|放(?:手|下|开)?|let(?:ting)? go|releas(?:e|ing)(?: it)?)\s*", span, re.I)
                and re.search(r"(?:拿|拾|抓|提|夹|握)(?:起|住|在手[里上中])|\b(?:pick|take|lift|hold|grab|grasp)\b",
                              match.string[:match.start()], re.I)):
            # A grip-retention modifier belongs to its affirmative pickup.
            forbidden.add("release")
            continue
        if _ACTIONS["R"].search(span) or _MOTION_STEM.search(span):
            return None
    return forbidden


_ATTRIBUTE_NOUN = re.compile(
    r"大小|尺寸|颜色|比例|\b(?:scale|size|colou?rs?)\b", re.I)
_PROPERTY_VERB = re.compile(
    r"缩放|放大|缩小|伸缩|改[成为变]|染[成上]|变[成为]|涂|删除|移除|隐藏|复制|删掉|平移|旋转|[换替][掉成换]|"
    r"\b(?:resize|rescale|recolou?r|paint|enlarge|shrink|delete|remove|change|replace|translate|hide|duplicate)\b", re.I)
_ARRANGEMENT_VERB = re.compile(
    r"排列|排[出成列好]|拼[一个出]|[摆拼放组堆叠连挪铺]成|环绕|[两二三四五六七八九十\d](?:[排列行])|组成|分[组成]|均匀|布局|等距|"
    r"[改换变调]成[^。！？；,，]{0,18}(?:横排|竖排|[一二两三四五六七八九十几\d][圈排列行堆组]|[形型])|"
    r"\b(?:arrange|(?:layout|arrangement)\b.{0,60}\b(?:to|into)|"
    r"(?<!as a )(?<!the )(?<!whole )group|align|rearrange|order|form|grid of|rows? of|"
    r"lay out|line up|cluster|distribute|(?:as|into|in)\b.{0,34}\b(?:pattern|grid|rows?|columns?|lines?)|(?:create|recreate|make|add)\b.{1,58}\b(?:layout|pattern|grid|array))\b", re.I)
_INTERROGATIVE = re.compile(
    r"问一下|确认(?:一下|是否|有没有|没有|还有)|列给|[几多](?:毫|厘)?[米升克度倍]|"
    r"(?:哪[个些]|谁|什么|几时|多少)|(?:吗|么|没有|了没)[呢啊吧？?。！! ]*$")
_RELATIVE_QUERY = re.compile(
    r"\b(?:how|who|that|what|where|which)\b.*|\b(?:is|are|was|were)\b", re.I)
_GOAL_VERB = re.compile(
    r"^(?:(?:can|will|could|would|should)\s+you\s+|you\s+(?:can|should|may)\s+|"
    r"i\s+(?:also\s+)?(?:need|want|would like)\s+you\s+to\s+)?"
    r"(?:(?:please|carefully|gently|just|slowly|kindly|now)\s+)*"
    r"(?:put|place|pick|move|shift|translate|nudge|paint|delete|take|grab|add|remove|arrange|open|close|shut|carry|"
    r"rotate|leave|set|keep|bring|pass|release|turn|pull|push|recolor|pour|make|change|line up|"
    r"draw|outline|group|align|resize|lay out|lift|organize|hold|rearrange|create|return|hand|deliver)\b", re.I)

# "Ask me if unclear" qualifies the action. Ignore only this clause for
# lexical hints; the router and domain U still receive the original quote.
_ASK_IF_AMBIGUOUS = re.compile(
    r"[,，;；。]\s*(?:(?:如果|若是?|要是|万一)[^。！？;；]{1,50}(?:问我|让我选|向我确认)|"
    r"(?:if|in case)\b[^.;?!]{0,70}\bask me\b|\bask me (?:first )?(?:if|when)\b)"
    r"[^;；。.!！?？]{0,38}[。.!！?？\s]*$", re.I)
_FREE_CHOICE = re.compile(
    r"[,，;； ]*(?:用|取|选)?(?:多少|几[个件种只把块]|哪[种个样只件一])(?:[个件种只把块]?)"
    r"(?:都行|都可以|你定|不限|随[你意]|由你决定|你决定)[。!！\s]*$")
_OPEN_AMOUNT = re.compile(r"有(多少|几[个只把台件块])(?:就)?(?:用|放|摆|排|取)\1")
# A small, imprecise displacement describes the extent of an action. A
# question about its value, or about a previous movement, is a read.
_EXTENT = re.compile(r"((?:推|拉|提|移|抬|挪|升|降|转|伸|缩)(?:开|起|走|动|进|出|高|低|过来|过去)?)几(?:毫|厘)?[米度]")
_DISTRIBUTION = re.compile(
    r"(?:各(?:自)?|每.{1,5}|分别)[摆排布放](?:到|在|于|至)?[^，,。!?！？；;]{0,15}(?:一角|[一二两三四各每\d]个?角|两侧|一边|一排|一列)|"
    r"(?:分|排|摆|拼)(?:成|为|作|出)?几[行组列排堆]|(?:按|每).{1,12}(?:一组|分组)|"
    r"排[松紧稀密]|[摆排拼放](?:一[条道排列行圈]|(?:一?个|些).{1,14}[形型])|"
    r"(?:交替|交错|错开|相间)(?:着)?[排列摆放]|[围拼组凑搭]成|"
    r"(?:并[排列](?!的)|[排摆铺]开|依次[排列]|[间排列行]距(?:为|是|约|各|不|相|保|留|[一两二三四五六七八九十\d])|呈[^，。！？；]{0,9}[形型状])|"
    r"\b(?:divide|split|separate|sort|organize|organise|put|place|make|partition)\b.{1,60}\b(?:into|in|as)\b.{0,26}"
    r"\b(?:groups|rows|lines|piles|columns|stacks|clusters|sets|pairs|tiers)\b|"
    r"\b(?:order|sort|organize|rank)\b.{1,96}\bby\s+[\w-]+|"
    r"\b(?:put|place|lay|spread|stand|position|organize|sort)\b.{1,100}\b(?:side by side|in parallel|apart|equidistant|at regular intervals|one at each|one per|alternately|spacing)\b|"
    r"\b(?:each|every|per)\b.{0,45}\b(?:group|row|column|pile|cluster) of\b|"
    r"\b(?:group|pile|cluster|stack) of\b.{1,62}\b(?:each|every|per)\b|"
    r"\b(?:add|create|set up|arrange|make|place|form|lay out|put|build|draw|display)\b.{0,90}"
    r"\b(?:(?:in|into|as)\b.{0,25}\b(?:shapes?|patterns?|configurations?)|"
    r"(?:an?|another|the|one|two|three|multiple|several|\d+)\s+(?:\w+[ -]){0,3}(?:semi[- ]?)?"
    r"(?:circles?|arcs?|rings?|triangles?|curves?|crosses|squares?|polygons?|spirals?|diamonds?|zigzags?)"
    r"(?![ -]+(?:shaped|box|dish|container|plate|tray|bowl|basket|cup|jar|lid|pan|bin)\b)|"
    r"(?:word|symbol|number|digit|letter|character|figure|initials?)\b.{1,24}\b(?:out of|from|with|using)|"
    r"(?:triangles|rings|circles|squares|letters|curves|diamonds) (?:out of|from|using|with))\b", re.I)
# Indefinite "a new ..." introduces a member. "the new ..." can select
# an existing member. Retain the distinction even for a placement verb.
_INTRODUCED_OBJECT = re.compile(
    r"\b(?:put|place|set|lay)\s+(?:(?:an?|another|one|two|three|four|some|\d+)\s+)?"
    r"(?:brand[- ]?)?new\s+\w+|(?:摆|放|添|加)(?:上|入|进)?[一二两三四五六七八九十\d]*"
    r"(?:个|件|台|支|只|架|把|些)新(?!增)", re.I)


def _predicate_hints(words, cues):
    """Use the head action for the suggestion. Never rewrite the text sent to the classifier."""
    if ("Q" in cues and _INTERROGATIVE.search(words) and not _REQUEST.search(words)
            and not re.match(r"^(?:请|麻烦)?能(?:帮|把|将|开|关|拿|放|抓|取|移|转|让)", words)):
        return {"Q": cues["Q"]}
    if "Q" in cues and len(cues) > 1 and _GOAL_VERB.match(words) and _RELATIVE_QUERY.search(words):
        cues.pop("Q")
    # "same size" and "by colour" identify things. They need an actual
    # predicate to turn them into a request to edit that property.
    if ("E" in cues and len(cues) > 1 and all(_ATTRIBUTE_NOUN.fullmatch(c) for c in cues["E"])
            and not _EDIT_PREDICATE.search(words)):
        cues.pop("E")
    if (_PROPERTY_VERB.search(words) and "E" in cues and
            not _ARRANGEMENT_VERB.search(words) and not _ACTOR.search(words)):
        cues.pop("L", None)
        cues.pop("R", None)
    if "L" in cues and _ARRANGEMENT_VERB.search(words) and not _ACTOR.search(words):
        cues.pop("E", None)
        cues.pop("R", None)
    if "R" in cues and re.search(r"\bset\b[^.,?!]{1,70}\bdown\b", words, re.I):
        # A support following the phrasal verb "set down" is not a scale edit.
        if all(re.match(r"(?:set\b|scale$)", cue, re.I) for cue in cues.get("E", [])):
            cues.pop("E", None)
    return cues


def evidence(text):
    # Extract evidence from the affirmative action, preserving the verbatim
    # text (including negation and all modifiers) separately for the router.
    text = _FREE_CHOICE.sub("", _ASK_IF_AMBIGUOUS.sub("", text))
    text = _OPEN_AMOUNT.sub("", text)
    if read := _REPORT_ONLY.search(text) or _HISTORICAL_VALUE.match(text.strip()) or _INVENTORY_QUESTION.match(text.strip()):
        return {"Q": [read.group()]}
    no_robot, no_edit = bool(_NO_ROBOT.search(text)), bool(_NO_EDIT.search(text))
    words = _REFERENCE_LAYOUT.sub(" ", _NO_EDIT.sub(" ", _NO_ROBOT.sub(" ", text))).strip(" ，,。.")
    # Use the same glossary for the classifier hints and its downstream
    # contradiction check. Keep explicit agents when they govern an action.
    actions = _ATTRIBUTE_USE.sub(" ", words)
    actions = re.sub(r"(?:移动|平移|旋转|改色|缩放|放大|缩小)(?:了|过)?的", " ", actions)
    # An embedded action qualified by 的 is evidence about the referent,
    # not authority to repeat it. Only suppress the predicate, not the noun
    # or the main command. Keep all of the original words for the model.
    actions = re.sub(r"(?:打开|拉开|关好|关闭|关上|夹住|抓起|拿起|挪开|放入|放下)(?:了|过)?的", " ", actions)
    # "How about doing ..." is a suggestion. Keep ordinary information
    # requests ("How did you ...", "How about the report?") as queries.
    suggestion = re.match(r"^how about (?=(?:arranging|forming|spelling)\b)", words, re.I)
    inquiry = words[suggestion.end():].rstrip(" ?") if suggestion else words
    if (_ACTOR.search(words) or re.match(r"^(?:请|麻烦|帮|把|将|给|往|向)", words)) and not re.search(
            r"[？?]|[过了没]|刚才|之前|上次|(?:应该|需要|至多|最少|目前)|吗|呢|多少|到底|想知道|告诉", words):
        inquiry = _EXTENT.sub(r"\1", inquiry)
    inquiry = re.sub(r"(?<=[，,])\s*(?:材料|颜色|数量|间距|形状|朝向|方向)?还是(?:用|刚才|刚刚|原来|之前|上次|保持|照旧)", " ", inquiry)
    inquiry = re.sub(r"所有(?=没|不)", " ", inquiry)
    probes = {
        "Q": inquiry,
        "R": (actions if _ACTOR.search(words) or re.match(r"^(?:please\s+)?hand\b", words, re.I)
              else _NOUN_USE.sub(" ", actions)),
        "E": _DESCRIBED_CHANGE.sub(" ", actions),
        # An explicit actor alone is not a competing verb. Only strip
        # layout modifiers when there is another actual action predicate.
        "L": _MODIFIER_LAYOUT.sub(" ", words) if (
            _ACTIONS["R"].search(_NOUN_USE.sub(" ", actions)) or _ACTIONS["E"].search(actions)
        ) else words,
    }
    cues = {}
    for key, pattern in _ACTIONS.items():
        probe = probes.get(key, words)
        if key == "L":
            probe = probe.replace("分别", " ")
        hits = list(dict.fromkeys(m.group() for m in pattern.finditer(probe)))
        if hits:
            cues[key] = hits
    if introduced := _INTRODUCED_OBJECT.search(words):
        cues.setdefault("E", []).append(introduced.group())
        cues.pop("R", None)
    if distribution := _DISTRIBUTION.search(probes["L"]):
        cues.setdefault("L", []).append(distribution.group())
        if not _ACTOR.search(words) and not _PROPERTY_VERB.search(words):
            cues.pop("R", None)
            cues.pop("E", None)
    if no_robot and not no_edit:
        cues.pop("R", None)
        cues.setdefault("E", ["直接编辑"])
    elif no_edit and "R" in cues:
        cues.pop("E", None)
    # Decorate phrases according to shared product semantics. Retain multiple
    # readings when the main action itself is ambiguous.
    if "Q" in cues and _GOAL_VERB.match(words):
        # A relative clause after an imperative ("put ... where ...") does
        # not turn the imperative into a question.
        cues.pop("Q")
    cues = _predicate_hints(probes["L"] if "R" in cues else words, cues)
    if "Q" in cues:
        # In Chinese 几 + classifier can be a quantifier in an instruction.
        # Distinguish those noun phrases from actual count questions.
        if ("L" in cues and all(_COUNT_CLASSIFIER.fullmatch(hit) for hit in cues["Q"])
                and not re.search(r"(?<![所现原])有|还剩|多少|是|[?？]|了几", words)
                and re.search(r"^(?:(?:请|麻烦|帮我|能不能|给我|再|先)\s*)*(?:把|将|用|排|分|摆|让|以)", words)):
            cues.pop("Q")
        elif ("L" in cues and all(hit in {"数量", "一下", "列出", "列一下"} for hit in cues["Q"])
                and not _INQUIRY.search(words.replace("排列出", "排列"))):
            cues.pop("Q")
        elif (len(cues) > 1 and all(_COUNT_CLASSIFIER.fullmatch(hit) for hit in cues["Q"])
                and not re.search(r"有|还剩|剩下|多少|数|是|[?？]|了几", words)):
            cues.pop("Q")
        elif _INQUIRY.search(words):
            return {"Q": cues["Q"]}
        elif (_REQUEST.search(words) or re.search(r"^(?:请|麻烦)?能(?:帮|把|将|开|关|拿|放|抓|取|移|转|让)", words)) and len(cues) > 1:
            cues.pop("Q")
    if "E" in cues and "L" in cues and {v.casefold() for v in cues["E"]} <= {"颜色", "color", "colour", "make"}:
        cues.pop("E")
    if "L" in cues and "E" in cues and set(cues["L"]) == {"一圈"} and re.search(r"(旋转|转动|转了?|绕).{0,9}一圈", words):
        cues.pop("L")
    if "L" in cues and "E" in cues and re.search(r"\bmake (?:a |an )?(?:copy|duplicate)\b", words, re.I):
        cues.pop("L")
    if "E" in cues and "R" in cues:
        if _ACTOR.search(words) and "R" in cues:
            cues.pop("E")
        elif _EDIT_PREDICATE.search(words) or re.search(r"插入|编辑|新[建增]|添[加上]|增[加添]|加(?=个|上|一|两|到|[0-9])|生[成出]|在场景|删[掉去除]|移[动到至]|挪|"
                       r"\b(?:editor|add|spawn|create|move|edit|insert|replace|remove|delete|erase)\b", words, re.I):
            cues.pop("R", None)
    return cues


def motion_conflict(text, signals):
    """A proposed motion needs an affirmative, non-negated action."""
    if "R" not in signals or _NO_ROBOT.search(text) or _INTRODUCED_OBJECT.search(text):
        return True
    if signals.intersection({"E", "L", "Q"}) and not _ACTOR.search(text):
        return True
    return prohibited_actions(text) is None


def robot_arrangement(text):
    """Only explicit robot arrangements can enter a read-only point preview."""
    if not _ACTOR.search(text) or _NO_ROBOT.search(text) or _INTRODUCED_OBJECT.search(text):
        return False
    signals = set(evidence(text))
    return ("R" in signals and not signals.intersection({"E","Q"})
            and ("L" in signals or re.search(r"整齐|排布|排列|分区|\b(?:arrange|align|pattern|neatly)\b", text, re.I))
            and not motion_conflict(text, signals))
