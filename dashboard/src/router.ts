import { useEffect, useState } from "react";

// Hash routes: #/migrations, #/migrations/<id>, #/runs/<id>, #/datasets/<id>, #/compare
export interface Route {
  page: "migrations" | "migration" | "run" | "dataset" | "compare";
  id?: string;
}

export function parseRoute(hash: string): Route {
  const parts = hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  switch (parts[0]) {
    case "migrations":
      return parts[1] ? { page: "migration", id: parts[1] } : { page: "migrations" };
    case "runs":
      return parts[1] ? { page: "run", id: parts[1] } : { page: "migrations" };
    case "datasets":
      return parts[1] ? { page: "dataset", id: parts[1] } : { page: "migrations" };
    case "compare":
      return { page: "compare", id: parts[1] };
    default:
      return { page: "migrations" };
  }
}

export function href(page: string, id?: string): string {
  return `#/${page}${id ? `/${encodeURIComponent(id)}` : ""}`;
}

export function useRoute(): Route {
  const [route, setRoute] = useState(() => parseRoute(window.location.hash));
  useEffect(() => {
    const onChange = () => setRoute(parseRoute(window.location.hash));
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}
