import type { ReactElement, ReactNode } from "react";
import { nameParts } from "../logic/lookalike.ts";
import { sizeClass } from "../parts/hooks.ts";
import { moneyLines, type Desk, type RxField } from "./desk.ts";

const MISSING: Readonly<Record<RxField, string>> = {
  doctor: "Missing",
  patient: "Missing",
  paper: "Missing",
  copy: "Not yet",
  checked: "No pharmacist on duty",
};

/** The prescription: doctor, patient, number and date, and who has checked it. */
function PrescriptionPanel({ desk }: { desk: Desk }): ReactElement {
  const names = desk.rows().filter((row) => row.needsPrescription);
  const typed = desk.typed.trim();
  return (
    <>
      <div className="title medium">Prescription for {names.length === 1 ? names[0]?.name : `${names.length} medicines`}</div>
      <div className="form">
        {desk.rxRows().map(({ field, label, value }) => {
          const isNow = field === desk.rxField;
          const shown = isNow && typed !== "" ? typed : value;
          return (
            <button key={field} className={isNow ? "now" : ""} onClick={() => desk.openField(field)}>
              <span className="label">{label}</span>
              <span className={`value ${shown === null ? "missing" : ""}`}>{shown ?? (isNow && field !== "checked" ? "Type below" : MISSING[field])}</span>
            </button>
          );
        })}
      </div>
      <div className="help" role="status">
        {desk.rxHelp()}
      </div>
    </>
  );
}

/** Two names that look alike, with the letters that differ marked. */
function TwinPanel({ desk }: { desk: Desk }): ReactElement {
  return (
    <>
      <div className="detail amber-text">These names look alike. Which one?</div>
      {desk.twins.map((twin, index) => {
        const { start, differs, end } = nameParts(twin.name, desk.twins[1 - index]?.name ?? "");
        return (
          <button key={twin.product_id} className={`twin press ${desk.picked === index ? "picked" : ""}`} onClick={() => void desk.pick(index)}>
            <span className="number">{index + 1}</span>
            <span>
              <span className={`name ${sizeClass(twin.name, 26)}`}>
                {start}
                <span className="differs">{differs}</span>
                {end}
              </span>
              <br />
              <span className="salts">{twin.salts}</span>
            </span>
          </button>
        );
      })}
    </>
  );
}

function ChoicePanel({ desk }: { desk: Desk }): ReactElement | null {
  const { choice } = desk;
  if (choice === null) {
    return null;
  }
  return (
    <>
      <div className={`title ${sizeClass(choice.title, 50)}`}>{choice.title}</div>
      {choice.detail !== "" && <div className={`detail ${sizeClass(choice.detail, 220)}`}>{choice.detail}</div>}
      {choice.rule !== "" && <div className="rule">{choice.rule}</div>}
      <div className="options">
        {choice.options.map(({ text, sub }, index) => (
          <button key={text + index} className={`press ${desk.picked === index ? "picked" : ""}`} onClick={() => void desk.pick(index)}>
            <span className="number">{choice.options.length > 1 ? index + 1 : ""}</span>
            <span className={`text ${sizeClass(text, 48)}`}>{text}</span>
            <span className="sub">{sub}</span>
          </button>
        ))}
      </div>
    </>
  );
}

function MoneyPanel({ desk }: { desk: Desk }): ReactElement {
  const now = desk.session.state.discountBasisPoints / 100;
  return (
    <>
      <div className="title medium">This bill</div>
      <div className="form money">
        {moneyLines(desk.session).map(({ text, value }) => (
          <div key={text}>
            <span>{text}</span>
            <span>{value}</span>
          </div>
        ))}
      </div>
      <div className="chips gap">
        {[0, 5, 10].map((percent) => (
          <button key={percent} className="press" aria-pressed={now === percent} onClick={() => void desk.setDiscount(percent)}>
            {percent === 0 ? "No discount" : `${percent}% off`}
          </button>
        ))}
      </div>
    </>
  );
}

/** The panel for the mode. The last one stays drawn while it fades away. */
export function Panel({ desk, shown }: { desk: Desk; shown: string }): ReactNode {
  switch (shown) {
    case "rx":
      return <PrescriptionPanel desk={desk} />;
    case "twin":
      return <TwinPanel desk={desk} />;
    case "details":
      return <MoneyPanel desk={desk} />;
    default:
      return <ChoicePanel desk={desk} />;
  }
}
