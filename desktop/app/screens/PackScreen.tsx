import { useContext, useState, type ReactElement } from "react";
import { readPackCode } from "../../src/compliance/pack_codes.ts";
import type { Hit } from "../../src/counter/store.ts";
import { describeScan } from "../../src/hardware/scanner.ts";
import { comparePack, type Comparison } from "../logic/packs.ts";
import { OfficeContext } from "../office.ts";
import { Frame } from "../parts/Frame.tsx";
import { sizeClass } from "../parts/hooks.ts";
import { Options, pickByKey } from "../parts/Options.tsx";
import { useTask } from "../parts/useTask.ts";

const VERDICTS = {
  matches: ["The code matches", "green-text", "It fits a batch in your stock. This cannot prove that the pack is genuine."],
  mismatch: ["Do not sell it yet", "amber-text", "This could be a counterfeit. The pharmacist compares pack, code and purchase bill first."],
  unreadable: ["The code could not be read", "amber-text", "Compare batch and expiry on the pack by eye."],
  not_scanned: ["", "", ""],
} as const;

/**
 * Compares the code on a pack with the shop's own stock, before a pack of doubtful origin is sold.
 *
 * The product number in the code finds the medicine. Codes without a known number need its name as well. Works without internet.
 */
export function PackScreen(): ReactElement {
  const { world } = useContext(OfficeContext);
  const task = useTask();
  const [typed, setTyped] = useState("");
  const [code, setCode] = useState<string | null>(null);
  const [hits, setHits] = useState<Hit[]>([]);
  const [found, setFound] = useState<Comparison | null>(null);

  const restart = (): void => {
    setTyped("");
    setCode(null);
    setHits([]);
    setFound(null);
    task.say("");
  };
  const compareWith = async (text: string, productId: string): Promise<void> => {
    const data = await world.core.saleData([productId]);
    const [product] = data.products;
    const comparison = product === undefined ? null : comparePack(text, product, data.batches);
    setFound(comparison);
    setHits([]);
    setTyped("");
    if (comparison === null) {
      task.say(`No batch of ${product?.name ?? "this medicine"} is in stock. Check the purchase bill before selling`);
      setCode(null);
    }
  };
  const scan = (text: string): void =>
    task.run(async () => {
      setFound(null);
      setHits([]);
      setTyped("");
      const seen = describeScan(text);
      const gtin = seen.kind === "text" ? null : seen.gtin;
      const products = gtin === null ? [] : await world.core.productsWithGtin(gtin);
      const [only, ...others] = products;
      setCode(text);
      if (only !== undefined && others.length === 0) {
        await compareWith(text, only);
      }
    });
  const enter = (): void => {
    if (found !== null) {
      restart();
    } else if (code === null) {
      scan(typed.trim());
    } else {
      task.run(async () => {
        const fitting = await world.core.search(typed.trim());
        setHits(fitting.slice(0, 5));
        const [only, ...others] = fitting;
        if (only === undefined) {
          task.say(`No medicine found for ${typed.trim()}`);
        } else if (others.length === 0) {
          await compareWith(code, only.product_id);
        }
      });
    }
  };
  const answers = hits.map((hit) => ({
    text: hit.name,
    sub: hit.salts ?? "",
    act: () => task.run(() => compareWith(code ?? "", hit.product_id)),
  }));
  const [verdict, tone, advice] = VERDICTS[found?.result ?? "not_scanned"];
  const isBad = found?.result === "mismatch" || found?.result === "unreadable";
  return (
    <Frame
      name="packs"
      top={<strong>Pack check</strong>}
      isLow={found === null && hits.length === 0}
      status={task.note}
      typed={typed}
      hint={found !== null ? "Scan the next pack" : code === null ? "Scan or type the code" : "Name of the medicine"}
      onType={setTyped}
      onScan={scan}
      onBack={restart}
      onKey={pickByKey(answers, typed)}
      main={{
        text: found === null ? "Check" : found.result === "mismatch" ? "Compared" : "Next pack",
        isReady: found !== null || typed.trim() !== "",
        act: enter,
      }}
      tone={isBad || (task.note !== "" && found === null) ? "amber" : "none"}
      isStored={found?.result === "matches"}
    >
      {found === null && (
        <>
          <h1 className="in">{code === null ? "Scan the code on the pack" : "Which medicine is it?"}</h1>
          {code !== null && hits.length === 0 && (
            <p className="about">
              {readPackCode(code) === null ? "The code itself cannot be read. " : ""}Its number is not known here. Type the name on the pack.
            </p>
          )}
          <Options answers={answers} />
        </>
      )}
      {found !== null && (
        <>
          <p className={`over in ${tone}`}>{verdict}</p>
          <h1 className={`in ${sizeClass(found.product.name, 30)}`}>{found.product.name}</h1>
          <div className="compare head">
            <span />
            <span>On the pack</span>
            <span>In your stock</span>
          </div>
          {found.rows.map(({ label, code: onPack, stock }) => (
            <div key={label} className="compare in">
              <span className="label">{label}</span>
              {[onPack, stock].map(({ start, differs, end }, side) => (
                <span key={side} className={`value ${sizeClass(start + differs + end, 26)}`}>
                  {start}
                  <span className="differs">{differs}</span>
                  {end}
                </span>
              ))}
            </div>
          ))}
          <p className="about in">{advice}</p>
        </>
      )}
    </Frame>
  );
}
