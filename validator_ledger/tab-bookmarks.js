// Old bookmarks pointed into pages that now show one tab at a time. This script loads on Stake and Reports only.
const bookmarkedTabs = {
  "/reports": { "#source-differences": "sources", "#market-prices": "prices" },
  "/stake": { "#provider-coverage": "epochs", "#observation": "epochs", "#directed-history": "wallets",
              "#wallets": "wallets", "#stake-earnings": "scenarios" },
};
// The stake tabs still hold these sections, so the fragment is kept to scroll to them.
const keepHash = new Set(["/stake"]);
function openBookmarkedTab() {
  const view = bookmarkedTabs[location.pathname]?.[location.hash];
  if (!view) return;
  const destination = new URL(location.href);
  // Already on the tab: this is a link inside it, or the server opened the tab from the old address.
  if (destination.searchParams.get("view") === view) return;
  const current = document.querySelector('.view-nav a[aria-current="page"]');
  if (current && new URL(current.href, location.href).searchParams.get("view") === view) return;
  destination.searchParams.set("view", view);
  if (!keepHash.has(location.pathname)) destination.hash = "";
  location.replace(destination);
}
window.addEventListener("hashchange", openBookmarkedTab);
openBookmarkedTab();
