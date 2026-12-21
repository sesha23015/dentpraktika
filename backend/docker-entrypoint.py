"""Apply migrations before starting the API."""
from ipaddress import ip_address
import os
import subprocess
import sys

trusted_proxy = os.environ.get("DENTCOURSE_TRUSTED_PROXY")
proxy_options = ["--no-proxy-headers"]
if trusted_proxy:
    proxy_options = ["--proxy-headers", "--forwarded-allow-ips", str(ip_address(trusted_proxy))]

subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
os.execv(sys.executable, [
    sys.executable, "-m", "uvicorn", "dentcourse.api:app",
    "--host", "0.0.0.0", "--port", "8000", "--no-access-log", *proxy_options,
])
