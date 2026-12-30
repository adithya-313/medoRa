/** Money at risk: every batch that expires within 8 weeks, with the one thing that helps most. */

import type { ReactElement } from "react";
import type { RiskBatch } from "../../../desktop/src/cloud/owner.ts";
import { Page, Problem, useData, useDoing } from "../parts/Parts.tsx";
import { useDesk } from "../OwnerApp.tsx";
import { batchAbout, batchDone, rupees } from "../words.ts";

function Batch({ batch, reload }: { batch: RiskBatch; reload: () => void }): ReactElement {
  const { session, flash } = useDesk();
  const { run, isBusy, problem } = useDoing();
  const { owner, store } = session.cloud;
  const done = batchDone(batch);
  const isUrgent = batch.days_left < 14 && done === null;
  const act = (work: () => Promise<unknown>): void =>
    run(async () => {
      await work();
      flash();
      reload();
    });
  const sellFirst = { text: "Sell these first", work: () => owner.sellFirst(session.shopId, batch.batch_id) };
  const giveBack = { text: `Return to ${batch.supplier}`, work: () => store.writeClaim(session.shopId, [batch.batch_id]) };
  // The better advice is the black button. Both stay possible, because the owner knows more than medoRa.
  const [main, side] = batch.advice === "sell_first" ? [sellFirst, giveBack] : [giveBack, sellFirst];
  return (
    <article className="card in">
      <p className="row">
        <strong>{batch.product}</strong>
        <strong className={isUrgent ? "bad-text" : ""}>{rupees(batch.value_paise)}</strong>
      </p>
      <p className="quiet">
        {batchAbout(batch)}. Batch {batch.batch_number}
      </p>
      {done !== null && <p className="good-text done">✓ {done}</p>}
      {done === null && (
        <p className="buttons">
          <button className="dark press" disabled={isBusy} onClick={() => act(main.work)}>
            {main.text}
          </button>
          {batch.days_left >= 0 && (
            <button className="light press" disabled={isBusy} onClick={() => act(side.work)}>
              {side.text}
            </button>
          )}
        </p>
      )}
      <Problem text={problem} />
    </article>
  );
}

export function RiskPage(): ReactElement {
  const { session } = useDesk();
  const { data, waiting } = useData("risk");
  const total = data?.risk_paise ?? session.home?.risk.risk_paise ?? 0;
  const expired = data?.expired_paise ?? 0;
  const text = total === 0 ? "Nothing expires in the next 8 weeks." : "In the next 8 weeks, at the price you paid. What expires first stands first.";
  return (
    <Page over={total === 0 ? "Nothing at risk" : "Money at risk"} number={rupees(total)} text={text} side={expired > 0 ? `${rupees(expired)} has expired` : ""}>
      {data === null ? waiting : data.batches.map((batch) => <Batch key={batch.batch_id} batch={batch} reload={() => { session.load("risk", true); void session.refresh(); }} />)}
      {data !== null && data.batches.length > 0 && <p className="small">A return note waits at the counter under Expiry claims. The goods leave the stock only when they are handed over there.</p>}
    </Page>
  ); // prettier-ignore
}
