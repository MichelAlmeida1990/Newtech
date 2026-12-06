"""Basic tests for newtech utility functions."""
import pytest
from newtech.app import amount


def test_amount_valid():
    assert amount('50,00') == 5000
    assert amount('1000,50') == 100050
    assert amount('0,01') == 1


def test_amount_invalid():
    from newtech.app import FormError
    try:
        amount('abc')
        assert False, 'Should have raised FormError'
    except FormError:
        pass

    try:
        amount('')
        assert False, 'Should have raised FormError'
    except FormError:
        pass