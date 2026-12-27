import { useState } from "react";
import { createRoot } from "react-dom/client";
import { change, find, firstBill, total } from "../shared.js";

function App() {
  const [typed, setTyped] = useState("");
  const [lines, setLines] = useState(firstBill);
  const add = (product, units) => setLines((old) => change(old, product, units));
  return (
    <>
      <input id="search" value={typed} onChange={(event) => setTyped(event.target.value)} />
      <ul id="hits">
        {find(typed).map((product) => (
          <li key={product.id}>
            <button onClick={() => add(product, 1)}>{product.name}</button>
          </li>
        ))}
      </ul>
      <table id="bill">
        <tbody>
          {lines.map(({ product, units }) => (
            <tr key={product.id}>
              <td>{product.name}</td>
              <td className="units">{units}</td>
              <td>
                <button className="plus" onClick={() => add(product, 1)}>+</button>
                <button className="minus" onClick={() => add(product, -1)}>-</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p id="total">{total(lines)}</p>
    </>
  );
}

createRoot(document.getElementById("app")).render(<App />);
