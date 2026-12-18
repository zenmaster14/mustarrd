"""
Regression tests: API errors must be readable and reach the Logs page.

Bug: pressing Create .strm showed a long pop-up and nothing appeared on the
Logs page. Three causes:
1. Providers send numbers where the request models wanted text (a year of
   2014, a title of 24), so FastAPI rejected the request with a 422 whose
   ``detail`` was a raw JSON list, shown verbatim as the pop-up.
2. 422s and deliberate HTTPExceptions were never logged.
3. The Logs page bridge only listened to uvicorn/fastapi loggers, so
   Mustarrd's own ``logger.warning``/``logger.exception`` calls never showed.
"""
import asyncio
import logging
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

import request_errors
from api.vod import (
    MAX_EPISODE_DOWNLOADS,
    MovieDownloadRequest,
    SeriesDownloadRequest,
)


def _app():
    app = FastAPI()
    request_errors.install(app)

    class Body(BaseModel):
        name: str

    @app.post("/api/thing")
    async def thing(body: Body):
        return {"ok": True}

    @app.get("/api/conflict")
    async def conflict():
        raise HTTPException(status_code=409, detail="Already running")

    @app.get("/api/boom")
    async def boom():
        raise RuntimeError("disk on fire")

    return app


class RequestErrorTests(unittest.TestCase):
    def test_validation_error_is_one_readable_line_and_logged(self):
        client = TestClient(_app())
        with self.assertLogs("mustarrd.requests", level="WARNING") as logs:
            response = client.post("/api/thing", json={"name": ["not", "text"]})
        self.assertEqual(response.status_code, 422)
        detail = response.json()["detail"]
        self.assertIsInstance(detail, str)
        self.assertTrue(detail.startswith("The request was not valid: name:"), detail)
        self.assertIn("POST /api/thing", logs.output[0])

    def test_refusals_are_logged(self):
        client = TestClient(_app())
        with self.assertLogs("mustarrd.requests", level="WARNING") as logs:
            response = client.get("/api/conflict")
        self.assertEqual(response.json(), {"detail": "Already running"})
        self.assertIn("409", logs.output[0])

    def test_unexpected_errors_are_logged_with_the_request(self):
        client = TestClient(_app(), raise_server_exceptions=False)
        with self.assertLogs("mustarrd.requests", level="ERROR") as logs:
            response = client.get("/api/boom")
        self.assertEqual(response.status_code, 500)
        self.assertIn("RuntimeError", response.json()["detail"])
        self.assertIn("GET /api/boom", logs.output[0])

    def test_describe_validation_errors(self):
        text = request_errors.describe_validation_errors(
            [{"loc": ["body", "episodes", 0, "title"], "msg": "Input should be a valid string"}]
        )
        self.assertEqual(text, "episodes.0.title: Input should be a valid string")


class ProviderValueTests(unittest.IsolatedAsyncioTestCase):
    def test_numbers_from_the_provider_are_accepted_as_text(self):
        movie = MovieDownloadRequest(account_id=1, vod_id=5, name=1917, release_date=2019)
        self.assertEqual((movie.vod_id, movie.name, movie.release_date), ("5", "1917", "2019"))
        series = SeriesDownloadRequest(
            account_id=1, series_id=9, series_name=24,
            episodes=[{"id": 3, "season": 1, "episode_num": 1, "title": 24, "duration_minutes": "44.5"}],
        )
        self.assertEqual((series.series_name, series.episodes[0].title, series.episodes[0].duration_minutes),
                         ("24", "24", 44))
        self.assertIsNone(
            SeriesDownloadRequest(account_id=1, series_id="9", series_name="S",
                                  episodes=[{"id": "3", "season": 1, "episode_num": 1, "duration_minutes": "NaN?"}])
            .episodes[0].duration_minutes
        )

    def test_strm_batches_can_exceed_the_download_cap(self):
        episodes = [{"id": str(i), "season": 1, "episode_num": i} for i in range(1, 301)]
        data = SeriesDownloadRequest(account_id=1, series_id="9", series_name="S", strm_only=True, episodes=episodes)
        self.assertEqual(len(data.episodes), 300)

    def test_large_download_batch_gets_a_plain_message(self):
        from pydantic import ValidationError

        episodes = [{"id": str(i), "season": 1, "episode_num": i} for i in range(1, MAX_EPISODE_DOWNLOADS + 2)]
        with self.assertRaises(ValidationError) as ctx:
            SeriesDownloadRequest(account_id=1, series_id="9", series_name="S", episodes=episodes)
        text = request_errors.describe_validation_errors(ctx.exception.errors())
        self.assertIn("Mustarrd downloads at most 200 at a time", text)


class LogsPageBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_app_warnings_reach_the_logs_page(self):
        from services import server_log_bridge

        emitted = []

        async def fake_emit(**kwargs):
            emitted.append(kwargs)

        with patch.object(server_log_bridge.backend_log_stream, "emit", side_effect=fake_emit):
            server_log_bridge.start_server_log_bridge(asyncio.get_running_loop())
            try:
                try:
                    raise PermissionError("Permission denied: '/app/completed/Show'")
                except PermissionError:
                    logging.getLogger("api.vod").exception("Failed to write .strm files")
                logging.getLogger("services.something").info("routine detail")
                logging.getLogger("uvicorn.error").warning("from uvicorn")
                await asyncio.sleep(0.05)
            finally:
                server_log_bridge.stop_server_log_bridge()

        messages = [e["message"] for e in emitted]
        strm = [m for m in messages if "Failed to write .strm files" in m]
        self.assertEqual(len(strm), 1, messages)
        self.assertIn("PermissionError", strm[0])
        self.assertEqual([e["level"] for e in emitted if "Failed to write" in e["message"]], ["error"])
        self.assertFalse(any("routine detail" in m for m in messages), "INFO from app code stays out")
        self.assertEqual(sum("from uvicorn" in m for m in messages), 1, "uvicorn lines are not doubled")


if __name__ == "__main__":
    unittest.main()
