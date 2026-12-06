#!/usr/bin/env python3
"""
Deterministic STEM Entity & Fact Lock + Reversible Placeholder Shield.

Guarantees ZERO numerical, unit, citation, equation-reference, hardware-identifier,
or critical technical-term distortion across prose naturalisation passes, while also
blocking fabricated statistics/years/percentages that did not appear in the source.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

# Patterns for immutable STEM tokens (order matters: longest / most specific first)
SCI_NUM_UNIT_RE = re.compile(
    r"(?:[+\-−±]?\s*\d+(?:,\d{3})*(?:\.\d+)?(?:\s*[×x]\s*10[\^⁻\-]?\d+)?)"
    r"(?:\s*(?:to|–|-)\s*[+\-−±]?\d+(?:,\d{3})*(?:\.\d+)?)?"
    r"(?:\s*(?:°|%|kΩ|MΩ|Ω·m|Ω|mV|kV|V|mA|MA/m[²2]|A/m[²2]|A/m|A|S/m|S|mm|cm|µm|μm|um|m/s|rad/\(s·mm\)|rad/mm|rad/s|Hz|kHz|MHz|ms|µs|s|N·m|N|kg|g|W|mW|pts|bit|-bit|h|°C|K)\b)?",
    flags=re.UNICODE,
)

# Standalone numeric values (normalized; avoids treating range hyphens like "2-5" as negative)
NUMBER_RE = re.compile(r"(?<![A-Za-z_])((?:(?<![0-9])[+\-−±])?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][+\-]?\d+)?)")

# Exact figure / table / eq / section references
REF_RE = re.compile(
    r"\b(?:Figures?|Figs?\.?|Tables?|Equations?|Eqs?\.?|Sections?|Secs?\.?|Appendix)\s*(?:\(\d+[a-z]?\)|\d+(?:\.\d+)*[a-z]?(?:\s*[–\-]\s*\d+[a-z]?)?)",
    flags=re.I,
)

# IEEE bracketed citations like [1], [15]
CITE_RE = re.compile(r"\[\d+(?:\s*,\s*\d+)*\]")

# Hardware / firmware / code identifiers (ALL_CAPS with underscores, mixed-case part numbers)
IDENT_RE = re.compile(
    r"\b(?:[A-Z][A-Z0-9]*_[A-Z0-9_]+|[A-Z]{2,}\d+[A-Z0-9\-]*|[A-Z][a-z]*\d+[A-Z]+\d*)\b"
)

CONFOUNDER_TERMS = [
    ("conductivity", "conductance"),
    ("resistivity", "resistance"),
    ("potential", "possible"),
    ("vertical", "perpendicular"),
    ("antisymmetric", "asymmetric"),
    ("equipotential", "equal potential"),
    ("unipolar", "bipolar"),
    ("monotonic", "monotone"),
    ("fringing", "border"),
]

UNIT_CASE_TRAPS = [
    (re.compile(r"\b\d+(?:\.\d+)?\s*M/s\b"), "Uppercase M/s (mega/s) instead of m/s"),
    (re.compile(r"\b\d+(?:\.\d+)?\s*MM\b"), "Uppercase MM instead of mm"),
    (re.compile(r"\b\d+(?:\.\d+)?\s*MS\b"), "Uppercase MS instead of ms"),
    (re.compile(r"\b\d+(?:\.\d+)?\s*MV\b"), "Uppercase MV (megavolt) - verify if mV intended"),
    (re.compile(r"\b\d+(?:\.\d+)?\s*MA\b(?!/)"), "Uppercase MA (megaamp) - verify if mA intended"),
]

US_VS_UK_SPELLING = [
    ("color", "colour"),
    ("center", "centre"),
    ("centered", "centred"),
    ("centerline", "centreline"),
    ("normalize", "normalise"),
    ("normalized", "normalised"),
    ("normalizing", "normalising"),
    ("behavior", "behaviour"),
    ("modeling", "modelling"),
    ("modeled", "modelled"),
    ("analog", "analogue"),
    ("discretize", "discretise"),
    ("discretizes", "discretises"),
    ("quantization", "quantisation"),
    ("optimize", "optimise"),
    ("linearize", "linearise"),
    ("characterize", "characterise"),
]

NUM_WORDS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
    "ten": "10", "eleven": "11", "twelve": "12", "thirteen": "13",
    "fourteen": "14", "fifteen": "15", "sixteen": "16", "seventeen": "17",
    "eighteen": "18", "nineteen": "19", "twenty": "20", "thirty": "30",
    "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70",
    "eighty": "80", "ninety": "90", "hundred": "100", "thousand": "1000",
}
_NUM_WORD_RE = re.compile(r"\b(" + "|".join(NUM_WORDS.keys()) + r")\b", re.I)


def _norm_num(s: str) -> str:
    return s.replace(",", "").replace("−", "-").strip()


def _written_num_set(text: str) -> set[str]:
    return {NUM_WORDS[m.group(1).lower()] for m in _NUM_WORD_RE.finditer(text)}


def extract_entities(text: str) -> dict[str, Counter]:
    cites = CITE_RE.findall(text)
    no_cite = CITE_RE.sub(" ", text)

    refs = [re.sub(r"\s+", " ", r.strip()) for r in REF_RE.findall(no_cite)]
    idents = IDENT_RE.findall(no_cite)

    no_ref = REF_RE.sub(" ", no_cite)
    no_id = IDENT_RE.sub(" ", no_ref)
    nums = [_norm_num(m) for m in NUMBER_RE.findall(no_id)]

    unit_pairs = re.findall(
        r"(\d+(?:\.\d+)?)\s*(kΩ|MΩ|Ω·m|Ω|mV|kV|V|mA|MA/m[²2]|A/m[²2]|A/m|S/m|mm|cm|µm|μm|m/s|rad/s|kHz|MHz|Hz|ms|µs)\b",
        no_id,
    )
    units_counter = Counter(f"{n} {u}" for n, u in unit_pairs)

    return {
        "numbers": Counter(nums),
        "units": units_counter,
        "refs": Counter(refs),
        "citations": Counter(cites),
        "identifiers": Counter(idents),
    }


def verify_fidelity(before: str, after: str, uk_spelling: bool = True) -> dict[str, Any]:
    e_before = extract_entities(before)
    e_after = extract_entities(after)
    before_word_nums = _written_num_set(before)
    after_word_nums = _written_num_set(after)

    issues: list[dict[str, str]] = []

    for cat in ("numbers", "refs", "citations", "identifiers"):
        missing = e_before[cat] - e_after[cat]
        added = e_after[cat] - e_before[cat]
        for k, cnt in missing.items():
            if cat == "refs":
                num_m = re.search(r"\d+(?:\.\d+)*", k)
                if num_m and any(num_m.group(0) in ak for ak in e_after["refs"]):
                    continue
            if cat == "numbers" and k in after_word_nums:
                continue
            issues.append({"severity": "ERROR", "type": f"missing_{cat}", "detail": f"Missing {cat[:-1]}: '{k}' (×{cnt})"})
        for k, cnt in added.items():
            if cat == "refs":
                num_m = re.search(r"\d+(?:\.\d+)*", k)
                if num_m and any(num_m.group(0) in bk for bk in e_before["refs"]):
                    continue
            if cat == "numbers" and k in before_word_nums:
                continue
            if cat == "numbers" and k in {"1", "2", "3"}:
                issues.append({"severity": "WARN", "type": f"added_{cat}", "detail": f"Unexpected added {cat[:-1]}: '{k}' (×{cnt})"})
            elif cat in ("numbers", "citations"):
                issues.append({"severity": "ERROR", "type": f"fabricated_{cat}", "detail": f"Fabricated {cat[:-1]} not in source: '{k}' (×{cnt})"})
            else:
                issues.append({"severity": "WARN", "type": f"added_{cat}", "detail": f"Unexpected added {cat[:-1]}: '{k}' (×{cnt})"})

    for pair, _ in (e_before["units"] - e_after["units"]).items():
        issues.append({"severity": "ERROR", "type": "unit_changed", "detail": f"Number+unit altered or lost: '{pair}'"})

    for pat, msg in UNIT_CASE_TRAPS:
        if pat.search(after) and not pat.search(before):
            issues.append({"severity": "ERROR", "type": "unit_case_trap", "detail": msg})

    b_low, a_low = before.lower(), after.lower()
    is_ee_physics = bool(
        re.search(
            r"\b(?:voltage|volt|electric|electrode|charge|field|capacit|conductiv|resistiv|boundary|laplace|poisson|equipotential)\b",
            b_low,
        )
    )
    for term_a, term_b in CONFOUNDER_TERMS:
        if term_a == "potential" and not is_ee_physics:
            continue
        if re.search(rf"\b{re.escape(term_a)}\b", b_low) and not re.search(rf"\b{re.escape(term_a)}\b", a_low):
            if re.search(rf"\b{re.escape(term_b)}\b", a_low):
                issues.append({
                    "severity": "ERROR",
                    "type": "term_confusion",
                    "detail": f"Dangerous STEM term swap: '{term_a}' -> '{term_b}'",
                })

    if uk_spelling:
        for us, uk in US_VS_UK_SPELLING:
            if re.search(rf"\b{us}\b", a_low) and not re.search(rf"\b{us}\b", b_low):
                issues.append({
                    "severity": "WARN",
                    "type": "us_spelling",
                    "detail": f"US spelling introduced: '{us}' (expected UK '{uk}')",
                })

    if re.search(r"(?:^|[.!?]\s+)(?:Where|Which|Rounding|Giving|Showing)\s+[^.!?]{3,60}\.", after):
        issues.append({
            "severity": "WARN",
            "type": "possible_fragment",
            "detail": "Possible sentence fragment starting with Where/Which/participle.",
        })

    errors = [x for x in issues if x["severity"] == "ERROR"]
    warns = [x for x in issues if x["severity"] == "WARN"]
    return {
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "warn_count": len(warns),
        "issues": issues,
    }


def mask_protected_spans(text: str) -> tuple[str, dict[str, str]]:
    sci_or_unit_pat = (
        r"[+\-−±]?\d+(?:,\d{3})*(?:\.\d+)?(?:\s*[×x]\s*10[\^⁻\-]?\d+)?"
        r"(?:\s*(?:°|%|kΩ|MΩ|Ω·m|Ω|mV|kV|V|mA|MA/m[²2]|A/m[²2]|A/m|S/m|mm|cm|µm|μm|m/s|rad/\(s·mm\)|rad/mm|rad/s|kHz|MHz|Hz|ms|µs))"
    )
    combined = re.compile(
        f"(?P<CITE>{CITE_RE.pattern})"
        f"|(?P<REF>{REF_RE.pattern})"
        f"|(?P<ID>{IDENT_RE.pattern})"
        f"|(?P<VAL>{sci_or_unit_pat})",
        flags=re.UNICODE,
    )
    mapping: dict[str, str] = {}
    counter = 0

    def repl(m: re.Match) -> str:
        nonlocal counter
        kind = m.lastgroup
        val = m.group(0)
        if len(val.strip()) <= 1:
            return val
        counter += 1
        tok = f"<{kind}{counter}>"
        mapping[tok] = val
        return tok

    return combined.sub(repl, text), mapping


def unmask_protected_spans(text: str, mapping: dict[str, str]) -> tuple[str, list[str]]:
    out = text
    missing = []
    for tok, val in mapping.items():
        if tok in out:
            out = out.replace(tok, val)
        else:
            relaxed = re.compile(r"<\s*" + re.escape(tok[1:-1]) + r"\s*>")
            if relaxed.search(out):
                out = relaxed.sub(val, out)
            else:
                missing.append(f"{tok}={val}")
    return out, missing
