/** Business details for the landing page. */
export const NAME = "Moved In"; // Working name. Also change it in site/index.html.
export const CONTACT_EMAIL: string = import.meta.env.VITE_CONTACT_EMAIL ?? "";

export type Paint = { name: string; wall: string; ink: string; sofa: string; accent: string; block: string; onBlock: string; deep: string };
export const PAINTS: Paint[] = [
  { name: "Butter", wall: "#f3cd55", ink: "#3a1236", sofa: "#7a2f5d", accent: "#3f7f86", block: "#3a1236", onBlock: "#fff6d8", deep: "#1f5a60" },
  { name: "Swimming pool", wall: "#86c5c9", ink: "#122c45", sofa: "#e2694a", accent: "#f0c851", block: "#122c45", onBlock: "#e6f6f6", deep: "#ab3b20" },
  { name: "Rhubarb", wall: "#ea9aa0", ink: "#54102a", sofa: "#31633f", accent: "#f1d27a", block: "#54102a", onBlock: "#ffe9ea", deep: "#24502f" },
  { name: "Billiard", wall: "#2e6b4c", ink: "#f4e9b8", sofa: "#e5b84a", accent: "#d9785f", block: "#f4e9b8", onBlock: "#173d2a", deep: "#8c2f3f" },
];
