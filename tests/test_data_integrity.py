"""
Data Integrity Tests for 837, 835, 270, 271, and 278 Transactions.
Verifies exact semantic field mappings, financial amounts, and code resolutions.
"""

import json
import unittest
from x12_parser.engine.base_parser import X12Parser
from sample_data import read_sample


class TestDataIntegrity(unittest.TestCase):

    def test_837_claim_data_integrity(self):
        raw = read_sample("sample_837_claim.x12")
        parsed = X12Parser.parse(raw)
        tx = parsed["functional_groups"][0]["transaction_sets"][0]["parsed_transaction"]

        # Submitter & Receiver
        self.assertEqual(tx["submitter"]["name_last_or_organization"], "ACME BILLING SERVICES")
        self.assertEqual(tx["receiver"]["name_last_or_organization"], "BLUE HORIZON HEALTH PLAN")

        # Billing Provider
        self.assertEqual(tx["billing_provider"]["name_last_or_organization"], "METROPOLITAN MEDICAL CENTER")
        self.assertEqual(tx["billing_provider"]["identification_code"], "1234567890")
        self.assertEqual(tx["billing_provider"]["address"]["address_line_1"], "100 HEALTHCARE BLVD")
        self.assertEqual(tx["billing_provider"]["geographic_location"]["city"], "METROPOLIS")
        self.assertEqual(tx["billing_provider"]["geographic_location"]["state"], "NY")

        # Subscriber
        self.assertEqual(tx["subscriber"]["name_last_or_organization"], "DOE")
        self.assertEqual(tx["subscriber"]["name_first"], "JOHN")
        self.assertEqual(tx["subscriber"]["identification_code"], "W1234567890")
        self.assertEqual(tx["subscriber"]["demographics"]["date_of_birth"], "19750412")
        self.assertEqual(tx["subscriber"]["demographics"]["gender"], "M")

        # Claim Details
        claims = tx["claims"]
        self.assertEqual(len(claims), 1)
        c = claims[0]
        self.assertEqual(c["claim_id"], "CLM-2026-98124")
        self.assertEqual(c["total_claim_charge_amount"], 1500.00)
        self.assertEqual(c["dates"]["service_date"], "20260810")

        # Diagnoses
        self.assertEqual(len(c["diagnoses"]), 2)
        self.assertEqual(c["diagnoses"][0]["code"], "I10")
        self.assertEqual(c["diagnoses"][1]["code"], "R07.9")

        # Service Lines
        lines = c["service_lines"]
        self.assertEqual(len(lines), 2)
        # Line 1: 99214 with modifier 25
        self.assertEqual(lines[0]["procedure"]["code"], "99214")
        self.assertEqual(lines[0]["procedure"]["modifiers"], ["25"])
        self.assertEqual(lines[0]["charge_amount"], 250.00)
        # Line 2: 93000
        self.assertEqual(lines[1]["procedure"]["code"], "93000")
        self.assertEqual(lines[1]["charge_amount"], 1250.00)

    def test_835_remittance_integrity(self):
        raw = read_sample("sample_835_remittance.x12")
        parsed = X12Parser.parse(raw)
        tx = parsed["functional_groups"][0]["transaction_sets"][0]["parsed_transaction"]

        # Financial info
        fin = tx["financial_information"]
        self.assertEqual(fin["total_payment_amount"], 950.00)
        self.assertEqual(fin["payment_method"], "ACH")
        self.assertEqual(fin["payment_effective_date"], "20260814")

        # Reassociation Trace
        self.assertEqual(tx["reassociation_trace"]["check_or_eft_trace_number"], "CHK78912345")

        # N1 Payer and Payee (and N3/N4 addresses)
        self.assertEqual(tx["payer"]["name"], "BLUE HORIZON HEALTH PLAN")
        self.assertEqual(tx["payer"]["identification_code"], "BH999")
        self.assertEqual(tx["payer"]["address"]["address_line_1"], "500 INSURANCE WAY")
        self.assertEqual(tx["payer"]["geographic_location"]["city"], "NEW YORK")
        self.assertEqual(tx["payee"]["name"], "METROPOLITAN MEDICAL CENTER")
        self.assertEqual(tx["payee"]["identification_code"], "1234567890")
        self.assertEqual(tx["payee"]["address"]["address_line_1"], "100 HEALTHCARE BLVD")
        self.assertEqual(tx["payee"]["geographic_location"]["state"], "NY")

        # Claim payment CLP
        claims = tx["claims"]
        self.assertEqual(len(claims), 1)
        c = claims[0]
        self.assertEqual(c["patient_control_number"], "CLM-2026-98124")
        self.assertEqual(c["total_claim_charge_amount"], 1500.00)
        self.assertEqual(c["claim_payment_amount"], 950.00)
        self.assertEqual(c["patient_responsibility_amount"], 100.00)
        self.assertEqual(c["claim_status_code"], "1")
        self.assertEqual(c["claim_status_description"], "Processed as Primary")

        # Claim Adjustments (CO:45, CO:96, PR:1, PR:2)
        adjs = c["adjustments"]
        self.assertGreater(len(adjs), 0)
        adj_map = {(a["group_code"], a["reason_code"]): a["adjustment_amount"] for a in adjs}
        self.assertEqual(adj_map.get(("CO", "45")), 350.00)
        self.assertEqual(adj_map.get(("CO", "96")), 100.00)
        self.assertEqual(adj_map.get(("PR", "1")), 50.00)
        self.assertEqual(adj_map.get(("PR", "2")), 50.00)

        # Service Lines
        lines = c["service_lines"]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["procedure"]["code"], "99214")
        self.assertEqual(lines[0]["line_charge_amount"], 250.00)
        self.assertEqual(lines[0]["line_payment_amount"], 200.00)

        self.assertEqual(lines[1]["procedure"]["code"], "93000")
        self.assertEqual(lines[1]["line_charge_amount"], 1250.00)
        self.assertEqual(lines[1]["line_payment_amount"], 750.00)

    def test_271_eligibility_integrity(self):
        raw = read_sample("sample_271_response.x12")
        parsed = X12Parser.parse(raw)
        tx = parsed["functional_groups"][0]["transaction_sets"][0]["parsed_transaction"]

        self.assertEqual(tx["transaction_type"], "271")
        self.assertEqual(tx["subscriber"]["name_last_or_organization"], "DOE")
        self.assertEqual(tx["subscriber"]["name_first"], "JOHN")

        benefits = tx["eligibility_benefits"]
        self.assertGreater(len(benefits), 0)
        
        # Verify copay (EB*B) and deductible (EB*C)
        copay_found = False
        deductible_found = False
        for b in benefits:
            if b["eligibility_code"] == "B" and b["service_type_code"] == "98":
                self.assertEqual(b["monetary_amount"], 25.00)
                copay_found = True
            elif b["eligibility_code"] == "C" and b["service_type_code"] == "30":
                self.assertEqual(b["monetary_amount"], 500.00)
                deductible_found = True

        self.assertTrue(copay_found)
        self.assertTrue(deductible_found)

    def test_278_prior_auth_integrity(self):
        raw = read_sample("sample_278_prior_auth.x12")
        parsed = X12Parser.parse(raw)
        tx = parsed["functional_groups"][0]["transaction_sets"][0]["parsed_transaction"]

        self.assertEqual(tx["transaction_type"], "278")
        events = tx["events"]
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["review_results"][0]["approval_status"], "Approved")
        self.assertEqual(event["review_results"][0]["review_identification_number"], "AUTH-PA-2026-9901")

    def test_837_multi_subscriber_and_invalid_numeric_tokens(self):
        x12 = (
            "ST*837*0001~"
            "HL*1**20*1~NM1*85*2*METRO CLINIC*****XX*1111111111~"
            "HL*2*1*22*0~NM1*IL*1*DOE*JANE****MI*MEM001~DMG*D8*19800101*F~"
            "CLM*CLM-1*NOTANUM***11:B:1*Y*A*Y*Y*P~LX*1~SV1*HC:99213*BAD*UN*QTY*11**1~"
            "HL*3*1*22*0~NM1*IL*1*SMITH*BOB****MI*MEM002~DMG*D8*19900202*M~"
            "CLM*CLM-2*300.00***11:B:1*Y*A*Y*Y*P~LX*1~SV1*HC:99214*300.00*UN*1*11**1~"
            "SE*14*0001~"
        )
        tx = X12Parser.parse(x12)["functional_groups"][0]["transaction_sets"][0]["parsed_transaction"]
        self.assertEqual(len(tx["subscribers"]), 2)
        self.assertEqual(tx["subscribers"][0]["name_last_or_organization"], "DOE")
        self.assertEqual(tx["subscribers"][1]["name_last_or_organization"], "SMITH")
        self.assertEqual(tx["claims"][0]["total_claim_charge_amount"], 0.0)
        self.assertEqual(tx["claims"][0]["service_lines"][0]["unit_count"], 1.0)
        self.assertEqual(tx["claims"][1]["subscriber"]["name_last_or_organization"], "SMITH")

    def test_278_event_service_provider_1p_preserves_requester(self):
        x12 = (
            "ST*278*0001~"
            "HL*1**20*1~NM1*PR*2*PAYER ORG*****PI*P1~"
            "HL*2*1*21*1~NM1*1P*2*REQUESTER CLINIC*****XX*1111111111~"
            "HL*3*2*22*1~NM1*IL*1*DOE*JOHN****MI*M1~"
            "HL*4*3*EV*0~UM*SC*I*1~NM1*1P*2*SURGERY CENTER*****XX*2222222222~"
            "SE*11*0001~"
        )
        tx = X12Parser.parse(x12)["functional_groups"][0]["transaction_sets"][0]["parsed_transaction"]
        self.assertEqual(tx["requester"]["name_last_or_organization"], "REQUESTER CLINIC")
        self.assertEqual(tx["events"][0]["service_provider"]["name_last_or_organization"], "SURGERY CENTER")

    def test_835_plb_multiple_pairs_and_non_numeric_amounts(self):
        x12 = (
            "ST*835*0001~"
            "BPR*I*BADAMT*C*ACH~"
            "CLP*C1*1*BAD*100.00*BAD~"
            "SVC*HC:99214*BAD*100.00**BAD~"
            "PLB*1234567890*20260814*WO:1*-10.00*FB:2*25.50*L6:3*-5.00~"
            "SE*6*0001~"
        )
        tx = X12Parser.parse(x12)["functional_groups"][0]["transaction_sets"][0]["parsed_transaction"]
        self.assertEqual(tx["financial_information"]["total_payment_amount"], 0.0)
        self.assertEqual(len(tx["provider_adjustments"]), 3)
        self.assertEqual(tx["provider_adjustments"][0]["adjustment_amount"], -10.0)
        self.assertEqual(tx["provider_adjustments"][1]["adjustment_amount"], 25.5)
        self.assertEqual(tx["provider_adjustments"][2]["adjustment_amount"], -5.0)

    def test_271_non_numeric_benefit_amounts_do_not_crash(self):
        x12 = "ST*271*0001~NM1*IL*1*DOE*JOHN~EB*C*IND*30*CI**27*TBD*N/A~SE*4*0001~"
        tx = X12Parser.parse(x12)["functional_groups"][0]["transaction_sets"][0]["parsed_transaction"]
        self.assertIsNone(tx["eligibility_benefits"][0]["monetary_amount"])
        self.assertIsNone(tx["eligibility_benefits"][0]["percent"])

    def test_non_finite_numeric_tokens_fail_closed_for_strict_json(self):
        x12_837 = (
            "ST*837*0001~CLM*C1*NaN***11:B:1~LX*1~SV1*HC:99214*inf*UN*-inf*11**1~SE*5*0001~"
        )
        parsed_837 = X12Parser.parse(x12_837)
        json.dumps(parsed_837, allow_nan=False)
        tx_837 = parsed_837["functional_groups"][0]["transaction_sets"][0]["parsed_transaction"]
        self.assertEqual(tx_837["claims"][0]["total_claim_charge_amount"], 0.0)
        self.assertEqual(tx_837["claims"][0]["service_lines"][0]["charge_amount"], 0.0)
        self.assertEqual(tx_837["claims"][0]["service_lines"][0]["unit_count"], 1.0)

        x12_835 = (
            "ST*835*0001~BPR*I*Infinity*C*ACH~CLP*C1*1*NaN*inf*-inf~CAS*CO*45*NaN*inf~SE*5*0001~"
        )
        parsed_835 = X12Parser.parse(x12_835)
        json.dumps(parsed_835, allow_nan=False)
        tx_835 = parsed_835["functional_groups"][0]["transaction_sets"][0]["parsed_transaction"]
        self.assertEqual(tx_835["financial_information"]["total_payment_amount"], 0.0)
        self.assertEqual(tx_835["claims"][0]["total_claim_charge_amount"], 0.0)
        self.assertIsNone(tx_835["claims"][0]["adjustments"][0]["quantity"])

        x12_271 = "ST*271*0001~NM1*IL*1*DOE*JOHN~EB*C*IND*30*CI**27*NaN*inf~SE*4*0001~"
        parsed_271 = X12Parser.parse(x12_271)
        json.dumps(parsed_271, allow_nan=False)
        tx_271 = parsed_271["functional_groups"][0]["transaction_sets"][0]["parsed_transaction"]
        self.assertIsNone(tx_271["eligibility_benefits"][0]["monetary_amount"])
        self.assertIsNone(tx_271["eligibility_benefits"][0]["percent"])


if __name__ == "__main__":
    unittest.main()
