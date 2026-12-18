"""
X12 277 (Health Care Information Status Notification / Request for Additional Information) Parser.

Specifically detects and extracts requested documentation items into a `required_attachments` array.
"""

from collections import defaultdict, deque
from typing import Any, DefaultDict, Deque, Dict, List, Optional
from ..engine.segment_parser import ParsedSegment, as_scalar, safe_float
from ..engine.dictionary import get_code_description
from ._common import parse_bht, parse_nm1

_ENTITY_RESULT_KEYS = {
    "PR": "information_source",
    "41": "information_receiver",
    "1P": "service_provider",
    "FA": "service_provider",
    "85": "service_provider",
}
_INHERITED_STC_KEYS = (
    "status_category_code",
    "status_category_description",
    "status_code",
    "action_code",
    "action_description",
    "status_effective_date",
)


def _claim_attachment_context(
    current_claim: Optional[Dict[str, Any]],
    current_subscriber: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    return {
        "claim_tracking_number": current_claim.get("claim_tracking_number", "") if current_claim else "",
        "payer_claim_control_number": current_claim.get("payer_claim_control_number", "") if current_claim else "",
        "patient_name": current_subscriber.get("subscriber_name", {}).get("name_last_or_organization", "") if current_subscriber else "",
    }


class StatusRequest277Parser:
    """Parses X12 277 transactions and flags requested clinical attachments."""

    @classmethod
    def parse_277(cls, segments: List[ParsedSegment]) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "transaction_type": "277",
            "transaction_description": "Health Care Information Status Notification / Request for Additional Information",
            "information_source": {},
            "information_receiver": {},
            "service_provider": {},
            "subscribers": [],
            "required_attachments": [],  # Flagged clinical documentation requests
            "claim_statuses": [],
        }

        current_subscriber: Optional[Dict[str, Any]] = None
        current_claim: Optional[Dict[str, Any]] = None
        first_req_by_claim: Dict[str, Dict[str, Any]] = {}
        unmatched_reqs_by_claim: DefaultDict[str, Deque[Dict[str, Any]]] = defaultdict(deque)

        for seg in segments:
            seg_id = seg.segment_id
            fields = seg.fields

            if seg_id == "BHT":
                result["beginning_of_hierarchical_transaction"] = parse_bht(fields)

            elif seg_id == "HL":
                current_claim = None

            elif seg_id == "NM1":
                entity_code = as_scalar(fields.get("entity_identifier_code", ""))
                entity_info = parse_nm1(fields)
                result_key = _ENTITY_RESULT_KEYS.get(entity_code)
                if result_key is not None:
                    result[result_key] = entity_info
                elif entity_code in ("IL", "QC"):
                    current_claim = None
                    current_subscriber = {
                        "entity_code": entity_code,
                        "subscriber_name": entity_info,
                        "claims": [],
                    }
                    result["subscribers"].append(current_subscriber)

            elif seg_id == "TRN" and current_subscriber is not None:
                current_claim = {
                    "claim_tracking_number": as_scalar(fields.get("reference_identification_trace_number", "")),
                    "trace_type": as_scalar(fields.get("trace_type_code", "")),
                    "status_information": [],
                    "paperwork_requests": [],
                    "references": {},
                }
                current_subscriber["claims"].append(current_claim)
                result["claim_statuses"].append(current_claim)

            elif seg_id == "REF" and current_claim is not None:
                qual = as_scalar(fields.get("reference_identification_qualifier", ""))
                val = as_scalar(fields.get("reference_identification", ""))
                current_claim["references"][qual] = val
                if qual in ("1K", "EJ", "D9"):
                    current_claim["payer_claim_control_number"] = val

            elif seg_id == "DTP" and current_claim is not None:
                current_claim["service_date"] = fields.get("date_time_period", "")

            elif seg_id == "STC":
                stc_info = cls._parse_stc_segment(fields)
                if current_claim is not None:
                    current_claim["status_information"].append(stc_info)
                cls._record_stc_requirement(
                    stc_info,
                    current_claim,
                    current_subscriber,
                    result["required_attachments"],
                    first_req_by_claim,
                    unmatched_reqs_by_claim,
                )

            elif seg_id == "PWK":
                cls._record_pwk_requirement(
                    fields,
                    current_claim,
                    current_subscriber,
                    result["required_attachments"],
                    first_req_by_claim,
                    unmatched_reqs_by_claim,
                )

        return result

    @staticmethod
    def _record_stc_requirement(
        stc_info: Dict[str, Any],
        current_claim: Optional[Dict[str, Any]],
        current_subscriber: Optional[Dict[str, Any]],
        required_attachments: List[Dict[str, Any]],
        first_req_by_claim: Dict[str, Dict[str, Any]],
        unmatched_reqs_by_claim: DefaultDict[str, Deque[Dict[str, Any]]],
    ) -> None:
        """Flag an STC segment as a clinical documentation request when category is R-series or action is A4."""
        stc1 = stc_info["status_composite"]
        stc_fields = stc1 if isinstance(stc1, dict) else {}
        cat_code = as_scalar(stc_fields.get("category_code", "")) if isinstance(stc1, dict) else as_scalar(stc1)
        action_code = as_scalar(stc_info["action_code"])
        if not (cat_code.startswith("R") or action_code == "A4"):
            return

        status_desc = (
            stc_fields.get("category_description", "")
            or get_code_description("claim_status_category_code", cat_code)
            or "Request for Additional Information"
        )
        attachment_item = {
            **_claim_attachment_context(current_claim, current_subscriber),
            "status_category_code": cat_code,
            "status_category_description": status_desc,
            "status_code": stc_fields.get("status_code", ""),
            "action_code": action_code,
            "action_description": stc_info["action_description"],
            "status_effective_date": stc_info["status_effective_date"],
            "submitted_charges": stc_info["total_submitted_charges"],
        }
        required_attachments.append(attachment_item)
        tracking_num = attachment_item["claim_tracking_number"]
        first_req_by_claim.setdefault(tracking_num, attachment_item)
        unmatched_reqs_by_claim[tracking_num].append(attachment_item)

    @staticmethod
    def _record_pwk_requirement(
        fields: Dict[str, Any],
        current_claim: Optional[Dict[str, Any]],
        current_subscriber: Optional[Dict[str, Any]],
        required_attachments: List[Dict[str, Any]],
        first_req_by_claim: Dict[str, Dict[str, Any]],
        unmatched_reqs_by_claim: DefaultDict[str, Deque[Dict[str, Any]]],
    ) -> None:
        """Attach PWK details to the first unmatched STC entry for the claim, or append a new entry."""
        pwk_type = as_scalar(fields.get("attachment_report_type_code", ""))
        trans_code = as_scalar(fields.get("attachment_transmission_code", ""))
        pwk_entry = {
            "attachment_report_type_code": pwk_type,
            "attachment_report_type_description": get_code_description("attachment_report_type_code", pwk_type) or "",
            "attachment_transmission_code": trans_code,
            "attachment_transmission_description": get_code_description("attachment_transmission_code", trans_code) or "",
            "attachment_control_number": as_scalar(fields.get("attachment_control_number", "")),
            "copies_needed": as_scalar(fields.get("report_copies_needed", "1")),
        }
        existing_claim_req: Optional[Dict[str, Any]] = None
        if current_claim is not None:
            current_claim["paperwork_requests"].append(pwk_entry)
            tracking_num = current_claim["claim_tracking_number"]
            unmatched = unmatched_reqs_by_claim.get(tracking_num)
            if unmatched:
                unmatched.popleft().update(pwk_entry)
                return
            existing_claim_req = first_req_by_claim.get(tracking_num)

        new_req = _claim_attachment_context(current_claim, current_subscriber)
        if existing_claim_req is not None:
            for key in _INHERITED_STC_KEYS:
                if key in existing_claim_req:
                    new_req[key] = existing_claim_req[key]
        new_req.update(pwk_entry)
        required_attachments.append(new_req)
        first_req_by_claim.setdefault(new_req["claim_tracking_number"], new_req)

    @classmethod
    def _parse_stc_segment(cls, fields: Dict[str, Any]) -> Dict[str, Any]:
        stc1 = fields.get("health_care_claim_status_composite", {})
        action_code = as_scalar(fields.get("action_code", ""))
        return {
            "status_composite": stc1,
            "status_effective_date": as_scalar(fields.get("status_information_effective_date", "")),
            "action_code": action_code,
            "action_description": get_code_description("action_code", action_code) or "",
            "total_submitted_charges": safe_float(fields.get("total_submitted_charges_for_claim"), 0.0),
            "amount_paid": safe_float(fields.get("monetary_amount_paid"), 0.0),
        }
