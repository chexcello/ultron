"""Local chart-analysis helpers and OHLCV calculations."""

import csv
import io
import json
import math
import re
from datetime import datetime


MAX_OHLCV_BYTES = 3 * 1024 * 1024
MAX_OHLCV_ROWS = 5000
MARKET_TYPES = ("Forex", "Gold (XAUUSD)", "Stocks", "Cryptocurrency", "Commodities", "Indices")
ASSESSMENTS = (
    "Bullish Bias",
    "Bearish Bias",
    "Neutral",
    "Wait / No Clear Setup",
)
CONFIDENCE = ("low", "medium", "high")

OCR_PROMPT = """Extract only the relevant visible text from this financial chart. Return one JSON object:
{
  "transcription": "brief relevant transcription, at most 500 characters",
  "symbol": {"value": null, "confidence": "low", "evidence": ""},
  "timeframe": {"value": null, "confidence": "low", "evidence": ""},
  "price_labels": ["up to 12 price-axis labels, in visual order"],
  "indicator_labels": ["up to 12 visible indicator names and values"],
  "annotations": ["up to 8 visible user-drawn chart annotations"]
}
Copy only legible text. Do not transcribe timestamps, grid labels, or every candle. Do not infer missing values; use null and low confidence. Price-axis labels are not chronological price movement. Do not provide trading advice."""

VISION_PROMPT = """Inspect this financial chart screenshot and return one JSON object only:
{
  "symbol": {"value": null, "confidence": "low", "evidence": ""},
  "timeframe": {"value": null, "confidence": "low", "evidence": ""},
  "chart_quality": "clear|limited|unreadable",
  "trend": {"value": "unknown", "confidence": "low", "evidence": ""},
  "market_structure": {"value": "unknown", "confidence": "low", "evidence": ""},
  "momentum": {"value": "unknown", "confidence": "low", "evidence": ""},
  "price_action": [],
  "patterns": [],
  "indicators_visible": [],
  "volume_observation": "",
  "uncertainties": [],
  "annotations": [
    {"type": "support|resistance|trendline|swing_high|swing_low|breakout",
     "x1": 0.0, "y1": 0.0, "x2": 1.0, "y2": 1.0,
     "confidence": "high", "evidence": "visible chart feature"}
  ]
}
Use only what is visible. Distinguish observation from inference in evidence. Never estimate an exact price or fabricate indicator values.
Only return annotation coordinates for clearly visible features; coordinates are normalized from the top-left (0 to 1).
Return an empty annotations array if reliable locations are not clear. Do not provide trading advice."""


def _column_name(value):
    return re.sub(r"[^a-z0-9]", "", (value or "").casefold())


def _timestamp_sort_value(value):
    text = (value or "").strip()
    if not text:
        return (2, "")
    try:
        return (0, datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except ValueError:
        try:
            return (1, float(text))
        except ValueError:
            return (2, text)


def parse_ohlcv_csv(payload):
    """Parse a small chronological OHLCV CSV; reject malformed prices."""
    if not isinstance(payload, (bytes, bytearray)) or not payload:
        raise ValueError("The OHLCV CSV is empty.")
    if len(payload) > MAX_OHLCV_BYTES:
        raise ValueError("The OHLCV CSV exceeds the 3 MB limit.")
    try:
        text = bytes(payload).decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("The OHLCV CSV must be UTF-8 encoded.") from error
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("The OHLCV CSV needs a header row.")

    fields = {_column_name(name): name for name in reader.fieldnames}
    aliases = {
        "timestamp": ("timestamp", "time", "date", "datetime", "opentime"),
        "open": ("open", "o"),
        "high": ("high", "h"),
        "low": ("low", "l"),
        "close": ("close", "c"),
        "volume": ("volume", "vol", "v"),
    }
    columns = {
        key: next((fields[alias] for alias in names if alias in fields), None)
        for key, names in aliases.items()
    }
    missing = [key for key in ("open", "high", "low", "close") if not columns[key]]
    if missing:
        raise ValueError("The OHLCV CSV is missing required columns: " + ", ".join(missing) + ".")

    rows = []
    for row_number, raw in enumerate(reader, start=2):
        if not any((value or "").strip() for value in raw.values()):
            continue
        if len(rows) >= MAX_OHLCV_ROWS:
            raise ValueError(f"The OHLCV CSV exceeds {MAX_OHLCV_ROWS} data rows.")
        values = {}
        for key in ("open", "high", "low", "close", "volume"):
            column = columns[key]
            value = (raw.get(column) or "").strip() if column else ""
            if not value and key == "volume":
                values[key] = None
                continue
            if not value:
                raise ValueError(f"OHLCV row {row_number} has no {key} value.")
            try:
                number = float(value.replace(",", ""))
            except ValueError as error:
                raise ValueError(f"OHLCV row {row_number} has an invalid {key} value.") from error
            if not math.isfinite(number):
                raise ValueError(f"OHLCV row {row_number} has a non-finite {key} value.")
            values[key] = number
        if (
            values["high"] < values["low"]
            or values["high"] < max(values["open"], values["close"])
            or values["low"] > min(values["open"], values["close"])
            or (values["volume"] is not None and values["volume"] < 0)
        ):
            raise ValueError(f"OHLCV row {row_number} contains inconsistent prices or volume.")
        timestamp_column = columns["timestamp"]
        values["timestamp"] = (raw.get(timestamp_column) or "").strip() if timestamp_column else ""
        rows.append(values)
    if not rows:
        raise ValueError("The OHLCV CSV contains no data rows.")
    if all(row["timestamp"] for row in rows):
        rows.sort(key=lambda row: _timestamp_sort_value(row["timestamp"]))
    return rows


def _ema(values, period):
    result = [None] * len(values)
    if len(values) < period:
        return result
    seed = sum(values[:period]) / period
    result[period - 1] = seed
    multiplier = 2 / (period + 1)
    previous = seed
    for index in range(period, len(values)):
        previous = (values[index] - previous) * multiplier + previous
        result[index] = previous
    return result


def _rsi(values, period=14):
    if len(values) <= period:
        return None
    changes = [values[index] - values[index - 1] for index in range(1, len(values))]
    gains = [max(change, 0) for change in changes]
    losses = [max(-change, 0) for change in changes]
    average_gain = sum(gains[:period]) / period
    average_loss = sum(losses[:period]) / period
    for index in range(period, len(gains)):
        average_gain = (average_gain * (period - 1) + gains[index]) / period
        average_loss = (average_loss * (period - 1) + losses[index]) / period
    if average_loss == 0:
        return 100.0 if average_gain else 50.0
    relative_strength = average_gain / average_loss
    return 100 - 100 / (1 + relative_strength)


def _atr(rows, period=14):
    if len(rows) < period:
        return None
    true_ranges = []
    previous_close = None
    for row in rows:
        high, low = row["high"], row["low"]
        true_ranges.append(
            high - low if previous_close is None
            else max(high - low, abs(high - previous_close), abs(low - previous_close))
        )
        previous_close = row["close"]
    average = sum(true_ranges[:period]) / period
    for value in true_ranges[period:]:
        average = (average * (period - 1) + value) / period
    return average


def _pivots(rows, key, left=2, right=2):
    pivots = []
    for index in range(left, len(rows) - right):
        value = rows[index][key]
        window = [rows[pos][key] for pos in range(index - left, index + right + 1) if pos != index]
        if (value > max(window) if key == "high" else value < min(window)):
            pivots.append({
                "price": value,
                "timestamp": rows[index]["timestamp"] or f"bar {index + 1}",
                "index": index,
            })
    return pivots


def _nearby_zones(pivots, current, tolerance, limit=3):
    clusters = []
    for pivot in pivots:
        match = next(
            (cluster for cluster in clusters
             if abs(pivot["price"] - cluster["price"]) <= tolerance),
            None,
        )
        if match:
            match["prices"].append(pivot["price"])
            match["price"] = sum(match["prices"]) / len(match["prices"])
            match["touches"] += 1
        else:
            clusters.append({"price": pivot["price"], "prices": [pivot["price"]], "touches": 1})
    return sorted(clusters, key=lambda zone: abs(zone["price"] - current))[:limit]


def calculate_technical_analysis(rows):
    """Calculate indicators only from supplied OHLCV rows."""
    if not rows:
        raise ValueError("At least one OHLCV row is required.")
    closes = [row["close"] for row in rows]
    current = rows[-1]
    emas = {period: _ema(closes, period)[-1] for period in (20, 50, 100, 200)}
    ema12 = _ema(closes, 12)
    ema26 = _ema(closes, 26)
    macd_line = [
        (fast - slow) if fast is not None and slow is not None else None
        for fast, slow in zip(ema12, ema26)
    ]
    first_macd = next((index for index, value in enumerate(macd_line) if value is not None), None)
    macd = None
    if first_macd is not None:
        signal_series = _ema([value for value in macd_line if value is not None], 9)
        signal = signal_series[-1]
        line = macd_line[-1]
        if line is not None and signal is not None:
            macd = {"line": line, "signal": signal, "histogram": line - signal}

    atr14 = _atr(rows, 14)
    swing_highs = _pivots(rows, "high")
    swing_lows = _pivots(rows, "low")
    structure = "insufficient swing points"
    if len(swing_highs) >= 2 and len(swing_lows) >= 2:
        higher_high = swing_highs[-1]["price"] > swing_highs[-2]["price"]
        higher_low = swing_lows[-1]["price"] > swing_lows[-2]["price"]
        lower_high = swing_highs[-1]["price"] < swing_highs[-2]["price"]
        lower_low = swing_lows[-1]["price"] < swing_lows[-2]["price"]
        if higher_high and higher_low:
            structure = "higher highs and higher lows"
        elif lower_high and lower_low:
            structure = "lower highs and lower lows"
        elif (higher_high and lower_low) or (lower_high and higher_low):
            structure = "mixed swing structure"
        else:
            structure = "no clear swing progression"
    tolerance = atr14 * 0.25 if atr14 else abs(current["close"]) * 0.001
    support = [
        zone for zone in _nearby_zones(swing_lows, current["close"], tolerance)
        if zone["price"] <= current["close"]
    ]
    resistance = [
        zone for zone in _nearby_zones(swing_highs, current["close"], tolerance)
        if zone["price"] >= current["close"]
    ]
    volumes = [row["volume"] for row in rows]
    valid_volumes = all(value is not None for value in volumes)
    volume = None
    if valid_volumes:
        volume = {
            "latest": volumes[-1],
            "sma20": sum(volumes[-20:]) / 20 if len(volumes) >= 20 else None,
        }
        if volume["sma20"]:
            volume["ratio_to_sma20"] = volume["latest"] / volume["sma20"]

    return {
        "source": "uploaded OHLCV CSV",
        "calculated": True,
        "bars": len(rows),
        "latest": {"timestamp": current["timestamp"], "close": current["close"]},
        "indicators": {
            "ema20": emas[20],
            "ema50": emas[50],
            "ema100": emas[100],
            "ema200": emas[200],
            "rsi14": _rsi(closes, 14),
            "macd": macd,
            "atr14": atr14,
            "volume": volume,
        },
        "market_structure": structure,
        "support_zones": support,
        "resistance_zones": resistance,
        "swing_highs": swing_highs[-5:],
        "swing_lows": swing_lows[-5:],
    }


def parse_json_object(text):
    """Parse a JSON object returned plainly or inside a Markdown code fence."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("The model returned an empty response.")
    cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip(), flags=re.IGNORECASE)
    start = cleaned.find("{")
    if start < 0:
        raise ValueError("The model response did not contain a JSON object.")
    try:
        value, _ = json.JSONDecoder().raw_decode(cleaned[start:])
    except json.JSONDecodeError as error:
        raise ValueError("The model returned invalid structured analysis.") from error
    if not isinstance(value, dict):
        raise ValueError("The model response must be a JSON object.")
    return value


def _text(value, limit=1200):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _text_list(value, limit=12):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [_text(item) for item in value[:limit] if isinstance(item, str) and item.strip()]


def _field_text(value, limit=1200):
    if isinstance(value, dict):
        value = value.get("value", value.get("text"))
    return _text(value, limit)


def normalize_assessment(data, chart_count):
    """Validate the final model assessment and bound its displayable fields."""
    if not isinstance(data, dict):
        raise ValueError("The reasoning model returned an invalid assessment.")
    overall = data.get("overall_assessment")
    if not isinstance(overall, dict):
        raise ValueError("The reasoning model omitted its overall assessment.")
    nested_overall = overall.get("overall_assessment")
    if isinstance(nested_overall, dict):
        merged = dict(overall)
        merged.update({key: value for key, value in data.items() if key != "overall_assessment"})
        merged["overall_assessment"] = nested_overall
        data = merged
        overall = nested_overall
    classification = overall.get("classification")
    confidence = overall.get("confidence")
    summary = _text(overall.get("summary"), 2000)
    if isinstance(classification, str):
        classification = next(
            (item for item in ASSESSMENTS if item.casefold() == classification.strip().casefold()),
            classification,
        )
    if isinstance(confidence, str):
        confidence = confidence.strip().casefold()
    if classification not in ASSESSMENTS or confidence not in CONFIDENCE or not summary:
        raise ValueError("The reasoning model returned an incomplete overall assessment.")

    def scenario(key):
        value = data.get(key)
        value = value if isinstance(value, dict) else {}
        return {
            "evidence": _text_list(value.get("evidence")),
            "strengthens_if": _text_list(value.get("strengthens_if")),
            "invalidated_if": _text_list(value.get("invalidated_if")),
        }

    overview = data.get("market_overview")
    overview = overview if isinstance(overview, dict) else {}
    technical = data.get("technical_analysis")
    technical = technical if isinstance(technical, dict) else {}
    multi = data.get("multi_timeframe")
    multi = multi if isinstance(multi, dict) else {}
    charts = data.get("chart_assessments")
    normalized_charts = []
    if isinstance(charts, list):
        for item in charts:
            if not isinstance(item, dict):
                continue
            index = item.get("chart_index")
            if not isinstance(index, int) or not 0 <= index < chart_count:
                continue
            normalized_charts.append({
                "chart_index": index,
                "trend": _field_text(item.get("trend"), 500),
                "market_structure": _field_text(item.get("market_structure"), 800),
                "momentum": _field_text(item.get("momentum"), 500),
                "price_action": _text_list(item.get("price_action")),
                "patterns": _text_list(item.get("patterns")),
                "supporting_evidence": _text_list(item.get("supporting_evidence")),
                "conflicting_evidence": _text_list(item.get("conflicting_evidence")),
            })
    return {
        "overall_assessment": {
            "classification": classification,
            "confidence": confidence,
            "summary": summary,
            "supporting_evidence": _text_list(overall.get("supporting_evidence")),
            "contradicting_evidence": _text_list(overall.get("contradicting_evidence")),
        },
        "market_overview": {
            "trend": _field_text(overview.get("trend"), 500),
            "market_structure": _field_text(overview.get("market_structure"), 800),
            "momentum": _field_text(overview.get("momentum"), 500),
            "chart_quality": _field_text(overview.get("chart_quality"), 300),
            "status": _field_text(overview.get("status"), 300),
        },
        "technical_analysis": {
            "support_zones": _text_list(technical.get("support_zones")),
            "resistance_zones": _text_list(technical.get("resistance_zones")),
            "indicators": _text_list(technical.get("indicators")),
            "price_action": _text_list(technical.get("price_action")),
            "patterns": _text_list(technical.get("patterns")),
            "volume_observations": _text_list(technical.get("volume_observations")),
            "supporting_evidence": _text_list(technical.get("supporting_evidence")),
            "conflicting_evidence": _text_list(technical.get("conflicting_evidence")),
        },
        "bullish_scenario": scenario("bullish_scenario"),
        "bearish_scenario": scenario("bearish_scenario"),
        "multi_timeframe": {
            "alignment": _text(multi.get("alignment"), 800),
            "higher_timeframe": _text(multi.get("higher_timeframe"), 500),
            "lower_timeframe": _text(multi.get("lower_timeframe"), 500),
            "conflicts": _text_list(multi.get("conflicts")),
        },
        "chart_assessments": normalized_charts,
        "uncertainties": _text_list(
            data.get("uncertainties", overall.get("uncertainties")), 20
        ),
    }
