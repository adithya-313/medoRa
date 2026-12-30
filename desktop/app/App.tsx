import { useEffect, useMemo, useReducer, type ReactElement } from "react";
import { BillingScreen } from "./billing/BillingScreen.tsx";
import { Desk } from "./billing/desk.ts";
import { Office, OfficeContext, type ScreenName } from "./office.ts";
import { ClaimsScreen } from "./screens/ClaimsScreen.tsx";
import { CounterScreen } from "./screens/CounterScreen.tsx";
import { CountScreen } from "./screens/CountScreen.tsx";
import { CustomerChannel, customerView } from "./screens/CustomerScreen.tsx";
import { DeliveryScreen } from "./screens/DeliveryScreen.tsx";
import { ImportScreen } from "./screens/ImportScreen.tsx";
import { LogScreen } from "./screens/LogScreen.tsx";
import { MyWorkScreen } from "./screens/MyWorkScreen.tsx";
import { OrdersScreen } from "./screens/OrdersScreen.tsx";
import { OwnerScreen } from "./screens/OwnerScreen.tsx";
import { PackScreen } from "./screens/PackScreen.tsx";
import { RecallsScreen } from "./screens/RecallsScreen.tsx";
import { RegistersScreen } from "./screens/RegistersScreen.tsx";
import { ReportsScreen } from "./screens/ReportsScreen.tsx";
import { ReturnsScreen } from "./screens/ReturnsScreen.tsx";
import { SetupScreen } from "./screens/SetupScreen.tsx";
import { SignInScreen } from "./screens/SignInScreen.tsx";
import { SuppliersScreen } from "./screens/SuppliersScreen.tsx";
import { TasksScreen } from "./screens/TasksScreen.tsx";
import type { World } from "./world.ts";

/** The part of the app that belongs to the state of the office. */
function CurrentScreen({ office, desk }: { office: Office; desk: Desk }): ReactElement {
  if (office.phase === "loading") {
    return <div className="screen" />;
  }
  if (office.phase === "setup") {
    return <SetupScreen />;
  }
  if (office.phase === "sign_in") {
    return <SignInScreen />;
  }
  const screens: Readonly<Record<ScreenName, ReactElement>> = {
    billing: <BillingScreen desk={desk} />,
    returns: <ReturnsScreen />,
    packs: <PackScreen />,
    recalls: <RecallsScreen />,
    registers: <RegistersScreen />,
    tasks: <TasksScreen />,
    delivery: <DeliveryScreen />,
    orders: <OrdersScreen />,
    suppliers: <SuppliersScreen />,
    claims: <ClaimsScreen />,
    count: <CountScreen />,
    reports: <ReportsScreen />,
    import: <ImportScreen />,
    log: <LogScreen />,
    my_work: <MyWorkScreen />,
    // Somebody else may have signed in while the page was open.
    owner: office.isOwner ? <OwnerScreen /> : <BillingScreen desk={desk} />,
    counter: <CounterScreen />,
  };
  return screens[office.screen];
}

/**
 * The whole app. Office (who is here) and Desk (the open bills) live as long as the window. They are ordinary objects that change; after
 * every change they call `redraw`, and React draws what is different. So an open bill survives a look at another screen or a new sign-in.
 */
export function App({ world }: { world: World }): ReactElement {
  const [, redraw] = useReducer((count: number) => count + 1, 0);
  const office = useMemo(() => new Office(world), [world]);
  const desk = useMemo(
    () =>
      new Desk({
        core: world.core,
        seller: office.seller,
        paper: () => office.settings.paper,
        findCustomers: async (text) => office.needCloud().findCustomers(text),
        maySell: office.checkPass,
        stored: () => office.sync.nudge(),
        changed: () => office.changed(),
        now: () => world.now(),
      }),
    [office, world],
  );
  useEffect(() => {
    const channel = new CustomerChannel();
    office.changed = () => {
      channel.show(customerView(desk));
      redraw();
    };
    office.start().catch((error: unknown) => {
      // Without its database the app cannot do anything. The error goes to the window's error screen (main.tsx).
      setTimeout(() => {
        throw error;
      }, 0);
    });
    return () => {
      office.close();
      desk.close();
      channel.close();
    };
  }, [office, desk]);
  return (
    <OfficeContext.Provider value={office}>
      <CurrentScreen office={office} desk={desk} />
    </OfficeContext.Provider>
  );
}
