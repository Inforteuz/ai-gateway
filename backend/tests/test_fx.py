"""Catalog prices derived from the day's USD rate (app/fx.py).

A wrong rate would mischarge every request, so the guards matter more than the
conversion: a value outside the sane band, or one that jumps too far in a single
update, must be refused and leave the stored price untouched.
"""
import pytest

from app import fx
from .conftest import add_model

MICRO = fx.MICRO
RATE = 12_000 * MICRO       # 12 000 UZS per USD


def test_rejects_rate_below_the_sane_band():
    with pytest.raises(fx.RateRejected):
        fx.check(100 * MICRO, None)


def test_rejects_rate_above_the_sane_band():
    with pytest.raises(fx.RateRejected):
        fx.check(90_000 * MICRO, None)


def test_rejects_a_jump_larger_than_max_move():
    with pytest.raises(fx.RateRejected):
        fx.check(int(RATE * 1.5), RATE)


def test_accepts_a_small_move():
    assert fx.check(int(RATE * 1.02), RATE) == int(RATE * 1.02)


def test_accepts_any_sane_rate_when_there_is_no_previous_one():
    assert fx.check(RATE, None) == RATE


def test_price_follows_reference_rate_and_share():
    # $5 per 1M at 12 000 and a 50% share = 30 000 UZS
    assert fx.price_micro_uzs(5 * MICRO, RATE, 50) == 30_000 * MICRO
    # the same reference at full price doubles it
    assert fx.price_micro_uzs(5 * MICRO, RATE, 100) == 60_000 * MICRO


def test_cheap_models_keep_a_usable_price():
    """$0.10 per 1M must not round away to zero."""
    assert fx.price_micro_uzs(MICRO // 10, RATE, 50) == 600 * MICRO


def test_no_reference_price_means_no_derived_price():
    assert fx.price_micro_uzs(0, RATE, 50) == 0


def test_stored_rate_ignores_a_corrupt_setting():
    assert fx.stored_rate({"fx_usd_uzs": "not-a-number"}) == fx.FALLBACK_RATE
    assert fx.stored_rate({"fx_usd_uzs": str(900 * MICRO)}) == fx.FALLBACK_RATE
    assert fx.stored_rate({"fx_usd_uzs": str(RATE)}) == RATE


def test_ref_pct_falls_back_when_out_of_range():
    assert fx.ref_pct({"price_ref_pct": "0"}) == 50
    assert fx.ref_pct({"price_ref_pct": "abc"}) == 50
    assert fx.ref_pct({"price_ref_pct": "30"}) == 30


def test_me_sends_the_rate_for_the_currency_switch(env):
    """The console shows dollars only as a view: it needs the day's rate, nothing else."""
    r = env.client.get("/portal/auth/me")
    assert r.status_code == 200 and r.json()["site"]["usd_rate"] is None
    env.db.set_setting("fx_usd_uzs", "12017700000")
    assert env.client.get("/portal/auth/me").json()["site"]["usd_rate"] == 12017.7


def test_repricing_preserves_manually_priced_side(env):
    add_model(env, "mixed-rate", price_in=25_000 * MICRO, price_out=50_000 * MICRO)
    with env.db.tx() as c:
        c.execute("UPDATE models SET ref_price_in_usd=? WHERE id=?", (5 * MICRO, "mixed-rate"))
    assert fx.reprice(env.db, rate=RATE, pct=50) == 1
    assert tuple(env.db.one("SELECT price_in_per_1m, price_out_per_1m FROM models WHERE id=?", ("mixed-rate",))) == (
        30_000 * MICRO, 50_000 * MICRO)
    assert fx.reprice(env.db, rate=RATE, pct=50) == 0


def test_sub_rounding_step_reference_is_not_free():
    assert fx.price_micro_uzs(MICRO // 1000, RATE, 30) == 3_600_000
