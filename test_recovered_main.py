import unittest

from payoff_estimator import estimate_payoff

from recovered_main import (
    RunState,
    loan_is_complete,
    parse_detail,
    refresh_payoff_estimates,
    validate,
    wait_for_matching_detail,
    _route_identifies_loan,
    discover_cards,
)


class DetailParserTests(unittest.TestCase):
    def test_payment_records_remain_associated_with_their_loan(self):
        text = """Example Merchant
Affirm Virtual Card
12 payments left
Paid to date $17.00
Remaining $173.79
Paid: Aug 15
Visa •••• 0000
-$17.00
Adjustment: Aug 16
-$7.46
Processed: Aug 17
$170.00
AutoPay: Sep 17
$15.37
"""
        loan, payments = parse_detail(
            "SYNTHETIC-LOAN-001",
            {"merchant": "Example Merchant", "next_amount": "$15.37", "next_date": "Sep 17"},
            text,
            "2026-01-01T00:00:00+00:00",
        )
        self.assertEqual(loan["LoanID"], "SYNTHETIC-LOAN-001")
        self.assertEqual(loan["RemainingBalance"], "$173.79")
        self.assertEqual(
            [(p["LoanID"], p["PaymentType"], p["Amount"]) for p in payments],
            [
                ("SYNTHETIC-LOAN-001", "Paid", "-$17.00"),
                ("SYNTHETIC-LOAN-001", "Adjustment", "-$7.46"),
                ("SYNTHETIC-LOAN-001", "Processed", "$170.00"),
                ("SYNTHETIC-LOAN-001", "AutoPay", "$15.37"),
            ],
        )
        self.assertEqual([p["Status"] for p in payments], [
            "Paid", "Adjustment", "Processed", "AutoPay"
        ])

    def test_checkpoint_requires_identity_and_balance_to_be_complete(self):
        self.assertTrue(loan_is_complete({
            "LoanID": "SYNTHETIC-LOAN-001",
            "Merchant": "Example Merchant",
            "RemainingBalance": "$173.79",
        }))
        self.assertFalse(loan_is_complete({
            "LoanID": "SYNTHETIC-LOAN-001",
            "Merchant": "Example Merchant",
            "RemainingBalance": "",
        }))
        self.assertFalse(loan_is_complete({"LoanID": "SYNTHETIC-LOAN-001"}))

    def test_validation_reports_duplicates_missing_and_incomplete_rows(self):
        complete = {
            "LoanID": "SYNTHETIC-LOAN-001",
            "Merchant": "Example Merchant",
            "RemainingBalance": "$173.79",
        }
        incomplete = {
            "LoanID": "SYNTHETIC-LOAN-002",
            "Merchant": "Example Merchant",
            "RemainingBalance": "",
        }
        state = RunState(
            run_id="test",
            started_at="2026-01-01T00:00:00+00:00",
            discovered_ids=[
                "SYNTHETIC-LOAN-001",
                "SYNTHETIC-LOAN-002",
                "SYNTHETIC-LOAN-003",
            ],
            loans=[complete, dict(complete), incomplete],
        )
        result = validate(state)
        self.assertEqual(result["duplicate_loan_ids"], ["SYNTHETIC-LOAN-001"])
        self.assertEqual(result["missing_detail_extractions"], ["SYNTHETIC-LOAN-003"])
        self.assertEqual(result["incomplete_loan_records"], ["SYNTHETIC-LOAN-002"])
        self.assertEqual(result["field_coverage"]["RemainingBalance"]["populated"], 2)
        self.assertEqual(result["field_coverage"]["RemainingBalance"]["missing"], 1)

    def test_affirm_detail_route_identifies_exact_selected_loan(self):
        self.assertTrue(_route_identifies_loan(
            "https://www.affirm.com/u/loans/R0CG-B5FB", "R0CG-B5FB"
        ))
        self.assertFalse(_route_identifies_loan(
            "https://www.affirm.com/u/loans/R0CG-B5FB", "LNGV-23YU"
        ))
        self.assertFalse(_route_identifies_loan(
            "https://www.affirm.com/u/loans", "R0CG-B5FB"
        ))
        self.assertFalse(_route_identifies_loan(
            "https://www.affirm.com/u/other/R0CG-B5FB", "R0CG-B5FB"
        ))

    def test_detail_identity_can_be_verified_by_current_route(self):
        class FakeDetail:
            def wait_for(self, **kwargs):
                return None

            def get_attribute(self, name):
                return ""

            def inner_text(self):
                return "Details for selected loan"

        class FakePage:
            url = "https://www.affirm.com/u/loans/R0CG-B5FB"

            def locator(self, selector):
                return FakeDetail()

        detail, text = wait_for_matching_detail(
            FakePage(), "R0CG-B5FB", timeout_ms=25
        )
        self.assertEqual(text, "Details for selected loan")
        self.assertIsNotNone(detail)

    def test_discovery_counts_unique_tiles_after_full_list_traversal(self):
        class FakeCard:
            def __init__(self, loan_id, merchant):
                self.loan_id = loan_id
                self.merchant = merchant

            def is_visible(self):
                return True

            def get_attribute(self, name):
                return f"loan-{self.loan_id}" if name == "id" else ""

            def inner_text(self):
                return f"{self.merchant}\\nAffirm Virtual Card\\n$10.00 due · Dec 9"

        class FakeCards:
            def __init__(self):
                self.items = [
                    FakeCard("AAAA-1111", "Merchant A"),
                    FakeCard("BBBB-2222", "Merchant B"),
                ]

            def count(self):
                return len(self.items)

            def nth(self, index):
                return self.items[index]

        class FakePage:
            def __init__(self):
                self.cards = FakeCards()

            def locator(self, selector):
                return self.cards

            def evaluate(self, script, args):
                return {"kind": "nested", "at_end": True, "top": 100, "height": 100, "client": 100}

            def wait_for_timeout(self, milliseconds):
                pass

        report = {}
        cards = discover_cards(FakePage(), report=report, max_scroll_steps=5)
        self.assertEqual([card["loan_id"] for card in cards], ["AAAA-1111", "BBBB-2222"])
        self.assertEqual(report["initial_dom_tile_count"], 2)
        self.assertEqual(report["unique_loan_count"], 2)
        self.assertTrue(report["discovery_complete"])
        self.assertTrue(report["reached_list_end"])

    def test_discovery_refuses_to_claim_complete_when_scroll_limit_hit(self):
        class FakeCard:
            def is_visible(self):
                return True

            def get_attribute(self, name):
                return "loan-AAAA-1111" if name == "id" else ""

            def inner_text(self):
                return "Merchant A\\nAffirm Virtual Card"

        class FakeCards:
            def count(self):
                return 1

            def nth(self, index):
                return FakeCard()

        class FakePage:
            def locator(self, selector):
                return FakeCards()

            def evaluate(self, script, args):
                return {"kind": "nested", "at_end": False, "top": 50, "height": 500, "client": 100}

            def wait_for_timeout(self, milliseconds):
                pass

        report = {}
        with self.assertRaisesRegex(RuntimeError, "did not reach a stable end"):
            discover_cards(FakePage(), report=report, max_scroll_steps=2)
        self.assertFalse(report["discovery_complete"])
        self.assertEqual(report["unique_loan_count"], 1)

    def test_detail_identity_mismatch_is_rejected(self):
        class FakeDetail:
            def wait_for(self, **kwargs):
                return None

            def get_attribute(self, name):
                return ""

            def inner_text(self):
                return "Example Merchant Remaining $173.79"

        class FakePage:
            def locator(self, selector):
                return FakeDetail()

        with self.assertRaisesRegex(RuntimeError, "did not identify the selected loan"):
            wait_for_matching_detail(FakePage(), "SYNTHETIC-LOAN-001", timeout_ms=25)


    def test_detail_parser_accepts_label_variants_and_keeps_payoff_distinct(self):
        text = """Example Merchant
Affirm Virtual Card
Purchase amount: $351.48
Interest rate: 29.99%
Total payments: $390.00
Paid to date: $210.98
Remaining balance: $140.50
Payoff amount: $138.72
5 payments left
"""
        loan, _ = parse_detail(
            "SYNTHETIC-LOAN-002",
            {"merchant": "Example Merchant", "next_amount": "", "next_date": ""},
            text,
            "2026-12-08T00:00:00+00:00",
        )
        self.assertEqual(loan["PurchasePrice"], "$351.48")
        self.assertEqual(loan["APR"], "29.99%")
        self.assertEqual(loan["TotalScheduledPayments"], "$390.00")
        self.assertEqual(loan["RemainingBalance"], "$140.50")
        self.assertEqual(loan["PayoffAmount"], "$138.72")
        self.assertNotEqual(loan["PayoffAmount"], loan["RemainingBalance"])

    def test_detail_attributes_and_schedule_events_are_read_from_separate_tabs(self):
        details = """Example Merchant
Affirm Virtual Card
Purchase price: $351.48
Total of payments: $390.00
"""
        schedule = """APR 29.99%
Paid to date $210.98
Remaining $140.50
5 payments left
Paid: Nov 1
-$30.14
"""
        loan, payments = parse_detail(
            "SYNTHETIC-LOAN-TABS",
            {"merchant": "Example Merchant", "next_amount": "$30.14", "next_date": "Jan 1"},
            details,
            "2026-12-08T00:00:00+00:00",
            schedule_text=schedule,
        )
        self.assertEqual(loan["PurchasePrice"], "$351.48")
        self.assertEqual(loan["TotalScheduledPayments"], "$390.00")
        self.assertEqual(loan["APR"], "29.99%")
        self.assertEqual(loan["RemainingBalance"], "$140.50")
        self.assertEqual(len(payments), 1)
        self.assertEqual(payments[0]["PaymentType"], "Paid")
        self.assertEqual(payments[0]["Amount"], "-$30.14")

    def test_detail_parser_does_not_infer_payoff_from_remaining_balance(self):
        text = """Example Merchant
Remaining $140.50
"""
        loan, _ = parse_detail(
            "SYNTHETIC-LOAN-003",
            {"merchant": "Example Merchant", "next_amount": "", "next_date": ""},
            text,
            "2026-12-08T00:00:00+00:00",
        )
        self.assertEqual(loan["RemainingBalance"], "$140.50")
        self.assertEqual(loan["PayoffAmount"], "")

    def test_field_label_evidence_excludes_sensitive_values(self):
        from recovered_main import field_label_evidence
        evidence = field_label_evidence(
            "Merchant Example Shop\nPurchase price $351.48\nAPR 29.99%\n"
            "Remaining $140.50\nPayoff amount $138.72"
        )
        fields = {item["field"] for item in evidence}
        self.assertTrue({"PurchasePrice", "APR", "RemainingBalance", "PayoffAmount"}.issubset(fields))
        serialized = str(evidence)
        self.assertNotIn("$351.48", serialized)
        self.assertNotIn("$140.50", serialized)
        self.assertNotIn("$138.72", serialized)
        self.assertNotIn("29.99", serialized)



class PayoffEstimatorTests(unittest.TestCase):
    def test_discounts_only_future_autopay_events_using_actual_dates(self):
        result = estimate_payoff(
            "35.88% APR",
            [
                {"PaymentType": "Paid", "PaymentDate": "Nov 1", "Amount": "-$10.00"},
                {"PaymentType": "Adjustment", "PaymentDate": "Nov 2", "Amount": "-$9.69"},
                {"PaymentType": "AutoPay", "PaymentDate": "Dec 11", "Amount": "$10.50"},
                {"PaymentType": "AutoPay", "PaymentDate": "Jan 11, 2027", "Amount": "$10.50"},
            ],
            "2026-12-08T12:00:00+00:00",
        )
        self.assertEqual(result["valuation_date"], "2026-12-08")
        self.assertEqual(result["future_payment_count"], "2")
        self.assertEqual(result["method"], "daily_apr_discount_nominal_365")
        self.assertEqual(result["confidence"], "indicative")
        self.assertTrue(result["amount"])
        self.assertLess(float(result["amount"]), 21.00)

    def test_resume_refreshes_estimates_from_checkpoint_payments(self):
        state = RunState(
            run_id="synthetic-run",
            started_at="2026-12-08T00:00:00+00:00",
            loans=[{
                "LoanID": "SYNTHETIC-RESUME",
                "APR": "35.88% APR",
                "RemainingBalance": "$21.00",
                "PayoffAmount": "",
                "EstimatedPayoffAmount": "",
            }],
            payments=[
                {
                    "LoanID": "SYNTHETIC-RESUME",
                    "PaymentType": "AutoPay",
                    "PaymentDate": "Dec 11, 2026",
                    "Amount": "$10.50",
                },
                {
                    "LoanID": "SYNTHETIC-RESUME",
                    "PaymentType": "AutoPay",
                    "PaymentDate": "Jan 11, 2027",
                    "Amount": "$10.50",
                },
                {
                    "LoanID": "SYNTHETIC-RESUME",
                    "PaymentType": "Paid",
                    "PaymentDate": "Nov 11, 2026",
                    "Amount": "-$10.50",
                },
            ],
        )
        refresh_payoff_estimates(state)
        loan = state.loans[0]
        self.assertTrue(loan["EstimatedPayoffAmount"])
        self.assertEqual(loan["EstimatedPayoffConfidence"], "indicative")
        self.assertEqual(loan["PayoffAmount"], "")
        self.assertTrue(loan["EstimatedPayoffValuationDate"])

    def test_missing_apr_or_schedule_returns_null_estimate(self):
        missing_rate = estimate_payoff(
            "", [{"PaymentType": "AutoPay", "PaymentDate": "Dec 11", "Amount": "$10.50"}],
            "2026-12-08T00:00:00+00:00",
        )
        missing_schedule = estimate_payoff(
            "35.88% APR", [], "2026-12-08T00:00:00+00:00"
        )
        self.assertEqual(missing_rate["amount"], "")
        self.assertEqual(missing_rate["confidence"], "unavailable")
        self.assertEqual(missing_schedule["amount"], "")
        self.assertEqual(missing_schedule["future_payment_count"], "0")

    def test_parse_detail_populates_estimate_without_filling_actual_payoff(self):
        loan, _ = parse_detail(
            "SYNTHETIC-ESTIMATE",
            {"merchant": "Example Merchant", "next_amount": "", "next_date": ""},
            """Example Merchant
Purchase price $100.00
Interest (35.88% APR)
Total of payments $112.00""",
            "2026-12-08T00:00:00+00:00",
            schedule_text="""10 payments left
Remaining $102.31
AutoPay: Dec 11
$10.50
AutoPay: Jan 11, 2027
$10.50
""",
        )
        self.assertEqual(loan["PayoffAmount"], "")
        self.assertEqual(loan["PayoffQuoteTimestamp"], "")
        self.assertTrue(loan["EstimatedPayoffAmount"])
        self.assertEqual(loan["EstimatedPayoffValuationDate"], "2026-12-08")
        self.assertEqual(loan["EstimatedPayoffConfidence"], "indicative")
        self.assertEqual(loan["OutstandingPrincipal"], "")
        self.assertEqual(loan["AccruedInterest"], "")


if __name__ == "__main__":
    unittest.main()
