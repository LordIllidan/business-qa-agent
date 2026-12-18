"""Export a finished run to test-management tools (files only, no credentials needed).

    runs/<run>/export/
        xray-tests.json      Xray Cloud/DC bulk test import (manual tests with steps)
        testrail-cases.csv   TestRail CSV import (one row per case, steps and expected result)
        jira-defects.json    Jira REST bulk create (POST /rest/api/2/issue/bulk), confirmed defects
        junit/*.xml          latest suite results: Xray / TestRail / CI import executions from JUnit
        README.md            the upload commands

The agent container has no egress to these services and holds no tracker credentials, so the
upload is a separate, explicit step a person runs (README.md).
"""

from __future__ import annotations

import csv
import io
import json
import shutil
from pathlib import Path
from typing import Any

from .trace import active_cases, automated_by, merge_defects

CASE_PRIORITY = {"P1": "High", "P2": "Medium", "P3": "Low"}
JIRA_PRIORITY = {"blocker": "Highest", "critical": "High", "major": "Medium", "minor": "Low", "trivial": "Lowest"}


def _label(text: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in text)


def _case_description(case: dict[str, Any], files: list[str]) -> str:
    lines = [case.get("rationale", "")]
    if case.get("requirement_refs"):
        lines.append(f"Requirements: {', '.join(case['requirement_refs'])}")
    if case.get("oracle", "requirement") != "requirement":
        lines.append(f"Oracle: {case['oracle']} - {case.get('oracle_note', '')}")
    if files:
        lines.append(f"Automated by: {', '.join(files)}")
    lines.append(f"QA agent case id: {case['id']}")
    return "\n".join(x for x in lines if x)


def xray_tests(state: dict[str, Any], project: str) -> list[dict[str, Any]]:
    automated = automated_by(state)
    tests = []
    for case in active_cases(state):
        steps = [{"action": step, "data": "", "result": ""} for step in case["steps"]]
        if steps:
            steps[-1]["result"] = case["expected"]
        else:
            steps = [{"action": case["title"], "data": "", "result": case["expected"]}]
        if case.get("preconditions"):
            steps[0]["data"] = "Preconditions: " + "; ".join(case["preconditions"])
        tests.append(
            {
                "testtype": "Manual",
                "fields": {
                    "summary": f"{case['id']} {case['title']}",
                    "project": {"key": project},
                    "description": _case_description(case, automated.get(case["id"], [])),
                    "labels": ["qa-agent", _label(case["feature_id"]), case["kind"], case["priority"]],
                },
                "xray_test_repository_folder": f"/{case['feature_id']}",
                "steps": steps,
            }
        )
    return tests


def testrail_csv(state: dict[str, Any]) -> str:
    automated = automated_by(state)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    header = ["ID", "Title", "Section", "Type", "Priority", "Preconditions", "Steps", "Expected Result"]
    writer.writerow([*header, "References", "Automated By"])
    for case in active_cases(state):
        writer.writerow(
            [
                case["id"],
                case["title"],
                case["feature_id"],
                case["kind"],
                CASE_PRIORITY.get(case["priority"], "Medium"),
                "\n".join(case.get("preconditions", [])),
                "\n".join(f"{i}. {step}" for i, step in enumerate(case["steps"], 1)),
                case["expected"],
                ", ".join(case.get("requirement_refs", [])),
                ", ".join(automated.get(case["id"], [])),
            ]
        )
    return buffer.getvalue()


def _wiki_list(items: list[str]) -> str:
    return "\n".join(f"# {item}" for item in items) or "-"


def _defects(state: dict[str, Any]) -> list[dict[str, Any]]:
    """results.json already joins defects with their verdicts; a raw graph state does not."""
    defects = state.get("defects", [])
    return defects if all("verdict" in d for d in defects) else merge_defects(state)


def jira_defects(state: dict[str, Any], project: str) -> dict[str, Any]:
    issues = []
    for d in _defects(state):
        verdict = d["verdict"]
        if verdict["status"] != "confirmed":
            continue
        body = [
            f"h3. Steps to reproduce\n{_wiki_list(verdict.get('reproduction') or d['steps'])}",
            f"h3. Expected\n{d['expected']}",
            f"h3. Actual\n{d['actual']}",
            f"h3. Verification\n{verdict['summary']}",
        ]
        if d.get("requirement_refs"):
            body.append(f"Requirements: {', '.join(d['requirement_refs'])}")
        if d.get("test"):
            body.append(f"Regression test: {{{{{d['test']}}}}}")
        body.append(f"QA agent defect id: {d['id']} (feature {d['feature_id']}, oracle {d.get('oracle', '-')})")
        issues.append(
            {
                "fields": {
                    "project": {"key": project},
                    "issuetype": {"name": "Bug"},
                    "summary": d["title"][:250],
                    "description": "\n\n".join(body),
                    "priority": {"name": JIRA_PRIORITY.get(verdict["severity"], "Medium")},
                    "labels": ["qa-agent", _label(d["feature_id"]), d.get("category", "functional")],
                }
            }
        )
    return {"issueUpdates": issues}


README = """# Export of run `{run_id}`

Files are ready to import; nothing was sent anywhere. Credentials stay with you.

## Xray (tests)

Xray Cloud:

```bash
TOKEN=$(curl -s -H "Content-Type: application/json" -X POST https://xray.cloud.getxray.app/api/v2/authenticate \\
  --data '{{"client_id":"'$XRAY_CLIENT_ID'","client_secret":"'$XRAY_CLIENT_SECRET'"}}' | tr -d '"')
curl -H "Content-Type: application/json" -H "Authorization: Bearer $TOKEN" -X POST \\
  --data @xray-tests.json https://xray.cloud.getxray.app/api/v2/import/test/bulk
# results of the latest suite run:
curl -H "Content-Type: text/xml" -H "Authorization: Bearer $TOKEN" -X POST \\
  --data @junit/{junit} "https://xray.cloud.getxray.app/api/v2/import/execution/junit?projectKey={project}"
```

The JUnit results carry the case ids as `case` properties.

## TestRail (cases)

Test Cases > Import > CSV: `testrail-cases.csv`, one row per case, with the columns mapped by name
(Steps and Expected Result in the "Test Case (Text)" template). Results: TestRail CLI
`trcli parse_junit -f junit/{junit}`.

## Jira (defects, confirmed only)

```bash
curl -u "$JIRA_USER:$JIRA_TOKEN" -H "Content-Type: application/json" -X POST \\
  --data @jira-defects.json "$JIRA_URL/rest/api/2/issue/bulk"
```

Review the file first: priority names and the `Bug` issue type must exist in project `{project}`.
"""


def latest_junit(run_dir: Path) -> list[Path]:
    """The JUnit files of the newest suite execution (results/<stamp>-<label>-<id>/*.xml)."""
    executions = sorted(p for p in (run_dir / "results").glob("*") if p.is_dir() and any(p.glob("*.xml")))
    return sorted(executions[-1].glob("*.xml")) if executions else []


def export_run(run_dir: Path, state: dict[str, Any], project: str) -> Path:
    out = run_dir / "export"
    out.mkdir(parents=True, exist_ok=True)

    def write(name: str, text: str) -> None:
        (out / name).write_bytes(text.encode("utf-8"))

    write("xray-tests.json", json.dumps(xray_tests(state, project), indent=2, ensure_ascii=False))
    write("testrail-cases.csv", testrail_csv(state))
    write("jira-defects.json", json.dumps(jira_defects(state, project), indent=2, ensure_ascii=False))
    junit = latest_junit(run_dir)
    if junit:
        (out / "junit").mkdir(exist_ok=True)
        for path in junit:
            shutil.copyfile(path, out / "junit" / path.name)
    first = junit[0].name if junit else "junit.xml"
    write("README.md", README.format(run_id=state.get("run_id"), project=project, junit=first))
    return out
