"use strict";

(async function initInferenceCycle() {
  const section = document.getElementById("inference-cycle");
  if (!section) return;
  const $ = id => document.getElementById(`inference-${id}`);
  const stock = $("stock"), usage = $("usage"), scrubber = $("week");
  const priceChart = $("prices"), usageChart = $("volume");
  const day = new Intl.DateTimeFormat("en-US", {month:"short", day:"numeric", timeZone:"UTC"});
  const fullDate = new Intl.DateTimeFormat("en-US", {dateStyle:"medium", timeZone:"UTC"});
  const usd = new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"});
  const number = new Intl.NumberFormat("en-US", {maximumFractionDigits:1});
  const formatDate = (iso, format = fullDate) => format.format(new Date(`${iso}T00:00:00Z`));
  const change = value => `${value > 0 ? "+" : ""}${number.format(value)}%`;
  const rebase = (value, base) => value == null ? null : 100 * value / base;
  const symbols = ["NVDA", "MSFT", "GOOGL", "AMZN", "META", "AAPL", "TSLA"];
  const edge = {left:45, right:17, top:16};
  const colors = {stock:"var(--cyan)", benchmark:"var(--primary)", price:"var(--amber)",
    paid:"var(--red)", quantity:"#8a9bfa", spend:"var(--amber)"};

  function scale(values, zero) {
    const min = zero ? 0 : Math.min(...values);
    const max = Math.max(...values, min + 1);
    const raw = (max - min) / 4;
    const magnitude = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].find(n => n * magnitude >= raw) * magnitude;
    const low = Math.floor(min / step) * step;
    const high = Math.ceil(max / step) * step;
    const ticks = Array.from({length:Math.round((high-low)/step)+1}, (_, i) => low + i * step);
    return {low, high, ticks};
  }

  function draw(svg, rows, series, current, {bars = false, dates = false, height, description}) {
    const width = Math.max(224, Math.round(svg.clientWidth));
    const bottom = height - (dates ? 28 : 14);
    const plotWidth = width - edge.left - edge.right;
    const spacing = plotWidth / Math.max(1, rows.length - 1);
    const x = i => edge.left + spacing * i;
    const values = series.flatMap(s => s.values).filter(Number.isFinite);
    const {low, high, ticks} = scale(values, bars);
    const y = v => bottom - (v - low) / (high - low) * (bottom - edge.top);
    const grid = ticks.map(t => `<line x1="${edge.left}" x2="${width-edge.right}" y1="${y(t)}" y2="${y(t)}"/><text x="${edge.left-7}" y="${y(t)+4}" text-anchor="end">${number.format(t)}</text>`).join("");
    const dateTicks = dates ? [0, Math.floor((rows.length-1)/2), rows.length-1] : [];
    const axisDates = dateTicks.map((i, n) => `<text x="${x(i)}" y="${height-8}" text-anchor="${["start","middle","end"][n]}">${formatDate(rows[i].week_end, day)}</text>`).join("");
    const plots = series.map(({values, color, dash}) => {
      if (bars) {
        const barWidth = Math.max(1, Math.min(20, spacing * 0.72));
        return values.map((v, i) => v == null ? "" :
          `<rect x="${x(i)-barWidth/2}" y="${y(v)}" width="${barWidth}" height="${bottom-y(v)}" rx="1.5" fill="${color}" opacity="${i===current ? 1 : 0.64}"/>`).join("");
      }
      const path = values.map((v, i) => {
        if (v == null) return "";
        return `${i === 0 || values[i-1] == null ? "M" : "L"}${x(i).toFixed(2)},${y(v).toFixed(2)}`;
      }).join("");
      const point = values[current];
      return `<path d="${path}" fill="none" stroke="${color}" stroke-width="2" ${dash ? 'stroke-dasharray="5 4"' : ""}/>
        ${point == null ? "" : `<circle cx="${x(current)}" cy="${y(point)}" r="3.5" fill="${color}"/>`}`;
    }).join("");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("aria-label", description);
    svg.innerHTML = `<g class="inference-axis">${grid}${axisDates}</g>
      <line class="inference-cursor" x1="${x(current)}" x2="${x(current)}" y1="${edge.top}" y2="${bottom}"/>${plots}`;
  }

  try {
    const response = await fetch("data/ai_inference_cycle.json", {cache:"no-cache"});
    if (!response.ok) throw new Error("Missing inference cycle data");
    const {schema_version, weeks, rankings_as_of: asOf} = await response.json();
    if (schema_version !== 1 || !Array.isArray(weeks) || weeks.length < 2) throw new Error("Invalid inference cycle data");

    const first = weeks[0], latest = weeks.at(-1);
    const rankings = weeks.filter(row => row.rankings_tokens != null).at(-1);
    const paid = weeks.filter(row => row.paid_sample != null).at(-1);
    const price = weeks.filter(row => row.tpi != null).at(-1);
    const coverage = `P through ${formatDate(price.week_end)} · ${rankings ? `Q through ${formatDate(rankings.week_end)}` : "Weekly Q pending"}`;
    $("coverage").textContent = coverage;
    $("baseline").textContent = `${formatDate(first.week_end)} = 100`;
    $("rankings-option").disabled = !rankings;
    usage.value = rankings ? "rankings" : "paid";
    $("rankings-stamp").textContent = asOf ? `, as of ${new Date(asOf).toISOString().replace(".000Z", "Z")}.` : ".";
    $("paid-through").textContent = formatDate(paid.week_end);
    stock.replaceChildren(...symbols.map(symbol => new Option(symbol, symbol)));
    stock.value = "NVDA";
    scrubber.max = weeks.length - 1;
    scrubber.value = rankings ? weeks.length - 1 : weeks.indexOf(paid);

    function render() {
      const i = Number(scrubber.value), row = weeks[i], symbol = stock.value;
      const isPaid = usage.value === "paid";
      const stockIndex = rebase(row.adjusted_closes[symbol], first.adjusted_closes[symbol]);
      const benchmarkIndex = rebase(row.adjusted_closes.SPY, first.adjusted_closes.SPY);
      const pctGap = stockIndex - benchmarkIndex;
      const quantity = row.rankings_tokens == null ? null : Number(row.rankings_tokens) / 1e12;
      const sample = row.paid_sample;
      $("week-label").textContent = formatDate(row.week_end);
      scrubber.setAttribute("aria-valuetext", formatDate(row.week_end));
      $("market-label").textContent = `${symbol} vs SPY`;
      $("market-value").textContent = `${change(stockIndex-100)} · ${change(benchmarkIndex-100)}`;
      $("market-detail").textContent = `${pctGap>0 ? "+" : ""}${number.format(pctGap)} pts vs SPY · ${formatDate(row.equity_date)} close`;
      $("price-value").textContent = row.tpi == null ? "Pending" : usd.format(row.tpi);
      $("price-detail").textContent = sample && isPaid ? `Paid price ${usd.format(sample.effective_price)} per 1M` : "Frontier list price per 1M tokens";
      $("quantity-label").textContent = isPaid ? "Q · Paid sample" : "Q · OpenRouter usage";
      $("quantity-value").textContent = isPaid
        ? (sample ? `${number.format(sample.tokens_index / 100)}×` : "Study ended")
        : (quantity == null ? "Pending" : `${number.format(quantity)}T`);
      $("quantity-detail").textContent = isPaid
        ? (sample ? `Paid spend ${number.format(sample.spend_index / 100)}× baseline` : `Study through ${formatDate(paid.week_end)}`)
        : "Prompt and completion tokens that week";
      $("stock-key").textContent = symbol;
      $("paid-key").hidden = !isPaid;
      $("volume-units").textContent = isPaid ? `${formatDate(first.week_end)} = 100` : "Trillion tokens per week";
      $("usage-key").textContent = isPaid ? "Paid tokens" : "Public rankings tokens";
      $("spend-key").hidden = !isPaid;

      const priceSeries = [
        {values:weeks.map(w => rebase(w.adjusted_closes[symbol], first.adjusted_closes[symbol])), color:colors.stock},
        {values:weeks.map(w => rebase(w.adjusted_closes.SPY, first.adjusted_closes.SPY)), color:colors.benchmark, dash:true},
        {values:weeks.map(w => rebase(w.tpi, first.tpi)), color:colors.price}
      ];
      if (isPaid) priceSeries.push({
        values:weeks.map(w => rebase(w.paid_sample?.effective_price, first.paid_sample.effective_price)), color:colors.paid, dash:true
      });
      const usageSeries = isPaid ? [
        {values:weeks.map(w => w.paid_sample?.tokens_index ?? null), color:colors.quantity},
        {values:weeks.map(w => w.paid_sample?.spend_index ?? null), color:colors.spend, dash:true}
      ] : [
        {values:weeks.map(w => w.rankings_tokens == null ? null : Number(w.rankings_tokens) / 1e12), color:colors.quantity}
      ];
      draw(priceChart, weeks, priceSeries, i, {height:232,
        description:`${symbol}, SPY, and token prices indexed to 100 on ${formatDate(first.week_end)}`});
      draw(usageChart, weeks, usageSeries, i, {height:156, dates:true, bars:!isPaid,
        description:isPaid ? "OpenRouter 2026 study weekly paid token usage and spend, indexed to 100" : "Weekly OpenRouter public rankings token usage in trillions"});
    }

    stock.addEventListener("change", render);
    usage.addEventListener("change", () => {
      scrubber.value = weeks.indexOf(usage.value === "paid" ? paid : rankings);
      render();
    });
    scrubber.addEventListener("input", render);
    for (const chart of [priceChart, usageChart]) {
      const inspect = event => {
        const rect = chart.getBoundingClientRect();
        const fraction = (event.clientX - rect.left - edge.left) / (rect.width - edge.left - edge.right);
        const next = Math.max(0, Math.min(weeks.length-1, Math.round(fraction * (weeks.length-1))));
        if (next !== Number(scrubber.value)) {
          scrubber.value = next;
          render();
        }
      };
      chart.addEventListener("pointermove", event => { if (event.pointerType === "mouse") inspect(event); });
      chart.addEventListener("click", inspect);
    }
    $("loading").hidden = true;
    $("content").hidden = false;
    render();
    const observer = new ResizeObserver(render);
    observer.observe(priceChart);
  } catch {
    $("content").hidden = true;
    $("loading").hidden = false;
    $("loading").textContent = "AI Inference Cycle data is unavailable.";
  }
})();
