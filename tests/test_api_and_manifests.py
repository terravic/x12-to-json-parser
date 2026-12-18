"""
Tests for OpenAPI specification, Skill/Plugin manifests, and API Server.
"""

import http.client
from html.parser import HTMLParser
import os
import json
import re
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
import urllib.error
from unittest import mock

from x12_parser.api.server import MAX_BODY_BYTES, X12APIRequestHandler, X12HTTPServer, _parse_port, main as server_main
from x12_parser.ui import dashboard_generator
from x12_parser.ui.dashboard_generator import compute_dataset_telemetry, detect_host_system_theme, save_html_dashboard
from sample_data import read_sample

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _ThemeSwitcherParser(HTMLParser):
    """Extract .theme-switcher button attributes, inline SVG presence, and visible text nodes."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found_switcher = False
        self._switcher_depth = 0
        self._in_button = False
        self._svg_depth = 0
        self.buttons = []
        self.outside_text = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if not self._switcher_depth:
            classes = attr_map.get("class", "").split()
            if tag == "div" and "theme-switcher" in classes:
                self.found_switcher = True
                self._switcher_depth = 1
            return

        if tag == "div":
            self._switcher_depth += 1
        elif tag == "button":
            self._in_button = True
            self.buttons.append({"attrs": attr_map, "has_svg": False, "text": []})
        elif tag == "svg" and self._in_button:
            self._svg_depth += 1
            self.buttons[-1]["has_svg"] = True

    def handle_endtag(self, tag):
        if not self._switcher_depth:
            return
        if tag == "svg" and self._svg_depth:
            self._svg_depth -= 1
        elif tag == "button" and self._in_button:
            self._in_button = False
        elif tag == "div":
            self._switcher_depth -= 1

    def handle_data(self, data):
        if not self._switcher_depth:
            return
        text = data.strip()
        if not text:
            return
        if self._in_button:
            self.buttons[-1]["text"].append(text)
        else:
            self.outside_text.append(text)


class TestAPIAndManifests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.server = X12HTTPServer(("127.0.0.1", 0), X12APIRequestHandler)
        cls.port = cls.server.server_address[1]
        cls.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join(timeout=5)

    def test_openapi_json_schema(self):
        openapi_file = os.path.join(_PROJECT_ROOT, "x12_parser", "api", "openapi.json")
        self.assertTrue(os.path.exists(openapi_file))

        with open(openapi_file, "r", encoding="utf-8") as f:
            data = json.load(f)

        self.assertIn("openapi", data)
        self.assertIn("/v1/parse/x12", data["paths"])
        post_op = data["paths"]["/v1/parse/x12"]["post"]
        self.assertEqual(post_op["operationId"], "parseX12Transaction")
        self.assertIn("requestBody", post_op)
        self.assertIn("200", post_op["responses"])

    def test_ai_plugin_manifest(self):
        manifest_file = os.path.join(_PROJECT_ROOT, "x12_parser", "manifests", "ai-plugin.json")
        self.assertTrue(os.path.exists(manifest_file))

        with open(manifest_file, "r", encoding="utf-8") as f:
            manifest = json.load(f)

        self.assertEqual(manifest.get("schema_version"), "1.0")
        self.assertEqual(manifest.get("name_for_model"), "X12_Healthcare_Parser")
        self.assertIn("raw EDI X12 healthcare transaction text", manifest.get("description_for_model", ""))
        self.assertIn("C-CDA XML", manifest.get("description_for_model", ""))

    def test_skill_manifest(self):
        skill_file = os.path.join(_PROJECT_ROOT, "x12_parser", "manifests", "skill-manifest.json")
        self.assertTrue(os.path.exists(skill_file))

        with open(skill_file, "r", encoding="utf-8") as f:
            skill = json.load(f)

        self.assertEqual(skill.get("schema_version"), "1.0")
        self.assertEqual(skill.get("name_for_model"), "X12_Healthcare_Parser")
        self.assertTrue(skill.get("ui_dashboard", {}).get("supported"))
        endpoints = skill.get("endpoints", [])
        self.assertGreaterEqual(len(endpoints), 1)
        self.assertEqual(endpoints[0]["path"], "/v1/parse/x12")
        self.assertEqual(endpoints[0]["method"], "POST")

    def test_server_dashboard_endpoint(self):
        url = f"{self.base_url}/dashboard"
        req = urllib.request.Request(url)
        with self.opener.open(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/html", resp.headers.get("Content-Type", ""))
            html_content = resp.read().decode("utf-8")
            self.assertIn("EDI X12", html_content)
            self.assertIn("Semantic Mapping Engine", html_content)

    def test_server_health_endpoint(self):
        url = f"{self.base_url}/v1/health"
        req = urllib.request.Request(url)
        with self.opener.open(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data.get("status"), "healthy")

    def test_server_parse_837_post(self):
        url = f"{self.base_url}/v1/parse/x12"
        raw_837 = read_sample("sample_837_claim.x12")
        payload = json.dumps({
            "raw_x12": raw_837,
            "context": "Automated Unit Test Submission"
        }).encode("utf-8")

        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"}
        )
        with self.opener.open(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data.get("request_context"), "Automated Unit Test Submission")
            groups = data.get("functional_groups", [])
            self.assertEqual(len(groups), 1)
            tx = groups[0]["transaction_sets"][0]["parsed_transaction"]
            self.assertEqual(tx["claims"][0]["claim_id"], "CLM-2026-98124")

    def test_server_parse_275_ccda_post(self):
        url = f"{self.base_url}/v1/parse/x12"
        raw_275 = read_sample("sample_275_ccda_response.x12")
        payload = json.dumps({"raw_x12": raw_275}).encode("utf-8")

        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"}
        )
        with self.opener.open(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            tx = data["functional_groups"][0]["transaction_sets"][0]["parsed_transaction"]
            self.assertEqual(tx["transaction_type"], "275")
            clin = tx.get("attached_clinical_data", {})
            self.assertEqual(clin.get("patient_demographics", {}).get("name", {}).get("family_name"), "Doe")

    def test_generate_dashboard_any_x12_file(self):
        from x12_parser import X12Parser
        for sample_name in [
            "sample_837_claim.x12",
            "sample_835_remittance.x12",
            "sample_277_request.x12",
            "sample_275_ccda_response.x12",
            "sample_271_response.x12",
            "sample_278_prior_auth.x12"
        ]:
            raw = read_sample(sample_name)
            html = X12Parser.generate_dashboard(raw, title=f"Test {sample_name}")
            self.assertIn("<!DOCTYPE html>", html)
            self.assertNotIn("cdn.tailwindcss.com", html)
            self.assertIn("CURRENT_DATA", html)
            self.assertIn('id="theme-btn-light"', html)
            self.assertIn('id="theme-btn-dark"', html)
            self.assertIn('id="theme-btn-system"', html)

    def test_design_md_compliance_and_root_dashboard(self):
        root_dashboard = os.path.join(_PROJECT_ROOT, "dashboard.html")
        self.assertTrue(os.path.exists(root_dashboard))

        with open(root_dashboard, "r", encoding="utf-8") as f:
            html = f.read()

        # Typography tokens: DM Sans, Instrument Serif, Geist Mono
        self.assertIn("DM Sans", html)
        self.assertIn("Instrument Serif", html)
        self.assertIn("Geist Mono", html)
        self.assertIn("tabular-nums", html)

        # Light and Dark Mode hex tokens (DESIGN.md Section 3)
        for token in [
            "#FAFAF9", "#FFFFFF", "#E7E5E4", "#1C1917", "#787774",
            "#0D0E11", "#16171D", "#292A30", "#ECE8E2", "#9A9895",
        ]:
            self.assertIn(token, html)

        # Segmented theme switcher attributes
        self.assertIn('data-theme-mode="light"', html)
        self.assertIn('data-theme-mode="dark"', html)
        self.assertIn('data-theme-mode="system"', html)
        self.assertIn('aria-label="Light Theme"', html)
        self.assertIn('aria-label="Dark Theme"', html)
        self.assertIn('aria-label="System Theme"', html)
        self.assertIn("prefers-color-scheme: dark", html)
        self.assertIn('"system_theme"', html)

        # Data Visualization Palette (DESIGN.md Section 5) & Components
        for viz_color in ["#0D9488", "#D97706", "#4F46E5", "#059669", "#E11D48"]:
            self.assertIn(viz_color, html)
        self.assertIn("Interactive Relationship Node Map", html)
        self.assertIn("Structural Data Diagram", html)
        self.assertIn("Software Projection Fallback", html)

    def _assert_icon_only_theme_switcher(self, html: str, label: str) -> None:
        parser = _ThemeSwitcherParser()
        parser.feed(html)
        parser.close()
        self.assertTrue(parser.found_switcher, f"Missing .theme-switcher in {label}")
        self.assertEqual(len(parser.buttons), 3, f"Expected 3 theme buttons in {label}")
        self.assertEqual(parser.outside_text, [], f"Unexpected text in .theme-switcher in {label}")

        seen_modes = []
        for btn in parser.buttons:
            attrs = btn["attrs"]
            mode = attrs.get("data-theme-mode")
            self.assertIsNotNone(mode, f"Missing data-theme-mode in {label}")
            seen_modes.append(mode)
            self.assertTrue(attrs.get("title"), f"Missing title on {mode} button in {label}")
            self.assertTrue(attrs.get("aria-label"), f"Missing aria-label on {mode} button in {label}")
            self.assertIn(attrs.get("aria-pressed"), ("true", "false"), f"Invalid aria-pressed on {mode} button in {label}")
            self.assertTrue(btn["has_svg"], f"Theme button {mode} missing inline SVG in {label}")
            self.assertEqual(btn["text"], [], f"Theme button {mode} has visible text {btn['text']!r} in {label}")

        self.assertEqual(seen_modes, ["light", "dark", "system"])
        self.assertIn("prefers-color-scheme: dark", html)
        self.assertRegex(html, r"try\s*\{\s*localStorage\.setItem\(")

    def test_icon_only_theme_selector_all_dashboards(self):
        from x12_parser import X12Parser

        dashboard_rel_paths = [
            "dashboard.html",
            "docs/x12_mapping_dashboard.html",
            "x12_parser/ui/x12_mapping_dashboard.html",
            "docs/dashboard_837_claim.html",
            "docs/dashboard_835_remittance.html",
            "docs/dashboard_277_request.html",
            "docs/dashboard_275_ccda.html",
            "docs/dashboard_271_eligibility.html",
            "docs/dashboard_278_prior_auth.html",
        ]

        with self.subTest(dashboard="generated_live"):
            live_html = X12Parser.generate_dashboard(read_sample("sample_837_claim.x12"))
            self._assert_icon_only_theme_switcher(live_html, "generated_live")

        for rel_path in dashboard_rel_paths:
            with self.subTest(dashboard=rel_path):
                full_path = os.path.join(_PROJECT_ROOT, rel_path)
                self.assertTrue(os.path.exists(full_path), f"Missing dashboard: {rel_path}")
                with open(full_path, "r", encoding="utf-8") as f:
                    self._assert_icon_only_theme_switcher(f.read(), rel_path)

    def test_server_sse_events_endpoint(self):
        url = f"{self.base_url}/v1/events?once=1"
        req = urllib.request.Request(url)
        with self.opener.open(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
            payload = resp.read().decode("utf-8")
            self.assertIn("event: status", payload)
            self.assertIn("connected", payload)

    def test_server_parse_and_build_html_dashboard(self):
        url = f"{self.base_url}/v1/parse/x12"
        raw_835 = read_sample("sample_835_remittance.x12")
        payload = json.dumps({"raw_x12": raw_835, "format": "html"}).encode("utf-8")

        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"}
        )
        with self.opener.open(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/html", resp.headers.get("Content-Type", ""))
            html_out = resp.read().decode("utf-8")
            self.assertIn("835", html_out)
            self.assertIn("Payment Total", html_out)

    def test_visual_dashboard_elements_in_dashboard(self):
        from x12_parser import X12Parser
        raw_837 = read_sample("sample_837_claim.x12")
        html = X12Parser.generate_dashboard(raw_837, title="Test 837 Visual Dashboard")
        self.assertIn("Interactive X12 &amp; JSON Explorer", html)
        self.assertIn("segmentListContainer", html)
        self.assertIn("activeJsonSubtreeDisplay", html)
        self.assertIn("activeSegElementsTable", html)
        self.assertIn("Raw X12 File", html)
        self.assertIn("Structured JSON", html)
        self.assertIn("Field Mapping Spec", html)
        self.assertIn("SEGMENT_KB", html)

    def test_skill_visual_dashboard_references_and_scripts(self):
        guide_file = os.path.join(_PROJECT_ROOT, "skills", "x12-healthcare-parser", "references", "visual_dashboard_guide.md")
        specs_file = os.path.join(_PROJECT_ROOT, "skills", "x12-healthcare-parser", "references", "x12_json_mapping_specs.md")
        script_file = os.path.join(_PROJECT_ROOT, "skills", "x12-healthcare-parser", "scripts", "generate_visual_dashboard.py")
        example_file = os.path.join(_PROJECT_ROOT, "skills", "x12-healthcare-parser", "examples", "parse_and_visualize_example.py")

        self.assertTrue(os.path.exists(guide_file))
        self.assertTrue(os.path.exists(specs_file))
        self.assertTrue(os.path.exists(script_file))
        self.assertTrue(os.path.exists(example_file))

    def test_server_parse_include_telemetry_and_dynamic_renderers(self):
        url = f"{self.base_url}/v1/parse/x12?include_telemetry=1"
        raw_270 = read_sample("sample_270_inquiry.x12")
        payload = json.dumps({
            "raw_x12": raw_270,
            "source_path": "uploaded/custom_270_inquiry.x12",
        }).encode("utf-8")

        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with self.opener.open(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            record = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(str(record.get("id", "")).startswith("sse_"))
            self.assertEqual(record["meta"]["tx_type"], "270")
            self.assertEqual(record["meta"]["filename"], "custom_270_inquiry.x12")
            self.assertEqual(record["meta"]["source_path"], "uploaded/custom_270_inquiry.x12")
            self.assertIn("parsed_data", record)
            self.assertEqual(record["raw_x12"], raw_270)

        with open(os.path.join(_PROJECT_ROOT, "dashboard.html"), "r", encoding="utf-8") as f:
            html = f.read()
        for symbol in [
            "buildActiveStreamChartSpec",
            "autoSelect3dModelForDataset",
            "renderMappingSpec",
            "parseEmbeddedCcdaXmlClient",
            "include_telemetry=1",
        ]:
            self.assertIn(symbol, html)

    def test_http_boundary_validation_and_error_schema(self):
        # 1. Malformed Content-Length values: non-numeric, negative, oversized
        for cl_val, expected_status in [("abc", 400), ("-1", 400), (str(MAX_BODY_BYTES + 1), 413)]:
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
                raw_req = (
                    f"POST /v1/parse/x12 HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{self.port}\r\n"
                    f"Content-Length: {cl_val}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("ascii")
                sock.sendall(raw_req)
                raw_resp = b""
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    raw_resp += chunk
            head, _, body = raw_resp.partition(b"\r\n\r\n")
            self.assertIn(f" {expected_status} ".encode("ascii"), head)
            err = json.loads(body.decode("utf-8"))
            self.assertEqual(err.get("status_code"), expected_status)
            self.assertIn("error", err)
            self.assertIn("details", err)

        # 2. Non-string raw_x12 must return 400, not crash
        req_bad_type = urllib.request.Request(
            f"{self.base_url}/v1/parse/x12",
            data=json.dumps({"raw_x12": 12345}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.opener.open(req_bad_type, timeout=5)
        self.assertEqual(ctx.exception.code, 400)
        err_body = json.loads(ctx.exception.read().decode("utf-8"))
        self.assertIn("details", err_body)

        # 3. Case-insensitive Content-Type and exact query parameter parsing
        raw_270 = read_sample("sample_270_inquiry.x12")
        req_ci = urllib.request.Request(
            f"{self.base_url}/v1/parse/x12?format=html_foo",
            data=json.dumps({"raw_x12": raw_270}).encode("utf-8"),
            headers={"Content-Type": "Application/JSON"},
        )
        with self.opener.open(req_ci, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("application/json", resp.headers.get("Content-Type", ""))
            parsed = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(parsed["summary"]["total_transaction_sets_count"], 1)

        # 4. Non-X12 text must fail closed with 400
        req_garbage = urllib.request.Request(
            f"{self.base_url}/v1/parse/x12",
            data=b"NOT AN X12 FILE",
            headers={"Content-Type": "text/plain"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.opener.open(req_garbage, timeout=5)
        self.assertEqual(ctx.exception.code, 400)

    def test_proxy_env_isolation_and_live_sse_streaming(self):
        # Ambient broken HTTP_PROXY must not affect proxy-free loopback opener
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9"}):
            with self.opener.open(f"{self.base_url}/v1/health", timeout=5) as resp:
                self.assertEqual(resp.status, 200)

        # Verify live multi-threaded SSE streaming (without ?once=1)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/v1/events")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            # Read initial connected event
            first_lines = b""
            while b"\n\n" not in first_lines:
                first_lines += resp.readline()
            self.assertIn(b"event: status", first_lines)

            # Concurrently POST a transaction and receive broadcast event
            raw_270 = read_sample("sample_270_inquiry.x12")
            req = urllib.request.Request(
                f"{self.base_url}/v1/parse/x12",
                data=json.dumps({"raw_x12": raw_270}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with self.opener.open(req, timeout=5) as post_resp:
                self.assertEqual(post_resp.status, 200)

            update_lines = b""
            while b"\n\n" not in update_lines:
                update_lines += resp.readline()
            self.assertIn(b"event: parse_update", update_lines)
        finally:
            conn.close()

    def test_dashboard_xss_escaping_telemetry_and_field_parity(self):
        from x12_parser import X12Parser

        # 1. XSS escaping on title, GS08 badge, and single-pass placeholder safety
        malicious_x12 = (
            "ISA*00*          *00*          *ZZ*SENDER         *ZZ*RECEIVER       *260814*1200*^*00501*000000001*0*P*:~"
            'GS*HC*SENDER*RECEIVER*20260814*1200*1*X*<img src=x onerror=alert(1)>~'
            "ST*837*0001*005010X222A1~"
            "NM1*IL*1*O'BRIEN');alert(2);//*JOHN~"
            "SE*3*0001~GE*1*1~IEA*1*000000001~"
        )
        html = X12Parser.generate_dashboard(
            malicious_x12,
            title='<script>alert("title")</script> __TX_BADGE__',
        )
        self.assertNotIn('<script>alert("title")</script>', html)
        self.assertNotIn("<img src=x onerror=alert(1)>", html)
        self.assertIn("&lt;script&gt;alert(&quot;title&quot;)&lt;/script&gt; __TX_BADGE__", html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)
        self.assertIn(".replace(/'/g, '&#39;')", html)
        self.assertIn("data-seg-id=", html)
        self.assertNotIn("findN1SegmentEntity(parsedTx,", html)
        self.assertIn("sv.line_charge_amount", html)
        self.assertIn("v.measurement_name", html)
        self.assertIn("formatDocumentId(", html)
        self.assertIn("parsedTx.attachment_metadata", html)

        # 2. 277 pended exposure uses actual submitted_charges, not fabricated $1,500
        x12_277 = (
            "ST*277*0001~NM1*IL*1*DOE*JOHN~TRN*1*C1~"
            "STC*R4:294:PR*20260814*A4*4250.00*0.00~PWK*09*EL***AC*ATT1~SE*6*0001~"
        )
        meta_277 = compute_dataset_telemetry(X12Parser.parse(x12_277), raw_x12=x12_277)
        self.assertEqual(meta_277["financials"]["pended_exposure"], 4250.0)

        # 3. 275 corrupt XML reports ERROR (not PASS) and severe allergy uses actual RxNorm code
        x12_275_bad = "ST*275*0001~BDS*XML*25*<ClinicalDocument><broken~SE*3*0001~"
        meta_275_bad = compute_dataset_telemetry(X12Parser.parse(x12_275_bad), raw_x12=x12_275_bad)
        self.assertEqual(meta_275_bad["validation_status"], "ERROR")
        ccda_rule = [v for v in meta_275_bad["validations"] if v["rule_id"] == "HL7-CCDA-21"][0]
        self.assertEqual(ccda_rule["status"], "ERROR")

        sulfa_xml = (
            '<?xml version="1.0"?><ClinicalDocument xmlns="urn:hl7-org:v3"><component><structuredBody>'
            '<component><section><code code="48765-2"/><entry><act><statusCode code="active"/>'
            '<entryRelationship><observation><participant><participantRole><playingEntity>'
            '<code code="10180" codeSystemName="RxNorm" displayName="Sulfamethoxazole"/>'
            '</playingEntity></participantRole></participant><entryRelationship><observation>'
            '<value displayName="Severe"/></observation></entryRelationship></observation>'
            '</entryRelationship></act></entry></section></component></structuredBody></component></ClinicalDocument>'
        )
        x12_275_sulfa = f"ST*275*0001~BDS*XML*{len(sulfa_xml)}*{sulfa_xml}~SE*3*0001~"
        meta_sulfa = compute_dataset_telemetry(X12Parser.parse(x12_275_sulfa), raw_x12=x12_275_sulfa)
        alg_rule = [v for v in meta_sulfa["validations"] if v["rule_id"] == "CLIN-ALG-SEV"][0]
        self.assertEqual(alg_rule["scope"], "RxNorm 10180")
        self.assertIn("Sulfamethoxazole", alg_rule["check"])

        # 4. 270 with zero EQ segments reports 0 / WARN (not fabricated 1 / PASS)
        x12_270_empty = "ST*270*0001~BHT*0022*13*REF1*20260814*1200~SE*3*0001~"
        meta_270 = compute_dataset_telemetry(X12Parser.parse(x12_270_empty), raw_x12=x12_270_empty)
        eq_rule = [v for v in meta_270["validations"] if v["rule_id"] == "ELIG-270-EQ"][0]
        self.assertEqual(eq_rule["observed"], "0 Service Inquiry")
        self.assertEqual(eq_rule["status"], "WARN")

        # 5. Neutral GTK_THEME falls through to COLORFGBG dark detection
        with mock.patch.dict(os.environ, {"GTK_THEME": "Adwaita", "COLORFGBG": "15;0"}, clear=False):
            self.assertEqual(detect_host_system_theme(refresh=True), "dark")

    def test_packaging_subpackages_cli_and_skill_links(self):
        from setuptools import find_packages

        pkgs = find_packages(where=_PROJECT_ROOT, include=["x12_parser", "x12_parser.*"])
        self.assertIn("x12_parser.api", pkgs)
        self.assertIn("x12_parser.ui", pkgs)
        self.assertIn("x12_parser.manifests", pkgs)

        # Port validation helper rejects invalid ports cleanly
        self.assertEqual(_parse_port("8080"), 8080)
        with self.assertRaises(Exception):
            _parse_port("not-a-port")
        with self.assertRaises(Exception):
            _parse_port("70000")

        # CLI creates missing parent dirs for -o and rejects directory inputs cleanly
        with tempfile.TemporaryDirectory() as tmpdir:
            out_json = os.path.join(tmpdir, "nested", "out.json")
            res = subprocess.run(
                [sys.executable, "-m", "x12_parser.cli", os.path.join(_PROJECT_ROOT, "sample_data", "sample_270_inquiry.x12"), "-o", out_json, "--compact"],
                cwd=_PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(os.path.isfile(out_json))
            with open(out_json, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertNotIn("\n  ", content)

            res_dir = subprocess.run(
                [sys.executable, "-m", "x12_parser.cli", tmpdir],
                cwd=_PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(res_dir.returncode, 0)
            self.assertIn("not a regular file", res_dir.stderr)

        # Every relative Markdown link in SKILL.md resolves to an existing file
        skill_dir = os.path.join(_PROJECT_ROOT, "skills", "x12-healthcare-parser")
        with open(os.path.join(skill_dir, "SKILL.md"), "r", encoding="utf-8") as f:
            skill_md = f.read()
        links = re.findall(r"\[[^\]]+\]\(([^)]+)\)", skill_md)
        self.assertGreaterEqual(len(links), 5)
        for rel in links:
            self.assertTrue(os.path.exists(os.path.join(skill_dir, rel)), f"Broken SKILL.md link: {rel}")

    def test_http_partial_body_format_overrides_sse_isolation_and_atomic_write(self):
        raw_270 = read_sample("sample_270_inquiry.x12")

        # 1. Explicit ?format=json and JSON {"format": "json"} override Accept: text/html
        req_q = urllib.request.Request(
            f"{self.base_url}/v1/parse/x12?format=json",
            data=raw_270.encode("utf-8"),
            headers={"Content-Type": "text/plain", "Accept": "text/html"},
        )
        with self.opener.open(req_q, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("application/json", resp.headers.get("Content-Type", ""))
            self.assertIsNotNone(resp.headers.get("Content-Length"))

        req_body_fmt = urllib.request.Request(
            f"{self.base_url}/v1/parse/x12",
            data=json.dumps({"raw_x12": raw_270, "format": "json"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "text/html"},
        )
        with self.opener.open(req_body_fmt, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("application/json", resp.headers.get("Content-Type", ""))

        # 2. Invalid field types for source_path / format / dashboard fail closed with 400
        for bad_payload in (
            {"raw_x12": raw_270, "source_path": 123},
            {"raw_x12": raw_270, "format": ["html"]},
            {"raw_x12": raw_270, "dashboard": "yes"},
        ):
            req = urllib.request.Request(
                f"{self.base_url}/v1/parse/x12",
                data=json.dumps(bad_payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.opener.open(req, timeout=5)
            self.assertEqual(ctx.exception.code, 400)

        # 3. Truncated body (fewer bytes than Content-Length) returns 400
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            raw_req = (
                f"POST /v1/parse/x12 HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.port}\r\n"
                f"Content-Type: text/plain\r\n"
                f"Content-Length: 500\r\n"
                f"Connection: close\r\n\r\n"
                f"ST*270*0001~"
            ).encode("ascii")
            sock.sendall(raw_req)
            sock.shutdown(socket.SHUT_WR)
            raw_resp = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                raw_resp += chunk
        self.assertIn(b" 400 ", raw_resp.partition(b"\r\n\r\n")[0])

        # 4. Conflicting positional port and --port fail closed
        with self.assertRaises(SystemExit) as ctx_exit:
            server_main(["8001", "--port", "8002"])
        self.assertEqual(ctx_exit.exception.code, 2)

        # 5. Per-server SSE isolation: shutting down server2 does not kill server1's SSE client
        server2 = X12HTTPServer(("127.0.0.1", 0), X12APIRequestHandler)
        t2 = threading.Thread(target=server2.serve_forever, daemon=True)
        t2.start()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/v1/events")
            resp = conn.getresponse()
            first = b""
            while b"\n\n" not in first:
                first += resp.readline()
            self.assertIn(b"event: status", first)
            server2.shutdown()
            server2.server_close()
            t2.join(timeout=5)
            req = urllib.request.Request(
                f"{self.base_url}/v1/parse/x12",
                data=json.dumps({"raw_x12": raw_270}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with self.opener.open(req, timeout=5) as post_resp:
                self.assertEqual(post_resp.status, 200)
            update = b""
            while b"\n\n" not in update:
                update += resp.readline()
            self.assertIn(b"event: parse_update", update)
        finally:
            conn.close()

        # 6. Atomic save_html_dashboard leaves no stray temp files
        with tempfile.TemporaryDirectory() as tmpdir:
            out_html = os.path.join(tmpdir, "atomic_dash.html")
            save_html_dashboard(None, out_html)
            self.assertEqual(os.listdir(tmpdir), ["atomic_dash.html"])

        # 7. Sample cache is not poisoned when a transient parse error occurs
        prev_key = dashboard_generator._SAMPLE_CACHE_KEY
        prev_data = list(dashboard_generator._SAMPLE_CACHE_DATA)
        prev_json = list(dashboard_generator._SAMPLE_CACHE_JSON)
        try:
            dashboard_generator._SAMPLE_CACHE_KEY = None
            with mock.patch("x12_parser.engine.base_parser.X12Parser.parse", side_effect=RuntimeError("transient")):
                ds, _ = dashboard_generator._load_workspace_sample_datasets_with_json()
                self.assertEqual(ds, [])
                self.assertIsNone(dashboard_generator._SAMPLE_CACHE_KEY)
            ds_ok, _ = dashboard_generator._load_workspace_sample_datasets_with_json()
            self.assertGreaterEqual(len(ds_ok), 7)
        finally:
            dashboard_generator._SAMPLE_CACHE_KEY = prev_key
            dashboard_generator._SAMPLE_CACHE_DATA = prev_data
            dashboard_generator._SAMPLE_CACHE_JSON = prev_json


if __name__ == "__main__":
    unittest.main()

