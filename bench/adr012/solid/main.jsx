import { createMemo, createSignal, For } from "solid-js";
import { render } from "solid-js/web";
import { change, find, firstBill, total } from "../shared.js";

function App() {
  const [typed, setTyped] = createSignal("");
  const [lines, setLines] = createSignal(firstBill);
  const hits = createMemo(() => find(typed()));
  const add = (product, units) => setLines((old) => change(old, product, units));
  return (
    <>
      <input id="search" value={typed()} onInput={(event) => setTyped(event.target.value)} />
      <ul id="hits">
        <For each={hits()}>{(product) => <li><button onClick={() => add(product, 1)}>{product.name}</button></li>}</For>
      </ul>
      <table id="bill">
        <tbody>
          <For each={lines()}>
            {({ product, units }) => (
              <tr>
                <td>{product.name}</td>
                <td class="units">{units}</td>
                <td>
                  <button class="plus" onClick={() => add(product, 1)}>+</button>
                  <button class="minus" onClick={() => add(product, -1)}>-</button>
                </td>
              </tr>
            )}
          </For>
        </tbody>
      </table>
      <p id="total">{total(lines())}</p>
    </>
  );
}

render(() => <App />, document.getElementById("app"));
