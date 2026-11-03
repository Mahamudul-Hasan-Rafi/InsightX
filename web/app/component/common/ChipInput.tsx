"use client";

/**
 * component/common/ChipInput.tsx
 * ──────────────────────────────
 * A list of short values edited as chips: type, press Enter or comma to add,
 * Backspace on an empty input removes the last chip, click a chip's × to
 * remove it. Pasting "a, b, c" or several lines adds them all.
 *
 * Deliberately value-in/value-out as a plain string[]; callers that persist a
 * different shape (the structured-metadata draft stores newline-separated
 * text) convert at the edge — see linesToChips / chipsToLines below — so the
 * stored format never changes because the editor did.
 */

import { useState, type KeyboardEvent } from "react";

import Icon from "@/app/component/common/Icon";

interface Props {
  value: string[];
  onChange: (next: string[]) => void;
  placeholder?: string;
  disabled?: boolean;
  /** Per-chip character cap (the backend validates the same limit). */
  maxLength?: number;
  /** Upper bound on the number of chips. */
  maxItems?: number;
  ariaLabel?: string;
}

/** Normalize stored or pasted values before using their text as React keys. */
function uniqueChips(values: string[]): string[] {
  const seen = new Set<string>();
  return values.map((value) => value.trim()).filter((value) => {
    const key = value.toLowerCase();
    if (!value || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

/** Newline-separated draft text -> chips (blank and duplicate lines dropped). */
export function linesToChips(text: string): string[] {
  return uniqueChips((text || "").split("\n"));
}

/** Chips -> newline-separated draft text. */
export function chipsToLines(chips: string[]): string {
  return chips.join("\n");
}

export default function ChipInput({
  value,
  onChange,
  placeholder = "Type and press Enter",
  disabled = false,
  maxLength = 100,
  maxItems = 50,
  ariaLabel,
}: Props) {
  const [draft, setDraft] = useState("");
  const visibleChips = uniqueChips(value);

  /** Add one or more raw entries, skipping blanks and case-insensitive duplicates. */
  function add(raw: string) {
    const parts = raw
      .split(/[,\n]/)
      .map((s) => s.trim().slice(0, maxLength))
      .filter(Boolean);
    if (!parts.length) return;
    const next = [...visibleChips];
    for (const p of parts) {
      if (next.length >= maxItems) break;
      if (!next.some((v) => v.toLowerCase() === p.toLowerCase())) next.push(p);
    }
    onChange(next);
    setDraft("");
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === "Enter" || e.key === ",") {
      // Enter must not submit an enclosing form or trigger a modal shortcut.
      e.preventDefault();
      e.stopPropagation();
      add(draft);
    } else if (e.key === "Backspace" && !draft && visibleChips.length) {
      onChange(visibleChips.slice(0, -1));
    }
  }

  return (
    <div className={`chip-input${disabled ? " disabled" : ""}`}>
      {visibleChips.map((chip) => (
        <span key={chip} className="chip">
          {chip}
          {!disabled && (
            <button
              type="button"
              className="chip-x"
              onClick={() => onChange(visibleChips.filter((v) => v !== chip))}
              aria-label={`Remove ${chip}`}
            >
              <Icon name="x" size={10} />
            </button>
          )}
        </span>
      ))}
      {!disabled && visibleChips.length < maxItems && (
        <input
          value={draft}
          placeholder={visibleChips.length ? "" : placeholder}
          aria-label={ariaLabel}
          onChange={(e) => {
            // A pasted list arrives in one change event — split it straight away.
            if (/[,\n]/.test(e.target.value)) add(e.target.value);
            else setDraft(e.target.value);
          }}
          onKeyDown={onKeyDown}
          // Leaving the field keeps what was typed instead of silently dropping it.
          onBlur={() => draft.trim() && add(draft)}
        />
      )}
    </div>
  );
}
