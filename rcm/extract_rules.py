"""Rule-based extraction for the payer layouts we know.

Rules are fast, free, and deterministic, and they never send anything anywhere, so they run first.
They are written per layout: a layout we have no rules for returns None and the document goes to
the LLM step (if one is configured) or to a person. OCR mistakes that are common in number
columns (I or l for 1, O for 0) are fixed only where a number is expected.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from pydantic import ValidationError

from rcm.models import EOB

MONEY = r"\$?\s?-?[\d,]+\.\d{2}"
MONEY_RE = re.compile(MONEY)
CODE_TOKEN_RE = re.compile(r"\b(CO|PR|OA|PI)\s?-\s?([A-Z0-9]{1,3})\b")

LAYOUT_MARKERS = {
    "northwind": re.compile(r"NORTHWIND\s+HEALTH", re.I),
    "bluepeak": re.compile(r"Bluepeak\s+Mutual", re.I),
    "cedar": re.compile(r"CEDAR\s+VALLEY\s+MEDICAID", re.I),
}
PAYER_NAMES = {"northwind": "Northwind Health Plan", "bluepeak": "Bluepeak Mutual Insurance", "cedar": "Cedar Valley Medicaid"}


class RulesFailed(Exception):
    def __init__(self, layout: str, reason: str, draft: dict[str, Any]):
        super().__init__(f"{layout}: {reason}")
        self.layout, self.reason, self.draft = layout, reason, draft


def detect_layout(text: str) -> str | None:
    for name, marker in LAYOUT_MARKERS.items():
        if marker.search(text):
            return name
    return None


# ------------------------------------------------------------------ OCR-tolerant parsing helpers

_DIGITISH = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "|": "1", "i": "1", "S": "5", "B": "8"})


def digits(token: str) -> str:
    """A token that should be a number, with OCR letter-for-digit swaps undone."""
    return token.translate(_DIGITISH)


def money(token: str) -> float:
    return round(float(digits(token).replace("$", "").replace(",", "").replace(" ", "")), 2)


def parse_date(token: str) -> date:
    token = token.strip().rstrip(".,")
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(token, fmt).date()
        except ValueError:
            continue
    token = digits(token)
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y"):
        try:
            return datetime.strptime(token, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"not a date: {token!r}")


def _grab(pattern: str, text: str, flags: int = 0) -> str:
    m = re.search(pattern, text, flags)
    return m.group(1).strip() if m else ""


def _id(label: str, text: str) -> str:
    """An ID after a label. OCR sometimes splits a long ID in two ("BPM9681 12954"); a run of
    digits right after it is joined back on."""
    m = re.search(label + r"\s*([A-Z0-9][A-Z0-9-]*(?: \d{2,})?)(?=\s|$)", text)
    return m.group(1).replace(" ", "") if m else ""


def _codes(text: str) -> list[str]:
    return [f"{g}-{digits(c) if c[:1].isdigit() or c[:1] in 'IlO' else c}" for g, c in CODE_TOKEN_RE.findall(text)]


def _proc(token: str) -> tuple[str, str | None, int | None]:
    """'99214', '99214-25', and OCR's '99214-251' (modifier and quantity run together)."""
    m = re.fullmatch(r"([A-Z0-9]{5})(?:-([A-Z0-9]{2}))?([0-9Il|]{0,2})", token)
    if not m:
        raise ValueError(f"not a procedure code: {token!r}")
    cpt = m.group(1)
    cpt = cpt[0] + digits(cpt[1:]) if cpt[0].isalpha() else digits(cpt)
    qty = int(digits(m.group(3))) if m.group(3) else None
    return cpt, m.group(2), qty


def _name_last_first(raw: str) -> str:
    if "," not in raw:
        return raw.strip()
    last, rest = raw.split(",", 1)
    return f"{rest.strip()} {last.strip()}".title()


def _finish(layout: str, draft: dict[str, Any]) -> EOB:
    try:
        return EOB.model_validate(draft)
    except ValidationError as exc:
        raise RulesFailed(layout, f"incomplete: {exc.error_count()} field errors", draft) from exc


# ------------------------------------------------------------------ layouts


def _northwind(text: str) -> EOB:
    d: dict[str, Any] = {"payer_name": PAYER_NAMES["northwind"]}
    d["payment_date"] = parse_date(_grab(r"Payment Date:\s*(\S+)", text))
    d["check_number"] = _id(r"Check/EFT #:", text)
    d["provider_name"] = _grab(r"Provider:\s*(.+?)\s+NPI:", text)
    d["provider_npi"] = digits(_grab(r"NPI:\s*(\S+)", text))
    d["patient_name"] = _grab(r"Patient:\s*(.+?)\s+Member ID", text)
    d["member_id"] = _id(r"Member ID:", text)
    d["patient_account"] = _id(r"Patient Account #:", text)
    d["claim_number"] = digits(_id(r"Claim #:", text))
    lines = []
    for row in text.splitlines():
        m = re.match(r"\s*(\d{2}/\d{2}/\d{4})\s+(.*)$", row)
        if not m:
            continue
        rest = m.group(2)
        first_money = MONEY_RE.search(rest)
        if not first_money:
            continue
        head = rest[: first_money.start()].split()
        amounts = [money(a) for a in MONEY_RE.findall(rest)][:6]
        if len(head) < 2 or len(amounts) < 6:
            continue
        cpt, mod, qty = _proc(head[0])
        if len(head) >= 3:
            mod, units = head[1], int(digits(head[2]))
        else:
            units = qty or int(digits(head[1]))
        billed, allowed, ded, coins, copay, paid = amounts
        lines.append(
            dict(
                date_of_service=parse_date(m.group(1)),
                cpt=cpt,
                modifier=mod,
                units=units,
                billed=billed,
                allowed=allowed,
                deductible=ded,
                coinsurance=coins,
                copay=copay,
                paid=paid,
                adjustment_codes=_codes(rest[first_money.start() :]),
            )
        )
    d["lines"] = lines
    d["total_billed"] = money(_grab(rf"Total Billed:\s*({MONEY})", text) or "0.00")
    d["total_allowed"] = money(_grab(rf"Total Allowed:\s*({MONEY})", text) or "0.00")
    d["total_paid"] = money(_grab(rf"Total Paid:\s*({MONEY})", text) or "0.00")
    d["total_patient_responsibility"] = money(_grab(rf"Patient Responsibility:\s*({MONEY})", text) or "0.00")
    return _finish("northwind", d)


def _bluepeak(text: str) -> EOB:
    d: dict[str, Any] = {"payer_name": PAYER_NAMES["bluepeak"]}
    d["payment_date"] = parse_date(_grab(r"Issued\s+(\S+)", text))
    # OCR sometimes splits a long trace number in two: join what follows the label.
    d["check_number"] = re.sub(r"\s+", "", _grab(r"Payment #\s*([A-Z0-9 ]+)", text))
    prov = re.search(r"Rendering Provider:\s*(.+?)\s*\(NPI\s*(\S+?)\)", text)
    d["provider_name"], d["provider_npi"] = (prov.group(1), digits(prov.group(2))) if prov else ("", "")
    d["patient_name"] = _grab(r"Member Name:\s*(.+)", text)
    d["member_id"] = _id(r"Member #:", text)
    d["claim_number"] = digits(_id(r"Claim ID:", text))
    d["patient_account"] = _id(r"Pt Acct:", text)
    lines = []
    for row in text.splitlines():
        m = re.match(r"\s*(\d{4}-\d{2}-\d{2})\s+(.*)$", row)
        if not m:
            continue
        rest = m.group(2)
        first_money = MONEY_RE.search(rest)
        if not first_money:
            continue
        head = rest[: first_money.start()].split()
        amounts = [money(a) for a in MONEY_RE.findall(rest)][:6]
        if not head or len(amounts) < 6:
            continue
        cpt, mod, qty = _proc(head[0])
        units = int(digits(head[1])) if len(head) > 1 else (qty or 1)
        billed, allowed, ded, copay, coins, paid = amounts
        lines.append(
            dict(
                date_of_service=parse_date(m.group(1)),
                cpt=cpt,
                modifier=mod,
                units=units,
                billed=billed,
                allowed=allowed,
                deductible=ded,
                coinsurance=coins,
                copay=copay,
                paid=paid,
                adjustment_codes=_codes(rest[first_money.start() :]),
            )
        )
    d["lines"] = lines
    d["total_billed"] = money(_grab(rf"Total Charges\s*({MONEY})", text) or "0.00")
    d["total_allowed"] = money(_grab(rf"Total Allowed\s*({MONEY})", text) or "0.00")
    d["total_paid"] = money(_grab(rf"Plan Paid\s*({MONEY})", text) or "0.00")
    d["total_patient_responsibility"] = money(_grab(rf"Member Owes\s*({MONEY})", text) or "0.00")
    return _finish("bluepeak", d)


def _cedar(text: str) -> EOB:
    d: dict[str, Any] = {"payer_name": PAYER_NAMES["cedar"]}
    d["payment_date"] = parse_date(_grab(r"VOUCHER DATE\s+(\S+)", text))
    d["check_number"] = _id(r"CHECK/EFT", text)
    payee = re.search(r"PAYEE\s+(.+?)\s+NPI\s+(\S+)", text)
    d["provider_name"], d["provider_npi"] = (payee.group(1).title(), digits(payee.group(2))) if payee else ("", "")
    d["claim_number"] = digits(_grab(r"CLAIM\s+(\S+)\s+SUBSCRIBER", text))
    d["patient_name"] = _name_last_first(_grab(r"SUBSCRIBER:\s*(.+)", text))
    d["member_id"] = _id(r"SUBSCRIBER ID:", text)
    d["patient_account"] = _id(r"PROVIDER ACCT:", text)
    lines = []
    blocks = re.split(r"(?=^\s*LINE\s+\S+\s+SERVICE)", text, flags=re.M)
    for block in blocks[1:]:
        head = re.search(r"SERVICE\s+(\S+)\s+CODE\s+(\S+)\s+QTY\s+(\S+)", block, re.I)
        if not head:
            continue
        cpt, mod, _ = _proc(head.group(2))

        def amt(label: str, block: str = block) -> float:
            v = _grab(rf"{label}\s*({MONEY})", block, re.I)
            return money(v) if v else 0.0

        adj = _grab(r"ADJUSTMENTS:\s*(.+)", block)
        lines.append(
            dict(
                date_of_service=parse_date(head.group(1)),
                cpt=cpt,
                modifier=mod,
                units=int(digits(head.group(3))),
                billed=amt("CHARGED"),
                allowed=amt("APPROVED"),
                deductible=amt("DEDUCTIBLE"),
                coinsurance=amt("COINSURANCE"),
                copay=amt("COPAY"),
                paid=amt(r"(?<!PLAN )PAID"),
                adjustment_codes=_codes(adj),
            )
        )
    d["lines"] = lines
    totals = text[text.find("CLAIM TOTALS") :] if "CLAIM TOTALS" in text else ""
    d["total_billed"] = money(_grab(rf"CHARGED\s*({MONEY})", totals) or "0.00")
    d["total_allowed"] = money(_grab(rf"APPROVED\s*({MONEY})", totals) or "0.00")
    d["total_paid"] = money(_grab(rf"PAID\s*({MONEY})", totals) or "0.00")
    d["total_patient_responsibility"] = money(_grab(rf"MEMBER LIABILITY\s*({MONEY})", totals) or "0.00")
    return _finish("cedar", d)


PARSERS = {"northwind": _northwind, "bluepeak": _bluepeak, "cedar": _cedar}


def extract(text: str) -> tuple[str | None, EOB | None]:
    """Returns (layout, eob). (None, None) means no rules exist for this layout. Raises RulesFailed
    when the layout is known but the document could not be read completely."""
    layout = detect_layout(text)
    if layout is None:
        return None, None
    try:
        return layout, PARSERS[layout](text)
    except RulesFailed:
        raise
    except (ValueError, AttributeError, IndexError) as exc:
        raise RulesFailed(layout, f"{type(exc).__name__}: {exc}", {}) from exc
