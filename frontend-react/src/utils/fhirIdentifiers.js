/**
 * Pure utilities for normalizing, formatting, and validating transient
 * Brazilian health identifiers (CPF and CNS) in the FHIR export dialog.
 * Validation mirrors app/services/fhir_identifiers.py.
 */

export const CPF_DIGIT_LIMIT = 11;
export const CNS_DIGIT_LIMIT = 15;

export function normalizeIdentifierDigits(value, maxDigits) {
  const digits = String(value ?? "").replace(/\D/g, "");
  return typeof maxDigits === "number" ? digits.slice(0, maxDigits) : digits;
}

export function formatCpf(value) {
  const digits = normalizeIdentifierDigits(value, CPF_DIGIT_LIMIT);
  if (digits.length <= 3) return digits;
  if (digits.length <= 6) return `${digits.slice(0, 3)}.${digits.slice(3)}`;
  if (digits.length <= 9) return `${digits.slice(0, 3)}.${digits.slice(3, 6)}.${digits.slice(6)}`;
  return `${digits.slice(0, 3)}.${digits.slice(3, 6)}.${digits.slice(6, 9)}-${digits.slice(9)}`;
}

export function formatCns(value) {
  const digits = normalizeIdentifierDigits(value, CNS_DIGIT_LIMIT);
  if (digits.length <= 3) return digits;
  if (digits.length <= 7) return `${digits.slice(0, 3)} ${digits.slice(3)}`;
  if (digits.length <= 11) return `${digits.slice(0, 3)} ${digits.slice(3, 7)} ${digits.slice(7)}`;
  return `${digits.slice(0, 3)} ${digits.slice(3, 7)} ${digits.slice(7, 11)} ${digits.slice(11)}`;
}

export function formatIdentifier(type, value) {
  if (type === "cns") return formatCns(value);
  return formatCpf(value);
}

/**
 * Computes the caret index in `formattedValue` corresponding to the same
 * number of digits that appeared before `selectionStart` in `rawValue`.
 */
export function computeFormattedCaret(rawValue, formattedValue, selectionStart) {
  if (typeof selectionStart !== "number" || selectionStart < 0) {
    return formattedValue.length;
  }
  const digitsBeforeCaret = normalizeIdentifierDigits(
    String(rawValue ?? "").slice(0, selectionStart)
  ).length;
  if (digitsBeforeCaret === 0) return 0;

  let seenDigits = 0;
  for (let i = 0; i < formattedValue.length; i += 1) {
    if (/\d/.test(formattedValue[i])) {
      seenDigits += 1;
      if (seenDigits === digitsBeforeCaret) {
        return i + 1;
      }
    }
  }
  return formattedValue.length;
}

/**
 * Handles Backspace ("backward") or Delete ("forward") when the caret is
 * adjacent to a mask separator, deleting the nearest digit in that direction
 * and returning `{ value, caret }`, or `null` when normal editing applies.
 */
export function deleteAroundSeparator(type, value, caretIndex, direction) {
  const str = String(value ?? "");
  if (typeof caretIndex !== "number" || caretIndex < 0 || caretIndex > str.length) {
    return null;
  }

  let targetDigitIndex = -1;
  if (direction === "backward") {
    if (caretIndex === 0 || !/\D/.test(str[caretIndex - 1])) {
      return null;
    }
    for (let i = caretIndex - 1; i >= 0; i -= 1) {
      if (/\d/.test(str[i])) {
        targetDigitIndex = i;
        break;
      }
    }
  } else if (direction === "forward") {
    if (caretIndex >= str.length || !/\D/.test(str[caretIndex])) {
      return null;
    }
    for (let i = caretIndex; i < str.length; i += 1) {
      if (/\d/.test(str[i])) {
        targetDigitIndex = i;
        break;
      }
    }
  } else {
    return null;
  }

  if (targetDigitIndex === -1) {
    return null;
  }

  const rawWithoutDigit = str.slice(0, targetDigitIndex) + str.slice(targetDigitIndex + 1);
  const rawCaret = direction === "backward" && targetDigitIndex < caretIndex
    ? caretIndex - 1
    : caretIndex;
  const formatted = formatIdentifier(type, rawWithoutDigit);
  const caret = computeFormattedCaret(rawWithoutDigit, formatted, rawCaret);
  return { value: formatted, caret };
}

export function validateCpf(value) {
  const digits = normalizeIdentifierDigits(value);
  if (digits.length !== CPF_DIGIT_LIMIT || /^(\d)\1{10}$/.test(digits)) {
    return false;
  }

  let firstSum = 0;
  for (let i = 0; i < 9; i += 1) {
    firstSum += Number(digits[i]) * (10 - i);
  }
  let firstDigit = (firstSum * 10) % 11;
  if (firstDigit === 10) firstDigit = 0;

  let secondSum = 0;
  for (let i = 0; i < 10; i += 1) {
    secondSum += Number(digits[i]) * (11 - i);
  }
  let secondDigit = (secondSum * 10) % 11;
  if (secondDigit === 10) secondDigit = 0;

  return Number(digits[9]) === firstDigit && Number(digits[10]) === secondDigit;
}

export function validateCns(value) {
  const digits = normalizeIdentifierDigits(value);
  if (digits.length !== CNS_DIGIT_LIMIT || /^(\d)\1{14}$/.test(digits)) {
    return false;
  }

  const lead = digits[0];
  if (lead === "1" || lead === "2") {
    const pis = digits.slice(0, 11);
    let total = 0;
    for (let i = 0; i < 11; i += 1) {
      total += Number(pis[i]) * (15 - i);
    }
    let dv = 11 - (total % 11);
    if (dv === 11) dv = 0;

    let expected;
    if (dv === 10) {
      total += 2;
      dv = 11 - (total % 11);
      expected = `${pis}001${dv}`;
    } else {
      expected = `${pis}000${dv}`;
    }
    return digits === expected;
  }

  if (lead === "7" || lead === "8" || lead === "9") {
    let total = 0;
    for (let i = 0; i < CNS_DIGIT_LIMIT; i += 1) {
      total += Number(digits[i]) * (15 - i);
    }
    return total % 11 === 0;
  }

  return false;
}

export function validateIdentifier(type, value) {
  if (type === "cpf") return validateCpf(value);
  if (type === "cns") return validateCns(value);
  return false;
}
