import io
import json
import os
import tempfile
import unittest
from unittest import mock

from ultron import create_app
from ultron.db import get_db
from ultron.services import market_analysis, ollama


PNG = b"\x89PNG\r\n\x1a\n" + b"fake-chart-image"
MODELS = [
    "openbmb/minicpm-ocr1.0:latest",
    "openbmb/minicpm-v4.6:latest",
    "openbmb/minicpm5-2b:latest",
]


class TechnicalAnalysisTests(unittest.TestCase):
    def test_csv_calculates_only_supported_ohlcv_indicators(self):
        source = "timestamp,open,high,low,close,volume\n"
        source += "".join(
            f"2025-01-{(index // 24) + 1:02d}T{index % 24:02d}:00,"
            f"{100 + index},{102 + index},{99 + index},{101 + index},{1000 + index}\n"
            for index in range(220)
        )
        rows = market_analysis.parse_ohlcv_csv(source.encode())
        result = market_analysis.calculate_technical_analysis(rows)
        self.assertEqual(len(rows), 220)
        self.assertTrue(result["calculated"])
        self.assertIsNotNone(result["indicators"]["ema200"])
        self.assertEqual(result["indicators"]["rsi14"], 100)
        self.assertIsNotNone(result["indicators"]["macd"])
        self.assertGreater(result["indicators"]["atr14"], 0)
        self.assertEqual(result["indicators"]["volume"]["latest"], 1219)

    def test_csv_rejects_missing_columns_and_impossible_prices(self):
        with self.assertRaisesRegex(ValueError, "missing required columns"):
            market_analysis.parse_ohlcv_csv(b"open,close\n1,2\n")
        with self.assertRaisesRegex(ValueError, "inconsistent prices"):
            market_analysis.parse_ohlcv_csv(b"open,high,low,close\n10,8,9,10\n")

    def test_reasoning_output_requires_valid_nonprobabilistic_assessment(self):
        invalid = {"overall_assessment": {"classification": "Bullish", "confidence": "90%", "summary": "Strong."}}
        with self.assertRaisesRegex(ValueError, "incomplete overall"):
            market_analysis.normalize_assessment(invalid, 1)

    def test_normalizer_handles_nested_assessment_and_scalar_lists(self):
        raw = {
            "overall_assessment": {
                "classification": "Neutral",
                "confidence": "Medium",
                "summary": "Insufficient evidence for a directional assessment.",
                "supporting_evidence": "A visible upward sequence.",
                "contradicting_evidence": "No OHLCV data was provided.",
                "market_overview": {
                    "trend": "Upward",
                    "market_structure": "Unclear",
                    "momentum": "Not confirmed",
                    "chart_quality": "Clear",
                    "status": "Informational",
                },
                "technical_analysis": {
                    "support_zones": "Not calculated",
                    "resistance_zones": "Not calculated",
                    "indicators": "Not calculated without OHLCV.",
                    "price_action": "Visible price action only.",
                    "patterns": "Possible breakout",
                    "volume_observations": "Volume panel visible.",
                },
                "bullish_scenario": {"evidence": "Visible upward action."},
                "bearish_scenario": {"evidence": "Insufficient evidence."},
                "multi_timeframe": {"alignment": "Unavailable", "conflicts": "None"},
                "chart_assessments": [{
                    "chart_index": 0,
                    "trend": "Upward",
                    "market_structure": "Unclear",
                    "momentum": "Unknown",
                    "price_action": "Visible sequence only.",
                }],
                "uncertainties": ["Timeframe was not identified."],
                "overall_assessment": {
                    "classification": "Neutral",
                    "confidence": "medium",
                    "summary": "Insufficient evidence for a directional assessment.",
                    "supporting_evidence": ["A visible upward sequence."],
                    "contradicting_evidence": ["No OHLCV data was provided."],
                },
            }
        }
        result = market_analysis.normalize_assessment(raw, 1)
        self.assertEqual(result["market_overview"]["trend"], "Upward")
        self.assertEqual(result["technical_analysis"]["patterns"], ["Possible breakout"])
        self.assertEqual(result["bullish_scenario"]["evidence"], ["Visible upward action."])
        self.assertEqual(result["chart_assessments"][0]["price_action"], ["Visible sequence only."])
        self.assertEqual(result["uncertainties"], ["Timeframe was not identified."])

    def test_json_parser_accepts_fenced_json_only(self):
        self.assertEqual(market_analysis.parse_json_object('```json\n{"ok": true}\n```'), {"ok": True})
        with self.assertRaises(ValueError):
            market_analysis.parse_json_object("No structured result.")


class MarketAnalysisRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app({
            "TESTING": True,
            "DATABASE": os.path.join(self.tmp.name, "test.db"),
            "MARKET_ANALYSIS_DIR": os.path.join(self.tmp.name, "charts"),
        })
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _ocr(*args, **kwargs):
        return json.dumps({
            "transcription": "EURUSD 4H 1.0800",
            "symbol": {"value": "EURUSD", "confidence": "high", "evidence": "chart title"},
            "timeframe": {"value": "4h", "confidence": "high", "evidence": "chart header"},
            "price_labels": ["1.0800"],
            "indicator_labels": ["RSI 14"],
            "annotations": [],
        })

    @staticmethod
    def _vision(*args, **kwargs):
        return [json.dumps({
            "symbol": {"value": "EURUSD", "confidence": "high", "evidence": "visible title"},
            "timeframe": {"value": "4h", "confidence": "high", "evidence": "visible header"},
            "chart_quality": "clear",
            "trend": {"value": "sideways", "confidence": "medium", "evidence": "overlapping swings"},
            "market_structure": {"value": "range", "confidence": "medium", "evidence": "visible range"},
            "momentum": {"value": "mixed", "confidence": "low", "evidence": "indicators conflict"},
            "price_action": ["Price rejected the visible range high."],
            "patterns": [],
            "indicators_visible": ["RSI"],
            "volume_observation": "Volume panel is not visible.",
            "uncertainties": [],
            "annotations": [],
        })]

    @staticmethod
    def _reasoning(*args, **kwargs):
        request = json.loads(args[2][1]["content"].split("\n", 1)[1])
        charts = request["charts"]
        return [json.dumps({
            "overall_assessment": {
                "classification": "Wait / No Clear Setup",
                "confidence": "low",
                "summary": "The screenshot supports a range interpretation, but momentum is mixed.",
                "supporting_evidence": ["Price is visibly inside a range."],
                "contradicting_evidence": ["Momentum evidence is mixed."],
            },
            "market_overview": {
                "trend": "Sideways",
                "market_structure": "Range",
                "momentum": "Mixed",
                "chart_quality": "Clear",
                "status": "Informational",
            },
            "technical_analysis": {
                "support_zones": [],
                "resistance_zones": [],
                "indicators": ["RSI is visible; no numerical value was calculated."],
                "price_action": [],
                "patterns": [],
                "volume_observations": [],
                "supporting_evidence": [],
                "conflicting_evidence": [],
            },
            "bullish_scenario": {"evidence": [], "strengthens_if": [], "invalidated_if": []},
            "bearish_scenario": {"evidence": [], "strengthens_if": [], "invalidated_if": []},
            "multi_timeframe": {"alignment": "Single timeframe.", "higher_timeframe": "", "lower_timeframe": "", "conflicts": []},
            "chart_assessments": [{
                "chart_index": item["chart_index"],
                "trend": "Sideways",
                "market_structure": "Range",
                "momentum": "Mixed",
                "price_action": [],
                "patterns": [],
                "supporting_evidence": [],
                "conflicting_evidence": [],
            } for item in charts],
            "uncertainties": [],
        })]

    def _post_analysis(self, **extra):
        data = {
            "charts": (io.BytesIO(PNG), "chart.png"),
            "chart_metadata": json.dumps([{"timeframe": "4h"}]),
            "market_type": "Forex",
            "symbol": "EURUSD",
        }
        data.update(extra)
        with mock.patch.object(ollama, "list_models", return_value=MODELS), \
             mock.patch.object(ollama, "ocr_image", side_effect=self._ocr) as ocr_mock, \
             mock.patch.object(ollama, "describe_image", side_effect=self._vision) as vision_mock, \
             mock.patch.object(ollama, "stream_chat", side_effect=self._reasoning) as reasoning_mock:
            response = self.client.post(
                "/api/market-analysis/analyze",
                data=data,
                content_type="multipart/form-data",
            )
            response.get_data()
            self.ocr_call_args = ocr_mock.call_args
            self.vision_calls = vision_mock.call_args_list
            self.reasoning_call_args = reasoning_mock.call_args
            return response

    def test_page_and_sidebar_include_market_analysis(self):
        with mock.patch.object(ollama, "list_models", return_value=MODELS):
            response = self.client.get("/market-analysis")
        about = self.client.get("/about")
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Market Analysis", html)
        self.assertIn('data-models-ready="true"', html)
        self.assertIn("chart", html)
        self.assertIn("Market Analysis", about.get_data(as_text=True))

    def test_market_page_includes_gold_xauusd_option(self):
        with mock.patch.object(ollama, "list_models", return_value=MODELS):
            response = self.client.get("/market-analysis")
        self.assertEqual(response.status_code, 200)
        self.assertIn('<option value="Gold (XAUUSD)">Gold (XAUUSD)</option>', response.get_data(as_text=True))

    def test_market_page_remains_available_without_optional_ocr_model(self):
        required_models = ["openbmb/minicpm-v4.6:latest", "openbmb/minicpm5-2b:latest"]
        with mock.patch.object(ollama, "list_models", return_value=required_models):
            response = self.client.get("/market-analysis")
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-models-ready="true"', response.get_data(as_text=True))

    def test_settings_lists_fixed_market_analysis_models(self):
        with mock.patch.object(ollama, "list_models", return_value=[]), \
             mock.patch.object(ollama, "supports_thinking", return_value=False):
            response = self.client.get("/settings")
        html = response.get_data(as_text=True)
        for model in MODELS:
            self.assertIn(f'data-model="openbmb/{model.split("/", 1)[1].removesuffix(":latest")}"', html)

    def test_analysis_skips_optional_ocr_when_vision_identifies_chart(self):
        response = self._post_analysis()
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self.ocr_call_args)
        self.assertEqual(self.vision_calls[0].kwargs["keep_alive"], 0)
        self.assertEqual(self.reasoning_call_args.kwargs["response_format"], "json")
        self.assertEqual(self.reasoning_call_args.kwargs["num_predict"], 360)
        body = response.get_data(as_text=True)
        done = next(line[6:] for line in body.splitlines() if line.startswith("data: {") and '"id"' in line)
        payload = json.loads(done)
        result = payload["result"]
        self.assertEqual(payload["status"], "complete")
        self.assertEqual(result["models"]["vision"], "openbmb/minicpm-v4.6")
        self.assertEqual(result["charts"][0]["symbol"]["value"], "EURUSD")
        self.assertFalse(result["charts"][0]["ohlcv"]["calculated"])
        self.assertIn("not calculated", result["charts"][0]["ohlcv"]["message"])

        history = self.client.get("/api/market-analysis/history").get_json()["items"]
        self.assertEqual(len(history), 1)
        detail = self.client.get(f"/api/market-analysis/history/{payload['id']}").get_json()
        self.assertEqual(detail["result"]["assessment"]["overall_assessment"]["classification"], "Wait / No Clear Setup")
        image = self.client.get(detail["charts"][0]["image_url"])
        self.assertEqual(image.data, PNG)
        image.close()

        deleted = self.client.delete(f"/api/market-analysis/history/{payload['id']}")
        self.assertTrue(deleted.get_json()["ok"])
        self.assertEqual(self.client.get("/api/market-analysis/history").get_json()["items"], [])
        self.assertEqual(self.client.get(detail["charts"][0]["image_url"]).status_code, 404)

    def test_ocr_is_used_only_as_fallback_for_missing_visual_labels(self):
        visual = json.loads(self._vision()[0])
        visual["symbol"] = {"value": "", "confidence": "low", "evidence": ""}
        visual["timeframe"] = {"value": "", "confidence": "low", "evidence": ""}
        with mock.patch.object(ollama, "list_models", return_value=MODELS), \
             mock.patch.object(ollama, "ocr_image", side_effect=self._ocr) as ocr_mock, \
             mock.patch.object(ollama, "describe_image", return_value=[json.dumps(visual)]), \
             mock.patch.object(ollama, "stream_chat", side_effect=self._reasoning):
            response = self.client.post(
                "/api/market-analysis/analyze",
                data={
                    "charts": (io.BytesIO(PNG), "chart.png"),
                    "chart_metadata": "[{}]",
                    "market_type": "Forex",
                },
                content_type="multipart/form-data",
            )
            response.get_data()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ocr_mock.call_count, 1)

    def test_analysis_uses_resized_copy_but_keeps_original_for_history(self):
        resized = b"\xff\xd8\xffresized-chart"
        response = self._post_analysis(
            analysis_chart_0=(io.BytesIO(resized), "chart-resized.jpg")
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.vision_calls[0].args[2], resized)
        body = response.get_data(as_text=True)
        done = next(line[6:] for line in body.splitlines() if line.startswith("data: {") and '"id"' in line)
        payload = json.loads(done)
        image_url = payload["result"]["charts"][0]["image_url"]
        response_image = self.client.get(image_url)
        self.assertEqual(response_image.data, PNG)
        response_image.close()

    def test_failed_history_insert_rolls_back_and_removes_saved_images(self):
        with self.app.app_context():
            get_db().execute(
                "CREATE TRIGGER reject_market_analysis BEFORE INSERT ON market_analyses "
                "BEGIN SELECT RAISE(ABORT, 'test save failure'); END"
            )
            get_db().commit()
        response = self._post_analysis()
        self.assertIn("event: error", response.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(
                get_db().execute("SELECT COUNT(*) FROM market_analyses").fetchone()[0],
                0,
            )
        self.assertEqual(os.listdir(os.path.join(self.tmp.name, "charts")), [])

    def test_missing_required_model_is_reported_before_inference(self):
        with mock.patch.object(ollama, "list_models", return_value=["openbmb/minicpm-v4.6"]):
            response = self.client.post(
                "/api/market-analysis/analyze",
                data={
                    "charts": (io.BytesIO(PNG), "chart.png"),
                    "market_type": "Forex",
                    "chart_metadata": "[{}]",
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 503)
        self.assertIn("minicpm5-2b", response.get_json()["error"])

    def test_conflicting_multitimeframe_charts_do_not_get_combined_assessment(self):
        second_vision = json.loads(self._vision()[0])
        second_vision["symbol"] = {
            "value": "BTCUSD",
            "confidence": "high",
            "evidence": "different chart title",
        }
        data = {
            "charts": [
                (io.BytesIO(PNG), "first.png"),
                (io.BytesIO(PNG), "second.png"),
            ],
            "chart_metadata": json.dumps([{"timeframe": "4h"}, {"timeframe": "1h"}]),
            "market_type": "Cryptocurrency",
        }
        with mock.patch.object(ollama, "list_models", return_value=MODELS), \
             mock.patch.object(ollama, "ocr_image", side_effect=[self._ocr(), self._ocr()]) as ocr_mock, \
             mock.patch.object(ollama, "describe_image", side_effect=[
                 self._vision(),
                 [json.dumps(second_vision)],
             ]) as vision_mock, \
             mock.patch.object(ollama, "stream_chat", side_effect=self._reasoning):
            response = self.client.post(
                "/api/market-analysis/analyze",
                data=data,
                content_type="multipart/form-data",
            )
            response.get_data()
        done = next(line[6:] for line in response.get_data(as_text=True).splitlines()
                    if line.startswith("data: {") and '"id"' in line)
        result = json.loads(done)["result"]
        self.assertFalse(result["timeframes_comparable"])
        self.assertTrue(result["combined_assessment_withheld"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(ocr_mock.call_count, 0)
        self.assertEqual(vision_mock.call_args_list[0].kwargs["keep_alive"], ollama.VISION_KEEP_ALIVE)
        self.assertEqual(vision_mock.call_args_list[1].kwargs["keep_alive"], 0)

    def test_duplicate_timeframes_do_not_get_combined_assessment(self):
        response = self._post_analysis(
            charts=[
                (io.BytesIO(PNG), "first.png"),
                (io.BytesIO(PNG), "second.png"),
            ],
            chart_metadata=json.dumps([{"timeframe": "4h"}, {"timeframe": "4h"}]),
        )
        self.assertEqual(response.status_code, 200)
        done = next(line[6:] for line in response.get_data(as_text=True).splitlines()
                    if line.startswith("data: {") and '"id"' in line)
        result = json.loads(done)["result"]
        self.assertTrue(result["combined_assessment_withheld"])
        self.assertEqual(len(result["assessment"]["chart_assessments"]), 2)

    def test_equivalent_metatrader_and_tradingview_timeframes_can_be_compared(self):
        second_ocr = json.loads(self._ocr())
        second_ocr["timeframe"]["value"] = "15m"
        second_vision = json.loads(self._vision()[0])
        second_vision["timeframe"]["value"] = "15m"
        data = {
            "charts": [
                (io.BytesIO(PNG), "h4.png"),
                (io.BytesIO(PNG), "m15.png"),
            ],
            "chart_metadata": json.dumps([{"timeframe": "H4"}, {"timeframe": "M15"}]),
            "market_type": "Forex",
        }
        with mock.patch.object(ollama, "list_models", return_value=MODELS), \
             mock.patch.object(ollama, "ocr_image", side_effect=[
                 self._ocr(), json.dumps(second_ocr),
             ]), \
             mock.patch.object(ollama, "describe_image", side_effect=[
                 self._vision(), [json.dumps(second_vision)],
             ]), \
             mock.patch.object(ollama, "stream_chat", side_effect=self._reasoning):
            response = self.client.post(
                "/api/market-analysis/analyze",
                data=data,
                content_type="multipart/form-data",
            )
            response.get_data()
        done = next(line[6:] for line in response.get_data(as_text=True).splitlines()
                    if line.startswith("data: {") and '"id"' in line)
        result = json.loads(done)["result"]
        self.assertTrue(result["timeframes_comparable"])
        self.assertFalse(result["combined_assessment_withheld"])
        self.assertEqual(result["status"], "complete")

    def test_accepts_metatrader_timeframe_notation(self):
        response = self._post_analysis(chart_metadata=json.dumps([{"timeframe": "H4"}]))
        self.assertEqual(response.status_code, 200)

    def test_rejects_non_chart_payload_and_unknown_market(self):
        for data in (
            {"charts": (io.BytesIO(b"not an image"), "chart.png"), "market_type": "Forex"},
            {"charts": (io.BytesIO(PNG), "chart.png"), "market_type": "Other"},
        ):
            response = self.client.post(
                "/api/market-analysis/analyze",
                data=data,
                content_type="multipart/form-data",
            )
            self.assertEqual(response.status_code, 400)

    def test_oversized_upload_returns_market_analysis_error(self):
        self.app.config["MAX_CONTENT_LENGTH"] = 512
        response = self.client.post(
            "/api/market-analysis/analyze",
            data={"charts": (io.BytesIO(PNG * 100), "large.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 413)
        self.assertIn("Market Analysis upload", response.get_json()["error"])


class StructuredOllamaCallTests(unittest.TestCase):
    def test_json_mode_and_token_cap_are_opt_in(self):
        response = io.BytesIO(b'{"done":true}\n')
        with mock.patch.object(
            ollama, "_open_chat_with_think_fallback", return_value=response
        ) as request:
            list(ollama.stream_chat(
                "http://localhost:11434",
                "test-model",
                [{"role": "user", "content": "test"}],
                response_format="json",
                num_predict=900,
            ))
        payload = request.call_args.args[1]
        self.assertEqual(payload["format"], "json")
        self.assertEqual(payload["options"]["num_predict"], 900)

        with mock.patch.object(
            ollama,
            "_open_chat_with_think_fallback",
            return_value=io.BytesIO(b'{"done":true}\n'),
        ) as request:
            list(ollama.stream_chat(
                "http://localhost:11434",
                "test-model",
                [{"role": "user", "content": "ordinary chat"}],
            ))
        payload = request.call_args.args[1]
        self.assertNotIn("format", payload)
        self.assertNotIn("num_predict", payload["options"])


if __name__ == "__main__":
    unittest.main()
