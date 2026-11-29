from datetime import datetime, timezone

import numpy as np

import waveform_service as service


class FakeResponse:
    def __init__(self, status_code=200, content=b""):
        self.status_code = status_code
        self.content = content

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"HTTP {self.status_code}")


def _mini_seed_payload(station, start_time):
    from pymseed import MS3TraceList

    trace_list = MS3TraceList()
    trace_list.add_data(
        sourceid=f"FDSN:IV_{station}__H_H_Z",
        data_samples=np.arange(1000, dtype=np.int32),
        sample_type="i",
        sample_rate=100.0,
        starttime_str=start_time,
    )
    try:
        return b"".join(trace_list.generate(format_version=2))
    finally:
        trace_list.close()


def test_window_end_is_rounded_up_to_a_shared_utc_minute():
    now = datetime(2026, 11, 29, 15, 42, 10, tzinfo=timezone.utc)
    assert service.next_window_end_utc(now) == "2026-11-29T15:43:00Z"


def test_area_waveform_lists_are_local_and_bounded():
    assert service.AREA_STATIONS["campi_flegrei"] == ("CSFT", "CSOB", "CPIS")
    assert service.AREA_STATIONS["vesuvio"] == ("CRTO", "VCRE", "VBKN")
    assert service.AREA_STATIONS["ischia"] == ("IPSM", "IBRN", "IOCA")
    assert all(len(stations) == 3 for stations in service.AREA_STATIONS.values())


def test_station_requests_are_decoded_in_parallel_and_missing_data_is_explicit(monkeypatch):
    end = "2026-11-29T15:43:00Z"
    payload = _mini_seed_payload("CSOB", "2026-11-29T15:41:00Z")
    calls = []

    def get(url, params, timeout):
        calls.append((url, params, timeout))
        return (
            FakeResponse(content=payload)
            if params["sta"] == "CSOB"
            else FakeResponse(status_code=204)
        )

    monkeypatch.setattr(service.requests, "get", get)
    result = service.fetch_area_waveforms.__wrapped__("campi_flegrei", end)

    assert {call[1]["sta"] for call in calls} == {"CSFT", "CSOB", "CPIS"}
    assert all(call[1]["net"] == "IV" for call in calls)
    assert all(call[1]["cha"] == "HHZ" for call in calls)
    assert all(call[1]["starttime"] == "2026-11-29T15:33:00Z" for call in calls)
    assert all(call[2] == service.REQUEST_TIMEOUT for call in calls)
    assert result["stations"]["CSOB"]["status"] == "ok"
    assert result["stations"]["CSOB"]["sample_count"] == 1000
    assert result["stations"]["CSOB"]["sample_rate"] == 100.0
    assert result["stations"]["CSOB"]["rms_10s_counts"] > 0
    assert result["stations"]["CSFT"]["status"] == "no_data"
    assert result["stations"]["CPIS"]["status"] == "no_data"


def test_no_data_response_does_not_claim_zero_seismic_activity(monkeypatch):
    monkeypatch.setattr(
        service.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(status_code=204),
    )

    result = service.fetch_area_waveforms.__wrapped__(
        "ischia",
        "2026-11-29T15:43:00Z",
    )

    assert set(result["stations"]) == {"IPSM", "IBRN", "IOCA"}
    assert {item["status"] for item in result["stations"].values()} == {"no_data"}


def test_waveform_window_is_ten_minutes_to_improve_station_coverage():
    assert service.WINDOW_SECONDS == 600


def test_area_live_panels_are_lazy_and_only_fetch_when_activated(monkeypatch):
    from streamlit.testing.v1 import AppTest

    calls = []

    def no_data(area, window_end):
        calls.append((area, window_end))
        return {
            "stations": {
                station: {"status": "no_data"}
                for station in service.AREA_STATIONS[area]
            }
        }

    monkeypatch.setattr(service, "fetch_area_waveforms", no_data)

    for area in service.AREA_STATIONS:
        calls.clear()
        app = AppTest.from_string(
            "import visualization\n"
            f"visualization._render_fdsn_waveform_monitor({area!r})",
            default_timeout=10,
        ).run()
        assert not app.exception
        assert app.toggle[0].key == f"fdsn_waveform_toggle_{area}"
        assert calls == []

        app.toggle[0].set_value(True).run()
        assert not app.exception
        assert calls[-1][0] == area
        assert any(
            "Non significa assenza di terremoti" in str(element.value)
            for element in app.info
        )


def test_partial_waveform_data_still_renders_a_station_chart(monkeypatch):
    from datetime import datetime, timezone
    from streamlit.testing.v1 import AppTest

    current_sample = datetime.now(timezone.utc).isoformat()
    station_results = {
        "CSFT": {
            "status": "ok",
            "last_sample_utc": current_sample,
            "sample_rate": 100.0,
            "sample_count": 200,
            "rms_10s_counts": 2.5,
            "rms_window_seconds": 2.0,
            "x_seconds": [-1.0, 0.0],
            "samples": [1.0, -1.0],
        },
        "CSOB": {"status": "no_data"},
        "CPIS": {"status": "no_data"},
    }
    monkeypatch.setattr(
        service,
        "fetch_area_waveforms",
        lambda area, window_end: {"stations": station_results},
    )

    app = AppTest.from_string(
        "import visualization\n"
        "visualization._render_fdsn_waveform_monitor('campi_flegrei')",
        default_timeout=10,
    ).run()
    app.toggle[0].set_value(True).run()

    assert not app.exception
    assert len(app.get("plotly_chart")) == 1
    assert app.metric[0].label == "IV.CSFT · ultimo campione"
