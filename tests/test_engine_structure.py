"""
Structure Tests for X12 Parser.
Validates ISA/GS/ST/SE/GE/IEA envelopes, custom delimiters, and segment tokenization.
"""

import json
import unittest
from x12_parser.engine.tokenizer import X12Tokenizer, X12Delimiters
from x12_parser.engine.base_parser import X12Parser
from sample_data import read_sample


class TestEngineStructure(unittest.TestCase):

    def test_delimiter_detection_standard(self):
        raw = read_sample("sample_837_claim.x12")
        delims = X12Tokenizer.detect_delimiters(raw)
        self.assertEqual(delims.element_separator, "*")
        self.assertEqual(delims.component_separator, ":")
        self.assertEqual(delims.segment_terminator, "~")
        self.assertEqual(delims.repetition_separator, "^")

    def test_custom_delimiters(self):
        custom_x12 = (
            "ISA|00|          |00|          |ZZ|SENDER         |ZZ|RECEIVER       |260814|1200|!|00501|000000001|0|P|>#"
            "GS|HC|SENDER|RECEIVER|20260814|1200|1|X|005010X222A1#"
            "ST|837|0001|005010X222A1#"
            "BHT|0019|00|REF123|20260814|1200|CH#"
            "SE|4|0001#"
            "GE|1|1#"
            "IEA|1|000000001#"
        )
        delims = X12Tokenizer.detect_delimiters(custom_x12)
        self.assertEqual(delims.element_separator, "|")
        self.assertEqual(delims.component_separator, ">")
        self.assertEqual(delims.segment_terminator, "#")
        self.assertEqual(delims.repetition_separator, "!")

        parsed = X12Parser.parse(custom_x12)
        self.assertEqual(parsed["summary"]["total_transaction_sets_count"], 1)
        tx = parsed["functional_groups"][0]["transaction_sets"][0]
        self.assertEqual(tx["transaction_type"], "837")
        self.assertEqual(tx["transaction_set_control_number"], "0001")

    def test_envelope_hierarchy(self):
        raw = read_sample("sample_837_claim.x12")
        parsed = X12Parser.parse(raw)

        # Interchange Header (ISA)
        isa = parsed.get("interchange_header", {})
        self.assertEqual(isa.get("segment_id"), "ISA")
        self.assertEqual(isa.get("fields", {}).get("interchange_control_number"), "000000001")

        # Functional Group (GS)
        groups = parsed.get("functional_groups", [])
        self.assertEqual(len(groups), 1)
        gs = groups[0].get("functional_group_header", {})
        self.assertEqual(gs.get("segment_id"), "GS")
        self.assertEqual(groups[0].get("functional_identifier_code"), "HC")
        self.assertEqual(groups[0].get("version"), "005010X222A1")

        # Transaction Set (ST)
        txs = groups[0].get("transaction_sets", [])
        self.assertEqual(len(txs), 1)
        st = txs[0].get("transaction_header", {})
        self.assertEqual(st.get("segment_id"), "ST")
        self.assertEqual(txs[0].get("transaction_type"), "837")

        # Interchange Trailer (IEA) & Functional Group Trailer (GE)
        ge = groups[0].get("functional_group_trailer", {})
        self.assertEqual(ge.get("segment_id"), "GE")
        iea = parsed.get("interchange_trailer", {})
        self.assertEqual(iea.get("segment_id"), "IEA")

    def test_summary_counts(self):
        raw = read_sample("sample_835_remittance.x12")
        parsed = X12Parser.parse(raw)
        summary = parsed.get("summary", {})
        self.assertEqual(summary.get("total_functional_groups_count"), 1)
        self.assertEqual(summary.get("total_transaction_sets_count"), 1)
        self.assertGreater(summary.get("total_segments_count"), 15)

    def test_all_samples_strict_json_serializable_and_se01_parity(self):
        samples = [
            "sample_837_claim.x12",
            "sample_835_remittance.x12",
            "sample_277_request.x12",
            "sample_275_ccda_response.x12",
            "sample_271_response.x12",
            "sample_270_inquiry.x12",
            "sample_278_prior_auth.x12",
        ]
        for name in samples:
            parsed = X12Parser.parse(read_sample(name))
            # Must serialize cleanly WITHOUT default=str (catches raw ParsedSegment leaks)
            serialized = json.dumps(parsed)
            self.assertNotIn("ParsedSegment object at", serialized)
            tx = parsed["functional_groups"][0]["transaction_sets"][0]
            se_count = int(tx["transaction_trailer"]["fields"]["number_of_included_segments"])
            self.assertEqual(se_count, len(tx["segments"]), f"SE01 mismatch in {name}")

    def test_cyclic_hl_loops_do_not_vanish_or_fail_json_dumps(self):
        cyclic_x12 = (
            "ISA*00*          *00*          *ZZ*SENDER         *ZZ*RECEIVER       *260814*1200*^*00501*000000001*0*P*:~"
            "GS*HC*SENDER*RECEIVER*20260814*1200*1*X*005010X222A1~"
            "ST*837*0001*005010X222A1~"
            "HL*1*2*20*1~"
            "NM1*85*2*PROVIDER A~"
            "HL*2*1*22*1~"
            "NM1*IL*1*DOE*JOHN~"
            "HL*3*3*22*0~"
            "NM1*IL*1*SELF*LOOP~"
            "SE*8*0001~GE*1*1~IEA*1*000000001~"
        )
        parsed = X12Parser.parse(cyclic_x12)
        serialized = json.dumps(parsed)
        self.assertIn("PROVIDER A", serialized)
        loops = parsed["functional_groups"][0]["transaction_sets"][0]["hierarchical_loops"]["hierarchical_loops"]
        self.assertGreaterEqual(len(loops), 2)

        def collect_ids(nodes):
            ids = []
            for n in nodes:
                ids.append(n["hl_id"])
                ids.extend(collect_ids(n.get("child_hls", [])))
            return ids

        self.assertEqual(set(collect_ids(loops)), {"1", "2", "3"})

    def test_detect_delimiters_short_isa_bom_and_lf_blank_line(self):
        # 3-char ISA must not raise IndexError
        delims_short = X12Tokenizer.detect_delimiters("ISA")
        self.assertEqual(delims_short.element_separator, "*")
        self.assertEqual(delims_short.segment_terminator, "~")

        # UTF-8 BOM stripped cleanly
        bom_x12 = "\ufeff" + read_sample("sample_270_inquiry.x12")
        parsed_bom = X12Parser.parse(bom_x12)
        self.assertEqual(parsed_bom["interchange_header"]["segment_id"], "ISA")
        self.assertEqual(parsed_bom["summary"]["total_transaction_sets_count"], 1)

        # LF terminator followed by blank line must stay "\n", not "\n\n"
        lf_x12 = (
            "ISA*00*          *00*          *ZZ*SENDER         *ZZ*RECEIVER       *260814*1200*^*00501*000000001*0*P*:\n"
            "\n"
            "GS*HS*SENDER*RECEIVER*20260814*1200*1*X*005010X279A1\n"
            "ST*270*0001*005010X279A1\n"
            "EQ*30\n"
            "SE*3*0001\n"
            "GE*1*1\n"
            "IEA*1*000000001\n"
        )
        delims_lf = X12Tokenizer.detect_delimiters(lf_x12)
        self.assertEqual(delims_lf.segment_terminator, "\n")
        parsed_lf = X12Parser.parse(lf_x12)
        self.assertEqual(parsed_lf["summary"]["total_transaction_sets_count"], 1)

    def test_multibyte_utf8_bds_byte_length_does_not_swallow_se(self):
        xml = '<?xml version="1.0" encoding="UTF-8"?><ClinicalDocument><title>37.5°C — 50μg</title></ClinicalDocument>'
        byte_len = len(xml.encode("utf-8"))
        self.assertGreater(byte_len, len(xml))
        x12 = (
            "ISA*00*          *00*          *ZZ*SENDER         *ZZ*RECEIVER       *260814*1200*^*00501*000000001*0*P*:~"
            "GS*PI*SENDER*RECEIVER*20260814*1200*1*X*005010X210~"
            "ST*275*0001*005010X210~"
            f"BDS*XML*{byte_len}*{xml}~"
            "SE*3*0001~GE*1*1~IEA*1*000000001~"
        )
        parsed = X12Parser.parse(x12)
        tx = parsed["functional_groups"][0]["transaction_sets"][0]
        self.assertEqual(tx["transaction_trailer"]["segment_id"], "SE")
        clin = tx["parsed_transaction"]["attached_clinical_data"]
        self.assertNotIn("error", clin)
        self.assertEqual(clin["document_metadata"]["title"], "37.5°C — 50μg")

    def test_unclosed_st_and_isolated_group_count(self):
        x12 = (
            "ST*270*0001~EQ*30~"
            "ST*270*0002~EQ*98~SE*3*0002~"
        )
        parsed = X12Parser.parse(x12)
        self.assertEqual(parsed["summary"]["total_functional_groups_count"], len(parsed["functional_groups"]))
        self.assertEqual(parsed["summary"]["total_functional_groups_count"], 1)
        self.assertEqual(parsed["summary"]["total_transaction_sets_count"], 2)
        txs = parsed["functional_groups"][0]["transaction_sets"]
        self.assertEqual(txs[0]["parsed_transaction"]["inquiries"][0]["service_type_code"], "30")
        self.assertEqual(txs[1]["parsed_transaction"]["inquiries"][0]["service_type_code"], "98")

    def test_isa16_scalar_and_unescaped_colon_in_scalar_keys(self):
        # ISA16 component separator must remain scalar ":" rather than splitting itself into a composite dict
        parsed_837 = X12Parser.parse(read_sample("sample_837_claim.x12"))
        self.assertEqual(parsed_837["interchange_header"]["fields"]["component_element_separator"], ":")

        # Unescaped ':' inside scalar lookup keys (ST01, NM101, DTP01, N101, HCR01) must never crash
        for raw in (
            "ST*837:1*0001~NM1*85:X*2*CLINIC~DTP*472:1*D8*20260810~SE*4*0001~",
            "ST*837*0001~HL*1**20:A*1~NM1*85:1*2*CLINIC~CLM*C1*100~DTP*472:A*D8*20260810~PWK*09:1*EL:1~SE*7*0001~",
            "ST*835*0001~N1*PR:1*PAYER~CLP*C1*1:A*100*80*20~NM1*QC:1*1*DOE*J~CAS*CO:1*45:1*20~SE*6*0001~",
            "ST*278*0001~HL*1**20:1*1~NM1*PR:1*2*PAYER~UM*SC*I*1~HCR*A1:1*AUTH1~SE*6*0001~",
            "ST*275*0001~NM1*41:1*2*SUBMITTER~CAT*TI*09:1*CTRL~SE*4*0001~",
        ):
            parsed = X12Parser.parse(raw)
            json.dumps(parsed, allow_nan=False)

    def test_truncated_bds_bin_and_lf_segment_line_numbers(self):
        # Truncated BDS/BIN without payload delimiter must stop at '~' and preserve SE
        x12_bds = "ST*275*0001~BDS*XML~SE*3*0001~"
        tx_bds = X12Parser.parse(x12_bds)["functional_groups"][0]["transaction_sets"][0]
        self.assertEqual(tx_bds["transaction_trailer"]["segment_id"], "SE")

        x12_bin = "ST*275*0001~BIN*100~SE*3*0001~"
        tx_bin = X12Parser.parse(x12_bin)["functional_groups"][0]["transaction_sets"][0]
        self.assertEqual(tx_bin["transaction_trailer"]["segment_id"], "SE")

        # LF-terminated segments must track incrementing line numbers
        lf_x12 = (
            "ISA*00*          *00*          *ZZ*SENDER         *ZZ*RECEIVER       *260814*1200*^*00501*000000001*0*P*:\n"
            "GS*HS*SENDER*RECEIVER*20260814*1200*1*X*005010X279A1\n"
            "ST*270*0001*005010X279A1\n"
            "EQ*30\n"
            "SE*3*0001\n"
            "GE*1*1\n"
            "IEA*1*000000001\n"
        )
        segs = X12Tokenizer(lf_x12).tokenize()
        self.assertEqual([s.line_number for s in segs], [1, 2, 3, 4, 5, 6, 7])


if __name__ == "__main__":
    unittest.main()
