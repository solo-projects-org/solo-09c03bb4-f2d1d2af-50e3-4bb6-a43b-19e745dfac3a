"""线性换算与差值平方和分解。

各实验室上报的是配对 (x, y) 的充分统计量:
    n, Σx, Σy, Σx², Σy², Σxy
其中 x = 旧量具读数, y = 新量具读数。

线性换算(分别针对新、旧量具):
    X = a_old * x + b_old     (换算后的旧量具读数)
    Y = a_new * y + b_new     (换算后的新量具读数)
    差值 d = Y − X  (新量具读数减旧量具读数)

对每个实验室,换算后差值的统计量只依赖原始充分统计量:
    Σd   = a_new·Σy − a_old·Σx + n·(b_new − b_old)
    Σd²  = a_new²·Σy² + a_old²·Σxx − 2·a_new·a_old·Σxy
           + 2·a_new·b_new·Σy − 2·a_old·b_new·Σx
           − 2·a_new·b_old·Σy + 2·a_old·b_old·Σx
           + n·(b_new − b_old)²

总平方和分解(相对总体平均差 d̄):
    实验室内波动  SS_within = Σ_i Σ_j (d_ij − d̄_i)²
                = Σ_i (Σd²_i − (Σd_i)² / n_i)
    实验室间偏移  SS_between = Σ_i n_i (d̄_i − d̄)²
    两者之和等于总平方和 SS_total = Σ_i Σ_j (d_ij − d̄)²。
"""
import math
from typing import Any

# 浮点误差下视为 0 的下限,用于把 -1e-15 这类噪声规整为 0
_EPS = 1e-12


def _num(value: Any) -> float:
    """严格数值校验:布尔值、NaN、Inf 一律拒绝。"""
    if isinstance(value, bool):
        raise ValueError("布尔值不是合法数值")
    if not isinstance(value, (int, float)):
        raise ValueError("必须是数值")
    f = float(value)
    if not math.isfinite(f):
        raise ValueError("数值必须有限")
    return f


def validate_params(raw: Any) -> dict[str, float]:
    """校验线性换算参数,缺项/非法即抛 ValueError。"""
    if not isinstance(raw, dict):
        raise ValueError("参数必须是对象")
    parsed: dict[str, float] = {}
    for key in ("a_old", "b_old", "a_new", "b_new"):
        if key not in raw or raw[key] is None or raw[key] == "":
            raise ValueError(f"缺少换算参数 {key}")
        f = _num(raw[key])
        if key.startswith("a_") and f == 0.0:
            raise ValueError(f"{key} 不能为 0(斜率须非零)")
        parsed[key] = f
    return parsed


def diff_sums(lab: dict[str, Any], p: dict[str, float]) -> tuple[float, float]:
    """返回单个实验室换算后差值的 (Σd, Σd²)。"""
    n = int(lab["n"])
    sum_x = float(lab["sum_x"])
    sum_y = float(lab["sum_y"])
    sum_xx = float(lab["sum_xx"])
    sum_yy = float(lab["sum_yy"])
    sum_xy = float(lab["sum_xy"])

    a_o, b_o = p["a_old"], p["b_old"]
    a_n, b_n = p["a_new"], p["b_new"]
    b_diff = b_n - b_o

    sum_d = a_n * sum_y - a_o * sum_x + n * b_diff
    sum_dd = (
        a_n * a_n * sum_yy
        + a_o * a_o * sum_xx
        - 2.0 * a_n * a_o * sum_xy
        + 2.0 * a_n * b_n * sum_y
        - 2.0 * a_o * b_n * sum_x
        - 2.0 * a_n * b_o * sum_y
        + 2.0 * a_o * b_o * sum_x
        + n * b_diff * b_diff
    )
    return sum_d, sum_dd


def compute(labs: list[dict[str, Any]], params: dict[str, float]) -> dict[str, Any]:
    """对选中的实验室做完整分解计算。

    labs 中每个元素至少含:
        lab_code, n, sum_x, sum_y, sum_xx, sum_yy, sum_xy
    返回总体指标与逐室贡献。
    """
    if not labs:
        raise ValueError("至少选择一个实验室")
    p = validate_params(params)

    total_n = 0
    grand_sum_d = 0.0
    grand_sum_dd = 0.0
    ss_within = 0.0
    per_lab: list[dict[str, Any]] = []

    for lab in labs:
        n = int(lab["n"])
        if n <= 0:
            raise ValueError(f"实验室 {lab.get('lab_code')} 的配对数须为正整数")
        sum_d, sum_dd = diff_sums(lab, p)

        mean_d = sum_d / n
        # 实验室内波动: 室内差值相对本室均值的平方和
        within_i = sum_dd - sum_d * sum_d / n
        if abs(within_i) < _EPS:
            within_i = 0.0
        if within_i < 0.0:
            # 仅允许在浮点误差范围内为负
            if within_i > -1e-9 * max(1.0, abs(sum_dd)):
                within_i = 0.0
            else:
                raise ValueError(
                    f"实验室 {lab.get('lab_code')} 的摘要不自洽: "
                    f"室内平方和为负 ({within_i:.6g})"
                )

        total_n += n
        grand_sum_d += sum_d
        grand_sum_dd += sum_dd
        ss_within += within_i
        per_lab.append(
            {
                "lab_code": lab["lab_code"],
                "n": n,
                "sum_d": sum_d,
                "mean_d": mean_d,
                "within_ss": within_i,
            }
        )

    grand_mean = grand_sum_d / total_n
    ss_total = grand_sum_dd - grand_sum_d * grand_sum_d / total_n
    if abs(ss_total) < _EPS:
        ss_total = 0.0

    # 实验室间偏移由总平方和减去室内部分得到,保证分解恒等;
    # 再按 n_i*(d̄_i-d̄)² 拆给各室作为逐室贡献。
    ss_between = ss_total - ss_within
    if abs(ss_between) < _EPS:
        ss_between = 0.0

    for row in per_lab:
        delta = row["mean_d"] - grand_mean
        row["between_ss"] = row["n"] * delta * delta
        row["deviation_from_grand_mean"] = delta
        row["total_ss"] = row["within_ss"] + row["between_ss"]

    # 分摊比例
    for row in per_lab:
        row["within_pct"] = (100.0 * row["within_ss"] / ss_total) if ss_total else 0.0
        row["between_pct"] = (100.0 * row["between_ss"] / ss_total) if ss_total else 0.0

    k = len(labs)
    df_within = total_n - k
    df_between = k - 1
    ms_within = ss_within / df_within if df_within > 0 else None
    ms_between = ss_between / df_between if df_between > 0 else None
    f_ratio = (
        ms_between / ms_within
        if ms_within is not None and ms_between is not None and ms_within > 0
        else None
    )

    return {
        "lab_count": k,
        "total_pairs": total_n,
        "grand_mean_diff": grand_mean,
        "ss_total": ss_total,
        "ss_within": ss_within,
        "ss_between": ss_between,
        "df_within": df_within,
        "df_between": df_between,
        "ms_within": ms_within,
        "ms_between": ms_between,
        "f_ratio": f_ratio,
        "within_pct": (100.0 * ss_within / ss_total) if ss_total else 0.0,
        "between_pct": (100.0 * ss_between / ss_total) if ss_total else 0.0,
        "per_lab": per_lab,
    }
