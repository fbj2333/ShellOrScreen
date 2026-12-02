from decimal import ROUND_HALF_UP, Decimal

from flask import Blueprint

bp = Blueprint("billing", __name__)

CENT = Decimal("0.01")


def prorated_credit(price: Decimal, days_left: int, days_in_cycle: int) -> Decimal:
    """Credit for the unused part of the current cycle."""
    return (price * days_left / days_in_cycle).quantize(CENT, rounding=ROUND_HALF_UP)


def invoice_total(line_items: list[Decimal]) -> Decimal:
    return sum((item.quantize(CENT, rounding=ROUND_HALF_UP) for item in line_items), Decimal("0"))


def currency_symbol(code: str) -> str:
    return {"USD": "$", "EUR": "€", "GBP": "£"}.get(code, code + " ")
