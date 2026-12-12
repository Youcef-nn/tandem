export const PALETTE = [
  "#ff6b6b", "#ffa94d", "#ffd43b", "#69db7c", "#38d9a9",
  "#4dabf7", "#748ffc", "#b197fc", "#f783ac", "#63e6be",
];

export function randomSite() {
  const abc = "abcdefghijklmnopqrstuvwxyz0123456789";
  const bytes = crypto.getRandomValues(new Uint8Array(10));
  return Array.from(bytes, (b) => abc[b % abc.length]).join("");
}

export function pickColor() {
  return PALETTE[Math.floor(Math.random() * PALETTE.length)];
}

/** Stable color for a site id we have no presence info for. */
export function colorForSite(site) {
  let h = 0;
  for (const ch of site) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return PALETTE[h % PALETTE.length];
}

export function initials(name) {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "?") + (parts[1]?.[0] ?? "")).toUpperCase();
}

let toastTimer;
export function toast(text) {
  let el = document.getElementById("toast");
  if (!el) {
    el = document.createElement("div");
    el.id = "toast";
    document.body.appendChild(el);
  }
  el.textContent = text;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
}

export function slugWords() {
  const adj = ["brave", "calm", "swift", "lucky", "bright", "quiet", "bold", "keen", "witty", "sunny"];
  const noun = ["otter", "falcon", "maple", "comet", "panda", "river", "cedar", "lynx", "orbit", "pixel"];
  const r = (a) => a[Math.floor(Math.random() * a.length)];
  return `${r(adj)}-${r(noun)}-${Math.floor(Math.random() * 90 + 10)}`;
}
