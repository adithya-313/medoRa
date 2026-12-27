/**
 * The data that a counter keeps to sell without internet. The cloud makes it in cloud/counter/data_file.py, where it is explained; the
 * names are the same. The core of the app (desktop/core) stores it in a small database and hands out the parts for one sale.
 *
 * Read next: facts.ts, then sale.ts.
 */

import type { RuleRow } from "../compliance/rules.ts";

/** What the law says about a product from a day on, until the next state begins. */
export type LegalState = {
  from_day: string;
  prescription_class: string;
  is_antibiotic: boolean;
  /** Numbers of the notifications that ban it for certain; null: none. */
  banned: string | null;
  /** Notifications that a person has to compare; null: none. */
  check_ban: string | null;
  /** Prices in paise per unit without GST, such as "200; 215"; null: no ceiling. */
  price_ceilings: string | null;
  alcohol_unknown: boolean;
  needs_pack_code: boolean;
};

export type Product = {
  product_id: string;
  name: string;
  gtin: string | null;
  hsn_code: string;
  gst_rate_basis_points: number;
  base_unit: string;
  units_per_pack: number;
  is_discreet: boolean;
  manufacturer: string | null;
  /** The ingredients in alphabetical order, such as "Caffeine + Paracetamol"; null: not known. */
  salts: string | null;
  legal: readonly LegalState[];
};

export type Batch = {
  batch_id: string;
  product_id: string;
  batch_number: string;
  gtin: string | null;
  manufacturer: string | null;
  manufactured_on: string | null;
  expires_on: string | null;
  mrp_paise: number;
  units: number;
  recall: "none" | "possible" | "frozen";
  recall_detail: string | null;
  /** null: the day of manufacture is not known, so the product's legal state decides. */
  needs_pack_code: boolean | null;
};

export type Shop = {
  shop_id: string;
  name: string;
  legal_name: string;
  drug_licence_number: string | null;
  gstin: string | null;
  bill_prefix: string;
  address: string | null;
  place: string | null;
  pin_code: number | null;
};

/** What one sale needs. `products` and `batches` may be more than the sale uses. */
export type SaleData = {
  rules: readonly RuleRow[];
  products: readonly Product[];
  batches: readonly Batch[];
};
