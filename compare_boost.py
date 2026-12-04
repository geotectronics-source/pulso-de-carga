"""Reproduce the time-ordered boosting comparison and save the selected model."""
import argparse
import csv
import json
from datetime import date
from pathlib import Path
import numpy as np
from multi_model import EPOCH, WEATHER, calendar, seasonal_fit, tree_features
from engine import ROOT

BLOCKS = ["2026-06-01", "2026-08-01", "2026-10-01", "2026-11-01", "2026-12-03"]
SCOPES = ["Siguiente", "Hoy", "Mañana con programa", "Mañana preliminar"]
NAMES = ["LightGBM", "XGBoost", "CatBoost"]


def make(name, depth, rounds):
    if name == "LightGBM":
        from lightgbm import LGBMRegressor
        return LGBMRegressor(max_depth=depth, num_leaves=2**depth, n_estimators=rounds,
                             learning_rate=.06, n_jobs=3, random_state=42, verbosity=-1)
    if name == "XGBoost":
        from xgboost import XGBRegressor
        return XGBRegressor(max_depth=depth, n_estimators=rounds, learning_rate=.06,
                            tree_method="hist", n_jobs=3, random_state=42)
    from catboost import CatBoostRegressor
    return CatBoostRegressor(depth=depth, iterations=rounds, learning_rate=.06, thread_count=3,
                             random_seed=42, verbose=False, allow_writing_files=False)


def run(path):
    out = ROOT / "models"
    out.mkdir(exist_ok=True)
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    def index(s):
        return (date.fromisoformat(s)-EPOCH).days*24
    assert all(index(r["date"])+int(r["hour"])==i for i,r in enumerate(rows))
    a, p, holiday, *climate = np.array([[float(r[k]) for r in rows]
                                       for k in ("actual","program","es_feriado",*WEATHER)])
    n = len(a)
    bounds = list(map(index, BLOCKS))
    assert bounds[-1] == n
    week = np.full(n, np.nan)
    week[672:] = np.median([a[672-l:n-l] for l in (168,336,504,672)],axis=0)
    calendar_x = calendar(np.arange(n), holiday)
    pieces = []
    for ahead in range(1,49):
        o = np.arange(672, n-ahead+1)
        t = o+ahead-1
        tomorrow = t//24-o//24
        for plan in (True, False):
            take = (tomorrow <= 1) if plan else (tomorrow == 1)
            origin, target = o[take], t[take]
            last = origin-1
            base = (p if plan else week)[target]
            x = tree_features(target, target-last, np.full(len(base),plan), base, week[target],
                              a[last],p[last],[m[last] for m in climate],holiday[target])
            pieces.append((x, a[target]-base, origin, target, np.full(len(base),plan)))
    x, y, origin, target, scheduled = map(np.concatenate, zip(*pieces))
    next_day = target//24 != origin//24
    masks = [scheduled & (target==origin), scheduled & ~next_day, scheduled & next_day, ~scheduled]
    metrics, rankings = [], {}
    configs = [(4,64), (6,128)]
    def record(block, name, config, test, err):
        for scope, mask in zip(SCOPES,masks):
            values = err[mask[test]]
            metrics.append(dict(block=block, model=name, config=config, scope=scope,
                                n=len(values), mae=float(np.abs(values).mean()),
                                bias=float(values.mean()), rmse=float(np.sqrt(np.mean(values**2)))))
    for b, (begin,end) in enumerate(zip(bounds,bounds[1:])):
        train = np.flatnonzero(target<begin)
        train = np.sort(np.random.default_rng(42).choice(train,min(len(train),90000),replace=False))
        test = np.flatnonzero((origin>=begin)&(origin<end-24))
        for name in NAMES:
            choices = [rankings[name][0]] if b==3 else range(len(configs))
            for j in choices:
                model = make(name,*configs[j])
                model.fit(x[train],y[train])
                record(b,name,j,test,model.predict(x[test])-y[test])
                print("Bloque",b,name,configs[j],flush=True)
                if b==3 and name==winner:
                    dest = str(out/"trees.model")
                    if name=="LightGBM":
                        model.booster_.save_model(dest)
                    else:
                        model.save_model(dest)
        if b==2:
            for name in NAMES:
                scores=[]
                for j in range(len(configs)):
                    subset=[r for r in metrics if r["model"]==name and r["config"]==j]
                    def pooled(scope):
                        group=[r for r in subset if r["scope"]==scope]
                        return sum(r["mae"]*r["n"] for r in group)/sum(r["n"] for r in group)
                    scores.append(float(np.mean([pooled(s) for s in SCOPES[1:]])))
                best=int(np.argmin(scores))
                rankings[name]=[best,scores[best]]
            winner=min(rankings,key=lambda k:rankings[k][1])
            print("Selección congelada antes de prueba",rankings,winner,flush=True)
    begin=bounds[3]
    seasonal={key:seasonal_fit((a-base)[start:begin],calendar_x[start:begin])
              for key,start,base in [("program",0,p),("median",672,week)]}
    holiday_hours={}
    for i in np.flatnonzero(holiday):
        holiday_hours.setdefault(str(i//24),int(i%24))
    (out/"config.json").write_text(json.dumps(dict(winner=winner,valid_from_hour=begin,
                    seasonal=seasonal,holiday_hours=holiday_hours)),encoding="utf8")
    (out/"comparison.json").write_text(json.dumps(dict(configs=configs, rankings=rankings,
                    blocks=BLOCKS,metrics=metrics),ensure_ascii=False,indent=2),encoding="utf8")
    (out/"program_history.json").write_text(json.dumps({rows[i]["date"]:p[i:i+24].tolist()
                                      for i in range(0,n,24)}))
    print("Finalizado",winner,flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("csv",type=Path)
    run(parser.parse_args().csv)
