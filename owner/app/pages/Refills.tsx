/** Who will probably come for a refill. An estimate, and it says so. */

import type { ReactElement } from "react";
import { Page, useData } from "../parts/Parts.tsx";
import { inDays } from "../words.ts";
import { useDesk } from "../OwnerApp.tsx";

export function Refills(): ReactElement {
  const { data, waiting } = useData("refills");
  const today = useDesk().session.home?.today.day ?? "";
  return (
    <Page over="Refills this week" number={data === null ? "…" : String(data.length)} text="An estimate: customers who have bought the same medicine at least three times, in a steady rhythm.">
      {data === null
        ? waiting
        : data.map(({ customer_id, product_id, customer, phone, product, expected_on }) => (
            <article className="card in" key={customer_id + product_id}>
              <p className="row">
                <strong>{customer}</strong>
                <span>expected {inDays(Math.round((Date.parse(expected_on) - Date.parse(today)) / 86_400_000))}</span>
              </p>
              <p className="quiet">{product}</p>
              {phone !== null && (
                <a className="light press" href={`tel:${phone}`}>
                  Call {phone}
                </a>
              )}
            </article>
          ))}
      <p className="small">Only the names stand here, and only for you. medoRa does not write to patients yet. Before anybody calls them, they should have agreed to it.</p>
    </Page>
  );
}
