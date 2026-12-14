"""Windows development launcher. Keep this console open while using the workbench."""
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT=Path(__file__).resolve().parent
URL="http://127.0.0.1:8771/"
PY=ROOT/".venv"/"Scripts"/"python.exe"


def ready():
    try:
        with urllib.request.urlopen(URL+"openapi.json",timeout=2) as r:
            import json
            info=json.load(r)["info"]
            return info["title"]=="DeepInsight" and info["version"]=="1.0"
    except (OSError,ValueError,KeyError):
        return False


def main():
    os.chdir(ROOT)
    if os.name=="nt":
        import msvcrt
        lock=(ROOT/"launcher.lock").open("a+b")
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            print("DeepInsight 启动器已在运行。")
            if "--no-browser" not in sys.argv and ready():
                webbrowser.open(URL)
            return
    if not os.getenv("DASHSCOPE_API_KEY"):
        print("未检测到 DASHSCOPE_API_KEY，仍可查看历史和评测。")
    if not PY.exists():
        subprocess.run([sys.executable,"-m","venv",".venv"],check=True)
    subprocess.run([PY,"-m","pip","install","--disable-pip-version-check","-q","-r","requirements.txt"],check=True)
    subprocess.run([PY,"init_local.py"],check=True)
    subprocess.run(["docker","compose","up","-d","knowledge","redis"],check=True)
    if subprocess.run(["docker","image","inspect","python:3.13-alpine"],stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL).returncode:
        subprocess.run(["docker","pull","python:3.13-alpine"],check=True)
    for _ in range(30):
        if subprocess.run(["docker","compose","exec","-T","knowledge","pg_isready","-U","postgres"],
                          stdout=subprocess.DEVNULL).returncode==0:
            break
        time.sleep(1)
    else:
        raise RuntimeError("PostgreSQL 未就绪")
    children=[]
    try:
        if not ready():
            children.append(subprocess.Popen([PY,"-m","uvicorn","app:app","--host","127.0.0.1","--port","8771"]))
            for _ in range(45):
                if children[0].poll() is not None:
                    raise RuntimeError("API 启动失败，请检查端口 8771")
                if ready():
                    break
                time.sleep(1)
            else:
                raise RuntimeError("API 启动超时")
        check="import jobs;print(bool(jobs.queue.control.ping(destination=['deep10@local'],timeout=2)))"
        if subprocess.check_output([PY,"-c",check],text=True).strip()!="True":
            children.append(subprocess.Popen([PY,"-m","celery","-A","jobs:queue","worker","--pool=solo",
                "--loglevel=WARNING","--without-gossip","--without-mingle","-n","deep10@local"]))
            for _ in range(6):
                if subprocess.check_output([PY,"-c",check],text=True).strip()=="True":
                    break
            else:
                raise RuntimeError("Worker 未就绪")
        print("DeepInsight 1.0 · "+URL,flush=True)
        if "--no-browser" not in sys.argv:
            webbrowser.open(URL)
        while children:
            if any(p.poll() is not None for p in children):
                raise RuntimeError("后台进程已退出，请查看上方日志")
            time.sleep(2)
    except KeyboardInterrupt:
        pass
    finally:
        for p in reversed(children):
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=10)


if __name__=="__main__":
    main()

