//! The checks before a bill is stored. The screen has calculated the bill; here it is only looked at with suspicion.
//!
//! A mistake in a screen must not be able to write a bill that is wrong or forbidden. The checks need no knowledge about taxes or laws:
//! sums must fit, nothing blocked may be in it, and the prescription must be complete.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::error::{Result, error};

/// One line of a finished bill. The names are those of the table bill_lines.
#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(deny_unknown_fields)]
pub struct BillLine {
    pub product_id: String,
    pub batch_id: String,
    pub units: i64,
    pub units_per_pack: i64,
    pub pack_price_paise: i64,
    pub mrp_paise: i64,
    pub gst_rate_basis_points: i64,
    pub hsn_code: String,
    pub gross_paise: i64,
    pub discount_paise: i64,
    pub taxable_paise: i64,
    pub cgst_paise: i64,
    pub sgst_paise: i64,
    pub igst_paise: i64,
    pub total_paise: i64,
    pub override_reason: Option<String>,
    /// The seller holds the pack, so it is sold even if the stock says that nothing is left.
    #[serde(default)]
    pub is_in_hand: bool,
    pub findings: Vec<Finding>,
}

/// What one legal rule said about a line.
#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct Finding {
    pub rule_key: String,
    pub outcome: String,
    pub citation: String,
    pub detail: Option<String>,
}

/// What was copied from the prescription.
#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(deny_unknown_fields)]
pub struct Prescription {
    pub prescriber_name: Option<String>,
    pub prescriber_address: Option<String>,
    pub prescriber_registration: Option<String>,
    pub patient_name: Option<String>,
    pub patient_address: Option<String>,
    pub reference: Option<String>,
    pub prescribed_on: Option<String>,
    pub repeats_allowed: i64,
    pub copy_kept: bool,
}

/// A finished bill as the screen sends it.
#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(deny_unknown_fields)]
pub struct NewBill {
    /// Chosen by the screen for every new sale. The same ID again means the same sale, and is stored only once.
    pub bill_id: String,
    pub billed_at: String,
    pub actor: String,
    /// How many legal rules were asked. A line without any finding is normal: no rule concerns a hot water bottle.
    pub rules_asked: i64,
    pub total_paise: i64,
    pub round_off_paise: i64,
    pub payable_paise: i64,
    pub lines: Vec<BillLine>,
    /// Method -> paise. Selling on account (udhaar) needs the cloud, which knows the customer's limit.
    pub payments: BTreeMap<String, i64>,
    pub prescription: Option<Prescription>,
}

const MAX_LINES: usize = 500;
/// ₹1 crore per line and 500 lines still fit a thousand times into the numbers used here, so sums cannot overflow.
const MAX_AMOUNT: i64 = 1_000_000_000;

fn is_filled(value: &Option<String>) -> bool {
    value.as_deref().is_some_and(|text| !text.trim().is_empty())
}

impl Prescription {
    /// True if everything that the law asks for is there.
    pub fn is_complete(&self) -> bool {
        [
            &self.prescriber_name,
            &self.prescriber_address,
            &self.prescriber_registration,
            &self.patient_name,
            &self.patient_address,
            &self.reference,
            &self.prescribed_on,
        ]
        .into_iter()
        .all(is_filled)
    }

    /// Doctor, number and day in one text, or None if one of them is missing. The same rule as prescription_key() in the cloud: capital
    /// letters, spaces and signs do not matter.
    pub fn key(&self) -> Option<String> {
        let simple = |text: &str| -> String {
            text.to_lowercase().chars().filter(|sign| !sign.is_whitespace() && !sign.is_ascii_punctuation()).collect()
        };
        if !is_filled(&self.prescriber_registration) || !is_filled(&self.reference) || !is_filled(&self.prescribed_on) {
            return None;
        }
        let (doctor, number) = (self.prescriber_registration.as_deref()?, self.reference.as_deref()?);
        Some(format!("{}/{}/{}", simple(doctor), simple(number), self.prescribed_on.as_deref()?.trim()))
    }

    /// Name and address in one text, or None without them.
    pub fn patient(&self) -> Option<String> {
        if !is_filled(&self.patient_name) || !is_filled(&self.patient_address) {
            return None;
        }
        let simple = |text: &str| text.trim().to_lowercase();
        Some(format!("{}\n{}", simple(self.patient_name.as_deref()?), simple(self.patient_address.as_deref()?)))
    }
}

/// Checks one line by itself.
fn check_line(line: &BillLine) -> Result<()> {
    let amounts =
        [line.gross_paise, line.discount_paise, line.taxable_paise, line.cgst_paise, line.sgst_paise, line.igst_paise, line.total_paise];
    if line.units < 1 || line.units_per_pack < 1 || amounts.iter().any(|amount| !(0..=MAX_AMOUNT).contains(amount)) {
        return Err(error("wrong_amount", "units and amounts must be positive and not absurdly large"));
    }
    if line.total_paise != line.taxable_paise + line.cgst_paise + line.sgst_paise + line.igst_paise {
        return Err(error("wrong_sum", "a line is not the sum of its value and its taxes"));
    }
    if let Some(found) = line.findings.iter().find(|found| found.outcome != "allow" && found.outcome != "warn") {
        return Err(error("sale_blocked", format!("the rule {} forbids this sale", found.rule_key)));
    }
    Ok(())
}

/// Checks everything that can be seen on the bill itself. Stock and medicines are checked in `store.rs`, which knows them.
pub fn check_bill(bill: &NewBill) -> Result<()> {
    if bill.bill_id.trim().is_empty() || bill.actor.trim().is_empty() {
        return Err(error("incomplete", "a bill needs its ID and the person who sells"));
    }
    if bill.lines.is_empty() || bill.lines.len() > MAX_LINES {
        return Err(error("lines", format!("a bill needs 1 to {MAX_LINES} lines")));
    }
    for line in &bill.lines {
        check_line(line)?;
    }
    let sum: i64 = bill.lines.iter().map(|line| line.total_paise).sum();
    if sum != bill.total_paise || bill.payable_paise != bill.total_paise + bill.round_off_paise || bill.round_off_paise.abs() > 50 {
        return Err(error("wrong_sum", "the total is not the sum of the lines"));
    }
    if bill.payments.values().any(|amount| !(1..=MAX_AMOUNT * 500).contains(amount))
        || bill.payments.values().sum::<i64>() != bill.payable_paise
    {
        return Err(error("wrong_payment", "the payments are not the amount to pay"));
    }
    if let Some(method) = bill.payments.keys().find(|method| !["cash", "upi", "card"].contains(&method.as_str())) {
        return Err(error("payment_method", format!("without internet, {method} is not possible")));
    }
    Ok(())
}
