import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import Mock, call, patch

import pandas as pd
import requests

from pipeline import fetch_eia


class FetchEiaTests(unittest.TestCase):
    def test_main_retries_timeout_and_503_then_writes_parquet(self):
        success = Mock(status_code=200)
        success.json.return_value = {
            "response": {
                "data": [
                    {"period": "2026-11-27", "value": "3840"},
                    {"period": "2026-11-20", "value": "3858"},
                ]
            }
        }
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict("os.environ", {"EIA_API_KEY": "test-key"}),
            patch.object(fetch_eia, "date", today=lambda: date(2026, 12, 4)),
            patch.object(
                fetch_eia.requests,
                "get",
                side_effect=[
                    requests.exceptions.Timeout("https://example.invalid/?api_key=test-key"),
                    Mock(status_code=503),
                    success,
                ],
            ) as get,
            patch.object(fetch_eia.time, "sleep") as sleep,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()) as stderr,
        ):
            output = Path(directory) / "storage.parquet"
            with patch.object(fetch_eia, "OUTPUT_PATH", output):
                fetch_eia.main()
            df = pd.read_parquet(output)

        self.assertEqual(get.call_count, 3)
        self.assertEqual(sleep.call_args_list, [call(2), call(4)])
        self.assertIn("timed out", stderr.getvalue())
        self.assertIn("HTTP 503", stderr.getvalue())
        self.assertNotIn("test-key", stderr.getvalue())
        self.assertEqual(
            list(df.columns),
            [
                "date",
                "working_gas_bcf",
                "series_id",
                "net_change_bcf",
                "value_5yr_avg",
                "value_5yr_count",
            ],
        )
        self.assertEqual(df.iloc[-1]["date"], pd.Timestamp("2026-11-27"))
        self.assertEqual(df.iloc[-1]["working_gas_bcf"], 3840)
        self.assertEqual(df.iloc[-1]["net_change_bcf"], -18)

    def test_persistent_503_stops_without_replacing_existing_parquet(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict("os.environ", {"EIA_API_KEY": "test-key"}),
            patch.object(fetch_eia.requests, "get", return_value=Mock(status_code=503)) as get,
            patch.object(fetch_eia.time, "sleep") as sleep,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()) as stderr,
        ):
            output = Path(directory) / "storage.parquet"
            output.write_bytes(b"existing data")
            with (
                patch.object(fetch_eia, "OUTPUT_PATH", output),
                self.assertRaises(SystemExit) as raised,
            ):
                fetch_eia.main()
            self.assertEqual(output.read_bytes(), b"existing data")

        self.assertEqual(raised.exception.code, 1)
        self.assertEqual(get.call_count, 3)
        self.assertEqual(sleep.call_args_list, [call(2), call(4)])
        self.assertIn("ERROR: EIA API returned HTTP 503", stderr.getvalue())

    def test_non_transient_http_error_does_not_retry(self):
        with (
            patch.object(fetch_eia.requests, "get", return_value=Mock(status_code=403)) as get,
            patch.object(fetch_eia.time, "sleep") as sleep,
            redirect_stderr(io.StringIO()) as stderr,
            self.assertRaises(SystemExit) as raised,
        ):
            fetch_eia.fetch_eia_series(
                "test-key", fetch_eia.STORAGE_SERIES, "2026-01-01", "2026-12-04"
            )

        self.assertEqual(raised.exception.code, 1)
        get.assert_called_once()
        sleep.assert_not_called()
        self.assertIn("ERROR: EIA API returned HTTP 403", stderr.getvalue())
