"""String expressions used by 1C instruction builders."""


def bsl_string_literal(value: str) -> str:
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    return " + Символы.ПС + ".join(
        f'"{part.replace(chr(34), chr(34) * 2)}"' for part in normalized.split("\n")
    )
