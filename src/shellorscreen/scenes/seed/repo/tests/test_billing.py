from decimal import Decimal

from app.billing import currency_symbol, invoice_total, prorated_credit


def test_prorated_credit_half_cycle():
    assert prorated_credit(Decimal("30.00"), 15, 30) == Decimal("15.00")


def test_invoice_total_rounds_each_line():
    assert invoice_total([Decimal("1.005"), Decimal("2.004")]) == Decimal("3.01")


def test_currency_symbol_eur():
    assert currency_symbol("EUR") == "€"
