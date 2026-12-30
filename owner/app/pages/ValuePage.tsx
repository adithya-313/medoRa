/** What medoRa did for you in a month. Every rupee can be followed to a bill or a credit note, and the page is empty if the ledger does not agree. */

import { useState, type ReactElement } from "react";
import { monthName } from "../../../desktop/app/logic/words.ts";
import type { ProofKind, Value } from "../../../desktop/src/cloud/owner.ts";
import { Fact, Page, useData } from "../parts/Parts.tsx";
import { useDesk } from "../OwnerApp.tsx";
import { count, monthsBefore, proofText, rupees, shortMonth } from "../words.ts";
import { Message } from "./Now.tsx";

type Checked = Extract<Value, { is_checked: true }>;
const MONTHS = 6;

function Line({ value, name, paise, kinds, how, colour }: { value: Checked; name: string; paise: number; kinds: readonly ProofKind[]; how: string; colour: string }): ReactElement {
  const [isOpen, setOpen] = useState(false);
  const proofs = value.proofs.filter(({ kind }) => kinds.includes(kind));
  const more = kinds.reduce((sum, kind) => sum + value.proof_counts[kind], 0) - proofs.length;
  return (
    <div className="part">
      <button aria-expanded={isOpen} onClick={() => setOpen(!isOpen)}>
        <span className="row">
          <strong>
            {colour !== "" && <i className={`dot ${colour}`} />}
            {name}
          </strong>
          <strong>{rupees(paise)}</strong>
        </span>
      </button>
      {isOpen && (
        <div className="in">
          <p>{how}</p>
          {proofs.map((proof) => (
            <Fact key={`${proof.document}-${proof.line}-${proof.kind}`} name={proofText(proof)} value={rupees(proof.paise)} />
          ))}
          {more > 0 && <p>And {more} more.</p>}
        </div>
      )}
    </div>
  );
}

function Report({ value }: { value: Checked }): ReactElement {
  const both = Math.max(1, value.expiry_paise + value.stockout_paise);
  return (
    <>
      <div className="slices" aria-hidden="true">
        <i className="ink" style={{ width: `${(100 * value.expiry_paise) / both}%` }} />
        <i className="grey" style={{ width: `${(100 * value.stockout_paise) / both}%` }} />
      </div>
      <Line value={value} name="Stock that did not expire" paise={value.expiry_paise} kinds={["credit", "sold_first"]} colour="ink" how="Money that suppliers gave back for expiring goods, and goods that were sold after you asked the counter to sell them first. At the price you paid." />
      <Line value={value} name="Sales you did not miss" paise={value.stockout_paise} kinds={["stockout"]} colour="grey" how={`${count(value.stockout_medicines, "medicine", "medicines")} would have run out, because an order needs about 4 days. Your order came in time. Only the profit is counted, not the price.`} />
      <Line value={value} name="Refills that came back" paise={value.refill_paise} kinds={["refill"]} colour="" how="An estimate, and not in the sum: customers who came again in their usual rhythm. They would perhaps have come without medoRa as well." />
      <Fact name="Days with complete registers" value={`${value.complete_days} of ${value.open_days}`} />
      <p className="small good-text">✓ Checked against the stock ledger and the audit log, bill by bill.</p>
      <Message title="Send it" text={value.message} />
    </>
  );
}

export function ValuePage(): ReactElement {
  const { session } = useDesk();
  const [month, setMonth] = useState(session.month);
  const { data, waiting } = useData(`value:${month}`);
  const isGood = data !== null && data.is_checked;
  const number = data === null ? "…" : isGood ? rupees(data.total_paise) : "Checking";
  const text = data === null ? "" : isGood ? "Counted from your own bills. Tap a line to see how." : "One of our numbers does not agree with your stock ledger. We show none until it does. You have lost nothing.";
  return (
    <Page over="medoRa earned you" number={number} text={text} side={monthName(month)}>
      {data === null ? waiting : isGood && <Report key={month} value={data} />}
      <h3>Other months</h3>
      <div className="chips">
        {Array.from({ length: MONTHS }, (_, back) => monthsBefore(session.month, MONTHS - 1 - back)).map((one) => (
          <button key={one} className="press" aria-pressed={one === month} onClick={() => setMonth(one)}>
            {shortMonth(one)}
          </button>
        ))}
      </div>
    </Page>
  );
}
