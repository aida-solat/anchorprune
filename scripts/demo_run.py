"""Replay the coding example through the local API and print its dashboard URL."""

import json
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

SCENARIO = Path(__file__).resolve().parents[1] / "examples/coding_agent/scenario.json"
API = "http://127.0.0.1:8000"


def post(path, body):
    request = Request(
        API + path,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def main():
    scenario = json.loads(SCENARIO.read_text(encoding="utf-8"))
    run = post(
        "/runs",
        {
            "goal": scenario["goal"],
            "domain": scenario["domain"],
            "system_anchors": scenario["system_anchors"],
            "config_name": "mock",
            "metadata": {"scenario": "coding_agent"},
        },
    )
    path = f"/runs/{run['run_id']}"
    print(f"Created {run['run_id']}")
    for block in scenario["payload"]:
        # Send only the payload the agent would see. Labels belong to the benchmark.
        post(
            path + "/payload",
            {
                "content": block["content"],
                "block_type": block["block_type"],
                "decision_impact": block["decision_impact"],
            },
        )
    for instruction in scenario["steps"]:
        step = post(path + "/steps", {"instruction": instruction})
        print(f"{step['step_id']} · {step['state_summary']['quarantined_blocks']} quarantined")
    print(f"Open http://127.0.0.1:3000{path}")


if __name__ == "__main__":
    try:
        main()
    except URLError as error:
        raise SystemExit(f"Demo request to {API} failed ({error}). Check the API terminal.")
