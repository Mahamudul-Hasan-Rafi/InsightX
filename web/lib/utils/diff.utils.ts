// lib/utils/diff.utils.ts
//
// M5 — Insight History & Versioning (Feature 107129, Story 115256):
// "Compare view renders diff (line-level highlighting: added=green,
//  removed=red) using a lightweight diff library".
//
// The story's original wording was "SQL diff" — reports don't have SQL, so
// the compare view diffs the LLM-generated synthesis narrative instead
// (mirroring the intent of the AC: show what changed between two saved
// versions).
//
// WORD-LEVEL, NOT LINE-LEVEL. The LLM regenerates the ENTIRE narrative on
// every save — it doesn't edit specific sentences in place. A line-level diff
// on two independently-generated paragraphs almost always finds zero matching
// lines, so it degrades to "the whole old paragraph removed, the whole new
// paragraph(s) added" — technically a diff, but not an informative one (this
// was flagged directly: the original line-diff view read as two unrelated
// blocks of text with no indication of what actually changed).
//
// Diffing at the WORD level instead (jsdiff's diffWordsWithSpace, which
// operates across the whole string regardless of paragraph boundaries) finds
// the longest common subsequence of words — so a sentence that's identical
// between v1 and v2 renders as plain unchanged text even if it moved to a
// different paragraph position, and only the words that actually differ
// (a changed number, an added clause) get highlighted. This is the
// "track changes" style readers already know from Word/Google Docs, and is
// far more informative than a full-block swap for LLM-regenerated prose.
//
// Thin wrapper over jsdiff so the components stay purely presentational:
// VersionDiff.tsx renders spans and colours, and knows nothing about diff
// algorithms. Keeping the library behind this seam also means swapping it
// later touches one file.
//
// jsdiff v9 ships its own TypeScript types (package.json → exports.types), so
// there is deliberately no @types/diff dependency; installing one would shadow
// the bundled, more accurate definitions.

import { diffWordsWithSpace } from "diff";

/**
 * 'ctx' — unchanged, present in both versions
 * 'add' — present only in the newer version
 * 'del' — present only in the older version
 */
export type WordDiffType = "ctx" | "add" | "del";

export interface WordDiffPart {
  type: WordDiffType;
  text: string;
}

/**
 * Word-level diff of two arbitrary text blobs (the report's narrative
 * synthesis is the concrete caller today). Returns a flat, ordered list of
 * parts meant to be rendered inline, one after another, as a single flowing
 * passage — NOT as two side-by-side columns.
 *
 * `diffWordsWithSpace` (rather than `diffWords`) preserves whitespace/newline
 * runs as their own parts, so paragraph breaks in the source narrative are
 * reproduced faithfully in the rendered diff instead of being collapsed.
 */
export function diffNarrativeWords(
  oldText: string | null,
  newText: string | null,
): WordDiffPart[] {
  const before = oldText ?? "";
  const after = newText ?? "";

  return diffWordsWithSpace(before, after).map((part) => ({
    type: part.added ? "add" : part.removed ? "del" : "ctx",
    text: part.value,
  }));
}

export interface NarrativeDiffStats {
  wordsAdded: number;
  wordsRemoved: number;
}

/** Counts whitespace-delimited words per diff part — the "+N / -M words" summary badge. */
export function summariseNarrativeDiff(parts: WordDiffPart[]): NarrativeDiffStats {
  const countWords = (text: string): number => (text.match(/\S+/g) ?? []).length;
  let wordsAdded = 0;
  let wordsRemoved = 0;
  for (const part of parts) {
    if (part.type === "add") wordsAdded += countWords(part.text);
    if (part.type === "del") wordsRemoved += countWords(part.text);
  }
  return { wordsAdded, wordsRemoved };
}

/** True when the two texts are identical (no normalisation — an exact match). */
export function isUnchanged(oldText: string | null, newText: string | null): boolean {
  return (oldText ?? "") === (newText ?? "");
}
