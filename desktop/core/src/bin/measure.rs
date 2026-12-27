//! Measures the core against the budgets of Phase 7. Only numbers from the owner's laptop count.
//!
//! ```text
//! measure.exe            writes a table to the screen
//! ```
//!
//! It works in a temporary folder with 100,000 invented products and removes the folder at the end. Nothing of the real app is touched.

use std::time::Instant;

use medora_core::backup;
use medora_core::bill::{BillLine, Finding, NewBill};
use medora_core::device::Protector;
use medora_core::error::Result;
use medora_core::store::Store;
use medora_core::vault::Vault;
use serde_json::json;

const PRODUCTS: usize = 100_000;
const BILLS: usize = 300;

/// The protection of Windows costs time only once per start, so a pretended one is enough here.
struct NoProtection;

impl Protector for NoProtection {
    fn protect(&self, secret: &[u8]) -> Result<Vec<u8>> {
        Ok(secret.to_vec())
    }

    fn unprotect(&self, locked: &[u8]) -> Result<Vec<u8>> {
        Ok(locked.to_vec())
    }
}

/// Invented names such as "Zapracet Forte 250", so that beginnings of words have many hits, as in a real shop.
fn data_file() -> String {
    let starts = ["Am", "Az", "Ce", "Do", "Es", "Gl", "Me", "Pa", "Ra", "Te", "Vo", "Za"];
    let ends = ["cef", "dol", "fen", "lin", "met", "min", "pam", "pril", "racet", "tan", "thro", "zole"];
    let kinds = ["", " Forte", " Plus", " SR", " Kid"];
    let salts = ["Paracetamol", "Cefixime", "Amlodipine", "Metformin", "Pantoprazole", "Telmisartan"];
    let mut products = Vec::with_capacity(PRODUCTS);
    let mut batches = Vec::with_capacity(PRODUCTS);
    for number in 0..PRODUCTS {
        let name = format!("{}{}{} {}", starts[number % 12], ends[number / 12 % 12], kinds[number / 144 % 5], 5 * (1 + number / 720));
        let id = format!("product-{number}");
        products.push(json!({
            "product_id": id, "name": name, "gtin": format!("{number:014}"), "hsn_code": "3004", "gst_rate_basis_points": 500,
            "base_unit": "tablet", "units_per_pack": 10, "is_discreet": false, "manufacturer": "Example Ltd",
            "salts": salts[number % 6],
            "legal": [{"from_day": "2026-12-28", "prescription_class": "none", "is_antibiotic": false, "banned": null, "check_ban": null,
                       "price_ceilings": null, "alcohol_unknown": false, "needs_pack_code": false}],
        }));
        batches.push(json!({
            "batch_id": format!("batch-{number}"), "product_id": id, "batch_number": format!("B{number}"), "gtin": null, "manufacturer": null,
            "manufactured_on": null, "expires_on": "2029-12-31", "mrp_paise": 10_500, "units": 10_000, "recall": "none",
            "recall_detail": null, "needs_pack_code": null,
        }));
    }
    let rule = json!({"rule_key": "expiry.expired", "outcome": "block", "applies_to": ["days_to_expiry is given"],
        "broken_if": ["days_to_expiry below 0"], "reason": "r", "remedy": "r", "citation": "c", "starts_on": "2022-11-17", "ends_on": null});
    let shop = json!({"shop_id": "shop", "name": "Measure", "legal_name": "Measure", "bill_prefix": "M1"});
    json!({"format": 1, "made_at": "2026-12-28T00:00:00Z", "shop": shop, "rules": [rule], "products": products, "batches": batches})
        .to_string()
}

/// A bill with 20 lines.
fn bill(number: usize) -> NewBill {
    let line = |place: usize| {
        let product = (number * 37 + place * 1_009) % PRODUCTS;
        BillLine {
            product_id: format!("product-{product}"),
            batch_id: format!("batch-{product}"),
            units: 10,
            units_per_pack: 10,
            pack_price_paise: 10_500,
            mrp_paise: 10_500,
            gst_rate_basis_points: 500,
            hsn_code: "3004".into(),
            gross_paise: 10_500,
            discount_paise: 0,
            taxable_paise: 10_000,
            cgst_paise: 250,
            sgst_paise: 250,
            igst_paise: 0,
            total_paise: 10_500,
            override_reason: None,
            is_in_hand: false,
            findings: vec![Finding { rule_key: "expiry.expired".into(), outcome: "allow".into(), citation: "c".into(), detail: None }],
        }
    };
    NewBill {
        bill_id: format!("bill-{number}"),
        billed_at: "2026-12-28T06:00:00Z".into(),
        actor: "measure".into(),
        rules_asked: 1,
        total_paise: 210_000,
        round_off_paise: 0,
        payable_paise: 210_000,
        lines: (0..20).map(line).collect(),
        payments: [("cash".to_owned(), 210_000)].into(),
        prescription: None,
    }
}

/// Runs something for every item and returns the 95th percentile in milliseconds: 95 of 100 runs were at least this fast.
fn p95<Item>(items: impl IntoIterator<Item = Item>, mut run: impl FnMut(Item) -> Result<()>) -> Result<f64> {
    let mut times = Vec::new();
    for item in items {
        let start = Instant::now();
        run(item)?;
        times.push(start.elapsed().as_secs_f64() * 1000.0);
    }
    times.sort_by(f64::total_cmp);
    Ok(times[(times.len() * 95).div_ceil(100) - 1])
}

fn main() -> Result<()> {
    let folder = std::env::temp_dir().join(format!("medora-measure-{}", std::process::id()));
    std::fs::create_dir_all(&folder)?;
    let result = measure(&folder);
    std::fs::remove_dir_all(&folder)?;
    result
}

fn measure(folder: &std::path::Path) -> Result<()> {
    println!("system: {} {}, {PRODUCTS} products", std::env::consts::OS, std::env::consts::ARCH);
    let (vault, key_file, _) = Vault::create(&NoProtection)?;
    let path = folder.join("counter.db");
    let mut store = Store::open(&path, vault)?;
    let data = data_file();
    let start = Instant::now();
    store.load(&data)?;
    println!("load the data file          {:8.0} ms", start.elapsed().as_secs_f64() * 1000.0);
    store.set_counter_letter("A")?;

    // Every beginning of some searches, letter by letter, as somebody types them.
    let searches = ["zaracet forte 250", "paracetamol", "amdol sr 5", "cefixime 200", "me", "gl", "a", "d 5"];
    let typed: Vec<&str> = searches.iter().flat_map(|text| (1..=text.len()).map(move |end| &text[..end])).collect();
    let time = p95(typed.iter().cycle().take(1_000), |text| store.search(text, "2026-12-28", 20).map(|_| ()))?;
    println!("search after a keystroke    {time:8.2} ms (p95; budget 100 ms with the screen)");

    let codes = (0..1_000).map(|number| format!("{:014}", number * 97 % PRODUCTS));
    let time = p95(codes, |code| {
        let ids = store.products_with_gtin(&code)?;
        store.sale_data(&ids).map(|_| ())
    })?;
    println!("product of a scanned code   {time:8.2} ms (p95; budget 150 ms with the screen)");

    let time = p95(0..BILLS, |number| store.save_bill(&bill(number)).map(|_| ()))?;
    println!("store a bill of 20 lines    {time:8.2} ms (p95; budget 1500 ms with printing)");

    let start = Instant::now();
    backup::create(&store, &key_file, folder, "20261228-060000")?;
    println!("backup to the same disk     {:8.0} ms", start.elapsed().as_secs_f64() * 1000.0);
    drop(store);
    let time = p95(0..20, |_| Store::open(&path, Vault::open(&key_file, &NoProtection)?).map(|_| ()))?;
    println!("open the database           {time:8.2} ms (p95 of 20)");
    Ok(())
}
