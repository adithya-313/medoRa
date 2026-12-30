/** Shops, what the first screen shows, and signing out. */

import type { ReactElement } from "react";
import { Page, Problem, useDoing } from "../parts/Parts.tsx";
import { useDesk } from "../OwnerApp.tsx";

function Switch({ name, isOn, onChange, isBusy }: { name: string; isOn: boolean; onChange: (isOn: boolean) => void; isBusy: boolean }): ReactElement {
  return (
    <button className="switch" role="switch" aria-checked={isOn} disabled={isBusy} onClick={() => onChange(!isOn)}>
      <span>{name}</span>
      <i />
    </button>
  );
}

export function More(): ReactElement {
  const { session, back, flash } = useDesk();
  const { run, isBusy, problem } = useDoing();
  const settings = session.home?.settings ?? { shows_health: true, shows_goals: true };
  const save = (change: Partial<typeof settings>): void =>
    run(async () => {
      await session.cloud.owner.saveSettings(session.shopId, { ...settings, ...change });
      await session.refresh();
      flash();
    });
  return (
    <Page over="Make it yours" number={session.home?.shop ?? "Your shop"} text="What do you want to see?">
      {session.shops.length > 1 && (
        <>
          <h3>Your shops</h3>
          <div className="chips">
            {session.shops.map(({ shop_id, name }) => (
              <button
                key={shop_id}
                className="press"
                aria-pressed={shop_id === session.shopId}
                onClick={() => {
                  void session.changeShop(shop_id);
                  back();
                }}
              >
                {name}
              </button>
            ))}
          </div>
        </>
      )}
      <h3>On the first screen</h3>
      <div className="card">
        <Switch name="Shop health score" isOn={settings.shows_health} isBusy={isBusy} onChange={(shows_health) => save({ shows_health })} />
        <Switch name="Goals" isOn={settings.shows_goals} isBusy={isBusy} onChange={(shows_goals) => save({ shows_goals })} />
      </div>
      <Problem text={problem} />
      <p className="small">Dark or light follows your phone. Colours mean the same everywhere: green is good or done, red needs a look.</p>
      {session.world.kind === "phone" && (
        <button className="plain" onClick={() => void session.signOut()}>
          Sign out on this phone
        </button>
      )}
    </Page>
  );
}
