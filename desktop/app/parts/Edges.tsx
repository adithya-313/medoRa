import type { ReactElement } from "react";

export type Tone = "none" | "amber" | "red";

/** The light around the window: amber = look at this, red = not allowed, and one green sweep when something was stored. */
export function Edges({ tone, isStored }: { tone: Tone; isStored: boolean }): ReactElement {
  return (
    <>
      <div className={`edge amber ${tone === "amber" ? "on" : ""}`} />
      <div className={`edge red ${tone === "red" ? "on" : ""}`} />
      {isStored && (
        <div className="ring" data-testid="stored">
          <span />
        </div>
      )}
    </>
  );
}
