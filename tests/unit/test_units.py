"""mm–N–s 一致单位制的换算常量与断言辅助（任务 1.1）。"""

from __future__ import annotations

import math

import pytest

from sim.core import units


class TestConversions:
    def test_length_roundtrip_between_m_and_mm(self):
        assert units.m_to_mm(1.0) == 1000.0
        assert units.mm_to_m(1000.0) == pytest.approx(1.0)

    def test_mass_and_density_use_tonne_based_consistent_units(self):
        # N = t·mm/s² ⇒ 质量以 t 计；水的密度 1000 kg/m³ = 1e-9 t/mm³
        assert units.kg_to_tonne(1000.0) == pytest.approx(1.0)
        assert units.tonne_to_kg(1.0) == pytest.approx(1000.0)
        assert units.kg_per_m3_to_tonne_per_mm3(1000.0) == pytest.approx(1e-9)

    def test_modulus_conversions_target_mpa(self):
        # 不锈钢导丝量级：200 GPa = 2e5 MPa = 2e11 Pa
        assert units.gpa_to_mpa(200.0) == pytest.approx(2.0e5)
        assert units.pa_to_mpa(2.0e11) == pytest.approx(2.0e5)
        assert units.mpa_to_pa(2.0e5) == pytest.approx(2.0e11)

    def test_angle_conversions_and_wrap(self):
        assert units.deg_to_rad(180.0) == pytest.approx(math.pi)
        assert units.rad_to_deg(math.pi) == pytest.approx(180.0)
        assert units.wrap_deg(180.0) == pytest.approx(180.0)
        assert units.wrap_deg(-180.0) == pytest.approx(180.0)
        assert units.wrap_deg(190.0) == pytest.approx(-170.0)
        assert units.wrap_deg(720.0 + 45.0) == pytest.approx(45.0)

    def test_divergence_threshold_matches_five_meters_per_second(self):
        assert units.DIVERGENCE_SPEED_MM_S == pytest.approx(5000.0)
        assert units.mm_s_to_m_s(units.DIVERGENCE_SPEED_MM_S) == pytest.approx(5.0)

    def test_default_tick_is_60_hz(self):
        assert units.DEFAULT_TARGET_DT_S == pytest.approx(0.01667, abs=1e-5)


class TestAssertions:
    @pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), "1.0", None, True])
    def test_assert_finite_rejects_non_real_values(self, bad):
        with pytest.raises(units.UnitSystemError):
            units.assert_finite(bad, "value")

    def test_length_and_force_allow_zero_but_reject_negative(self):
        assert units.assert_length_mm(0.0) == 0.0
        assert units.assert_force_n(0.0) == 0.0
        with pytest.raises(units.UnitSystemError):
            units.assert_length_mm(-1e-9)
        with pytest.raises(units.UnitSystemError):
            units.assert_force_n(-0.5)

    def test_positive_length_rejects_zero(self):
        assert units.assert_positive_length_mm(0.89) == pytest.approx(0.89)
        with pytest.raises(units.UnitSystemError):
            units.assert_positive_length_mm(0.0)

    def test_young_modulus_must_be_positive_mpa(self):
        assert units.assert_young_modulus_mpa(1.7e5) == pytest.approx(1.7e5)
        with pytest.raises(units.UnitSystemError) as err:
            units.assert_young_modulus_mpa(0.0)
        assert "MPa" in str(err.value)

    def test_poisson_ratio_bounds(self):
        assert units.assert_poisson_ratio(0.3) == pytest.approx(0.3)
        for bad in (0.5, -1.0, 0.7):
            with pytest.raises(units.UnitSystemError):
                units.assert_poisson_ratio(bad)

    def test_unit_vector_checks_norm(self):
        assert units.assert_unit_vector((0.0, 1.0, 0.0)) == (0.0, 1.0, 0.0)
        inv = 1.0 / math.sqrt(3.0)
        units.assert_unit_vector((inv, inv, inv))
        with pytest.raises(units.UnitSystemError):
            units.assert_unit_vector((0.0, 0.0, 0.0))
        with pytest.raises(units.UnitSystemError):
            units.assert_unit_vector(())

    def test_error_messages_name_the_offending_field(self):
        with pytest.raises(units.UnitSystemError) as err:
            units.assert_length_mm(-3.0, "insertion_mm")
        assert "insertion_mm" in str(err.value)
