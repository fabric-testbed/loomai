"""The JupyterLab token (credential boundary, WARP spec 05 A2.6).

JupyterLab runs as the backend's user. With an empty token, any local process,
a coding agent running as another Unix user included, could start a kernel or
a terminal on it and act with the backend's full authority. The combined and
hub images therefore start it with a random token:

- The root entrypoint writes the token to :data:`DEFAULT_TOKEN_FILE` (mode
  0600, owned by ``fabric``) and an nginx include that adds
  ``Authorization: token ...`` to every request nginx proxies to JupyterLab.
  The browser never sees the token.
- JupyterLab gets it through ``JUPYTER_TOKEN`` in its environment, never on
  the command line, which every local user can read in ``/proc``.
- The backend reads it here for its own calls to JupyterLab and for an
  on-demand start.
- The ``jupyter_server_mcp`` extension is turned off (:data:`MCP_OFF`):
  it serves notebook tools on its own port with no authentication.

With no token file (the split compose layout, a dev checkout) the token is
empty and JupyterLab runs without one, as before.
"""

from __future__ import annotations

import os

TOKEN_FILE_ENV = "LOOMAI_JUPYTER_TOKEN_FILE"
DEFAULT_TOKEN_FILE = "/etc/loomai/jupyter-token"


def token_file() -> str:
    return os.environ.get(TOKEN_FILE_ENV, "").strip() or DEFAULT_TOKEN_FILE


def jupyter_token() -> str:
    """The JupyterLab token, or "" when this layout runs JupyterLab without one."""
    try:
        with open(token_file()) as f:
            return f.read().strip()
    except OSError:
        return ""


def auth_headers() -> dict[str, str]:
    token = jupyter_token()
    return {"Authorization": f"token {token}"} if token else {}


# jupyter_server_mcp (a Jupyter AI dependency) serves notebook tools, running
# code included, on localhost:3001 with no authentication of its own: it sits
# outside JupyterLab's token. With a token set it is turned off, or the token
# would close one door and leave the other open.
MCP_OFF = "'jupyter_server_mcp': False"


def launch_args(token: str) -> list[str]:
    """Auth arguments for ``jupyter lab``.

    With no token: an empty one, as before. With a token: nothing on the
    command line (the token goes in the environment) and the MCP extension off.
    """
    from app.agent_boundary import boundary_on

    args = ["--ServerApp.password="]
    off = []
    if token:
        off.append(MCP_OFF)
    else:
        args.append("--ServerApp.token=")
    if boundary_on():
        # Jupyter AI personas start coding agents as the backend's user,
        # outside the boundary
        off += ["'jupyter_ai_persona_manager': False", "'jupyter_ai_acp_client': False"]
    if off:
        args.append("--ServerApp.jpserver_extensions={" + ", ".join(off) + "}")
    return args
