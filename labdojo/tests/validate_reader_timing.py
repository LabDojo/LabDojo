"""Unit tests for the public plate-reader timing reference algorithm."""

from __future__ import annotations

import copy
import math
import unittest

from labdojo.calibration.reader_timing import (
    fit_seconds,
    metrics,
    seconds_for_reads,
)


class SecondsForReadsTests(unittest.TestCase):
    """Tests for seconds_for_reads."""

    def test_hand_calculated_valid_cases(self) -> None:
        self.assertEqual(seconds_for_reads(0.25, 96), 24.0)
        self.assertEqual(seconds_for_reads(seconds_per_read=1.5, count=1), 1.5)
        result_from_int_rate = seconds_for_reads(2, 12)
        self.assertIs(type(result_from_int_rate), float)
        self.assertEqual(result_from_int_rate, 24.0)

    def test_boundary_values(self) -> None:
        self.assertEqual(seconds_for_reads(1e-6, 1), 1e-6)
        self.assertEqual(seconds_for_reads(86400, 1), 86400.0)
        self.assertEqual(seconds_for_reads(86400.0, 96), 8294400.0)

    def test_invalid_seconds_per_read_raises_value_error(self) -> None:
        bad_rates = [
            True,
            False,
            0,
            0.0,
            -1.0,
            9.999999e-7,
            86400.0001,
            float("inf"),
            float("-inf"),
            float("nan"),
            10**400,
            -(10**400),
            "0.5",
            None,
            [0.5],
        ]
        for bad_rate in bad_rates:
            with self.subTest(bad_rate=bad_rate):
                with self.assertRaises(ValueError):
                    seconds_for_reads(bad_rate, 1)  # type: ignore[arg-type]

    def test_invalid_count_raises_value_error(self) -> None:
        bad_counts = [
            True,
            False,
            0,
            -1,
            97,
            10**400,
            1.0,
            2.5,
            float("inf"),
            float("nan"),
            "12",
            None,
        ]
        for bad_count in bad_counts:
            with self.subTest(bad_count=bad_count):
                with self.assertRaises(ValueError):
                    seconds_for_reads(1.0, bad_count)  # type: ignore[arg-type]


class FitSecondsTests(unittest.TestCase):
    """Tests for fit_seconds."""

    def test_exact_linear_synthetic_data_list_and_tuple(self) -> None:
        rows_list = [
            {"count": 1, "elapsed_s": 0.25},
            {"count": 12, "elapsed_s": 3.0},
            {"count": 48, "elapsed_s": 12.0},
            {"count": 96, "elapsed_s": 24.0},
        ]
        rows_tuple = tuple(copy.deepcopy(rows_list))

        fitted_list = fit_seconds(rows_list)
        fitted_tuple = fit_seconds(rows_tuple)
        self.assertIs(type(fitted_list), float)
        self.assertAlmostEqual(fitted_list, 0.25, places=12)
        self.assertAlmostEqual(fitted_tuple, 0.25, places=12)

    def test_hand_calculated_noisy_ols_through_origin(self) -> None:
        # sum(c * y) = 1*2 + 2*3 + 2*5 = 18, sum(c^2) = 1 + 4 + 4 = 9 -> 2.0
        rows = [
            {"count": 1, "elapsed_s": 2.0},
            {"count": 2, "elapsed_s": 3.0},
            {"count": 2, "elapsed_s": 5.0},
        ]
        fitted = fit_seconds(rows)
        self.assertIs(type(fitted), float)
        self.assertAlmostEqual(fitted, 2.0, places=12)

    def test_hand_calculated_ols_with_unequal_counts_and_int_elapsed(self) -> None:
        # sum(c * y) = 1*3 + 1*3 + 2*3 + 2*3 = 18, sum(c^2) = 1 + 1 + 4 + 4 = 10 -> 1.8
        rows = (
            {"count": 1, "elapsed_s": 3},
            {"count": 1, "elapsed_s": 3},
            {"count": 2, "elapsed_s": 3},
            {"count": 2, "elapsed_s": 3},
        )
        fitted = fit_seconds(rows)
        self.assertAlmostEqual(fitted, 1.8, places=12)

        # Verify fitted rate minimizes RMSE compared with nearby perturbations.
        base_rmse = metrics(rows, fitted)["rmse_s"]
        self.assertLess(base_rmse, metrics(rows, fitted + 0.05)["rmse_s"])
        self.assertLess(base_rmse, metrics(rows, fitted - 0.05)["rmse_s"])

    def test_fit_boundary_values_and_immutability(self) -> None:
        low_rows = [{"count": 1, "elapsed_s": 1e-6}]
        high_rows = [{"count": 96, "elapsed_s": 86400.0 * 96}]
        snapshot = copy.deepcopy(high_rows)

        self.assertEqual(fit_seconds(low_rows), 1e-6)
        self.assertEqual(fit_seconds(high_rows), 86400.0)
        self.assertEqual(high_rows, snapshot)

    def test_out_of_range_and_overflow_fit_raises_value_error(self) -> None:
        bad_row_sets = [
            [{"count": 1, "elapsed_s": 9.99999e-7}],
            [{"count": 96, "elapsed_s": 1e-5}],
            [{"count": 1, "elapsed_s": 86400.0001}],
            [{"count": 2, "elapsed_s": 172800.1}],
            [{"count": 2, "elapsed_s": 1e308}],
            [{"count": 1, "elapsed_s": 1e308}, {"count": 1, "elapsed_s": 1e308}],
            [{"count": 96, "elapsed_s": 5e-324}],
        ]
        for bad_rows in bad_row_sets:
            with self.subTest(bad_rows=bad_rows):
                with self.assertRaises(ValueError):
                    fit_seconds(bad_rows)

    def test_invalid_rows_container_and_fields_raise_value_error(self) -> None:
        bad_inputs = [
            [],
            (),
            None,
            "rows",
            {"count": 1, "elapsed_s": 1.0},
            {1, 2},
            ({"count": 1, "elapsed_s": 1.0} for _ in range(1)),
            [None],
            [(1, 1.0)],
            [{}],
            [{"count": 1}],
            [{"elapsed_s": 1.0}],
            [{"count": 1, "elapsed_s": 1.0, "extra": 0}],
            [{"count": True, "elapsed_s": 1.0}],
            [{"count": False, "elapsed_s": 1.0}],
            [{"count": 0, "elapsed_s": 1.0}],
            [{"count": 97, "elapsed_s": 1.0}],
            [{"count": 2.0, "elapsed_s": 1.0}],
            [{"count": 1, "elapsed_s": True}],
            [{"count": 1, "elapsed_s": False}],
            [{"count": 1, "elapsed_s": 0.0}],
            [{"count": 1, "elapsed_s": -0.5}],
            [{"count": 1, "elapsed_s": float("inf")}],
            [{"count": 1, "elapsed_s": float("-inf")}],
            [{"count": 1, "elapsed_s": float("nan")}],
            [{"count": 1, "elapsed_s": 10**400}],
            [{"count": 1, "elapsed_s": "1.0"}],
            [{"count": 1, "elapsed_s": 1.0}, {"count": 97, "elapsed_s": 97.0}],
        ]
        for bad_input in bad_inputs:
            with self.subTest(bad_input=bad_input):
                with self.assertRaises(ValueError):
                    fit_seconds(bad_input)  # type: ignore[arg-type]


class MetricsTests(unittest.TestCase):
    """Tests for metrics."""

    def test_exact_fit_produces_zero_metrics_and_exact_keys(self) -> None:
        rows = [
            {"count": 8, "elapsed_s": 2.0},
            {"count": 24, "elapsed_s": 6.0},
            {"count": 96, "elapsed_s": 24.0},
        ]
        result = metrics(rows, 0.25)
        self.assertEqual(
            set(result.keys()),
            {"rmse_s", "mae_s", "bias_s", "max_abs_s"},
        )
        for value in result.values():
            self.assertIs(type(value), float)
            self.assertEqual(value, 0.0)

    def test_hand_calculated_mixed_sign_errors_and_bias_sign(self) -> None:
        # rate = 0.5 -> predictions are 5.0 and 10.0.
        # errors (pred - obs): (5 - 4) = +1.0, (10 - 17) = -7.0.
        # bias_s = (1 - 7)/2 = -3.0, mae_s = (1 + 7)/2 = 4.0,
        # rmse_s = sqrt((1 + 49)/2) = 5.0, max_abs_s = 7.0.
        rows = (
            {"count": 10, "elapsed_s": 4.0},
            {"count": 20, "elapsed_s": 17.0},
        )
        result = metrics(rows, 0.5)
        self.assertEqual(
            set(result.keys()),
            {"rmse_s", "mae_s", "bias_s", "max_abs_s"},
        )
        self.assertEqual(result["bias_s"], -3.0)
        self.assertEqual(result["mae_s"], 4.0)
        self.assertEqual(result["rmse_s"], 5.0)
        self.assertEqual(result["max_abs_s"], 7.0)

    def test_positive_bias_when_overpredicting(self) -> None:
        # rate = 0.5 -> predictions are 5.0 and 10.0.
        # errors (pred - obs): +1.0 and +7.0 -> bias +4.0, mae 4.0, rmse 5.0, max_abs 7.0.
        rows = [
            {"count": 10, "elapsed_s": 4.0},
            {"count": 20, "elapsed_s": 3.0},
        ]
        result = metrics(rows, 0.5)
        self.assertEqual(result["bias_s"], 4.0)
        self.assertEqual(result["mae_s"], 4.0)
        self.assertEqual(result["rmse_s"], 5.0)
        self.assertEqual(result["max_abs_s"], 7.0)

    def test_hand_calculated_metrics_at_ols_fit(self) -> None:
        # With fitted rate 1.8:
        # rows of count 1 (obs 3): error = -1.2 (x2)
        # rows of count 2 (obs 3): error = +0.6 (x2)
        # equal-weight per record:
        # bias = -0.3, mae = 0.9, rmse = sqrt(0.9), max_abs = 1.2
        rows = [
            {"count": 1, "elapsed_s": 3.0},
            {"count": 1, "elapsed_s": 3.0},
            {"count": 2, "elapsed_s": 3.0},
            {"count": 2, "elapsed_s": 3.0},
        ]
        snapshot = copy.deepcopy(rows)
        fitted = fit_seconds(rows=rows)
        result = metrics(rows=rows, seconds_per_read=fitted)

        self.assertEqual(rows, snapshot)
        self.assertAlmostEqual(result["bias_s"], -0.3, places=12)
        self.assertAlmostEqual(result["mae_s"], 0.9, places=12)
        self.assertAlmostEqual(result["rmse_s"], math.sqrt(0.9), places=12)
        self.assertAlmostEqual(result["max_abs_s"], 1.2, places=12)

    def test_equal_weight_per_record_cumulative_error(self) -> None:
        # Row 1: count=1, pred=1.0, obs=1.0 -> error=0.0
        # Row 2: count=96, pred=96.0, obs=106.0 -> error=-10.0
        # Equal weight over 2 records (not weighted by count or per-read):
        # bias=-5.0, mae=5.0, rmse=sqrt(50.0), max_abs=10.0.
        rows = [
            {"count": 1, "elapsed_s": 1.0},
            {"count": 96, "elapsed_s": 106.0},
        ]
        result = metrics(rows, 1.0)
        self.assertEqual(result["bias_s"], -5.0)
        self.assertEqual(result["mae_s"], 5.0)
        self.assertAlmostEqual(result["rmse_s"], math.sqrt(50.0), places=12)
        self.assertEqual(result["max_abs_s"], 10.0)

    def test_invalid_inputs_and_overflow_raise_value_error(self) -> None:
        valid_rows = [{"count": 1, "elapsed_s": 1.0}]
        bad_rates = [
            True,
            False,
            0.0,
            -1.0,
            9.99999e-7,
            86400.1,
            float("inf"),
            float("nan"),
            10**400,
            "1.0",
            None,
        ]
        for bad_rate in bad_rates:
            with self.subTest(bad_rate=bad_rate):
                with self.assertRaises(ValueError):
                    metrics(valid_rows, bad_rate)  # type: ignore[arg-type]

        bad_row_cases = [
            [],
            (),
            {"count": 1, "elapsed_s": 1.0},
            [{"count": 1, "elapsed_s": 1.0, "extra": 1}],
            [{"count": True, "elapsed_s": 1.0}],
            [{"count": 1, "elapsed_s": False}],
            [{"count": 1, "elapsed_s": 0.0}],
            [{"count": 1, "elapsed_s": float("inf")}],
            [{"count": 1, "elapsed_s": float("nan")}],
            [{"count": 1, "elapsed_s": 10**400}],
            [{"count": 1, "elapsed_s": 1e200}],
            [{"count": 1, "elapsed_s": 1e154}, {"count": 1, "elapsed_s": 1e154}],
            [{"count": 1, "elapsed_s": 1e308}, {"count": 1, "elapsed_s": 1e308}],
        ]
        for bad_rows in bad_row_cases:
            with self.subTest(bad_rows=bad_rows):
                with self.assertRaises(ValueError):
                    metrics(bad_rows, 1.0)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
