"""Synthetic EOB remittances, so the pipeline can be built and measured without real PHI.

Every patient, member ID and claim number is made up by Faker from a fixed seed, so the same
command always writes the same documents. Four fictional payers each print the same facts in a
different layout. Half of the documents are "scanned": rendered to an image, tilted, blurred and
noised, then saved as an image-only PDF, so they have no text layer and need OCR.

    python -m rcm.synth --out data/generated --dev 8 --test 12

writes <out>/<split>/<doc_id>.pdf and a matching <doc_id>.json holding the truth.
"""

from __future__ import annotations

import argparse
import io
import json
import random
from datetime import date, timedelta
from pathlib import Path

from faker import Faker
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from rcm.models import EOB, ServiceLine

# Layouts the rule extractor was written against, and one it has never seen.
KNOWN_LAYOUTS = ["northwind", "bluepeak", "cedar"]
HELD_OUT_LAYOUTS = ["harbor"]
PAYERS = {
    "northwind": "Northwind Health Plan",
    "bluepeak": "Bluepeak Mutual Insurance",
    "cedar": "Cedar Valley Medicaid",
    "harbor": "Harbor Point Health",
}
PROVIDERS = [
    "Lakeside Family Medicine",
    "Riverbend Orthopedics",
    "Maple Street Pediatrics",
    "Summit Internal Medicine",
    "Clearwater Physical Therapy",
]
# (code, description, typical charge)
PROCEDURES = [
    ("99213", "Office visit, established, low", 150.0),
    ("99214", "Office visit, established, moderate", 220.0),
    ("99203", "Office visit, new, low", 190.0),
    ("99204", "Office visit, new, moderate", 285.0),
    ("36415", "Venipuncture", 25.0),
    ("80053", "Comprehensive metabolic panel", 60.0),
    ("85025", "Complete blood count", 45.0),
    ("93000", "Electrocardiogram", 90.0),
    ("71046", "Chest x-ray, 2 views", 180.0),
    ("90471", "Immunization admin", 35.0),
    ("90686", "Influenza vaccine", 40.0),
    ("97110", "Therapeutic exercise", 95.0),
    ("20610", "Arthrocentesis, major joint", 210.0),
    ("G0439", "Annual wellness visit", 250.0),
]
DENIALS = ["CO-197", "CO-50", "CO-97", "CO-16", "CO-29", "CO-109"]


def npi_check_digit(nine: str) -> str:
    digits = [int(c) for c in "80840" + nine]
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return str((10 - total % 10) % 10)


def make_npi(rng: random.Random) -> str:
    nine = str(rng.choice([1, 2])) + "".join(str(rng.randint(0, 9)) for _ in range(8))
    return nine + npi_check_digit(nine)


def make_eob(rng: random.Random, fake: Faker, layout: str) -> EOB:
    payment_date = date(2026, 1, 5) + timedelta(days=rng.randint(0, 300))
    first_dos = payment_date - timedelta(days=rng.randint(14, 60))
    lines: list[ServiceLine] = []
    deductible_left = rng.choice([0.0, 0.0, 50.0, 150.0, 400.0])
    for _ in range(rng.randint(1, 5)):
        code, _, charge = rng.choice(PROCEDURES)
        units = 1 if code[0] in "9G" and code not in ("97110",) else rng.choice([1, 1, 2])
        if code == "97110":
            units = rng.choice([2, 3, 4])
        billed = round(charge * units * rng.uniform(0.95, 1.25), 2)
        dos = first_dos + timedelta(days=rng.choice([0, 0, 0, 1, 7]))
        modifier = "25" if code.startswith("992") and rng.random() < 0.3 else ("59" if code == "97110" and rng.random() < 0.3 else None)
        if rng.random() < 0.12:
            lines.append(
                ServiceLine(
                    date_of_service=dos,
                    cpt=code,
                    modifier=modifier,
                    units=units,
                    billed=billed,
                    allowed=0.0,
                    deductible=0.0,
                    coinsurance=0.0,
                    copay=0.0,
                    paid=0.0,
                    adjustment_codes=[rng.choice(DENIALS)],
                )
            )
            continue
        allowed = round(billed * rng.uniform(0.5, 0.85), 2)
        copay = float(rng.choice([20, 30, 40])) if code.startswith(("992", "G04")) and rng.random() < 0.5 else 0.0
        copay = min(copay, allowed)
        deductible = round(min(deductible_left, allowed - copay), 2)
        deductible_left -= deductible
        coins = round((allowed - copay - deductible) * rng.choice([0.0, 0.1, 0.2]), 2)
        paid = round(allowed - copay - deductible - coins, 2)
        codes = ["CO-45"] if billed > allowed else []
        codes += [c for c, amt in (("PR-1", deductible), ("PR-2", coins), ("PR-3", copay)) if amt > 0]
        lines.append(
            ServiceLine(
                date_of_service=dos,
                cpt=code,
                modifier=modifier,
                units=units,
                billed=billed,
                allowed=allowed,
                deductible=deductible,
                coinsurance=coins,
                copay=copay,
                paid=paid,
                adjustment_codes=codes,
            )
        )
    prefix = {"northwind": "NWH", "bluepeak": "BPM", "cedar": "CVM", "harbor": "HPH"}[layout]
    return EOB(
        payer_name=PAYERS[layout],
        claim_number=f"{payment_date:%Y%m%d}{rng.randint(10000, 99999)}",
        patient_name=f"{fake.first_name()} {rng.choice('ABCDEFGHJKLMNPRSTW')} {fake.last_name()}",
        member_id=f"{prefix}{rng.randint(100000000, 999999999)}",
        patient_account=f"{rng.choice(['LFM', 'RBO', 'MSP', 'SIM', 'CPT'])}-{rng.randint(10000, 99999)}",
        provider_name=rng.choice(PROVIDERS),
        provider_npi=make_npi(rng),
        check_number=(f"EFT{payment_date:%Y%m%d}{rng.randint(1000, 9999)}" if rng.random() < 0.6 else str(rng.randint(100000, 999999))),
        payment_date=payment_date,
        lines=lines,
        total_billed=round(sum(ln.billed for ln in lines), 2),
        total_allowed=round(sum(ln.allowed for ln in lines), 2),
        total_paid=round(sum(ln.paid for ln in lines), 2),
        total_patient_responsibility=round(sum(ln.deductible + ln.coinsurance + ln.copay for ln in lines), 2),
    )


# ---------------------------------------------------------------- layouts


def _money(v: float, dollar: bool = False) -> str:
    return f"${v:,.2f}" if dollar else f"{v:,.2f}"


def _last_first(name: str) -> str:
    first, middle, last = name.split(" ")
    return f"{last.upper()}, {first.upper()} {middle}"


def _draw_northwind(c: canvas.Canvas, e: EOB) -> None:
    y = 740
    c.setFont("Helvetica-Bold", 14)
    c.drawString(40, y, "NORTHWIND HEALTH PLAN")
    c.setFont("Helvetica", 9)
    c.drawString(40, y - 14, "Explanation of Benefits - Provider Remittance Advice")
    y -= 44
    rows = [
        (f"Payment Date: {e.payment_date:%m/%d/%Y}", f"Check/EFT #: {e.check_number}"),
        (f"Provider: {e.provider_name}", f"NPI: {e.provider_npi}"),
        (f"Patient: {e.patient_name}", f"Member ID: {e.member_id}"),
        (f"Patient Account #: {e.patient_account}", f"Claim #: {e.claim_number}"),
    ]
    c.setFont("Helvetica", 10)
    for left, right in rows:
        c.drawString(40, y, left)
        c.drawString(330, y, right)
        y -= 16
    y -= 14
    cols = [40, 100, 145, 175, 205, 255, 305, 355, 405, 450, 500]
    heads = ["DOS", "CPT", "Mod", "Units", "Billed", "Allowed", "Deduct", "Coins", "Copay", "Paid", "Adj Codes"]
    c.setFont("Helvetica-Bold", 8)
    for x, h in zip(cols, heads):
        c.drawString(x, y, h)
    c.setFont("Helvetica", 8)
    for ln in e.lines:
        y -= 14
        vals = [
            f"{ln.date_of_service:%m/%d/%Y}",
            ln.cpt,
            ln.modifier or "",
            str(ln.units),
            _money(ln.billed),
            _money(ln.allowed),
            _money(ln.deductible),
            _money(ln.coinsurance),
            _money(ln.copay),
            _money(ln.paid),
            " ".join(ln.adjustment_codes),
        ]
        for x, v in zip(cols, vals):
            c.drawString(x, y, v)
    y -= 22
    c.setFont("Helvetica-Bold", 9)
    c.drawString(40, y, f"Total Billed: {_money(e.total_billed)}")
    c.drawString(200, y, f"Total Allowed: {_money(e.total_allowed)}")
    c.drawString(370, y, f"Total Paid: {_money(e.total_paid)}")
    c.drawString(40, y - 14, f"Patient Responsibility: {_money(e.total_patient_responsibility)}")


def _draw_bluepeak(c: canvas.Canvas, e: EOB) -> None:
    y = 745
    c.setFont("Times-Bold", 15)
    c.drawString(40, y, "Bluepeak Mutual Insurance")
    c.setFont("Times-Roman", 10)
    c.drawString(40, y - 15, "REMITTANCE ADVICE / EXPLANATION OF BENEFITS")
    c.drawString(380, y, f"Issued {e.payment_date.isoformat()}")
    c.drawString(380, y - 15, f"Payment # {e.check_number}")
    y -= 50
    c.setFont("Times-Roman", 10)
    for label, val in [
        ("Rendering Provider", f"{e.provider_name} (NPI {e.provider_npi})"),
        ("Member Name", e.patient_name),
        ("Member #", e.member_id),
        ("Claim ID", e.claim_number),
        ("Pt Acct", e.patient_account),
    ]:
        c.drawString(40, y, f"{label}:")
        c.drawString(160, y, val)
        y -= 15
    y -= 15
    cols = [40, 110, 160, 195, 255, 315, 360, 405, 455, 510]
    heads = ["Service Date", "Proc", "Qty", "Charge", "Allowed", "Ded", "Copay", "Coins", "Paid", "Reason"]
    c.setFont("Times-Bold", 9)
    for x, h in zip(cols, heads):
        c.drawString(x, y, h)
    c.setFont("Times-Roman", 9)
    for ln in e.lines:
        y -= 14
        proc = ln.cpt + (f"-{ln.modifier}" if ln.modifier else "")
        vals = [
            ln.date_of_service.isoformat(),
            proc,
            str(ln.units),
            _money(ln.billed, True),
            _money(ln.allowed, True),
            _money(ln.deductible, True),
            _money(ln.copay, True),
            _money(ln.coinsurance, True),
            _money(ln.paid, True),
            ",".join(ln.adjustment_codes),
        ]
        for x, v in zip(cols, vals):
            c.drawString(x, y, v)
    y -= 26
    c.setFont("Times-Bold", 10)
    c.drawString(40, y, "CLAIM SUMMARY")
    c.setFont("Times-Roman", 10)
    for label, val in [
        ("Total Charges", e.total_billed),
        ("Total Allowed", e.total_allowed),
        ("Plan Paid", e.total_paid),
        ("Member Owes", e.total_patient_responsibility),
    ]:
        y -= 14
        c.drawString(60, y, label)
        c.drawRightString(260, y, _money(val, True))


def _draw_cedar(c: canvas.Canvas, e: EOB) -> None:
    y = 745
    c.setFont("Courier-Bold", 12)
    c.drawString(40, y, "CEDAR VALLEY MEDICAID - PAYMENT VOUCHER")
    c.setFont("Courier", 9)
    y -= 24
    for text in [
        f"VOUCHER DATE  {e.payment_date:%m/%d/%y}      CHECK/EFT  {e.check_number}",
        f"PAYEE  {e.provider_name.upper()}   NPI {e.provider_npi}",
        f"CLAIM {e.claim_number}   SUBSCRIBER: {_last_first(e.patient_name)}",
        f"SUBSCRIBER ID: {e.member_id}   PROVIDER ACCT: {e.patient_account}",
    ]:
        c.drawString(40, y, text)
        y -= 14
    y -= 8
    for i, ln in enumerate(e.lines, 1):
        code = ln.cpt + (f"-{ln.modifier}" if ln.modifier else "")
        adj = []
        for cd in ln.adjustment_codes:
            amt = {"CO-45": ln.billed - ln.allowed, "PR-1": ln.deductible, "PR-2": ln.coinsurance, "PR-3": ln.copay}.get(
                cd, ln.billed - ln.allowed
            )
            adj.append(f"{cd} {_money(amt)}")
        for text in [
            f"LINE {i}  SERVICE {ln.date_of_service:%m/%d/%y}  CODE {code}  QTY {ln.units}",
            f"   CHARGED {_money(ln.billed, True)}  APPROVED {_money(ln.allowed, True)}  PAID {_money(ln.paid, True)}",
            f"   DEDUCTIBLE {_money(ln.deductible, True)}  COINSURANCE {_money(ln.coinsurance, True)}  COPAY {_money(ln.copay, True)}",
            f"   ADJUSTMENTS: {'; '.join(adj) if adj else 'NONE'}",
        ]:
            c.drawString(40, y, text)
            y -= 12
        y -= 6
    y -= 6
    c.drawString(40, y, f"CLAIM TOTALS  CHARGED {_money(e.total_billed, True)}  APPROVED {_money(e.total_allowed, True)}")
    c.drawString(
        40, y - 12, f"              PAID {_money(e.total_paid, True)}  MEMBER LIABILITY {_money(e.total_patient_responsibility, True)}"
    )


def _draw_harbor(c: canvas.Canvas, e: EOB) -> None:
    """The held-out layout: a narrative style no rule was written for."""
    y = 745
    c.setFont("Helvetica-Bold", 13)
    c.drawString(40, y, "Harbor Point Health")
    c.setFont("Helvetica", 10)
    y -= 26
    para = [
        f"On {e.payment_date:%B %d, %Y} we sent payment {e.check_number} to {e.provider_name}",
        f"(National Provider Identifier {e.provider_npi}) for claim reference {e.claim_number}.",
        f"This claim was for our member {e.patient_name}, identification number {e.member_id},",
        f"whose account with your office is {e.patient_account}. The services we processed are below.",
    ]
    for text in para:
        c.drawString(40, y, text)
        y -= 14
    y -= 10
    for ln in e.lines:
        mod = f" with modifier {ln.modifier}" if ln.modifier else ""
        c.drawString(
            40,
            y,
            f"- {ln.date_of_service:%b %d, %Y}: procedure {ln.cpt}{mod}, {ln.units} unit(s). "
            f"You billed {_money(ln.billed, True)}; we allowed {_money(ln.allowed, True)}.",
        )
        c.drawString(
            52,
            y - 12,
            f"Deductible {_money(ln.deductible, True)}, coinsurance {_money(ln.coinsurance, True)}, "
            f"copay {_money(ln.copay, True)}. We paid {_money(ln.paid, True)}. "
            f"Codes: {', '.join(ln.adjustment_codes) or 'none'}.",
        )
        y -= 30
    c.drawString(
        40,
        y,
        f"In total you billed {_money(e.total_billed, True)}, we allowed {_money(e.total_allowed, True)} "
        f"and paid {_money(e.total_paid, True)}.",
    )
    c.drawString(40, y - 14, f"The member is responsible for {_money(e.total_patient_responsibility, True)}.")


DRAW = {"northwind": _draw_northwind, "bluepeak": _draw_bluepeak, "cedar": _draw_cedar, "harbor": _draw_harbor}


def render_pdf(e: EOB, layout: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter, invariant=1)  # invariant: no timestamps, same bytes each run
    c.setTitle("Explanation of Benefits")
    DRAW[layout](c, e)
    c.showPage()
    c.save()
    return buf.getvalue()


def scan(pdf: bytes, rng: random.Random, dpi: int = 200) -> bytes:
    """Make a digital PDF look like a fax or office scan: an image-only page, slightly rotated,
    blurred, noised and JPEG-compressed."""
    import pypdfium2 as pdfium
    from PIL import Image, ImageFilter

    page = pdfium.PdfDocument(pdf)[0]
    img = page.render(scale=dpi / 72).to_pil().convert("L")
    img = img.rotate(rng.uniform(-1.0, 1.0), resample=Image.BICUBIC, expand=False, fillcolor=255)
    img = img.filter(ImageFilter.GaussianBlur(radius=rng.uniform(0.3, 0.7)))
    noise = Image.effect_noise(img.size, rng.uniform(12, 22))
    img = Image.blend(img, noise, 0.08)
    jpeg = io.BytesIO()
    img.save(jpeg, "JPEG", quality=rng.randint(45, 65))
    out = io.BytesIO()
    Image.open(jpeg).save(out, "PDF", resolution=dpi)
    return out.getvalue()


def generate(out: Path, split: str, per_layout: int, layouts: list[str], seed: int) -> list[Path]:
    rng = random.Random(seed)
    fake = Faker("en_US")
    fake.seed_instance(seed)
    folder = out / split
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for layout in layouts:
        for i in range(per_layout):
            eob = make_eob(rng, fake, layout)
            scanned = i % 2 == 1
            pdf = render_pdf(eob, layout)
            if scanned:
                pdf = scan(pdf, rng)
            doc_id = f"{split}-{layout}-{i:02d}{'-scan' if scanned else ''}"
            (folder / f"{doc_id}.pdf").write_bytes(pdf)
            truth = {"doc_id": doc_id, "layout": layout, "scanned": scanned, "split": split, "eob": json.loads(eob.model_dump_json())}
            (folder / f"{doc_id}.json").write_text(json.dumps(truth, indent=2))
            written.append(folder / f"{doc_id}.pdf")
    return written


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="data/generated")
    ap.add_argument("--dev", type=int, default=8, help="documents per known layout in the dev split")
    ap.add_argument("--test", type=int, default=12, help="documents per layout in the test split")
    ap.add_argument(
        "--fresh", type=int, default=12, help="documents per layout in the fresh split: a final check, never used to tune anything"
    )
    args = ap.parse_args()
    out = Path(args.out)
    dev = generate(out, "dev", args.dev, KNOWN_LAYOUTS, seed=1)
    test = generate(out, "test", args.test, KNOWN_LAYOUTS + HELD_OUT_LAYOUTS, seed=2)
    fresh = generate(out, "fresh", args.fresh, KNOWN_LAYOUTS + HELD_OUT_LAYOUTS, seed=3)
    print(f"wrote {len(dev)} dev, {len(test)} test and {len(fresh)} fresh documents under {out}")


if __name__ == "__main__":
    main()
