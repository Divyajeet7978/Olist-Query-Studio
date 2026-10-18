from app.evaluation import _equal_rows


def test_result_comparison_ignores_row_order_and_allows_float_tolerance() -> None:
    actual = [
        {"month": "2018-04", "amount": 12.34000001},
        {"month": "2018-03", "amount": 9.5},
    ]
    expected = [
        {"month": "2018-03", "amount": 9.5},
        {"month": "2018-04", "amount": 12.34},
    ]

    assert _equal_rows(actual, expected, tolerance=1e-6)


def test_result_comparison_does_not_require_matching_column_aliases() -> None:
    actual = [{"status": "delivered", "count": 96478}]
    expected = [{"status": "delivered", "orders": 96478}]

    assert _equal_rows(actual, expected, tolerance=1e-9)


def test_result_comparison_ignores_column_order() -> None:
    actual = [{"averageScore": 4.086420624, "reviewCount": 99224}]
    expected = [{"reviewCount": 99224, "averageReviewScore": 4.086420624}]

    assert _equal_rows(actual, expected, tolerance=1e-9)


def test_result_comparison_detects_missing_rows_and_wrong_values() -> None:
    expected = [{"orders": 10}]

    assert not _equal_rows([], expected, tolerance=1e-9)
    assert not _equal_rows([{"orders": 9}], expected, tolerance=1e-9)


def test_ranked_results_can_require_the_expected_order() -> None:
    actual = [{"category": "second"}, {"category": "first"}]
    expected = [{"category": "first"}, {"category": "second"}]

    assert _equal_rows(actual, expected, tolerance=1e-9)
    assert not _equal_rows(actual, expected, tolerance=1e-9, ordered=True)


def test_result_comparison_applies_float_tolerance_inside_lists() -> None:
    actual = [{"values": [1.00000001, 2.0]}]
    expected = [{"values": [1.0, 2.0]}]

    assert _equal_rows(actual, expected, tolerance=1e-6)
    assert not _equal_rows([{"values": [1.0]}], expected, tolerance=1e-6)
