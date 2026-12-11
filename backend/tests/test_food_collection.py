import unittest
from unittest.mock import patch

from fastapi import HTTPException
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.database import Base
from app.models import FoodBatch, FoodPage
from app.routers.dashboard import sync_dashboard_cache
from app.services.excel_exporter import create_food_excel
from app.services.food_report import report, sync_step, windows
from app.services.g2b_api import G2BApiError


class FoodCollectionTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        self.db = Session(engine)
        self.addCleanup(engine.dispose)
        self.addCleanup(self.db.close)

    def collect(self, limit=900, refresh=False):
        return sync_step(self.db, "20200201", "20200229", "", limit, refresh)

    def result(self):
        return report(self.db, "20200229", "20200229", "", "", "")

    def excel_total(self):
        with create_food_excel(self.db, "20200201", "20200229") as output:
            workbook = load_workbook(output, read_only=True, data_only=True)
            try:
                return workbook["월별정제매출"]["J3"].value
            finally:
                workbook.close()

    @patch("app.services.food_report.sleep")
    @patch("app.services.food_report.G2BApiClient.fetch_page")
    def test_resume_and_atomic_refresh(self, fetch, sleep):
        base = dict(corpNm="업체", dlvrReqRcptDate="2020-02-29", prdctIdntNoNm="식품")
        food = dict(base, prdctClsfcNo="50112099", incdecAmt=100)
        nonfood = dict(base, prdctClsfcNo="30112099", incdecAmt=200)
        change = dict(food, incdecAmt=-30)
        fetch.side_effect = [(3, 2, [food, nonfood])] + [G2BApiError("실패")] * 3 + [(3, 2, [change])]
        self.assertFalse(self.collect()["complete"])
        with self.assertRaises(HTTPException) as stopped:
            self.collect(limit=1)
        self.assertEqual(stopped.exception.status_code, 429)
        with self.assertRaises(HTTPException):
            self.collect()
        self.assertFalse(self.result()["complete"])
        self.assertEqual(self.db.query(FoodPage).count(), 1)
        self.assertTrue(self.collect()["complete"])
        self.assertEqual([call.args[2] for call in fetch.call_args_list], [1, 2, 2, 2, 2])
        self.assertEqual(self.result()["item_rows"][0]["amount"], 70)
        self.assertTrue(self.collect()["complete"])
        self.assertEqual(fetch.call_count, 5)
        fetch.side_effect = [G2BApiError("실패")] * 3 + [(0, 999, [])]
        with self.assertRaises(HTTPException):
            self.collect(refresh=True)
        self.assertEqual(self.result()["total_amount"], 70)
        self.assertTrue(self.collect()["complete"])
        self.assertEqual(self.result()["total_amount"], 0)

    def test_date_boundaries(self):
        self.assertEqual(list(windows("20231231", "20240101")),
                         [("20231231", "20231231"), ("20240101", "20240101")])
        periods = list(windows("20240101", "20241231"))
        self.assertEqual(len(periods), 12)
        self.assertEqual(periods[1][1], "20240229")

    @patch("app.routers.dashboard._sync_collection")
    def test_sync_endpoint_defaults_to_refresh_only_for_full_run(self, collection):
        params = dict(startMonth=None, endMonth=None, startDate="20200201",
                      endDate="20200229", category="", force=None, db=self.db)
        sync_dashboard_cache(**params, step=False)
        self.assertTrue(collection.call_args.args[-1])
        sync_dashboard_cache(**params, step=True)
        self.assertFalse(collection.call_args.args[-1])
        sync_dashboard_cache(**{**params, "force": False}, step=False)
        self.assertFalse(collection.call_args.args[-1])

    @patch("app.services.food_report.sleep")
    @patch("app.services.food_report.G2BApiClient.fetch_page")
    def test_repeated_refresh_replaces_changed_added_removed_and_empty_sales(self, fetch, sleep):
        base = dict(corpNm="업체", dlvrReqRcptDate="2020-02-29",
                    prdctClsfcNo="50112099", dtilPrdctClsfcNoNm="식품")
        first = dict(base, prdctIdntNo="1", prdctIdntNoNm="첫 품목", incdecAmt=110)
        second = dict(base, prdctIdntNo="2", prdctIdntNoNm="둘째 품목", incdecAmt=-11)
        changed = dict(first, incdecAmt=220)
        added = dict(base, prdctIdntNo="3", prdctIdntNoNm="셋째 품목", incdecAmt=33)
        fetch.side_effect = [(2, 1, [first]), (2, 1, [second]),
                             (2, 1, [changed]), *([G2BApiError("일시 실패")] * 3),
                             (2, 1, [second]), (3, 999, [changed, second, added]),
                             (1, 999, [changed]), (0, 999, [])]

        self.assertFalse(self.collect()["complete"])
        self.assertTrue(self.collect()["complete"])
        self.assertEqual(self.result()["total_amount"], 99)
        self.assertEqual(self.excel_total(), 90)

        self.assertFalse(self.collect(refresh=True)["complete"])
        self.assertEqual(self.result()["total_amount"], 99)
        self.assertEqual(self.excel_total(), 90)
        self.assertEqual(self.db.query(FoodBatch).count(), 2)
        with self.assertRaises(HTTPException) as limited:
            self.collect(limit=1)
        self.assertEqual(limited.exception.status_code, 429)
        self.assertEqual(self.result()["total_amount"], 99)
        with self.assertRaises(HTTPException):
            self.collect()
        self.assertEqual(self.result()["total_amount"], 99)
        self.assertTrue(self.collect()["complete"])
        self.assertEqual(self.result()["total_amount"], 209)
        self.assertEqual(self.excel_total(), 190)
        self.assertEqual(self.db.query(FoodBatch).count(), 1)
        self.assertEqual(self.db.query(FoodPage).count(), 2)

        self.assertTrue(self.collect(refresh=True)["complete"])
        self.assertEqual(self.result()["total_amount"], 242)
        self.assertEqual(self.excel_total(), 220)
        self.assertEqual(self.db.query(FoodBatch).count(), 1)
        self.assertEqual(self.db.query(FoodPage).count(), 1)

        self.assertTrue(self.collect(refresh=True)["complete"])
        self.assertEqual(self.result()["total_amount"], 220)
        self.assertEqual(self.db.query(FoodBatch).count(), 1)
        self.assertEqual(self.db.query(FoodPage).count(), 1)

        self.assertTrue(self.collect(refresh=True)["complete"])
        self.assertEqual(self.result()["total_amount"], 0)
        self.assertEqual(self.excel_total(), 0)
        self.assertEqual(self.db.query(FoodBatch).count(), 1)
        self.assertEqual(self.db.query(FoodPage).count(), 1)
        self.assertEqual(fetch.call_count, 10)
