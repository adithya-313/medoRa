<script>
  import { change, find, firstBill, total } from "../shared.js";
  let typed = $state("");
  let lines = $state.raw(firstBill);
  const hits = $derived(find(typed));
  const add = (product, units) => (lines = change(lines, product, units));
</script>

<input id="search" bind:value={typed} />
<ul id="hits">
  {#each hits as product (product.id)}
    <li><button onclick={() => add(product, 1)}>{product.name}</button></li>
  {/each}
</ul>
<table id="bill">
  <tbody>
    {#each lines as line (line.product.id)}
      <tr>
        <td>{line.product.name}</td>
        <td class="units">{line.units}</td>
        <td>
          <button class="plus" onclick={() => add(line.product, 1)}>+</button>
          <button class="minus" onclick={() => add(line.product, -1)}>-</button>
        </td>
      </tr>
    {/each}
  </tbody>
</table>
<p id="total">{total(lines)}</p>
