"""面向读者的工程数值格式，仅用于文本展示。"""

import math


def display_number(value: object, *, precision: int = 5) -> str:
    if type(value) is int:
        return str(value)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(number):
        return "—"
    if number.is_integer() and abs(number) < 1e16:
        return str(int(number))
    digits = format(number, f".{precision}g")
    # 常见的压力、转速等用十进制便于阅读，微小量保留科学计数法。
    if "e+" in digits and abs(number) < 1e16:
        return f"{float(digits):.0f}"
    return digits
