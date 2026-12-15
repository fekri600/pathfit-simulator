from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import yaml

from pathfit.__main__ import check_study, replay_pathfit
from pathfit.configuration import load_replay, load_study


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "config"
STUDY = EXAMPLES / "paper.example.yml"
REPLAY = EXAMPLES / "replay.example.yml"


class ConfigurationTests(unittest.TestCase):
    def test_example_configuration_and_its_linked_replay(self):
        study = load_study(STUDY)
        report = check_study(study)
        self.assertEqual(report["scenarios"], {"demo": {"recorded_runs": 1, "missing_runs": 0}})
        result = replay_pathfit(study, load_replay(REPLAY, study))
        self.assertEqual(result["acceptance_ratio"], 1)
        self.assertEqual(result["survivability"], (1, 1, 0))
        self.assertEqual(result["split_join_cost"], 26)
        self.assertEqual(result["source"], "Synthetic example")
        self.assertEqual(len(result["replay_sha256"]), 64)

    def test_placeholder_replay_cannot_be_run(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "empty.yml"
            path.write_text("scenario: null\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "scenario must be a nonempty string"):
                load_replay(path, load_study(STUDY))

    def test_replay_rejects_an_inconsistent_recorded_decision(self):
        document = yaml.safe_load(REPLAY.read_text(encoding="utf-8"))
        document["requests"][0]["reservations_mbps"] = None
        with TemporaryDirectory() as directory:
            path = Path(directory) / "run.yml"
            study = load_study(STUDY)
            path.write_text(yaml.safe_dump(document), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "flow: reservation solver"):
                replay_pathfit(study, load_replay(path, study))

    def test_repeated_yaml_key_is_an_error(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "study.yml"
            path.write_text("independent_runs: 5\nindependent_runs: 4\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate YAML key independent_runs"):
                load_study(path)
