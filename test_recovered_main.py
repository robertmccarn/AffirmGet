import unittest

from recovered_main import RunState, parse_detail, validate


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

    def test_validation_reports_duplicates_without_deduplicating(self):
        row = {"LoanID": "SYNTHETIC-LOAN-001"}
        state = RunState(
            run_id="test",
            started_at="2026-01-01T00:00:00+00:00",
            discovered_ids=["SYNTHETIC-LOAN-001", "SYNTHETIC-LOAN-002"],
            loans=[row, dict(row)],
        )
        result = validate(state)
        self.assertEqual(result["duplicate_loan_ids"], ["SYNTHETIC-LOAN-001"])
        self.assertEqual(result["missing_detail_extractions"], ["SYNTHETIC-LOAN-002"])


if __name__ == "__main__":
    unittest.main()
