"""
X12 Segment Parser and Semantic Element Mapper.

Parses raw segments into structured JSON objects with human-readable keys,
component sub-element handling, and standard value formatting.
"""

import math
from typing import Dict, List, Any, Optional
from .tokenizer import RawSegment, X12Delimiters
from .dictionary import (
    get_segment_name,
    get_code_description,
    SEGMENT_ELEMENT_MAP,
)

_NON_COMPOSITE_POSITIONS = frozenset({("BDS", 3), ("BIN", 2), ("ISA", 16)})
_PROCEDURE_SEGMENTS = frozenset({"SVC", "SV1", "SV2", "SV3"})


def safe_float(value: Any, default: Optional[float] = 0.0) -> Optional[float]:
    """Parse an EDI numeric element to a finite float, returning default on empty or invalid values."""
    if value is None or value == "" or isinstance(value, bool):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def as_scalar(value: Any, default: str = "") -> str:
    """Normalize a parsed element value to a scalar string, unwrapping composite dicts to their raw text."""
    if value is None:
        return default
    if isinstance(value, dict):
        raw = value.get("raw")
        return str(raw) if raw is not None else default
    return str(value)


class ParsedSegment:
    """Represents a fully parsed X12 segment with semantic field names."""

    def __init__(
        self,
        raw_segment: RawSegment,
        delimiters: X12Delimiters,
    ):
        self.segment_id = raw_segment.segment_id
        self.segment_name = get_segment_name(self.segment_id)
        self.line_number = raw_segment.line_number
        self.raw_elements = raw_segment.elements
        self.delimiters = delimiters
        self.fields: Dict[str, Any] = {}
        self._parse_fields()

    def _parse_fields(self) -> None:
        """Map raw elements to semantic field names and parse components."""
        comp_sep = self.delimiters.component_separator
        segment_id = self.segment_id
        seg_map = SEGMENT_ELEMENT_MAP.get(segment_id.upper()) or {}

        for idx, elem_val in enumerate(self.raw_elements, start=1):
            field_name = seg_map.get(idx, f"element_{idx:02d}")
            self.fields[field_name] = self._parse_element_value(
                segment_id, idx, field_name, elem_val, comp_sep
            )

    def _parse_element_value(
        self,
        segment_id: str,
        pos: int,
        field_name: str,
        val: str,
        comp_sep: str,
    ) -> Any:
        """Parse element value, handling composites and whitespace."""
        val = val.strip()
        if not val:
            return ""

        # Do not split embedded BDS03 / BIN02 binary payloads or ISA16 itself on component separator
        if (segment_id.upper(), pos) in _NON_COMPOSITE_POSITIONS:
            return val

        if comp_sep and comp_sep in val:
            return self._parse_composite(segment_id, pos, field_name, val, val.split(comp_sep))

        return val

    def _parse_composite(
        self,
        segment_id: str,
        pos: int,
        field_name: str,
        raw_val: str,
        components: List[str],
    ) -> Dict[str, Any]:
        """Convert composite data element parts into structured dict."""
        if "procedure" in field_name or segment_id in _PROCEDURE_SEGMENTS:
            procedure: Dict[str, Any] = {
                "qualifier": components[0],
                "code": components[1],
            }
            modifiers = [m for m in components[2:] if m]
            if modifiers:
                procedure["modifiers"] = modifiers
            procedure["raw"] = raw_val
            return procedure

        if segment_id == "HI":
            diagnosis: Dict[str, Any] = {
                "qualifier": components[0],
                "code": components[1],
            }
            if len(components) > 2 and components[2]:
                diagnosis["present_on_admission"] = components[2]
            diagnosis["raw"] = raw_val
            return diagnosis

        if segment_id == "STC" and pos in (1, 10, 11):
            claim_status: Dict[str, Any] = {
                "category_code": components[0],
                "status_code": components[1],
                "entity_identifier_code": components[2] if len(components) > 2 else "",
            }
            if len(components) > 3:
                claim_status["code_list_qualifier_code"] = components[3]
            claim_status["category_description"] = (
                get_code_description("claim_status_category_code", claim_status["category_code"]) or ""
            )
            claim_status["raw"] = raw_val
            return claim_status

        generic: Dict[str, Any] = {"raw": raw_val}
        for i, comp in enumerate(components, start=1):
            generic[f"component_{i}"] = comp
        return generic

    def get(self, key: str, default: Any = None) -> Any:
        return self.fields.get(key, default)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "segment_name": self.segment_name,
            "line_number": self.line_number,
            "fields": self.fields,
        }
