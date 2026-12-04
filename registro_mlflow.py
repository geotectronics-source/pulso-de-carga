"""Publish evaluated Pulso models to MLflow, then materialize a pinned release."""
import argparse
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAMES = ("Ridge", "SARIMAX", "LightGBM")
ALIAS = "operativo"
FILES = {"Ridge": ("weights.json","next_weights.json"),
         "SARIMAX": ("seasonal.json",), "LightGBM": ("tree.json","trees.model")}


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def write(path, value):
    path.write_text(json.dumps(value, sort_keys=True, ensure_ascii=False), encoding="utf8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stage(name, folder, root):
    if name == "Ridge":
        for filename in FILES[name]:
            shutil.copyfile(root/filename, folder/filename)
    else:
        config = read(root/"models"/"config.json")
        common = {k:config[k] for k in ("valid_from_hour","holiday_hours")}
        if name == "SARIMAX":
            write(folder/"seasonal.json", dict(common, seasonal=config["seasonal"]))
        else:
            if config["winner"] != name:
                raise ValueError("El modelo de árboles y el catálogo de evaluación difieren.")
            write(folder/"tree.json",dict(common,winner=name))
            shutil.copyfile(root/"models"/"trees.model", folder/"trees.model")


def hashes(name, folder):
    return {key:digest((folder/key).read_bytes()) for key in FILES[name]}


def publish(client, root):
    import mlflow
    from mlflow.exceptions import MlflowException
    from mlflow.models import Model
    catalog = read(root/"models"/"benchmark_mlflow.json")
    exp = mlflow.set_experiment("Pulso - Demanda SNI")
    for name in NAMES:
        registered = "Pulso-"+name
        item = catalog["modelos"][name]
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            stage(name,folder,root)
            if hashes(name,folder) != item["sha256"]:
                raise ValueError(f"{name}: los pesos no corresponden a la evaluación del catálogo.")
            info = dict(item,datos=catalog["datos"], modelo=name, formato=1)
            fingerprint = digest(json.dumps(info,sort_keys=True).encode())
            try:
                client.create_registered_model(registered,description=item["uso"])
            except MlflowException as exc:
                if exc.error_code != "RESOURCE_ALREADY_EXISTS":
                    raise
            versions = client.search_model_versions(f"name = '{registered}' AND tags.huella = '{fingerprint}'")
            if versions:
                version = versions[0]
            else:
                with mlflow.start_run(experiment_id=exp.experiment_id,run_name=name) as run:
                    mlflow.log_params(dict(item["parametros"], **catalog["datos"]))
                    mlflow.log_metrics(item["metricas"])
                    mlflow.set_tags({"familia":name,"uso":item["uso"],"huella":fingerprint,
                                     "origen":"Evaluación histórica reproducida de Pulso"})
                    write(folder/"ficha.json",info)
                    model = Model(run_id=run.info.run_id,artifact_path="modelo")
                    model.add_flavor("pulso",formato=1,familia=name)
                    model.save(str(folder/"MLmodel"))
                    mlflow.log_artifacts(str(folder),"modelo")
                    version = client.create_model_version(registered,mlflow.get_artifact_uri("modelo"),
                                    run_id=run.info.run_id,tags={"huella":fingerprint})
            if ALIAS not in client.get_registered_model(registered).aliases:
                client.set_registered_model_alias(registered,ALIAS,version.version)
            print(f"{registered} v{version.version}",flush=True)


def activate(client, releases):
    import mlflow
    ids = {n:str(client.get_model_version_by_alias("Pulso-"+n,ALIAS).version) for n in NAMES}
    releases.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=releases) as temp:
        staging=Path(temp)/"release"
        (staging/"models").mkdir(parents=True)
        fingerprints={}
        specs={}
        for name,v in ids.items():
            registered="Pulso-"+name
            mv=client.get_model_version(registered,v)
            dest=Path(temp)/name
            dest.mkdir()
            folder=Path(mlflow.artifacts.download_artifacts(artifact_uri=f"models:/{registered}/{v}",dst_path=str(dest)))
            info=read(folder/"ficha.json")
            fingerprint=digest(json.dumps(info,sort_keys=True).encode())
            if (info["formato"]!=1 or info["modelo"]!=name or hashes(name,folder)!=info["sha256"]
                    or fingerprint!=mv.tags.get("huella")):
                raise ValueError(f"Artefactos incompatibles en {registered} v{v}")
            fingerprints[name]=fingerprint
            if name=="Ridge":
                for key in FILES[name]:
                    shutil.copyfile(folder/key,staging/key)
            else:
                specs[name]=read(folder/FILES[name][0])
                if name=="LightGBM":
                    shutil.copyfile(folder/"trees.model",staging/"models"/"trees.model")
        sar,tree=specs["SARIMAX"],specs["LightGBM"]
        if any(sar[k]!=tree[k] for k in ("valid_from_hour","holiday_hours")):
            raise ValueError("SARIMAX y LightGBM requieren calendarios y vigencias compatibles.")
        write(staging/"models"/"config.json",{**sar,"winner":tree["winner"]})
        release_id=digest(json.dumps([ids,fingerprints],sort_keys=True).encode())
        manifest=dict(id=release_id,versions=ids)
        if not (releases/release_id).exists():
            staging.rename(releases/release_id)
        pointer=Path(temp)/"active.json"
        write(pointer,manifest)
        pointer.replace(releases/"active.json")
    print(json.dumps(manifest),flush=True)


if __name__=="__main__":
    from filelock import FileLock
    from mlflow.tracking import MlflowClient
    parser=argparse.ArgumentParser()
    parser.add_argument("accion",choices=["inicializar","activar"],nargs="?",default="inicializar")
    parser.add_argument("--directorio",type=Path,default=ROOT)
    args=parser.parse_args()
    releases=Path(os.environ["PULSO_RELEASES_DIR"])
    releases.mkdir(parents=True,exist_ok=True)
    with FileLock(str(releases/".registro.lock"),timeout=180):
        client=MlflowClient()
        if args.accion=="inicializar":
            publish(client,args.directorio)
        activate(client,releases)
