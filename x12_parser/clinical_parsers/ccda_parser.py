"""
C-CDA (Consolidated Clinical Document Architecture) XML Parser.

Extracts patient demographics, clinical document metadata, allergies,
medications, problems, vital signs, encounter summaries, and clinical notes
from standard HL7 C-CDA R2.1 / R1.1 XML documents.
"""

import base64
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

_LOINC_ALLERGIES = "48765-2"
_LOINC_MEDICATIONS = "10160-0"
_LOINC_PROBLEMS = "11450-4"
_LOINC_VITAL_SIGNS = "8716-3"
_LOINC_ENCOUNTERS = "46240-8"

_PROBLEM_STATUS_TEMPLATE_ROOTS = frozenset({
    "2.16.840.1.113883.10.20.22.4.6",  # Problem Status Observation
    "2.16.840.1.113883.10.20.22.4.5",  # Health Status Observation
})
_PROBLEM_STATUS_LOINC_CODES = frozenset({"33999-4", "11323-3"})
_DEMOGRAPHIC_CODE_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("gender", "administrativeGenderCode"),
    ("marital_status", "maritalStatusCode"),
    ("race", "raceCode"),
    ("ethnic_group", "ethnicGroupCode"),
)
_NOTE_SECTIONS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("chief_complaint_and_reason_for_visit", ("29299-5", "10154-3")),
    ("assessment_and_plan", ("51847-2",)),
    ("progress_note_medical_necessity_evaluation", ("11506-3", "28570-0")),
)


def _clean_tag(elem: ET.Element) -> str:
    """Return tag name without XML namespace."""
    tag = elem.tag
    idx = tag.rfind("}")
    return tag[idx + 1:] if idx != -1 else tag


def _get_element_text(elem: Optional[ET.Element]) -> str:
    """Recursively extract text from element and all children."""
    if elem is None:
        return ""
    return "".join(elem.itertext()).strip()


def _direct_children(parent: ET.Element, tag_name: str) -> List[ET.Element]:
    return [child for child in parent if _clean_tag(child) == tag_name]


class CCDAParser:
    """Parses C-CDA XML payloads into structured clinical JSON objects."""

    def __init__(self, xml_content: Union[str, bytes]):
        self.raw_content = self._prepare_content(xml_content)
        self.root: ET.Element = self._parse_xml()
        self._sections_by_loinc = self._index_sections(self.root)

    def _prepare_content(self, content: Union[str, bytes]) -> str:
        """Decode base64 or clean raw XML string."""
        if isinstance(content, bytes):
            stripped_bytes = content.strip()
            if not stripped_bytes.startswith(b"<"):
                try:
                    decoded = base64.b64decode(stripped_bytes)
                    if b"<" in decoded and b">" in decoded:
                        return decoded.decode("utf-8", errors="replace").strip()
                except Exception:
                    pass
            return stripped_bytes.decode("utf-8", errors="replace")

        content = content.strip()
        if not content.startswith("<"):
            try:
                decoded_str = base64.b64decode(content).decode("utf-8", errors="replace")
                if "<" in decoded_str and ">" in decoded_str:
                    return decoded_str.strip()
            except Exception:
                pass
        return content

    def _parse_xml(self) -> ET.Element:
        """Parse XML string into ElementTree."""
        try:
            clean_xml = self.raw_content
            xml_start = clean_xml.find("<?xml")
            if xml_start == -1:
                xml_start = clean_xml.find("<ClinicalDocument")
            if xml_start != -1:
                clean_xml = clean_xml[xml_start:]
            return ET.fromstring(clean_xml)
        except Exception as e:
            raise ValueError(f"Failed to parse C-CDA XML: {e}")

    def _index_sections(self, root: ET.Element) -> Dict[str, ET.Element]:
        sections: Dict[str, ET.Element] = {}
        for sec in self._find_all_descendants_by_tag(root, "section"):
            code = self._child_attr(sec, "code", "code")
            if code:
                sections.setdefault(code, sec)
        return sections

    def _find_child_by_tag(self, parent: Optional[ET.Element], tag_name: str) -> Optional[ET.Element]:
        """Find immediate child matching local tag name."""
        if parent is None:
            return None
        for child in parent:
            if _clean_tag(child) == tag_name:
                return child
        return None

    def _find_child_path(self, parent: Optional[ET.Element], *tags: str) -> Optional[ET.Element]:
        current = parent
        for tag in tags:
            current = self._find_child_by_tag(current, tag)
            if current is None:
                return None
        return current

    def _child_attr(self, parent: Optional[ET.Element], tag_name: str, attr: str, default: str = "") -> str:
        child = self._find_child_by_tag(parent, tag_name)
        return child.attrib.get(attr, default) if child is not None else default

    def _find_descendant_by_tag(self, parent: ET.Element, tag_name: str) -> Optional[ET.Element]:
        """Find first descendant matching local tag name."""
        for elem in parent.iter():
            if _clean_tag(elem) == tag_name:
                return elem
        return None

    def _find_all_descendants_by_tag(self, parent: ET.Element, tag_name: str) -> List[ET.Element]:
        """Find all descendants matching local tag name."""
        return [elem for elem in parent.iter() if _clean_tag(elem) == tag_name]

    def _parse_section_entries(
        self,
        loinc_code: str,
        parse_entry: Callable[[ET.Element], List[Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        sec = self._get_section_by_loinc(loinc_code)
        if sec is None:
            return []
        items: List[Dict[str, Any]] = []
        for entry in _direct_children(sec, "entry"):
            items.extend(parse_entry(entry))
        if not items:
            text_elem = self._find_child_by_tag(sec, "text")
            if text_elem is not None:
                items.append({"narrative_summary": _get_element_text(text_elem)})
        return items

    def parse(self) -> Dict[str, Any]:
        """Main entry point to parse C-CDA document into structured clinical JSON."""
        return {
            "document_metadata": self._parse_metadata(),
            "patient_demographics": self._parse_patient_demographics(),
            "allergies": self._parse_allergies(),
            "medications": self._parse_medications(),
            "problems_and_diagnoses": self._parse_problems(),
            "vital_signs": self._parse_vital_signs(),
            "encounters": self._parse_encounters(),
            "clinical_notes_and_evaluations": self._parse_clinical_notes(),
        }

    def _parse_metadata(self) -> Dict[str, Any]:
        """Extract document header metadata."""
        root = self.root
        title_elem = self._find_child_by_tag(root, "title")
        title = _get_element_text(title_elem) if title_elem is not None else "Clinical Document"
        doc_id_elem = self._find_child_by_tag(root, "id")
        doc_id = {
            "root": doc_id_elem.attrib.get("root", "") if doc_id_elem is not None else "",
            "extension": doc_id_elem.attrib.get("extension", "") if doc_id_elem is not None else "",
        }

        author_info: Dict[str, Any] = {}
        assigned_author = self._find_child_path(root, "author", "assignedAuthor")
        if assigned_author is not None:
            name_elem = self._find_child_path(assigned_author, "assignedPerson", "name")
            if name_elem is not None:
                author_info["name"] = self._parse_name_element(name_elem)
            org_elem = self._find_child_by_tag(assigned_author, "representedOrganization")
            if org_elem is not None:
                author_info["organization"] = _get_element_text(self._find_child_by_tag(org_elem, "name"))

        custodian_info: Dict[str, Any] = {}
        custodian_elem = self._find_child_by_tag(root, "custodian")
        if custodian_elem is not None:
            assigned_cust = self._find_descendant_by_tag(custodian_elem, "representedCustodianOrganization")
            if assigned_cust is not None:
                custodian_info["organization_name"] = _get_element_text(self._find_child_by_tag(assigned_cust, "name"))
                addr_elem = self._find_child_by_tag(assigned_cust, "addr")
                if addr_elem is not None:
                    custodian_info["address"] = self._parse_address_element(addr_elem)

        return {
            "title": title,
            "document_id": doc_id,
            "effective_date": self._child_attr(root, "effectiveTime", "value"),
            "confidentiality_code": self._child_attr(root, "confidentialityCode", "code", "N"),
            "language_code": self._child_attr(root, "languageCode", "code", "en-US"),
            "author": author_info,
            "custodian": custodian_info,
        }

    def _parse_patient_demographics(self) -> Dict[str, Any]:
        """Extract patient demographics from recordTarget."""
        patient_role = self._find_child_path(self.root, "recordTarget", "patientRole")
        if patient_role is None:
            return {}

        id_elem = self._find_child_by_tag(patient_role, "id")
        addr_elem = self._find_child_by_tag(patient_role, "addr")
        patient_elem = self._find_child_by_tag(patient_role, "patient")
        name_elem = self._find_child_by_tag(patient_elem, "name")

        coded_fields = {}
        for output_key, tag_name in _DEMOGRAPHIC_CODE_FIELDS:
            elem = self._find_child_by_tag(patient_elem, tag_name)
            coded_fields[output_key] = (
                elem.attrib.get("displayName") or elem.attrib.get("code", "")
                if elem is not None
                else ""
            )

        return {
            "patient_identifier": id_elem.attrib.get("extension", "") if id_elem is not None else "",
            "patient_identifier_root": id_elem.attrib.get("root", "") if id_elem is not None else "",
            "name": self._parse_name_element(name_elem) if name_elem is not None else {},
            "date_of_birth": self._child_attr(patient_elem, "birthTime", "value"),
            **coded_fields,
            "address": self._parse_address_element(addr_elem) if addr_elem is not None else {},
            "telecom": self._child_attr(patient_role, "telecom", "value"),
        }

    def _parse_name_element(self, name_elem: ET.Element) -> Dict[str, str]:
        """Extract structured name components from <name> tag."""
        given_names = [_get_element_text(child) for child in _direct_children(name_elem, "given")]
        family = _get_element_text(self._find_child_by_tag(name_elem, "family"))
        prefix = _get_element_text(self._find_child_by_tag(name_elem, "prefix"))
        suffix = _get_element_text(self._find_child_by_tag(name_elem, "suffix"))

        first_name = given_names[0] if given_names else ""
        middle_name = " ".join(given_names[1:]) if len(given_names) > 1 else ""
        full_name = " ".join(f"{prefix} {first_name} {middle_name} {family} {suffix}".split())

        return {
            "full_name": full_name,
            "first_name": first_name,
            "middle_name": middle_name,
            "family_name": family,
            "prefix": prefix,
            "suffix": suffix,
        }

    def _parse_address_element(self, addr_elem: ET.Element) -> Dict[str, str]:
        """Extract address lines, city, state, postal code."""
        street_lines = [_get_element_text(child) for child in _direct_children(addr_elem, "streetAddressLine")]
        country_elem = self._find_child_by_tag(addr_elem, "country")
        country = _get_element_text(country_elem) if country_elem is not None else "USA"

        return {
            "street_address": ", ".join(street_lines) if street_lines else "",
            "city": _get_element_text(self._find_child_by_tag(addr_elem, "city")),
            "state": _get_element_text(self._find_child_by_tag(addr_elem, "state")),
            "postal_code": _get_element_text(self._find_child_by_tag(addr_elem, "postalCode")),
            "country": country,
        }

    def _get_section_by_loinc(self, loinc_code: str) -> Optional[ET.Element]:
        """Locate section element matching a specific LOINC code."""
        return self._sections_by_loinc.get(loinc_code)

    def _parse_allergies(self) -> List[Dict[str, Any]]:
        """Parse Allergies and Adverse Reactions section (LOINC 48765-2)."""
        def _parse_entry(entry: ET.Element) -> List[Dict[str, Any]]:
            act_status = "active"
            for act in self._find_all_descendants_by_tag(entry, "act"):
                st = self._find_child_by_tag(act, "statusCode")
                if st is not None:
                    act_status = st.attrib.get("code", "active")

            items: List[Dict[str, Any]] = []
            for obs in self._find_all_descendants_by_tag(entry, "observation"):
                substance_name = ""
                substance_code = ""
                code_system = ""
                reaction = ""
                severity = ""

                for pe in self._find_all_descendants_by_tag(obs, "playingEntity"):
                    code_elem = self._find_child_by_tag(pe, "code")
                    if code_elem is not None:
                        substance_name = code_elem.attrib.get("displayName", "")
                        substance_code = code_elem.attrib.get("code", "")
                        code_system = code_elem.attrib.get("codeSystemName", "RxNorm")

                for er in self._find_all_descendants_by_tag(obs, "entryRelationship"):
                    for inner_obs in self._find_all_descendants_by_tag(er, "observation"):
                        disp = self._child_attr(inner_obs, "value", "displayName")
                        if disp in ("Mild", "Moderate", "Severe"):
                            severity = disp
                        elif disp:
                            reaction = disp

                if substance_name or reaction:
                    items.append({
                        "substance": substance_name or "Allergen",
                        "code": substance_code,
                        "code_system": code_system,
                        "status": act_status,
                        "reaction": reaction,
                        "severity": severity,
                    })
            return items

        return self._parse_section_entries(_LOINC_ALLERGIES, _parse_entry)

    def _parse_medications(self) -> List[Dict[str, Any]]:
        """Parse Medications section (LOINC 10160-0)."""
        def _parse_entry(entry: ET.Element) -> List[Dict[str, Any]]:
            items: List[Dict[str, Any]] = []
            for sub_adm in self._find_all_descendants_by_tag(entry, "substanceAdministration"):
                med_name = ""
                rxnorm_code = ""
                for mat in self._find_all_descendants_by_tag(sub_adm, "manufacturedMaterial"):
                    code_elem = self._find_child_by_tag(mat, "code")
                    if code_elem is not None:
                        med_name = code_elem.attrib.get("displayName", "")
                        rxnorm_code = code_elem.attrib.get("code", "")

                dose_elem = self._find_child_by_tag(sub_adm, "doseQuantity")
                dose = (
                    f"{dose_elem.attrib.get('value', '')} {dose_elem.attrib.get('unit', '')}".strip()
                    if dose_elem is not None
                    else ""
                )
                instructions = _get_element_text(self._find_child_by_tag(sub_adm, "text"))
                eff_time = self._find_child_by_tag(sub_adm, "effectiveTime")
                items.append({
                    "medication_name": med_name or instructions or "Medication",
                    "rxnorm_code": rxnorm_code,
                    "dose": dose,
                    "route": self._child_attr(sub_adm, "routeCode", "displayName"),
                    "instructions": instructions,
                    "status": self._child_attr(sub_adm, "statusCode", "code", "active"),
                    "start_date": self._child_attr(eff_time, "low", "value"),
                    "end_date": self._child_attr(eff_time, "high", "value"),
                })
            return items

        return self._parse_section_entries(_LOINC_MEDICATIONS, _parse_entry)

    def _find_top_level_observations(self, elem: ET.Element) -> List[ET.Element]:
        """Collect top-level <observation> elements inside an entry without descending into nested observations."""
        found: List[ET.Element] = []
        for child in elem:
            if _clean_tag(child) == "observation":
                found.append(child)
            else:
                found.extend(self._find_top_level_observations(child))
        return found

    def _parse_problems(self) -> List[Dict[str, Any]]:
        """Parse Problems and Diagnoses section (LOINC 11450-4)."""
        def _parse_entry(entry: ET.Element) -> List[Dict[str, Any]]:
            items: List[Dict[str, Any]] = []
            for obs in self._find_top_level_observations(entry):
                template_roots = {t.attrib.get("root", "") for t in _direct_children(obs, "templateId")}
                obs_code = self._child_attr(obs, "code", "code")
                if template_roots & _PROBLEM_STATUS_TEMPLATE_ROOTS or obs_code in _PROBLEM_STATUS_LOINC_CODES:
                    continue

                val_elem = self._find_child_by_tag(obs, "value")
                if val_elem is None or not val_elem.attrib.get("code"):
                    continue

                onset_date = ""
                eff_time = self._find_child_by_tag(obs, "effectiveTime")
                if eff_time is not None:
                    low = self._find_child_by_tag(eff_time, "low")
                    onset_date = low.attrib.get("value", "") if low is not None else eff_time.attrib.get("value", "")

                status = "Active"
                for val_node in self._find_all_descendants_by_tag(obs, "value"):
                    disp = val_node.attrib.get("displayName")
                    if disp in ("Active", "Resolved", "Inactive"):
                        status = disp

                items.append({
                    "problem_name": val_elem.attrib.get("displayName", "") or "Condition",
                    "code": val_elem.attrib.get("code", ""),
                    "code_system": val_elem.attrib.get("codeSystemName", "ICD-10-CM"),
                    "status": status,
                    "onset_date": onset_date,
                })
            return items

        return self._parse_section_entries(_LOINC_PROBLEMS, _parse_entry)

    def _parse_vital_signs(self) -> List[Dict[str, Any]]:
        """Parse Vital Signs section (LOINC 8716-3)."""
        def _parse_entry(entry: ET.Element) -> List[Dict[str, Any]]:
            items: List[Dict[str, Any]] = []
            for obs in self._find_all_descendants_by_tag(entry, "observation"):
                code_elem = self._find_child_by_tag(obs, "code")
                val_elem = self._find_child_by_tag(obs, "value")
                if code_elem is None or val_elem is None:
                    continue
                test_name = code_elem.attrib.get("displayName", "")
                val = val_elem.attrib.get("value", "")
                if test_name or val:
                    items.append({
                        "measurement_name": test_name or "Vital Sign",
                        "loinc_code": code_elem.attrib.get("code", ""),
                        "value": val,
                        "unit": val_elem.attrib.get("unit", ""),
                        "recorded_date": self._child_attr(obs, "effectiveTime", "value"),
                    })
            return items

        return self._parse_section_entries(_LOINC_VITAL_SIGNS, _parse_entry)

    def _parse_encounters(self) -> List[Dict[str, Any]]:
        """Parse Encounters section (LOINC 46240-8)."""
        def _parse_entry(entry: ET.Element) -> List[Dict[str, Any]]:
            items: List[Dict[str, Any]] = []
            for enc in self._find_all_descendants_by_tag(entry, "encounter"):
                code_elem = self._find_child_by_tag(enc, "code")
                provider_name = ""
                for person in self._find_all_descendants_by_tag(enc, "assignedPerson"):
                    name_elem = self._find_child_by_tag(person, "name")
                    if name_elem is not None:
                        provider_name = self._parse_name_element(name_elem)["full_name"]

                items.append({
                    "encounter_type": code_elem.attrib.get("displayName", "") if code_elem is not None else "Encounter",
                    "cpt_or_snomed_code": code_elem.attrib.get("code", "") if code_elem is not None else "",
                    "date": self._child_attr(enc, "effectiveTime", "value"),
                    "attending_provider": provider_name,
                })
            return items

        return self._parse_section_entries(_LOINC_ENCOUNTERS, _parse_entry)

    def _parse_clinical_notes(self) -> Dict[str, Any]:
        """Extract Chief Complaint, Assessment & Plan, Progress Notes, and Medical Necessity justification."""
        notes: Dict[str, Any] = {}
        for output_key, loinc_codes in _NOTE_SECTIONS:
            sec = next((s for code in loinc_codes if (s := self._get_section_by_loinc(code)) is not None), None)
            text_elem = self._find_child_by_tag(sec, "text")
            if text_elem is not None:
                notes[output_key] = _get_element_text(text_elem)
        return notes
