const key = "hermes.bonds.ratingCheckDrop";
export const thresholds = ["3", "5", "10", "15", "20"];
let temporary: string | undefined;

// Re-read on download, including when the card isn't mounted. Never guess a threshold.
export function savedThreshold() {
  if (temporary !== undefined) return temporary;
  try {
    const saved = localStorage.getItem(key);
    // Earlier versions stored an explicit opt-out as the empty string.
    if (saved === "" || saved === "off") return "off";
    return saved && thresholds.includes(saved) ? saved : "";
  } catch {
    return "";
  }
}

export function saveThreshold(value: string) {
  try {
    localStorage.setItem(key, value);
    temporary = undefined;
  } catch {
    temporary = value;
  }
  window.dispatchEvent(new Event(key));
}

export function temporaryThreshold() {
  return temporary !== undefined;
}

export function subscribeThreshold(update: () => void) {
  window.addEventListener("storage", update);
  window.addEventListener(key, update);
  return () => {
    window.removeEventListener("storage", update);
    window.removeEventListener(key, update);
  };
}

export function addThreshold(params: URLSearchParams, threshold = savedThreshold()) {
  if (threshold) params.set("drop_threshold_percent", threshold);
}
