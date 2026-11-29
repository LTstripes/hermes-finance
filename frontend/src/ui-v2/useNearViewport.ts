import { useEffect, useState } from "react";

/** Enable an expensive read once its section approaches the viewport. */
export function useNearViewport(layoutReady: boolean) {
  const [element, ref] = useState<HTMLElement | null>(null);
  const [near, setNear] = useState(() => typeof IntersectionObserver === "undefined");
  useEffect(() => {
    if (!element || near || !layoutReady) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setNear(true);
      },
      { rootMargin: "160px" },
    );
    // Let chart ResizeObservers and React commit the primary widgets before
    // the first intersection can permanently enable this read.
    const frame = requestAnimationFrame(() => observer.observe(element));
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [element, near, layoutReady]);
  return { near, ref };
}
