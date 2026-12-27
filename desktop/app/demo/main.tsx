/** The beginning of the demo: the same screens on top of a pretended world. The browser tests look into it through `window.demo`. */

import { start } from "../start.tsx";
import { makeDemo } from "./world.ts";

const { world, demo } = await makeDemo(new URLSearchParams(location.search));
Object.assign(window, { demo });
start(world);
