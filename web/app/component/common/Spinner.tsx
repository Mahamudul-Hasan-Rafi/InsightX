import React from "react";

/**
 * App-wide loading spinner. Sized in px via `size`; defaults to the em-based
 * sizing from the `.spinner` CSS class (globals.css), which also supplies a
 * right margin so it drops in front of a text label without extra markup.
 * Pass `style={{ margin: 0 }}` when using it standalone (no adjacent label).
 */
export default function Spinner({
  size,
  style,
  className = "",
}: {
  size?: number;
  style?: React.CSSProperties;
  className?: string;
}) {
  return (
    <span
      className={`spinner ${className}`.trim()}
      style={size ? { width: size, height: size, ...style } : style}
      role="status"
      aria-label="Loading"
    />
  );
}
