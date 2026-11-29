from threading import Barrier

from streamlit.testing.v1 import AppTest

import ingv_monitor
import visualization


def test_external_links_are_area_specific_and_open_as_link_buttons():
    expected = {
        "campi_flegrei": {
            "IESN · Rete sismica",
            "MeteoVesuvio · Campi Flegrei",
            "Raspberry Shake · Mappa",
        },
        "vesuvio": {
            "MeteoVesuvio · Vesuvio",
            "Raspberry Shake · Mappa",
        },
        "ischia": {
            "MeteoVesuvio · Ischia",
            "Raspberry Shake · Mappa",
        },
    }

    for area, labels in expected.items():
        app = AppTest.from_string(
            "import visualization\n"
            f"visualization._render_external_network_links({area!r})",
            default_timeout=10,
        ).run()

        assert not app.exception
        assert {button.label for button in app.get("link_button")} == labels


def test_meteovesuvio_links_open_the_matching_area_pages():
    assert "Monitoraggio_Live_Flegrei" in dict(
        [_label, _url]
        for _label, _url in visualization._EXTERNAL_NETWORK_LINKS["campi_flegrei"]
        if _label.startswith("MeteoVesuvio")
    )["MeteoVesuvio · Campi Flegrei"]
    assert "Monitoraggio_Live_Vesuvio" in dict(
        [_label, _url]
        for _label, _url in visualization._EXTERNAL_NETWORK_LINKS["vesuvio"]
        if _label.startswith("MeteoVesuvio")
    )["MeteoVesuvio · Vesuvio"]
    assert visualization._EXTERNAL_NETWORK_LINKS["ischia"][0][1].endswith(
        "#CASAMICCIOLA"
    )


def test_area_bulletins_are_fetched_concurrently(monkeypatch):
    barrier = Barrier(3)

    def fake_fetch(area):
        def fetch():
            barrier.wait(timeout=2)
            return {"area": area}

        return fetch

    monkeypatch.setattr(
        ingv_monitor, "_fetch_bulletin_pdf_vesuvio", fake_fetch("vesuvio")
    )
    monkeypatch.setattr(
        ingv_monitor, "_fetch_bulletin_pdf_ischia", fake_fetch("ischia")
    )
    monkeypatch.setattr(
        ingv_monitor, "_fetch_bulletin_pdf_cf", fake_fetch("campi_flegrei")
    )

    assert ingv_monitor._fetch_area_bulletins_in_parallel() == {
        "vesuvio": {"area": "vesuvio"},
        "ischia": {"area": "ischia"},
        "campi_flegrei": {"area": "campi_flegrei"},
    }
