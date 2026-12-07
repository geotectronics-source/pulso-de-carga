"""Run with the Python 3.12 dependencies pinned in Dockerfile.mlflow."""
import json
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import mlflow
from mlflow.tracking import MlflowClient
import elastic_net
from registro_mlflow import (COMPARACION, EVALUACIONES_LLM, EXPERIMENTO_ASISTENTE, EXPERIMENTO_MODELOS, FAMILIAS, NAMES, ROOT,
                             PERSISTENCIA, RETADOR_ELASTICNET, activate, importar_evaluaciones_llm, importar_linea_base,
                             importar_persistencia, importar_retador,
                             publish, ronda_de)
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


    def test_persistencia_amortiguada_como_segunda_linea_base(self):
        r=json.loads((ROOT/PERSISTENCIA).read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            uri,client=_registro(Path(tmp))
            with patch.dict("os.environ",{"MLFLOW_TRACKING_URI":uri}):
                amm,_=importar_linea_base(client,ROOT)
                rid,nueva=importar_persistencia(client,ROOT)
                self.assertEqual(importar_persistencia(client,ROOT),(rid,False))
                self.assertEqual(importar_linea_base(client,ROOT),(amm,False))   # la del AMM no cambia ni se duplica
                self.assertIsNone(importar_persistencia(client,Path(tmp)))      # sin evidencia no hace nada
            self.assertTrue(nueva)
            run=client.get_run(rid)
            self.assertEqual((run.data.tags["tipo"],run.data.tags["modelo"],run.info.run_name),
                             ("línea base","Persistencia amortiguada","Persistencia amortiguada (línea base)"))
            self.assertEqual(run.data.metrics["prueba.mae_mw.siguiente"],r["metricas"]["prueba"]["siguiente"]["mae"])
            self.assertEqual(run.data.metrics["prueba.n.hoy"],9300)
            self.assertEqual(run.data.metrics["validacion.mae_mw.hoy"],r["metricas"]["validacion"]["acumulada"]["hoy"]["mae"])
            self.assertEqual(run.data.metrics["prueba.dif_mae_vs_ridge_mw.hoy"],
                             r["diebold_mariano_prueba"]["vs_ridge"]["hoy"]["dif_media_mw"])
            self.assertNotIn("prueba.mae_mw.manana_preliminar",run.data.metrics)   # sin programa no pronostica
            self.assertEqual(run.data.params["phi.lead_1"],str(r["phi"]["por_lead"]["1"]))
            # Las mismas columnas de prueba que la línea base del AMM, para verlas lado a lado.
            base=client.get_run(amm)
            self.assertEqual(base.data.params["sha256_csv"],run.data.params["sha256_csv"])
            self.assertLess(run.data.metrics["prueba.mae_mw.siguiente"],base.data.metrics["prueba.mae_mw.siguiente"])
            self.assertEqual(len(client.search_runs([run.info.experiment_id])),2)
            self.assertEqual(client.search_registered_models(),[])       # no registra ni promueve modelos

    def test_retador_elasticnet_como_corrida_propia(self):
        r=json.loads((ROOT/RETADOR_ELASTICNET).read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            uri,client=_registro(Path(tmp))
            with patch.dict("os.environ",{"MLFLOW_TRACKING_URI":uri}):
                rid,nueva=importar_retador(client,ROOT)
                self.assertEqual(importar_retador(client,ROOT),(rid,False))
                self.assertIsNone(importar_retador(client,Path(tmp)))      # sin evidencia no hace nada
            self.assertTrue(nueva)
            run=client.get_run(rid)
            self.assertEqual((run.data.tags["tipo"],run.data.tags["modelo"]),("comparador","ElasticNet"))
            self.assertEqual(run.info.run_name,"ElasticNet (comparador · evidencia F2c)")
            self.assertEqual(run.data.metrics["prueba.mae_mw.hoy"],r["metricas"]["prueba"]["hoy"]["mae"])
            self.assertEqual(run.data.metrics["validacion.mae_mw.manana_programa"],
                             r["metricas"]["validacion"]["acumulada"]["manana_programa"]["mae"])
            self.assertEqual(run.data.metrics["prueba.dm_p_hln_vs_ridge.hoy"],
                             r["diebold_mariano_prueba"]["vs_ridge_produccion"]["hoy"]["p_valor_hln"])
            self.assertEqual(run.data.params["alpha.hoy"],str(r["elegido"]["hoy"]["alpha"]))
            self.assertEqual(client.search_registered_models(),[])       # no registra ni promueve modelos
            # Una corrida importada cuando el ElasticNet era «retador en sombra» se actualiza, no se duplica.
            client.set_tag(rid,"tipo","retador en sombra")
            client.set_tag(rid,"mlflow.runName","ElasticNet (retador en sombra)")
            with patch.dict("os.environ",{"MLFLOW_TRACKING_URI":uri}):
                self.assertEqual(importar_retador(client,ROOT),(rid,False))
            run=client.get_run(rid)
            self.assertEqual((run.data.tags["tipo"],run.info.run_name),("comparador","ElasticNet (comparador · evidencia F2c)"))
            self.assertEqual(len(client.search_runs([run.info.experiment_id])),1)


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
                self.assertEqual(first["versions"],{n:"1" for n in FAMILIAS})   # las tres y el comparador ElasticNet
                # El comparador ElasticNet se publica con su propia evaluación y viaja en la release.
                en=client.search_model_versions("name = 'Pulso-ElasticNet'")
                self.assertEqual(len(en),1)
                corrida=client.get_run(en[0].run_id)
                # El archivo versionado se reajustó hasta el 2/12 y vio la prueba de noviembre: su prueba es
                # la del mismo método entrenado hasta el 31/10 y va rotulada como tal, no como «prueba.*».
                self.assertNotIn("prueba.mae_mw.hoy",corrida.data.metrics)
                self.assertEqual(corrida.data.metrics["metodo.prueba.n.siguiente"],744)
                self.assertAlmostEqual(corrida.data.metrics["metodo.prueba.mae_mw.hoy"],37.4173,places=4)
                self.assertEqual((corrida.data.params["fin_entrenamiento"],corrida.data.params["entrenado_hasta"]),
                                 ("2026-12-02","2026-12-02"))
                self.assertIn("elasticnet_prueba.json (mismo método, entrenado hasta 2026-10-31)",
                              corrida.data.tags["metricas_prueba_de"])
                ficha=mlflow.artifacts.load_dict(corrida.info.artifact_uri+"/modelo/ficha.json")
                self.assertEqual(ficha["datos"]["fin_entrenamiento"],"2026-12-02")
                self.assertEqual(ficha["metricas_de"],{"archivo":"entrenamiento/candidatos/elasticnet/elasticnet_prueba.json",
                                                       "fin_entrenamiento":"2026-10-31"})
                # Las columnas de la Ridge (la de prueba, rotulada del método): la validación viene de la
                # evidencia de F2c y se añade sin cambiar la huella (publicar dos veces no crea otra versión).
                ridge=client.get_run(client.get_model_version_by_alias("Pulso-Ridge","operativo").run_id)
                self.assertEqual(set(corrida.data.metrics),
                                 {("metodo."+k if k.startswith("prueba.") else k) for k in ridge.data.metrics})
                self.assertEqual(ridge.data.params["fin_entrenamiento"],"2026-10-31")   # la Ridge sí es la evaluada
                self.assertEqual(corrida.data.metrics["validacion.n.hoy"],45000)
                self.assertAlmostEqual(corrida.data.metrics["validacion.mae_mw.hoy"],41.185,places=3)
                self.assertEqual(len(client.get_metric_history(en[0].run_id,"validacion.mae_mw.hoy")),1)
                self.assertEqual((corrida.data.params["alpha.hoy"],corrida.data.params["l1_ratio.manana"]),("0.0003","0.5"))
                self.assertEqual((model_root(first)/"models"/"elasticnet.json").read_bytes(),
                                 (ROOT/"models"/"elasticnet.json").read_bytes())
                self.assertEqual(elastic_net.pesos_de(model_root(first))["entrenado_hasta"],"2026-12-02")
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

    def test_elasticnet_alterado_no_se_publica(self):
        """El sha256 del ElasticNet está fijado en models/benchmark_mlflow.json (no se calcula del propio
        archivo): pesos o métricas editados no se publican como «operativo», y como el comparador es
        opcional, publicar y activar siguen con las tres familias."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base=Path(tmp)
            raiz=base/"raiz"
            (raiz/"models").mkdir(parents=True)
            for rel in ("weights.json","next_weights.json","models/config.json","models/trees.model","models/benchmark_mlflow.json"):
                shutil.copyfile(ROOT/rel,raiz/rel)
            doc=json.loads((ROOT/"models"/"elasticnet.json").read_text(encoding="utf-8"))
            doc["hoy"]["1"]["intercepto"]+=0.5
            doc["metricas_prueba"]["hoy"]["mae"]=1.0
            (raiz/"models"/"elasticnet.json").write_text(json.dumps(doc),encoding="utf-8")
            uri="sqlite:///"+(base/"mlflow.db").as_posix()
            with patch.dict("os.environ",{"MLFLOW_TRACKING_URI":uri,"PULSO_RELEASES_DIR":str(base/"releases")}), patch("sys.stdout"):
                client=MlflowClient(tracking_uri=uri)
                client.create_experiment(EXPERIMENTO_MODELOS,artifact_location=(base/"artifacts").as_uri())
                with patch("sys.stderr") as err:
                    publish(client,raiz)
                self.assertIn("no se publica Pulso-ElasticNet","".join(str(c.args[0]) for c in err.write.call_args_list))
                self.assertEqual(client.search_registered_models(filter_string="name = 'Pulso-ElasticNet'"),[])
                activate(client,base/"releases")
                self.assertEqual(current_release()["versions"],{n:"1" for n in NAMES})
                # Sin el sha256 en el catálogo tampoco se publica (no hay contra qué comparar).
                catalogo=json.loads((ROOT/"models"/"benchmark_mlflow.json").read_text(encoding="utf-8"))
                del catalogo["modelos"]["ElasticNet"]
                (raiz/"models"/"benchmark_mlflow.json").write_text(json.dumps(catalogo),encoding="utf-8")
                shutil.copyfile(ROOT/"models"/"elasticnet.json",raiz/"models"/"elasticnet.json")
                with patch("sys.stderr") as err:
                    publish(client,raiz)
                self.assertIn("no fija el sha256","".join(str(c.args[0]) for c in err.write.call_args_list))
                self.assertEqual(client.search_registered_models(filter_string="name = 'Pulso-ElasticNet'"),[])

    def test_sin_elasticnet_la_release_sigue_siendo_valida(self):
        """ElasticNet es opcional: un directorio sin models/elasticnet.json publica y activa las tres familias;
        quitarle el alias «operativo» lo saca de la release de forma duradera (el siguiente arranque no lo
        repone) y una versión dañada queda fuera con un aviso sin impedir la activación."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base=Path(tmp)
            raiz=base/"raiz"
            (raiz/"models").mkdir(parents=True)
            for rel in ("weights.json","next_weights.json","models/config.json","models/trees.model","models/benchmark_mlflow.json"):
                shutil.copyfile(ROOT/rel,raiz/rel)
            uri="sqlite:///"+(base/"mlflow.db").as_posix()
            with patch.dict("os.environ",{"MLFLOW_TRACKING_URI":uri,"PULSO_RELEASES_DIR":str(base/"releases")}), patch("sys.stdout"):
                client=MlflowClient(tracking_uri=uri)
                client.create_experiment(EXPERIMENTO_MODELOS,artifact_location=(base/"artifacts").as_uri())
                publish(client,raiz)
                activate(client,base/"releases")
                sin=current_release()
                self.assertEqual(sin["versions"],{n:"1" for n in NAMES})
                self.assertFalse((model_root(sin)/"models"/"elasticnet.json").exists())
                self.assertEqual(elastic_net.pesos_de(model_root(sin))["entrenado_hasta"],"2026-12-02")   # los de la imagen
                publish(client,ROOT)                       # una imagen posterior ya trae el comparador
                activate(client,base/"releases")
                con=current_release()
                self.assertEqual(con["versions"],{n:"1" for n in FAMILIAS})
                self.assertNotEqual(con["id"],sin["id"])
                client.delete_registered_model_alias("Pulso-ElasticNet","operativo")
                activate(client,base/"releases")
                self.assertEqual(current_release(),sin)
                # Un nuevo arranque (inicializar = publish + activate) no repone el alias retirado.
                with patch("sys.stderr") as err:
                    publish(client,ROOT)
                self.assertIn("no se repone","".join(str(c.args[0]) for c in err.write.call_args_list))
                activate(client,base/"releases")
                self.assertEqual(current_release(),sin)
                self.assertNotIn("operativo",client.get_registered_model("Pulso-ElasticNet").aliases)
                # Un primer arranque cortado entre crear la versión y ponerle el alias (sin tag alias_puesto)
                # no cuenta como retiro: el siguiente arranque sí pone el alias.
                client.delete_registered_model_tag("Pulso-ElasticNet","alias_puesto")
                publish(client,ROOT)
                self.assertEqual(str(client.get_registered_model("Pulso-ElasticNet").aliases.get("operativo")),"1")
                client.delete_registered_model_alias("Pulso-ElasticNet","operativo")
                activate(client,base/"releases")
                # Una versión opcional dañada no bloquea la release: queda fuera con un aviso.
                client.set_registered_model_alias("Pulso-ElasticNet","operativo","1")
                client.set_model_version_tag("Pulso-ElasticNet","1","huella","dañada")
                with patch("sys.stderr") as err:
                    activate(client,base/"releases")
                self.assertIn("Pulso-ElasticNet v1 queda fuera","".join(str(c.args[0]) for c in err.write.call_args_list))
                self.assertEqual(current_release(),sin)
                # Una obligatoria dañada sí la impide.
                client.set_model_version_tag("Pulso-Ridge","1","huella","dañada")
                with self.assertRaisesRegex(ValueError,"Artefactos incompatibles en Pulso-Ridge v1"):
                    activate(client,base/"releases")
                self.assertEqual(current_release(),sin)


if __name__=="__main__":
    unittest.main()
