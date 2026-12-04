"""Reproduce the two-day demonstration and time-ordered feature comparison."""
import argparse
import json
from collections import defaultdict
from datetime import date,timedelta
from pathlib import Path
import numpy as np
from engine import ROOT,predict
from train import csv_rows,train,write_demo
from horizon import GROUPS,preliminary,issue_next,stamp
from multi_model import EPOCH, alternatives

def compare(rows):
    dates=np.array([r["date"] for r in rows])
    a,p,temp,cloud,sun,wind,h=np.array([[r[k] for k in ("actual","program","temperature","cloud","radiation","wind","hour")] for r in rows]).T
    err=a/p-1
    periods=[("2026-06-01","2026-08-01"),("2026-08-01","2026-10-01"),("2026-10-01","2026-11-01"),("2026-11-01","2026-12-03")]
    acc=defaultdict(lambda:[0.,0])
    weights={k:{} for k in GROUPS}
    for lead in range(1,49):
        for tomorrow in (False,True):
            target=np.arange(lead,len(a))
            issue=target-lead+1
            target=target[target//24-issue//24==int(tomorrow)]
            if not len(target):continue
            last=target-lead
            issue=last+1
            phase=h[target]*2*np.pi/24
            x=np.c_[np.ones(len(last)),10*err[last],(temp[last]-23)/8,(cloud[last]-50)/40,sun[last]/800,wind[last]/6,np.sin(phase),np.cos(phase),p[target]/p[last]-1]
            for b,(start,stop) in enumerate(periods):
                fit=dates[target]<start
                end_issue=str(date.fromisoformat(stop)-timedelta(days=1))
                test=(dates[issue]>=start)&(dates[issue]<end_issue)
                i=target[test]
                estimates={"AMM":p[i]}
                if tomorrow:
                    assert np.all(i-168<issue[test])
                    lag=np.stack([a[i-168*week] for week in (1,2,3,4)])
                    estimates.update(semana=lag[0],mediana=np.median(lag,axis=0))
                for name,cols in GROUPS.items():
                    xt=x[fit][:,cols]
                    pen=2*np.eye(len(cols));pen[0,0]=0
                    coeff=np.linalg.solve(xt.T@xt+pen,xt.T@err[target[fit]])
                    estimates[name]=np.round(np.maximum(0,p[i]*(1+x[test][:,cols]@coeff)),1)
                    if tomorrow and b==3:weights[name][str(lead)]=coeff.tolist()
                for name,v in estimates.items():
                    scopes=["mañana"] if tomorrow else ["hoy"]+(["siguiente"] if lead==1 else [])
                    for scope in scopes:
                        bucket=acc["prueba" if b==3 else "validación",scope,name]
                        bucket[0]+=float(abs(v-a[i]).sum());bucket[1]+=len(i)
    scores=[dict(period=k[0],scope=k[1],model=k[2],mae=v[0]/v[1],n=v[1]) for k,v in acc.items()]
    choice=min((s for s in scores if s['period']=='validación' and s['scope']=='mañana' and s['model'] in GROUPS),key=lambda s:s['mae'])['model']
    return scores,dict(group=choice,weights=weights[choice],trained_through="2026-10-31")

def build(path):
    rows=csv_rows(path)
    scores,tomorrow=compare(rows)
    keep=[r for r in rows if r["date"]<"2026-11-01"]
    today=train(keep)
    hist=defaultdict(list)
    for r in rows:hist[r["date"]].append(r)
    demo_date=date(2026,11,29)
    date_key=str(demo_date)
    next_day=str(demo_date+timedelta(days=1))
    # Load only dates strictly before the emission date for the weekly baseline.
    actuals={day:[r["actual"] for r in readings] for day,readings in hist.items()}
    next_state=dict(date=date_key,previous=hist["2026-11-28"][-1],readings=hist[date_key],program=[r["program"] for r in hist[date_key]],
                    preliminary=preliminary(demo_date,lambda d:actuals.get(str(d))),next_plans=[],next_issues=[])
    plan=dict(version="V1",received_at=date_key+"T14:30:00-06:00",program=[r["program"] for r in hist[next_day]])
    for cut in range(24):
        issue_next(next_state,cut,tomorrow,plan if cut>=15 else None)
        if cut==14:
            next_state["next_plans"].append(plan)
            issue_next(next_state,cut,tomorrow,plan,plan["received_at"])
    if (ROOT/"models"/"config.json").exists():
        def past(i):
            key=str(EPOCH+timedelta(days=i//24))
            row=hist[key][i%24]
            return row["actual"],row["program"]
        for event in next_state["next_issues"]:
            event["models"]=alternatives(next_state,event["cut"],plan if event["version"] else None,past)
    extras={k:next_state[k] for k in ("preliminary","next_issues","next_plans")}
    extras.update(next_date=next_day,reception_demo=True,today_version="V1")
    (ROOT/"weights.json").write_text(json.dumps(today))
    (ROOT/"next_weights.json").write_text(json.dumps(tomorrow))
    (ROOT/"history_actual.json").write_text(json.dumps(actuals))
    (ROOT/"evaluation.json").write_text(json.dumps(dict(source="AMM y clima histórico nacional",train_end="2026-10-31",next_group=tomorrow["group"],metrics=scores),ensure_ascii=False,indent=2),encoding="utf8")
    write_demo([r for r in rows if r["date"]<=date_key],today,"historical",
               "Clima nacional de la última hora cerrada. Entrenamiento con demanda histórica del AMM hasta el 31/10/2026.",extras)
    print(tomorrow["group"])
    for s in scores:print(s["period"],s["scope"],s["model"],round(s["mae"],3),s["n"])

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("csv",type=Path)
    build(parser.parse_args().csv)
