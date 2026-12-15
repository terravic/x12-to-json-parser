"""
X12 270 (Eligibility Inquiry) and 271 (Eligibility Response) Transaction Parsers.
"""

from typing import Any, Callable, Dict, List, Optional
from ..engine.segment_parser import ParsedSegment, safe_float
from ..engine.dictionary import get_code_description
from ._common import parse_bht, parse_dmg, parse_nm1


def _parse_eq_segment(fields: Dict[str, Any]) -> Dict[str, Any]:
    service_type = fields.get("service_type_code", "")
    return {
        "service_type_code": service_type,
        "service_type_description": get_code_description("service_type_code", service_type) or "",
        "procedure": fields.get("composite_medical_procedure_identifier", {}),
        "coverage_level_code": fields.get("coverage_level_code", ""),
        "insurance_type_code": fields.get("insurance_type_code", ""),
    }


def _parse_eb_segment(fields: Dict[str, Any]) -> Dict[str, Any]:
    eb_code = fields.get("eligibility_or_benefit_information_code", "")
    srv_code = fields.get("service_type_code", "")
    return {
        "eligibility_code": eb_code,
        "eligibility_description": get_code_description("eligibility_or_benefit_information_code", eb_code) or "",
        "coverage_level_code": fields.get("coverage_level_code", ""),
        "service_type_code": srv_code,
        "service_type_description": get_code_description("service_type_code", srv_code) or "",
        "insurance_type_code": fields.get("insurance_type_code", ""),
        "plan_coverage_description": fields.get("plan_coverage_description", ""),
        "monetary_amount": safe_float(fields.get("monetary_amount", ""), None),
        "percent": safe_float(fields.get("percent_decimal", ""), None),
        "time_period_qualifier": fields.get("time_period_qualifier", ""),
        "in_plan_network_indicator": fields.get("in_plan_network_indicator", ""),
        "authorization_required": fields.get("authorization_or_certification_required", ""),
    }


class EligibilityParser:
    """Parses 270 and 271 transactions into clean healthcare eligibility structures."""

    @classmethod
    def _parse_eligibility(
        cls,
        segments: List[ParsedSegment],
        tx_type: str,
        description: str,
        items_key: str,
        item_seg_id: str,
        parse_item: Callable[[Dict[str, Any]], Dict[str, Any]],
    ) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "transaction_type": tx_type,
            "transaction_description": description,
            "information_source": {},
            "information_receiver": {},
            "subscriber": {},
            "dependents": [],
            items_key: [],
        }

        current_entity = ""
        current_subscriber: Dict[str, Any] = {items_key: []}
        current_dependent: Optional[Dict[str, Any]] = None

        for seg in segments:
            seg_id = seg.segment_id
            fields = seg.fields

            if seg_id == "BHT":
                result["beginning_of_hierarchical_transaction"] = parse_bht(fields)

            elif seg_id == "NM1":
                entity_code = fields.get("entity_identifier_code", "")
                entity_info: Dict[str, Any] = parse_nm1(fields)
                if entity_code == "PR":
                    result["information_source"] = entity_info
                    current_entity = "source"
                elif entity_code in ("1P", "FA", "85"):
                    result["information_receiver"] = entity_info
                    current_entity = "receiver"
                elif entity_code == "IL":
                    current_subscriber.update(entity_info)
                    current_entity = "subscriber"
                elif entity_code == "03":
                    entity_info[items_key] = []
                    current_dependent = entity_info
                    result["dependents"].append(current_dependent)
                    current_entity = "dependent"

            elif seg_id == "DMG":
                if current_entity == "subscriber":
                    current_subscriber["demographics"] = parse_dmg(fields)
                elif current_entity == "dependent" and current_dependent is not None:
                    current_dependent["demographics"] = parse_dmg(fields)

            elif seg_id == item_seg_id:
                item = parse_item(fields)
                target = current_dependent if current_entity == "dependent" and current_dependent is not None else current_subscriber
                target[items_key].append(item)
                result[items_key].append(item)

        result["subscriber"] = current_subscriber
        return result

    @classmethod
    def parse_270(cls, segments: List[ParsedSegment]) -> Dict[str, Any]:
        """Parse 270 Health Care Eligibility Benefit Inquiry."""
        return cls._parse_eligibility(
            segments,
            tx_type="270",
            description="Health Care Eligibility Benefit Inquiry",
            items_key="inquiries",
            item_seg_id="EQ",
            parse_item=_parse_eq_segment,
        )

    @classmethod
    def parse_271(cls, segments: List[ParsedSegment]) -> Dict[str, Any]:
        """Parse 271 Health Care Eligibility Benefit Response."""
        return cls._parse_eligibility(
            segments,
            tx_type="271",
            description="Health Care Eligibility Benefit Response",
            items_key="eligibility_benefits",
            item_seg_id="EB",
            parse_item=_parse_eb_segment,
        )
