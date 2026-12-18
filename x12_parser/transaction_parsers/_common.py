"""Shared stateless element-group extractors for X12 transaction parsers."""

from typing import Any, Dict, Iterator
from ..engine.segment_parser import as_scalar


def parse_bht(fields: Dict[str, Any]) -> Dict[str, str]:
    """Extract canonical Beginning of Hierarchical Transaction (BHT) fields."""
    return {
        "structure_code": as_scalar(fields.get("hierarchical_structure_code", "")),
        "purpose_code": as_scalar(fields.get("beginning_transaction_purpose_code", "")),
        "reference_identification": as_scalar(fields.get("reference_identification", "")),
        "date": as_scalar(fields.get("date", "")),
        "time": as_scalar(fields.get("time", "")),
    }


def parse_nm1(fields: Dict[str, Any]) -> Dict[str, str]:
    """Extract canonical NM1 entity identification fields."""
    return {
        "entity_identifier_code": as_scalar(fields.get("entity_identifier_code", "")),
        "entity_type": "Person" if as_scalar(fields.get("entity_type_qualifier")) == "1" else "Non-Person/Organization",
        "name_last_or_organization": as_scalar(fields.get("name_last_or_organization_name", "")),
        "name_first": as_scalar(fields.get("name_first", "")),
        "name_middle": as_scalar(fields.get("name_middle", "")),
        "identification_code_qualifier": as_scalar(fields.get("identification_code_qualifier", "")),
        "identification_code": as_scalar(fields.get("identification_code", "")),
    }


def parse_n3(fields: Dict[str, Any]) -> Dict[str, str]:
    """Extract canonical N3 street address fields."""
    return {
        "address_line_1": as_scalar(fields.get("address_line_1", "")),
        "address_line_2": as_scalar(fields.get("address_line_2", "")),
    }


def parse_n4(fields: Dict[str, Any]) -> Dict[str, str]:
    """Extract canonical N4 geographic location fields."""
    return {
        "city": as_scalar(fields.get("city_name", "")),
        "state": as_scalar(fields.get("state_or_province_code", "")),
        "postal_code": as_scalar(fields.get("postal_code", "")),
    }


def parse_dmg(fields: Dict[str, Any]) -> Dict[str, str]:
    """Extract canonical DMG demographic fields."""
    return {
        "date_of_birth": as_scalar(fields.get("date_of_birth", "")),
        "gender": as_scalar(fields.get("gender_code", "")),
    }


def iter_hi_diagnoses(fields: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    """Yield parsed HI composite diagnosis dicts that carry a diagnosis code."""
    for elem_val in fields.values():
        if isinstance(elem_val, dict) and elem_val.get("code"):
            yield elem_val
