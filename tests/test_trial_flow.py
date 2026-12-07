"""试算工作台新流程测试:

取数 /api/trial/fetch -> 调参预览 /api/trial/preview(不入库)
-> 保存为草稿 /api/drafts(版本闸门 + 服务端重算)。

并验证旧 /api/trial 仍直接建单、签发与旧单复算不受影响。
"""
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
PARAMS_A = {"a_old": 1, "b_old": 0, "a_new": 1, "b_new": 0}
PARAMS_B = {"a_old": 0.92, "b_old": 0.15, "a_new": 1.03, "b_new": -0.25}


class TrialFlowTests(unittest.TestCase):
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

    def sheet_count(self):
        return len(self.client.get("/api/sheets").get_json()["sheets"])

    def load_two_labs(self):
        self.post_json("/api/labs", VALID)
        self.post_json("/api/labs", VALID2)

    def test_fetch_batch_once_with_versions(self):
        self.load_two_labs()
        r = self.post_json("/api/trial/fetch", {"lab_codes": ["T2", "T1"]})
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        # 按请求顺序回传,且一次取齐全部字段与版号
        self.assertEqual([l["lab_code"] for l in body["labs"]], ["T2", "T1"])
        t1 = next(l for l in body["labs"] if l["lab_code"] == "T1")
        self.assertEqual(t1["version"], 1)
        for field in ("n", "sum_x", "sum_y", "sum_xx", "sum_yy", "sum_xy"):
            self.assertIn(field, t1)
        self.assertIn("fetched_at", body)

        # 空选择 / 重复 / 不存在均 400
        self.assertEqual(self.post_json("/api/trial/fetch",
                                        {"lab_codes": []}).status_code, 400)
        self.assertEqual(self.post_json("/api/trial/fetch",
                                        {"lab_codes": ["T1", "T1"]}).status_code, 400)
        self.assertEqual(self.post_json("/api/trial/fetch",
                                        {"lab_codes": ["NOPE"]}).status_code, 400)
        # 别名路由等价
        self.assertEqual(self.post_json("/api/labs/fetch",
                                        {"lab_codes": ["T1"]}).status_code, 200)

    def test_preview_matches_legacy_trial_calculation(self):
        self.load_two_labs()
        batch = self.post_json("/api/trial/fetch",
                               {"lab_codes": ["T1", "T2"]}).get_json()["labs"]
        for params in (PARAMS_A, PARAMS_B,
                       {"a_old": 1.0, "b_old": 2.5,
                        "a_new": 1.1, "b_new": -1.0}):
            prev = self.post_json("/api/trial/preview",
                                  {"labs": batch, "params": params})
            self.assertEqual(prev.status_code, 200)
            prev_result = prev.get_json()["result"]
            legacy = self.post_json("/api/trial",
                                    {"lab_codes": ["T1", "T2"],
                                     "params": params}).get_json()["result"]
            self.assertAlmostEqual(prev_result["ss_total"],
                                   legacy["ss_total"], places=12)
            self.assertAlmostEqual(prev_result["ss_within"],
                                   legacy["ss_within"], places=12)
            self.assertAlmostEqual(prev_result["ss_between"],
                                   legacy["ss_between"], places=12)
            # 完整逐室结果口径一致
            self.assertEqual(
                [r["lab_code"] for r in prev_result["per_lab"]],
                [r["lab_code"] for r in legacy["per_lab"]])

    def test_preview_persists_nothing(self):
        self.post_json("/api/labs", VALID)
        self.assertEqual(self.sheet_count(), 0)
        batch = self.post_json("/api/trial/fetch",
                               {"lab_codes": ["T1"]}).get_json()["labs"]
        for _ in range(3):
            r = self.post_json("/api/trial/preview",
                               {"labs": batch, "params": PARAMS_B})
            self.assertEqual(r.status_code, 200)
        # 连续试多组参数(同一批数据)后库里仍没有任何核查单
        self.assertEqual(self.sheet_count(), 0)

    def test_save_draft_matches_preview_and_creates_one_sheet(self):
        self.load_two_labs()
        fetched = self.post_json("/api/trial/fetch",
                                 {"lab_codes": ["T1", "T2"]}).get_json()
        batch = fetched["labs"]
        preview = self.post_json("/api/trial/preview",
                                 {"labs": batch, "params": PARAMS_B}).get_json()
        self.assertEqual(self.sheet_count(), 0)

        r = self.post_json("/api/drafts",
                           {"labs": batch, "params": PARAMS_B})
        self.assertEqual(r.status_code, 200, r.get_json())
        saved = r.get_json()
        self.assertEqual(saved["status"], "draft")
        sheet_id = saved["sheet_id"]
        # 只入库一张草稿,且单内摘要/参数/结果与当前预览逐项相符
        self.assertEqual(self.sheet_count(), 1)
        self.assertEqual(saved["params"], PARAMS_B)
        self.assertEqual([s["lab_code"] for s in saved["snapshot"]], ["T1", "T2"])
        self.assertEqual(saved["snapshot"][0]["version"], 1)
        for key in ("grand_mean_diff", "ss_total", "ss_within", "ss_between"):
            self.assertEqual(saved["result"][key], preview["result"][key])

        detail = self.client.get(f"/api/sheets/{sheet_id}").get_json()
        self.assertTrue(detail["recompute_matches"])
        self.assertEqual(detail["params"], PARAMS_B)
        self.assertEqual(detail["snapshot"], saved["snapshot"])

        # 保存的草稿照常可以签发
        ir = self.client.post(f"/api/sheets/{sheet_id}/issue")
        self.assertEqual(ir.status_code, 200)
        self.assertEqual(ir.get_json()["status"], "issued")

    def test_save_rejected_when_selected_lab_reported(self):
        self.load_two_labs()
        batch = self.post_json("/api/trial/fetch",
                               {"lab_codes": ["T1", "T2"]}).get_json()["labs"]
        self.post_json("/api/trial/preview",
                       {"labs": batch, "params": PARAMS_A})

        # 所选室 T1 成功换报(y 整体平移且自洽) -> 版本 1 -> 2
        shifted = dict(VALID,
                       sum_y=VALID["sum_y"] + 4 * 1.5,
                       sum_yy=VALID["sum_yy"] + 2 * 1.5 * VALID["sum_y"]
                       + 4 * 1.5 * 1.5,
                       sum_xy=VALID["sum_xy"] + 1.5 * VALID["sum_x"])
        rep = self.post_json("/api/labs", shifted)
        self.assertEqual(rep.status_code, 200)
        self.assertEqual(rep.get_json()["lab"]["version"], 2)

        before = self.sheet_count()
        r = self.post_json("/api/drafts",
                           {"labs": batch, "params": PARAMS_A})
        self.assertEqual(r.status_code, 409)
        body = r.get_json()
        self.assertTrue(body.get("need_refetch"))
        stale = body["stale"]
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0]["lab_code"], "T1")
        self.assertEqual(stale[0]["trial_version"], 1)
        self.assertEqual(stale[0]["current_version"], 2)
        # 本次不建单
        self.assertEqual(self.sheet_count(), before)

        # 主动重取拿到 v2 批次 -> 预览 -> 保存成功,且快照记录新版本
        new_batch = self.post_json("/api/trial/fetch",
                                   {"lab_codes": ["T1", "T2"]}).get_json()["labs"]
        t1 = next(l for l in new_batch if l["lab_code"] == "T1")
        self.assertEqual(t1["version"], 2)
        r = self.post_json("/api/drafts",
                           {"labs": new_batch, "params": PARAMS_A})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.sheet_count(), before + 1)
        saved = r.get_json()
        self.assertEqual(saved["snapshot"][0]["version"], 2)

    def test_save_allows_unselected_change_and_rejected_report(self):
        self.load_two_labs()
        # 本批只选 T1
        batch = self.post_json("/api/trial/fetch",
                               {"lab_codes": ["T1"]}).get_json()["labs"]

        # 未选室 T2 成功换报:不拦截 T1 批次保存
        t2_shifted = dict(
            VALID2,
            sum_y=VALID2["sum_y"] + 3 * 0.8,
            sum_yy=VALID2["sum_yy"] + 2 * 0.8 * VALID2["sum_y"]
            + 3 * 0.8 * 0.8,
            sum_xy=VALID2["sum_xy"] + 0.8 * VALID2["sum_x"])
        self.post_json("/api/labs", t2_shifted)
        r = self.post_json("/api/drafts",
                           {"labs": batch, "params": PARAMS_A})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["snapshot"][0]["lab_code"], "T1")

        # 所选室 T1 的换报被退回(n 非法),版本不变,仍可保存(再存一张新草稿)
        bad = dict(VALID, n=-2)
        self.assertEqual(self.post_json("/api/labs", bad).status_code, 400)
        r = self.post_json("/api/drafts",
                           {"labs": batch, "params": PARAMS_B})
        self.assertEqual(r.status_code, 200, r.get_json())

    def test_save_requires_version_and_valid_params(self):
        self.load_two_labs()
        batch = self.post_json("/api/trial/fetch",
                               {"lab_codes": ["T1"]}).get_json()["labs"]
        no_version = [{k: v for k, v in lab.items() if k != "version"}
                      for lab in batch]
        r = self.post_json("/api/drafts",
                           {"labs": no_version, "params": PARAMS_A})
        self.assertEqual(r.status_code, 400)
        r = self.post_json("/api/drafts",
                           {"labs": batch, "params": {"a_old": 1}})
        self.assertEqual(r.status_code, 400)
        r = self.post_json("/api/drafts", {"labs": [], "params": PARAMS_A})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.sheet_count(), 0)

    def test_legacy_trial_still_creates_sheet_directly(self):
        self.load_two_labs()
        r = self.post_json("/api/trial",
                           {"lab_codes": ["T1", "T2"], "params": PARAMS_A})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["status"], "draft")
        self.assertEqual(self.sheet_count(), 1)
        # 旧单签发 + 复算照常
        sid = r.get_json()["sheet_id"]
        self.assertEqual(self.client.post(
            f"/api/sheets/{sid}/issue").status_code, 200)
        self.assertTrue(self.client.get(
            f"/api/sheets/{sid}").get_json()["recompute_matches"])

    def test_save_alias_route(self):
        self.post_json("/api/labs", VALID)
        batch = self.post_json("/api/trial/fetch",
                               {"lab_codes": ["T1"]}).get_json()["labs"]
        r = self.post_json("/api/trial/save",
                           {"labs": batch, "params": PARAMS_A})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.sheet_count(), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
