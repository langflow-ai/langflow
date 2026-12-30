import { useCallback, useEffect, useRef, useState } from "react";

/** Long enough to move the pointer from the connection to its popover. */
const CLOSE_DELAY_MS = 200;

/** Hover shared by several elements: leaving one keeps it on for a moment. */
export function useLingeringHover(): [boolean, (hovered: boolean) => void] {
  const [isHovered, setIsHovered] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);

  const onHoverChange = useCallback((hovered: boolean) => {
    clearTimeout(timer.current);
    if (hovered) setIsHovered(true);
    else timer.current = setTimeout(() => setIsHovered(false), CLOSE_DELAY_MS);
  }, []);

  useEffect(() => () => clearTimeout(timer.current), []);

  return [isHovered, onHoverChange];
}
