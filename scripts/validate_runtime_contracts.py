"""Offline contract lint, not full OAS validator, DB test or runtime implementation."""

import json
import re
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]


def y(p):
    return yaml.safe_load((ROOT / p).read_text())


def j(p):
    return json.loads((ROOT / p).read_text())


api = y("openapi.yaml")
schemas = api["components"]["schemas"]
seen = set()
count = 0
assert api["openapi"] == "3.1.1"
assert api["servers"][0]["url"] == "/api/v1"


def walk(node):
    if isinstance(node, dict):
        if "$ref" in node:
            ref = node["$ref"]
            assert ref.startswith("#/"), ref
            v = api
            for x in ref[2:].split("/"):
                v = v[x.replace("~1", "/").replace("~0", "~")]
        for x in node.values():
            walk(x)
    elif isinstance(node, list):
        for x in node:
            walk(x)


walk(api)
for s in schemas.values():
    Draft202012Validator.check_schema(s)
for path, ops in api["paths"].items():
    for method, op in ops.items():
        if method == "parameters":
            continue
        params = ops.get("parameters", []) + op.get("parameters", [])
        count += 1
        oid = op["operationId"]
        assert oid not in seen, oid
        seen.add(oid)
        assert set(re.findall(r"\{([^}]+)\}", path)) == {
            p["name"] for p in params if p["in"] == "path" and p["required"]
        }, path
        assert len({(p["name"], p["in"]) for p in params}) == len(params), oid
        assert any(k.startswith("2") for k in op["responses"]), oid
        if method == "post" and oid not in ["login", "searchKnowledge"]:
            assert any(p["name"] == "Idempotency-Key" for p in params), oid
        if method in ("patch", "delete") or oid == "replaceAccount":
            assert any(p["name"] == "If-Match" for p in params), oid
        if method in ("post", "patch", "delete", "put"):
            assert any(p["name"] == "X-CSRF-Token" for p in params), oid
print(
    f"OpenAPI internal lint: {len(api['paths'])} paths, {count} operations, "
    f"{len(schemas)} component schemas"
)
for c in j("tests/contracts/api-examples.json"):
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "components": {"schemas": schemas},
        "$ref": "#/components/schemas/" + c["schema"],
    }
    assert (
        Draft202012Validator(schema, format_checker=FormatChecker()).is_valid(c["data"])
        == c["valid"]
    ), c
print("API DTO samples:", len(j("tests/contracts/api-examples.json")))
q = y("config/runtime/queues.yaml")["queues"]
d = y("config/workflows/dags.yaml")
f = d["workflows"]
total = 0
for name, flow in f.items():
    nodes = flow["nodes"]
    total += len(nodes)
    ids = {n["id"] for n in nodes}
    assert len(ids) == len(nodes), name
    graph = {n["id"]: set(n["requires"]) for n in nodes}
    for n in nodes:
        assert n["queue"] in q, n
        assert set(n["requires"]) <= ids, n
        assert n["join"] in d["join_policies"], n
    done = set()
    while len(done) < len(ids):
        available = {k for k, v in graph.items() if k not in done and v <= done}
        assert available, ("cycle", name)
        done |= available
print(f"DAG static checks: {len(f)} workflows, {total} nodes, {len(q)} queues")
s = y("config/runtime/task-states.yaml")
states = set(s["states"])
assert set(s["transitions"]) == states
for x, targets in s["transitions"].items():
    assert set(targets) <= states
    assert x not in s["terminal"] or not targets
ddl = (ROOT / "docs/architecture/database/schema.sql").read_text()
m = re.search(r"CREATE TABLE tasks \(.*?CHECK \(state IN \((.*?)\)\)", ddl, re.S)
assert m
assert set(re.findall(r"'([^']+)'", m[1])) == states
print(f"Task state enum matches baseline DDL: {len(states)} states")
e = j("schemas/events/event.schema.json")
r = j("schemas/events/reset.schema.json")
Draft202012Validator.check_schema(e)
Draft202012Validator.check_schema(r)
topics = [x["properties"]["topic"]["const"] for x in e["oneOf"]]
assert len(set(topics)) == len(topics)
for c in j("tests/contracts/events.json"):
    assert (
        Draft202012Validator(e, format_checker=FormatChecker()).is_valid(c["event"]) == c["valid"]
    ), c
assert Draft202012Validator(r).is_valid(
    {"reason": "epoch_changed", "snapshot_url": "/api/v1/snapshot"}
)
print(
    f"SSE schemas: {len(topics)} topics, "
    f"{len(j('tests/contracts/events.json'))} event samples + reset"
)
sc = y("config/runtime/schedules.yaml")
assert sc["timezone"] == "Asia/Shanghai"
k = {x["kind"]: x for x in sc["schedules"]}
assert len(k) == len(sc["schedules"])
assert k["daily_report"]["cron"] == "0 23 * * *"
assert k["weekly_report"]["cron"] == "0 23 * * 0"
print(f"Schedule definitions: {len(k)}; confirmed daily/weekly times preserved")
rows = re.findall(
    r"^\| ARCH-(\d+) \| ([^|]+)", (ROOT / "docs/architecture/decisions.md").read_text(), re.M
)
assert [int(n) for n, _ in rows] == list(range(1, 85))
assert all("已确认" in s for _, s in rows)
print("Architecture decisions: 84 confirmed, 0 proposed")
print(
    "Planned runtime scenarios:",
    len(y("tests/contracts/runtime-scenarios.yaml")["cases"]),
    "(NOT executed)",
)
print(
    "PASS: offline lint only; no official OAS validation, SQL execution, "
    "queue, browser or live tests."
)
