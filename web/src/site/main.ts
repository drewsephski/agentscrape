import "@fontsource-variable/anybody/standard.css";
import "@fontsource-variable/familjen-grotesk";
import { CONTACT_EMAIL, PAINTS, type Paint } from "./config";
import { createRoom, type Room } from "./room";
import "./site.css";

const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
const root = document.documentElement;

// --- the room -----------------------------------------------------------------
let room: Room | null = null;
const hero = $("#room");
try {
  room = createRoom($<HTMLCanvasElement>("#scene"), PAINTS[0], still);
} catch {
  root.classList.add("no-scene"); // No WebGL: the headline is shown as text.
}

const furnish = $<HTMLButtonElement>("#furnish");
const track = () => hero.offsetHeight - innerHeight;
const progress = () => Math.min(1, Math.max(0, (scrollY - hero.offsetTop) / track()));
const onScroll = () => {
  const p = progress();
  room?.setProgress(p);
  furnish.textContent = p > 0.7 ? "Empty the room" : "Furnish the room";
};
addEventListener("scroll", onScroll, { passive: true });
onScroll();

let gliding = 0;
furnish.addEventListener("click", () => {
  cancelAnimationFrame(gliding);
  const from = scrollY;
  const to = hero.offsetTop + (progress() > 0.7 ? 0 : track() * 0.86);
  if (still) return scrollTo(0, to);
  const began = performance.now();
  const step = (now: number) => {
    const t = Math.min(1, (now - began) / 2600);
    scrollTo(0, from + (to - from) * t);
    if (t < 1) gliding = requestAnimationFrame(step);
  };
  gliding = requestAnimationFrame(step);
});
for (const type of ["wheel", "touchstart", "keydown"]) addEventListener(type, () => cancelAnimationFrame(gliding), { passive: true });

// --- before and after -----------------------------------------------------------
const proof = $("#proof");
const range = $<HTMLInputElement>("#split");
const divide = () => proof.style.setProperty("--split", `${range.value}%`);
range.addEventListener("input", divide);
divide();
type Pair = { room: string; before: string; after: string; ratio: number; permitted: boolean };
const note = $("#proof-note");
const picks = $("#picks");
let photographed = "";
let near = false;
let real: boolean | null = null; // null until we know whether there are real photos to show

const showPair = (pair: Pair) => {
  proof.style.aspectRatio = String(pair.ratio);
  proof.classList.add("real"); // These files carry their own printed label.
  $<HTMLImageElement>("#before").src = pair.before;
  $<HTMLImageElement>("#after").src = pair.after;
  range.value = "50";
  divide();
  note.textContent = pair.permitted
    ? `A real ${pair.room} from a listing, shown with permission. The furniture is virtual.`
    : `A real ${pair.room} from a listing. The furniture is virtual. Preview on this computer only: ask the agent before you publish it.`;
};
/** The drawn room stands in only when there is no real photo we may show. */
const photograph = (paint: Paint) => {
  if (!room || !near || real !== false || photographed === paint.name) return;
  photographed = paint.name;
  const { empty, full } = room.snapshots();
  $<HTMLImageElement>("#before").src = empty;
  $<HTMLImageElement>("#after").src = full;
  note.textContent = "This room is a 3D drawing. Your photos get furniture that looks photographed.";
};
const loadPairs = async () => {
  let pairs: Pair[] = [];
  try {
    const response = await fetch(import.meta.env.MODE === "site" ? "/proof/proof.json" : "/site/proof.json");
    if (response.ok) pairs = await response.json();
  } catch { /* No photos to show, so the drawing stays. */ }
  real = pairs.length > 0;
  if (!real) return photograph(current);
  showPair(pairs[0]);
  if (pairs.length < 2) return;
  picks.hidden = false;
  for (const [i, pair] of pairs.entries()) {
    const label = document.createElement("label");
    const input = Object.assign(document.createElement("input"), { type: "radio", name: "pair", checked: i === 0 });
    input.setAttribute("aria-label", `Real ${pair.room} ${i + 1}`);
    input.addEventListener("change", () => showPair(pair));
    const thumb = Object.assign(document.createElement("img"), { src: pair.after, alt: "", loading: "lazy" });
    label.append(input, thumb);
    picks.append(label);
  }
};

// --- paint chips -----------------------------------------------------------------
let current = PAINTS[0];
const paint = (next: Paint) => {
  current = next;
  for (const key of ["wall", "ink", "sofa", "accent", "block", "deep"] as const) root.style.setProperty(`--${key}`, next[key]);
  root.style.setProperty("--on-block", next.onBlock);
  $("meta[name=theme-color]").setAttribute("content", next.wall);
  room?.setPaint(next);
  photograph(next);
};
const chips = $("#chips");
for (const [i, option] of PAINTS.entries()) {
  const label = document.createElement("label");
  label.className = "chip";
  label.style.setProperty("--chip", option.wall);
  const input = Object.assign(document.createElement("input"), { type: "radio", name: "paint", checked: i === 0 });
  input.addEventListener("change", () => paint(option));
  const name = document.createElement("span");
  name.textContent = option.name;
  label.append(input, name);
  chips.append(label);
}
paint(current);
new IntersectionObserver(([entry], watcher) => {
  if (!entry.isIntersecting) return;
  near = true;
  watcher.disconnect();
  void loadPairs();
}, { rootMargin: "60% 0px" }).observe(proof);

// --- yard sign ---------------------------------------------------------------------
const board = $("#board");
let angle = 0;
let spin = 0;
let swinging = false;
const swing = () => {
  spin += -angle * 0.045 - spin * 0.022;
  angle += spin;
  board.style.setProperty("--swing", `${angle.toFixed(2)}deg`);
  swinging = Math.abs(angle) + Math.abs(spin) > 0.02;
  if (swinging) requestAnimationFrame(swing);
};
const push = (force: number) => {
  if (still) return;
  spin = Math.max(-2.4, Math.min(2.4, spin + force));
  if (!swinging) { swinging = true; requestAnimationFrame(swing); }
};
board.addEventListener("pointermove", (event) => push(event.movementX * 0.02));
board.addEventListener("pointerdown", () => push(1.6));

// --- request form --------------------------------------------------------------------
const form = $<HTMLFormElement>("#request");
form.addEventListener("submit", (event) => {
  event.preventDefault();
  const said = $("#said");
  const data = new FormData(form);
  if (!CONTACT_EMAIL) {
    said.textContent = "This page has no contact address yet. Set VITE_CONTACT_EMAIL in web/.env and build again.";
    return;
  }
  const body = `Listing: ${data.get("listing")}\nEmpty room: ${data.get("room")}\n\nPlease stage one photo so I can see it.\n\n${data.get("name")}`;
  location.href = `mailto:${CONTACT_EMAIL}?subject=${encodeURIComponent("Free staged sample")}&body=${encodeURIComponent(body)}`;
  said.textContent = `Your email app should open with the message ready. If it doesn't, write to ${CONTACT_EMAIL}.`;
});
