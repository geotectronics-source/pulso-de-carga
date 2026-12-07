"""Associate weights with their chronological evaluations before publication."""
import argparse
import csv
from collections import defaultdict
from pathlib import Path
import tempfile
from registro_mlflow import ROOT, digest, hashes, read, stage, write

SCOPES={"siguiente":"siguiente","próxima hora":"siguiente","hoy":"hoy",
        "mañana":"manana_programa","mañana con programa":"manana_programa","mañana preliminar":"manana_preliminar"}


def prepare(dataset, sarimax_scores):
    ridge=read(ROOT/"evaluation.json")
    boosting=read(ROOT/"models"/"comparison.json")
    choice,score=boosting["rankings"]["LightGBM"]
    depth,rounds=boosting["configs"][choice]
    models={
        "Ridge":dict(uso="Proyección vigente con programa AMM", parametros=dict(alpha=2,grupo=ridge["next_group"])),
        "SARIMAX":dict(uso="Proyección preliminar antes del programa",parametros=dict(orden="(1,0,0)",orden_estacional="(1,0,0,24)",armonicos_diarios=4,armonicos_semanales=3)),
        "LightGBM":dict(uso="Comparación con las proyecciones vigentes",parametros=dict(profundidad=depth,arboles=rounds,tasa_aprendizaje=.06,semilla=42))
    }
    groups=defaultdict(lambda:[0.,0])
    def add(name,phase,scope,total,n):
        group=groups[name,phase,SCOPES[scope.lower()]]
        group[0]+=total
        group[1]+=n
    for row in ridge["metrics"]:
        if row["model"]=="con_clima":
            add("Ridge","prueba" if row["period"]=="prueba" else "validacion",row["scope"],row["mae"]*row["n"],row["n"])
    for row in boosting["metrics"]:
        if row["model"]=="LightGBM" and row["config"]==choice:
            add("LightGBM","prueba" if row["block"]==3 else "validacion",row["scope"],row["mae"]*row["n"],row["n"])
    with sarimax_scores.open(encoding="utf8",newline="") as f:
        for row in csv.DictReader(f):
            if row["model"]=="SARIMAX":
                add("SARIMAX","prueba" if row["b"]=="3" else "validacion",row["scope"],float(row["ae"]),int(row["n"]))
    for name,item in models.items():
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            stage(name,folder,ROOT)
            item["sha256"]=hashes(name,folder)
        metrics={}
        for (family,phase,scope),(total,n) in groups.items():
            if name==family:
                metrics[f"{phase}.mae_mw.{scope}"]=total/n
                metrics[f"{phase}.n.{scope}"]=n
        if name=="LightGBM":
            metrics["validacion.mae_seleccion_mw"]=score
        if "prueba.mae_mw.siguiente" not in metrics:
            raise ValueError(f"Falta la evaluación de {name}")
        item["metricas"]=metrics
    # ElasticNet (F2c, opcional): solo su huella, que registro_mlflow compara al publicar; el resto de su
    # entrada sale de models/elasticnet.json (catalogo_elasticnet).
    elasticnet=ROOT/"models"/"elasticnet.json"
    if elasticnet.exists():
        models["ElasticNet"]=dict(sha256={"elasticnet.json":digest(elasticnet.read_bytes())})
    data=dict(sha256_csv=digest(dataset.read_bytes()),fin_entrenamiento=ridge["train_end"],
              emision_prueba_desde="2026-11-01",emision_prueba_hasta="2026-12-01",unidad="MW")
    write(ROOT/"models"/"benchmark_mlflow.json",dict(datos=data,modelos=models))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("historico",type=Path)
    parser.add_argument("evaluacion_sarimax",type=Path)
    args=parser.parse_args()
    prepare(args.historico,args.evaluacion_sarimax)
