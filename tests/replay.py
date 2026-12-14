"""Deterministic policy experiment using a recording engine and synthetic Slurm queue."""
import argparse
import json
from collections import Counter
from pathlib import Path

from campus_vpn_gateway.api import API
from tests.test_gateway import Gateway

FILE = Path(__file__).resolve().parents[1] / "docs/experiments/exp01/data/replay.json"


def run():
    counts = Counter()
    for route in ("utun7", "eth0", "utun70", "tun7"):
        for foreign in (False, True):
            for changed_port in (False, True):
                for extra in (False, True):
                    for valid_token in (False, True):
                        case = Gateway()
                        try:
                            case.setUp()
                            case.vpn.start()
                            engine = case.engine
                            engine.tunnel, engine.changed = route, foreign
                            engine.open_port, engine.extra = changed_port, extra
                            auth = case.auth if valid_token else None
                            status, _ = case.api.dispatch("GET", "/vpn/health", auth)
                            attempted = sum(cmd[0] == "ssh" for cmd in engine.calls)
                            expected = valid_token and route == "utun7" and not any(
                                (foreign, changed_port, extra))
                            if attempted != int(expected) or status != (
                                    200 if expected else 409 if valid_token else 401):
                                raise AssertionError("Unexpected dispatch decision")
                            counts[str(status)] += 1
                        finally:
                            case.doCleanups()
    results = {}
    for lost in (False, True):
        case = Gateway()
        try:
            case.setUp()
            case.vpn.start()
            case.engine.lost = lost
            api = API(case.cluster, "ephemeral-fixture", submit=True)
            statuses = Counter(str(api.dispatch("POST", "/cluster/jobs/demo", case.auth,
                                                "repeat-001")[0]) for _ in range(20))
            if case.engine.submissions != 1:
                raise AssertionError("Duplicate submit")
            results["lost_reply" if lost else "success"] = {
                "api_status": dict(statuses), "recorded_sbatch_attempts": case.engine.submissions}
        finally:
            case.doCleanups()
    return {"backend": "recording doubles", "health": dict(counts), "submission": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    value = json.dumps(run(), indent=2, sort_keys=True) + "\n"
    if args.write:
        FILE.parent.mkdir(exist_ok=True, parents=True)
        FILE.write_text(value)
    if args.check and FILE.read_text() != value:
        raise SystemExit("Published result differs from this replay")
    print(value, end="")
