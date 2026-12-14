"""Copy only completed V0.4 jobs. Original DB is read-only for this import."""
import psycopg
from psycopg.types.json import Jsonb

import jobs


def copy_history():
    jobs.init()
    with psycopg.connect(host="127.0.0.1",port=55432,user="postgres",password=jobs.password(),
                          dbname="deepinsight") as source, jobs.db() as target:
        source.read_only = True
        total = 0
        for key,question,result,created in source.execute(
                "SELECT id,question,result,created FROM jobs WHERE status='completed'"):
            if target.execute("""INSERT INTO jobs(id,question,approval,status,result,created)
                VALUES(%s,%s,false,'completed',%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
                (key,question,Jsonb(result),created)).fetchone():
                for ts,kind,data in source.execute("SELECT ts,kind,data FROM events WHERE job=%s ORDER BY seq",(key,)):
                    target.execute("INSERT INTO events(job,ts,kind,data) VALUES(%s,%s,%s,%s)",
                                   (key,ts,kind,Jsonb(data)))
                total += 1
        return total


if __name__ == "__main__":
    print("Copied:",copy_history())
