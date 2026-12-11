import io
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

import monthly_sync


class MonthlySyncTest(unittest.TestCase):
    def test_previous_month_and_year_boundary(self):
        kst = timezone(timedelta(hours=9))
        self.assertEqual(monthly_sync.target_dates(now=datetime(2026, 12, 15, 9, 17, tzinfo=kst)),
                         ("20261101", "20261130"))
        self.assertEqual(monthly_sync.target_dates(now=datetime(2027, 1, 15, 9, 17, tzinfo=kst)),
                         ("20261201", "20261231"))
        self.assertEqual(monthly_sync.target_dates("2024-02"), ("20240201", "20240229"))
        with self.assertRaises(monthly_sync.SyncError):
            monthly_sync.target_dates("2026-13")

    @patch("monthly_sync.time.sleep")
    @patch("monthly_sync.urlopen")
    def test_both_sources_refresh_first_page_only(self, urlopen, sleep):
        urlopen.side_effect = [io.BytesIO(json.dumps({"complete": False, "progress": "1/2"}).encode()),
                               io.BytesIO(json.dumps({"complete": True, "progress": "2/2"}).encode()),
                               io.BytesIO(json.dumps({"complete": True, "progress": "1/1"}).encode())]
        for source in monthly_sync.SOURCES:
            monthly_sync.sync_source(source, "20261101", "20261130", "secret")
        calls = [call.args[0] for call in urlopen.call_args_list]
        self.assertEqual([parse_qs(urlparse(call.full_url).query)["force"][0] for call in calls],
                         ["true", "false", "true"])
        self.assertEqual([urlparse(call.full_url).path for call in calls],
                         [monthly_sync.SOURCES["sales"], monthly_sync.SOURCES["sales"],
                          monthly_sync.SOURCES["registrations"]])
        self.assertEqual(parse_qs(urlparse(calls[0].full_url).query)["startDate"], ["20261101"])
        self.assertEqual(parse_qs(urlparse(calls[0].full_url).query)["endDate"], ["20261130"])
        self.assertFalse(sleep.called)

    @patch("monthly_sync.time.sleep")
    @patch("monthly_sync.urlopen")
    def test_transient_failure_retries_first_step_without_skipping_refresh(self, urlopen, sleep):
        urlopen.side_effect = [TimeoutError(), io.BytesIO(b'{"complete":true}')]
        monthly_sync.sync_source("sales", "20261101", "20261130", "secret")
        self.assertEqual([parse_qs(urlparse(call.args[0].full_url).query)["force"][0]
                          for call in urlopen.call_args_list], ["true", "true"])
        self.assertEqual(sleep.call_count, 1)

    @patch("monthly_sync.urlopen")
    def test_daily_limit_fails_without_retrying_other_source(self, urlopen):
        error = HTTPError("https://example.test", 429, "rate limit", {}, None)
        urlopen.side_effect = error
        try:
            with self.assertRaisesRegex(monthly_sync.SyncError, "daily API limit"):
                monthly_sync.sync_source("sales", "20261101", "20261130", "secret")
        finally:
            error.close()
        self.assertEqual(urlopen.call_count, 1)


if __name__ == "__main__":
    unittest.main()
