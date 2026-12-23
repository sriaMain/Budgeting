import { useLayoutEffect, useState, type CSSProperties, type RefObject } from 'react';

/** Above Drawer / Modal / ConfirmDialog (z-40 / z-50) so a list is never hidden behind an overlay. */
export const FLOATING_MENU_Z = 'z-[70]';

const GAP = 4;
const VIEWPORT_MARGIN = 8;

/**
 * Position for a floating list rendered in a portal (document.body), pinned to `anchorRef`.
 *
 * Opens downward when the list fits below the anchor; otherwise upward when there is more room
 * above. Because the list lives outside the form it is never clipped by a scrolling drawer, card
 * or table, and it follows the anchor while anything scrolls or the window resizes.
 * `maxHeight` in the result is the room actually available, so a long list scrolls instead of
 * running off-screen.
 *
 * `minHeightBelow` (opt-in): keep opening downward - shorter, scrolling inside - whenever at least
 * this much room is left below, and only flip upward when there is less.
 */
export function useAnchoredMenu(
  anchorRef: RefObject<HTMLElement | null>,
  open: boolean,
  { preferredHeight = 300, minWidth = 0, minHeightBelow }: { preferredHeight?: number; minWidth?: number; minHeightBelow?: number } = {},
): { style: CSSProperties; placement: 'bottom' | 'top' } {
  const [state, setState] = useState<{ style: CSSProperties; placement: 'bottom' | 'top' }>({ style: {}, placement: 'bottom' });

  useLayoutEffect(() => {
    if (!open) return;
    const place = () => {
      const rect = anchorRef.current?.getBoundingClientRect();
      if (!rect) return;
      const below = window.innerHeight - rect.bottom - GAP - VIEWPORT_MARGIN;
      const above = rect.top - GAP - VIEWPORT_MARGIN;
      const openUp = below < (minHeightBelow ?? preferredHeight) && above > below;
      const width = Math.max(rect.width, minWidth);
      // Keep a wide list inside the viewport horizontally.
      const left = Math.max(VIEWPORT_MARGIN, Math.min(rect.left, window.innerWidth - width - VIEWPORT_MARGIN));
      setState({
        placement: openUp ? 'top' : 'bottom',
        style: {
          position: 'fixed',
          left,
          width,
          maxHeight: Math.max(120, Math.min(preferredHeight, openUp ? above : below)),
          ...(openUp ? { bottom: window.innerHeight - rect.top + GAP } : { top: rect.bottom + GAP }),
        },
      });
    };
    place();
    window.addEventListener('scroll', place, true);
    window.addEventListener('resize', place);
    return () => {
      window.removeEventListener('scroll', place, true);
      window.removeEventListener('resize', place);
    };
  }, [anchorRef, open, preferredHeight, minWidth, minHeightBelow]);

  return state;
}
