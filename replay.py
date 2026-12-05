"""Feed a simulated day to the live FastAPI endpoints using the standard library."""
import argparse
import json
import os
import time
from urllib.request import Request, urlopen
from engine import ROOT, FIELDS


def send(path,payload):
    req=Request("http://127.0.0.1:8000/api/days/"+path, data=json.dumps(payload).encode(),
                headers={"Content-Type":"application/json",
                         **({"X-Pulso-Token":tok} if (tok:=os.environ.get("PULSO_OPERADOR_TOKEN")) else {})},
                method="PUT")
    with urlopen(req,timeout=10) as res:
        return json.load(res)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--seconds",type=float,default=2)
    args=parser.parse_args()
    demo=json.loads((ROOT/"dist"/"demo.js").read_text().split("=",1)[1].rstrip(";\n"))
    previous={k:demo["previous"][k] for k in ("program",)+FIELDS}
    day=demo["date"]
    send(day,{"program":demo["program"],"previous":previous,"simulated":True})
    for r in demo["readings"]:
        for plan in demo.get("next_plans",[]):
            if int(plan["received_at"][11:13])==r["hour"]:
                send(f"{day}/next-program",plan)
        print(r["hour"],send(f'{day}/hours/{r["hour"]}',{k:r[k] for k in FIELDS}),flush=True)
        time.sleep(max(0,args.seconds))

