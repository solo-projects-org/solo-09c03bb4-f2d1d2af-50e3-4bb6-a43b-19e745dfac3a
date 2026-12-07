"""统计分解的单元测试,直接用原始配对做交叉核对。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.samples import SAMPLE_LABS, SAMPLE_PARAMS  # noqa: E402
from app.stats import compute, validate_params  # noqa: E402


def summaries_from_pairs(pairs):
    n = len(pairs)
    return {
        "n": n,
        "sum_x": sum(x for x, _ in pairs),
        "sum_y": sum(y for _, y in pairs),
        "sum_xx": sum(x * x for x, _ in pairs),
        "sum_y2": None,
        "sum_yy": sum(y * y for _, y in pairs),
        "sum_xy": sum(x * y for x, y in pairs),
    }


def brute_force(pairs, params):
    """不用充分统计量,逐对显式换算后直接算,作为独立参照实现。"""
    a_o, b_o = params["a_old"], params["b_old"]
    a_n, b_n = params["a_new"], params["b_new"]
    diffs = [(a_n * y + b_n) - (a_o * x + b_o) for x, y in pairs]
    n = len(diffs)
    grand = sum(diffs) / n
    ss_total = sum((d - grand) ** 2 for d in diffs)
    return n, grand, ss_total, diffs


class StatsTests(unittest.TestCase):
    def setUp(self):
        self.labs = [
            {k: v for k, v in row.items() if k != "pairs"}
            for row in SAMPLE_LABS
        ]
        self.all_pairs = []
        for row in SAMPLE_LABS:
            self.all_pairs.extend((p["x"], p["y"]) for p in row["pairs"])

    def test_identity_matches_brute_force(self):
        result = compute(self.labs, SAMPLE_PARAMS)
        n, grand, ss_total, diffs = brute_force(self.all_pairs, SAMPLE_PARAMS)
        self.assertEqual(result["total_pairs"], n)
        self.assertAlmostEqual(result["grand_mean_diff"], grand, places=10)
        self.assertAlmostEqual(result["ss_total"], ss_total, places=8)

        # 室内/室间手工分解
        idx = 0
        ss_w = ss_b = 0.0
        for row, res_row in zip(SAMPLE_LABS, result["per_lab"]):
            m = len(row["pairs"])
            part = diffs[idx:idx + m]
            idx += m
            mean_i = sum(part) / m
            w = sum((d - mean_i) ** 2 for d in part)
            b = m * (mean_i - grand) ** 2
            ss_w += w
            ss_b += b
            self.assertAlmostEqual(res_row["within_ss"], w, places=8)
            self.assertAlmostEqual(res_row["between_ss"], b, places=8)
            self.assertAlmostEqual(res_row["total_ss"], w + b, places=8)
        self.assertAlmostEqual(result["ss_within"], ss_w, places=8)
        self.assertAlmostEqual(result["ss_between"], ss_b, places=8)
        self.assertAlmostEqual(result["ss_within"] + result["ss_between"],
                               result["ss_total"], places=8)

    def test_affine_transform_matches_brute_force(self):
        params = {"a_old": 0.9, "b_old": 0.2,
                  "a_new": 1.05, "b_new": -0.4}
        result = compute(self.labs, params)
        n, grand, ss_total, _ = brute_force(self.all_pairs, params)
        self.assertAlmostEqual(result["grand_mean_diff"], grand, places=10)
        self.assertAlmostEqual(result["ss_total"], ss_total, places=8)
        self.assertAlmostEqual(
            result["ss_within"] + result["ss_between"],
            result["ss_total"], places=8)

        # 截距平移:b_new 增加 c,所有差值增加 c,平均差增加 c,平方和不变
        shifted = dict(params)
        shifted["b_new"] = params["b_new"] + 1.5
        r2 = compute(self.labs, shifted)
        self.assertAlmostEqual(r2["grand_mean_diff"],
                               result["grand_mean_diff"] + 1.5, places=9)
        self.assertAlmostEqual(r2["ss_total"], result["ss_total"], places=9)
        self.assertAlmostEqual(r2["ss_within"], result["ss_within"], places=9)
        self.assertAlmostEqual(r2["ss_between"], result["ss_between"], places=9)

    def test_single_lab(self):
        result = compute([self.labs[0]], SAMPLE_PARAMS)
        self.assertEqual(result["lab_count"], 1)
        self.assertEqual(result["df_between"], 0)
        self.assertEqual(result["df_within"],
                         result["total_pairs"] - 1)
        self.assertAlmostEqual(result["ss_between"], 0.0, places=12)
        self.assertAlmostEqual(result["ss_total"], result["ss_within"],
                               places=10)
        self.assertIsNone(result["f_ratio"])

    def test_constant_difference(self):
        # 每对差值完全相同(均为 1):总平方和为 0,两部分都为 0
        pairs = [(10.0, 11.0), (12.0, 13.0), (14.0, 15.0), (16.0, 17.0)]
        s = summaries_from_pairs(pairs)
        lab = {"lab_code": "Z", "n": s["n"], "sum_x": s["sum_x"],
               "sum_y": s["sum_y"], "sum_xx": s["sum_xx"],
               "sum_yy": s["sum_yy"], "sum_xy": s["sum_xy"]}
        result = compute([lab], SAMPLE_PARAMS)
        self.assertAlmostEqual(result["grand_mean_diff"], 1.0, places=10)
        self.assertAlmostEqual(result["ss_total"], 0.0, places=10)
        self.assertAlmostEqual(result["ss_within"], 0.0, places=10)
        self.assertAlmostEqual(result["ss_between"], 0.0, places=10)

    def test_between_only(self):
        # 两个实验室各自内部零波动,但均值不同:全部平方和都在室间
        lab_a = {"lab_code": "A", "n": 3, "sum_x": 30.0, "sum_y": 33.0,
                 "sum_xx": 302.0, "sum_yy": 365.0, "sum_xy": 332.0}
        lab_b = {"lab_code": "B", "n": 2, "sum_x": 20.0, "sum_y": 26.0,
                 "sum_xx": 202.0, "sum_yy": 340.0, "sum_xy": 262.0}
        result = compute([lab_a, lab_b], SAMPLE_PARAMS)
        self.assertAlmostEqual(result["ss_within"], 0.0, places=10)
        self.assertGreater(result["ss_between"], 0.0)
        self.assertAlmostEqual(result["ss_between"],
                               result["ss_total"], places=10)
        # 室内均方为 0(无室内波动),F 比不可计算
        self.assertEqual(result["ms_within"], 0.0)
        self.assertIsNone(result["f_ratio"])

    def test_validation(self):
        with self.assertRaises(ValueError):
            validate_params({})
        with self.assertRaises(ValueError):
            validate_params({"a_old": 0, "b_old": 0,
                             "a_new": 1, "b_new": 0})
        with self.assertRaises(ValueError):
            validate_params({"a_old": 1, "b_old": 0,
                             "a_new": float("nan"), "b_new": 0})
        with self.assertRaises(ValueError):
            compute([], SAMPLE_PARAMS)

    def test_inconsistent_summary_rejected(self):
        # 伪造不自洽摘要:室内平方和为明显负值,应报错而不是吐出负平方和
        bad = {"lab_code": "BAD", "n": 3,
               "sum_x": 30.0, "sum_y": 33.0,
               "sum_xx": 1.0, "sum_yy": 365.0, "sum_xy": 332.0}
        with self.assertRaises(ValueError):
            compute([bad], SAMPLE_PARAMS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
