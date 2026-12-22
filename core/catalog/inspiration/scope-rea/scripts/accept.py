#!/usr/bin/env python3
"""
Acceptance validator for scope-rea REA static source analysis.
Validates outputs against fixture expectations without executing target code.

Usage: python3 accept.py --outputs <output_directory>
Exit 0 if all checks pass, exit 1 otherwise.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path


def check_file_exists(path: Path, name: str) -> bool:
    """Check if a required file exists."""
    if not path.exists():
        print(f"❌ FAIL: {name} does not exist at {path}")
        return False
    print(f"✓ PASS: {name} exists")
    return True


def check_artifact_json(outputs_dir: Path) -> bool:
    """Check REA artifact JSON structure and content."""
    all_pass = True

    # Find artifact files - check both artifacts/ subdirectory and outputs root
    artifact_files = list(outputs_dir.glob("art_*.json"))
    if not artifact_files:
        artifacts_dir = outputs_dir / "artifacts"
        if artifacts_dir.exists():
            artifact_files = list(artifacts_dir.glob("art_*.json"))

    # Also check for markdown artifacts
    md_artifacts = list(outputs_dir.glob("art_*.md"))
    if md_artifacts:
        print(f"✓ PASS: Found {len(md_artifacts)} markdown artifact(s)")
        # Check content
        for art in md_artifacts:
            try:
                content = art.read_text(encoding='utf-8')
                # Should mention source files
                required_files = ['entry.mjs', 'checkout.mjs', 'shared.mjs']
                missing = [f for f in required_files if f not in content]
                if not missing:
                    print(f"✓ PASS: {art.name} mentions all 3 source files")
                else:
                    print(f"❌ FAIL: {art.name} missing file references: {missing}")
                    all_pass = False

                # Should have line citations
                if ':' in content and any(c.isdigit() for c in content):
                    print(f"✓ PASS: {art.name} contains line citations")
                else:
                    print(f"⚠ WARNING: {art.name} may lack line citations")
            except:
                pass
        return all_pass

    if not artifact_files:
        print("❌ FAIL: No artifact JSON (art_*.json) or markdown (art_*.md) found")
        return False

    print(f"✓ PASS: Found {len(artifact_files)} artifact file(s)")

    # Check the main artifact
    artifact_path = artifact_files[0]
    try:
        with open(artifact_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        # Check required top-level fields
        required_fields = ['type', 'metadata']
        for field in required_fields:
            if field not in data:
                print(f"❌ FAIL: Artifact missing required field: {field}")
                all_pass = False
            else:
                print(f"✓ PASS: Artifact has field: {field}")

        # Check metadata
        if 'metadata' in data:
            meta = data['metadata']

            # Check for evidence ID
            if 'evidence_id' in meta:
                eid = meta['evidence_id']
                if eid.startswith('ev_') and len(eid) > 10:
                    print(f"✓ PASS: Evidence ID present: {eid[:20]}...")
                else:
                    print(f"❌ FAIL: Invalid evidence ID format: {eid}")
                    all_pass = False

            # Check for application graph
            if 'application_graph_id' in meta:
                gid = meta['application_graph_id']
                if gid.startswith('jag_') and len(gid) > 10:
                    print(f"✓ PASS: Application graph ID present: {gid[:20]}...")
                else:
                    print(f"❌ FAIL: Invalid application graph ID: {gid}")
                    all_pass = False

            # Check statistics
            if 'statistics' in meta:
                stats = meta['statistics']

                # Must have parsed at least 3 files (entry, checkout, shared)
                if 'parsed_javascript_files' in stats:
                    parsed = stats['parsed_javascript_files']
                    if parsed >= 3:
                        print(f"✓ PASS: Parsed {parsed} JavaScript files (≥3)")
                    else:
                        print(f"❌ FAIL: Only parsed {parsed} files, expected ≥3")
                        all_pass = False

                # Must have findings
                if 'findings' in stats:
                    findings = stats['findings']
                    if findings > 0:
                        print(f"✓ PASS: Has {findings} findings")
                    else:
                        print(f"❌ FAIL: No findings reported")
                        all_pass = False

        # Check content structure
        if 'content' in data:
            content = data['content']

            # For REA analysis, we expect analysis results
            if isinstance(content, dict):
                print("✓ PASS: Artifact content is structured data")

                # Check for file references
                if 'files' in content or 'modules' in content or 'file_graph' in content:
                    print("✓ PASS: Artifact contains file/module references")
                else:
                    print("⚠ WARNING: No file/module references found in content")
            elif isinstance(content, str):
                # If it's text, it should mention the source files
                required_files = ['entry.mjs', 'checkout.mjs', 'shared.mjs']
                missing = [f for f in required_files if f not in content]
                if not missing:
                    print(f"✓ PASS: All 3 source files mentioned in artifact")
                else:
                    print(f"❌ FAIL: Missing file references: {missing}")
                    all_pass = False

    except json.JSONDecodeError as e:
        print(f"❌ FAIL: Invalid JSON in artifact: {e}")
        return False
    except Exception as e:
        print(f"❌ FAIL: Error reading artifact: {e}")
        return False

    return all_pass


def check_source_file_hashes(outputs_dir: Path) -> bool:
    """Verify SHA256 hashes of source files if they are referenced."""
    all_pass = True

    # Expected hashes from catalog fixture
    expected_hashes = {
        'entry.mjs': 'c620a046f32bf85c0c8df9ec97b764bf4b1c6ca9e7d4a4c231a71bc0141202d0',
        'checkout.mjs': '1628ec7cfa4d4530cd8bc0fadf8fc075303bfe193e94158f5f564296916008f8',
        'shared.mjs': '3f57ad7060ec8ad2143bd28671f1347e44ee0a6ab5f3eeeb2d87294b313e33fa'
    }

    # Look for any JSON files that might contain file hashes
    for json_file in outputs_dir.rglob('*.json'):
        try:
            with open(json_file, 'r', encoding='utf-8') as f:
                data = json.load(f)

            # Recursively search for file_graph or similar structures
            def find_hashes(obj, path=""):
                if isinstance(obj, dict):
                    # Check if this looks like a file entry with hash
                    if 'file' in obj and 'sha256' in obj:
                        filename = obj['file']
                        if isinstance(filename, str):
                            # Extract just the filename
                            base = filename.split('/')[-1]
                            if base in expected_hashes:
                                actual_hash = obj['sha256']
                                expected_hash = expected_hashes[base]
                                if actual_hash == expected_hash:
                                    print(f"✓ PASS: {base} hash matches: {actual_hash[:16]}...")
                                else:
                                    print(f"❌ FAIL: {base} hash mismatch")
                                    print(f"  Expected: {expected_hash}")
                                    print(f"  Got:      {actual_hash}")
                                    return False

                    # Recurse into dict values
                    for k, v in obj.items():
                        if not find_hashes(v, f"{path}.{k}"):
                            return False
                elif isinstance(obj, list):
                    for i, item in enumerate(obj):
                        if not find_hashes(item, f"{path}[{i}]"):
                            return False
                return True

            find_hashes(data)
        except:
            continue

    return all_pass


def check_static_analysis_claims(outputs_dir: Path) -> bool:
    """Verify that outputs correctly claim static-only analysis."""
    all_pass = True

    # Check all JSON and text files for correct disclaimers
    checked_files = 0

    for file_path in outputs_dir.rglob('*'):
        if not file_path.is_file():
            continue

        if file_path.suffix in ['.json', '.md', '.txt']:
            try:
                content = file_path.read_text(encoding='utf-8')
                checked_files += 1

                # Should mention static/source analysis
                has_static_mention = any(term in content.lower() for term in [
                    'static', 'source', 'text_only', 'source_text_only'
                ])

                # Should NOT claim runtime observation if it's static-only
                if 'runtime_observed' in content:
                    if '"runtime_observed": false' in content or '"runtime_observed":false' in content:
                        print(f"✓ PASS: {file_path.name} correctly claims runtime_observed: false")
                    elif '"runtime_observed": true' in content or '"runtime_observed":true' in content:
                        print(f"❌ FAIL: {file_path.name} incorrectly claims runtime observation")
                        all_pass = False

                # Should NOT claim target was executed
                if 'target_executed' in content:
                    if '"target_executed": false' in content or '"target_executed":false' in content:
                        print(f"✓ PASS: {file_path.name} correctly claims target_executed: false")
                    elif '"target_executed": true' in content or '"target_executed":true' in content:
                        print(f"❌ FAIL: {file_path.name} incorrectly claims target was executed")
                        all_pass = False

            except:
                continue

    if checked_files > 0:
        print(f"✓ PASS: Checked {checked_files} output files for static analysis claims")

    return all_pass


def check_line_citations(outputs_dir: Path) -> bool:
    """Verify that analysis includes file and line number citations."""
    all_pass = True
    found_citations = False

    # Check markdown artifacts first
    import re
    md_artifacts = list(outputs_dir.glob("art_*.md"))
    for md_file in md_artifacts:
        try:
            content = md_file.read_text(encoding='utf-8')
            # Look for line number patterns like "entry:3", "checkout:3/5", "L5", ":10"
            if re.search(r'(?:entry|checkout|shared|\.mjs)[:\s]+\d+', content, re.IGNORECASE) or \
               re.search(r'L\d+|line\s+\d+|:\d+', content, re.IGNORECASE):
                found_citations = True
                print(f"✓ PASS: Found line citations in {md_file.name}")
                break
        except:
            continue

    # Look for evidence with line numbers
    if not found_citations:
        for json_file in outputs_dir.rglob('*.json'):
            try:
                with open(json_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)

                # Look for evidence array with line citations
                def check_citations(obj):
                    nonlocal found_citations
                    if isinstance(obj, dict):
                        # Check if this is an evidence entry with file and line
                        if 'file' in obj and 'line' in obj:
                            found_citations = True
                            return True
                        for v in obj.values():
                            if check_citations(v):
                                return True
                    elif isinstance(obj, list):
                        for item in obj:
                            if check_citations(item):
                                return True
                    return False

                if check_citations(data):
                    print("✓ PASS: Found file and line citations in JSON analysis output")
                    break

            except:
                continue

    if not found_citations:
        print("❌ FAIL: No file and line citations found")
        all_pass = False

    return all_pass

    return all_pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--outputs', type=Path, required=True,
                        help='Directory containing run outputs to validate')
    args = parser.parse_args()

    outputs_dir = args.outputs
    if not outputs_dir.exists():
        print(f"❌ FAIL: Output directory does not exist: {outputs_dir}")
        return 1

    print(f"Validating outputs in: {outputs_dir}\n")

    all_checks_passed = True

    # Check 1: Validate artifact structure
    print("\n--- Checking artifact structure ---")
    if not check_artifact_json(outputs_dir):
        all_checks_passed = False

    # Check 2: Verify source file hashes if present
    print("\n--- Checking source file hashes ---")
    if not check_source_file_hashes(outputs_dir):
        all_checks_passed = False

    # Check 3: Verify static-only analysis claims
    print("\n--- Checking static analysis claims ---")
    if not check_static_analysis_claims(outputs_dir):
        all_checks_passed = False

    # Check 4: Verify line citations exist
    print("\n--- Checking line citations ---")
    if not check_line_citations(outputs_dir):
        all_checks_passed = False

    # Summary
    print("\n" + "="*60)
    if all_checks_passed:
        print("✓ ALL CHECKS PASSED")
        return 0
    else:
        print("❌ SOME CHECKS FAILED")
        return 1


if __name__ == '__main__':
    sys.exit(main())
