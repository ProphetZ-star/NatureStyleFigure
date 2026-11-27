"""One-time setup on a new computer (any Python >= 3.10, standard library only):

    python setup_env.py

Creates originlab-mcp/.venv next to this folder, installs the MCP server with the tested dependency
versions (falling back to the version ranges in its pyproject.toml when a pinned one is not available for
this Python), then runs the self-test `nature_style.py --check` (Origin must be installed).
Run it again after moving the folders: a virtualenv stops working when its folder moves.
"""
import shutil
import subprocess
import sys
import venv
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> int:
    if sys.version_info < (3, 10):
        print(f"Python 3.10 or newer is needed (this is {sys.version.split()[0]}).")
        return 1
    mcp = next((p for p in (HERE.parent / "originlab-mcp", HERE / "originlab-mcp") if (p / "pyproject.toml").exists()),
               None)
    if mcp is None:
        print("originlab-mcp folder not found: put it next to NatureStyle (or inside it).")
        return 1
    env = mcp / ".venv"
    py = env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if py.exists() and subprocess.call([str(py), "-c", "pass"], stderr=subprocess.DEVNULL) != 0:
        print(f"{env} is broken (moved?), recreating it")
        shutil.rmtree(env)
    if not py.exists():
        print(f"creating {env}")
        venv.create(env, with_pip=True)

    def pip(*args: str) -> int:
        return subprocess.call([str(py), "-m", "pip", "install", "--disable-pip-version-check", *args])

    if pip("-r", str(mcp / "requirements.lock.txt")) != 0:
        print("some pinned versions are not available for this Python; using the ranges from pyproject.toml")
    if pip("-e", str(mcp)) != 0:
        print("installing originlab-mcp failed (see pip's message above)")
        return 1
    print("\nself-test:")
    return subprocess.call([str(py), str(HERE / "nature_style.py"), "--check"])


if __name__ == "__main__":
    sys.exit(main())
