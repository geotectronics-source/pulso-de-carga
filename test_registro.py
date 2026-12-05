"""Run with the Python 3.12 dependencies pinned in Dockerfile.mlflow."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import mlflow
from mlflow.tracking import MlflowClient
from registro_mlflow import (COMPARACION, EVALUACIONES_LLM, EXPERIMENTO_ASISTENTE, EXPERIMENTO_MODELOS, NAMES, ROOT,
                             activate, importar_evaluaciones_llm, importar_linea_base, publish, ronda_de)
from model_release import current_release, model_root


def _registro(base):
    """Registro MLflow desechable (sqlite + artefactos en una carpeta temporal), sin red."""
    uri="sqlite:///"+(base/"mlflow.db").as_posix()
    client=MlflowClient(tracking_uri=uri)
    for name in (EXPERIMENTO_MODELOS,EXPERIMENTO_ASISTENTE):
        client.create_experiment(name,artifact_location=(base/"artifacts"/name.replace(" ","")).as_uri())
    return uri,client


class EvidenciaImportada(unittest.TestCase):
    """«inicializar» lleva al MLflow de Compose la evidencia que git sí versiona."""

    def test_rondas_desde_el_nombre_del_archivo(self):
        casos={("evaluacion_llm_simulada.json","simulado","principal"):"unica",
               ("evaluacion_llm_real_v1_linea_base.json","real","principal"):"v1_linea_base",
               ("evaluacion_llm_real_v2_intermedia.json","real","principal"):"v2_intermedia",
               ("evaluacion_llm_real_control_v2_intermedia.json","real","control"):"v2_intermedia",
               ("evaluacion_llm_real.json","real","principal"):"final",
               ("evaluacion_llm_real_control.json","real","control"):"final"}
        for args,ronda in casos.items():
            self.assertEqual(ronda_de(*args),ronda,args)

    def test_importa_evaluaciones_llm_fieles_e_idempotentes(self):
        archivos=sorted((ROOT/EVALUACIONES_LLM).glob("evaluacion_llm_*.json"))
        self.assertGreaterEqual(len(archivos),6)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            uri,client=_registro(Path(tmp))
            with patch.dict("os.environ",{"MLFLOW_TRACKING_URI":uri}):
                primera=importar_evaluaciones_llm(client,ROOT)
                segunda=importar_evaluaciones_llm(client,ROOT)
            esperadas=sum(len(json.loads(a.read_text(encoding="utf-8"))["corridas"]) for a in archivos)
            self.assertEqual(len(primera),esperadas)
            self.assertTrue(all(nueva for _,_,nueva in primera))
            self.assertFalse(any(nueva for _,_,nueva in segunda))
            self.assertEqual([r for _,r,_ in primera],[r for _,r,_ in segunda])
            exp=client.get_experiment_by_name(EXPERIMENTO_ASISTENTE)
            runs=client.search_runs([exp.experiment_id],max_results=1000)
            self.assertEqual(len(runs),esperadas)
            por_clave={(r.data.tags["evidencia"],r.data.tags["modelo"]):r for r in runs}
            self.assertEqual(len(por_clave),esperadas)
            rondas=set()
            for archivo in archivos:
                out=json.loads(archivo.read_text(encoding="utf-8"))
                conjunto=out.get("conjunto") or "principal"
                for c in out["corridas"]:
                    run=por_clave[((EVALUACIONES_LLM/archivo.name).as_posix(),c["modelo"])]
                    tags=run.data.tags
                    self.assertEqual((tags["modo"],tags["conjunto"],tags["rol"],tags["commit"]),
                                     (out["modo"],conjunto,c["rol"],out["commit"]))
                    rondas.add((tags["modo"],tags["ronda"]))
                    # Métricas tal como se registraron (las nulas no se registran, como en evaluar_llm.py).
                    esperado={k:float(v) for k,v in c["metricas"].items() if isinstance(v,(int,float))}
                    self.assertEqual(run.data.metrics,esperado)
                    self.assertEqual(run.data.params,{"modelo":c["modelo"],"modo":out["modo"],
                                                      "preguntas_sha256":out["preguntas_sha256"],"n":str(c["n"]),
                                                      "jornada":out["estado"]["jornada"],"rol":c["rol"],
                                                      "conjunto":conjunto})
                    self.assertEqual(run.info.start_time,
                                     int(datetime.fromisoformat(out["generado"]).timestamp()*1000))
            self.assertTrue({("simulado","unica"),("real","v1_linea_base"),("real","v2_intermedia"),
                             ("real","final")}<=rondas)
            # Los modos se pueden ver por separado (filtro por tag), y el detalle va como artefacto.
            simulados=client.search_runs([exp.experiment_id],filter_string="tags.modo = 'simulado'")
            self.assertEqual({r.data.tags["modelo"] for r in simulados},
                             {"simulado/preciso","simulado/con-errores"})
            detalle=mlflow.artifacts.load_dict(simulados[0].info.artifact_uri+"/evaluacion_detalle.json")
            self.assertEqual(detalle["modelo"],simulados[0].data.tags["modelo"])
            self.assertTrue(detalle["detalle"])

    def test_no_duplica_la_corrida_original_de_evaluar_llm(self):
        archivo=ROOT/EVALUACIONES_LLM/"evaluacion_llm_simulada.json"
        out=json.loads(archivo.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base=Path(tmp)
            uri,client=_registro(base)
            # Simula el mlflow.db donde evaluar_llm.py registró: la corrida original ya existe.
            exp=client.get_experiment_by_name(EXPERIMENTO_ASISTENTE)
            original=client.create_run(exp.experiment_id,run_name=out["mlflow"]["corridas"][0]["nombre"])
            out["mlflow"]["corridas"][0]["run_id"]=original.info.run_id
            (base/EVALUACIONES_LLM).mkdir(parents=True)
            (base/EVALUACIONES_LLM/archivo.name).write_text(json.dumps(out),encoding="utf-8")
            with patch.dict("os.environ",{"MLFLOW_TRACKING_URI":uri}):
                hechas=importar_evaluaciones_llm(client,base)
            self.assertEqual([(r==original.info.run_id,n) for _,r,n in hechas],[(True,False),(False,True)])
            self.assertEqual(client.get_run(original.info.run_id).data.tags["ronda"],"unica")
            self.assertEqual(importar_evaluaciones_llm(client,base/"sin_evidencia"),[])

    def test_linea_base_amm_como_corrida_propia(self):
        fila=next(f for f in json.loads((ROOT/COMPARACION).read_text(encoding="utf-8"))["tabla"]
                  if f["modelo"]=="AMM / mediana" and f["variante"]=="base")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            uri,client=_registro(Path(tmp))
            with patch.dict("os.environ",{"MLFLOW_TRACKING_URI":uri}):
                rid,nueva=importar_linea_base(client,ROOT)
                self.assertEqual(importar_linea_base(client,ROOT),(rid,False))
            self.assertTrue(nueva)
            run=client.get_run(rid)
            self.assertEqual((run.data.tags["tipo"],run.data.tags["modelo"]),("línea base","AMM / mediana"))
            self.assertEqual(run.data.metrics["prueba.mae_mw.siguiente"],fila["metricas"]["siguiente"]["mae"])
            self.assertEqual(run.data.metrics["prueba.n.manana_preliminar"],
                             fila["metricas"]["manana_preliminar"]["n"])


class Registro(unittest.TestCase):
    def test_corrida_de_origen_borrada_no_impide_inicializar(self):
        """Si alguien borra en la interfaz de MLflow la corrida de origen de una versión registrada,
        volver a publicar no falla (MLflow rechaza etiquetar corridas borradas) y la activación sigue."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base=Path(tmp)
            uri="sqlite:///"+(base/"mlflow.db").as_posix()
            with patch.dict("os.environ",{"MLFLOW_TRACKING_URI":uri,"PULSO_RELEASES_DIR":str(base/"releases")}):
                client=MlflowClient(tracking_uri=uri)
                client.create_experiment(EXPERIMENTO_MODELOS,artifact_location=(base/"artifacts").as_uri())
                publish(client,ROOT)
                activate(client,base/"releases")
                first=current_release()
                ridge=client.get_model_version_by_alias("Pulso-Ridge","operativo")
                client.delete_run(ridge.run_id)
                with self.assertRaises(mlflow.exceptions.MlflowException):   # lo que hacía fallar «inicializar»
                    client.set_tag(ridge.run_id,"modo","real")
                with patch("sys.stderr") as err:
                    publish(client,ROOT)
                self.assertIn("no se etiqueta","".join(str(c.args[0]) for c in err.write.call_args_list))
                activate(client,base/"releases")
                self.assertEqual(current_release(),first)
                self.assertEqual(client.get_run(ridge.run_id).info.lifecycle_stage,"deleted")
                for name in NAMES:
                    self.assertEqual(len(client.search_model_versions(f"name = 'Pulso-{name}'")),1)

    def test_publicar_activar_y_conservar_jornadas(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base=Path(tmp)
            uri="sqlite:///"+(base/"mlflow.db").as_posix()
            with patch.dict("os.environ",{"MLFLOW_TRACKING_URI":uri,"PULSO_RELEASES_DIR":str(base/"releases")}):
                client=MlflowClient(tracking_uri=uri)
                client.create_experiment("Pulso - Demanda SNI",artifact_location=(base/"artifacts").as_uri())
                publish(client,ROOT)
                publish(client,ROOT)
                activate(client,base/"releases")
                first=current_release()
                self.assertEqual(first["versions"],{n:"1" for n in NAMES})
                for name in NAMES:
                    versions=client.search_model_versions(f"name = 'Pulso-{name}'")
                    self.assertEqual(len(versions),1)
                    run=client.get_run(versions[0].run_id)
                    self.assertEqual(run.data.metrics["prueba.n.siguiente"],744)
                    # Cada predictor se evalúa por separado y se distingue por tags.
                    self.assertEqual((run.data.tags["tipo"],run.data.tags["modelo"],run.data.tags["modo"]),
                                     ("evaluación del predictor",name,"real"))
                # A second registry version of the same tested weights isolates alias behavior.
                old=client.get_model_version("Pulso-Ridge","1")
                new=client.create_model_version(old.name,old.source,run_id=old.run_id,tags=old.tags)
                client.set_registered_model_alias(old.name,"operativo",new.version)
                activate(client,base/"releases")
                self.assertEqual(current_release()["versions"]["Ridge"],"2")
                self.assertNotEqual(first["id"],current_release()["id"])
                for release in [first,current_release()]:
                    root=model_root(release)
                    self.assertEqual((root/"weights.json").read_bytes(),(ROOT/"weights.json").read_bytes())
                    self.assertEqual((root/"next_weights.json").read_bytes(),(ROOT/"next_weights.json").read_bytes())
                    self.assertEqual((root/"models"/"trees.model").read_bytes(),(ROOT/"models"/"trees.model").read_bytes())
                    self.assertEqual(json.loads((root/"models"/"config.json").read_text()),
                                     json.loads((ROOT/"models"/"config.json").read_text()))
                client.set_registered_model_alias(old.name,"operativo","1")
                activate(client,base/"releases")
                self.assertEqual(current_release(),first)
                client.delete_registered_model_alias("Pulso-LightGBM","operativo")
                with self.assertRaises(mlflow.exceptions.MlflowException):
                    activate(client,base/"releases")
                self.assertEqual(current_release(),first)


if __name__=="__main__":
    unittest.main()
