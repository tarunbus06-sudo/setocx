/* Metals: loads fund and spot prices for the Metals tab in Markets. Shows only prices the server really received. */
(function (SX) {
  if (!SX.hook || !window.SX_DESKTOP) return;
  const { S } = SX.hook;
  let seen = false;
  async function load() {
    try {
      const r = await fetch("/api/vault/metals");
      if (!r.ok) return;
      const j = await r.json();
      SX.setMetals(j.metals, j.coins);
      if (!seen || S.route === "markets") SX.onUpdate();
      seen = true;
    } catch (e) {}
  }
  SX.loadMetals = load;
  load();
  setInterval(load, 60000);
})(window.SX);
