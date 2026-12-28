from common import R,save
from robot_agent_brain.semantics.action_language import evidence, motion_conflict, prohibited_actions, _NEGATIVE_SCOPE
def run():
    probes=[]
    for t in ['把曲别针放在收纳筐前方','把回形针放在收纳筐前方','把曲别针放到货架上','把回形针放到货架上','别把回形针放到货架上']:
        signals=evidence(t)
        probes.append(dict(text=t,signals=signals,conflict=motion_conflict(t,set(signals)),
                           negative_matches=[m.group(0) for m in _NEGATIVE_SCOPE.finditer(t)],
                           prohibited=str(prohibited_actions(t))))
    save(R/"classification/authorization-pairs.json",probes)
    return probes
if __name__=='__main__':run()
