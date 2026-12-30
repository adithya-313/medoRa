// The small home screen of ADR-015 as a web app. The same screen: ../react_native/App.tsx and ../flutter/main.dart.
import { createRoot } from "react-dom/client";
import "./look.css";

const HOURS = [900, 2100, 3400, 4300, 3900, 2600, 1900, 2200, 3300, 4700, 5600, 4400, 2460, 1100];
const ROWS = [["Profit today", "₹8,940"], ["Expiring soon", "₹3,420"], ["Refills this week", "10"]];
const MOST = Math.max(...HOURS);

function Home() {
  return (
    <main>
      <p>Sold today</p>
      <h1>₹42,860</h1>
      <p className="good">↑ ₹3,140 more than last Sunday</p>
      <div className="bars">
        {HOURS.map((amount, hour) => (
          <i key={hour} style={{ height: `${(100 * amount) / MOST}%` }} />
        ))}
      </div>
      {ROWS.map(([name, value]) => (
        <p key={name} className="row">
          <span>{name}</span>
          <b>{value}</b>
        </p>
      ))}
    </main>
  );
}

createRoot(document.getElementById("app")).render(<Home />);
