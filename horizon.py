"""Calendar-day forecasts; timestamps are local to Guatemala (UTC-6)."""
from datetime import date, datetime, time, timedelta, timezone
from statistics import median
import json
from engine import ROOT, features

GT=timezone(timedelta(hours=-6))
GROUPS={
    "hora":[0,6,7],
    "operativa":[0,1,6,7,8],
    "con_clima":list(range(9)),
}

def stamp(day, cut):
    return (datetime.combine(day,time(),GT)+timedelta(hours=cut)).isoformat(timespec="seconds")

def preliminary(day, lookup):
    target=day+timedelta(days=1)
    weeks=[lookup(target-timedelta(weeks=i)) for i in range(1,5)]
    if any(row is None or len(row)!=24 for row in weeks):
        return None
    return [round(median(values),2) for values in zip(*weeks)]

def load_next(root=ROOT):
    return json.loads((root/"next_weights.json").read_text())

def issue_next(state, cut, weights, plan=None, issued=None):
    day=date.fromisoformat(state["date"])
    assert 0<=cut<24
    when=issued or stamp(day,cut)
    corrected=None
    if plan:
        last=state["readings"][cut-1] if cut else state["previous"]
        corrected=[]
        for h,value in enumerate(plan["program"]):
            lead=25+h-cut
            x=features(last,h,value)
            w=weights["weights"][str(lead)]
            adjustment=sum(k*x[j] for k,j in zip(w,GROUPS[weights["group"]],strict=True))
            corrected.append(round(max(0,value*(1+adjustment)),1))
    state["next_issues"].append(dict(cut=cut,issued=when,version=plan["version"] if plan else None,corrected=corrected))
