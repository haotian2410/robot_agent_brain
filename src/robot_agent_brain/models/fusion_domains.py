"""Closed U domains. Robot language has no dependency on a simulation snapshot."""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import json
import re

from jsonschema import Draft202012Validator

from ..contracts.measured_length import unit_table
from ..semantics.noun_index import named_assets, term_spans
from .prompts import _load_prompt, cooperative_understanding_rules
from .understanding_wire import FIELDS, VERSION, compact_text, encode


DOMAIN_FIELDS = {
    "scene_edit": ("scene_edit",),
    "scene_query": ("scene_query",),
    "scene_layout": ("arrangement_spec",),
    "robot_task": ("entities", "operations", "relations", "arm_usage"),
}


def _reachable(schema, variants):
    """Keep definitions reachable from these branches, even across nested unions."""
    defs, keys = {}, set()

    def walk(value):
        if isinstance(value, dict):
            keys.update(value.get("properties", {}))
            if "$ref" in value:
                name = value["$ref"].rsplit("/", 1)[-1]
                if name not in defs:
                    defs[name] = deepcopy(schema["$defs"][name])
                    walk(defs[name])
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(variants)
    return {"anyOf": variants, "$defs": defs}, keys


def specialize(schema, route, compact):
    """Compile the same closed grammar for the backend and pre-decode validation."""
    fields = DOMAIN_FIELDS[route]
    if compact:
        success = deepcopy(next(v for v in schema["anyOf"] if v["properties"]["k"].get("const") == route))
        for key in ("ir", "rq"):
            success["properties"].pop(key, None)
        rejected = deepcopy(next(v for v in schema["anyOf"] if "q" in v["required"]))
        rejected["properties"]["k"] = {"type": "string", "const": route}
    else:
        base = {"protocol_version": {"const": "task_understanding.v3.1"}, "turn_kind": {"const": route}}
        props = {**base, "status": {"const": "accepted"}}
        for key in fields:
            node = deepcopy(schema["properties"][key])
            if "anyOf" in node:
                node = next(v for v in node["anyOf"] if v.get("type") != "null")
            if key in ("entities", "operations"):
                node["minItems"] = 1
            props[key] = node
        success = {"type": "object", "properties": props, "additionalProperties": False,
                   "required": list(props)}
        fields = {**base, "status": {"enum": ["clarification_required", "unsupported_task"]},
                  "clarification_question": {"type": "string", "minLength": 1}}
        rejected = {"type": "object", "properties": fields, "additionalProperties": False,
                    "required": list(fields)}
    return _reachable(schema, [success, rejected])


def _common(unified):
    scope = ("本步骤的指代和省略已处理。仅使用当前指令与授权的角色，不扩大任务范围。"
             if unified else "历史句子仅用于理解指代、修订和省略，禁止重放历史动作。")
    return _load_prompt("fusion_common.txt").replace("[[context_scope]]", scope)


@lru_cache(maxsize=16)
def _rules(route, role_wire=False, unified=False):
    common = _common(unified)
    if not role_wire or route not in {"scene_edit","scene_query"}:
        common += "\n局部 entity_id 是当前回答的引用符号，semantic_name 是英文语义名称，category 是类别。一个名称的不同角色或选择条件用不同的 entity_id。"
    if not role_wire:
        common += "\n明确 N 个用 count=N、quantity_mode=all，全部或复数集合用 all_available=true、quantity_mode=all。"
    domain = _load_prompt(f"fusion_{route.removeprefix('scene_').removesuffix('_task')}.txt")
    if route == "robot_task":
        domain = domain.replace("[[robot_context]]", "" if unified else "task_memory 仅用于指代，")
        domain = domain.replace("[[pour_roles]]", (
            "倾倒的两个参与者都是可操作的实体容器。source 是装着内容物的容器，destination 是接收内容物的容器。"
            "液体、粉末等内容物不单独编号，也不能充当机械臂抓取的目标。角色可来自本步引用。"
            "只在无法确认哪个容器倒出或接收时澄清。未指定左右手是正常指令，直接提交两容器语义，由下游按持物状态分臂。"
            if unified else ""))
    if role_wire:
        # The old all-domain document contains sample keys from a different
        # catalogue, full-wire field combinations and route selection advice.
        rules = [common, domain]
        if route == "scene_edit":
            rules.append('se.o 按顺序列出动作，参与者直接写在动作内。t 写目标对象，'
                         'add 的 t 写新物体，replace 的 t 写旧物体、rp 写新物体。'
                         'rf 写参照对象，桌面直接用字符串 "table"。'
                         '引用本步内更早动作的结果时用 {"use":序号}，从 1 开始计数。')
        if route in ("scene_edit", "robot_task"):
            location = "pl.of.me" if route == "scene_edit" else "pt.of.me"
            rules.append("长度原样引用数值和单位的连续原词。移动或开合行程写 me，"
                         f"相对终点间距写 {location}。只有模糊移动用 ms。")
        return "\n".join(rules)
    # Reuse the maintained business rules instead of copying a second version.
    legacy = _load_prompt("task_understanding_clean_v3.txt")
    blocks = {line.split("\n", 1)[0]: line for line in re.split(r"(?m)^## ", legacy)}

    def section(prefix):
        return next(v for k, v in blocks.items() if k.startswith(prefix))

    if route == "scene_edit":
        slots = (3, 4, 5, 6, 7, 8)
        rules = [legacy.split("## 1.")[0], *(section(str(i) + ".") for i in slots)]
    elif route == "scene_layout":
        rules = [section("场景布局路由")]
    elif route == "scene_query":
        rules = [section("10.")]
    else:
        rules = [section("9."), section("13.")]
    quantities = ""
    if route in {"scene_edit", "robot_task"}:
        quantities = ("显式长度用 measurement 记录原文。operation_id 使用 op-1、op-2 等动作编号，与外层动作对应；"
                      "clause 是包含数值的原分句，phrase 是准确包含数值和单位的连续原词。"
                      "value 是原单位下的数值，unit 是标准 mm、cm 或 m。平移量 field=distance_m。"
                      "终点间隔 field=placement_offset，中心间距用 center_to_center，边缘净距用 edge_to_edge。")
        quantities += ("编辑的终点间隔写在 placement_offset 内。" if route == "scene_edit"
                       else "搬运的终点间隔写在 placement_target.offset 内。")
    if route == "scene_query":
        return "\n".join([common, *rules, domain,
            "target 引用 entities 中的 entity_id。列举成员用 state，明确按空间条件筛选时用 selection。"
            "类别泛称用 category_only=true，semantic_name 和 category 写为同一个通用英文类别名。"])
    return "\n".join([common, domain, *rules, quantities, unit_table()])


def domain_prompt(route, compact, keys, *, unified=False, scoped_counts=False):
    if route == "scene_layout" and "layout_members" in keys:
        from .layout_roles import VERSION as layout_version
        names = {k:v for k,v in FIELDS.items() if v in keys}
        source = _load_prompt("fusion_layout_members.txt")
        if "previous_group" in keys:
            source += ('\n本轮有已确认集合 focused_member_counts。用户要求排列整组时，'
                       '直接写 op=rearrange、it="previous_group"。'
                       '重排其中一类时选 inventory 的 previous:class 或 previous:asset 子集，'
                       '不要扩大到无关的同名物体。')
        elif "current_inventory" in keys:
            source += ('\n“它们、这些、them、these、that group”等指代词的范围是 previous。'
                       '选中整组用 previous:all，指其中一种时用相应 previous:asset 或 previous:class。'
                       '组内归属直接用集合键，不是 inside 空间关系。')
        return (f"只输出紧凑 JSON。v={layout_version}，k=scene_layout。s=accepted 时提供 at，"
                "其他状态只给 v,s,k,q。省略无关空字段。\n"
                + json.dumps(names, ensure_ascii=False, separators=(",", ":")) + "\n"
                + compact_text(_common(unified) + "\n" + _load_prompt("fusion_layout.txt"))
                + "\n" + source + "\n" + _load_prompt("fusion_layout_geometry.txt"))
    from .fusion_roles import ROLE_DOMAINS, VERSION as role_version
    roles = compact and route in ROLE_DOMAINS
    body = _rules(route, roles, unified)
    if compact:
        names = {k: v for k, v in FIELDS.items() if v in keys}
        if "by" in keys:
            names["position_filter"] = "by"
        if route == "robot_task":
            # This U has no access to OLS. A noun supplies evidence for the
            # binder. Only intrinsic descriptors are independent filters.
            names["noun_quote"] = names.pop("aliases")
            names["material_or_style"] = names.pop("tags")
            if "held" in keys:
                body += ('\n本段开始前已经握在手里的物体用 n={"held":"物体英文名"}，保留名称和颜色等条件。'
                         '手中物确实没有具体名称时才写 n={"held":"held_item"}。其他对象的 n 仍是普通字符串。'
                         '本段先拿再放时复用同一实体，而非假定手里已经有物体。')
        if "om" in keys:
            names["excluded_assets"] = "om"
        if "base" in keys:
            names["candidate_scope"] = "base"
        head = (f"只输出紧凑 JSON。v={role_version if roles else VERSION}，k={route}，s=accepted 时必须给 "
                + ",".join(FIELDS[k] for k in DOMAIN_FIELDS[route][:2])
                + "。其他状态只给 v,s,k,q。省略无关空字段，值不缩写，p 的内部键保持全称。\n"
                + json.dumps(names, ensure_ascii=False, separators=(",", ":")))
        body = compact_text(body)
        if "unlisted" in keys:
            body += ('\n先逐一核对每个动作主体、替入物和参照物。词表可能只认出其中一部分。'
                     '任何一个名称无法对应时，该角色直接写 {"unlisted":"用户原文中的名称"}，'
                     '请求澄清。已经匹配的其他名称只用于各自的角色。')
        if route == "scene_edit" and roles:
            body += ('\n筛选位于桌面某半区的既有物体时，by 使用 rl=left/right/front/back，rf="table"。'
                     '这是来源筛选，区别于 pl 中的目的区域。inside 只用于容器内部。')
            body += ('\nname_sets 只是目录中同一称呼的可能款式。操作现有物体时用组名作 n，'
                     '由现场绑定筛选实际实例。不要因目录中存在多个款式就反问。')
        if roles and "bs" in keys:
            body += ("\n每个相对落点的长度 me 都需要选 bs。默认 unspecified 表示普通方位偏移，"
                     "如“前方 N 米”“距离 N 米”“N cm to the side of X”。"
                     "只有明确说出量距基准时才改为下列选项：中心距/center-to-center 用 center_to_center；"
                     "明确指定两物体间空隙、净距、间隔、gap、clearance、space between 用 edge_to_edge；"
                     "明确以参照物边界为起点用 reference_boundary。")
        if roles:
            pool_rule = ('指定候选集合和子集时写 {"pool":候选总数,"take":操作个数}，'
                         if scoped_counts else '仅用户明确给出候选总数 N 且从中选一个时写 {"pool":N}，')
            body += ("\n每个实体最后给出一次数量 ct。单个写 1，指定 N 个写整数 N，全部写字符串 \"all\"，"
                     + pool_rule + "只给方位选一个写 1。多实体各自填数量。"
                     "方向、距离和编号都不是数量。类别名称表示集合，具体资产名表示该种物品。"
                     "筛选已有颜色用 cl，材质或款式写 tg。"
                     "一组同类候选只写一个角色，用 by 表达比较。两者中的左、右、前、后用 leftmost、rightmost、"
                     "frontmost、backmost，中间成员用 middle。只有原文明确出现独立参照物时才使用二元关系。")
        if "base" in keys:
            if "remaining" in keys:
                body += ('\n先依据这个名词的限定词选 base，再选数量。全体或与前文无关时用 including_previous。'
                         '表示追加动作的连接词不改变对象范围。只有名词指向其余成员时用 remaining。')
            else:
                body += '\n已有对象用 base 表示选择范围，普通全体、本句内的排除用 scene。'
            if "previous" in keys:
                body += '指代上轮选中的那个用 previous。'
            if "previous_set" in keys:
                body += '指向上一组中的成员用 previous_set。'
            if "except_focus" in keys and "remaining" not in keys:
                body += '上轮之外的成员用 except_focus，整组剩余成员 ct=all，另一个 ct=1。'
        if "om" in keys:
            body += ('\nby 的每个条件都先区分 om（排除，except）或 keep（保留，include），一个条件只写一次。'
                     '排除某方向的成员用 {"om":{"rl":"关系名"}}，正向筛选用 {"keep":{"rl":"关系名"}}。'
                     '若说明排除前原组数量，可在 rl 旁给出 pool。ct 表示排除后要处理的数量，全部剩余成员用 "all"。'
                     '按颜色排除用 by=[{"om":{"cl":"排除的颜色"}}]，该颜色不作本体筛选。'
                     '按品种排除用 by=[{"om":"品名"}]。'
                     + ("使用提及的规范名。" if route != "robot_task" else
                        "用本句原词。"))
        if route == "robot_task":
            body += ("\nby 表达用户对物体当前位置的明确限定，每个条件写 rl，二元关系加 rf。"
                     "只要求选取一个成员时用 ct=1，保留未限定的位置，由后续绑定判断是否需要询问。"
                     "放置目的地只表达去向，本身不提供来源的筛选条件。"
                     "rf 优先用对应角色的 id，唯一的 n 也可用作选择参照。"
                     "用户限定来源在某支撑面，用 on，桌面参照用 table。"
                     "每个角色 al 只抄写本句对应的一个名词或代词原词。"
                     "具体物默认 ct=1。单数限定（一个、某个、a、an、one）始终 ct=1，包括单个类别成员。"
                     "未指定个数的泛称类别整体搬运才用 ct=\"auto\"，用类别词作 n。"
                     "只有明确要求全部或显式复数才用 all。"
                     "每个角色只建一次，候选数和筛选条件写在同一个实体内。"
                     "\n搬运使用 pick_and_place。sr 指向被搬动实体，目的地编号只写在 ds。"
                     "放哪里写 pt。内部 container_interior 用 inside，支撑面 support_surface 用 on，"
                     "目标附近或某一侧 relative_object 用 near、left_of、right_of、front_of、behind 等，"
                     "桌面方位角落写 region，自由空位 free_space。"
                     "开关操作写 t。")
        if route == "scene_query":
            body += ("\nsq.t 描述用户要数、要找、要问的对象，所在处是参照物 rf。"
                     "按角色选择 n，使用 mentioned_names 的规范名或 name_sets 的键。键代表列出的全部款式。"
                     "用户未指明类型才用 object。"
                     "cl 填原句已给出的颜色，没说颜色或要问颜色值时填 null。"
                     "每个对象须给出筛选范围 by。"
                     "只限定名称、属性或数量时 by=\"any\"。原话出现比较、空间或排除条件时，by 逐个列为数组。"
                     "每项关系写 rl。最值用 leftmost 等，用户限定支撑范围用 on。"
                     "没有提到支撑物时覆盖整个现场，不能根据画面中物体实际所处的位置缩小范围。"
                     "rf 是参照对象的描述，桌面简写为字符串 table。"
                     "qt 按要回答的信息选择。问哪些对象、哪一个、which one(s) 用 members。"
                     "问多少、几个、how many 才用 count。问属性值用 state。")
    else:
        head = f"输出 task_understanding.v3.1 JSON，turn_kind={route}，仅提供所选业务数据。"
    if route == "robot_task":
        example = {"status": "accepted", "turn_kind": route, "entities": [
            {"entity_id": "a", "semantic_name": "ball", "category": "object"},
            {"entity_id": "b", "semantic_name": "box", "category": "container"}],
            "operations": [{"operation": "pick_and_place", "depends_on": [], "source": "a",
                            "destination": "b", "placement_target": {"kind": "container_interior",
                            "reference": "b", "relation": "inside"}}], "arm_usage": "unspecified",
            "relations": [], "protocol_version": "task_understanding.v3.1"}
        body += "\n" + cooperative_understanding_rules(compact)
        if compact:
            example = {**encode(example), "v": role_version}
            for entity in example["e"]:
                entity["al"] = [entity["n"]]
                if "base" in keys:
                    entity["base"] = "scene"
                entity["ct"] = 1
        caption = "Put the ball into the box"
        if roles:
            # Show both arities from the same noun. A one-role action has
            # no destination to infer, even if the preceding goal had one.
            pickup = {**example, "e": [dict(example["e"][0], al=["球"])],
                      "o": [{"op": "grasp", "t": "a", "dp": []}]}
            scope = "except_focus" in keys
            if scope:
                pickup["e"][0]["base"] = "except_focus"
                body += ("\n按当前 instruction 中修饰每个名词的用语选 base。另一、另一个、剩下、"
                         "the other、remaining 指上轮之外的成员，位置未知也用 except_focus。"
                         "只有 instruction 明说了位置才写 by。其余参与者分别选自己的范围。")
            else:
                caption = "Put the frontmost ball into the box"
                example["e"][0]["by"] = [{"rl": "frontmost"}]
            body += ("\n终态为手中持物（拿、抓起、取、take、pick up）用 grasp。终态为移交到指定位置才需要目的地。\n"
                     + ("拿另一个球" if scope else "拿球") + "\n" + json.dumps(pickup, ensure_ascii=False))
            del example["o"][0]["pt"]["rf"]
            body += "\n并列布置中，若两个不同的物体分别以同一物体为参照，方位里的代词指向参照物，两个动作复用同一个 ds。若明确说以上一件被搬物为参照或继续搬它，才复用上个 sr。\nParallel placements 'X relative to Y, Z relative to it' share the landmark Y. The role pairs (sr, ds) are (X, Y) and (Z, Y). An explicit reference to the moved item instead denotes X."
        body += "\n" + caption + ":\n" + json.dumps(example)
    if route == "scene_edit" and compact:
        if "whole_focus" in keys:
            body += ('\nfocus 按由近到远列出已确认的对象或组。指代单个已有对象或整组时，'
                     '在被指代的位置直接写 {"fh":"对应的键"}。混合组有整组 .all 和按名称 .of 分组，'
                     '未指定更早对象的纯指代使用标记 current 的当前焦点，其余项是历史记录。'
                     '指代时带有物体名称就选相应分组。它/it 对应单个，'
                     '它们/them 对应完整一组，共同动作只写一次，保持组内所有成员。'
                     '泛指一组物品时核对组内成员和数量，选择符合指令的那一组。'
                     '要从组里另行挑选部分成员时才按对象名和筛选条件表达。')
        body += ('\n已有对象的 cl 只表示用户说出的原色筛选，没指定原色时填 null。'
                 '改色结果只写在 update_properties 的 p.color。创建新物体时用新实体的 cl 指定初始颜色。'
                 'by 只写原文要求筛选的现有位置。没有空间筛选或显式排除条件时，by="any"。'
                 '新增和替入物只选一次目录项，ak 取“规范名@资产键”。'
                 '新增写在 t.ak，替入物写在 rp.ak。指定材质或款式时只选目录中符合它的资产，'
                 '没有这种款式就请求澄清，不得用其他款式代替。')
    return head + "\n" + body


def is_color_change(text):
    """An explicit result adjective names the new colour, not a replacement asset.

    A colour in front of a noun (including "replace ... with a yellow ball")
    is deliberately left to the normal typed replacement checks.
    """
    from ..scene.colors import ALIASES, PALETTE
    colors = "|".join(re.escape(c) for c in {*ALIASES, *PALETTE} if c != "orange")
    return bool(re.search(
        r"(?:(?:改|换|调|设[置]?|变|涂|染|画|渲染)(?:颜色)?[成为]|"
        r"\b(?:change|switch|turn|set|recolou?r|paint|dye)\b[^,;.!?，。；]{0,90}\s+)"
        r"\s*(?:#(?:[a-f0-9]{6}|[a-f0-9]{8})|" + colors + r")\s*(?:吧|一下|please)?[。.!！\s]*$",
        text, re.I))


def restrict_creation_colors(schema, literals):
    """Constrain compact appearance overrides at generation, never at decode."""
    if is_color_change(literals.text):
        intent = schema["$defs"]["SceneEditIntent"]
        intent["anyOf"] = [op for op in intent["anyOf"]
                           if op["properties"]["op"].get("const") != "replace"]
    if not literals.allows_color:
        entity = schema["$defs"]["TaskEntityWire"]
        for variant in entity.get("anyOf", [entity]):
            variant["properties"].pop("cl", None)


def constrain_measurements(schema, literals, compact):
    """Limit citations to the supplied language, leaving association and roles to U."""
    from ..contracts.measured_length import LENGTH
    from ..semantics.motion_evidence import _CLAUSE_BREAK
    props = schema.get("$defs", {}).get("MeasuredLength", {}).get("properties", {})
    phrases = list(literals.lengths)
    if not phrases:
        # This field must quote a positive length from the user. With no
        # literal measure there is no legal citation. Qualitative proximity
        # remains a relation. Keep numeric travel/scale modes independent.
        names = ("placement_offset", "offset")
        if compact:
            names = tuple(FIELDS[name] for name in names)
        def exclude_unquoted(node):
            if isinstance(node, dict):
                fields = node.get("properties", {})
                for name in names:
                    definition = fields.get(name, {})
                    choices = definition.get("anyOf", [definition])
                    if name not in node.get("required", ()) and any(
                            branch.get("$ref") == "#/$defs/PlacementOffset" for branch in choices):
                        del fields[name]
                for value in node.values():
                    exclude_unquoted(value)
            elif isinstance(node, list):
                for item in node:
                    exclude_unquoted(item)
        exclude_unquoted(schema)
    if compact or not phrases or not props:
        return
    text = literals.text
    clauses = [part.strip() for part in _CLAUSE_BREAK.split(text) if LENGTH.search(part)]
    key = lambda name: FIELDS[name] if compact else name
    props[key("clause")] = {"type": "string", "enum": list(dict.fromkeys([*clauses, text]))}
    props[key("phrase")] = {"type": "string", "enum": phrases}
    props[key("operation_id")] = {"type": "string", "pattern": "^op-[0-9]+$"}


def unrequested_appearance(turn, literals):
    if not turn.scene_edit or literals.allows_color:
        return False
    colors = {entity.entity_id: entity.color for entity in turn.scene_edit.entities}
    return any((op.properties or {}).get("color") or colors.get(
        op.target if op.operation == "add" else op.replacement_entity)
        for op in turn.scene_edit.operations if op.operation in {"add", "replace"})


def constrain_focus_identity(schema, context, compact):
    """An opaque focus handle is an alternative to a dialogue marker.

    Encode the existing reference-authority checks before decoding. Without
    coupled branches a valid handle can land on an unrelated entity, e.g.
    a newly created item rather than the object being used as an anchor.
    Server-side validation still checks operation roles, counts and authority.
    """
    focus = context.get("focus") or {}
    if not focus:
        return
    def key(name):
        return FIELDS[name] if compact else name
    handle_key = key("focus_handle")
    name_key = key("semantic_name")
    for name in ("TaskEntityWire", "TaskEntity"):
        definition = schema.get("$defs", {}).get(name)
        if not definition:
            continue
        branches = []
        for branch in definition.get("anyOf", [definition]):
            props = branch["properties"]
            branches.append(branch)
            allowed = props.get(handle_key, {}).get("enum", ())
            if not allowed:
                continue
            props[handle_key] = {"type": "null"}
            if any(props.get(key(flag), {}).get("const") is True
                   for flag in ("dialogue_ref", "dialogue_ref_set")):
                continue
            by_names = {}
            for handle in allowed:
                if handle is None:
                    continue
                names = set(focus[handle]["names"])
                spec = props[name_key]
                if "enum" in spec:
                    names.intersection_update(spec["enum"])
                if "const" in spec:
                    names.intersection_update([spec["const"]])
                if names:
                    by_names.setdefault(tuple(sorted(names)), []).append(handle)
            for names, handles in by_names.items():
                bound = deepcopy(branch)
                fields = bound["properties"]
                fields[handle_key] = {"type": "string", "enum": handles}
                fields[name_key] = {"type": "string", "enum": list(names)}
                for ids in ("scene_object_ids", "exclude_scene_object_ids"):
                    if key(ids) in fields:
                        fields[key(ids)]["maxItems"] = 0
                bound["required"] = list(dict.fromkeys([*bound["required"], handle_key]))
                branches.append(bound)
        schema["$defs"][name] = branches[0] if len(branches) == 1 else {"anyOf": branches}


def constrain_entity_scope(schema, request, compact):
    """A concrete name is not permission to select its entire OLS category."""
    from ..semantics.category_aliases import default_category_aliases
    text = request.instruction.split("[dialogue_", 1)[0]
    catalog = request.asset_catalog
    dictionary = request.scene_context.get("reference_names", request.scene_context.get("query_names"))
    found = dictionary["names"] if dictionary is not None else named_assets(text, catalog)
    definition = schema.get("$defs", {}).get("TaskEntityWire", {})
    choices = [branch.get("properties", {}) for branch in definition.get("anyOf", [definition])]
    def key(name):
        return FIELDS[name] if compact else name
    if request.route_hint == "scene_query":
        if not compact and re.search(r"哪(?:一)?(?:边|侧|个方向|个方位)|什么(?:方向|方位)|哪(?:个|件|只|样)(?:的?位置)?更(?:高|低|左|右|靠前|靠后)|"
                     r"\bwhich (?:side|direction)\b|\bwhich .{1,45}\b(?:higher|lower)\b", text, re.I):
            query = schema["$defs"]["SceneQueryWire"]
            props = query["properties"]
            props[key("query_type")] = {"type": "string", "const": "position"}
            if re.search(r"更(?:高|低|左|右|靠前|靠后)|\b(?:higher|lower)\b", text, re.I):
                prop = key("reference")
                props[prop] = {"type":"string", "minLength":1}
                query["required"] = list(dict.fromkeys([*query.get("required", []),prop]))
    if dictionary is not None and found:
        names = {n for candidates in found.values() for n in candidates}
        for entry in request.scene_context.get("focus", {}).values():
            names.update(entry["names"])
        # Typed C+D passes grants separately from the scene focus. A named
        # landmark must not evict the subject of an anaphoric edit/query.
        # This admits names only. Binding still checks each grant's IDs.
        for role, members in (request.step_members or {}).items():
            if role != "exclude" and role in (request.step_references or {}):
                names.update(members)
        if request.route_hint == "scene_query":
            names.add("object")
        else:
            # Table is a literal anchor. NewRole selects an asset key,
            # independently of the existing object vocabulary.
            names.discard("table")
        for props in choices:
            spec = props[key("semantic_name")]
            if names and spec.get("type") == "string" and "enum" not in spec and "const" not in spec:
                spec["enum"] = sorted(names)
    for props in choices:
        # A marker is an opaque binding, not an OLS description. Applying
        # "it"/"them" as a tag would remove the very instance it refers to.
        is_ref = any(props.get(key(name), {}).get("const") is True
                     for name in ("dialogue_ref", "dialogue_ref_set"))
        if is_ref and key("tags") in props:
            props[key("tags")] = {"type": "array", "maxItems": 0, "items": {"type": "string"}}
        if compact and dictionary is not None:
            # A name has one meaning in this request. A second list of
            # aliases can't broaden it, and its category is determined by OLS.
            props.pop(key("aliases"), None)
            props.pop(key("category_only"), None)
    if dictionary is not None and compact:
        return found
    if not found:
        return {}
    def forbid_flag(field):
        for props in choices:
            if key(field) in props and props[key(field)].get("const") is not True:
                props[key(field)] = {"type":"boolean","const":False}
    categories = {row.category for row in catalog.models if row.category} if catalog else set()
    categories.update(default_category_aliases())
    if not term_spans(text, categories):
        forbid_flag("category_only")
    if (request.route_hint == "scene_edit" and
            re.search(r"增[加添]|新[建增]|添加|生成|加[上个一二两三四五六七八九十\d]|\b(add|create|insert|spawn)\b", text, re.I)
            and not re.search(r"删|换|现有|都|一起|每个|所有|全部|\b(remove|delete|replace|all|every)\b", text, re.I)):
        forbid_flag("all_available")
    return found


def scene_payload(context, instruction, *, grant=None):
    """Project the same reference scope as reference_schema, without audit IDs.

    Session and revision proof stay with the caller. Only a request allowed
    to refer to history needs to see the short-lived handles.
    """
    from .request_schema import ReferenceGrant
    view = {k: v for k, v in context.items() if k not in {
        "robot_mode", "task_recipes", "scene_identity", "focus", "original_snapshot", "query_names", "reference_names"}}
    grant = grant or ReferenceGrant.from_text(instruction)
    if available := grant.available(context.get("focus")):
        view["focus"] = {
            handle: {k: v for k, v in row.items() if k != "turn_id"}
            for handle, row in available.items()
        }
        if any(row.get("step_result") for row in available.values()):
            view["subject_scope"] = "同一句话中的后续步骤。省略主语可用上一步结果 step_result；另有明确对象则按原句选择。"
    return view


def _query_relations(schema, compact):
    """The arity is part of the predicate, not a choice made by the model."""
    from ..contracts.spatial import BINARY_SPATIAL_RELATIONS, EXTREME_SPATIAL_RELATIONS, HALF_SPATIAL_RELATIONS
    defs = schema["$defs"]
    node = defs["SpatialRelation"]
    rel, ref = (FIELDS[k] if compact else k for k in ("relation", "reference"))
    branches = []
    for predicates in (EXTREME_SPATIAL_RELATIONS, HALF_SPATIAL_RELATIONS, BINARY_SPATIAL_RELATIONS):
        option = deepcopy(node)
        props = option["properties"]
        props[rel] = {"type": "string", "enum": sorted(p.value for p in predicates)}
        if predicates == EXTREME_SPATIAL_RELATIONS:
            props[ref] = {"type": "null"}
        elif predicates == BINARY_SPATIAL_RELATIONS:
            props[ref] = {"type": "string", "minLength": 1}
            if ref not in option["required"]:
                option["required"].append(ref)
        branches.append(option)
    defs["SpatialRelation"] = {"anyOf": branches}


def constrain_query_fields(schema, compact, instruction=""):
    """Compile SceneQuery.query_selectors' wire-level reference rules last.

    Preserve the selected type or narrowed references already imposed by
    entity selection. An attribute question cannot acquire a spurious
    support reference from the previous count question in a long task.
    """
    wire = schema["$defs"]["SceneQueryWire"]
    qt, ref, predicate = (FIELDS[k] if compact else k for k in ("query_type", "reference", "predicate"))
    selector = wire["properties"][qt]
    _query_relations(schema, compact)
    types = {selector["const"]} if "const" in selector else set(selector["enum"])
    families = ({"state", "neighbors", "selection"}, {"position", "count", "existence"}, {"relation"})
    if not types or types - set.union(*families):
        raise ValueError("unknown_query_type")
    branches = []
    for family in families:
        choices = family & types
        if not choices:
            continue
        branch = deepcopy(wire)
        props = branch["properties"]
        props[qt] = {"type": "string", "enum": sorted(choices)}
        if "relation" in choices:
            for name in (ref, predicate):
                options = props[name].get("anyOf", [props[name]])
                props[name] = next(x for x in options if x.get("type") != "null")
                if name not in branch["required"]:
                    branch["required"].append(name)
        else:
            forbidden = [predicate]
            if not family & {"position", "count", "existence"}:
                forbidden.append(ref)
            for name in forbidden:
                if compact:
                    props.pop(name, None)
                else:
                    # Full wire requires an explicit null even for unused fields.
                    props[name] = {"type": "null"}
        branches.append(branch)
    schema["$defs"]["SceneQueryWire"] = branches[0] if len(branches) == 1 else {"anyOf": branches}


def reference_repair(route, previous, compact, failure):
    """Give U one opportunity to re-declare roles, never manufacture a binding."""
    if not isinstance(previous, dict) or previous.get("s" if compact else "status") != "accepted":
        return None
    if "relation subject and reference must differ" in failure:
        return ("relation_references_itself",
                "选择条件的主体与参照物不得是同一个实体。只写原文给出的选择条件。"
                "指代本身不产生额外的空间比较，目标位置关系属于动作。")
    if route == "robot_task" and "source and destination must differ" in failure:
        return ("operation_references_itself",
                "该动作把源物也当成了目的地。按用户期望的终态确定动作和参与角色，"
                "仅需持物用 grasp，明确要求搬运才使用不同的源物和目的地。缺少必要信息时澄清。")
    if route == "scene_query" and "query_selection_requires_explicit_selector" in failure:
        return "query_selector_missing", "物体本身的名称或属性就能指明目标时，用位置查询返回编号和位置。仅在给出明确选取关系时使用 selection，并完整声明该关系。"
    if route == "scene_query" and ("query_target_missing" in failure or "query_unknown_selector" in failure):
        return "query_reference_invalid", "查询目标和关系主体必须逐字引用本次查询实体表中声明的实体标识符。"
    if route == "scene_query" and "query_support_reference_invalid" in failure:
        return "query_support_reference_invalid", "计数或存在查询的参照物仅限指令指定的支撑面或容器。用已声明的不同实体 ID 或桌面环境引用。问整个场景时不写支撑物。"
    if route == "scene_query" and ("query_relation_requires" in failure or "query_reference_missing" in failure):
        return "query_relation_invalid", "已知参照物但未指定方向时，用 position 引用双方。验证明确关系时才写 relation 并给出方向。"
    if route != "scene_edit":
        return None
    def key(name):
        return FIELDS[name] if compact else name
    body = previous.get(key("scene_edit"))
    if not isinstance(body, dict):
        return None
    for op in body.get(key("operations")) or ():
        if not isinstance(op, dict) or op.get(key("operation")) != "replace":
            continue
        entities = {e.get(key("entity_id")) for e in body.get(key("entities")) or () if isinstance(e, dict)}
        target = op.get(key("target"))
        replacement = op.get(key("replacement_entity"))
        if compact and (isinstance(target, dict) or isinstance(replacement, dict)):
            # Inline participants have no unresolved entity-ID edge to repair.
            continue
        selected = op.get(key("asset_key")) or body.get(key("asset_choices")) or any(
            e.get(key("entity_id")) == replacement and e.get(key("asset_key"))
            for e in body.get(key("entities")) or () if isinstance(e, dict))
        if (not target or not replacement or target not in entities or replacement not in entities
                or target == replacement or not selected):
            return ("replacement_reference_invalid",
                    "替换操作的旧目标与替入物必须是两个已声明的不同实体，新实体必须提供目录资产选择。")
    return None


def constrain_placement_evidence(schema, literals, compact):
    """An unspecified destination must leave the whole surface available.

    Keep support/containment, relative references and spacing independently
    expressible. Restrict both encodings at generation, never strip a reply.
    """
    has_region, center, touch = literals.placement
    defs = schema["$defs"]
    def restrict_region(node, key):
        if has_region:
            field = node["properties"].get(key, {})
            if not center:
                for branch in field.get("anyOf", (field,)):
                    if "enum" in branch:
                        branch["enum"] = [v for v in branch["enum"] if v != "center"]
            return
        if key in node.get("required", ()):
            node["properties"][key] = {"type": "null"}
        else:
            node["properties"].pop(key, None)
    if "PlacementGoal" in defs:
        restrict_region(defs["PlacementGoal"], "re" if compact else "region")
    intent = defs["SceneEditIntent"]
    for node in intent.get("anyOf", (intent,)):
        props = node["properties"]
        restrict_region(node, "rg" if compact else "placement_region")
        hint = props.get("ph" if compact else "placement_hint", {})
        for rule in hint.get("anyOf", (hint,)):
            if "enum" in rule:
                rule["enum"] = [v for v in rule["enum"] if
                                (v != "center" or center) and (v != "touching" or touch)]


def validate_named_scope(entities, catalog):
    """A concrete catalogue identity cannot simultaneously be a wildcard.

    This invariant depends on the typed reference alone, even for a planner
    replay, translation, or an amendment without the original utterance.
    """
    if not catalog or not any(e.category_only for e in entities):
        return
    matches = {asset.name for asset in catalog.models}
    for entity in entities:
        if (entity.category_only and entity.semantic_name in matches and
                entity.semantic_name != entity.category):
            raise ValueError("concrete_name_category_conflict")


def check_creation(turn, literals):
    """Reject duplicated effects before allocating any object ID.

    A named creation entity owns a count and a placement. Repeating the
    operation would silently multiply that count. Different placements need
    separate entities even when they refer to the same catalog model.
    """
    if not turn.scene_edit:
        return None
    edit = turn.scene_edit
    creates = [op.target for op in edit.operations if op.operation == "add"]
    if len(creates) != len(set(creates)):
        return "duplicate_creation_target"
    if unrequested_appearance(turn, literals):
        return "unrequested_creation_color"
    if not creates:
        return None
    entities = {e.entity_id: e for e in edit.entities}
    if any(entities[target].all_available for target in creates):
        return "creation_requires_finite_count"
    # Never assign a number to a noun by proximity. The only comparison
    # possible without a second semantic parse is one literal, one owner.
    if len(edit.operations) == len(entities) == 1 and not edit.relations:
        op, = edit.operations
        if op.reference in (None, "table") and not op.placement_offset:
            literal = literals.single_count
            if literal is not None and literal != entities[op.target].count:
                return "explicit_creation_quantity_mismatch"
    elif len(edit.operations) == len(creates) == len(entities) and not edit.relations:
        # Inline targets always receive distinct IDs. Catch an identical add
        # emitted twice only when it contradicts a single explicit quantity.
        op, *more = edit.operations
        if (op.reference in (None,"table") and not op.placement_offset
                and all(item.model_copy(update={"target":op.target,"operation_id":op.operation_id}) == op
                        and entities[item.target].model_copy(update={"entity_id":op.target}) == entities[op.target]
                        for item in more)):
            count = literals.single_count
            if count is not None and count != sum(entities[target].count for target in creates):
                return "duplicate_creation_target"
    return None


def check_actor_order(turn, hints):
    if turn.status != "accepted":
        return
    if not hints:
        return
    ops = turn.task_intent.operations
    if len(ops) == 1 and ops[0].task_type == "pour_water" and len(hints) > 1:
        # A cooperative pour encodes the pouring arm alone. Do not infer
        # which named container is the source from their order of mention.
        return
    actual = [op.arm for op in ops]
    if len(actual) == len(hints):
        consistent = tuple(actual) == tuple(hints)
    else:
        # A clause can expand to several operations, e.g. Open then transfer.
        it = iter(actual)
        consistent = all(expected in it for expected in hints)
    if not consistent:
        raise ValueError("explicit_actor_order_mismatch")


def _landing_grammar(node, compact):
    """A container, a reference object and a tabletop region use different coordinates."""
    from ..contracts.spatial import DIRECTIONAL_LANDINGS
    kind, ref, rel, region, offset = (FIELDS[k] if compact else k for k in
                                    ("kind", "reference", "relation", "region", "offset"))
    measured = offset in node["required"]
    variants = []
    for mode, relations in (
        ("relative_object", [*DIRECTIONAL_LANDINGS, "near"]),
        ("container_interior", ["inside"]),
        ("support_surface", ["on", "at", *DIRECTIONAL_LANDINGS]),
        ("free_space", []),
    ):
        if measured and mode not in ("relative_object", "support_surface"):
            continue
        variant = deepcopy(node)
        fields = variant["properties"]
        fields[kind] = {"const": mode, "type": "string"}
        options = {"type": "string", "enum": list(DIRECTIONAL_LANDINGS) if measured else relations}
        if measured or mode == "relative_object":
            fields[rel] = options
            fields[ref] = {"type": "string", "minLength": 1}
            variant["required"] = list(dict.fromkeys([*variant["required"], ref, rel]))
        else:
            fields[rel] = {"anyOf": [options, {"type": "null"}]} if relations else {"type": "null"}
        if measured or mode in ("relative_object", "container_interior"):
            fields[region] = {"type": "null"}
        if mode in ("container_interior", "free_space") and offset in fields:
            fields[offset] = {"type": "null"}
        variants.append(variant)
    return {"anyOf": variants}


def robot_request(request, compact, *, literals=None):
    """Allowlist *all* model-visible inputs including grammar and repair context."""
    from .understanding_wire import compact_schema
    from .task_understanding import task_understanding_v3_wire_schema
    from .request_schema import (reference_schema, require_robot_targets,
                                 constrain_landing_basis, cooperative_operation_schema)
    schema = compact_schema() if compact else task_understanding_v3_wire_schema()
    from .literal_evidence import ClauseLiterals
    literals = literals or ClauseLiterals(request.instruction)
    schema = reference_schema(schema, request.instruction, compact=compact, grant=literals.references)
    if not compact:
        constrain_landing_basis(schema, request.instruction, compact=False)
    schema = cooperative_operation_schema(schema, compact=compact)
    hints = literals.actors
    require_robot_targets(schema, compact=compact, instruction=request.instruction,
                          actors=hints if literals.assigned_everywhere else [])
    from ..semantics.action_language import prohibited_actions
    forbidden = prohibited_actions(request.instruction)
    if forbidden:
        key = FIELDS["operation"] if compact else "operation"
        for branch in schema["$defs"]["RobotOperationWire"]["anyOf"]:
            op = branch["properties"][key]
            if "enum" in op:
                op["enum"] = [name for name in op["enum"] if name not in forbidden]
    if not hints and not re.search(
            r"[左右](?:手|臂|机械臂|夹爪)|(?:那|这|同)只手|\b(?:left|right|same) (?:arm|hand|gripper)\b",
            request.instruction, re.I):
        # In the absence of a named arm, only the post-U planner knows
        # which one holds an item. A language guess could cross the arms.
        key = FIELDS["arm"] if compact else "arm"
        for branch in schema["$defs"]["RobotOperationWire"]["anyOf"]:
            if key in branch.get("required", []):
                branch["properties"][key] = {"type": "null"}
            else:
                branch["properties"].pop(key, None)
    definitions = schema["$defs"]
    definitions["PlacementTarget"] = _landing_grammar(definitions["PlacementTarget"], compact)
    # A measured endpoint can be embedded directly in the operation.
    landing = FIELDS["placement_target"] if compact else "placement_target"
    for branch in definitions["RobotOperationWire"]["anyOf"]:
        props = branch["properties"]
        if "properties" in props.get(landing, {}):
            props[landing] = _landing_grammar(props[landing], compact)
    scoped_counts = bool(compact and request.preserve_omissions
                         and "bound_set" in (request.step_references or {}).values())
    schema, keys = specialize(schema, "robot_task", compact)
    constrain_measurements(schema, literals, compact)
    if compact:
        from .fusion_roles import project_grammar
        project_grammar(schema, keys, "robot_task", literals, scoped_counts=scoped_counts)
        for branch in schema["$defs"]["RobotOperationWire"]["anyOf"]:
            props = branch["properties"]
            if props["op"].get("const") != "pour_water":
                continue
            # In the simulator Pour takes exactly two vessel IDs. Selectors
            # belong to those entities. The transfer site is not a third
            # target argument of this skill.
            for extra in ("t", "rf", "am"):
                props.pop(extra, None)
            # A cooperative action has two agents but one operation. Bind
            # ownership on the source role instead of asking for an ambiguous
            # operation-wide actor, or inferring one from the order of nouns.
            if len(set(hints)) > 1:
                side = props.pop("ar")
                for role in ("sr", "ds"):
                    props[role] = {"type": "object", "additionalProperties": False,
                        "properties": {"id": props[role], "hand": side},
                        "required": ["id", "hand"]}
    content = ({"task_memory": request.task_memory or [], "instruction": request.instruction}
               if request.step_references is None else
               {"instruction": request.instruction, "step_references": request.step_references})
    prompt = domain_prompt("robot_task", compact, keys, unified=request.step_references is not None,
                           scoped_counts=scoped_counts)
    if request.step_units:
        if not compact:
            raise ValueError("context_structured_roles_required")
        content["step_units"]=request.step_units
        for branch in schema["$defs"]["RobotOperationWire"]["anyOf"]:
            branch["properties"]={"si":{"type":"string","enum":list(request.step_units)}, **branch["properties"]}
            branch["required"]=["si", *branch["required"]]
        prompt += ("\n这是一个连续操作段。按 step_units 的顺序处理每步。每个操作 si 必填该动作来源步骤编号，"
                   "同一步可生成多个操作，每一步都要保留，复用同一个对象时沿用同一实体符号。")
    if request.step_references is not None:
        prompt += ("\nstep_references 是本步骤已指定的角色。bound 表示已选实例，bound_set 表示已选的一组，"
                   "exclude 表示从另选对象中排除。照本步指令描述角色，省略名称时用 dialogue_focus。"
                   "不推断先前动作，不自行补充其他角色或改变数量。"
                   "复合名词按完整名称识别。标签只写用户另行限定的材质或款式，不重复名称已包含的属性。")
        if request.step_references.get("source") == "bound":
            prompt += ("\n倾倒的两个实体必须是倒出容器和接收容器，液体是内容物。"
                       "source 已绑定且用户只说出内容物、没说倒出容器名称时，倒出方实体的名称用 dialogue_focus，"
                       "类别为 object，不为内容物编造别名。明确说出的容器仍照原词填写。")
        if compact and request.step_references.get("destination") in ("bound", "bound_set"):
            prompt += ("\nstep_references 的键是角色名。已绑定的目的地也要在 e 中声明实体，"
                       "ds 引用该实体的 id。搬运时分别声明来源和目的地，sr 和 ds 引用不同的实体。")
        if scoped_counts:
            prompt += ("\nbound_set 是本次选择范围。范围大小和取用数量分开表达。用户说了集合总数 N 又从中只取 K 个，"
                       '用 ct={"pool":N,"take":K}；没有说总数时 ct 只写实际取用的数量。选全部才用 all。')
    if hints:
        key = FIELDS["arm"] if compact else "arm"
        prompt += (f"\n每句动作的执行手写入该操作的 {key}，左手 left、右手 right。"
                   "按原文分工和顺序，不把物体方位当作手臂。")
        if compact and len(set(hints)) > 1:
            prompt += "\n双手协作倾倒时 sr 是倒出容器，ds 是接收容器。各自写 id 和持有该容器的 hand。"
    return prompt, content, schema


def decode_output(route, schema, value, compact, *, group_counts=None, layout_context=None,
                  layout_bindings=None, preserve_omissions=False):
    """Use the same closed contract for generation and receipt, including retries."""
    if compact:
        from .understanding_wire import _decode_wire
        from .fusion_roles import READABLE_VERSIONS, expand_roles
        raw = value
        roles = all(b["properties"]["v"].get("const") in READABLE_VERSIONS
                    for b in schema["anyOf"])
        exclusions, implicit, complements, held = {}, [], [], []
        operation_steps, selection_pools = {}, {}
        region = (schema["$defs"].get("PlacementGoal", {}).get("properties", {})
                  .get("re", {}).get("default"))
        project = (lambda data: expand_roles(data, exclusions, implicit, complements,
                                             table_default=region, held_roles=held,
                                             preserve_omissions=preserve_omissions,
                                             operation_steps=operation_steps,
                                             selection_pools=selection_pools)) if roles else None
        if route == "scene_layout":
            from .layout_roles import READABLE_VERSIONS as layout_versions, expand_layout
            if all(b["properties"]["v"].get("const") in layout_versions for b in schema["anyOf"]):
                project = lambda data: expand_layout(data, group_counts, layout_context, layout_bindings)
        value = _decode_wire(raw, schema, projection=project)
        if operation_steps:
            value["operation_steps"] = operation_steps
        if selection_pools:
            value["selection_pools"] = selection_pools
        if exclusions:
            value["role_exclusions"] = exclusions
        if implicit:
            value["implicit_quantities"] = implicit
        if complements:
            value["focus_complements"] = complements
        if held:
            value["held_roles"] = held
    else:
        Draft202012Validator(schema).validate(value)
    if value["turn_kind"] != route:
        raise ValueError("wrong_understanding_domain")
    return value


def validate_turn(route, turn):
    if turn.status != "accepted":
        return
    required = {"scene_edit": "scene_edit", "scene_layout": "arrangement_spec",
                "scene_query": "scene_query", "robot_task": "task_intent"}
    if turn.turn_kind != route or getattr(turn, required[route]) is None:
        raise ValueError(f"invalid_{route}_payload")
    if route == "scene_query":
        query = turn.scene_query
        if query.query_type in {"count", "existence"} and query.reference is not None:
            from ..semantics.scene_references import SceneReferenceCatalog
            ids = {e.entity_id for e in query.entities}
            if query.target == query.reference or (
                query.reference not in ids and SceneReferenceCatalog().lookup(query.reference) is None
            ):
                raise ValueError("query_support_reference_invalid")
    if any(getattr(turn, key) is not None for other, key in required.items() if route != other):
        raise ValueError("mixed_understanding_domains")


def validate_resume(steps, chain, context):
    """A recovery can repair one original segment, never append an extra action."""
    from ..contracts.decomposition import Subtask
    from ..session.fusion_memory import incomplete
    remaining = incomplete(chain)
    completed = [item for item in chain.step_ledger if item.completed_outcome]
    if (not steps or not remaining or
            [i.step_id for i in completed] != [i.step_id for i in chain.step_ledger[:len(completed)]]):
        raise ValueError("recovery_unsafe_step_scope")
    sources = remaining[0].source_clauses or [remaining[0].instruction]
    if len(steps) > 1 or (len(sources) > 1 and not context.get("change_action")):
        if (len(steps) != len(sources) or remaining[0].route_hint != "robot_task"
                or any(s.kind != "robot_task" for s in steps)
                or len(set(s.instruction for s in steps)) < len(set(sources))):
            raise ValueError("recovery_unsafe_step_scope")
    if remaining[0].route_hint and remaining[0].route_hint != steps[0].kind and not context.get("change_action"):
        raise ValueError("recovery_route_conflict")
    def saved(item):
        return Subtask(kind=item.route_hint, instruction=item.instruction)
    prefix = [saved(item) for item in completed]
    suffix = [saved(item) for item in remaining[1:]]
    context["repaired_step"] = len(prefix) + 1
    # Each unstarted row already represents a planned segment. Joining
    # it to a newly corrected segment can erase the correction or bypass
    # the other segment's independent binding and command ledger.
    if suffix:
        context["segment_starts"] = list(range(len(prefix) + len(steps), len(prefix) + len(steps) + len(suffix)))
    return prefix + steps + suffix
