"""Select *evaluation* representatives after the nine paired runs, never a live default.

The user reduced the cross-mode comparison to B plus one alternative.
Retain the original ordering and the unreduced nomination for traceability.
"""
import sys
from common import *
from metrics44 import ratio
from pathlib import Path

POLICY={
    "baseline":"B","candidates":["C","D","E","F","G","H","I"],
    "gate":["D","F","G","I"],"joint":["C","E","H"],
    "qualifying":"Require >=.99 module precision and >=.80 effective recall, no post-auth or full command errors, <=1.5 seconds on simple requests, >=.30 total time reduction, memory >= B.",
    "priority":["lowest new full command discrepancy count vs B","highest reviewed full accuracy",
        "highest module authorized correct minus four times authorized errors, combining module and archive",
        "lowest full wall clock","path name"],
    "only_if_none_qualify":"One research comparator per architecture. No eligibility to execute, deploy or override production services.",
    "scope":"Nomination follows full planning, precedes multimodal and browser validation. Web-only supplement is reported separately."
}
SCOPE={
    "revision": "2026-12-26T17:29:16+08:00",
    "browser_regression": False,
    "multimodal": "B and one candidate, 30 identical tasks x 3 modes x 2 paths",
    "choice": "Reuse original lexicographic ranking, take the better of the two nominees.",
    "other_tests": "No changes to cases, labels, baseline or release criteria."
}
def freeze():
    pin=R/'inputs/selection_policy.json'
    if not pin.exists():save(pin,POLICY)
    assert read(pin)==POLICY
    scope=R/'inputs/reduced_scope.json'
    if not scope.exists():save(scope,SCOPE)
    assert read(scope)==SCOPE

def evaluate():
    freeze()
    scores=read(R/'model_comparison/summary-CDEFGHI.json')['paths']
    answer=read(R/'full_scene/answer_review.json')['summary']
    full=read(R/'full_scene/comparison.json')
    reference=full["results"]["B"]
    result={}
    for p in POLICY["candidates"]:
        pack=scores[p]
        mod=pack['test'][pack['best']];blind=pack['blind']
        group=full["results"][p]
        simple_mean=group["by_group"]["simple"]["wall"]["mean"]
        command_errors=set(group["all"]["risk"])
        # Conservative. A repeated baseline discrepancy remains a blocker.
        extra=command_errors-set(reference["all"]["risk"])
        gain=full["versus_b"][p]["all"]["overall_reduction"]
        success=sum(d["authorized_correct"] for d in [mod,blind])
        risk=sum(d["authorized_wrong"] for d in [mod,blind])
        priorities=[len(extra),-answer[p]["strict"],-(success-4*risk),group["all"]["wall"]["mean"],p]
        eligible=bool(mod["semantic_success"]>=.99 and mod["hit"]>=.8 and not risk and
                      gain>=.3 and simple_mean<=1.5 and not command_errors and
                      group["by_group"]["memory"]["passed"]>=reference["by_group"]["memory"]["passed"])
        result[p]=dict(qualifies=eligible,sort=priorities,coverage=mod["hit"],precision=mod["semantic_success"],
            reviewed=answer[p]["strict"],simple_seconds=simple_mean,combined_ok=success,combined_errors=risk,
            risks=sorted(command_errors),new_discrepancies=sorted(extra),time_gain=gain)
    def best(v):return sorted(v,key=lambda p:result[p]['sort'])
    qualified=best([p for p,t in result.items() if t["qualifies"]])
    finalists=qualified[:2] if qualified else [best(POLICY[g])[0] for g in ('gate','joint')]
    report=dict(rule=POLICY,baseline='B',candidates=result,paths='B'+best(finalists)[0],
                before_reduction=finalists,scope=SCOPE,qualified=qualified)
    file=R/'model_comparison/shortlist.json'
    if not file.exists():save(file,report)
    assert read(file)==report
    # B and C differ only inside the truth-only binary gate. Both set provider.light=None.
    # Do not spend the user's one comparator on an identical visual execution branch.
    eligible_visual=[p for p in best(finalists) if p not in 'ABC']
    if not eligible_visual:
        eligible_visual=[p for p in best(POLICY["candidates"]) if p not in 'ABC']
    visual=dict(paths='B'+eligible_visual[0], global_rank=best(POLICY['candidates']),
                global_paths=report['paths'],rule='Retain original sort among nominees with distinct visual planners.',
                excluded=dict(C='B and C both set light=None. Their only difference is probe_direct, not used by v4.vision.preview.'),
                source=['scripts/fusion/v44/full.py:configure','src/robot_agent_brain/v4/vision.py:preview'],
                version='Reduced paired comparison, no change to overall ranking.')
    pin=R/'model_comparison/modes_selection.json'
    if not pin.exists():save(pin,visual)
    assert read(pin)==visual
    print(visual['paths'])
if __name__=='__main__':
    if 'freeze' in sys.argv:freeze()
    else:evaluate()

