"""Trace the next existing distance check. No parsing or inference in this diagnostic."""
from collections import Counter
from description44 import DEST,read,save,R,input_rows
from robot_agent_brain.v4.light_truth import measurement

def summary():
    totals={}
    for f in sorted(DEST.glob('*-?-P?.json')):
        rows=read(f)['changes']
        results=[]
        for entry in rows:
            r=entry["system"]
            if not (r and r["changed"] and r["admitted"]):continue
            step=r["normalized"]
            assert step["task"]=="PickAndPlace" and step["m"]=="relation"
            try:
                measurement(entry['text'],step,'placement_offset')
                error=None
            except ValueError as exc:error=str(exc)
            results.append(dict(idx=entry['idx'],text=entry["text"],admission_correct=r["after"],
                prior_action_authorization=entry['authorized'],measurement_error=error,wrong=r['wrong'],
                expected=entry['expected'],normalized=step))
        if results:
            def stats(part):
                return dict(n=len(part),correct=sum(t["admission_correct"] for t in part),
                     prior_action_rejected=sum(not t["prior_action_authorization"] for t in part),
                     distance_failures=Counter(t["measurement_error"]for t in part if t["measurement_error"]),
                     still_wrong=[t["idx"]for t in part if not t["admission_correct"] and t["prior_action_authorization"] and not t["measurement_error"]])
            totals[f.stem]=dict(all=stats(results),wrong=stats([r for r in results if not r["admission_correct"]]),rows=results)
    save(DEST/"distance_checks.json",totals)
    return totals
if __name__=="__main__":
    for key,row in summary().items():
        if not key.startswith("dev"):print(key,row["wrong"])

