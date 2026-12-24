from __future__ import annotations

import re
import unittest
import zlib
from types import SimpleNamespace

from app.services.clinical_pdf import build_daily_glucose_summaries, build_patient_report_pdf


def _event(day: str, time: str, glucose: float, context: str = "Sem contexto informado") -> dict[str, object]:
    return {
        "occurred_at": f"{day}T{time}:00",
        "event_date": day,
        "event_time": time,
        "event_type_label": "Medição de glicose",
        "event_subtype_label": context,
        "glucose_mg_dl": glucose,
        "context_label_display": context,
        "timestamp_quality_label": "Registrado",
    }


def _context(events: list[dict[str, object]], indicators: list[dict[str, object]] | None = None) -> dict[str, object]:
    if indicators is None:
        days = sorted({event["event_date"] for event in events})
        indicators = []
        for day in days:
            day_values = [float(event["glucose_mg_dl"]) for event in events if event["event_date"] == day]
            total = len(day_values)
            low = len([value for value in day_values if value < 70])
            high = len([value for value in day_values if value > 180])
            indicators.append(
                {
                    "date": day,
                    "avg_glucose": sum(day_values) / total if total else None,
                    "pct_hypo": (low / total) * 100 if total else 0,
                    "pct_in_range": ((total - low - high) / total) * 100 if total else 0,
                    "pct_hyper": (high / total) * 100 if total else 0,
                    "anomaly_flag": False,
                }
            )
    values = [float(event["glucose_mg_dl"]) for event in events]
    low = len([value for value in values if value < 70])
    high = len([value for value in values if value > 180])
    return {
        "patient": SimpleNamespace(display_name="Paciente Teste", source_file="data-test"),
        "filters": {"start_date": indicators[0]["date"], "end_date": indicators[-1]["date"]},
        "summary": {
            "days_observed": len(indicators),
            "avg_glucose": sum(item["avg_glucose"] for item in indicators if item["avg_glucose"] is not None) / len(indicators),
            "pct_hypo": sum(item["pct_hypo"] for item in indicators) / len(indicators),
            "pct_in_range": sum(item["pct_in_range"] for item in indicators) / len(indicators),
            "pct_hyper": sum(item["pct_hyper"] for item in indicators) / len(indicators),
            "anomaly_days": sum(1 for item in indicators if item.get("anomaly_flag")),
            "glucose_measurements": len(events),
        },
        "daily_indicators_json": indicators,
        "glucose_events_json": events,
        "recent_events_json": events[-20:],
        "hourly_lows": [],
        "hourly_highs_250": [],
    }


def _iter_pdf_streams(pdf: bytes) -> list[tuple[int, bytes, bytes]]:
    streams: list[tuple[int, bytes, bytes]] = []
    pos = 0
    obj_re = re.compile(rb"(\d+) 0 obj\n")
    while True:
        obj_match = obj_re.search(pdf, pos)
        if obj_match is None:
            break
        obj_id = int(obj_match.group(1))
        cursor = obj_match.end()
        if pdf[cursor : cursor + 2] == b"<<":
            dict_end = pdf.find(b">>", cursor)
            if dict_end != -1:
                header = pdf[cursor : dict_end + 2]
                if pdf[dict_end + 2 :].startswith(b"\nstream\n"):
                    length_match = re.search(rb"/Length (\d+)", header)
                    if length_match is None:
                        raise AssertionError(f"Stream object {obj_id} missing /Length")
                    length = int(length_match.group(1))
                    stream_start = dict_end + 2 + len(b"\nstream\n")
                    stream_end = stream_start + length
                    if stream_end > len(pdf):
                        raise AssertionError(f"Stream object {obj_id} truncated beyond EOF")
                    if not pdf[stream_end:].startswith(b"\nendstream"):
                        raise AssertionError(
                            f"Stream object {obj_id} /Length {length} does not match endstream"
                        )
                    streams.append((obj_id, header, pdf[stream_start:stream_end]))
                    pos = stream_end + len(b"\nendstream")
                    continue
        pos = cursor
    return streams


def _pdf_text(pdf: bytes) -> str:
    parts = [pdf.decode("cp1252", errors="ignore")]
    for _obj_id, header, stream_data in _iter_pdf_streams(pdf):
        if b"/Filter /FlateDecode" in header:
            parts.append(zlib.decompress(stream_data).decode("cp1252", errors="ignore"))
    return "\n".join(parts)


class ClinicalPdfTests(unittest.TestCase):
    def test_daily_metrics_are_calculated_from_available_readings(self) -> None:
        context = _context([_event("2026-06-01", "08:00", 60), _event("2026-06-01", "12:00", 160), _event("2026-06-01", "18:00", 260)])

        summary = build_daily_glucose_summaries(context)[0]

        self.assertEqual(summary.count, 3)
        self.assertEqual(summary.min_glucose, 60)
        self.assertEqual(summary.max_glucose, 260)
        self.assertAlmostEqual(summary.pct_hypo, 33.3333, places=1)
        self.assertAlmostEqual(summary.pct_hyper, 33.3333, places=1)

    def test_hypoglycemia_day_is_attention_point(self) -> None:
        summary = build_daily_glucose_summaries(_context([_event("2026-06-01", "08:00", 61)]))[0]

        self.assertIn("Hipoglicemia", summary.attention_reasons)

    def test_critical_high_day_is_attention_point_at_250_or_more(self) -> None:
        summary = build_daily_glucose_summaries(_context([_event("2026-06-01", "08:00", 250)]))[0]

        self.assertIn("Risco elevado", summary.attention_reasons)

    def test_hyperglycemic_predominance_is_attention_point(self) -> None:
        summary = build_daily_glucose_summaries(
            _context([_event("2026-06-01", "08:00", 190), _event("2026-06-01", "12:00", 210)])
        )[0]

        self.assertIn("Predomínio hiperglicêmico", summary.attention_reasons)

    def test_pdf_contains_required_sections_and_removes_source_field(self) -> None:
        context = _context([_event("2026-06-01", "08:00", 61), _event("2026-06-01", "12:00", 260)])

        pdf = build_patient_report_pdf(context)
        text = _pdf_text(pdf)

        self.assertNotIn("Fonte", text)
        self.assertNotIn("Interpretação", text)
        self.assertNotIn("Conclusão interpretativa automatizada", text)
        self.assertNotIn("Confiabilidade", text)
        self.assertIn("/XObject", text)
        self.assertIn("/ImLogo", text)
        self.assertIn("Dias atípicos e pontos de atenção", text)
        self.assertIn("Análise detalhada do período", text)
        self.assertIn("Média glicêmica diária", text)
        self.assertIn("Sem contexto informado", text)

    def test_pdf_handles_few_data_points_in_day(self) -> None:
        context = _context([_event("2026-06-01", "08:00", 110)])

        text = _pdf_text(build_patient_report_pdf(context))

        self.assertIn("Leituras", text)
        self.assertIn("00h", text)
        self.assertIn("24h", text)

    def test_table_headers_repeat_after_page_break(self) -> None:
        events = [_event("2026-06-01", f"{index % 24:02d}:00", 80 + (index % 190)) for index in range(90)]
        context = _context(events)

        text = _pdf_text(build_patient_report_pdf(context))

        self.assertGreaterEqual(text.count("Quando"), 2)

    def test_pdf_uses_landscape_pages_after_cover_page(self) -> None:
        events = [_event("2026-06-01", "08:00", 110), _event("2026-06-02", "08:00", 260)]
        pdf = build_patient_report_pdf(_context(events))
        raw = pdf.decode("latin-1", errors="ignore")

        self.assertIn("/MediaBox [0 0 595.28 841.89]", raw)
        self.assertIn("/MediaBox [0 0 841.89 595.28]", raw)

    def test_pdf_flatedecode_streams_and_trailer_are_valid(self) -> None:
        events = [_event("2026-06-01", "08:00", 110), _event("2026-06-02", "08:00", 260)]
        pdf = build_patient_report_pdf(_context(events))

        self.assertTrue(pdf.startswith(b"%PDF-1.4\n"))
        self.assertTrue(pdf.rstrip(b"\r\n").endswith(b"%%EOF"))
        xref_match = re.search(rb"startxref\n(\d+)\n%%EOF\s*$", pdf)
        self.assertIsNotNone(xref_match)
        xref_offset = int(xref_match.group(1))
        self.assertTrue(pdf[xref_offset:].startswith(b"xref\n"))

        page_content_ids = {
            int(match.group(1))
            for match in re.finditer(rb"/Type /Page\b.*?/Contents (\d+) 0 R", pdf)
        }
        self.assertGreaterEqual(len(page_content_ids), 2)

        streams = _iter_pdf_streams(pdf)
        stream_by_id = {obj_id: (header, data) for obj_id, header, data in streams}
        for content_id in page_content_ids:
            self.assertIn(content_id, stream_by_id)
            header, _data = stream_by_id[content_id]
            self.assertIn(b"/Filter /FlateDecode", header)

        for obj_id, header, stream_data in streams:
            self.assertIn(b"/Filter /FlateDecode", header, f"Object {obj_id} missing FlateDecode")
            decompressed = zlib.decompress(stream_data)
            self.assertGreater(len(decompressed), 0)


if __name__ == "__main__":
    unittest.main()
