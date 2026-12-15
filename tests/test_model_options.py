from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import yaml

from pathfit.__main__ import replay_pathfit, select_outputs
from pathfit.configuration import load_replay, load_study


FIXTURES = Path(__file__).resolve().parent / "fixtures"
STUDY = FIXTURES / "shared-switch.study.yml"
RUN = FIXTURES / "shared-switch.run.yml"


def study_with(directory: str, **changes):
    """Write a copy of the study with some top-level sections replaced or removed."""
    document = yaml.safe_load(STUDY.read_text(encoding="utf-8"))
    for key, value in changes.items():
        if value is None:
            document.pop(key, None)
        else:
            document[key] = value
    (Path(directory) / RUN.name).write_text(RUN.read_text(encoding="utf-8"), encoding="utf-8")
    path = Path(directory) / "study.yml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


class ModelOptionTests(unittest.TestCase):
    def test_link_disjoint_option_accepts_paths_that_share_a_switch(self):
        study = load_study(STUDY)
        result = replay_pathfit(study, load_replay(RUN, study))
        self.assertEqual((result["evaluated"], result["admitted"]), (1, 1))
        self.assertEqual(result["survivability_metric"], "connectivity")
        self.assertEqual(result["survivability"], (1, 1, 1, 0))
        self.assertEqual(result["connectivity_fraction"], (1, 1, 1, 0))
        self.assertEqual(result["full_recovery_fraction"], (1, 1, 0, 0))
        self.assertEqual(result["bandwidth_restored_fraction"], (1, 1, 0.5, 0))
        self.assertEqual((result["split_cost"], result["join_cost"]), (120, 120))
        self.assertEqual(result["split_join_cost"], 240)

    def test_switch_disjoint_option_rejects_the_same_run(self):
        study = load_study(STUDY)
        with self.assertRaisesRegex(ValueError, "flow: .*switch-disjoint"):
            replay_pathfit(study, load_replay(RUN, study), disjointness="switch")

    def test_full_recovery_option_changes_only_the_reported_curve(self):
        study = load_study(STUDY)
        result = replay_pathfit(study, load_replay(RUN, study), survivability="full_recovery")
        self.assertEqual(result["survivability"], (1, 1, 0, 0))
        self.assertEqual(result["connectivity_fraction"], (1, 1, 1, 0))

    def test_cost_parameters_do_not_change_admission_or_survival(self):
        with TemporaryDirectory() as directory:
            results = []
            for kappa, soft in ((0, 100), (2, 100), (3, 7), (9, 0)):
                cost = {"parameters": {"lambda_s": 10, "lambda_d": 10, "lambda_soft": soft,
                                       "kappa": kappa}}
                cost["split"] = "lambda_s * min(k, kappa) + lambda_soft * max(0, k - kappa)**2"
                study = load_study(study_with(directory, cost=cost))
                results.append(replay_pathfit(study, load_replay(Path(directory) / RUN.name, study)))
        self.assertEqual([r["split_cost"] for r in results], [900, 120, 30, 30])
        for name in ("admitted", "survivability", "full_recovery_fraction", "join_cost"):
            self.assertEqual(len({str(r[name]) for r in results}), 1, name)

    def test_custom_formula_and_missing_name(self):
        with TemporaryDirectory() as directory:
            cost = {"parameters": {"unit": 2}, "split": "unit * active", "join": "sum(reserved - beta)"}
            study = load_study(study_with(directory, cost=cost))
            result = replay_pathfit(study, load_replay(Path(directory) / RUN.name, study))
            self.assertEqual((result["split_cost"], result["join_cost"]), (6, 3))
            study = load_study(study_with(directory, cost={"split": "price * k", "join": "0"}))
            with self.assertRaisesRegex(ValueError, "undefined names: price"):
                replay_pathfit(study, load_replay(Path(directory) / RUN.name, study))

    def test_selected_outputs(self):
        with TemporaryDirectory() as directory:
            wanted = ["acceptance_ratio", "survivability", "split_join_cost"]
            study = load_study(study_with(directory, outputs=wanted))
            result = select_outputs(
                replay_pathfit(study, load_replay(Path(directory) / RUN.name, study)), study)
            self.assertEqual(list(result), wanted)
            for bad in (["unknown"], [], ["survivability", "survivability"]):
                with self.assertRaisesRegex(ValueError, "outputs"):
                    load_study(study_with(directory, outputs=bad))

    def test_invalid_model_options(self):
        with TemporaryDirectory() as directory:
            for model in ({"disjointness": "node"}, {"survivability": "any"}, {"other": 1}):
                with self.assertRaisesRegex(ValueError, "model"):
                    load_study(study_with(directory, model=model))

    def test_defaults_keep_the_earlier_behaviour(self):
        with TemporaryDirectory() as directory:
            study = load_study(study_with(directory, model=None))
            self.assertEqual((study.disjointness, study.survivability), ("switch", "full_recovery"))


if __name__ == "__main__":
    unittest.main()
