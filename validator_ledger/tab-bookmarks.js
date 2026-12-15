// Old bookmarks pointed into pages that now show one tab at a time.
const bookmarkedTabs = {
  "/reports": { "#source-differences": "sources", "#market-prices": "prices" },
  "/monthly": { "#monthly-options": "results", "#monthly-results": "results", "#earned-revenue": "revenue" },
  "/stake": { "#provider-coverage": "epochs", "#observation": "epochs", "#directed-history": "wallets",
              "#wallets": "wallets", "#stake-earnings": "scenarios" },
};
// The stake tabs still hold these sections, so the fragment is kept to scroll to them.
const keepHash = new Set(["/stake"]);
function openBookmarkedTab() {
  const view = bookmarkedTabs[location.pathname]?.[location.hash];
  if (!view) return;
  const destination = new URL(location.href);
  // Already on the tab: this is a link inside it, not an old bookmark.
  if (destination.searchParams.get("view") === view) return;
  destination.searchParams.set("view", view);
  if (!keepHash.has(location.pathname)) destination.hash = "";
  location.replace(destination);
}
window.addEventListener("hashchange", openBookmarkedTab);
openBookmarkedTab();
