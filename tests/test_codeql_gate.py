import json
from pathlib import Path
import runpy
import tempfile
import unittest


check = runpy.run_path(str(Path(__file__).resolve().parents[1] / "actions/codeql-gate/check.py"))["check"]


class CodeQLGateTest(unittest.TestCase):
    def test_driver_and_extension_rules(self):
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "language.sarif"
            with self.assertRaises(ValueError):
                check(folder)
            rule = {"id": "example", "properties": {"tags": ["security"]}}
            run = {"tool": {"driver": {"name": "CodeQL"}, "extensions": [{"rules": [rule]}]},
                   "results": [{"ruleId": "example"}]}

            def run_check():
                report.write_text(json.dumps({"runs": [run]}))
                check(folder)

            with self.assertRaises(ValueError):
                run_check()
            for severity in ["7.0", "9.8", "nan", "wrong"]:
                rule["properties"]["security-severity"] = severity
                with self.assertRaises(ValueError):
                    run_check()
            rule["properties"]["security-severity"] = "6.9"
            run_check()
            run["tool"]["driver"]["rules"] = [{"id": "quality"}]
            run["results"].append({"ruleId": "quality"})
            run_check()
            run["results"].append({"ruleId": "missing"})
            with self.assertRaises(ValueError):
                run_check()
            run["results"] = []
            run_check()
