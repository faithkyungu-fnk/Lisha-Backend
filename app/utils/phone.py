import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberFormat

DEFAULT_PHONE_REGION = "KE"


def normalize_phone_number(value):
    """Validate and normalize a phone number to E.164 format.

    Numbers without an international country code are interpreted as Kenyan.
    International numbers must include their country calling code.
    """
    if not isinstance(value, str):
        raise TypeError("Phone number must be text.")

    value = value.strip()

    if not value:
        raise ValueError("Phone number cannot be empty.")

    if len(value) > 64:
        raise ValueError("Phone number is too long.")

    try:
        parsed_number = phonenumbers.parse(
            value,
            DEFAULT_PHONE_REGION,
        )
    except NumberParseException as exc:
        raise ValueError("Invalid phone number.") from exc

    if parsed_number.extension:
        raise ValueError("Phone extensions are not supported.")

    if not phonenumbers.is_possible_number(parsed_number):
        raise ValueError("Phone number has an invalid length.")

    if not phonenumbers.is_valid_number(parsed_number):
        raise ValueError("Invalid phone number.")

    return phonenumbers.format_number(
        parsed_number,
        PhoneNumberFormat.E164,
    )
