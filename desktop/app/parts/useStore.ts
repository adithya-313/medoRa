import { useContext, useEffect, useState } from "react";
import type { StoreCloud } from "../../src/cloud/store.ts";
import { indianDay } from "../../src/counter/facts.ts";
import { OfficeContext, type Office } from "../office.ts";
import { useTask, type Tasks } from "./useTask.ts";

export type Store<Data> = {
  office: Office;
  shop: string;
  task: Tasks;
  /** null: not loaded yet, or there is no internet. */
  data: Data | null;
  /** The routes for running the store. Throws a sentence for the person if nobody is signed in. */
  cloud: () => StoreCloud;
  /** Loads again. Only inside a task: after an action, so that the list shows what is stored. */
  reload: () => Promise<void>;
  /** Today in India, such as "2026-12-28". */
  today: string;
};

/** What all screens for paperwork need: the data from the cloud, loaded at the beginning and after every action. */
export function useStore<Data>(load: (cloud: StoreCloud, shop: string) => Promise<Data>): Store<Data> {
  const office = useContext(OfficeContext);
  const task = useTask();
  const [data, setData] = useState<Data | null>(null);
  const cloud = (): StoreCloud => office.needCloud().store;
  const reload = async (): Promise<void> => setData(await load(cloud(), office.shopId));
  useEffect(() => task.run(reload), []);
  return { office, shop: office.shopId, task, data, cloud, reload, today: indianDay(office.world.now().toISOString()) };
}
