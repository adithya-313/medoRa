"""The made-up products and customers of the synthetic Kerala stores.

Everything here is invented for testing. The names are generic and marked "(demo)". The barcode numbers use the
prefix 2, which the GS1 organisation reserves for numbers used inside a store, so they can never belong to a real
product. GST rates, HSN codes, drug schedules and prices are plausible but NOT checked against the law or the
market; the real values come from the master data pipeline in Phase 4.
"""

from __future__ import annotations

import dataclasses

from cloud.catalogue.gtin import check_digit, normalise_gtin


@dataclasses.dataclass(frozen=True)
class Salt:
    """One active ingredient with its strength, such as 250 mg per 5 ml."""

    name: str
    strength: str
    unit: str
    per_amount: str | None = None
    per_unit: str | None = None


@dataclasses.dataclass(frozen=True)
class DemoProduct:
    """One product of the demo catalogue. The attributes mean the same as the columns of the products table.

    Attributes that are not columns there:
        key: Short name used inside the generator.
        shelf_life_days: How long a fresh batch may be sold; None if it cannot expire.
        warranty_months: Only for devices.
    """

    key: str
    name: str
    product_type: str
    category: tuple[str, str]
    hsn_code: str
    gst_rate_basis_points: int
    base_unit: str
    units_per_pack: int
    mrp_paise: int
    shelf_life_days: int | None = 730
    salts: tuple[Salt, ...] = ()
    regulatory_class: str = "none"
    storage_class: str = "room"
    minimum_age_years: int | None = None
    is_discreet: bool = False
    warranty_months: int | None = None


def medicine(
    key: str,
    name: str,
    salt: Salt,
    category: str,
    mrp_rupees: int,
    schedule: str = "none",
    unit: str = "tablet",
    pack: int = 10,
    product_type: str | None = None,
    storage: str = "room",
    shelf_life_days: int = 730,
) -> DemoProduct:
    """Describe a medicine. It counts as prescription-only (rx) if it is in a schedule, otherwise as otc."""
    return DemoProduct(
        key=key,
        name=f"{name} (demo)",
        product_type=product_type or ("otc" if schedule == "none" else "rx"),
        category=("Medicines", category),
        hsn_code="3004",
        gst_rate_basis_points=500,
        base_unit=unit,
        units_per_pack=pack,
        mrp_paise=mrp_rupees * 100,
        shelf_life_days=shelf_life_days,
        salts=(salt,),
        regulatory_class=schedule,
        storage_class=storage,
    )


def article(
    key: str,
    name: str,
    product_type: str,
    category: tuple[str, str],
    hsn_code: str,
    gst_percent: int,
    mrp_rupees: int,
    pack: int = 1,
    shelf_life_days: int | None = 900,
    minimum_age_years: int | None = None,
    is_discreet: bool = False,
    warranty_months: int | None = None,
) -> DemoProduct:
    """Describe anything that is not a medicine. It is counted in pieces."""
    return DemoProduct(
        key=key,
        name=f"{name} (demo)",
        product_type=product_type,
        category=category,
        hsn_code=hsn_code,
        gst_rate_basis_points=gst_percent * 100,
        base_unit="piece",
        units_per_pack=pack,
        mrp_paise=mrp_rupees * 100,
        shelf_life_days=shelf_life_days,
        minimum_age_years=minimum_age_years,
        is_discreet=is_discreet,
        warranty_months=warranty_months,
    )


CARE = "Personal care"
WELLNESS = "Wellness"
INTIMATE = "Sexual wellness"
DEVICES = "Devices"

PRODUCTS: tuple[DemoProduct, ...] = (
    # Fever and pain
    medicine(
        "paracetamol-500", "Paracetamol 500 tablet", Salt("Paracetamol", "500", "mg"), "Fever and pain", 15
    ),
    medicine(
        "paracetamol-650", "Paracetamol 650 tablet", Salt("Paracetamol", "650", "mg"), "Fever and pain", 30
    ),
    medicine(
        "paracetamol-syrup",
        "Paracetamol syrup",
        Salt("Paracetamol", "250", "mg", "5", "ml"),
        "Fever and pain",
        45,
        unit="ml",
        pack=60,
    ),
    medicine("ibuprofen-400", "Ibuprofen 400 tablet", Salt("Ibuprofen", "400", "mg"), "Fever and pain", 20),
    # Infection
    medicine(
        "amoxicillin-500",
        "Amoxicillin 500 capsule",
        Salt("Amoxicillin", "500", "mg"),
        "Infection",
        75,
        "schedule_h",
        "capsule",
    ),
    medicine(
        "azithromycin-500",
        "Azithromycin 500 tablet",
        Salt("Azithromycin", "500", "mg"),
        "Infection",
        70,
        "schedule_h",
        pack=3,
    ),
    medicine(
        "doxycycline-100",
        "Doxycycline 100 capsule",
        Salt("Doxycycline", "100", "mg"),
        "Infection",
        60,
        "schedule_h",
        "capsule",
    ),
    medicine(
        "cefixime-200", "Cefixime 200 tablet", Salt("Cefixime", "200", "mg"), "Infection", 110, "schedule_h1"
    ),
    # Stomach
    medicine(
        "ors",
        "Oral rehydration salts sachet",
        Salt("Sodium chloride", "2.6", "g"),
        "Stomach",
        22,
        unit="sachet",
        pack=1,
    ),
    medicine(
        "pantoprazole-40",
        "Pantoprazole 40 tablet",
        Salt("Pantoprazole", "40", "mg"),
        "Stomach",
        95,
        "schedule_h",
    ),
    medicine(
        "ondansetron-4", "Ondansetron 4 tablet", Salt("Ondansetron", "4", "mg"), "Stomach", 50, "schedule_h"
    ),
    medicine("zinc-20", "Zinc 20 tablet", Salt("Zinc sulphate", "20", "mg"), "Stomach", 40),
    # Cough, cold and allergy
    medicine("cetirizine-10", "Cetirizine 10 tablet", Salt("Cetirizine", "10", "mg"), "Cough and cold", 18),
    medicine(
        "cough-syrup",
        "Dextromethorphan syrup",
        Salt("Dextromethorphan", "10", "mg", "5", "ml"),
        "Cough and cold",
        90,
        unit="ml",
        pack=100,
    ),
    # Skin
    medicine(
        "clotrimazole-cream",
        "Clotrimazole cream",
        Salt("Clotrimazole", "1", "percent"),
        "Skin",
        85,
        unit="g",
        pack=20,
    ),
    # Long-term treatment
    medicine(
        "metformin-500",
        "Metformin 500 tablet",
        Salt("Metformin", "500", "mg"),
        "Long-term",
        30,
        "schedule_h",
        pack=15,
    ),
    medicine(
        "amlodipine-5",
        "Amlodipine 5 tablet",
        Salt("Amlodipine", "5", "mg"),
        "Long-term",
        35,
        "schedule_h",
        pack=15,
    ),
    medicine(
        "telmisartan-40",
        "Telmisartan 40 tablet",
        Salt("Telmisartan", "40", "mg"),
        "Long-term",
        80,
        "schedule_h",
        pack=15,
    ),
    medicine(
        "atorvastatin-10",
        "Atorvastatin 10 tablet",
        Salt("Atorvastatin", "10", "mg"),
        "Long-term",
        65,
        "schedule_h",
        pack=15,
    ),
    medicine(
        "levothyroxine-50",
        "Levothyroxine 50 tablet",
        Salt("Levothyroxine", "50", "mcg"),
        "Long-term",
        110,
        "schedule_h",
        pack=100,
    ),
    medicine(
        "salbutamol-inhaler",
        "Salbutamol inhaler",
        Salt("Salbutamol", "100", "mcg"),
        "Long-term",
        160,
        "schedule_h",
        "dose",
        200,
    ),
    # Cold chain
    medicine(
        "insulin-vial",
        "Human insulin vial",
        Salt("Human insulin", "40", "IU", "1", "ml"),
        "Cold chain",
        165,
        "schedule_h",
        "ml",
        10,
        "cold_chain",
        "refrigerated",
        540,
    ),
    medicine(
        "tetanus-vaccine",
        "Tetanus vaccine ampoule",
        Salt("Tetanus toxoid", "0.5", "ml"),
        "Cold chain",
        25,
        "schedule_h",
        "ampoule",
        1,
        "cold_chain",
        "refrigerated",
        365,
    ),
    # Ayurveda
    medicine(
        "ayush-cough",
        "Ayurvedic cough mixture",
        Salt("Adhatoda vasica", "5", "ml", "10", "ml"),
        "Ayurveda",
        85,
        unit="ml",
        pack=100,
        product_type="ayush",
    ),
    medicine(
        "ayush-digestive",
        "Ayurvedic digestive tablet",
        Salt("Ginger extract", "50", "mg"),
        "Ayurveda",
        60,
        pack=60,
        product_type="ayush",
    ),
    # Wellness
    article(
        "multivitamin", "Multivitamin tablets", "wellness", (WELLNESS, "Supplements"), "2106", 5, 180, 30, 540
    ),
    article(
        "protein-powder",
        "Protein powder 500 g",
        "wellness",
        (WELLNESS, "Supplements"),
        "2106",
        5,
        650,
        1,
        365,
    ),
    article("infant-formula", "Infant formula 400 g", "wellness", (WELLNESS, "Baby"), "1901", 5, 420, 1, 365),
    article(
        "nicotine-gum",
        "Nicotine gum 2 mg",
        "wellness",
        (WELLNESS, "Quit smoking"),
        "2404",
        18,
        90,
        10,
        540,
        18,
    ),
    # Personal care
    article("soap", "Bath soap", "personal_care", (CARE, "Bath"), "3401", 5, 45),
    article("shampoo", "Shampoo 180 ml", "personal_care", (CARE, "Hair"), "3305", 5, 160),
    article("toothpaste", "Toothpaste 100 g", "personal_care", (CARE, "Teeth"), "3306", 5, 70),
    article(
        "sanitary-pads",
        "Sanitary pads",
        "personal_care",
        (CARE, "Hygiene"),
        "9619",
        0,
        50,
        8,
        1000,
        None,
        True,
    ),
    article("diapers", "Baby diapers", "personal_care", (CARE, "Baby"), "9619", 5, 320, 30, 1000),
    article(
        "mosquito-repellent", "Mosquito repellent cream", "personal_care", (CARE, "Skin"), "3808", 18, 55
    ),
    article("pain-balm", "Pain balm 10 g", "personal_care", (CARE, "Skin"), "3304", 5, 40),
    # Sexual wellness
    article(
        "condoms", "Condoms", "sexual_wellness", (INTIMATE, "Protection"), "4014", 0, 60, 3, 1400, None, True
    ),
    article(
        "lubricant",
        "Personal lubricant 50 ml",
        "sexual_wellness",
        (INTIMATE, "Comfort"),
        "3006",
        5,
        200,
        1,
        900,
        None,
        True,
    ),
    article(
        "pregnancy-test",
        "Pregnancy test kit",
        "sexual_wellness",
        (INTIMATE, "Tests"),
        "3822",
        5,
        55,
        1,
        700,
        None,
        True,
    ),
    # Devices
    article(
        "thermometer",
        "Digital thermometer",
        "device",
        (DEVICES, "Measuring"),
        "9025",
        5,
        190,
        1,
        None,
        None,
        False,
        12,
    ),
    article(
        "bp-monitor",
        "Blood pressure monitor",
        "device",
        (DEVICES, "Measuring"),
        "9018",
        5,
        1650,
        1,
        None,
        None,
        False,
        36,
    ),
    article(
        "glucose-meter",
        "Glucose meter",
        "device",
        (DEVICES, "Measuring"),
        "9027",
        5,
        850,
        1,
        None,
        None,
        False,
        60,
    ),
    article(
        "glucose-strips", "Glucose test strips", "wellness", (WELLNESS, "Diabetes"), "3822", 5, 600, 50, 500
    ),
)
PRODUCTS_BY_KEY = {product.key: product for product in PRODUCTS}


@dataclasses.dataclass(frozen=True)
class VisitReason:
    """Why customers come, how often, and what they buy.

    Attributes:
        name: Short name.
        visits_per_day: Average number of customers per day with this reason in an ordinary month.
        monthly_factor: Twelve numbers, January to December; 2.0 means twice as many customers as usual.
        basket: What such a customer may buy: (product key, chance from 0 to 1, fewest packs, most packs).
        rises_in_outbreaks: True if a monsoon outbreak brings more of these customers.
        refill: True if customers come mostly at the beginning of a month, after pay day.
    """

    name: str
    visits_per_day: float
    monthly_factor: tuple[float, ...]
    basket: tuple[tuple[str, float, int, int], ...]
    rises_in_outbreaks: bool = False
    refill: bool = False


ALL_YEAR = (1.0,) * 12
# Kerala has two rainy seasons: the south-west monsoon from June to September, the strongest rain of the year, and
# the north-east monsoon in October and November. Fevers, stomach infections and skin fungus rise with the rain.
FEVER_SEASON = (0.8, 0.8, 0.8, 0.9, 1.0, 1.8, 2.2, 1.9, 1.4, 1.3, 1.2, 0.9)
STOMACH_SEASON = (0.8, 0.9, 1.2, 1.3, 1.3, 1.6, 1.7, 1.4, 1.1, 1.1, 1.0, 0.8)
COLD_SEASON = (1.2, 1.0, 0.8, 0.8, 0.9, 1.5, 1.7, 1.5, 1.2, 1.2, 1.2, 1.3)
SKIN_SEASON = (0.8, 0.8, 0.9, 1.0, 1.1, 1.5, 1.7, 1.6, 1.3, 1.2, 1.1, 0.8)

VISIT_REASONS: tuple[VisitReason, ...] = (
    VisitReason(
        "fever",
        9.0,
        FEVER_SEASON,
        (
            ("paracetamol-650", 0.7, 1, 2),
            ("paracetamol-500", 0.2, 1, 2),
            ("paracetamol-syrup", 0.2, 1, 1),
            ("doxycycline-100", 0.12, 1, 1),
            ("azithromycin-500", 0.15, 1, 2),
            ("amoxicillin-500", 0.15, 1, 2),
            ("ors", 0.35, 2, 6),
            ("thermometer", 0.05, 1, 1),
            ("mosquito-repellent", 0.12, 1, 1),
        ),
        rises_in_outbreaks=True,
    ),
    VisitReason(
        "stomach",
        4.0,
        STOMACH_SEASON,
        (
            ("ors", 0.8, 2, 8),
            ("zinc-20", 0.3, 1, 1),
            ("ondansetron-4", 0.35, 1, 1),
            ("pantoprazole-40", 0.4, 1, 1),
            ("cefixime-200", 0.12, 1, 1),
            ("ayush-digestive", 0.15, 1, 1),
        ),
        rises_in_outbreaks=True,
    ),
    VisitReason(
        "cold",
        6.0,
        COLD_SEASON,
        (
            ("cetirizine-10", 0.7, 1, 1),
            ("cough-syrup", 0.35, 1, 1),
            ("ayush-cough", 0.25, 1, 1),
            ("paracetamol-500", 0.3, 1, 1),
            ("pain-balm", 0.2, 1, 1),
        ),
    ),
    VisitReason("skin", 2.0, SKIN_SEASON, (("clotrimazole-cream", 0.9, 1, 1), ("soap", 0.3, 1, 2))),
    VisitReason(
        "long-term treatment",
        10.0,
        ALL_YEAR,
        (
            ("metformin-500", 0.45, 2, 4),
            ("amlodipine-5", 0.3, 2, 2),
            ("telmisartan-40", 0.35, 2, 2),
            ("atorvastatin-10", 0.35, 2, 2),
            ("levothyroxine-50", 0.12, 1, 1),
            ("salbutamol-inhaler", 0.06, 1, 1),
            ("insulin-vial", 0.08, 1, 3),
            ("glucose-strips", 0.05, 1, 1),
            ("ibuprofen-400", 0.05, 1, 1),
        ),
        refill=True,
    ),
    VisitReason("injury", 0.7, ALL_YEAR, (("tetanus-vaccine", 0.8, 1, 1), ("ibuprofen-400", 0.5, 1, 1))),
    VisitReason(
        "personal care",
        7.0,
        ALL_YEAR,
        (
            ("soap", 0.4, 1, 3),
            ("shampoo", 0.2, 1, 1),
            ("toothpaste", 0.3, 1, 2),
            ("sanitary-pads", 0.35, 1, 2),
        ),
    ),
    VisitReason(
        "baby", 2.0, ALL_YEAR, (("diapers", 0.7, 1, 2), ("infant-formula", 0.4, 1, 2), ("soap", 0.2, 1, 1))
    ),
    VisitReason(
        "sexual wellness",
        2.5,
        ALL_YEAR,
        (("condoms", 0.7, 1, 2), ("lubricant", 0.1, 1, 1), ("pregnancy-test", 0.25, 1, 1)),
    ),
    VisitReason(
        "fitness",
        1.2,
        ALL_YEAR,
        (("multivitamin", 0.6, 1, 2), ("protein-powder", 0.3, 1, 1), ("nicotine-gum", 0.05, 1, 2)),
    ),
    VisitReason(
        "device",
        0.3,
        ALL_YEAR,
        (("bp-monitor", 0.4, 1, 1), ("glucose-meter", 0.35, 1, 1), ("thermometer", 0.4, 1, 1)),
    ),
)


def demo_gtin(number: int) -> str:
    """Make a valid 14-digit barcode number for demo product 0, 1, 2, ... It starts with 2 (use inside a store)."""
    digits = f"2{number:011d}"
    return normalise_gtin(f"{digits}{check_digit(digits)}")
