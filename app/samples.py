"""网页附带的样例:4 个实验室对同一批工件用新旧量具逐件比对。

数据由固定种子确定性生成,每室给出原始配对与由配对直接汇总的充分统计量,
便于人工核对页面上的摘要数字。生成模型:
    y_ij ≈ 1.05*x_ij + 0.30 + 室间偏移 offset_i + 室内噪声
即新量具相对旧量具存在约 5% 的斜率差与 0.30 的共同截距,
L3/L4 另带不同的平均偏移,使实验室间偏移分量非零。
"""
import random

SAMPLE_PARAMS = {
    "a_old": 1.0,
    "b_old": 0.0,
    "a_new": 1.0,
    "b_new": 0.0,
}

# (实验室编号, 配对数, 室间偏移, 室内噪声标准差)
_LAB_SPECS = [
    ("L1", 8, 0.00, 0.10),
    ("L2", 6, 0.05, 0.12),
    ("L3", 7, 0.40, 0.11),
    ("L4", 5, -0.30, 0.09),
]


def _build() -> list[dict]:
    rng = random.Random(20261207)
    labs: list[dict] = []
    for code, n, offset, noise in _LAB_SPECS:
        pairs: list[tuple[float, float]] = []
        for j in range(n):
            x = round(10.0 + 2.0 * j + rng.uniform(-0.5, 0.5), 3)
            err = rng.gauss(0.0, noise)
            y = round(1.05 * x + 0.30 + offset + err, 3)
            pairs.append((x, y))
        sum_x = sum(x for x, _ in pairs)
        sum_y = sum(y for _, y in pairs)
        labs.append(
            {
                "lab_code": code,
                "n": n,
                "sum_x": round(sum_x, 6),
                "sum_y": round(sum_y, 6),
                "sum_xx": round(sum(x * x for x, _ in pairs), 6),
                "sum_yy": round(sum(y * y for _, y in pairs), 6),
                "sum_xy": round(sum(x * y for x, y in pairs), 6),
                "pairs": [{"x": x, "y": y} for x, y in pairs],
            }
        )
    return labs


SAMPLE_LABS = _build()
SAMPLE_CODES = [row["lab_code"] for row in SAMPLE_LABS]
