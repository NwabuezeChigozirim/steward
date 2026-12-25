"""The doctor check protocol.

A check prints nothing and exits 0 when everything is fine. It prints one JSON object per line and
exits 1 when it finds problems: {"subject": ..., "problem": ..., "fix": ...}. It exits 3 with a reason
on stderr when it cannot run here. Anything else is a broken check.
"""

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field

from steward import paths
from steward.commands import SEVERITIES, Entry

SKIPPED = 3
FINDING_KEYS = {"subject", "problem", "fix"}
TIMEOUT_SECONDS = 60


def finding(subject: str, problem: str, fix: str) -> None:
    print(json.dumps({"subject": subject, "problem": problem, "fix": fix}))


def skip(reason: str) -> None:
    print(reason, file=sys.stderr)
    sys.exit(SKIPPED)


@dataclass
class Result:
    name: str
    summary: str
    status: str
    findings: list[dict] = field(default_factory=list)
    detail: str = ""
    severity: str = "normal"

    @property
    def rank(self) -> int:
        """Problems first, the most serious at the top; then what was skipped, then what passed."""
        if self.status in ("fail", "error"):
            return SEVERITIES.index(self.severity)
        return len(SEVERITIES) + (self.status == "pass")

    def as_dict(self) -> dict:
        return {"check": self.name, "summary": self.summary, "status": self.status, "severity": self.severity,
                "findings": self.findings, "detail": self.detail}


def run(entry: Entry) -> Result:
    result = Result(entry.name, entry.summary, "error", severity=entry.severity)
    if not entry.valid:
        result.detail = "invalid header: " + "; ".join(entry.problems)
        return result
    env = dict(os.environ, STEWARD_HOME=str(paths.framework_root()), STEWARD_ETC=str(paths.machine_root()),
               PYTHONPATH=str(paths.framework_root() / "lib"))
    try:
        process = subprocess.run([str(entry.path)], capture_output=True, text=True, env=env,
                                 timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        result.detail = f"did not finish within {TIMEOUT_SECONDS} seconds"
        return result
    except OSError as error:
        result.detail = f"cannot run: {error}"
        return result

    lines = [line for line in process.stdout.splitlines() if line.strip()]
    if process.returncode == SKIPPED:
        result.status = "skip"
        result.detail = process.stderr.strip() or "skipped without a reason"
        return result
    if process.returncode == 0:
        if lines:
            result.detail = "exited 0 but printed output; a passing check prints nothing"
            return result
        result.status = "pass"
        return result
    if process.returncode != 1:
        result.detail = f"exited {process.returncode}: {process.stderr.strip()[-300:]}"
        return result
    for line in lines:
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            result.detail = f"printed a line that is not JSON: {line[:120]}"
            return result
        if not isinstance(item, dict) or set(item) != FINDING_KEYS or not all(
                isinstance(item[k], str) and item[k] for k in FINDING_KEYS):
            result.detail = f"finding must have exactly subject, problem and fix as text: {line[:120]}"
            return result
        result.findings.append(item)
    if not result.findings:
        result.detail = "exited 1 without reporting a finding"
        return result
    result.status = "fail"
    return result
