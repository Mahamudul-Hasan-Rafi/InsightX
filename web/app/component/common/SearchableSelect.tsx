"use client";

/**
 * component/common/SearchableSelect.tsx
 * ─────────────────────────────────────
 * A single-value combobox: a trigger that looks and sizes exactly like the
 * shared `.select` control, plus a popover holding the search box and the
 * filtered option list.
 *
 * WHY THIS EXISTS. A native <select> cannot host a filter input, so the
 * pattern this replaces was a loose search <input> sitting ABOVE a <select>
 * — two visually separate controls editing one value, with the extra wrinkle
 * that a CLOSED <select> always renders its selected option and never the
 * filter's matches, so typing appeared to do nothing. (The workaround was to
 * flip the <select> into an always-open `size=N` listbox while filtering,
 * which made the row jump in height as you typed.) Here the search lives
 * inside the popover the trigger opens, so it is one field with one height.
 *
 * The component is deliberately presentational — it holds only its own open
 * and query state. The caller owns `value`, builds `options`, and decides
 * what a "saved but no longer offered" entry looks like (pass it as an
 * option with a `hint`); nothing here is model-config specific.
 *
 * Keyboard: ↑/↓ move the cursor, Enter commits, Escape closes and returns
 * focus to the trigger, Tab closes. Typing anywhere in the popover goes to
 * the search box, which is auto-focused on open.
 */

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Icon from "@/app/component/common/Icon";

/** Preferred list height; matches `.ss-list`'s max-height in design.css. */
const LIST_MAX = 240;
/** Below this the list is too cramped to be worth showing — flip instead. */
const MIN_LIST = 120;
/** Trigger-to-popover offset; matches `.ss-pop`'s top/bottom offset. */
const GAP = 4;

/**
 * The box that will actually clip an absolutely-positioned popover: the
 * nearest scrollable/clipping ancestor, or the viewport if there is none.
 * `.modal-body` sets overflow-y:auto, so measuring against window height
 * alone would happily place a popover into a region that gets cut off.
 */
function clipRectOf(el: HTMLElement): { top: number; bottom: number } {
  for (let n = el.parentElement; n; n = n.parentElement) {
    const { overflowY } = getComputedStyle(n);
    if (
      overflowY === "auto" ||
      overflowY === "scroll" ||
      overflowY === "hidden"
    ) {
      const r = n.getBoundingClientRect();
      // Never report a region outside the viewport as usable space.
      return {
        top: Math.max(0, r.top),
        bottom: Math.min(window.innerHeight, r.bottom),
      };
    }
  }
  return { top: 0, bottom: window.innerHeight };
}

export interface SearchableSelectOption {
  value: string;
  /** Primary text. Also what the trigger shows when this option is selected. */
  label: string;
  /** Muted right-aligned text — e.g. "saved", a price, a provider name. */
  hint?: string;
  /** Rendered but not selectable (used for informational rows). */
  disabled?: boolean;
  /** Extra text matched by the filter but never displayed (e.g. a model's id). */
  keywords?: string;
}

interface SearchableSelectProps {
  value: string;
  options: SearchableSelectOption[];
  onChange: (value: string) => void;
  disabled?: boolean;
  /** Trigger text when `value` matches no option (or is empty). */
  placeholder?: string;
  searchPlaceholder?: string;
  /** Shown when `options` is empty to begin with. */
  emptyLabel?: string;
  /** Shown when the filter excludes every option. `{q}` is replaced with the query. */
  noMatchLabel?: string;
  /**
   * Hide the search box below this many options — a 3-item list is faster to
   * scan than to type into, and an always-present filter is just clutter.
   */
  searchThreshold?: number;
  /** Accessible name, since the trigger is a <button>, not a labelled <select>. */
  ariaLabel?: string;
  className?: string;
}

export default function SearchableSelect({
  value,
  options,
  onChange,
  disabled = false,
  placeholder = "Select…",
  searchPlaceholder = "Search…",
  emptyLabel = "No options available.",
  noMatchLabel = "No matches for “{q}”.",
  searchThreshold = 6,
  ariaLabel,
  className,
}: SearchableSelectProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  // Index into `filtered` — the keyboard cursor. Hover writes to it too, so
  // the mouse and the arrow keys can never highlight two rows at once.
  const [cursor, setCursor] = useState(0);
  // Placement decided at open time: which way the popover drops, and how
  // tall its list may be. Both are measured against the nearest CLIPPING
  // ancestor (`.modal-body` has overflow-y:auto), not the viewport — a
  // popover that overflows a scroll container is cut off, not just tucked
  // under the fold.
  const [flipUp, setFlipUp] = useState(false);
  const [listMax, setListMax] = useState(LIST_MAX);

  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  const selected = useMemo(
    () => options.find((o) => o.value === value) ?? null,
    [options, value],
  );

  const showSearch = options.length >= searchThreshold;

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return options;
    return options.filter(
      (o) =>
        o.label.toLowerCase().includes(q) ||
        o.value.toLowerCase().includes(q) ||
        (o.keywords ?? "").toLowerCase().includes(q),
    );
  }, [options, query]);

  const close = useCallback((refocus: boolean) => {
    setOpen(false);
    setQuery("");
    if (refocus) triggerRef.current?.focus();
  }, []);

  // Open: reset the filter, park the cursor on the current value, and place
  // the popover within whatever box actually clips it.
  function openPopover() {
    if (disabled) return;

    const trigger = triggerRef.current;
    if (trigger) {
      const rect = trigger.getBoundingClientRect();
      const clip = clipRectOf(trigger);
      // Chrome the list has to share the popover with: the search row plus
      // the popover's own padding/border.
      const chrome = showSearch ? 46 : 10;
      const below = clip.bottom - rect.bottom - GAP - chrome;
      const above = rect.top - clip.top - GAP - chrome;
      // Only flip when dropping down genuinely doesn't fit AND flipping up
      // is the better of the two — never flip to a space that's just as bad.
      const up = below < MIN_LIST && above > below;
      setFlipUp(up);
      setListMax(
        Math.max(MIN_LIST, Math.min(LIST_MAX, Math.floor(up ? above : below))),
      );
    }

    setQuery("");
    setCursor(
      Math.max(
        0,
        options.findIndex((o) => o.value === value),
      ),
    );
    setOpen(true);
  }

  // Close on outside click / Escape anywhere. Escape is handled here rather
  // than only on the inputs so it works while the cursor is over the list.
  useEffect(() => {
    if (!open) return;
    function onPointerDown(e: MouseEvent) {
      if (rootRef.current && !rootRef.current.contains(e.target as Node))
        close(false);
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") {
        e.stopPropagation();
        close(true);
      }
    }
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKey, true);
    };
  }, [open, close]);

  useEffect(() => {
    if (open && showSearch) searchRef.current?.focus();
  }, [open, showSearch]);

  // Keep the cursor row in view during arrow-key navigation. Layout effect so
  // the scroll happens in the same frame as the highlight move.
  useLayoutEffect(() => {
    if (!open) return;
    const row = listRef.current?.children[cursor] as HTMLElement | undefined;
    row?.scrollIntoView({ block: "nearest" });
  }, [cursor, open]);

  function commit(opt: SearchableSelectOption) {
    if (opt.disabled) return;
    onChange(opt.value);
    close(true);
  }

  function onKeyDown(e: React.KeyboardEvent) {
    if (!open) {
      // Down/Enter/Space open the popover, matching native <select>.
      if (e.key === "ArrowDown" || e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openPopover();
      }
      return;
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setCursor((c) => Math.min(filtered.length - 1, c + 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setCursor((c) => Math.max(0, c - 1));
    } else if (e.key === "Enter") {
      e.preventDefault();
      const opt = filtered[cursor];
      if (opt) commit(opt);
    } else if (e.key === "Tab") {
      close(false);
    }
  }

  return (
    <div className={"ss" + (className ? " " + className : "")} ref={rootRef}>
      <button
        type="button"
        ref={triggerRef}
        className={"ss-trigger" + (open ? " open" : "")}
        disabled={disabled}
        onClick={() => (open ? close(false) : openPopover())}
        onKeyDown={onKeyDown}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={ariaLabel}
      >
        <span className={"ss-value" + (selected ? "" : " placeholder")}>
          {selected ? selected.label : placeholder}
        </span>
        {selected?.hint && <span className="ss-opt-hint">{selected.hint}</span>}
        <Icon name="chevronD" size={14} className="ss-chev" />
      </button>

      {open && (
        <div className={"ss-pop" + (flipUp ? " up" : "")}>
          {showSearch && (
            <div className="ss-search">
              <Icon
                name="search"
                size={13}
                style={{ color: "var(--text-faint)", flexShrink: 0 }}
              />
              <input
                ref={searchRef}
                value={query}
                placeholder={searchPlaceholder}
                // Reset the cursor with the query — the list under it just
                // changed, and a stale index would highlight (and Enter
                // would commit) a row the person never looked at.
                onChange={(e) => {
                  setQuery(e.target.value);
                  setCursor(0);
                }}
                onKeyDown={onKeyDown}
              />
              {query && (
                <button
                  type="button"
                  className="icon-btn"
                  style={{ padding: 3, flexShrink: 0 }}
                  title="Clear search"
                  // onMouseDown, not onClick — the popover's outside-click
                  // listener fires on mousedown, and blurring the search
                  // input first would otherwise swallow the click.
                  onMouseDown={(e) => {
                    e.preventDefault();
                    setQuery("");
                    setCursor(0);
                    searchRef.current?.focus();
                  }}
                >
                  <Icon name="x" size={12} />
                </button>
              )}
            </div>
          )}

          {/* role="listbox" belongs on the option container, not on the
              popover — the popover also holds the search input, which is
              not an option. */}
          <div
            className="ss-list"
            ref={listRef}
            role="listbox"
            aria-label={ariaLabel}
            style={{ maxHeight: listMax }}
          >
            {filtered.length === 0 && (
              <div className="ss-empty">
                {options.length === 0
                  ? emptyLabel
                  : noMatchLabel.replace("{q}", query.trim())}
              </div>
            )}
            {filtered.map((opt, i) => (
              <button
                key={opt.value}
                type="button"
                role="option"
                aria-selected={opt.value === value}
                disabled={opt.disabled}
                className={
                  "ss-opt" +
                  (i === cursor ? " active" : "") +
                  (opt.value === value ? " selected" : "")
                }
                onMouseEnter={() => setCursor(i)}
                onClick={() => commit(opt)}
              >
                <span className="ss-opt-label">{opt.label}</span>
                {opt.hint && <span className="ss-opt-hint">{opt.hint}</span>}
                {opt.value === value && (
                  <Icon
                    name="check"
                    size={13}
                    style={{ color: "var(--accent)", flexShrink: 0 }}
                  />
                )}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
