"""Run with the Python 3.12 dependencies pinned in Dockerfile.mlflow."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mlflow
from mlflow.tracking import MlflowClient
from registro_mlflow import NAMES, ROOT, activate, publish
from model_release import current_release, model_root


class Registro(unittest.TestCase):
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
                    measured=client.get_run(versions[0].run_id).data.metrics
                    self.assertEqual(measured["prueba.n.siguiente"],744)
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
