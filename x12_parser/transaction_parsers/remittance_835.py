"""
X12 835 (Health Care Claim Payment / Electronic Remittance Advice - ERA) Parser.
"""

from typing import Dict, List, Any, Optional
from ..engine.segment_parser import ParsedSegment, as_scalar, safe_float
from ..engine.dictionary import get_code_description
from ._common import parse_n3, parse_n4

_N1_PARTY_KEYS = {"PR": "payer", "PE": "payee"}
_CLAIM_ENTITY_KEYS = {"QC": "patient", "IL": "insured", "82": "service_provider"}
_PLB_KEY_PAIRS = tuple(
    (f"adjustment_identifier_{i}", f"provider_adjustment_amount_{i}")
    for i in range(1, 7)
)
_CAS_KEY_TRIPLES = tuple(
    (f"claim_adjustment_reason_code_{i}", f"adjustment_amount_{i}", f"adjustment_quantity_{i}")
    for i in range(1, 7)
)


class Remittance835Parser:
    """Parses X12 835 Remittance Advice into structured payment and adjustment objects."""

    @classmethod
    def parse_835(cls, segments: List[ParsedSegment]) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "transaction_type": "835",
            "transaction_description": "Health Care Claim Payment / Advice (ERA)",
            "financial_information": {},
            "reassociation_trace": {},
            "payer": {},
            "payee": {},
            "claims": [],
            "provider_adjustments": [],
            "summary": {
                "total_claims_count": 0,
                "total_charge_amount": 0.0,
                "total_payment_amount": 0.0,
                "total_patient_responsibility": 0.0,
                "total_adjustment_amount": 0.0,
            }
        }

        current_claim: Optional[Dict[str, Any]] = None
        current_service_line: Optional[Dict[str, Any]] = None
        current_party: Optional[Dict[str, Any]] = None

        for seg in segments:
            seg_id = seg.segment_id
            fields = seg.fields

            if seg_id == "BPR":
                result["financial_information"] = {
                    "transaction_handling_code": fields.get("transaction_handling_code", ""),
                    "total_payment_amount": safe_float(fields.get("total_actual_provider_payment_amount", "0"), 0.0),
                    "credit_debit_flag": fields.get("credit_debit_flag_code", ""),
                    "payment_method": fields.get("payment_method_code", ""),
                    "payment_effective_date": fields.get("check_or_eft_effective_date", ""),
                    "sender_bank_routing_number": fields.get("sender_bank_transit_routing_number", ""),
                    "receiver_bank_account_number": fields.get("receiver_bank_account_number", ""),
                }

            elif seg_id == "TRN":
                result["reassociation_trace"] = {
                    "trace_type": fields.get("trace_type_code", ""),
                    "check_or_eft_trace_number": fields.get("reference_identification_trace_number", ""),
                    "originating_company_id": fields.get("originating_company_identifier", ""),
                }

            elif seg_id == "N1":
                entity_code = as_scalar(fields.get("entity_identifier_code", ""))
                party_key = _N1_PARTY_KEYS.get(entity_code)
                if party_key is not None:
                    current_party = {
                        "entity_identifier_code": entity_code,
                        "name": fields.get("name_last_or_organization_name", ""),
                        "identification_code_qualifier": fields.get("identification_code_qualifier", ""),
                        "identification_code": fields.get("identification_code", ""),
                    }
                    result[party_key] = current_party
                else:
                    current_party = None

            elif seg_id == "N3" and current_party is not None:
                current_party["address"] = parse_n3(fields)

            elif seg_id == "N4" and current_party is not None:
                current_party["geographic_location"] = parse_n4(fields)

            elif seg_id == "CLP":
                charge_amt = safe_float(fields.get("total_claim_charge_amount"), 0.0)
                pay_amt = safe_float(fields.get("claim_payment_amount"), 0.0)
                patient_resp = safe_float(fields.get("patient_responsibility_amount"), 0.0)
                status_code = as_scalar(fields.get("claim_status_code", ""))

                current_claim = {
                    "patient_control_number": fields.get("claim_submitters_identifier", ""),
                    "claim_status_code": status_code,
                    "claim_status_description": get_code_description("claim_status_code", status_code) or "",
                    "total_claim_charge_amount": charge_amt,
                    "claim_payment_amount": pay_amt,
                    "patient_responsibility_amount": patient_resp,
                    "payer_claim_control_number": fields.get("payer_claim_control_number", ""),
                    "claim_filing_indicator": fields.get("claim_filing_indicator_code", ""),
                    "patient": {},
                    "insured": {},
                    "service_provider": {},
                    "adjustments": [],
                    "service_lines": [],
                }
                result["claims"].append(current_claim)
                current_service_line = None

                result["summary"]["total_claims_count"] += 1
                result["summary"]["total_charge_amount"] += charge_amt
                result["summary"]["total_payment_amount"] += pay_amt
                result["summary"]["total_patient_responsibility"] += patient_resp

            elif seg_id == "NM1" and current_claim is not None:
                entity_key = _CLAIM_ENTITY_KEYS.get(as_scalar(fields.get("entity_identifier_code", "")))
                if entity_key is not None:
                    current_claim[entity_key] = {
                        "name_last_or_organization": fields.get("name_last_or_organization_name", ""),
                        "name_first": fields.get("name_first", ""),
                        "identification_code": fields.get("identification_code", ""),
                    }

            elif seg_id == "CAS":
                adjustments = cls._parse_cas_segment(fields)
                for adj in adjustments:
                    result["summary"]["total_adjustment_amount"] += adj["adjustment_amount"]

                if current_service_line is not None:
                    current_service_line["adjustments"].extend(adjustments)
                elif current_claim is not None:
                    current_claim["adjustments"].extend(adjustments)

            elif seg_id == "SVC" and current_claim is not None:
                current_service_line = {
                    "line_item_number": len(current_claim["service_lines"]) + 1,
                    "procedure": fields.get("composite_medical_procedure_identifier", {}),
                    "line_charge_amount": safe_float(fields.get("line_item_charge_amount"), 0.0),
                    "line_payment_amount": safe_float(fields.get("line_item_provider_payment_amount"), 0.0),
                    "units_paid": safe_float(fields.get("units_of_service_paid_count"), 1.0),
                    "revenue_code": fields.get("national_uniform_billing_committee_revenue_code", ""),
                    "adjustments": [],
                }
                current_claim["service_lines"].append(current_service_line)

            elif seg_id == "PLB":
                result["provider_adjustments"].extend(cls._parse_plb_segment(fields))

        return result

    @staticmethod
    def _parse_plb_segment(fields: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Parse up to six provider-level balance adjustment pairs from a PLB segment."""
        provider_id = fields.get("provider_identifier", "")
        fiscal_date = fields.get("fiscal_period_date", "")
        entries: List[Dict[str, Any]] = []
        for id_key, amt_key in _PLB_KEY_PAIRS:
            adj_id = fields.get(id_key, "")
            adj_amt_raw = fields.get(amt_key, "")
            if adj_id or adj_amt_raw != "":
                entries.append({
                    "provider_identifier": provider_id,
                    "fiscal_period_date": fiscal_date,
                    "adjustment_identifier": adj_id,
                    "adjustment_amount": safe_float(adj_amt_raw, 0.0),
                })
        return entries

    @classmethod
    def _parse_cas_segment(cls, fields: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Parse multiple adjustment reason codes and amounts inside a single CAS segment."""
        group_code = as_scalar(fields.get("claim_adjustment_group_code", ""))
        group_desc = get_code_description("claim_adjustment_group_code", group_code) or group_code

        adjustments: List[Dict[str, Any]] = []
        for reason_key, amt_key, qty_key in _CAS_KEY_TRIPLES:
            reason_code = as_scalar(fields.get(reason_key, ""))
            amount_str = fields.get(amt_key, "")
            qty_str = fields.get(qty_key, "")

            if reason_code or amount_str:
                adjustments.append({
                    "group_code": group_code,
                    "group_description": group_desc,
                    "reason_code": reason_code,
                    "adjustment_amount": safe_float(amount_str, 0.0),
                    "quantity": safe_float(qty_str, None),
                })

        return adjustments
