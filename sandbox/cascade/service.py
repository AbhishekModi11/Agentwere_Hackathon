"""Isolated configuration-cascade simulator, with real HTTP between Compose services."""

from __future__ import annotations

import hmac
import json
import os
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener

LIMIT = 200
PROXIES = ("proxy1", "proxy2", "proxy3")
SERVICES = (*PROXIES, "authentication", "application")
ROLE = os.environ.get("ROLE", "")
DB = Path("/data/cascade.sqlite3")
HTTP = build_opener(ProxyHandler({}))
GOOD = "known-good"


class Conflict(Exception):
    """The requested transition cannot safely run in the current phase."""


def valid(features: list[str]) -> bool:
    return 0 < len(features) <= LIMIT and len(set(features)) == len(features)


def initial() -> dict:
    return {
        "phase": "healthy",
        "metadata_visibility": "primary",
        "guardian": True,
        "distribution_paused": False,
        "generator_isolated": False,
        "candidate": None,
        "quarantined": [],
        "registry": {GOOD: [f"feature-{i}" for i in range(60)]},
        "proxy_configs": dict.fromkeys(PROXIES, GOOD),
        "fail_canary": False,
        "generation": 0,
        "events": [],
        "metrics": {},
        "traffic": 0,
    }


def transact(change: Callable[[dict], object]) -> object:
    with closing(sqlite3.connect(DB, timeout=4)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, data TEXT)"
        )
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT data FROM state WHERE id=1").fetchone()
        state = json.loads(row[0]) if row else initial()
        result = change(state)
        connection.execute(
            "INSERT INTO state VALUES(1, ?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
            (json.dumps(state),),
        )
        return result


def snapshot() -> dict:
    return transact(lambda state: state)


def record(state: dict, event: str, **fields: object) -> None:
    state["events"] = [
        *state["events"][-39:],
        {"phase": event, "ts": time.time(), **fields},
    ]


def request(service: str, path: str = "/") -> tuple[int, dict]:
    try:
        with HTTP.open(f"http://{service}:8000{path}", timeout=1.5) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        return exc.code, json.load(exc)
    except (URLError, TimeoutError, ValueError):
        return 503, {}


def probe(services: tuple[str, ...]) -> dict:
    return {service: request(service)[0] for service in services}


def security_probe(services: tuple[str, ...]) -> bool:
    return all(request(service, "/protected")[0] == 401 for service in services)


def catalog(expanded: bool) -> list[str]:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE metadata (scope INTEGER, feature TEXT)")
        db.executemany(
            "INSERT INTO metadata VALUES (?, ?)",
            [
                (scope, f"feature-{number}")
                for scope in range(4)
                for number in range(60)
            ],
        )
        visible_scope = 3 if expanded else 0
        return [
            feature
            for (feature,) in db.execute(
                "SELECT feature FROM metadata WHERE scope <= ? ORDER BY scope, feature",
                (visible_scope,),
            )
        ]


def transition(expected: str, phase: str, update: Callable[[dict], None]) -> dict:
    def change(state: dict) -> dict:
        if state["phase"] != expected:
            raise Conflict("Invalid or stale recovery phase")
        update(state)
        state["phase"] = phase
        record(state, phase)
        return state

    return transact(change)


def inject(guardian: bool, fail_canary: bool = False) -> dict:
    transition(
        "healthy",
        "generating",
        lambda state: state.update(
            metadata_visibility="expanded",
            guardian=guardian,
            fail_canary=fail_canary,
        ),
    )
    code, catalog = request("generator", "/generate")
    if code != 200:
        raise Conflict("Generator unavailable")
    features = catalog["features"]

    def distribute(state: dict) -> None:
        state["generation"] += 1
        name = f"candidate-{state['generation']}"
        state["candidate"] = name
        state["registry"][name] = features
        record(
            state,
            "generated",
            feature_count=len(features),
            duplicates=len(features) - len(set(features)),
        )
        if not valid(features) and state["guardian"]:
            state["quarantined"].append(name)
        else:
            state["proxy_configs"] = dict.fromkeys(PROXIES, name)

    return transition(
        "generating",
        "prevented" if guardian and not valid(features) else "incident",
        distribute,
    )


def contain() -> dict:
    def change(state: dict) -> None:
        candidate = state["candidate"]
        if not candidate or valid(state["registry"][candidate]):
            raise Conflict("No proven invalid candidate")
        state["distribution_paused"] = True
        state["generator_isolated"] = True
        state["quarantined"].append(candidate)

    return transition("incident", "contained", change)


def stage_canary() -> dict:
    def change(state: dict) -> None:
        if not valid(state["registry"].get(GOOD, [])):
            raise Conflict("Last-known-good configuration failed validation")
        state["proxy_configs"][PROXIES[0]] = GOOD

    return transition("contained", "canary", change)


def stage_batch() -> dict:
    if not all(request(PROXIES[0])[0] == 200 for _ in range(3)) or not security_probe(
        PROXIES[:1]
    ):
        raise Conflict("Canary HTTP or security verification failed")

    def change(state: dict) -> None:
        if state["proxy_configs"].get(PROXIES[0]) != GOOD:
            raise Conflict("Canary configuration changed")
        state["proxy_configs"] = dict.fromkeys(PROXIES, GOOD)

    return transition("canary", "batch", change)


def resume() -> dict:
    if any(
        any(code != 200 for code in probe(SERVICES).values()) for _ in range(3)
    ) or not security_probe(PROXIES):
        raise Conflict("Downstream recovery is not stable")
    code, generated = request("generator", "/generate?primary=1")
    features = generated.get("features", [])
    if code != 200 or not valid(features):
        raise Conflict("Corrected generator output did not pass validation")

    def change(state: dict) -> None:
        if not all(config == GOOD for config in state["proxy_configs"].values()):
            raise Conflict("Rollout state changed")
        state.update(
            metadata_visibility="primary",
            distribution_paused=False,
            generator_isolated=False,
            guardian=True,
            fail_canary=False,
        )

    return transition("batch", "recovered", change)


def public_status() -> dict:
    state = snapshot()
    candidate = state["registry"].get(state["candidate"], [])
    return {
        "phase": state["phase"],
        "generation": state["generation"],
        "metadata_visibility": state["metadata_visibility"],
        "feature_count": len(candidate),
        "duplicate_count": len(candidate) - len(set(candidate)),
        "limit": LIMIT,
        "distribution_paused": state["distribution_paused"],
        "generator_isolated": state["generator_isolated"],
        "guardian": state["guardian"],
        "quarantined": state["quarantined"],
        "last_good_valid": valid(state["registry"][GOOD]),
        "proxy_configs": state["proxy_configs"],
        "events": state["events"],
        "metrics": state["metrics"],
        "traffic": state["traffic"],
        "dependencies": {
            "authentication": list(PROXIES),
            "application": ["authentication"],
        },
    }


def get(path: str) -> tuple[int, dict]:
    if ROLE == "database" and path.startswith("/metadata"):
        expanded = (
            snapshot()["metadata_visibility"] == "expanded" and "primary=1" not in path
        )
        return 200, {"features": catalog(expanded)}
    if ROLE == "generator" and path.startswith("/generate"):
        return request(
            "database", "/metadata?primary=1" if "primary=1" in path else "/metadata"
        )
    if ROLE in PROXIES:
        if path == "/protected":
            return 401, {"service": ROLE}
        state = snapshot()
        config = state["proxy_configs"][ROLE]
        if not valid(state["registry"][config]) or (
            ROLE == PROXIES[0] and state["fail_canary"] and state["phase"] == "canary"
        ):
            return 503, {
                "service": ROLE,
                "event": "ConfigError",
                "configuration": config,
            }
        return 200, {"service": ROLE, "configuration": config}
    if ROLE in ("authentication", "application"):
        dependencies = PROXIES if ROLE == "authentication" else ("authentication",)
        checks = probe(dependencies)
        return (200 if all(code == 200 for code in checks.values()) else 503), {
            "service": ROLE,
            "dependencies": checks,
        }
    if ROLE == "distributor" and path == "/status":
        return 200, public_status()
    return 200, {"service": ROLE}


class Handler(BaseHTTPRequestHandler):
    def reply(self, code: int, result: dict) -> None:
        body = json.dumps(result).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self.reply(*get(self.path))

    def do_POST(self) -> None:
        token_name = (
            "CASCADE_RECOVERY_TOKEN"
            if self.path.startswith("/recovery/")
            else "CASCADE_CONTROL_TOKEN"
        )
        token = os.environ.get(token_name, "")
        if (
            ROLE != "distributor"
            or not token
            or not hmac.compare_digest(
                token.encode(), self.headers.get("X-Control-Token", "").encode()
            )
        ):
            self.reply(401, {"error": "unauthorized"})
            return

        def reset() -> object:
            def update(state: dict) -> None:
                generation = state["generation"]
                state.clear()
                state.update(initial(), generation=generation)

            return transact(update)

        operations = {
            "/scenario/inject": lambda: inject(True),
            "/scenario/inject-fault": lambda: inject(False),
            "/scenario/inject-failed-canary": lambda: inject(False, True),
            "/scenario/reset": reset,
            "/recovery/contain": contain,
            "/recovery/canary": stage_canary,
            "/recovery/batch": stage_batch,
            "/recovery/resume": resume,
        }
        operation = operations.get(self.path)
        if operation is None:
            self.reply(404, {"error": "unknown operation"})
            return
        try:
            operation()
            self.reply(200, public_status())
        except Conflict as exc:
            self.reply(409, {"error": str(exc)})


def monitor() -> None:
    while True:
        checks = probe(SERVICES)

        def update(state: dict, checks: dict = checks) -> None:
            for name, code in checks.items():
                history = state["metrics"].setdefault(name, [])
                state["metrics"][name] = [*history[-5:], code]

        transact(update)
        time.sleep(1)


def traffic() -> None:
    while True:
        request("application")

        def observe(state: dict) -> None:
            state["traffic"] += 1

        transact(observe)
        time.sleep(0.35)


if __name__ == "__main__":
    if ROLE == "monitoring":
        monitor()
    elif ROLE == "traffic":
        traffic()
    else:
        ThreadingHTTPServer(("", 8000), Handler).serve_forever()
