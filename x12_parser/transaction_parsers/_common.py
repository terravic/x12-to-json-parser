"""Shared stateless element-group extractors for X12 transaction parsers."""

from typing import Any, Dict, Iterator


def parse_bht(fields: Dict[str, Any]) -> Dict[str, str]:
    """Extract canonical Beginning of Hierarchical Transaction (BHT) fields."""
    return {
        "structure_code": fields.get("hierarchical_structure_code", ""),
        "purpose_code": fields.get("beginning_transaction_purpose_code", ""),
        "reference_identification": fields.get("reference_identification", ""),
        "date": fields.get("date", ""),
        "time": fields.get("time", ""),
    }


def parse_nm1(fields: Dict[str, Any]) -> Dict[str, str]:
    """Extract canonical NM1 entity identification fields."""
    return {
        "entity_identifier_code": fields.get("entity_identifier_code", ""),
        "entity_type": "Person" if fields.get("entity_type_qualifier") == "1" else "Non-Person/Organization",
        "name_last_or_organization": fields.get("name_last_or_organization_name", ""),
        "name_first": fields.get("name_first", ""),
        "name_middle": fields.get("name_middle", ""),
        "identification_code_qualifier": fields.get("identification_code_qualifier", ""),
        "identification_code": fields.get("identification_code", ""),
    }


def parse_n3(fields: Dict[str, Any]) -> Dict[str, str]:
    """Extract canonical N3 street address fields."""
    return {
        "address_line_1": fields.get("address_line_1", ""),
        "address_line_2": fields.get("address_line_2", ""),
    }


def parse_n4(fields: Dict[str, Any]) -> Dict[str, str]:
    """Extract canonical N4 geographic location fields."""
    return {
        "city": fields.get("city_name", ""),
        "state": fields.get("state_or_province_code", ""),
        "postal_code": fields.get("postal_code", ""),
    }


def parse_dmg(fields: Dict[str, Any]) -> Dict[str, str]:
    """Extract canonical DMG demographic fields."""
    return {
        "date_of_birth": fields.get("date_of_birth", ""),
        "gender": fields.get("gender_code", ""),
    }


def iter_hi_diagnoses(fields: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    """Yield parsed HI composite diagnosis dicts that carry a diagnosis code."""
    for elem_val in fields.values():
        if isinstance(elem_val, dict) and elem_val.get("code"):
            yield elem_val
