"""Copy completed local reports to job history once. Never modify the original files."""
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from psycopg.types.json import Jsonb

import jobs


def migrate(path):
    key = UUID(path.stem).hex
    data = json.loads(path.read_text(encoding="utf-8"))
    report = data["report"]
    created = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    if not report.get("sections") or any(not s["url"].startswith("https://") for s in data["sources"]):
        raise ValueError("unexpected report")
    with jobs.db() as c:
        row = c.execute("""INSERT INTO jobs(id,question,status,approval,created,result)
            VALUES (%s,%s,'completed',false,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
            (key,report["question"],created,Jsonb(data))).fetchone()
        if not row:
            return 0
        jobs.log(c,key,"progress","从本地历史报告导入，未记录完整执行过程")
        for source in data["sources"]:
            jobs.log(c,key,"source",source)
        if "usage" in data:
            jobs.log(c,key,"usage",data["usage"])
        jobs.log(c,key,"done",report)
        jobs.log(c,key,"state","completed")
    return 1


if __name__ == "__main__":
    jobs.init()
    total = 0
    for file in Path(__file__).with_name("runs").glob("*.json"):
        try:
            total += migrate(file)
        except (KeyError,ValueError,TypeError):
            print("Skipped",file.name)
    print("Imported", total)

