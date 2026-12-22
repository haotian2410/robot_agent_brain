"""Determine explicit layout lifecycle, never coordinates or member IDs."""
import re


def operation_hint(instruction, *, has_scene=None):
    text = instruction.casefold().strip()
    count = r'[\d一二两三四五六七八九十百]+'
    grid = rf'{count}\s*行\s*{count}\s*列|{count}\s*列\s*{count}\s*行'
    layout = re.search(r'排列|排成|排一|排好|摆成|摆一|围成|布成|重排|arrang|organiz|' + grid, text)
    if not layout:
        return None
    if has_scene is False and not re.search(r'已有|重新|重排|\bexisting\b|\brearrange\b', text):
        return None
    if re.search(r'新增|增加|添加|生成|创建|\b(?:add|create|spawn|generate)\b', text):
        return None  # It may be a mixed task; let D/U retain the phases.
    if (re.match(r'(?:请|先|再|然后|最后|接着|随后|重新|\s)*(?:只|仅)?(?:把|将|让|使)', text)
            or re.search(r'重新(?:排列|摆放)|重排|\brearrange\b|\b(?:arrange|organize)\s+(?:the|them|these|those|all)\b', text)):
        return 'rearrange'
    return None


def whole_focus_layout(request):
    """A bare plural subject carries its full set into the new arrangement.

    Matches inside a clause with an ordering prefix as well. Qualified
    subsets and exclusions must retain the normal selection schema.
    """
    if (request.layout_operation_hint != "rearrange" or
            not (request.scene_context.get("focus_markers") or {}).get("dialogue_ref_set")):
        return False
    text = request.instruction.partition(" [dialogue_")[0].casefold()
    bare = re.search(r"(?:把|将)(?:它们|他们|她们|(?:这|那)些(?:物体|对象|物件))(?=按|排|摆|围|拼|布)"
                     r"|\b(?:arrange|rearrange|organize)\s+them(?=\s+(?:in|into|as|on|around|by)\b|[.!?]?$)", text)
    qualified = re.search(r"其中|只选|排除|除了|\b(?:only|except|excluding|subset|among|which|whose)\b", text)
    return bool(bare and not qualified)


def ordering_evidence(instruction):
    """Axis of traversal, distinct from a noun's spatial selection modifier."""
    text = instruction.casefold()
    axes = []
    patterns = [(r'一左一右(?=(?:地|的)?(?:排|摆))|从(?:左|西)(?:边|侧|方)?到(?:右|东)(?:边|侧|方)?|从(?:右|东)(?:边|侧|方)?到(?:左|西)(?:边|侧|方)?|(?:沿|按)(?:桌面)?(?:左右|东西)(?:方向)?|\b(?:left\s+to\s+right|right\s+to\s+left)\b', 'x'),
                (r'一前一后(?=(?:地|的)?(?:排|摆))|从(?:前|北)(?:面|侧|方)?到(?:后|南)(?:面|侧|方)?|从(?:后|南)(?:面|侧|方)?到(?:前|北)(?:面|侧|方)?|(?:沿|按)(?:桌面)?(?:前后|南北)(?:方向)?|\b(?:front\s+to\s+back|back\s+to\s+front)\b', 'y')]
    for pattern, axis in patterns:
        if re.search(pattern, text):
            axes.append(axis)
            text = re.sub(pattern, '', text)
    if len(set(axes)) != 1:
        return None, False
    # A destination after the layout predicate qualifies the *new row*, not
    # the members to select. Preserve modifiers in the subject, and don't
    # treat a sequencing adverb as an extremum. Remaining clauses, including
    # explicit exclusions, stay visible to the selector.
    text = re.sub(r'最后(?=(?:再|仅|只|请|\s)*(?:把|将|让|使))', '', text)
    text = re.sub(r'((?:把|将|让|使)[^,，。;；]+?)(?:排|摆|布|拼)(?:列|放)?(?:到|在)[^,，。;；]+', r'\1', text)
    text = re.sub(r'\b((?:in|into|as) (?:a |one |two )?(?:line|rows?|columns?))\s+'
                  r'(?:to the (?:left|right) of|in front of|behind|near)\s+[^,.;]+', r'\1', text)
    has_selector = bool(re.search(r'最左|最右|最前|最后(?!把)|左侧|右侧|前侧|后侧|左边|右边|前面|后面|靠近|最近|最远|\b(?:nearest|farthest|leftmost|rightmost)\b', text))
    return axes[0], not has_selector


def preserve_ordering(turn, request):
    """Do not conflate layout traversal with filtering away its members."""
    from ..errors import BrainError
    spec = turn.arrangement_spec
    if turn.status != 'accepted' or spec is None:
        return turn
    if (request.layout_order_only or whole_focus_layout(request)) and spec.selection_relations:
        raise BrainError('scene_layout_order_selection_conflict', 'understanding',
            '排列顺序被误解析为成员筛选', category='semantic_protocol', path='arrangement_spec.selection_relations')
    if request.layout_order_hint and spec.pattern.kind in {'line','alternating'}:
        if spec.pattern.axis not in {None,request.layout_order_hint}:
            raise BrainError('scene_layout_axis_conflict', 'understanding',
                '排列方向与用户明确方向不一致', category='semantic_protocol', path='arrangement_spec.pattern.axis')
        pattern = spec.pattern.model_copy(update={'axis':request.layout_order_hint})
        return turn.model_copy(update={'arrangement_spec':spec.model_copy(update={'pattern':pattern})})
    return turn
