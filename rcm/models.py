"""The shape of an Explanation of Benefits (EOB) remittance, as a biller would post it."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class ServiceLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date_of_service: date
    cpt: str = Field(description="CPT or HCPCS code, 5 characters, e.g. 99214 or G0439")
    modifier: str | None = Field(default=None, description="Two-character modifier such as 25, or null")
    units: int
    billed: float
    allowed: float
    deductible: float
    coinsurance: float
    copay: float
    paid: float
    adjustment_codes: list[str] = Field(description="Claim adjustment group and reason codes in the form GROUP-CODE, e.g. CO-45, PR-2")


class EOB(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payer_name: str
    claim_number: str
    patient_name: str = Field(description="As 'First M Last' (convert 'LAST, FIRST M' to this order)")
    member_id: str
    patient_account: str
    provider_name: str
    provider_npi: str
    check_number: str = Field(description="Check or EFT trace number")
    payment_date: date
    lines: list[ServiceLine]
    total_billed: float
    total_allowed: float
    total_paid: float
    total_patient_responsibility: float


HEADER_FIELDS = [
    "payer_name",
    "claim_number",
    "patient_name",
    "member_id",
    "patient_account",
    "provider_name",
    "provider_npi",
    "check_number",
    "payment_date",
]
LINE_FIELDS = [
    "date_of_service",
    "cpt",
    "modifier",
    "units",
    "billed",
    "allowed",
    "deductible",
    "coinsurance",
    "copay",
    "paid",
    "adjustment_codes",
]
TOTAL_FIELDS = ["total_billed", "total_allowed", "total_paid", "total_patient_responsibility"]

# The fields that identify the patient. They never go to a model in clear text (see rcm/phi.py).
PHI_FIELDS = ["patient_name", "member_id", "patient_account", "claim_number"]
