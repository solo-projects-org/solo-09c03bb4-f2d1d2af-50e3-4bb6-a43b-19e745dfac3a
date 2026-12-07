"""通过 Flask 测试客户端走完整业务流程(临时 SQLite,不碰开发库)。"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402

VALID = {
    "lab_code": "T1", "n": 4,
    "sum_x": 40.0, "sum_y": 44.0,
    "sum_xx": 410.0, "sum_yy": 488.0, "sum_xy": 446.0,
}
VALID2 = {
    "lab_code": "T2", "n": 3,
    "sum_x": 30.0, "sum_y": 36.0,
    "sum_xx": 302.0, "sum_yy": 440.0, "sum_xy": 363.0,
}
PARAMS = {"a_old": 1, "b_old": 0, "a_new": 1, "b_new": 0}


class ApiTests(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.app = create_app(self.db_path)
        self.client = self.app.test_client()

    def tearDown(self):
        os.unlink(self.db_path)

    def post_json(self, url, payload):
        return self.client.post(url, data=json.dumps(payload),
                                content_type="application/json")

    def test_upsert_and_replace(self):
        r = self.post_json("/api/labs", VALID)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["replaced"])
        self.assertEqual(r.get_json()["lab"]["version"], 1)

        changed = dict(VALID, sum_y=99.0)
        r = self.post_json("/api/labs", changed)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["replaced"])
        self.assertEqual(r.get_json()["lab"]["version"], 2)
        self.assertEqual(r.get_json()["lab"]["sum_y"], 99.0)

        r = self.client.get("/api/labs").get_json()
        self.assertEqual(len(r["labs"]), 1)
        self.assertEqual(r["labs"][0]["version"], 2)

    def test_rejections_leave_data_untouched(self):
        self.post_json("/api/labs", VALID)
        # 缺项
        bad = dict(VALID)
        del bad["sum_xy"]
        r = self.post_json("/api/labs", bad)
        self.assertEqual(r.status_code, 400)
        self.assertIn("摘要缺项", r.get_json()["error"])
        # n 非正整数
        for bad_n in (0, -1, 2.5, "3", True, None):
            r = self.post_json("/api/labs", dict(VALID, n=bad_n))
            self.assertEqual(r.status_code, 400, f"n={bad_n!r} 应被退回")
        # NaN / Inf
        r = self.post_json("/api/labs", dict(VALID, sum_x=float("nan")))
        self.assertEqual(r.status_code, 400)
        r = self.post_json("/api/labs", dict(VALID, sum_xx=float("inf")))
        self.assertEqual(r.status_code, 400)
        # 被退回后原数据版本不变
        lab = self.client.get("/api/labs").get_json()["labs"][0]
        self.assertEqual(lab["version"], 1)
        self.assertEqual(lab["sum_xy"], VALID["sum_xy"])

    def test_trial_issue_happy_path(self):
        self.post_json("/api/labs", VALID)
        self.post_json("/api/labs", VALID2)
        r = self.post_json("/api/trial",
                           {"lab_codes": ["T1", "T2"], "params": PARAMS})
        self.assertEqual(r.status_code, 200)
        sheet_id = r.get_json()["sheet_id"]
        result = r.get_json()["result"]
        self.assertAlmostEqual(
            result["ss_within"] + result["ss_between"],
            result["ss_total"], places=9)

        r = self.client.post(f"/api/sheets/{sheet_id}/issue")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["status"], "issued")
        # 重复签发被拒
        r = self.client.post(f"/api/sheets/{sheet_id}/issue")
        self.assertEqual(r.status_code, 409)

        # 旧单复算:用保存的原摘要与参数,结果一致
        r = self.client.get(f"/api/sheets/{sheet_id}")
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertTrue(body["recompute_matches"])
        self.assertEqual(body["snapshot"][0]["lab_code"], "T1")

    def test_selected_lab_change_blocks_issue_until_retrial(self):
        self.post_json("/api/labs", VALID)
        self.post_json("/api/labs", VALID2)
        r = self.post_json("/api/trial",
                           {"lab_codes": ["T1", "T2"], "params": PARAMS})
        sheet_id = r.get_json()["sheet_id"]

        # 所选实验室 T1 成功换报(整体平移 y,保持摘要自洽)
        shifted = dict(VALID,
                       sum_y=VALID["sum_y"] + 4 * 1.5,
                       sum_yy=VALID["sum_yy"] + 2 * 1.5 * VALID["sum_y"]
                       + 4 * 1.5 * 1.5,
                       sum_xy=VALID["sum_xy"] + 1.5 * VALID["sum_x"])
        self.post_json("/api/labs", shifted)
        r = self.client.post(f"/api/sheets/{sheet_id}/issue")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["stale"][0]["lab_code"], "T1")

        # 重新试算后签发成功
        r = self.post_json("/api/trial",
                           {"lab_codes": ["T1", "T2"], "params": PARAMS})
        new_id = r.get_json()["sheet_id"]
        r = self.client.post(f"/api/sheets/{new_id}/issue")
        self.assertEqual(r.status_code, 200)

        # 旧草稿仍处于被拒状态(409),且其快照保留旧版本,复算仍是旧结果
        r = self.client.post(f"/api/sheets/{sheet_id}/issue")
        self.assertEqual(r.status_code, 409)
        old = self.client.get(f"/api/sheets/{sheet_id}").get_json()
        self.assertEqual(old["snapshot"][0]["version"], 1)
        self.assertTrue(old["recompute_matches"])

    def test_unselected_lab_change_does_not_block(self):
        self.post_json("/api/labs", VALID)
        self.post_json("/api/labs", VALID2)
        r = self.post_json("/api/trial",
                           {"lab_codes": ["T1"], "params": PARAMS})
        sheet_id = r.get_json()["sheet_id"]

        # 未选实验室 T2 换报(y 整体平移,自洽):不影响 T1 核查单
        t2_shifted = dict(
            VALID2,
            sum_y=VALID2["sum_y"] + 3 * 0.8,
            sum_yy=VALID2["sum_yy"] + 2 * 0.8 * VALID2["sum_y"]
            + 3 * 0.8 * 0.8,
            sum_xy=VALID2["sum_xy"] + 0.8 * VALID2["sum_x"])
        self.post_json("/api/labs", t2_shifted)
        r = self.client.post(f"/api/sheets/{sheet_id}/issue")
        self.assertEqual(r.status_code, 200)

        # 未选实验室的换报若被退回,同样不影响
        r2 = self.post_json("/api/labs", dict(VALID2, n=-3))
        self.assertEqual(r2.status_code, 400)

    def test_rejected_replace_does_not_block_issue(self):
        self.post_json("/api/labs", VALID)
        r = self.post_json("/api/trial",
                           {"lab_codes": ["T1"], "params": PARAMS})
        sheet_id = r.get_json()["sheet_id"]
        # T1 的换报被退回(缺项),版本不变,仍可签发
        bad = dict(VALID)
        del bad["sum_x"]
        r = self.post_json("/api/labs", bad)
        self.assertEqual(r.status_code, 400)
        r = self.client.post(f"/api/sheets/{sheet_id}/issue")
        self.assertEqual(r.status_code, 200)

    def test_sample_load_and_recompute(self):
        r = self.client.post("/api/samples/load")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.get_json()["loaded"]), 4)
        r = self.post_json("/api/trial", {
            "lab_codes": ["L1", "L2", "L3", "L4"],
            "params": {"a_old": 1, "b_old": 0, "a_new": 1, "b_new": 0},
        })
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        # 样例里 L3/L4 带室间偏移,室间分量应当显著非零
        self.assertGreater(body["result"]["ss_between"], 0.0)
        self.assertGreater(body["result"]["ss_within"], 0.0)

    def test_sheet_not_found(self):
        self.assertEqual(self.client.get("/api/sheets/NOPE").status_code, 404)
        self.assertEqual(
            self.client.post("/api/sheets/NOPE/issue").status_code, 404)

    def test_trial_validation(self):
        self.post_json("/api/labs", VALID)
        r = self.post_json("/api/trial",
                           {"lab_codes": [], "params": PARAMS})
        self.assertEqual(r.status_code, 400)
        r = self.post_json("/api/trial",
                           {"lab_codes": ["NOPE"], "params": PARAMS})
        self.assertEqual(r.status_code, 400)
        r = self.post_json("/api/trial",
                           {"lab_codes": ["T1"], "params": {"a_old": 1}})
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main(verbosity=2)
