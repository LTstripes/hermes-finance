import { useLocation, useNavigate } from "react-router";

/** Preserve unrelated deep-link parameters and the fragment on local changes. */
export function useHomeSelection() {
  const { search, hash, pathname, state } = useLocation();
  const navigate = useNavigate();
  const params = new URLSearchParams(search);
  function update(changes: Record<string, string | number | null>) {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(changes)) {
      if (value === null) next.delete(key);
      else next.set(key, String(value));
    }
    void navigate(
      { pathname, search: next.toString(), hash },
      { replace: true, preventScrollReset: true, state },
    );
  }
  return { params, update };
}
