"""Apply migrations before starting the API."""
import os
import subprocess
import sys

subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
os.execv(sys.executable, [
    sys.executable, "-m", "uvicorn", "dentcourse.api:app",
    "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers",
])
