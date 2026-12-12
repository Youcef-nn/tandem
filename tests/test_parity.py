"""Cross-language test: the Python and JavaScript CRDTs must agree exactly.

The server keeps a Python replica and every browser keeps a JS replica. If
the two ever made a different ordering decision, users would silently see
different documents, so we replay identical op streams through both.
"""

import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from tandem.crdt import RGA

RUNNER = Path(__file__).with_name("parity_runner.mjs")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def run_node(payload):
    proc = subprocess.run(
        [NODE, str(RUNNER)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def random_session(seed: int, steps: int = 60) -> list[dict]:
    rng = random.Random(seed)
    replicas = [RGA(s) for s in ("alice1", "bob001", "carol1")]
    log: list[dict] = []
    for _ in range(steps):
        doc = rng.choice(replicas)
        r = rng.random()
        if r < 0.55 or len(doc) == 0:
            text = rng.choice("abc \n") * rng.randint(1, 3)
            log.extend(doc.local_insert(rng.randint(0, len(doc)), text))
        elif r < 0.8:
            pos = rng.randrange(len(doc))
            log.extend(doc.local_delete(pos, rng.randint(1, min(3, len(doc) - pos))))
        else:
            for op in rng.sample(log, k=rng.randint(0, len(log))):
                doc.apply(op)
    rng.shuffle(log)  # worst case: arbitrary delivery order, buffering required
    return log


def test_python_generated_ops_replay_identically_in_js():
    cases = [random_session(seed) for seed in range(150)]
    results = run_node({"mode": "apply", "cases": cases})
    for ops, js in zip(cases, results, strict=True):
        py = RGA("python")
        for op in ops:
            py.apply(op)
        assert js["text"] == py.text()
        assert js["snapshot"] == py.snapshot()


@pytest.mark.parametrize("seed", range(40))
def test_js_generated_ops_replay_identically_in_python(seed):
    out = run_node({"mode": "generate", "seed": seed, "steps": 80})
    py = RGA("python")
    for op in out["log"]:
        py.apply(op)
    assert py.text() == out["text"]
