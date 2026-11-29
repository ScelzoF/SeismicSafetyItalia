"""On-demand previews of recent INGV IV miniSEED waveforms.

These traces are observational context only. They are not calibrated ground
motion, earthquake detections, official alerts, or predictions.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import numpy as np
import requests
import streamlit as st

logger = logging.getLogger(__name__)

FDSN_DATASELECT_URL = "https://webservices.ingv.it/fdsnws/dataselect/1/query"
WINDOW_SECONDS = 600
MAX_PLOT_POINTS = 1500
MAX_RESPONSE_BYTES = 1_000_000
REQUEST_TIMEOUT = (2, 7)

# Nearest stations with recent HHZ samples verified through the public IV
# DataSelect service. Each selected area requests these three stations in
# parallel, with a short timeout and a cached result.
AREA_STATIONS = {
    "campi_flegrei": ("CSFT", "CSOB", "CPIS"),
    "vesuvio": ("CRTO", "VCRE", "VBKN"),
    "ischia": ("IPSM", "IBRN", "IOCA"),
}


def next_window_end_utc(now: datetime | None = None) -> str:
    """Return a shared, minute-aligned end time for cacheable requests."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)
    end = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    return end.isoformat(timespec="seconds").replace("+00:00", "Z")


def _empty_station_result(status: str) -> dict:
    return {"status": status}


def _parse_utc(value: str) -> datetime:
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


@st.cache_data(ttl=50, max_entries=24, show_spinner=False)
def fetch_area_waveforms(area: str, window_end_utc: str) -> dict:
    """Fetch a shared window from each station concurrently for one area."""
    stations = AREA_STATIONS.get(area)
    if not stations:
        raise ValueError(f"Area waveform non configurata: {area}")

    end = _parse_utc(window_end_utc)
    start = end - timedelta(seconds=WINDOW_SECONDS)
    start_text = start.isoformat(timespec="seconds").replace("+00:00", "Z")
    end_text = end.isoformat(timespec="seconds").replace("+00:00", "Z")
    results = {}

    # The FDSN service can serialize a grouped request across stations. Three
    # small concurrent requests return partial station data sooner and isolate
    # a slow/unavailable station from the other two.
    with ThreadPoolExecutor(max_workers=len(stations)) as executor:
        futures = {
            executor.submit(
                _fetch_station_waveform,
                station,
                start_text,
                end_text,
                area,
            ): station
            for station in stations
        }
        for future in as_completed(futures):
            station = futures[future]
            try:
                results[station] = future.result()
            except Exception as exc:
                logger.warning(
                    "INGV waveform request failed for %s.%s (%s)",
                    area,
                    station,
                    type(exc).__name__,
                )
                results[station] = _empty_station_result("unavailable")

    return {
        "stations": {station: results[station] for station in stations},
        "window_end_utc": window_end_utc,
    }


def _fetch_station_waveform(
    station: str,
    starttime: str,
    endtime: str,
    area: str,
) -> dict:
    """Fetch and decode one station without affecting its area's other traces."""
    params = {
        "net": "IV",
        "sta": station,
        "loc": "--",
        "cha": "HHZ",
        "starttime": starttime,
        "endtime": endtime,
    }
    try:
        response = requests.get(FDSN_DATASELECT_URL, params=params, timeout=REQUEST_TIMEOUT)
        if response.status_code == 204 or not response.content:
            return _empty_station_result("no_data")
        response.raise_for_status()
        if len(response.content) > MAX_RESPONSE_BYTES:
            logger.warning("INGV waveform response exceeded the size limit for %s.%s", area, station)
            return _empty_station_result("unavailable")

        # Import only after the user opens the live panel. pymseed wraps the
        # compact libmseed decoder and avoids importing the much larger ObsPy
        # stack into normal app views.
        from pymseed import MS3TraceList

        traces = MS3TraceList(
            buffer=response.content,
            unpack_data=True,
            skip_not_data=True,
        )
        latest = None
        try:
            for trace_id in traces:
                if f"_{station}_" not in trace_id.sourceid:
                    continue
                for segment in trace_id:
                    if segment.samplecnt <= 0 or segment.samprate <= 0:
                        continue
                    last_sample = _parse_utc(segment.endtime_str())
                    if latest is not None and latest["last_sample"] >= last_sample:
                        continue
                    samples = np.asarray(segment.datasamples, dtype=np.float64).copy()
                    if samples.size == 0 or not np.isfinite(samples).all():
                        continue
                    latest = {
                        "last_sample": last_sample,
                        "sample_rate": float(segment.samprate),
                        "samples": samples,
                    }
        finally:
            traces.close()

        if latest is None:
            return _empty_station_result("no_data")

        samples = latest["samples"]
        sample_rate = latest["sample_rate"]
        centered = samples - float(np.mean(samples))
        rms_count = min(centered.size, max(1, int(sample_rate * 10)))
        rms_values = centered[-rms_count:]
        rms_10s = float(np.sqrt(np.mean(np.square(rms_values))))
        step = max(1, int(np.ceil(centered.size / MAX_PLOT_POINTS)))
        sample_indexes = np.arange(0, centered.size, step)
        x_seconds = (sample_indexes - (centered.size - 1)) / sample_rate

        return {
            "status": "ok",
            "last_sample_utc": latest["last_sample"].isoformat(),
            "sample_rate": sample_rate,
            "sample_count": int(centered.size),
            "rms_10s_counts": rms_10s,
            "rms_window_seconds": float(rms_count / sample_rate),
            "x_seconds": x_seconds.astype(float).tolist(),
            "samples": centered[sample_indexes].astype(float).tolist(),
        }
    except requests.RequestException as exc:
        logger.info(
            "INGV waveform request unavailable for %s.%s (%s)",
            area,
            station,
            type(exc).__name__,
        )
        return _empty_station_result("unavailable")
    except Exception as exc:
        logger.warning(
            "INGV waveform response could not be decoded for %s.%s (%s)",
            area,
            station,
            type(exc).__name__,
        )
        return _empty_station_result("unavailable")
