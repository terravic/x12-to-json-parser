"""
X12 837 (Health Care Claim - Professional & Institutional) Parser.
"""

from typing import Dict, List, Any, Optional
from ..engine.segment_parser import ParsedSegment, safe_float
from ..engine.dictionary import get_code_description
from ._common import parse_bht, parse_dmg, parse_n3, parse_n4, parse_nm1

_HEADER_ENTITY_ROLES = {
    "41": "submitter",
    "40": "receiver",
    "85": "billing_provider",
    "IL": "subscriber",
    "PR": "payer",
    "QC": "patient",
}
_CLAIM_ENTITY_ROLES = {
    "82": "rendering_provider",
    "DN": "referring_provider",
    "77": "service_facility",
}
_CLAIM_DATE_KEYS = {
    "472": "service_date",
    "435": "admission_date",
    "096": "discharge_date",
}


class Claims837Parser:
    """Parses X12 837 claims (837P and 837I) into hierarchical JSON structures."""

    @classmethod
    def parse_837(cls, segments: List[ParsedSegment]) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "transaction_type": "837",
            "transaction_description": "Health Care Claim",
            "submitter": {},
            "receiver": {},
            "billing_provider": {},
            "subscriber": {},
            "subscribers": [],
            "payer": {},
            "patient": {},
            "claims": [],
        }

        current_entity_loop = ""
        current_entity_obj: Optional[Dict[str, Any]] = None
        current_subscriber: Optional[Dict[str, Any]] = None
        current_patient: Optional[Dict[str, Any]] = None
        current_claim: Optional[Dict[str, Any]] = None
        current_service_line: Optional[Dict[str, Any]] = None

        for seg in segments:
            seg_id = seg.segment_id
            fields = seg.fields

            if seg_id == "BHT":
                bht = parse_bht(fields)
                bht["claim_encounter_identifier"] = bht["reference_identification"]
                result["beginning_of_hierarchical_transaction"] = bht

            elif seg_id == "HL":
                # A new hierarchical loop (Loop 2000A/2000B/2000C) exits any active claim loop
                current_claim = None
                current_service_line = None
                current_entity_obj = None
                if fields.get("hierarchical_level_code", "") in ("20", "22"):
                    current_patient = None

            elif seg_id == "NM1":
                entity_code = fields.get("entity_identifier_code", "")
                entity_info: Dict[str, Any] = parse_nm1(fields)
                if current_claim is None:
                    role = _HEADER_ENTITY_ROLES.get(entity_code)
                    if role is not None:
                        result[role] = entity_info
                        current_entity_loop = role
                        current_entity_obj = entity_info
                        if entity_code == "IL":
                            result["subscribers"].append(entity_info)
                            current_subscriber = entity_info
                        elif entity_code == "QC":
                            current_patient = entity_info
                else:
                    role = _CLAIM_ENTITY_ROLES.get(entity_code)
                    if role is not None:
                        current_claim[role] = entity_info
                        current_entity_obj = entity_info

            elif seg_id == "N3" and current_entity_obj is not None:
                current_entity_obj["address"] = parse_n3(fields)

            elif seg_id == "N4" and current_entity_obj is not None:
                current_entity_obj["geographic_location"] = parse_n4(fields)

            elif seg_id == "DMG" and current_entity_loop in ("subscriber", "patient") and current_entity_obj is not None:
                current_entity_obj["demographics"] = parse_dmg(fields)

            elif seg_id == "CLM":
                current_claim = {
                    "claim_id": fields.get("claim_submitters_identifier", ""),
                    "total_claim_charge_amount": safe_float(fields.get("total_claim_charge_amount", "0"), 0.0),
                    "claim_filing_indicator": fields.get("claim_filing_indicator_code", ""),
                    "place_of_service": fields.get("health_care_service_location_information", ""),
                    "signature_indicator": fields.get("provider_or_supplier_signature_indicator", ""),
                    "assignment_indicator": fields.get("assignment_or_plan_participation_code", ""),
                    "release_of_information": fields.get("release_of_information_code", ""),
                    "dates": {},
                    "diagnoses": [],
                    "attachments": [],
                    "service_lines": [],
                }
                if current_subscriber is not None:
                    current_claim["subscriber"] = dict(current_subscriber)
                if current_patient is not None:
                    current_claim["patient"] = dict(current_patient)
                result["claims"].append(current_claim)
                current_service_line = None

            elif seg_id == "DTP" and current_claim is not None:
                qualifier = fields.get("date_time_qualifier", "")
                date_val = fields.get("date_time_period", "")
                if current_service_line is not None:
                    current_service_line["service_date"] = date_val
                    current_service_line["date_qualifier"] = qualifier
                else:
                    date_key = _CLAIM_DATE_KEYS.get(qualifier, f"date_{qualifier}")
                    current_claim["dates"][date_key] = date_val

            elif seg_id == "HI" and current_claim is not None:
                for elem_v in fields.values():
                    if isinstance(elem_v, dict) and elem_v.get("code"):
                        current_claim["diagnoses"].append({
                            "diagnosis_type": elem_v.get("qualifier", ""),
                            "code": elem_v.get("code", ""),
                            "present_on_admission": elem_v.get("present_on_admission", ""),
                        })

            elif seg_id == "PWK" and current_claim is not None:
                pwk_type = fields.get("attachment_report_type_code", "")
                transmission_code = fields.get("attachment_transmission_code", "")
                current_claim["attachments"].append({
                    "report_type_code": pwk_type,
                    "report_type_description": get_code_description("attachment_report_type_code", pwk_type) or "",
                    "transmission_code": transmission_code,
                    "transmission_description": get_code_description("attachment_transmission_code", transmission_code) or "",
                    "attachment_control_number": fields.get("attachment_control_number", ""),
                })

            elif seg_id == "LX" and current_claim is not None:
                current_service_line = {
                    "line_number": fields.get("assigned_number", str(len(current_claim["service_lines"]) + 1)),
                    "procedure": {},
                    "charge_amount": 0.0,
                    "unit_count": 1.0,
                    "service_date": "",
                }
                current_claim["service_lines"].append(current_service_line)

            elif seg_id in ("SV1", "SV2") and current_service_line is not None:
                current_service_line["procedure"] = fields.get("composite_medical_procedure_identifier", {})
                current_service_line["charge_amount"] = safe_float(fields.get("line_item_charge_amount", "0"), 0.0)
                current_service_line["unit_count"] = safe_float(fields.get("service_unit_count", "1"), 1.0)
                if seg_id == "SV1":
                    current_service_line["place_of_service"] = fields.get("place_of_service_code", "")
                else:
                    current_service_line["revenue_code"] = fields.get("revenue_code", "")

        return result
