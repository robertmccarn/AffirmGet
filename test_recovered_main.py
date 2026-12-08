import unittest

from recovered_main import (
    RunState,
    loan_is_complete,
    parse_detail,
    validate,
    wait_for_matching_detail,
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

        with self.assertRaisesRegex(RuntimeError, "did not expose the selected loan ID"):
            wait_for_matching_detail(FakePage(), "SYNTHETIC-LOAN-001", timeout_ms=25)


if __name__ == "__main__":
    unittest.main()
