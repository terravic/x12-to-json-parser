"""
X12 275 (Patient Information Attachment Envelope) Parser.

Extracts embedded C-CDA XML payloads from BDS/BIN segments and invokes
the clinical CCDAParser to produce structured `attached_clinical_data`.
"""

import logging
from typing import Dict, List, Any
from ..engine.segment_parser import ParsedSegment, as_scalar
from ..engine.dictionary import get_code_description
from ..clinical_parsers.ccda_parser import CCDAParser
from ._common import parse_dmg, parse_n3, parse_n4, parse_nm1

logger = logging.getLogger(__name__)
_ENTITY_ROLES = {
    "41": "submitter",
    "40": "receiver",
    "QC": "patient",
    "IL": "patient",
    "03": "patient",
}


class Attachment275Parser:
    """Parses X12 275 Attachment Envelopes and extracts embedded C-CDA XML payloads."""

    @classmethod
    def parse_275(cls, segments: List[ParsedSegment]) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "transaction_type": "275",
            "transaction_description": "Patient Information Attachment Envelope",
            "beginning_segment": {},
            "submitter": {},
            "receiver": {},
            "patient": {},
            "attachment_metadata": {},
            "raw_payload_info": {},
            "attached_clinical_data": {},  # Structured clinical JSON parsed from C-CDA XML
        }

        current_entity_loop = ""
        raw_payload = ""
        filter_type = ""
        payload_length = 0

        for seg in segments:
            seg_id = seg.segment_id
            fields = seg.fields

            if seg_id == "BGN":
                result["beginning_segment"] = {
                    "purpose_code": fields.get("transaction_set_purpose_code", ""),
                    "reference_identification": fields.get("reference_identification", ""),
                    "date": fields.get("date", ""),
                    "time": fields.get("time", ""),
                    "action_code": fields.get("action_code", ""),
                }

            elif seg_id == "NM1":
                role = _ENTITY_ROLES.get(as_scalar(fields.get("entity_identifier_code", "")))
                if role is not None:
                    result[role] = parse_nm1(fields)
                    current_entity_loop = role

            elif seg_id == "N3" and current_entity_loop == "patient":
                result["patient"]["address"] = parse_n3(fields)

            elif seg_id == "N4" and current_entity_loop == "patient":
                result["patient"]["geographic_location"] = parse_n4(fields)

            elif seg_id == "DMG" and current_entity_loop == "patient":
                result["patient"]["demographics"] = parse_dmg(fields)

            elif seg_id == "CAT":
                type_code = as_scalar(fields.get("attachment_type_code", ""))
                result["attachment_metadata"] = {
                    "attachment_structure_code": as_scalar(fields.get("attachment_structure_code", "")),
                    "attachment_type_code": type_code,
                    "attachment_type_description": get_code_description("attachment_report_type_code", type_code) or "",
                    "attachment_control_number": as_scalar(fields.get("attachment_control_number", "")),
                }

            elif seg_id == "PID":
                result["attachment_metadata"]["description"] = (
                    as_scalar(fields.get("description", "")) or as_scalar(fields.get("product_description_code", ""))
                )

            elif seg_id in ("BDS", "BIN"):
                len_str = as_scalar(fields.get("binary_data_length", "0"))
                payload_length = int(len_str) if len_str and len_str.isdigit() else 0
                raw_payload = as_scalar(fields.get("binary_data", ""))
                filter_type = as_scalar(fields.get("filter_id_code", "XML")) if seg_id == "BDS" else "BIN"

        result["raw_payload_info"] = {
            "format": filter_type or "XML",
            "length_bytes": payload_length or len(raw_payload.encode("utf-8")),
            "is_base64": bool(raw_payload) and not raw_payload.lstrip("\ufeff \t\r\n").startswith("<"),
        }

        if raw_payload:
            try:
                ccda_parser = CCDAParser(raw_payload)
                clinical_data = ccda_parser.parse()
                result["attached_clinical_data"] = clinical_data
            except Exception as e:
                logger.warning(f"Error parsing attached C-CDA XML: {e}")
                result["attached_clinical_data"] = {
                    "error": f"Failed to parse clinical payload: {str(e)}",
                    "raw_preview": raw_payload[:200] + "..." if len(raw_payload) > 200 else raw_payload
                }

        return result
