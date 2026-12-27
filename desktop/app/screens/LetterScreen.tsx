import { useContext, useState, type ReactElement } from "react";
import { indianDay } from "../../src/counter/facts.ts";
import { EMPTY_LETTER, LETTER_FIELDS, letterHelp, readLetter, type LetterField } from "../logic/letter.ts";
import { OfficeContext } from "../office.ts";
import { Frame } from "../parts/Frame.tsx";
import { useTask } from "../parts/useTask.ts";

/** Entering the recall letter of a maker. The cloud then freezes every matching batch of this pharmacy at once. */
export function LetterScreen({ onDone }: { onDone: (message: string) => void }): ReactElement {
  const office = useContext(OfficeContext);
  const task = useTask();
  const today = indianDay(office.world.now().toISOString());
  const [texts, setTexts] = useState(EMPTY_LETTER);
  const [place, setPlace] = useState(0);
  const [typed, setTyped] = useState("");
  const now = LETTER_FIELDS[place];
  const letter = readLetter(texts, today);

  const open = (field: LetterField): void => {
    setPlace(LETTER_FIELDS.findIndex((one) => one.field === field));
    setTyped(texts[field]);
  };
  const next = (): void => {
    if (now === undefined) {
      if (letter !== null) {
        task.run(async () => {
          const { is_new } = await office.needCloud().enterLetter(letter);
          onDone(is_new ? "The letter is stored. Matching batches are frozen" : "This letter was already stored");
        });
      }
      return;
    }
    const help = letterHelp(now.field, typed.trim(), today);
    if (help !== "") {
      task.say(help);
      return;
    }
    const changed = { ...texts, [now.field]: typed.trim() };
    setTexts(changed);
    // On to the next empty field. After the last one, Enter stores the letter.
    const following = LETTER_FIELDS.findIndex(({ field }, index) => index > place && changed[field] === "");
    setPlace(following < 0 ? LETTER_FIELDS.length : following);
    setTyped("");
    task.say("");
  };
  return (
    <Frame
      name="recalls"
      top={<strong>Letter of a maker</strong>}
      status={task.note || (now === undefined ? "Compare everything with the letter once more" : "")}
      typed={typed}
      hint={now?.hint ?? ""}
      onType={setTyped}
      onBack={() => (place === 0 ? onDone("") : open(LETTER_FIELDS[place - 1]?.field ?? "product_name"))}
      main={{ text: now === undefined ? "Freeze these batches" : "Next", isReady: !task.isBusy && (now !== undefined || letter !== null), act: next }}
      side={{ text: "Cancel", act: () => onDone("") }}
      tone={task.note === "" ? "none" : "amber"}
    >
      <h1 className="medium">What does the letter say?</h1>
      <div className="form gap">
        {LETTER_FIELDS.map(({ field, label, isNeeded }) => {
          const isNow = field === now?.field;
          const value = isNow && typed !== "" ? typed : texts[field];
          return (
            <button key={field} className={isNow ? "now" : ""} onClick={() => open(field)}>
              <span className="label">{label}</span>
              <span className={`value ${value === "" ? "missing" : ""}`}>{value || (isNow ? "Type below" : isNeeded ? "Missing" : "Not given")}</span>
            </button>
          );
        })}
      </div>
    </Frame>
  );
}
