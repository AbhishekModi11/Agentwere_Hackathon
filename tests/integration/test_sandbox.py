"""R11.1: Verify CLI validation and the real Compose incident lifecycle."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

import pytest

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "sandbox" / "deploy-cli" / "deploy_cli.py"
COMPOSE = [
    "docker",
    "compose",
    "-p",
    "firstresponder-sandbox",
    "-f",
    "docker-compose.yml",
]
HTTP = build_opener(ProxyHandler({}))


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ([], "required"),
        (["bogus"], "invalid choice"),
        (["deploy"], "required"),
        (["list", "v1"], "unrecognized arguments"),
        (["diff", "v9"], "unknown version: v9"),
        (["deploy", "v9"], "unknown version: v9"),
        (["rollback", "v9"], "unknown version: v9"),
    ],
)
def test_deploy_cli_arguments(tmp_path: Path, args: list[str], message: str) -> None:
    (tmp_path / "deploys.json").write_text('[{"version":"v1"}]', encoding="utf-8")
    version_file = tmp_path / "current_version"
    version_file.write_text("v1\n", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; from pathlib import Path; from deploy_cli import run;"
                "raise SystemExit(run(sys.argv[2:], Path(sys.argv[1])))"
            ),
            str(tmp_path),
            *args,
        ],
        cwd=CLI.parent,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode != 0
    assert result.stderr == ""
    assert message in json.loads(result.stdout)["error"]
    assert version_file.read_text(encoding="utf-8") == "v1\n"


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [*COMPOSE, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if check:
        assert result.returncode == 0, result.stdout + result.stderr
    return result


def deploy_cli(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return compose("run", "--rm", "--no-deps", "-T", "deploy-cli", *args, check=check)


def get(port: int, path: str) -> str:
    with HTTP.open(f"http://127.0.0.1:{port}{path}", timeout=2) as response:
        return response.read().decode()


def wait_for_rate(port: int, version: str, minimum: float, maximum: float) -> float:
    deadline = time.monotonic() + 30
    sample = f'error_rate{{version="{version}"}} '
    observed = None
    while time.monotonic() < deadline:
        for line in get(port, "/metrics").splitlines():
            if line.startswith(sample):
                observed = float(line.removeprefix(sample))
                if minimum <= observed < maximum:
                    return observed
        time.sleep(0.25)
    pytest.fail(
        f"{version} rate never entered [{minimum}, {maximum}) within 30s: {observed}"
    )


def test_sandbox_deploy_and_rollback() -> None:
    try:
        docker = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        pytest.skip(f"Docker unavailable: {error}")
    if docker.returncode:
        pytest.skip(
            f"Docker unavailable: {docker.stderr.strip() or docker.stdout.strip()}"
        )

    compose("up", "-d", "--build", "--wait", "--wait-timeout", "60")
    compose("build", "deploy-cli")
    port = int(os.environ.get("FIRSTRESPONDER_PORT", "8000"))
    assert compose("port", "demo-service", "8000").stdout.strip() == f"127.0.0.1:{port}"
    container = compose("ps", "-q", "demo-service").stdout.strip()
    process_start = compose(
        "exec", "-T", "demo-service", "cat", "/proc/1/stat"
    ).stdout.split()[21]
    try:
        assert json.loads(deploy_cli("rollback", "v1").stdout)["version"] == "v1"
        time.sleep(30)
        assert wait_for_rate(port, "v1", 0, 0.01) < 0.01
        previous_log_count = compose(
            "exec", "-T", "demo-service", "wc", "-l", "/data/logs/app.log"
        ).stdout.split()[0]
        assert json.loads(deploy_cli("deploy", "v2").stdout)["version"] == "v2"
        wait_for_rate(port, "v2", 0.250001, 1.01)
        assert json.loads(get(port, "/health")) == {"version": "v2"}
        logs = compose("exec", "-T", "demo-service", "cat", "/data/logs/app.log").stdout
        assert any(
            (entry := json.loads(line))["event"] == "ConfigError"
            and entry["version"] == "v2"
            and entry["status"] == 500
            for line in logs.splitlines()[int(previous_log_count) :]
        )
        invalid = deploy_cli("deploy", "v9", check=False)
        assert invalid.returncode != 0
        assert json.loads(invalid.stdout) == {"error": "unknown version: v9"}

        assert json.loads(deploy_cli("rollback", "v1").stdout)["version"] == "v1"
        wait_for_rate(port, "v1", 0, 0.01)
        assert json.loads(get(port, "/health")) == {"version": "v1"}
        metrics = get(port, "/metrics")
        assert 'error_rate{version="v2"}' not in metrics
        assert 'work_errors_total{version="v2"}' in metrics
        assert 'work_latency_seconds_count{version="v1"}' in metrics
        assert compose("ps", "-q", "demo-service").stdout.strip() == container
        assert (
            compose("exec", "-T", "demo-service", "cat", "/proc/1/stat").stdout.split()[
                21
            ]
            == process_start
        )
    finally:
        if json.loads(deploy_cli("current").stdout)["version"] != "v1":
            deploy_cli("rollback", "v1")
