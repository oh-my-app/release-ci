"""Check the current CodeQL invocation, independent of old scan configurations."""
import json
import math
from pathlib import Path
import sys


def check(directory):
    reports = list(Path(directory).glob("*.sarif"))
    if not reports:
        raise ValueError("No CodeQL report found")
    for report in reports:
        runs = json.loads(report.read_text(encoding="utf-8"))["runs"]
        if not runs:
            raise ValueError("Empty CodeQL report")
        for run in runs:
            tool = run["tool"]
            if tool["driver"]["name"] != "CodeQL":
                raise ValueError("Unexpected SARIF tool")
            scores = {}
            for component in [tool["driver"], *tool.get("extensions", [])]:
                for rule in component.get("rules", []):
                    props = rule.get("properties", {})
                    score = props.get("security-severity")
                    if score is None and "security" in props.get("tags", []):
                        continue  # A finding without a known score must fail below.
                    score = float(score or 0)
                    if not math.isfinite(score) or not 0 <= score <= 10:
                        raise ValueError("Invalid security severity")
                    key = rule["id"]
                    scores[key] = max(score, scores.get(key, 0))
            for finding in run["results"]:
                key = finding["ruleId"]
                if key not in scores:
                    raise ValueError("Unknown rule or security severity")
                if scores[key] >= 7:
                    raise ValueError("High or critical security finding. Review Code Scanning.")


if __name__ == "__main__":
    check(sys.argv[1])
    print("CodeQL security check passed")
