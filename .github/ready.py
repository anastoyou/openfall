"""Decide whether a build may be published. Reads the list of its jobs from GitHub.

All jobs must have succeeded. The only exception is a Mac with Apple silicon that GitHub
did not have: such a job was cancelled before any machine took it.
"""

import json
import sys

SCARCE = ["macos-15"]


def problems(jobs: list[dict]) -> list[str]:
    found = []
    for job in jobs:
        if job["name"] == "publish" or job["conclusion"] == "success":
            continue
        never_started = not job["runner_name"] and not job["steps"]
        if job["labels"] == SCARCE and job["conclusion"] == "cancelled" and never_started:
            print(f"::warning::GitHub had no machine for {job['name']}")
        else:
            found.append(f"{job['name']}: {job['conclusion'] or job['status']}")
    if len(jobs) < 2:
        found.append("The jobs of this build are not known")
    return found


if __name__ == "__main__":
    found = problems(json.load(sys.stdin)["jobs"])
    if found:
        sys.exit("Not published.\n" + "\n".join(found))
