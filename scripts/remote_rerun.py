"""远端仓库复跑：从 codeload 公开下载指定 commit，跑 pytest 与离线 demo，结果写 evidence/codeload-check.log。

用法：python scripts/remote_rerun.py <40 位 commit sha>
"""
import io, tarfile, urllib.request, subprocess, sys, os, tempfile, pathlib, shutil

D = pathlib.Path(__file__).resolve().parents[1]
COMMIT = sys.argv[1] if len(sys.argv) > 1 else ""
if len(COMMIT) < 40:
    print("用法：python scripts/remote_rerun.py <40 位 commit sha>")
    raise SystemExit(2)
URL = "https://codeload.github.com/liaoyuqing/clawhunt-2419-event-plan-export/tar.gz/" + COMMIT
with urllib.request.urlopen(URL, timeout=120) as r:
    data = r.read()
    code = r.status
print("CODELOAD_HTTP =", code)
tmp = pathlib.Path(tempfile.mkdtemp(prefix="remote-"))
with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
    tf.extractall(tmp)
root = next(p for p in tmp.iterdir())
env = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
env["PYTHONIOENCODING"] = "utf-8"
lines = ["# 远端仓库复跑（codeload 公开下载，不注入任何 APP_* 环境变量）",
         "commit = " + COMMIT, "codeload_http = %d" % code]
t = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=str(root), env=env,
                   capture_output=True, text=True, encoding="utf-8", errors="replace")
print("REMOTE_PYTEST_EXIT =", t.returncode)
print(t.stdout.strip().splitlines()[-1])
lines.append("remote_pytest_exit = %d" % t.returncode)
for l in t.stdout.splitlines():
    if l.startswith("FAILED"):
        lines.append("FAILED_LINE = " + l.strip())
lines.append("remote_pytest_last_line = %s" % t.stdout.strip().splitlines()[-1])
dm = subprocess.run([sys.executable, "-m", "event_plan_export.demo", "--now", "2026-09-18T10:00:00Z"], cwd=str(root), env=env,
                    capture_output=True, text=True, encoding="utf-8", errors="replace")
print("REMOTE_DEMO_EXIT =", dm.returncode)
print(dm.stdout.strip())
lines.append("remote_demo_exit = %d" % dm.returncode)
for l in dm.stdout.strip().splitlines():
    lines.append("remote_demo_line = " + l)
# 复现第 ② 步：seed 脚本单独跑（临时 SQLite，不联网）
seed_db = tmp / "remote-seed.db"
sd = subprocess.run([sys.executable, "scripts/seed_demo_data.py", "--database-url", "sqlite:///" + str(seed_db)],
                    cwd=str(root), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
print("REMOTE_SEED_EXIT =", sd.returncode)
print(sd.stdout.strip())
lines.append("remote_seed_exit = %d" % sd.returncode)
for l in sd.stdout.strip().splitlines():
    lines.append("remote_seed_line = " + l)
(D / "evidence" / "codeload-check.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
shutil.rmtree(tmp, ignore_errors=True)
