"""Local emergency stop commands (R7)."""

import httpx
import typer

from firstresponder.killswitch import write_kill_flag
from firstresponder.settings import Settings

app = typer.Typer(no_args_is_help=True, add_completion=False)
_ORIGIN = "http://127.0.0.1:8080"


def _control_request(
    path: str, settings: Settings, method: str = "POST"
) -> httpx.Response:
    token = settings.control_token
    headers = {"X-Control-Token": token.get_secret_value()} if token else {}
    with httpx.Client(base_url=_ORIGIN, timeout=0.75, trust_env=False) as client:
        return client.request(method, path, headers=headers)


@app.command()
def kill() -> None:
    """Write the local stop flag and request an immediate API stop."""
    settings = Settings()
    flag_written = False
    try:
        write_kill_flag(settings.kill_flag_path)
        flag_written = True
        typer.echo("Kill flag written.")
    except OSError:
        typer.echo("Could not write the kill flag.", err=True)

    try:
        response = _control_request("/kill", settings)
        if response.is_success:
            typer.echo("API confirmed shutdown.")
            return
        typer.echo(f"API did not confirm shutdown (HTTP {response.status_code}).")
    except (httpx.RequestError, UnicodeError):
        typer.echo("Could not reach the control API.")

    if flag_written:
        typer.echo("The local watcher will process the kill flag.")
    else:
        raise typer.Exit(1)


@app.command("kill-status")
def kill_status() -> None:
    """Show the running server's stop status, or inspect the flag offline."""
    try:
        with httpx.Client(base_url=_ORIGIN, timeout=0.75, trust_env=False) as client:
            response = client.get("/kill/status")
            response.raise_for_status()
            status = response.json()
        typer.echo("Engaged." if status["engaged"] else "Ready.")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        if Settings().kill_flag_path.exists():
            typer.echo("API unavailable. Kill flag present.")
        else:
            typer.echo("API unavailable. Running status unknown.")


@app.command("kill-reset")
def kill_reset() -> None:
    """Ask the authenticated local API to clear the stop latch."""
    try:
        response = _control_request("/kill/reset", Settings())
    except (httpx.RequestError, UnicodeError):
        typer.echo(
            "API unavailable. To reset offline, stop the process, "
            "delete the flag manually, then restart.",
            err=True,
        )
        raise typer.Exit(1) from None
    if not response.is_success:
        typer.echo(f"API refused reset (HTTP {response.status_code}).", err=True)
        raise typer.Exit(1)
    typer.echo("Kill switch reset.")


@app.command()
def approvals() -> None:
    """List pending sandbox actions requiring human approval."""
    response = _approval_request("/approvals", method="GET")
    typer.echo(response.text)


def _approval_request(path: str, method: str = "POST") -> httpx.Response:
    try:
        response = _control_request(path, Settings(), method)
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        typer.echo(
            f"Control API refused the request (HTTP {exc.response.status_code}).",
            err=True,
        )
        raise typer.Exit(1) from None
    except (httpx.RequestError, UnicodeError):
        typer.echo("Could not reach the control API.", err=True)
        raise typer.Exit(1) from None
    return response


def _decide_approval(approval_id: str, decision: str) -> None:
    if len(approval_id) != 32 or any(
        char not in "0123456789abcdef" for char in approval_id
    ):
        raise typer.BadParameter("Expected an approval ID from the approvals command")
    response = _approval_request(f"/approvals/{approval_id}/{decision}")
    typer.echo(f"{approval_id} {response.json()['status']}")


@app.command()
def approve(approval_id: str) -> None:
    """Approve one pending sandbox action."""
    _decide_approval(approval_id, "approve")


@app.command()
def deny(approval_id: str) -> None:
    """Deny one pending sandbox action."""
    _decide_approval(approval_id, "deny")


@app.command()
def serve() -> None:
    """Start the local incident agent and control API (R1, R2, R7)."""
    import uvicorn

    uvicorn.run(
        "firstresponder.main:create_agent_app",
        factory=True,
        host="127.0.0.1",
        port=8080,
    )
