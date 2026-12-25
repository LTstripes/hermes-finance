import { useEffect, useState } from "react";

const key = "finance.theme";
function preferredTheme() {
  try {
    const value = localStorage.getItem(key);
    if (value === "light" || value === "dark") return value;
  } catch {
    // A private browser may disallow storage.
  }
  return undefined;
}

export function ThemeButton() {
  const [theme, setTheme] = useState(
    () => preferredTheme() ?? document.documentElement.dataset.theme,
  );
  const [systemDark, setSystemDark] = useState(
    () => window.matchMedia?.("(prefers-color-scheme: dark)").matches,
  );
  useEffect(() => {
    const system = window.matchMedia?.("(prefers-color-scheme: dark)");
    const sync = () => setSystemDark(system.matches);
    system?.addEventListener?.("change", sync);
    return () => system?.removeEventListener?.("change", sync);
  }, []);
  useEffect(() => {
    if (theme) document.documentElement.dataset.theme = theme;
  }, [theme]);
  const dark = theme ? theme === "dark" : systemDark;
  function toggle() {
    const next = dark ? "light" : "dark";
    setTheme(next);
    try {
      localStorage.setItem(key, next);
    } catch {
      // The current document retains the choice across navigation.
    }
  }
  return (
    <button type="button" onClick={toggle}>
      <svg aria-hidden="true" viewBox="0 0 24 24">
        {dark ? (
          <>
            <circle cx="12" cy="12" r="4" />
            <path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1" />
          </>
        ) : (
          <path d="M19 15a8 8 0 0 1-10-10 8.4 8.4 0 1 0 10 10Z" />
        )}
      </svg>
      {dark ? "Светлая тема" : "Тёмная тема"}
    </button>
  );
}
