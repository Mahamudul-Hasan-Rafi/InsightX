'use client';
/**
 * useContainerWidth — measure an element's width with a ResizeObserver.
 *
 * Used by responsive visualizations (charts, tables) so they can adapt their
 * *layout* to the width they're actually given — from a ~320px chat bubble up
 * to a full dashboard column — rather than only scaling down.
 */
import { useEffect, useRef, useState } from 'react';

export function useContainerWidth<T extends HTMLElement = HTMLDivElement>() {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    // Seed immediately, then track changes.
    setWidth(el.getBoundingClientRect().width);
    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) setWidth(entry.contentRect.width);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  return { ref, width };
}
