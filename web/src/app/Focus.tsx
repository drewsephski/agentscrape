import { ArrowLeft, ArrowRight, X } from "lucide-react";
import { Dialog } from "radix-ui";
import { type ReactNode, useEffect, useRef } from "react";
import { Button } from "./ui";

export const Key = ({ children }: { children: ReactNode }) => (
  <kbd className="ml-auto grid min-w-6 place-items-center rounded border border-current/30 px-1.5 font-sans text-sm leading-5 opacity-75">{children}</kbd>
);

/** Run single-key shortcuts while a flow is open. Typing and open menus win. */
export function useKeys(keys: Record<string, () => void>) {
  const latest = useRef(keys);
  latest.current = keys;
  useEffect(() => {
    const press = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || e.repeat) return;
      if ((e.target as HTMLElement).closest("input,textarea,[role=menu],[role=listbox],[role=combobox]")) return;
      if (document.querySelectorAll("[role=dialog]").length > 1) return; // A side panel is open on top.
      const run = latest.current[e.key.length === 1 ? e.key.toLowerCase() : e.key];
      if (run) { e.preventDefault(); run(); }
    };
    addEventListener("keydown", press);
    return () => removeEventListener("keydown", press);
  }, []);
}

type FocusProps = { title: string; note: ReactNode; place: string; onPrev: () => void; onNext: () => void; canMove: boolean; onClose: () => void; children: ReactNode; rail: ReactNode };
/** One lead at a time, full screen: the work on the left, the decision on the right. */
export function FocusScreen({ title, note, place, onPrev, onNext, canMove, onClose, children, rail }: FocusProps) {
  return (
    <Dialog.Root open onOpenChange={(open) => !open && onClose()}>
      <Dialog.Portal>
        <Dialog.Content aria-describedby={undefined} onInteractOutside={(e) => e.preventDefault()} onOpenAutoFocus={(e) => { e.preventDefault(); (e.currentTarget as HTMLElement).focus(); }}
          className="veil fixed inset-0 z-40 flex flex-col overflow-y-auto bg-night outline-none lg:overflow-hidden">
          <header className="night flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3 text-white sm:px-6">
            <div className="mr-auto min-w-0">
              <Dialog.Title className="text-xl">{title}</Dialog.Title>
              <p className="text-[15px] text-white/80">{note}</p>
            </div>
            <span className="text-[15px] tabular-nums">{place}</span>
            <Button look="night" size="icon" aria-label="Previous lead" disabled={!canMove} onClick={onPrev}><ArrowLeft /></Button>
            <Button look="night" size="icon" aria-label="Next lead" disabled={!canMove} onClick={onNext}><ArrowRight /></Button>
            <Button look="night" size="icon" aria-label="Close" onClick={onClose}><X /></Button>
          </header>
          <div className="grid flex-1 lg:min-h-0 lg:grid-cols-[minmax(0,1fr)_380px]">
            <div className="h-[62vw] min-h-64 lg:h-auto lg:min-h-0">{children}</div>
            <aside className="flex flex-col bg-card px-5 py-5 lg:min-h-0 lg:overflow-y-auto">{rail}</aside>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

/** Walk a changing list by id. Finished leads drop out and the next one takes their place. */
export function step(ids: number[], current: number | null, by: number): number | null {
  if (!ids.length) return null;
  const at = current === null ? -1 : ids.indexOf(current);
  return ids[(Math.max(at, 0) + by + ids.length) % ids.length];
}
