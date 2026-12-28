import { Slider } from "radix-ui";
import { useState } from "react";

/** Drag to compare the listing photo with the staged version. */
export function Compare({ before, after, room }: { before: string; after: string; room: string }) {
  const [at, setAt] = useState(50);
  return (
    <div className="relative overflow-hidden rounded-xl bg-page select-none">
      <img src={after} alt={`${room}, virtually staged`} className="block w-full" draggable={false} />
      <img src={before} alt={`${room} as listed, empty`} draggable={false} className="absolute inset-0 size-full object-cover" style={{ clipPath: `inset(0 ${100 - at}% 0 0)` }} />
      <span className="absolute bottom-3 left-3 rounded bg-ink px-2 py-1 text-sm text-white">Current photo</span>
      <span className="absolute right-3 bottom-3 rounded bg-ink px-2 py-1 text-sm text-white">Virtually staged</span>
      <Slider.Root value={[at]} onValueChange={([value]) => setAt(value)} max={100} aria-label="Compare photos" className="absolute inset-0 flex cursor-ew-resize touch-pan-y items-center">
        <Slider.Track className="relative h-full grow" />
        <Slider.Thumb aria-label="Before and after position" className="relative grid size-11 place-items-center rounded-full bg-white text-ink shadow-lg before:absolute before:-top-[60vh] before:-z-10 before:h-[120vh] before:w-0.5 before:bg-white">
          <svg viewBox="0 0 24 24" className="size-5" aria-hidden><path d="M9 6 3 12l6 6M15 6l6 6-6 6" fill="none" stroke="currentColor" strokeWidth="2.4" /></svg>
        </Slider.Thumb>
      </Slider.Root>
    </div>
  );
}
