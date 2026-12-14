"""Business rules an extracted EOB must pass before it can be posted without a person looking at it.

A model or a regex can read a number wrong; the arithmetic on a remittance is what catches it.
Each rule here is one a billing team already checks by hand.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from rcm.models import EOB

CENT = 0.011  # amounts are compared to the cent, with room for float rounding

# Group codes (CO contractual, PR patient responsibility, OA other, PI payer initiated) and the
# reason codes this team sees. An unknown code is not wrong, but a person should look at it.
KNOWN_REASON_CODES = {
    "1",
    "2",
    "3",
    "4",
    "11",
    "16",
    "18",
    "22",
    "27",
    "29",
    "45",
    "50",
    "96",
    "97",
    "109",
    "151",
    "197",
    "204",
    "242",
    "B7",
}
CODE_RE = re.compile(r"^(CO|PR|OA|PI)-([A-Z0-9]{1,3})$")
# Evaluation and management visits (office visits, wellness visits) are one unit per visit.
EM_PREFIXES = ("992", "G0438", "G0439")
CPT_RE = re.compile(r"^(\d{4}[0-9A-Z]|[A-Z]\d{4})$")


@dataclass
class Issue:
    field: str
    rule: str
    message: str

    def to_dict(self) -> dict:
        return asdict(self)


# Member ID and claim number formats from each payer's provider manual. An ID the rules misread
# has no check digit to catch it, but it often has the wrong length.
PAYER_ID_FORMATS = {
    "Northwind Health Plan": (r"NWH\d{9}", r"\d{13}"),
    "Bluepeak Mutual Insurance": (r"BPM\d{9}", r"\d{13}"),
    "Cedar Valley Medicaid": (r"CVM\d{9}", r"\d{13}"),
    "Harbor Point Health": (r"HPH\d{9}", r"\d{13}"),
}


def npi_is_valid(npi: str) -> bool:
    """An NPI is 10 digits whose last digit is a Luhn check over '80840' + the first nine."""
    if not re.fullmatch(r"\d{10}", npi or ""):
        return False
    digits = [int(c) for c in "80840" + npi[:9]]
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return (10 - total % 10) % 10 == int(npi[9])


def _close(a: float, b: float) -> bool:
    return abs(a - b) < CENT


def validate(eob: EOB) -> list[Issue]:
    issues: list[Issue] = []

    for name in ["payer_name", "claim_number", "patient_name", "member_id", "patient_account", "provider_name", "check_number"]:
        if not str(getattr(eob, name) or "").strip():
            issues.append(Issue(name, "required", f"{name} is empty"))

    if not npi_is_valid(eob.provider_npi):
        issues.append(Issue("provider_npi", "npi_checksum", f"NPI {eob.provider_npi!r} fails the check digit"))

    formats = PAYER_ID_FORMATS.get(eob.payer_name)
    if formats is None:
        issues.append(Issue("payer_name", "payer_known", f"{eob.payer_name!r} is not a payer we have rules for"))
    else:
        member_re, claim_re = formats
        if not re.fullmatch(member_re, eob.member_id or ""):
            issues.append(Issue("member_id", "member_id_format", f"{eob.member_id!r} is not in {eob.payer_name}'s format"))
        if not re.fullmatch(claim_re, eob.claim_number or ""):
            issues.append(Issue("claim_number", "claim_number_format", f"{eob.claim_number!r} is not in {eob.payer_name}'s format"))

    if not eob.lines:
        issues.append(Issue("lines", "required", "no service lines found"))

    for i, ln in enumerate(eob.lines):
        f = f"lines[{i}]"
        if not CPT_RE.match(ln.cpt or ""):
            issues.append(Issue(f"{f}.cpt", "cpt_format", f"{ln.cpt!r} is not a CPT/HCPCS code"))
        if ln.units < 1:
            issues.append(Issue(f"{f}.units", "units", "units must be at least 1"))
        elif ln.cpt.startswith(EM_PREFIXES) and ln.units != 1:
            issues.append(Issue(f"{f}.units", "em_units", f"an E/M visit ({ln.cpt}) is billed as 1 unit, not {ln.units}"))
        if ln.allowed - ln.billed > CENT:
            issues.append(Issue(f"{f}.allowed", "allowed_le_billed", "allowed is more than billed"))
        patient = ln.deductible + ln.coinsurance + ln.copay
        if not _close(ln.allowed, ln.paid + patient):
            issues.append(
                Issue(f"{f}.paid", "line_balance", f"allowed {ln.allowed:.2f} != paid {ln.paid:.2f} + patient share {patient:.2f}")
            )
        if ln.date_of_service > eob.payment_date:
            issues.append(Issue(f"{f}.date_of_service", "dos_before_payment", "service date is after the payment date"))
        elif (eob.payment_date - ln.date_of_service).days > 365:
            issues.append(Issue(f"{f}.date_of_service", "dos_recent", "service date is over a year before payment"))
        for code in ln.adjustment_codes:
            m = CODE_RE.match(code)
            if not m:
                issues.append(Issue(f"{f}.adjustment_codes", "carc_format", f"{code!r} is not GROUP-CODE"))
            elif m.group(2) not in KNOWN_REASON_CODES:
                issues.append(Issue(f"{f}.adjustment_codes", "carc_unknown", f"{code} is not a reason code we expect"))
        if ln.billed - ln.allowed > CENT and not any(c.startswith(("CO-", "OA-", "PI-")) for c in ln.adjustment_codes):
            issues.append(Issue(f"{f}.adjustment_codes", "adjustment_explained", "billed is reduced but no CO/OA/PI code explains it"))

    sums = {
        "total_billed": sum(ln.billed for ln in eob.lines),
        "total_allowed": sum(ln.allowed for ln in eob.lines),
        "total_paid": sum(ln.paid for ln in eob.lines),
        "total_patient_responsibility": sum(ln.deductible + ln.coinsurance + ln.copay for ln in eob.lines),
    }
    for name, expected in sums.items():
        got = getattr(eob, name)
        if not _close(got, expected):
            issues.append(Issue(name, "totals_match", f"{name} {got:.2f} != sum of lines {expected:.2f}"))
    return issues
