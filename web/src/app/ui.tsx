/** Styled components on Radix primitives, in the shadcn style. */
import { cva, type VariantProps } from "class-variance-authority";
import { clsx, type ClassValue } from "clsx";
import { Check, ChevronDown, X } from "lucide-react";
import { Dialog, DropdownMenu, Label, Select as RSelect, Slot, Tabs as RTabs } from "radix-ui";
import type { ComponentProps, ReactNode } from "react";
import { useId } from "react";
import { twMerge } from "tailwind-merge";

export const cn = (...values: ClassValue[]) => twMerge(clsx(values));

const button = cva(
  "inline-flex min-h-10 shrink-0 cursor-pointer items-center justify-center gap-2 rounded-lg px-4 text-[15px] font-semibold transition-[background-color,transform] active:translate-y-px disabled:pointer-events-none disabled:opacity-45 [&_svg]:size-[18px]",
  {
    variants: {
      look: {
        solid: "bg-ink text-white hover:bg-dusk",
        lamp: "bg-lamp text-ink hover:bg-[#ffdf7d]",
        line: "border border-line bg-card text-ink hover:bg-page",
        quiet: "text-ink hover:bg-ink/8",
        danger: "border border-rust/40 bg-card text-rust hover:bg-rust/8",
        night: "bg-white/12 text-white hover:bg-white/20",
      },
      size: { md: "", sm: "min-h-9 px-3 text-sm", icon: "w-10 px-0" },
    },
    defaultVariants: { look: "solid", size: "md" },
  },
);

type ButtonProps = ComponentProps<"button"> & VariantProps<typeof button> & { asChild?: boolean };
export function Button({ look, size, asChild, className, ...props }: ButtonProps) {
  const Tag = asChild ? Slot.Root : "button";
  return <Tag {...(asChild ? {} : { type: "button" as const })} className={cn(button({ look, size }), className)} {...props} />;
}

const field = "w-full rounded-lg border border-[#9b93a3] bg-card px-3 text-base text-ink placeholder:text-soft/80";

export function Input({ label, hint, className, ...props }: ComponentProps<"input"> & { label: string; hint?: string }) {
  const id = useId();
  return (
    <div className={cn("grid gap-1", className)}>
      <Label.Root htmlFor={id} className="text-sm font-semibold">{label}</Label.Root>
      <input id={id} className={cn(field, "h-11")} aria-describedby={hint ? `${id}-hint` : undefined} {...props} />
      {hint && <p id={`${id}-hint`} className="text-sm text-soft">{hint}</p>}
    </div>
  );
}

type SelectProps<T extends string> = {
  label: string; hideLabel?: boolean; value: T; onChange: (value: T) => void;
  options: { value: T; label: string }[]; className?: string;
};
export function Select<T extends string>({ label, hideLabel, value, onChange, options, className }: SelectProps<T>) {
  const id = useId();
  return (
    <div className={cn("grid gap-1", className)}>
      <Label.Root htmlFor={id} className={hideLabel ? "sr-only" : "text-sm font-semibold"}>{label}</Label.Root>
      <RSelect.Root value={value} onValueChange={(next) => onChange(next as T)}>
        <RSelect.Trigger id={id} className={cn(field, "flex h-10 cursor-pointer items-center justify-between gap-2 text-[15px]")}>
          <RSelect.Value />
          <RSelect.Icon><ChevronDown className="size-4" /></RSelect.Icon>
        </RSelect.Trigger>
        <RSelect.Portal>
          <RSelect.Content position="popper" sideOffset={4} className="veil z-60 min-w-(--radix-select-trigger-width) rounded-lg border border-line bg-card p-1 shadow-xl">
            <RSelect.Viewport>
              {options.map((option) => (
                <RSelect.Item key={option.value} value={option.value} className="flex min-h-10 cursor-pointer items-center justify-between gap-4 rounded-md px-3 text-[15px] outline-none data-highlighted:bg-page">
                  <RSelect.ItemText>{option.label}</RSelect.ItemText>
                  <RSelect.ItemIndicator><Check className="size-4" /></RSelect.ItemIndicator>
                </RSelect.Item>
              ))}
            </RSelect.Viewport>
          </RSelect.Content>
        </RSelect.Portal>
      </RSelect.Root>
    </div>
  );
}

type Tab<T extends string> = { value: T; label: string; count?: number };
type TabsProps<T extends string> = { label: string; value: T; onChange: (value: T) => void; tabs: Tab<T>[]; children: ReactNode };
export function Tabs<T extends string>({ label, value, onChange, tabs, children }: TabsProps<T>) {
  return (
    <RTabs.Root value={value} onValueChange={(next) => onChange(next as T)}>
      <RTabs.List aria-label={label} className="flex flex-wrap gap-1">
        {tabs.map((tab) => (
          <RTabs.Trigger key={tab.value} value={tab.value} className="inline-flex min-h-10 cursor-pointer items-center gap-2 rounded-lg px-3 text-[15px] font-semibold text-soft hover:text-ink data-[state=active]:bg-ink data-[state=active]:text-white">
            {tab.label}
            {tab.count !== undefined && <span className="tabular-nums opacity-75">{tab.count}</span>}
          </RTabs.Trigger>
        ))}
      </RTabs.List>
      <RTabs.Content value={value} tabIndex={-1} className="pt-4">{children}</RTabs.Content>
    </RTabs.Root>
  );
}

type PanelProps = { open: boolean; onClose: () => void; title: string; note?: ReactNode; side?: boolean; children: ReactNode };
/** A side sheet, or a centered dialog when `side` is off. */
export function Panel({ open, onClose, title, note, side, children }: PanelProps) {
  return (
    <Dialog.Root open={open} onOpenChange={(next) => !next && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="veil fixed inset-0 z-40 bg-night/55" />
        <Dialog.Content
          aria-describedby={undefined}
          className={cn(
            "fixed z-50 overflow-y-auto overscroll-contain bg-card shadow-2xl outline-none",
            side ? "sheet inset-y-0 right-0 w-full max-w-[760px]" : "veil inset-x-4 top-[12vh] mx-auto max-h-[80vh] max-w-lg rounded-2xl",
          )}
        >
          <header className="sticky top-0 z-10 flex items-start justify-between gap-4 border-b border-line bg-card px-5 py-4 sm:px-7">
            <div className="min-w-0">
              <Dialog.Title className="text-2xl">{title}</Dialog.Title>
              {note && <div className="mt-1 text-[15px] text-soft">{note}</div>}
            </div>
            <Dialog.Close asChild><Button look="quiet" size="icon" aria-label="Close"><X /></Button></Dialog.Close>
          </header>
          <div className="px-5 py-5 sm:px-7">{children}</div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

type MenuItem = { label: string; onSelect: () => void; danger?: boolean; disabled?: boolean };
export function Menu({ trigger, items }: { trigger: ReactNode; items: MenuItem[] }) {
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>{trigger}</DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content align="end" sideOffset={6} className="veil z-60 min-w-52 rounded-lg border border-line bg-card p-1 text-ink shadow-xl">
          {items.map((item) => (
            <DropdownMenu.Item key={item.label} disabled={item.disabled} onSelect={item.onSelect}
              className={cn("flex min-h-10 cursor-pointer items-center rounded-md px-3 text-[15px] outline-none data-disabled:opacity-45 data-highlighted:bg-page", item.danger && "text-rust")}>
              {item.label}
            </DropdownMenu.Item>
          ))}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}
