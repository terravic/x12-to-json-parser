"""
X12 278 (Health Care Services Review - Prior Authorization Request & Response) Parser.
"""

from typing import Dict, List, Any, Optional
from ..engine.segment_parser import ParsedSegment
from ..engine.dictionary import get_code_description
from ._common import parse_bht

_APPROVAL_STATUS_BY_ACTION = {"A1": "Approved", "A2": "Approved", "A3": "Denied"}
_SERVICE_TYPE_BY_SEGMENT = {"SV1": "professional", "SV2": "institutional", "SV3": "dental"}


class PriorAuthParser:
    """Parses X12 278 Prior Authorization transactions."""

    @classmethod
    def parse_278(cls, segments: List[ParsedSegment]) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "transaction_type": "278",
            "transaction_description": "Health Care Services Review (Prior Authorization)",
            "utilization_management_organization": {},
            "requester": {},
            "subscriber": {},
            "events": [],
        }

        current_event: Optional[Dict[str, Any]] = None
        current_service: Optional[Dict[str, Any]] = None

        for seg in segments:
            seg_id = seg.segment_id
            fields = seg.fields

            if seg_id == "BHT":
                result["beginning_of_hierarchical_transaction"] = parse_bht(fields)

            elif seg_id == "HL" and fields.get("hierarchical_level_code", "") in ("20", "21", "22"):
                current_event = None
                current_service = None

            elif seg_id == "NM1":
                entity_code = fields.get("entity_identifier_code", "")
                entity_info = {
                    "entity_identifier_code": entity_code,
                    "name_last_or_organization": fields.get("name_last_or_organization_name", ""),
                    "name_first": fields.get("name_first", ""),
                    "identification_code_qualifier": fields.get("identification_code_qualifier", ""),
                    "identification_code": fields.get("identification_code", ""),
                }
                if current_event is not None and entity_code in ("82", "77", "1P"):
                    current_event["service_provider"] = entity_info
                elif entity_code in ("PR", "UM", "40"):
                    result["utilization_management_organization"] = entity_info
                elif entity_code in ("1P", "FA", "85", "41"):
                    result["requester"] = entity_info
                elif entity_code == "IL":
                    result["subscriber"] = entity_info

            elif seg_id == "UM":
                current_event = {
                    "request_category_code": fields.get("request_category_code", ""),
                    "certification_type_code": fields.get("certification_type_code", ""),
                    "service_type_code": fields.get("service_type_code", ""),
                    "level_of_service": fields.get("level_of_service_code", ""),
                    "review_results": [],
                    "services": [],
                    "diagnoses": [],
                }
                result["events"].append(current_event)
                current_service = None

            elif seg_id == "HCR":
                action_code = fields.get("action_code", "")
                hcr_info = {
                    "action_code": action_code,
                    "action_description": get_code_description("action_code", action_code) or "",
                    "review_identification_number": fields.get("review_identification_number", ""),
                    "approval_status": _APPROVAL_STATUS_BY_ACTION.get(action_code, "Pended"),
                }
                if current_service is not None:
                    current_service["review_result"] = hcr_info
                elif current_event is not None:
                    current_event["review_results"].append(hcr_info)

            elif seg_id == "HI" and current_event is not None:
                for elem_v in fields.values():
                    if isinstance(elem_v, dict) and elem_v.get("code"):
                        current_event["diagnoses"].append(elem_v)

            elif seg_id in ("SV1", "SV2", "SV3") and current_event is not None:
                current_service = {
                    "service_type": _SERVICE_TYPE_BY_SEGMENT[seg_id],
                    "procedure": fields.get("composite_medical_procedure_identifier", {}),
                    "charge_amount": fields.get("line_item_charge_amount", ""),
                    "service_unit_count": fields.get("service_unit_count", ""),
                }
                current_event["services"].append(current_service)

            elif seg_id == "PWK" and current_event is not None:
                pwk_type = fields.get("attachment_report_type_code", "")
                current_event["paperwork_attachment"] = {
                    "attachment_report_type_code": pwk_type,
                    "report_type_description": get_code_description("attachment_report_type_code", pwk_type) or "",
                    "transmission_code": fields.get("attachment_transmission_code", ""),
                    "control_number": fields.get("attachment_control_number", ""),
                }

        return result
