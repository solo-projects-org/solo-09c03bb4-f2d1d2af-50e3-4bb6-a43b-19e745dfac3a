"""端到端冒烟:用容器同款 gunicorn 起服务,经真实 HTTP 走关键操作。

用法: python tests/smoke_e2e.py
会自行启动/停止 gunicorn,使用临时 SQLite,不影响开发库。
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "http://127.0.0.1:8765"


def http(method, path, payload=None, expect=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode())
            status = resp.status
    except urllib.error.HTTPError as e:
        body = json.loads(e.read().decode())
        status = e.code
    if expect is not None and status != expect:
        raise AssertionError(f"{method} {path} 期望 {expect}, 实际 {status}: {body}")
    return status, body


def main() -> int:
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    env = dict(os.environ, METRO_DB_PATH=db_path)
    server = subprocess.Popen(
        [sys.executable, "-m", "gunicorn",
         "--bind=127.0.0.1:8765", "--workers=2", "run:app"],
        cwd=ROOT, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(BASE + "/api/labs", timeout=2)
                break
            except Exception:
                time.sleep(0.2)
        else:
            out = server.stdout.read() if server.stdout else ""
            raise RuntimeError("服务启动失败:\n" + out)

        checks = []

        def check(name, ok, detail=""):
            checks.append((name, ok, detail))
            print(("PASS" if ok else "FAIL"), name, detail)

        # 1. 首页可打开
        try:
            with urllib.request.urlopen(BASE + "/", timeout=5) as r:
                check("GET / 首页", r.status == 200
                      and "量具比对".encode() in r.read())
        except Exception as e:
            check("GET / 首页", False, str(e))

        # 2. 缺项退回
        st, body = http("POST", "/api/labs",
                        {"lab_code": "E1", "n": 2}, expect=400)
        check("缺项摘要被退回(400)", st == 400 and "缺项" in body["error"])

        # 3. 合法上报 + 替换升版本(y 整体加 1.5,保持摘要自洽)
        lab = {"lab_code": "E1", "n": 3,
               "sum_x": 30.0, "sum_y": 33.0, "sum_xx": 302.0,
               "sum_yy": 365.0, "sum_xy": 332.0}
        st, body = http("POST", "/api/labs", lab, expect=200)
        v1 = body["lab"]["version"]
        shifted = dict(lab,
                       sum_y=lab["sum_y"] + 3 * 1.5,
                       sum_yy=lab["sum_yy"] + 2 * 1.5 * lab["sum_y"]
                       + 3 * 1.5 * 1.5,
                       sum_xy=lab["sum_xy"] + 1.5 * lab["sum_x"])
        st, body = http("POST", "/api/labs", shifted, expect=200)
        check("换报整份替换且版本+1",
              body["replaced"] and body["lab"]["version"] == v1 + 1)

        # 4. 载入样例并试算
        http("POST", "/api/samples/load", expect=200)
        st, body = http("POST", "/api/trial", {
            "lab_codes": ["L1", "L2", "L3", "L4"],
            "params": {"a_old": 1, "b_old": 0, "a_new": 1, "b_new": 0}},
            expect=200)
        r = body["result"]
        identity = abs((r["ss_within"] + r["ss_between"]) - r["ss_total"]) < 1e-6
        check("试算分解恒等 SS_within+SS_between=SS_total", identity,
              f"within={r['ss_within']:.6f} between={r['ss_between']:.6f} "
              f"total={r['ss_total']:.6f} mean={r['grand_mean_diff']:.6f}")
        check("室间偏移分量非零(样例设计)", r["ss_between"] > 0)
        check("逐室贡献之和等于总体分量",
              abs(sum(x["within_ss"] for x in r["per_lab"])
                  - r["ss_within"]) < 1e-6
              and abs(sum(x["between_ss"] for x in r["per_lab"])
                      - r["ss_between"]) < 1e-6)
        draft = body["sheet_id"]

        # 5. 所选实验室换报 -> 签发被拒
        st, sample = http("GET", "/api/samples", expect=200)
        l1 = next(x for x in sample["labs"] if x["lab_code"] == "L1")
        http("POST", "/api/labs", {k: v for k, v in l1.items()
             if k != "pairs"}, expect=200)
        st, body = http("POST", f"/api/sheets/{draft}/issue", expect=409)
        check("所选室换报后签发被拒(409)", st == 409
              and body["stale"][0]["lab_code"] == "L1")

        # 6. 重新试算 -> 签发成功
        st, body = http("POST", "/api/trial", {
            "lab_codes": ["L1", "L2", "L3", "L4"],
            "params": {"a_old": 1, "b_old": 0, "a_new": 1, "b_new": 0}},
            expect=200)
        draft2 = body["sheet_id"]
        st, body = http("POST", f"/api/sheets/{draft2}/issue", expect=200)
        check("重算后签发成功", body["status"] == "issued")

        # 7. 旧单复算一致
        st, body = http("GET", f"/api/sheets/{draft2}", expect=200)
        check("旧单按单号复算且结果一致", body["recompute_matches"])

        # 8. 未选实验室换报不影响另一张单
        st, body = http("POST", "/api/trial", {
            "lab_codes": ["E1"],
            "params": {"a_old": 1, "b_old": 0, "a_new": 1, "b_new": 0}},
            expect=200)
        e1_draft = body["sheet_id"]
        # E1 再次自洽换报(y 再加 0.5),使其草稿过期
        shifted2 = dict(shifted,
                        sum_y=shifted["sum_y"] + 3 * 0.5,
                        sum_yy=shifted["sum_yy"] + 2 * 0.5 * shifted["sum_y"]
                        + 3 * 0.5 * 0.5,
                        sum_xy=shifted["sum_xy"] + 0.5 * shifted["sum_x"])
        http("POST", "/api/labs", shifted2, expect=200)
        st, body = http("POST", f"/api/sheets/{e1_draft}/issue", expect=409)
        # E1 是该单的所选室,这里应被拒;换一个未选室验证不拦截
        st, body = http("POST", "/api/trial", {
            "lab_codes": ["L1"],
            "params": {"a_old": 1, "b_old": 0, "a_new": 1, "b_new": 0}},
            expect=200)
        l1_draft = body["sheet_id"]
        st, body = http("POST", f"/api/sheets/{l1_draft}/issue", expect=200)
        check("未选实验室(E1)换报不影响 L1 核查单签发",
              body["status"] == "issued")

        # 9. 换报被退回不影响签发
        st, body = http("POST", "/api/trial", {
            "lab_codes": ["L2"],
            "params": {"a_old": 1, "b_old": 0, "a_new": 1, "b_new": 0}},
            expect=200)
        l2_draft = body["sheet_id"]
        st, _ = http("POST", "/api/labs",
                     {"lab_code": "L2", "n": -1}, expect=400)
        st, body = http("POST", f"/api/sheets/{l2_draft}/issue", expect=200)
        check("所选室换报被退回时仍可签发", body["status"] == "issued")

        failed = [c for c in checks if not c[1]]
        print(f"\n{len(checks) - len(failed)}/{len(checks)} 项通过")
        return 1 if failed else 0
    finally:
        server.send_signal(signal.SIGTERM)
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        os.unlink(db_path)


if __name__ == "__main__":
    sys.exit(main())
