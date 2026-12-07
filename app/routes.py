"""HTTP 路由。

上报:  POST /api/labs            整份替换 upsert,缺项/非法退回(400)
查询:  GET  /api/labs
样例:  GET  /api/samples         样例原始配对与摘要
       POST /api/samples/load    把样例摘要写入数据库
试算:  POST /api/trial           勾选实验室 + 换算参数,生成草稿核查单
签发:  POST /api/sheets/<id>/issue
             签发前核对:所选实验室若已成功换报(版本变化)则拒绝签发(409),
             要求重新试算;未选实验室换报或换报被退回不影响签发。
旧单:  GET  /api/sheets          核查单列表
       GET  /api/sheets/<id>     按单号取原摘要与参数并重新复算
"""
import json
import math
import uuid
from datetime import datetime
from typing import Any

from flask import Blueprint, jsonify, render_template, request

from . import samples
from .db import get_db
from .stats import compute, validate_params

bp = Blueprint("main", __name__)

_SUM_FIELDS = ("sum_x", "sum_y", "sum_xx", "sum_yy", "sum_xy")
_LAB_FIELDS = ("lab_code", "n", *_SUM_FIELDS)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _new_sheet_id() -> str:
    return "CHK-" + uuid.uuid4().hex[:10].upper()


def _err(message: str, status: int = 400, **extra):
    payload = {"ok": False, "error": message}
    payload.update(extra)
    return jsonify(payload), status


def _finite_number(value, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} 必须是数值")
    f = float(value)
    if not math.isfinite(f):
        raise ValueError(f"{field} 必须是有限数值")
    return f


def _validate_payload(data) -> dict:
    """校验上报摘要:缺项即退回,配对数须为正整数。"""
    if not isinstance(data, dict):
        raise ValueError("请求体必须是 JSON 对象")
    missing = [f for f in _LAB_FIELDS if f not in data or data[f] is None or data[f] == ""]
    if missing:
        raise ValueError("摘要缺项: " + ", ".join(missing))

    code = data["lab_code"]
    if not isinstance(code, str) or not code.strip():
        raise ValueError("lab_code 不能为空")
    code = code.strip()
    if len(code) > 40:
        raise ValueError("lab_code 最长 40 个字符")

    n = data["n"]
    if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
        raise ValueError("配对数 n 须为正整数")

    clean = {"lab_code": code, "n": n}
    for f in _SUM_FIELDS:
        clean[f] = _finite_number(data[f], f)
    return clean


def _lab_row_to_dict(row) -> dict:
    return {k: row[k] for k in ("lab_code", "n", "sum_x", "sum_y",
                                "sum_xx", "sum_yy", "sum_xy", "version",
                                "updated_at")}


# ---------------------------------------------------------------- 页面
@bp.get("/")
def index():
    return render_template("index.html")


# ---------------------------------------------------------------- 实验室
@bp.get("/api/labs")
def list_labs():
    rows = get_db().execute(
        "SELECT * FROM labs ORDER BY lab_code"
    ).fetchall()
    return jsonify({"ok": True, "labs": [_lab_row_to_dict(r) for r in rows]})


@bp.post("/api/labs")
def upsert_lab():
    """同一实验室换报 = 整份替换;校验不过时原数据保持不变。"""
    data = request.get_json(silent=True)
    try:
        clean = _validate_payload(data)
    except ValueError as exc:
        return _err(f"上报被退回: {exc}")

    db = get_db()
    existing = db.execute(
        "SELECT version FROM labs WHERE lab_code = ?", (clean["lab_code"],)
    ).fetchone()
    replaced = existing is not None
    version = (existing["version"] + 1) if replaced else 1

    db.execute(
        """
        INSERT INTO labs (lab_code, n, sum_x, sum_y, sum_xx, sum_yy, sum_xy,
                          version, updated_at)
        VALUES (:lab_code, :n, :sum_x, :sum_y, :sum_xx, :sum_yy, :sum_xy,
                :version, :updated_at)
        ON CONFLICT(lab_code) DO UPDATE SET
            n=excluded.n, sum_x=excluded.sum_x, sum_y=excluded.sum_y,
            sum_xx=excluded.sum_xx, sum_yy=excluded.sum_yy,
            sum_xy=excluded.sum_xy, version=excluded.version,
            updated_at=excluded.updated_at
        """,
        {**clean, "version": version, "updated_at": _now()},
    )
    db.commit()
    row = db.execute("SELECT * FROM labs WHERE lab_code = ?",
                     (clean["lab_code"],)).fetchone()
    return jsonify({
        "ok": True,
        "replaced": replaced,
        "lab": _lab_row_to_dict(row),
        "message": f"实验室 {clean['lab_code']} "
                   + ("整份替换成功" if replaced else "首次上报成功"),
    })


# ---------------------------------------------------------------- 样例
@bp.get("/api/samples")
def get_samples():
    return jsonify({
        "ok": True,
        "params": samples.SAMPLE_PARAMS,
        "labs": samples.SAMPLE_LABS,
    })


@bp.post("/api/samples/load")
def load_samples():
    db = get_db()
    loaded = []
    for row in samples.SAMPLE_LABS:
        existing = db.execute(
            "SELECT version FROM labs WHERE lab_code = ?", (row["lab_code"],)
        ).fetchone()
        version = (existing["version"] + 1) if existing else 1
        db.execute(
            """
            INSERT INTO labs (lab_code, n, sum_x, sum_y, sum_xx, sum_yy, sum_xy,
                              version, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(lab_code) DO UPDATE SET
                n=excluded.n, sum_x=excluded.sum_x, sum_y=excluded.sum_y,
                sum_xx=excluded.sum_xx, sum_yy=excluded.sum_yy,
                sum_xy=excluded.sum_xy, version=excluded.version,
                updated_at=excluded.updated_at
            """,
            (row["lab_code"], row["n"], row["sum_x"], row["sum_y"],
             row["sum_xx"], row["sum_yy"], row["sum_xy"], version, _now()),
        )
        loaded.append({"lab_code": row["lab_code"], "version": version})
    db.commit()
    return jsonify({"ok": True, "loaded": loaded})


# ---------------------------------------------------------------- 试算 / 签发
def _fetch_labs(codes: list[str]) -> list[dict]:
    if not codes:
        raise ValueError("请至少勾选一个实验室")
    if len(set(codes)) != len(codes):
        raise ValueError("勾选的实验室有重复")
    placeholders = ",".join("?" for _ in codes)
    rows = get_db().execute(
        f"SELECT * FROM labs WHERE lab_code IN ({placeholders})", codes
    ).fetchall()
    found = {r["lab_code"] for r in rows}
    missing = [c for c in codes if c not in found]
    if missing:
        raise ValueError("数据库中不存在这些实验室: " + ", ".join(missing))
    order = {c: i for i, c in enumerate(codes)}
    return sorted((_lab_row_to_dict(r) for r in rows),
                  key=lambda r: order[r["lab_code"]])


@bp.post("/api/trial")
def trial():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _err("请求体必须是 JSON 对象")
    try:
        params = validate_params(data.get("params"))
        labs = _fetch_labs(data.get("lab_codes") or [])
        result = compute(labs, params)
    except ValueError as exc:
        return _err(str(exc))

    snapshot = [{k: lab[k] for k in
                 ("lab_code", "n", "sum_x", "sum_y", "sum_xx", "sum_yy",
                  "sum_xy", "version")} for lab in labs]
    sheet_id = _new_sheet_id()
    now = _now()
    db = get_db()
    db.execute(
        "INSERT INTO sheets (sheet_id, status, params, labs, result,"
        " created_at, issued_at) VALUES (?, ?, ?, ?, ?, ?, NULL)",
        (sheet_id, "draft", json.dumps(params), json.dumps(snapshot),
         json.dumps(result), now),
    )
    db.commit()
    return jsonify({
        "ok": True,
        "sheet_id": sheet_id,
        "status": "draft",
        "params": params,
        "snapshot": snapshot,
        "result": result,
    })


# --------------------------------------------- 试算工作台:取数 / 预览 / 保存草稿
# 与上面的旧 /api/trial 不同:工作台把「取摘要」「调参预览」「保存入库」拆成三步。
# 取数只在选定实验室变化或主动重取时发生一次(单条 IN 查询锁定批次);
# 调参预览只回传锁定批次做纯计算,不再读 SQLite,保证同一批数据试多组参数;
# 只有 /api/drafts 会写 sheets 表,且保存前做版本闸门。
def _normalize_batch(raw: Any, *, require_version: bool) -> list[dict]:
    """校验前端回传的锁定批次摘要(形状同 /api/trial/fetch 的 labs)。"""
    if not isinstance(raw, list) or not raw:
        raise ValueError("本批摘要为空:请先选定实验室并取齐摘要")
    if len(raw) > 200:
        raise ValueError("单次试算最多选择 200 个实验室")
    batch: list[dict] = []
    seen: set[str] = set()
    for item in raw:
        # 复用上报摘要的严格校验:缺项 / n 非正整数 / NaN / Inf / 布尔均拒
        clean = _validate_payload(item)
        code = clean["lab_code"]
        if code in seen:
            raise ValueError(f"本批摘要中实验室 {code} 重复")
        seen.add(code)
        version = item.get("version") if isinstance(item, dict) else None
        if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
            if require_version:
                raise ValueError(
                    f"实验室 {code} 的快照缺少有效版本号,请重新取数后再保存")
            version = None
        clean["version"] = version if version is not None else 1
        if isinstance(item, dict) and isinstance(item.get("updated_at"), str):
            clean["updated_at"] = item["updated_at"]
        batch.append(clean)
    return batch


def _version_drift(db, batch: list[dict]) -> list[dict]:
    """把批次快照版本与库内当前版本逐条比对,只返回所选室的变动清单。"""
    codes = [lab["lab_code"] for lab in batch]
    placeholders = ",".join("?" for _ in codes)
    rows = db.execute(
        f"SELECT lab_code, version FROM labs WHERE lab_code IN ({placeholders})",
        codes,
    ).fetchall()
    current = {r["lab_code"]: r["version"] for r in rows}
    stale: list[dict] = []
    for lab in batch:
        code = lab["lab_code"]
        snap_version = lab.get("version")
        cur_version = current.get(code)
        if cur_version is None:
            stale.append({"lab_code": code,
                          "reason": "实验室记录已不存在"})
        elif snap_version is not None and cur_version != snap_version:
            stale.append({
                "lab_code": code,
                "trial_version": snap_version,
                "current_version": cur_version,
                "reason": "取数后该实验室已成功换报,请重新取数后再保存",
            })
    return stale


@bp.post("/api/trial/fetch")
@bp.post("/api/labs/fetch")
def trial_fetch():
    """选定实验室后一次性从 SQLite 取齐所选室已提交摘要(一条 IN 查询),
    返回带各室 version 的锁定批次。换室或主动重取时才再次调用本接口。"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _err("请求体必须是 JSON 对象")
    try:
        labs = _fetch_labs(data.get("lab_codes") or [])
    except ValueError as exc:
        return _err(str(exc))
    return jsonify({
        "ok": True,
        "fetched_at": _now(),
        "lab_codes": [lab["lab_code"] for lab in labs],
        "labs": labs,
    })


@bp.post("/api/trial/preview")
@bp.post("/api/preview")
def trial_preview():
    """沿用锁定批次 + 当前四个参数,按 stats.compute 原口径返回完整结果。
    纯计算、不读库、不入库;前端用请求序号丢弃迟到响应。"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _err("请求体必须是 JSON 对象")
    try:
        params = validate_params(data.get("params"))
        batch = _normalize_batch(data.get("labs"), require_version=False)
        result = compute(batch, params)
    except ValueError as exc:
        return _err(str(exc))
    return jsonify({
        "ok": True,
        "params": params,
        "labs": batch,
        "result": result,
    })


@bp.post("/api/drafts")
@bp.post("/api/trial/save")
def save_draft():
    """「保存为草稿」:把当前预览对应的批次摘要与参数入库为一张草稿单。

    - 保存前做版本闸门:所选室取数后若已成功换报(版本变化/记录消失),
      返回 409 并列出变动实验室,本次不建单;
    - 未选实验室换报、或换报被服务端退回(版本不变)均不拦截;
    - 入库 result 由服务端用同一份摘要与参数当场重算,
      保证单内摘要、参数、结果与当前预览相符。
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _err("请求体必须是 JSON 对象")
    try:
        params = validate_params(data.get("params"))
        batch = _normalize_batch(data.get("labs"), require_version=True)
    except ValueError as exc:
        return _err(str(exc))

    db = get_db()
    stale = _version_drift(db, batch)
    if stale:
        return _err(
            "保存被拒绝:所选实验室在取数后已成功换报,请按变动提示重新取数、"
            "等待新结果后再保存;本次未创建草稿",
            409, stale=stale, need_refetch=True)

    try:
        result = compute(batch, params)
    except ValueError as exc:
        return _err(str(exc))

    snapshot = [{k: lab[k] for k in
                 ("lab_code", "n", "sum_x", "sum_y", "sum_xx", "sum_yy",
                  "sum_xy", "version")} for lab in batch]
    sheet_id = _new_sheet_id()
    now = _now()
    db.execute(
        "INSERT INTO sheets (sheet_id, status, params, labs, result,"
        " created_at, issued_at) VALUES (?, ?, ?, ?, ?, ?, NULL)",
        (sheet_id, "draft", json.dumps(params), json.dumps(snapshot),
         json.dumps(result), now),
    )
    db.commit()
    return jsonify({
        "ok": True,
        "sheet_id": sheet_id,
        "status": "draft",
        "created_at": now,
        "params": params,
        "snapshot": snapshot,
        "result": result,
        "message": f"草稿 {sheet_id} 已保存:单内摘要、参数与结果均与当前预览一致",
    })


@bp.post("/api/sheets/<sheet_id>/issue")
def issue_sheet(sheet_id: str):
    db = get_db()
    row = db.execute("SELECT * FROM sheets WHERE sheet_id = ?",
                     (sheet_id,)).fetchone()
    if row is None:
        return _err("核查单不存在", 404)
    if row["status"] == "issued":
        return _err("该核查单已签发,不能重复签发", 409)

    snapshot = json.loads(row["labs"])
    # 签发前核对:仅关心本单所选实验室的版本是否变化。
    # 未选实验室换报、或任何实验室的换报被退回,都不会出现在这里。
    stale: list[dict] = []
    for item in snapshot:
        cur = db.execute(
            "SELECT version, n FROM labs WHERE lab_code = ?",
            (item["lab_code"],),
        ).fetchone()
        if cur is None:
            stale.append({"lab_code": item["lab_code"],
                          "reason": "实验室记录已不存在"})
        elif cur["version"] != item["version"]:
            stale.append({
                "lab_code": item["lab_code"],
                "trial_version": item["version"],
                "current_version": cur["version"],
                "reason": "试算后该实验室已成功换报,请重新试算",
            })

    if stale:
        return _err("签发被拒绝:所选实验室数据已变化,请重新试算后再签发",
                    409, stale=stale, sheet_id=sheet_id)

    db.execute(
        "UPDATE sheets SET status = 'issued', issued_at = ? WHERE sheet_id = ?",
        (_now(), sheet_id),
    )
    db.commit()
    fresh = db.execute("SELECT * FROM sheets WHERE sheet_id = ?",
                       (sheet_id,)).fetchone()
    return jsonify({
        "ok": True,
        "sheet_id": sheet_id,
        "status": "issued",
        "issued_at": fresh["issued_at"],
        "result": json.loads(fresh["result"]),
    })


@bp.get("/api/sheets")
def list_sheets():
    rows = get_db().execute(
        "SELECT sheet_id, status, created_at, issued_at FROM sheets"
        " ORDER BY created_at DESC, sheet_id DESC"
    ).fetchall()
    return jsonify({"ok": True, "sheets": [dict(r) for r in rows]})


def _close(a: float, b: float, tol: float = 1e-9) -> bool:
    scale = max(1.0, abs(a), abs(b))
    return abs(a - b) <= tol * scale


@bp.get("/api/sheets/<sheet_id>")
def get_sheet(sheet_id: str):
    """按单号取回原摘要与参数,并当场重新复算一遍以便核对。"""
    row = get_db().execute("SELECT * FROM sheets WHERE sheet_id = ?",
                           (sheet_id,)).fetchone()
    if row is None:
        return _err("核查单不存在", 404)

    params = json.loads(row["params"])
    snapshot = json.loads(row["labs"])
    stored_result = json.loads(row["result"])
    recomputed = compute(snapshot, params)

    matches = (
        _close(recomputed["grand_mean_diff"], stored_result["grand_mean_diff"])
        and _close(recomputed["ss_within"], stored_result["ss_within"])
        and _close(recomputed["ss_between"], stored_result["ss_between"])
        and _close(recomputed["ss_total"], stored_result["ss_total"])
    )
    return jsonify({
        "ok": True,
        "sheet_id": row["sheet_id"],
        "status": row["status"],
        "created_at": row["created_at"],
        "issued_at": row["issued_at"],
        "params": params,
        "snapshot": snapshot,
        "stored_result": stored_result,
        "recomputed_result": recomputed,
        "recompute_matches": matches,
    })
