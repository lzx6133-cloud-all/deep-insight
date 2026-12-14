"""Local stdio MCP server. Only a fixed program can be run."""
import json
import subprocess
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP

server = FastMCP("DeepInsight Analytics", log_level="ERROR")


@server.tool()
def aggregate(rows: list[list[str]], operation: Literal["sum","mean"]) -> dict:
    """Group numeric observations by label and return their sum or arithmetic mean."""
    if not (1 <= len(rows) <= 2000) or len({row[0] for row in rows})>20:
        raise ValueError("invalid data size")
    script = Path(__file__).with_name("sandbox_stats.py").read_text(encoding="utf8")
    args = ["docker","run","--rm","--pull=never","-i","--network=none","--read-only",
            "--user=65534:65534","--cap-drop=ALL","--security-opt=no-new-privileges",
            "--memory=96m","--cpus=0.5","--pids-limit=24",
            "python:3.13-alpine","python","-IB","-c",script]
    response = subprocess.run(args, input=json.dumps(dict(rows=rows,operation=operation)),
                              capture_output=True,timeout=18,text=True,check=True)
    return json.loads(response.stdout)


if __name__=="__main__":
    server.run(transport="stdio")

