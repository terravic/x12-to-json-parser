"""
X12 Tokenizer and Delimiter Detection Engine.

Handles automatic detection of element, component, repetition, and segment delimiters
from the ISA interchange control header, with support for embedded binary/XML payloads (BDS/BIN).
"""

from typing import List, Tuple, Optional, Dict, Any
from dataclasses import dataclass, field


@dataclass
class X12Delimiters:
    element_separator: str = "*"
    component_separator: str = ":"
    segment_terminator: str = "~"
    repetition_separator: str = "^"

    def to_dict(self) -> Dict[str, str]:
        return {
            "element_separator": self.element_separator,
            "component_separator": self.component_separator,
            "segment_terminator": self.segment_terminator,
            "repetition_separator": self.repetition_separator,
        }


@dataclass
class RawSegment:
    segment_id: str
    elements: List[str] = field(default_factory=list)
    line_number: int = 0
    raw_text: str = ""

    def get_element(self, index: int, default: str = "") -> str:
        """Get element at 1-based index."""
        if 1 <= index <= len(self.elements):
            return self.elements[index - 1]
        return default

    def to_dict(self) -> Dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "elements": self.elements,
            "line_number": self.line_number,
        }


class X12Tokenizer:
    """Tokenizes raw X12 EDI text into structured RawSegment instances."""

    def __init__(self, raw_content: str):
        self.raw_content = raw_content.lstrip("\ufeff").strip()
        self.delimiters = self.detect_delimiters(self.raw_content)

    @classmethod
    def detect_delimiters(cls, content: str) -> X12Delimiters:
        """
        Detect delimiters from ISA header.
        Standard ISA:
        - Position 3: Element delimiter (e.g. '*')
        - Position 82: Repetition separator (ISA11) (e.g. '^')
        - Position 104: Component separator (ISA16) (e.g. ':')
        - Position 105: Segment terminator (e.g. '~' or '\n')
        """
        content_stripped = content.lstrip("\ufeff \t\r\n")
        if not content_stripped.startswith("ISA") or len(content_stripped) < 4:
            return X12Delimiters()

        elem_sep = content_stripped[3]
        if len(content_stripped) >= 106:
            seg_term = content_stripped[105]
            # Combine CRLF terminator without merging LF + blank line into "\n\n"
            if seg_term == "\r" and len(content_stripped) > 106 and content_stripped[106] == "\n":
                seg_term = "\r\n"
            return X12Delimiters(
                element_separator=elem_sep,
                component_separator=content_stripped[104],
                segment_terminator=seg_term,
                repetition_separator=content_stripped[82],
            )

        parts = content_stripped[4:].split(elem_sep, 16)
        comp_sep = ":"
        seg_term = "~"
        rep_sep = parts[10][0] if len(parts) >= 11 and parts[10] else "^"
        if len(parts) >= 16 and parts[15]:
            comp_sep = parts[15][0]
            if len(parts[15]) > 1:
                seg_term = parts[15][1]
                if seg_term == "\r" and len(parts[15]) > 2 and parts[15][2] == "\n":
                    seg_term = "\r\n"
        return X12Delimiters(
            element_separator=elem_sep,
            component_separator=comp_sep,
            segment_terminator=seg_term,
            repetition_separator=rep_sep,
        )

    def tokenize(self) -> List[RawSegment]:
        """Tokenize entire X12 document into RawSegment list, handling embedded BDS/BIN payloads."""
        segments: List[RawSegment] = []
        seg_term = self.delimiters.segment_terminator
        elem_sep = self.delimiters.element_separator

        raw = self.raw_content
        i = 0
        n = len(raw)
        seg_line = 1
        bds_prefix = "BDS" + elem_sep
        bin_prefix = "BIN" + elem_sep

        while i < n:
            while i < n and raw[i] in "\r\n\t ":
                if raw[i] == "\n":
                    seg_line += 1
                i += 1
            if i >= n:
                break

            seg_start = i
            # BDS format: BDS*filter*length*payload~ ; BIN format: BIN*length*payload~
            if raw[i:i + 4] in (bds_prefix, bin_prefix):
                seg_id, elements, i = self._consume_binary_segment(raw, i, seg_term, elem_sep)
                segments.append(RawSegment(
                    segment_id=seg_id,
                    elements=elements,
                    line_number=seg_line,
                ))
                seg_line += raw.count("\n", seg_start, i)
                continue

            seg_text, i = self._read_until_terminator(raw, i, seg_term)
            seg_newlines = raw.count("\n", seg_start, i)
            seg_text_clean = seg_text.strip("\r\n ")
            if not seg_text_clean:
                seg_line += seg_newlines
                continue

            parts = seg_text_clean.split(elem_sep)
            if not parts[0]:
                seg_line += seg_newlines
                continue

            segments.append(RawSegment(
                segment_id=parts[0].strip(),
                elements=parts[1:],
                line_number=seg_line,
            ))
            seg_line += seg_newlines

        return segments

    def _consume_binary_segment(
        self,
        raw: str,
        start: int,
        seg_term: str,
        elem_sep: str,
    ) -> Tuple[str, List[str], int]:
        """Parse a BDS or BIN segment whose payload may contain delimiters."""
        seg_id = raw[start:start + 3]
        curr_pos = start + 4
        if seg_id == "BIN":
            elements, next_i = self._consume_length_and_payload(raw, curr_pos, seg_term, elem_sep)
            return seg_id, elements, next_i

        filter_end = raw.find(elem_sep, curr_pos)
        term_pos = raw.find(seg_term, curr_pos)
        if filter_end == -1 or (term_pos != -1 and term_pos < filter_end):
            val, next_i = self._read_until_terminator(raw, curr_pos, seg_term)
            return seg_id, [val], next_i

        tail_elems, next_i = self._consume_length_and_payload(raw, filter_end + 1, seg_term, elem_sep)
        return seg_id, [raw[curr_pos:filter_end], *tail_elems], next_i

    @staticmethod
    def _read_until_terminator(raw: str, start: int, seg_term: str) -> Tuple[str, int]:
        """Return text from `start` up to `seg_term` (or EOF) and the index immediately after it."""
        term_pos = raw.find(seg_term, start)
        if term_pos == -1:
            return raw[start:], len(raw)
        return raw[start:term_pos], term_pos + len(seg_term)

    @staticmethod
    def _slice_payload_by_bytes(raw: str, start: int, byte_len: int) -> Optional[Tuple[str, int]]:
        """Slice exactly `byte_len` UTF-8 bytes starting at char index `start`."""
        n = len(raw)
        if byte_len <= 0 or start >= n:
            return None
        # Every UTF-8 codepoint is >= 1 byte, so `byte_len` chars always cover >= `byte_len` bytes.
        window = raw[start:start + byte_len]
        if len(window) == byte_len and window.isascii():
            return window, start + byte_len
        try:
            encoded = window.encode("utf-8")
            if len(encoded) < byte_len:
                return None
            payload = encoded[:byte_len].decode("utf-8")
        except UnicodeError:
            return None
        return payload, start + len(payload)

    def _consume_length_and_payload(
        self,
        raw: str,
        curr_pos: int,
        seg_term: str,
        elem_sep: str,
    ) -> Tuple[List[str], int]:
        """Parse BDS/BIN byte-length and payload without over-reading multi-byte UTF-8 data."""
        n = len(raw)
        len_end = raw.find(elem_sep, curr_pos)
        term_pos = raw.find(seg_term, curr_pos)
        if len_end == -1 or (term_pos != -1 and term_pos < len_end):
            val, next_i = self._read_until_terminator(raw, curr_pos, seg_term)
            return [val], next_i

        len_str = raw[curr_pos:len_end]
        curr_pos = len_end + 1

        try:
            payload_len: Optional[int] = int(len_str.strip())
        except ValueError:
            payload_len = None

        if payload_len is not None and payload_len > 0:
            byte_slice = self._slice_payload_by_bytes(raw, curr_pos, payload_len)
            if byte_slice is not None:
                payload, end_pos = byte_slice
                # If byte-length stops before seg_term while char-length lands on seg_term, honor char-length
                if (
                    not raw.startswith(seg_term, end_pos)
                    and curr_pos + payload_len <= n
                    and raw.startswith(seg_term, curr_pos + payload_len)
                ):
                    end_pos = curr_pos + payload_len
                    payload = raw[curr_pos:end_pos]
                term_idx = raw.find(seg_term, end_pos)
                next_i = term_idx + len(seg_term) if term_idx != -1 else n
                return [len_str, payload], next_i

        term_idx = self._find_payload_segment_end(raw, curr_pos, seg_term)
        return [len_str, raw[curr_pos:term_idx]], min(term_idx + len(seg_term), n)

    def _find_payload_segment_end(self, raw: str, start_pos: int, seg_term: str) -> int:
        """Find the true segment terminator for embedded payload segments."""
        xml_close = "</ClinicalDocument>"
        xml_idx = raw.find(xml_close, start_pos)
        if xml_idx != -1:
            post_idx = raw.find(seg_term, xml_idx + len(xml_close))
            if post_idx != -1:
                return post_idx

        next_term = raw.find(seg_term, start_pos)
        return next_term if next_term != -1 else len(raw)
