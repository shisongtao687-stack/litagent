import json
import tempfile
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from unittest.mock import patch

import pymupdf

from litagent.access import (
    detect_campus_network,
    export_paywalled_report,
    ingest_zotero_storage_pdfs,
    launch_vpn,
    lookup_unpaywall_pdf_urls,
)
from litagent.backend import BackendConfig, LitAgentService, create_server
from litagent.models import Paper
from litagent.parser.fetcher import fetch_paper_pdf
from litagent.storage import LibraryStore


def _make_sample_pdf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()


class CampusAndOATests(unittest.TestCase):
    def test_campus_detection_mcut_off_and_on_campus(self):
        with patch("litagent.access.campus._scan_wifi_windows", return_value=("home_wifi", ["MCUT_802.1x", "home_wifi"])), patch(
            "litagent.access.campus._detect_installed_vpn_clients", return_value=[]
        ), patch(
            "litagent.access.campus._probe_public_network",
            return_value={"org": "AS3462 HiNet", "hostname": "1-2-3-4.dynamic-ip.hinet.net", "city": "Taipei"},
        ):
            info = detect_campus_network()
            self.assertEqual(info["campus_code"], "mcut")
            self.assertEqual(info["recommended_vpn_server"], "vpn.mcut.edu.tw")
            self.assertFalse(info["on_campus_ip"])
            self.assertEqual(info["saved_campus_ssids"], ["MCUT_802.1x"])

        with patch("litagent.access.campus._scan_wifi_windows", return_value=("MCUT_802.1x", ["MCUT_802.1x"])), patch(
            "litagent.access.campus._detect_installed_vpn_clients",
            return_value=[{"name": "Cisco Secure Client / AnyConnect", "executable": r"C:\fake\vpnui.exe"}],
        ), patch(
            "litagent.access.campus._probe_public_network",
            return_value={"org": "AS1659 TANet", "hostname": "vpn-user.mcut.edu.tw", "city": "New Taipei"},
        ):
            info = detect_campus_network()
            self.assertTrue(info["on_campus_ip"])
            self.assertTrue(info["ready_for_campus_access"])

    def test_launch_vpn_opens_portal_or_client_and_blocks_http(self):
        with patch("litagent.access.campus._scan_wifi_windows", return_value=("home", ["MCUT_802.1x"])), patch(
            "litagent.access.campus._detect_installed_vpn_clients", return_value=[]
        ), patch("litagent.access.campus.webbrowser.open") as opener:
            res = launch_vpn()
            self.assertEqual(res["action"], "opened_vpn_portal")
            self.assertEqual(res["portal_url"], "https://vpn.mcut.edu.tw")
            opener.assert_called_once_with("https://vpn.mcut.edu.tw")
            with self.assertRaises(ValueError):
                launch_vpn(portal_url="http://insecure.example.com")

        with patch("litagent.access.campus._scan_wifi_windows", return_value=("home", ["MCUT_802.1x"])), patch(
            "litagent.access.campus._detect_installed_vpn_clients",
            return_value=[{"name": "Cisco", "executable": r"C:\fake\vpnui.exe"}],
        ), patch("litagent.access.campus.subprocess.Popen") as popen:
            res = launch_vpn()
            self.assertEqual(res["action"], "launched_vpn_client")
            popen.assert_called_once()

    def test_unpaywall_lookup_and_fetcher_waterfall(self):
        payload = {
            "is_oa": True,
            "best_oa_location": {"url_for_pdf": "https://repo.edu.example/paper.pdf"},
            "oa_locations": [{"url_for_pdf": "https://arxiv.org/pdf/2501.00001.pdf"}],
        }
        epmc_payload = {
            "resultList": {
                "result": [
                    {
                        "pmcid": "PMC9999999",
                        "isOpenAccess": "Y",
                        "fullTextUrlList": {
                            "fullTextUrl": [
                                {"documentStyle": "pdf", "availabilityCode": "OA", "url": "https://europepmc.org/articles/PMC9999999?pdf=render"}
                            ]
                        },
                    }
                ]
            }
        }
        with patch("litagent.access.unpaywall.get_json", side_effect=[payload, epmc_payload]):
            urls = lookup_unpaywall_pdf_urls("10.1000/test-doi")
            self.assertEqual(
                urls,
                [
                    "https://repo.edu.example/paper.pdf",
                    "https://arxiv.org/pdf/2501.00001.pdf",
                    "https://europepmc.org/articles/PMC9999999?pdf=render",
                    "https://europepmc.org/backend/ptpmcrender.fcgi?accid=PMC9999999&blobtype=pdf",
                ],
            )

        with tempfile.TemporaryDirectory() as td:
            raw_dir = Path(td) / "raw"
            paper = Paper("p1", "Paywalled Journal Paper", doi="10.1000/test-doi", pdf_url="https://publisher.example/login")

            def fake_dl(url, **kwargs):
                if "publisher.example" in url:
                    return b"<html>Sign in to access</html>", {"content-type": "text/html"}
                return b"%PDF-1.7\n" + b"0" * 2048, {"content-type": "application/pdf"}

            res = fetch_paper_pdf(
                paper,
                raw_dir,
                downloader=fake_dl,
                unpaywall_lookup=lambda doi: ["https://repo.edu.example/paper.pdf"],
            )
            self.assertTrue(res.ok)
            self.assertEqual(res.reason, "downloaded_unpaywall")
            self.assertTrue(Path(res.pdf_path).is_file())

    def test_paywalled_report_and_zotero_storage_ingest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = LibraryStore(root / "lib")
            p_miss = Paper("miss1", "Locked IEEE Paper", year=2025, doi="10.1109/TEST.2025.001", status="shortlisted", relevance_score=9.5)
            p_have = Paper("have1", "Already Downloaded Paper", year=2025, status="fetched")
            existing_pdf = store.raw_dir / "have1.pdf"
            _make_sample_pdf(existing_pdf, "Already Downloaded Paper\nSample body text.")
            p_have.local_pdf_path = str(existing_pdf)
            store.upsert_paper(p_miss)
            store.upsert_paper(p_have)

            report = export_paywalled_report(
                store,
                ezproxy_prefix="https://ezproxy.mcut.edu.tw/login?url=",
                vpn_portal="https://vpn.mcut.edu.tw",
            )
            self.assertEqual(report["count"], 1)
            self.assertEqual(report["paper_ids"], ["miss1"])
            self.assertIn("ezproxy.mcut.edu.tw", report["markdown"])
            self.assertIn("https://vpn.mcut.edu.tw", report["markdown"])
            self.assertIn("NDDS 申請欄位", report["markdown"])
            self.assertIn("Subject: Full-Text Request for Academic Research:", report["markdown"])
            self.assertIn("researchgate.net/search/publication", report["markdown"])
            self.assertTrue((store.root / "PAYWALLED.md").is_file())

            # Simulate legally downloaded PDF saved inside Zotero Desktop storage/
            zot_storage = root / "Zotero" / "storage"
            _make_sample_pdf(
                zot_storage / "ABCD1234" / "ieee_paper.pdf",
                "Locked IEEE Paper\nDOI: 10.1109/TEST.2025.001\nExperimental results show 99% accuracy.",
            )
            ing = ingest_zotero_storage_pdfs(store, zotero_dir=zot_storage, parse=True)
            self.assertEqual(ing["ingested_count"], 1)
            self.assertEqual(ing["paper_ids"], ["miss1"])
            updated = store.get_paper("miss1")
            self.assertEqual(updated.status, "parsed")
            self.assertTrue(Path(updated.local_pdf_path).is_file())

    def test_campus_http_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            store = LibraryStore(td)
            store.upsert_paper(Paper("ieee1", "Locked Sensor Paper", doi="10.1109/SENS.2025.1", status="shortlisted"))
            service = LitAgentService(store)
            server = create_server(BackendConfig(lib_dir=td, port=0), service)
            thread = Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(thread.join)
            self.addCleanup(server.shutdown)

            def req(method, path, body=None, expected=200):
                raw = json.dumps(body).encode() if body is not None else None
                with closing(HTTPConnection(*server.server_address, timeout=5)) as conn:
                    conn.request(method, path, body=raw)
                    resp = conn.getresponse()
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(resp.status, expected, str(data)[:200])
                    return data

            with patch("litagent.access.campus._scan_wifi_windows", return_value=("home", ["MCUT_802.1x"])), patch(
                "litagent.access.campus._detect_installed_vpn_clients", return_value=[]
            ):
                st = req("GET", "/api/campus/status?offline=true")
                self.assertTrue(st["ok"])
                self.assertEqual(st["data"]["campus_code"], "mcut")

            pw = req("POST", "/api/campus/paywalled", {"vpn_portal": "https://vpn.mcut.edu.tw"})
            self.assertTrue(pw["ok"])
            self.assertEqual(pw["data"]["count"], 1)
            self.assertTrue((Path(td) / "PAYWALLED.md").is_file())

            req("POST", "/api/campus/paywalled", {"ezproxy_prefix": "http://bad.example/"}, expected=400)
            req("POST", "/api/campus/paywalled", {"statuses": ["invalid"]}, expected=400)
