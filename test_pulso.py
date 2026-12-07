import json, os, tempfile, unittest
from pathlib import Path
from datetime import date
from unittest.mock import patch
from fastapi import HTTPException
from engine import FIELDS, ROOT, breach
import service

class Hours(unittest.TestCase):
    def test_forecasts_use_only_closed_hours(self):
        from multi_model import alternatives, EPOCH
        from datetime import timedelta
        demo=json.loads((ROOT/"dist"/"demo.js").read_text().split("=",1)[1].rstrip(";\n"))
        cut=14
        real=service.archive()
        programs=service.program_archive()
        def past(i):
            key=str(EPOCH+timedelta(days=i//24))
            self.assertLess(key,demo["date"])
            return real[key][i%24],programs[key][i%24]
        closed=dict(demo,readings=demo["readings"][:cut])
        before=alternatives(closed,cut,None,past)
        after=alternatives(closed,cut,demo["next_plans"][0],past)
        events=[e for e in demo["next_issues"] if e["cut"]==cut]
        self.assertEqual(before,events[0]["models"])
        self.assertEqual(after,events[1]["models"])
        for name in ("SARIMAX","LightGBM"):
            self.assertEqual(len(before[name]),48-cut)
            self.assertTrue(all(isinstance(v,float) for v in before[name]))
            self.assertEqual(before[name][:24-cut],after[name][:24-cut])
            self.assertNotEqual(before[name][24-cut:],after[name][24-cut:])

    def test_full_day(self):
        demo=json.loads((ROOT/"dist"/"demo.js").read_text().split("=",1)[1].rstrip(";\n"))
        day=date.fromisoformat(demo["date"])
        prev={k:demo["previous"][k] for k in ("program",)+FIELDS}
        config=service.Opening(program=demo["program"],previous=prev,simulated=True)
        with tempfile.TemporaryDirectory() as tmp, patch.object(service,"DB",Path(tmp)/"test.db"), patch.dict(os.environ,{"WA_ENABLED":"false"}):
            service.setup()
            service.opening(day,config)
            service.opening(day,config)
            def measure(i):
                return service.Reading(**{k:demo["readings"][i][k] for k in FIELDS})
            with self.assertRaises(HTTPException):
                service.observe(day,1,measure(1))
            for i in range(24):
                for plan in demo.get("next_plans",[]):
                    if int(plan["received_at"][11:13])==i:
                        receipt=service.NextPlan(**plan)
                        service.next_program(day,receipt)
                        self.assertTrue(service.next_program(day,receipt)["duplicate"])
                        with self.assertRaises(HTTPException):
                            service.next_program(day,receipt.model_copy(update={"program":[1.]*24}))
                service.observe(day,i,measure(i))
                self.assertTrue(service.observe(day,i,measure(i))["duplicate"])
                state=service.view(day)
                self.assertEqual(state["forecasts"],demo["forecasts"][:i+2])
                self.assertEqual(len(state["readings"]),i+1)
            expected=[r["hour"] for r in demo["readings"] if breach(r["actual"],r["program"])]
            self.assertEqual([n["hour"] for n in state["notices"]],expected)
            self.assertEqual([len(f) for f in state["forecasts"]], list(range(24,-1,-1)))
            self.assertEqual(state["forecasts"][24],[])
            self.assertIn("/api/days/{day}/next-program",service.app.openapi()["paths"])
            if demo.get("next_issues"):
                self.assertEqual(state["preliminary"],demo["preliminary"])
                # Lo oficial no cambia; el retador en sombra se archiva aparte (test_ridge_v2) y el ElasticNet
                # se suma como comparador a "models" sin alterar los demás (test_elasticnet).
                self.assertTrue(all("sombra" in i for i in state["next_issues"]))
                oficial=[{k:(v if k!="models" else {m:c for m,c in v.items() if m!="ElasticNet"}) for k,v in i.items() if k!="sombra"}
                         for i in state["next_issues"]]
                self.assertEqual(oficial,demo["next_issues"])
                self.assertEqual(state["next_plans"],demo["next_plans"])

    def test_threshold(self):
        for actual in [95,100,105]:
            self.assertFalse(breach(actual,100))
        for actual in [94.99,105.01]:
            self.assertTrue(breach(actual,100))

if __name__=="__main__":
    unittest.main()

