"""Validation and FHIR R4 / BR Core encoding for transient Brazilian identifiers (CPF / CNS)."""

from __future__ import annotations

import re
from typing import Any

CPF_SYSTEM = "https://saude.gov.br/fhir/sid/cpf"
CNS_SYSTEM = "https://saude.gov.br/fhir/sid/cns"
V2_0203_SYSTEM = "http://terminology.hl7.org/CodeSystem/v2-0203"

_ALLOWED_MASK_RE = re.compile(r"^[\d.\-\s]+$")


class IdentifierValidationError(ValueError):
    """Generic validation failure that never echoes the supplied identifier."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def normalize_identifier_digits(raw: str) -> str:
    """Strip spaces, dots, and hyphens while preserving leading zeros."""
    if not isinstance(raw, str):
        raise IdentifierValidationError("fhir_invalid_identifier")
    trimmed = raw.strip()
    if not trimmed or len(trimmed) > 64 or not _ALLOWED_MASK_RE.match(trimmed):
        raise IdentifierValidationError("fhir_invalid_identifier")
    return re.sub(r"\D", "", trimmed)


def validate_cpf(raw: str) -> str:
    """Validate an 11-digit Brazilian CPF (check digits, non-repeated)."""
    digits = normalize_identifier_digits(raw)
    if len(digits) != 11 or len(set(digits)) == 1:
        raise IdentifierValidationError("fhir_invalid_cpf")

    first_sum = sum(int(digits[i]) * (10 - i) for i in range(9))
    first_digit = (first_sum * 10) % 11
    if first_digit == 10:
        first_digit = 0

    second_sum = sum(int(digits[i]) * (11 - i) for i in range(10))
    second_digit = (second_sum * 10) % 11
    if second_digit == 10:
        second_digit = 0

    if int(digits[9]) != first_digit or int(digits[10]) != second_digit:
        raise IdentifierValidationError("fhir_invalid_cpf")
    return digits


def validate_cns(raw: str) -> str:
    """Validate a 15-digit Brazilian CNS using official MS/DATASUS rules.

    - Leading digit 1 or 2 (PIS/PASEP-based): weighted sum of first 11 digits
      (weights 15..5) mod 11, with the 000 / 001 (dv == 10) rule.
    - Leading digit 7, 8, or 9 (CadSUS national): weighted sum of all 15 digits
      (weights 15..1) mod 11 == 0.
    """
    digits = normalize_identifier_digits(raw)
    if len(digits) != 15 or len(set(digits)) == 1:
        raise IdentifierValidationError("fhir_invalid_cns")

    lead = digits[0]
    if lead in {"1", "2"}:
        pis = digits[:11]
        total = sum(int(pis[i]) * (15 - i) for i in range(11))
        remainder = total % 11
        dv = 11 - remainder
        if dv == 11:
            dv = 0
        if dv == 10:
            total += 2
            remainder = total % 11
            dv = 11 - remainder
            expected = f"{pis}001{dv}"
        else:
            expected = f"{pis}000{dv}"
        if digits != expected:
            raise IdentifierValidationError("fhir_invalid_cns")
        return digits

    if lead in {"7", "8", "9"}:
        total = sum(int(digits[i]) * (15 - i) for i in range(15))
        if total % 11 != 0:
            raise IdentifierValidationError("fhir_invalid_cns")
        return digits

    raise IdentifierValidationError("fhir_invalid_cns")


def build_fhir_patient_identifier(
    identifier_type: str,
    identifier_value: str,
    cns_use: str | None = None,
) -> dict[str, Any]:
    """Validate and encode a transient CPF or CNS into a FHIR R4 Identifier."""
    if identifier_type == "cpf":
        if cns_use is not None:
            raise IdentifierValidationError("fhir_cns_use_not_allowed")
        digits = validate_cpf(identifier_value)
        return {
            "use": "official",
            "type": {"coding": [{"system": V2_0203_SYSTEM, "code": "TAX"}]},
            "system": CPF_SYSTEM,
            "value": digits,
        }

    if identifier_type == "cns":
        if cns_use not in {"official", "temp"}:
            raise IdentifierValidationError("fhir_invalid_cns_use")
        digits = validate_cns(identifier_value)
        return {
            "use": cns_use,
            "type": {"coding": [{"system": V2_0203_SYSTEM, "code": "HC"}]},
            "system": CNS_SYSTEM,
            "value": digits,
        }

    raise IdentifierValidationError("fhir_invalid_identifier_type")
