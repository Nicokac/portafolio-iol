(function attachNumberFormatters(windowObj) {
  const locale = "es-AR";

  function toFiniteNumber(value) {
    const number = Number(value);
    return Number.isFinite(number) ? number : 0;
  }

  function formatNumberAr(value, decimals = 2) {
    return toFiniteNumber(value).toLocaleString(locale, {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
  }

  function formatCurrencyAr(value, decimals = 2, symbol = "$") {
    const number = toFiniteNumber(value);
    const sign = number < 0 ? "-" : "";
    return `${sign}${symbol}${formatNumberAr(Math.abs(number), decimals)}`;
  }

  // Tramos de una línea de Chart.js sin datos: punteados, grises y sin relleno.
  // `huecos` son las fechas (AAAA-MM-DD) donde empieza cada uno.
  function dashedGaps(huecos) {
    const starts = new Set(huecos.map((fecha) => Date.parse(fecha)));
    const inGap = (value) => (ctx) => (starts.has(ctx.p0.parsed.x) ? value : undefined);
    return {
      borderColor: inGap("#94A3B8"),
      borderDash: inGap([6, 6]),
      backgroundColor: inGap("transparent"),
    };
  }

  windowObj.dashedGaps = dashedGaps;
  windowObj.formatNumberAr = formatNumberAr;
  windowObj.formatCurrencyAr = formatCurrencyAr;
})(window);
