import re
from decimal import ROUND_HALF_DOWN, Decimal, localcontext

# Plain decimal numbers only, so text such as "01", "1_1" or "nan" stays text
NUMBER_RE = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][-+]?[0-9]+)?")


def to_number(string, max_digits=None, precision=None):
    if string == "" or string is None:
        return None
    try:
        if max_digits is None or precision is None:
            num = float(string)
            return int(num) if num.is_integer() else num
        else:
            with localcontext() as ctx:
                ctx.prec = max_digits
                places = Decimal(10) ** (precision * -1)
                return Decimal(string).quantize(places, ROUND_HALF_DOWN)
    except (TypeError, ValueError, ArithmeticError):
        return None


def cast_str_value(s):
    if not isinstance(s, str) or not NUMBER_RE.fullmatch(s):
        return s

    val = to_number(s)
    return val if val is not None else s


def to_yesno(value: bool):
    """
    Casts a boolean value to a "Yes" or "No" string.
    If the value is None, an empty string is returned.
    """
    if value is None:
        return ""

    return "Yes" if value else "No"
