// The same for all candidates: 2,000 invented products and the search. So only the drawing differs.

export const products = Array.from({ length: 2000 }, (_, number) => ({
  id: number,
  name: `${["Dolo", "Azee", "Taxim", "Amlong", "Pantop", "Telma", "Glyco", "Calpol"][number % 8]} ${5 * (1 + number)}`,
  price: 500 + ((number * 37) % 9500),
}));

/** The first 50 products whose name has the typed text in it. */
export function find(typed) {
  const wanted = typed.trim().toLowerCase();
  return products.filter((product) => product.name.toLowerCase().includes(wanted)).slice(0, 50);
}

/** Adds units to a line of the bill, or a new line. A line with 0 units disappears. */
export function change(lines, product, units) {
  const known = lines.some((line) => line.product.id === product.id);
  const changed = known
    ? lines.map((line) => (line.product.id === product.id ? { ...line, units: line.units + units } : line))
    : [...lines, { product, units }];
  return changed.filter((line) => line.units > 0);
}

export const total = (lines) => lines.reduce((sum, line) => sum + line.units * line.product.price, 0);
export const firstBill = products.slice(0, 20).map((product) => ({ product, units: 1 }));
