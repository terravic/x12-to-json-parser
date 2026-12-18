"""
X12 Hierarchical Loop Builder.

Organizes parsed X12 segments into standard hierarchical loops
(e.g., HL hierarchical levels, Loop 2000, 2010, 2100, 2300, 2400)
based on X12 5010 Implementation Guides.
"""

from typing import List, Dict, Any, Optional
from .segment_parser import ParsedSegment, as_scalar


class LoopNode:
    """Represents a loop container in the X12 hierarchy."""

    def __init__(self, loop_id: str, loop_name: str = ""):
        self.loop_id = loop_id
        self.loop_name = loop_name
        self.segments: List[ParsedSegment] = []
        self.sub_loops: List["LoopNode"] = []
        self.attributes: Dict[str, Any] = {}

    def add_segment(self, segment: ParsedSegment) -> None:
        self.segments.append(segment)

    def add_sub_loop(self, sub_loop: "LoopNode") -> None:
        self.sub_loops.append(sub_loop)

    def get_first_segment(self, segment_id: str) -> Optional[ParsedSegment]:
        for seg in self.segments:
            if seg.segment_id == segment_id:
                return seg
        return None

    def get_segments(self, segment_id: str) -> List[ParsedSegment]:
        return [seg for seg in self.segments if seg.segment_id == segment_id]

    def to_dict(self) -> Dict[str, Any]:
        res: Dict[str, Any] = {
            "loop_id": self.loop_id,
            "loop_name": self.loop_name,
        }
        if self.attributes:
            res["attributes"] = self.attributes

        res["segments"] = [s.to_dict() for s in self.segments]

        if self.sub_loops:
            res["sub_loops"] = [sub.to_dict() for sub in self.sub_loops]

        return res


class LoopBuilder:
    """Builds hierarchical loop structures for X12 transaction sets."""

    @classmethod
    def build_transaction_tree(
        cls,
        tx_type: str,
        segments: List[ParsedSegment],
    ) -> Dict[str, Any]:
        """
        Build loop hierarchy based on transaction type (e.g., 837, 835, 270, 271, 277, 275, 278).
        """
        if any(s.segment_id == "HL" for s in segments):
            return cls._build_hl_hierarchy(tx_type, segments)
        return cls._build_non_hl_hierarchy(tx_type, segments)

    @classmethod
    def _build_hl_hierarchy(cls, tx_type: str, segments: List[ParsedSegment]) -> Dict[str, Any]:
        """Group segments by HL (Hierarchical Level) parents and child subloops."""
        header_segments: List[ParsedSegment] = []
        hl_nodes: List[Dict[str, Any]] = []
        current_hl: Optional[Dict[str, Any]] = None
        trailer_segments: List[ParsedSegment] = []

        in_trailer = False

        for seg in segments:
            seg_id = seg.segment_id
            
            if seg_id in ("ST", "BHT", "BGN", "CUR"):
                header_segments.append(seg)
                continue

            if seg_id == "SE":
                in_trailer = True

            if in_trailer:
                trailer_segments.append(seg)
                continue

            if seg_id == "HL":
                hl_id = as_scalar(seg.fields.get("hierarchical_id_number", ""))
                parent_id = as_scalar(seg.fields.get("hierarchical_parent_id_number", ""))
                level_code = as_scalar(seg.fields.get("hierarchical_level_code", ""))
                child_code = as_scalar(seg.fields.get("hierarchical_child_code", ""))

                current_hl = {
                    "hl_id": hl_id,
                    "parent_id": parent_id,
                    "level_code": level_code,
                    "child_code": child_code,
                    "hl_segment": seg.to_dict(),
                    "segments": [],
                    "child_hls": [],
                }
                hl_nodes.append(current_hl)
                continue

            if current_hl is not None:
                current_hl["segments"].append(seg.to_dict())
            else:
                header_segments.append(seg)

        return {
            "transaction_type": tx_type,
            "header_segments": [s.to_dict() for s in header_segments],
            "hierarchical_loops": cls._link_hl_tree(hl_nodes),
            "trailer_segments": [s.to_dict() for s in trailer_segments],
        }

    @staticmethod
    def _link_hl_tree(hl_nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Link HL nodes by parent_id using union-find to break cycles so no loop vanishes."""
        hl_map: Dict[str, Dict[str, Any]] = {}
        for hl in hl_nodes:
            hl_id_str = str(hl["hl_id"]).strip()
            if hl_id_str:
                hl_map[hl_id_str] = hl

        uf_parent: Dict[int, int] = {}

        def _find_root(node_id: int) -> int:
            root = node_id
            while root in uf_parent:
                root = uf_parent[root]
            while node_id != root:
                nxt = uf_parent[node_id]
                uf_parent[node_id] = root
                node_id = nxt
            return root

        root_hls: List[Dict[str, Any]] = []
        for hl in hl_nodes:
            parent_id = str(hl["parent_id"]).strip()
            parent = hl_map.get(parent_id) if parent_id else None
            hl_obj_id = id(hl)
            if parent is not None and _find_root(id(parent)) != _find_root(hl_obj_id):
                parent["child_hls"].append(hl)
                uf_parent[hl_obj_id] = _find_root(id(parent))
            else:
                root_hls.append(hl)
        return root_hls

    @classmethod
    def _build_non_hl_hierarchy(cls, tx_type: str, segments: List[ParsedSegment]) -> Dict[str, Any]:
        """Group non-HL transactions (like 835 Remittance) into structured loops."""
        header_segments: List[ParsedSegment] = []
        detail_loops: List[Dict[str, Any]] = []
        trailer_segments: List[ParsedSegment] = []
        current_claim_loop: Optional[Dict[str, Any]] = None
        current_service_loop: Optional[Dict[str, Any]] = None

        for seg in segments:
            seg_id = seg.segment_id

            # 835 Claim Loop trigger: CLP
            if seg_id == "CLP":
                current_claim_loop = {
                    "loop_id": "2100",
                    "loop_name": "Claim Payment Information",
                    "claim_payment": seg.to_dict(),
                    "segments": [],
                    "service_lines": [],
                }
                detail_loops.append(current_claim_loop)
                current_service_loop = None
                continue

            # 835 Service Line trigger: SVC
            if seg_id == "SVC" and current_claim_loop is not None:
                current_service_loop = {
                    "loop_id": "2110",
                    "loop_name": "Service Payment Information",
                    "service_payment": seg.to_dict(),
                    "segments": [],
                }
                current_claim_loop["service_lines"].append(current_service_loop)
                continue

            if seg_id in ("PLB", "SE"):
                trailer_segments.append(seg)
                current_claim_loop = None
                current_service_loop = None
                continue

            if current_service_loop is not None:
                current_service_loop["segments"].append(seg.to_dict())
            elif current_claim_loop is not None:
                current_claim_loop["segments"].append(seg.to_dict())
            else:
                header_segments.append(seg)

        return {
            "transaction_type": tx_type,
            "header_segments": [s.to_dict() for s in header_segments],
            "claim_loops": detail_loops,
            "trailer_segments": [s.to_dict() for s in trailer_segments],
        }
