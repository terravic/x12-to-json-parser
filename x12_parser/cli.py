"""
Command-Line Interface for X12-to-JSON Healthcare Parser.

Usage:
    python3 -m x12_parser.cli <input_file.x12> [--output <output_file.json>] [--pretty]
"""

import argparse
import json
import os
import stat
import sys
from typing import Any, Dict, Optional

from . import __version__
from .engine.base_parser import X12Parser


def read_x12_input(input_file: Optional[str], parser: argparse.ArgumentParser) -> str:
    """Read raw X12 EDI text from a regular file path or stdin."""
    if not input_file or input_file == "-":
        if sys.stdin.isatty():
            parser.print_help()
            sys.exit(1)
        return sys.stdin.read()

    try:
        with open(input_file, "r", encoding="utf-8", errors="replace") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise IsADirectoryError(input_file)
            return f.read()
    except OSError:
        print(f"Error: Input file not found or is not a regular file: {input_file}", file=sys.stderr)
        sys.exit(1)


def parse_x12_or_exit(raw_x12: str) -> Dict[str, Any]:
    """Parse raw X12 content or terminate the CLI with exit status 1."""
    try:
        return X12Parser.parse(raw_x12)
    except Exception as e:
        print(f"Error parsing X12 content: {e}", file=sys.stderr)
        sys.exit(1)


def _print_transaction_summary(tx_type: Optional[str], parsed_tx: Dict[str, Any]) -> None:
    if tx_type == "837":
        claims = parsed_tx.get("claims", [])
        print(f"     Claims Count: {len(claims)}")
        for claim in claims:
            print(f"     Claim ID: {claim.get('claim_id')}, Charge: ${claim.get('total_claim_charge_amount')}")
    elif tx_type == "835":
        claims = parsed_tx.get("claims", [])
        financial = parsed_tx.get("financial_information", {})
        print(f"     Payment Amount: ${financial.get('total_payment_amount')}, Method: {financial.get('payment_method')}")
        print(f"     Remittance Claims: {len(claims)}")
    elif tx_type == "277":
        req_att = parsed_tx.get("required_attachments", [])
        print(f"     Required Attachments Flagged: {len(req_att)}")
        for att in req_att:
            print(
                f"     - Type: {att.get('attachment_report_type_description')} "
                f"(Code: {att.get('attachment_report_type_code')}), "
                f"Transmission: {att.get('attachment_transmission_code')}"
            )
    elif tx_type == "275":
        clinical = parsed_tx.get("attached_clinical_data", {})
        meta = clinical.get("document_metadata", {})
        patient = clinical.get("patient_demographics", {})
        print(f"     Clinical C-CDA Title: {meta.get('title')}")
        print(f"     Patient: {patient.get('name', {}).get('full_name')} (DOB: {patient.get('date_of_birth')})")
        print(
            f"     Allergies: {len(clinical.get('allergies', []))}, "
            f"Medications: {len(clinical.get('medications', []))}, "
            f"Problems: {len(clinical.get('problems_and_diagnoses', []))}, "
            f"Vitals: {len(clinical.get('vital_signs', []))}"
        )


def _print_summary(parsed_data: Dict[str, Any]) -> None:
    print("=" * 60)
    print("X12 EDI PARSER SUMMARY REPORT")
    print("=" * 60)
    summary = parsed_data.get("summary", {})
    print(f"Total Segments:         {summary.get('total_segments_count')}")
    print(f"Functional Groups:      {summary.get('total_functional_groups_count')}")
    print(f"Transaction Sets:       {summary.get('total_transaction_sets_count')}")
    print("-" * 60)

    for g_idx, group in enumerate(parsed_data.get("functional_groups", []), start=1):
        print(f"Group #{g_idx}: Code={group.get('functional_identifier_code')} Version={group.get('version')}")
        for tx_idx, tx in enumerate(group.get("transaction_sets", []), start=1):
            tx_type = tx.get("transaction_type")
            tx_ctrl = tx.get("transaction_set_control_number")
            print(f"  -> Transaction #{tx_idx}: Type={tx_type} ControlNo={tx_ctrl}")
            _print_transaction_summary(tx_type, tx.get("parsed_transaction", {}))
    print("=" * 60)


def main():
    parser = argparse.ArgumentParser(
        description="EDI X12 (5010) to JSON Parser with HL7 C-CDA XML Integration."
    )
    parser.add_argument("input_file", nargs="?", help="Path to input X12 EDI raw file (or '-' for stdin)")
    parser.add_argument("-o", "--output", help="Path to write output JSON file (default: stdout)")
    parser.add_argument("--html", "--dashboard", dest="html_output", nargs="?", const="dashboard.html", help="Generate and save interactive HTML visual dashboard for this parsed file (e.g. --html claim_dashboard.html)")
    parser.add_argument("-p", "--pretty", action="store_true", default=True, help="Pretty print JSON output (default)")
    parser.add_argument("--compact", dest="pretty", action="store_false", help="Emit compact single-line JSON output")
    parser.add_argument("-s", "--summary", action="store_true", help="Print summary of parsed transaction sets")
    parser.add_argument("-v", "--version", action="version", version=f"x12-parser {__version__}")

    args = parser.parse_args()
    raw_x12 = read_x12_input(args.input_file, parser)
    parsed_data = parse_x12_or_exit(raw_x12)

    if args.summary:
        _print_summary(parsed_data)

    if args.html_output:
        file_title = os.path.basename(args.input_file) if args.input_file and args.input_file != "-" else "Parsed EDI Transaction"
        source_path = args.input_file if args.input_file and args.input_file != "-" else "stdin.x12"
        X12Parser.generate_dashboard(
            parsed_data,
            output_path=args.html_output,
            raw_x12=raw_x12,
            title=f"Dashboard - {file_title}",
            source_path=source_path,
        )
        print(f"Interactive Visual Dashboard successfully generated at: {args.html_output}")

    if args.output or (not args.summary and not args.html_output):
        indent = 2 if args.pretty else None
        json_out = json.dumps(parsed_data, indent=indent)
        if args.output:
            out_dir = os.path.dirname(os.path.abspath(args.output))
            os.makedirs(out_dir, exist_ok=True)
            with open(args.output, "w", encoding="utf-8") as f:
                f.write(json_out)
            print(f"Structured JSON output successfully written to: {args.output}")
        else:
            print(json_out)


if __name__ == "__main__":
    main()

