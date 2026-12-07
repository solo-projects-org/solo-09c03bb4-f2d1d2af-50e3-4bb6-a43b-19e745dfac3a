"""端到端演示:计量员用同一批配对摘要试几组换算参数。

演示两条主线(与任务要求逐条对应):
  A. 载入样例 4 室 -> /api/trial/fetch 一次取齐并显示版号
     -> 连试 3 组参数(/api/trial/preview,只算不入库)
     -> 仅点一次「保存为草稿」(/api/drafts),库里只留 1 张草稿,
        且单内摘要/参数/结果与最后一次预览一致、旧单复算一致。
  B. 所选室 L1 成功换报(版本 v1->v2)后,用锁定旧批次再次保存
     -> /api/drafts 返回 409 并指出变动实验室,本次不建单(草稿数仍为 1)
     -> 主动重取拿到 v2 批次与新结果(演示恢复路径,不再保存以保持一张草稿)。

用法:
  python tests/demo_trial_flow.py
      自行用容器同款 gunicorn 启动临时库服务(127.0.0.1:8766)。
  BASE_URL=http://127.0.0.1:8000 python tests/demo_trial_flow.py
      对接已经用 Docker Compose / gunicorn 启动的网页。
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
DEFAULT_BASE = "http://127.0.0.1:8766"

PARAM_SETS = [
    ("默认恒等", {"a_old": 1.0, "b_old": 0.0, "a_new": 1.0, "b_new": 0.0}),
    ("轻微仿射", {"a_old": 0.98, "b_old": 0.10, "a_new": 1.02, "b_new": -0.10}),
    ("任务书仿射", {"a_old": 0.92, "b_old": 0.15, "a_new": 1.03, "b_new": -0.25}),
]


class DemoFailure(RuntimeError):
    pass


def http(base, method, path, payload=None, expect=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode())
            status = resp.status
    except urllib.error.HTTPError as e:
        body = json.loads(e.read().decode())
        status = e.code
    if expect is not None and status != expect:
        raise DemoFailure(f"{method} {path} 期望 {expect},实际 {status}: {body}")
    return status, body


def line(char="="):
    print(char * 72)


def wait_ready(base):
    for _ in range(50):
        try:
            urllib.request.urlopen(base + "/api/labs", timeout=2)
            return
        except Exception:
            time.sleep(0.2)
    raise DemoFailure("服务未就绪: " + base)


def run_demo(base: str) -> int:
    failures = []

    def check(name, ok, detail=""):
        print(("  [PASS] " if ok else "  [FAIL] ") + name + (f" —— {detail}" if detail else ""))
        if not ok:
            failures.append(name)

    line()
    print("场景 A:同一批 4 室摘要,连调 3 组参数,只保存一张草稿")
    line("-")

    st, _ = http(base, "POST", "/api/samples/load", expect=200)
    print("  1) 载入网页样例(4 室)入库")

    st, fetched = http(base, "POST", "/api/trial/fetch",
                       {"lab_codes": ["L1", "L2", "L3", "L4"]}, expect=200)
    batch = fetched["labs"]
    print("  2) 选定 L1-L4 后一次取齐摘要,各室版号:")
    for lab in batch:
        print(f"     - {lab['lab_code']}: n={lab['n']}, version=v{lab['version']}, "
              f"updated_at={lab['updated_at']}")
    check("一次取齐 4 室且均带版号",
          len(batch) == 4 and all(l["version"] == 1 for l in batch))

    preview_results = []
    print("  3) 调参 3 组(沿用同一批锁定摘要,POST /api/trial/preview,不入库):")
    for label, params in PARAM_SETS:
        st, prev = http(base, "POST", "/api/trial/preview",
                        {"labs": batch, "params": params}, expect=200)
        r = prev["result"]
        preview_results.append((label, params, r))
        print(f"     · {label:8s} 参数={params}")
        print(f"       d̄={r['grand_mean_diff']:.6f}  "
              f"SS_within={r['ss_within']:.6f}  "
              f"SS_between={r['ss_between']:.6f}  "
              f"SS_total={r['ss_total']:.6f}")
        check(f"[{label}] 分解恒等",
              abs(r["ss_within"] + r["ss_between"] - r["ss_total"]) < 1e-9)

    st, sheets_before = http(base, "GET", "/api/sheets", expect=200)
    check("调参预览阶段没有产生任何核查单", sheets_before["sheets"] == [],
          f"当前单数={len(sheets_before['sheets'])}")

    final_label, final_params, final_result = preview_results[-1]
    print(f"  4) 按最后一组参数「{final_label}」点一次「保存为草稿」"
          f"(POST /api/drafts)")
    st, saved = http(base, "POST", "/api/drafts",
                     {"labs": batch, "params": final_params}, expect=200)
    sheet_id = saved["sheet_id"]
    print(f"     草稿单号: {sheet_id}  status={saved['status']}")
    check("保存返回 draft 且单号非空", saved["status"] == "draft" and bool(sheet_id))
    check("单内参数与最后预览一致", saved["params"] == final_params)
    check("单内快照为锁定批次(4 室 v1)",
          [(s["lab_code"], s["version"]) for s in saved["snapshot"]]
          == [("L1", 1), ("L2", 1), ("L3", 1), ("L4", 1)])
    for key in ("grand_mean_diff", "ss_total", "ss_within", "ss_between"):
        check(f"单内结果 {key} 与当前预览一致",
              saved["result"][key] == final_result[key])

    st, sheets_after = http(base, "GET", "/api/sheets", expect=200)
    print("  5) 核查单列表:")
    for s in sheets_after["sheets"]:
        print(f"     - {s['sheet_id']} [{s['status']}] created={s['created_at']}")
    check("调完几组参数后库里只留这一张草稿",
          len(sheets_after["sheets"]) == 1
          and sheets_after["sheets"][0]["sheet_id"] == sheet_id,
          f"单数={len(sheets_after['sheets'])}")

    st, detail = http(base, "GET", f"/api/sheets/{sheet_id}", expect=200)
    check("旧单复算(recompute_matches)通过", detail["recompute_matches"] is True)

    line()
    print("场景 B:所选室 L1 成功换报后,保存被拒且本次不建单")
    line("-")
    # 用与 tests 相同的自洽平移构造 L1 换报(y 整体 +1.5):版本自增到 v2
    l1 = next(l for l in batch if l["lab_code"] == "L1")
    shifted = dict(l1)
    shift = 1.5
    n = l1["n"]
    shifted["sum_y"] = l1["sum_y"] + n * shift
    shifted["sum_yy"] = l1["sum_yy"] + 2 * shift * l1["sum_y"] + n * shift * shift
    shifted["sum_xy"] = l1["sum_xy"] + shift * l1["sum_x"]
    st, rep = http(base, "POST", "/api/labs", shifted, expect=200)
    print(f"  6) L1 成功换报:replaced={rep['replaced']}  "
          f"version v{l1['version']} -> v{rep['lab']['version']}")
    check("L1 换报后版本为 v2", rep["lab"]["version"] == 2)

    print("  7) 仍用取数时锁定的 v1 批次 + 同参数再次保存:")
    st, rejected = http(base, "POST", "/api/drafts",
                        {"labs": batch, "params": final_params}, expect=409)
    print(f"     HTTP 409 error={rejected['error']}")
    for s in rejected.get("stale", []):
        print(f"     变动实验室: {s['lab_code']} "
              f"v{s['trial_version']} -> v{s['current_version']}")
    check("409 指出变动实验室为 L1(v1→v2)",
          len(rejected.get("stale", [])) == 1
          and rejected["stale"][0]["lab_code"] == "L1"
          and rejected["stale"][0]["trial_version"] == 1
          and rejected["stale"][0]["current_version"] == 2
          and rejected.get("need_refetch") is True)

    st, sheets_blocked = http(base, "GET", "/api/sheets", expect=200)
    check("被拒后草稿数仍为 1(本次不建单)",
          len(sheets_blocked["sheets"]) == 1
          and sheets_blocked["sheets"][0]["sheet_id"] == sheet_id,
          f"单数={len(sheets_blocked['sheets'])}")

    print("  8) 按提示主动重新取数:")
    st, refetched = http(base, "POST", "/api/trial/fetch",
                         {"lab_codes": ["L1", "L2", "L3", "L4"]}, expect=200)
    new_l1 = next(l for l in refetched["labs"] if l["lab_code"] == "L1")
    print(f"     新批次 L1 version=v{new_l1['version']}")
    st, new_prev = http(base, "POST", "/api/trial/preview",
                        {"labs": refetched["labs"], "params": final_params},
                        expect=200)
    print(f"     新结果 SS_total={new_prev['result']['ss_total']:.6f} "
          f"(旧预览 SS_total={final_result['ss_total']:.6f})")
    check("重取拿到 v2 且新预览成功",
          new_l1["version"] == 2 and new_prev["result"]["ss_total"] != final_result["ss_total"])
    st, sheets_final = http(base, "GET", "/api/sheets", expect=200)
    check("恢复路径演示后仍只有最初那一张草稿",
          len(sheets_final["sheets"]) == 1)

    line()
    if failures:
        print(f"演示完成,{len(failures)} 项断言失败: {failures}")
        return 1
    print("演示全部断言通过:多组参数仅留一张草稿;所选室换报后保存被拒且不建单。")
    return 0


def main() -> int:
    base = os.environ.get("BASE_URL")
    server = None
    db_path = None
    if base:
        base = base.rstrip("/")
        print(f"对接已运行的服务: {base}")
        wait_ready(base)
    else:
        fd, db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        env = dict(os.environ, METRO_DB_PATH=db_path)
        server = subprocess.Popen(
            [sys.executable, "-m", "gunicorn",
             "--bind=127.0.0.1:8766", "--workers=2", "run:app"],
            cwd=ROOT, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        base = DEFAULT_BASE
        try:
            wait_ready(base)
        except DemoFailure:
            out = server.stdout.read() if server.stdout else ""
            print(out)
            server.send_signal(signal.SIGTERM)
            return 2
    try:
        return run_demo(base)
    finally:
        if server is not None:
            server.send_signal(signal.SIGTERM)
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
        if db_path and os.path.exists(db_path):
            os.unlink(db_path)


if __name__ == "__main__":
    sys.exit(main())
